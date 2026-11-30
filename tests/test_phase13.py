"""Phase 13 tests for split protection, frozen execution and measurement semantics."""
import copy
import platform
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from phase13_eval.adaptive import compare_knowledge, paired_outcomes, shared_ocr_plans
from phase13_eval.alignment import align
from phase13_eval.annotations import load_ground_truth
from phase13_eval.dataset import audit_dataset, cross_membership, read_registry, register_sample, write_template
from phase13_eval.feedback_audit import score_confirmed
from phase13_eval.freeze import PROTOCOL, fingerprint, probe_file, verify_manifest
from phase13_eval.reports import check_run
from phase13_eval.scoring import aggregate, receipt_report
from receipt_io import read_json, write_json


def reference(rid, visible='PART ALPHA 150', **extra):
    return {'row_id': rid, 'visible_description': visible} | extra


def prediction(rid, visible='PART ALPHA 150', **extra):
    return {'row_id': rid, 'record_id': f'row-{rid}', 'raw_description': visible,
            'source_regions': {'raw_description': [rid]}, 'product_name': visible} | extra


def score(references, predictions, *, returned=(), observed_returns=(), ocr_sha=None, result=True):
    entry = {'status': 'predicted' if result else 'failed', 'input_mode': 'original_image', 'input': {}}
    annotation = {'receipt_id': 'fixture', 'document_group': 'doc', 'items': list(references),
                  'returns': list(returned), 'expected_layout': 'tabular'}
    row = {'layout': 'tabular', 'items': list(predictions), 'returns': list(observed_returns),
           'ocr_sha256': ocr_sha, 'status': 'needs_review'} if result else None
    return receipt_report(annotation, row, entry, {'category': 'fixture'})


class ScoreTests(unittest.TestCase):
    def test_missing_extra_and_failed_receipts_keep_denominators(self):
        report = score([reference(1), reference(2, 'ANOTHER PART', quantity=3)],
                       [prediction(1), prediction(8, 'UNRELATED ENTRY')])
        self.assertEqual(report['purchase']['missing_rows'], [2])
        self.assertEqual(report['purchase']['extra_rows'], [8])
        self.assertEqual(report['metrics']['purchase.row.recall']['numerator'], 1)
        self.assertEqual(report['metrics']['purchase.row.precision']['denominator'], 2)
        self.assertEqual(report['metrics']['purchase.transaction.quantity.accuracy']['denominator'], 1)
        failed = score([reference(1, quantity=3)], [], result=False)
        self.assertEqual(failed['metrics']['layout.accuracy']['percentage'], 0)
        self.assertEqual(failed['metrics']['purchase.row.recall']['percentage'], 0)
        self.assertEqual(failed['metrics']['purchase.row.precision']['percentage'], None)

    def test_source_anchor_can_match_structurally_wrong_text_without_identity_credit(self):
        proof = '1'*64
        expected = [reference(1, 'MIO SPROCKET 428-14T',
                              source_anchor={'ocr_sha256': proof, 'region_ids': [7]})]
        predictions = [prediction(7, 'TRANSCRIPTION FAILED')]
        outcome = score(expected, predictions, ocr_sha=proof)
        self.assertEqual(outcome['purchase']['matched_records'], 1)
        self.assertEqual(outcome['metrics']['purchase.visible_ocr.strict']['numerator'], 0)
        self.assertEqual(outcome['purchase']['row_checks'][0]['alignment']['basis'], 'pinned_ocr_region_overlap')
        self.assertEqual(score(expected, predictions, ocr_sha='2'*64)['purchase']['matched_records'], 0)

    def test_similar_text_needs_a_shared_context_token(self):
        matched, _ = align([reference(1, 'ALPHA')], [prediction(1, 'ALPHAX')], None)
        self.assertEqual(matched, {})

    def test_near_equivalent_alignment_withholds_the_candidate(self):
        outcome = score([reference(1)], [prediction(1, 'PART ALPHA 150'), prediction(2, 'PART ALPHA 150')])
        self.assertEqual(outcome['purchase']['matched_records'], 0)
        self.assertEqual(len(outcome['purchase']['ambiguous_alignments']), 1)

    def test_fields_unknown_observed_and_suggested_are_independent(self):
        expected = [reference(1, quantity=3, unit_cost='5.70', normalized_identity='MOTOR PART 150',
                              verified_absent=['supplier_code'])]
        observed = [prediction(1, quantity=None, suggested_quantity=3, unit_cost='5.70',
                               product_name='MOTOR PART 150')]
        metrics = score(expected, observed)['metrics']
        self.assertEqual(metrics['purchase.transaction.quantity.accuracy']['percentage'], 0)
        self.assertEqual(metrics['purchase.transaction.quantity.suggestion_precision']['percentage'], 100)
        self.assertEqual(metrics['purchase.transaction.quantity.suggestion_coverage']['denominator'], 1)
        self.assertEqual(metrics['purchase.transaction.unit_cost.accuracy']['percentage'], 100)
        self.assertEqual(metrics['purchase.transaction.stock_quantity.accuracy']['unknown_ground_truth'], 1)
        self.assertEqual(metrics['purchase.normalized_identity.strict']['percentage'], 100)
        self.assertEqual(metrics['purchase.catalog_id.accuracy']['percentage'], None)
        unmatched = score(expected, [])['metrics']
        self.assertEqual(unmatched['purchase.supplier_code.accuracy']['percentage'], 0)

    def test_classification_requires_explicit_truth_and_topk_can_be_scored_separately(self):
        expected = [reference(1, classification='EXISTING', catalog_product_id='7')]
        rows = [prediction(1, classification='REVIEW', matched_product_id=None,
                           catalog_candidates=[{'product_id': 5}, {'product_id': 7}])]
        report = score(expected, rows)['metrics']
        self.assertEqual(report['purchase.catalog_top_1_recall']['percentage'], 0)
        self.assertEqual(report['purchase.catalog_top_3_recall']['percentage'], 100)
        self.assertEqual(report['purchase.classification.EXISTING.recall']['percentage'], 0)

    def test_returns_are_never_aligned_into_purchases(self):
        report = score([reference(1)], [], returned=[reference(1)], observed_returns=[prediction(1)])
        self.assertEqual(report['purchase']['matched_records'], 0)
        self.assertEqual(report['returns']['matched_records'], 1)

    def test_confirmed_metrics_exclude_unconfirmed_and_do_not_use_corrected_text_to_align(self):
        annotation = {'items': [reference(1, quantity=2), reference(2, 'MISSING VISIBLE', quantity=3)], 'returns': []}
        baseline = {'items': [prediction(1), prediction(2, 'UNRELATED ENTRY')], 'returns': []}
        reviewed = {'items': [
            {'record_id': 'row-1', 'origin': 'extraction', 'confirmed': {'quantity': 2}},
            {'record_id': 'row-2', 'origin': 'extraction', 'confirmed': {'description': 'MISSING VISIBLE', 'quantity': 3}},
        ], 'returns': []}
        result = score_confirmed(annotation, baseline, reviewed)
        self.assertEqual(result['metrics']['items.quantity.confirmed_precision']['denominator'], 1)
        self.assertEqual(result['metrics']['items.quantity.confirmed_coverage']['percentage'], 50)

    def test_micro_totals_and_cluster_intervals_repeat_deterministically(self):
        first = score([reference(1)], [prediction(1)])
        second = score([reference(1), reference(2)], [])
        data = [first | {'document_group': f'g{i}'} if i < 5 else second | {'document_group': f'g{i}'}
                for i in range(10)]
        total = aggregate(data)
        self.assertEqual(total['metrics']['purchase.row.recall']['percentage'], 33.33)
        self.assertIn('cluster_bootstrap_95_pct', total['metrics']['purchase.row.recall'])
        self.assertEqual(total, aggregate(list(reversed(data))))


class DatasetTests(unittest.TestCase):
    def setUp(self):
        self.resources = TemporaryDirectory()
        self.addCleanup(self.resources.cleanup)
        self.root = Path(self.resources.name)
        self.blank = {'manifest_id': 'test-run', 'source_index': {'development': [], 'reserved': []}}

    def create_image(self, name, mode='PNG'):
        path = self.root / name
        image = Image.new('RGB', (300, 230), 'white')
        draw = ImageDraw.Draw(image)
        for index in range(3):
            x, y = 40 + index*55, 20 + index*60
            draw.rectangle((x, y, x+70, y+30), fill='black')
        image.save(path, format=mode)
        return path

    def indexed(self, ident, category, image, group=None):
        return {'receipt_id': ident, 'document_id': ident, 'category': category,
                'document_group': group or ident, 'image': probe_file(image)}

    def register(self, ident='fresh-receipt', image=None, category='independent', group='doc-001'):
        path = self.root / f'{category}.json'
        attestation = self.root / f'{ident}_annotation.json'
        entry = register_sample(path, category, ident, ident, group, image or self.create_image(f'{ident}.png'),
                                attestation, 'fixture-verifier')
        return path, dict(entry, category=category), attestation

    def test_exact_duplicate_between_development_and_holdout_blocks(self):
        image = self.create_image('same.png')
        doc, _, _ = self.register(image=image)
        base = copy.deepcopy(self.blank)
        base['source_index']['development'] = [self.indexed('development-example', 'development', image)]
        audit = audit_dataset(base, [doc], visual=False)
        self.assertIn('duplicate_source_sha256', audit['blocking_issues'][0]['matched_on'])

    def test_group_overlap_blocks_feedback_support_and_holdout(self):
        img = self.create_image('same-content.png')
        first, _, _ = self.register('support-example', img, 'adaptive_support')
        second, _, _ = self.register('holdout-example', self.create_image('other.jpg', 'JPEG'), 'adaptive_holdout')
        audit = audit_dataset(self.blank, [first, second], visual=False)
        self.assertIn('cross_split_document_group', audit['blocking_issues'][0]['matched_on'])

    def test_visual_near_duplicate_requires_explicit_review(self):
        first = self.create_image('dev.png')
        second = self.create_image('hold.jpg', 'JPEG')
        reg, _, _ = self.register(image=second)
        base = copy.deepcopy(self.blank)
        base['source_index']['development'] = [self.indexed('development-example', 'development', first)]
        audit = audit_dataset(base, [reg])
        self.assertTrue(audit['near_duplicate_candidates'])
        self.assertTrue(audit['blocking_issues'])

    def test_support_membership_rejects_receipt_group_and_image_leakage(self):
        _, entry, _ = self.register()
        duplicate = {'receipt_id': 'other', 'document_group': entry['document_group'],
                     'source_sha256': [entry['image']['sha256']]}
        issues = cross_membership([entry], [duplicate], 'Knowledge support overlap')
        self.assertEqual(issues[0]['matched_on'], ['document_group', 'source_sha256'])

    def test_annotation_requires_verifier_source_match_and_valid_catalog_id(self):
        _, row, path = self.register()
        annotation = write_template(path, row)
        with self.assertRaisesRegex(ValueError, 'unverified'):
            load_ground_truth(row, {'1'})
        verification = annotation | {'verified': True, 'verified_by': 'fixture', 'expected_layout': 'tabular'}
        write_json(path, verification | {'image_sha256': '1'*64})
        with self.assertRaisesRegex(ValueError, 'source image'):
            load_ground_truth(row, {'1'})
        verified_row = reference(1, None, quantity=None, classification='EXISTING', catalog_product_id='9')
        write_json(path, verification | {'items': [verified_row]})
        with self.assertRaisesRegex(ValueError, 'frozen catalog'):
            load_ground_truth(row, {'1'})
        write_json(path, verification | {'items': [verified_row | {'catalog_product_id': '1'}]})
        truth, proof = load_ground_truth(row, {'1'})
        self.assertIsNone(truth['items'][0]['visible_description'])
        self.assertEqual(proof['applicable_row_fields']['items']['catalog_product_id'], 1)

    def test_malformed_registry_rejected(self):
        path = self.root / 'invalid.json'
        write_json(path, {'category': 'independent', 'schema_version': '1.0', 'samples': [{}]})
        with self.assertRaisesRegex(ValueError, 'evaluation_dataset_schema'):
            read_registry(path)

    def test_adaptive_saved_ocr_must_be_tied_to_registered_image(self):
        _, row, _ = self.register()
        saved = self.root / 'session.json'
        write_json(saved, {'receipt_id': row['receipt_id'], 'regions': []})
        row['saved_ocr'] = [probe_file(saved)]
        with self.assertRaisesRegex(ValueError, 'does not prove alignment'):
            shared_ocr_plans({}, [row], self.root / 'paired')

    def test_adaptive_blocks_simulated_snapshots_and_changed_input_fingerprints(self):
        with self.assertRaisesRegex(ValueError, 'activated owner'):
            compare_knowledge({}, {}, {'origin': 'SIMULATED'}, self.root / 'sim')
        with self.assertRaisesRegex(ValueError, 'different input fingerprints'):
            paired_outcomes({'input_plan_sha256': 'one'}, {'input_plan_sha256': 'two'}, self.root)

    def test_adaptive_blocking_checks_actual_snapshot_support(self):
        _, row, _ = self.register(category='adaptive_holdout')
        snapshot = {'origin': 'OWNER', 'rules': [{'support': [{
            'receipt_id': 'external', 'document_group': row['document_group'],
            'image_sha256': None, 'original_image_sha256': None, 'ocr_sha256': None,
        }]}]}
        with self.assertRaisesRegex(ValueError, 'leakage'):
            compare_knowledge({}, {'dataset': [row], 'blocking_issues': []}, snapshot, self.root / 'blocked')


class FreezeTests(unittest.TestCase):
    def test_freeze_detects_catalog_and_protocol_changes(self):
        with TemporaryDirectory() as temp, patch('phase13_eval.freeze.source_inventory', return_value=[]), patch(
                'phase13_eval.freeze.dependency_versions', return_value={}):
            file = Path(temp) / 'catalog.csv'
            file.write_text('id,name\n1,bearing\n', encoding='utf-8')
            file_ref = probe_file(file)
            body = {'protocol': PROTOCOL, 'sources': [], 'dependency_versions': {}, 'python': platform.python_version(),
                    'configuration': [], 'splits': [], 'metadata_file': file_ref}
            manifest = body | {'manifest_id': fingerprint(body)}
            self.assertEqual(verify_manifest(manifest), manifest)
            with self.assertRaisesRegex(ValueError, 'integrity'):
                verify_manifest(manifest | {'protocol': {}})
            file.write_text('changed', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'missing or changed'):
                verify_manifest(manifest)

    def test_scoring_manifest_rejects_catalog_version_mismatch(self):
        body = {'manifest_id': 'manifest', 'engine_version': 'engine', 'catalog_version': 'catalog'}
        run = body | {'catalog_version': 'different'}
        with self.assertRaisesRegex(ValueError, 'does not match'):
            check_run(body, run, {})


if __name__ == '__main__':
    unittest.main()

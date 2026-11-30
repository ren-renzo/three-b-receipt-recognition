"""Regression tests for review persistence, controlled learning and dataset exports."""
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from feedback_fixtures import synthetic_decision, synthetic_receipt
from owner_feedback.knowledge import (
    activate, build_version, decide_candidate, generate, independent_observations, load_version,
)
from owner_feedback.projection import reviewed_receipt
from owner_feedback.repository import FeedbackError, MIGRATIONS, Repository
from owner_feedback.reviews import inspect_request, list_requests, register, submit, supplemental_request
from owner_feedback.splits import SplitGuard
from owner_feedback.training import export_dataset, validate_dataset
from receipt_io import file_digest, read_json
from receipt_pipeline import process_ocr, setup_recognition


def parts(description='CHAIN GUIDE MIO SOUL125', **overrides):
    return {'description': description, 'quantity': 2, 'unit': 'PC',
            'unit_cost': '12.50', 'line_total': '25.00'} | overrides


class FeedbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.knowledge = setup_recognition()
        cls.guard = SplitGuard.load()

    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.repo = Repository(self.root / 'feedback.sqlite3')
        self.repo.initialize('SIMULATED')

    def new_receipt(self, name='fixture-one', group=None, **options):
        data, extraction, path, region = synthetic_receipt(self.root, name, self.knowledge, **options)
        result = register(self.repo, extraction, path, group)
        return data, extraction, path, region, result

    def from_receipt(self, row, event_id, fields=None, action='CORRECT', **kwargs):
        _, extraction, _, _, result = row
        request = next(r for r in extraction['review_requests'] if r['kind'] == 'product_identity')
        return synthetic_decision(extraction['receipt_id'], result, request, event_id, fields, action, **kwargs)

    def contextual(self, name, group=None, event_id=None, text='CHAIN GUIDE MIO SOUL125'):
        row = self.new_receipt(name, group=group, printed=text)
        decision = self.from_receipt(
            row, event_id or name, parts(text, exact_transcription=text), training=row[3],
            learning={'contextual_ocr': True}
        )
        submit(self.repo, [decision])
        return row, decision

    def test_migration_from_v1_and_enforced_foreign_keys(self):
        other = Repository(self.root / 'older.sqlite3')
        with closing(sqlite3.connect(other.path)) as conn, conn:
            conn.executescript(MIGRATIONS[0])
            conn.execute("INSERT INTO repository VALUES (1,'SIMULATED')")
            conn.execute('PRAGMA user_version=1')
        self.assertEqual(other.initialize(), {'schema_version': len(MIGRATIONS), 'origin': 'SIMULATED'})
        with other.transaction() as conn:
            self.assertEqual(conn.execute('PRAGMA foreign_keys').fetchone()[0], 1)
        with self.assertRaisesRegex(FeedbackError, 'origin'):
            other.initialize('OWNER')
        with self.assertRaisesRegex(FeedbackError, 'FOREIGN KEY'):
            with other.transaction(write=True) as conn:
                conn.execute("INSERT INTO requests VALUES ('unregistered','review','kind',NULL,'{}')")

    def test_registration_idempotent_timing_changes_and_immutable_source(self):
        _, extraction, path, _, first = self.new_receipt()
        before = file_digest(path)
        second = register(self.repo, extraction | {'timing': {'seconds': 12}}, path)
        self.assertFalse(second['created'])
        self.assertEqual(first['extraction_fingerprint'], second['extraction_fingerprint'])
        self.assertEqual(before, file_digest(path))
        with self.assertRaisesRegex(FeedbackError, 'immutable'):
            with self.repo.transaction(write=True) as conn:
                conn.execute('UPDATE snapshots SET payload = ?', ('{}',))

    def test_duplicate_receipt_or_source_needs_new_revision(self):
        _, extraction, path, _, result = self.new_receipt()
        changed = deepcopy(extraction)
        changed['status'] = 'extracted'
        with self.assertRaisesRegex(FeedbackError, 'different extraction'):
            register(self.repo, changed, path)
        other = deepcopy(extraction)
        other['receipt_id'] = 'relabelled'
        for review in other['review_requests']:
            review['receipt_id'] = 'relabelled'
        with self.assertRaisesRegex(FeedbackError, 'different receipt'):
            register(self.repo, other)
        next_result = register(self.repo, changed, supersede=result['extraction_fingerprint'])
        self.assertNotEqual(result['extraction_fingerprint'], next_result['extraction_fingerprint'])
        self.assertFalse(register(self.repo, extraction)['active'])

    def test_stale_extraction_and_invalid_review_ids(self):
        row = self.new_receipt()
        _, extraction, _, _, registration = row
        decision = self.from_receipt(row, 'first-event', parts())
        with self.assertRaisesRegex(FeedbackError, 'identifier is not registered'):
            submit(self.repo, [decision | {'review_id': '0' * 24}])
        register(self.repo, extraction | {'status': 'extracted'}, supersede=registration['extraction_fingerprint'])
        with self.assertRaisesRegex(FeedbackError, 'Stale'):
            submit(self.repo, [decision])
        old = list_requests(self.repo, extraction['receipt_id'], states=None, fingerprint=registration['extraction_fingerprint'])
        self.assertEqual(old[0]['state'], 'SUPERSEDED')

    def test_batch_is_atomic_and_typed_money_is_strict(self):
        first = self.new_receipt('first-row')
        other = self.new_receipt('other-row')
        valid = self.from_receipt(first, 'valid', parts())
        for bad in (12.50, '12.5', '12,50', '-12.50', 'NaN'):
            invalid = self.from_receipt(other, 'invalid', parts(unit_cost=bad))
            with self.subTest(bad=bad), self.assertRaises(FeedbackError):
                submit(self.repo, [valid, invalid])
        self.assertTrue(all(r['revision'] == 0 for r in list_requests(self.repo)))

    def test_valid_transition_history_revisions_and_retry_idempotency(self):
        row = self.new_receipt()
        first = self.from_receipt(row, 'defer-one', action='DEFER')
        self.assertEqual(submit(self.repo, [first])[0]['state'], 'DEFERRED')
        self.assertEqual(submit(self.repo, [first]), submit(Repository(self.repo.path), [first]))
        with self.assertRaisesRegex(FeedbackError, 'identifier was already used'):
            submit(self.repo, [first | {'reason': 'Different payload'}])
        with self.assertRaisesRegex(FeedbackError, 'Stale review revision'):
            submit(self.repo, [self.from_receipt(row, 'old-revision', parts())])
        second = self.from_receipt(row, 'resolve-one', parts(), expected_revision=1)
        confirmed = submit(self.repo, [second])[0]
        self.assertEqual(confirmed['supersedes_event_id'], 'defer-one')
        self.assertEqual(inspect_request(self.repo, second['receipt_id'], second['review_id'])['history'][0]['state'],
                         'DEFERRED')

    def test_accept_selects_recorded_values_and_reject_has_no_fields(self):
        row = self.new_receipt()
        accept = self.from_receipt(row, 'accept-one', action='ACCEPT')
        self.assertEqual(submit(self.repo, [accept])[0]['fields']['description']['source'], 'observed')
        with self.assertRaisesRegex(FeedbackError, 'field values'):
            submit(self.repo, [self.from_receipt(row, 'reject-one', parts(), action='REJECT', expected_revision=1)])
        self.assertEqual(reviewed_receipt(self.repo, accept['receipt_id'])['status'], 'INCOMPLETE')

    def test_competing_writers_commit_one_revision(self):
        row = self.new_receipt()
        commands = [self.from_receipt(row, name, parts()) for name in ('first-writer', 'second-writer')]

        def write(decision):
            try:
                return submit(Repository(self.repo.path), [decision])[0]['state']
            except FeedbackError as error:
                return str(error)

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(write, commands)), ['RESOLVED', 'Stale review revision'])

    def test_training_attestation_detects_a_stale_source(self):
        row = self.new_receipt()
        decision = self.from_receipt(row, 'train-stale', parts(exact_transcription='CHAIN GUIDE MIO SOUL125'),
                                     training=row[3])
        Path(row[0]['image_path']).write_bytes(b'changed')
        with self.assertRaisesRegex(FeedbackError, 'unchanged, pinned source'):
            submit(self.repo, [decision])

    def test_complete_projection_recalculates_confirmed_money_and_preserves_source(self):
        row = self.new_receipt()
        before = file_digest(row[2])
        submit(self.repo, [self.from_receipt(row, 'confirm-one', parts())])
        reviewed = reviewed_receipt(self.repo, row[1]['receipt_id'])
        self.assertEqual(reviewed['status'], 'FULLY_REVIEWED')
        self.assertEqual(reviewed['totals']['calculated_net_total'], '25.00')
        self.assertEqual(reviewed['items'][0]['inventory_stock_quantity'], 2)
        self.assertFalse(reviewed['inventory_write_authorized'])
        self.assertEqual(file_digest(row[2]), before)
        submit(self.repo, [self.from_receipt(row, 'wrong-total', parts(line_total='22.00'), expected_revision=1)])
        self.assertEqual(reviewed_receipt(self.repo, row[1]['receipt_id'])['status'], 'INCOMPLETE')

    def test_missing_record_and_rejected_record_are_explicit(self):
        row = self.new_receipt()
        rid = row[1]['receipt_id']
        missing = supplemental_request(self.repo, rid, row[4]['extraction_fingerprint'], 'missing_product',
                                       'A second visible line', 'synthetic-fixture')
        reject = self.from_receipt(row, 'reject-duplicate', action='REJECT')
        supply = synthetic_decision(rid, row[4], missing, 'manual-row',
                                    {'record': parts(transaction_type='purchase')})
        submit(self.repo, [reject, supply])
        reviewed = reviewed_receipt(self.repo, rid)
        self.assertEqual(len(reviewed['items']), 1)
        self.assertEqual(reviewed['items'][0]['origin'], 'manual')
        self.assertEqual(len(reviewed['excluded_records']), 1)

    def test_manual_return_kept_separate_and_stock_count_not_applied(self):
        data, extraction, path, _, _ = self.new_receipt()
        changed = deepcopy(extraction)
        rid = extraction['receipt_id']
        example = changed['review_requests'][0]
        changed['review_requests'].append(example | {
            'review_id': 'f' * 24, 'kind': 'unresolved_return', 'record_id': None, 'fields': ['row'],
            'source_region_ids': [], 'ocr_evidence': [],
        })
        new = register(self.repo, changed, path, supersede=self.current_fingerprint(rid))
        decision = synthetic_decision(rid, new, changed['review_requests'][-1], 'manual-return',
                                      {'row': parts(transaction_type='return')})
        submit(self.repo, [decision])
        review = reviewed_receipt(self.repo, rid)
        self.assertEqual(len(review['returns']), 1)
        self.assertIsNone(review['returns'][0]['inventory_stock_quantity'])
        self.assertEqual(review['totals']['calculated_return_total'], '25.00')

    def current_fingerprint(self, receipt_id):
        return list_requests(self.repo, receipt_id, states=None)[0]['extraction_fingerprint']

    def test_package_conversion_requires_explicit_consistent_confirmation(self):
        row = self.new_receipt()
        submit(self.repo, [self.from_receipt(row, 'box-observed', parts(unit='BOX'))])
        reviewed = reviewed_receipt(self.repo, row[1]['receipt_id'])
        self.assertEqual(reviewed['status'], 'INCOMPLETE')
        self.assertIsNone(reviewed['items'][0]['inventory_stock_quantity'])

    def test_handwriting_transcription_never_invents_purchases(self):
        _, extraction, _, region, result = self.new_receipt('handwriting-simulation', handwritten=True, printed='Verified phrase')
        request = extraction['review_requests'][0]
        submit(self.repo, [synthetic_decision(extraction['receipt_id'], result, request, 'hand-transcribed',
                                              {'transcription': 'Verified phrase'}, training=region)])
        reviewed = reviewed_receipt(self.repo, extraction['receipt_id'])
        self.assertFalse(reviewed['items'])
        self.assertEqual(reviewed['status'], 'INCOMPLETE')
        self.assertEqual(reviewed['handwriting'][0]['transcription'], 'Verified phrase')

    def test_handwritten_nontransaction_requires_explicit_disposition(self):
        _, extraction, _, _, result = self.new_receipt('hand-note', handwritten=True)
        request = extraction['review_requests'][0]
        submit(self.repo, [synthetic_decision(extraction['receipt_id'], result, request, 'note-not-sale',
                                              {'transcription': 'Total note', 'transcription_disposition': 'non_transaction'})])
        reviewed = reviewed_receipt(self.repo, extraction['receipt_id'])
        self.assertEqual(reviewed['status'], 'FULLY_REVIEWED')
        self.assertFalse(reviewed['items'])

    def test_reviewed_product_spec_conflict_stays_unresolved(self):
        row = self.new_receipt('incorrect-id', description='YAMA BEARING 6004', printed='YAMA BEARING 6004')
        submit(self.repo, [self.from_receipt(row, 'claim-wrong-id', parts('YAMA BEARING 6004', catalog_product_id='2'))])
        reviewed = reviewed_receipt(self.repo, row[1]['receipt_id'])
        self.assertEqual(reviewed['status'], 'INCOMPLETE')
        self.assertTrue(any('specifications' in issue for issue in reviewed['items'][0]['validation']['issues']))
        self.assertEqual(export_dataset(self.repo, self.guard, self.root / 'filtered', allow_simulated=True)['sample_count'], 0)

    def test_independent_support_and_lifecycle_runtime_rollback(self):
        self.contextual('learn-a', group='same-transaction')
        self.contextual('learn-b', group='same-transaction')
        first = generate(self.repo, self.guard)[0]
        self.assertEqual(len(first['independent_support']), 1)
        with self.assertRaisesRegex(FeedbackError, 'independent'):
            decide_candidate(self.repo, self.guard, first['candidate_id'], 'approve', 'fixture-approver', 'Synthetic test')
        self.contextual('learn-c')
        check = generate(self.repo, self.guard)[0]
        self.assertEqual(len(check['independent_support']), 2)
        decide_candidate(self.repo, self.guard, check['candidate_id'], 'approve', 'fixture-approver', 'Synthetic test')
        version = build_version(self.repo, self.guard, 'fixture-approver')
        self.assertEqual(version, build_version(self.repo, self.guard, 'fixture-approver'))
        with self.assertRaisesRegex(FeedbackError, 'never been activated'):
            load_version(self.repo, self.guard, version['version_id'], allow_simulated=True)
        activate(self.repo, self.guard, version['version_id'], 'fixture-approver', 'Synthetic test')
        with self.assertRaisesRegex(FeedbackError, 'isolated'):
            load_version(self.repo, self.guard)
        loaded = load_version(self.repo, self.guard, allow_simulated=True)
        data, _, _, _ = synthetic_receipt(self.root, 'different-document', self.knowledge)
        baseline = process_ocr(data, 'fixture-ocr.json', self.knowledge)
        learned = process_ocr(data, 'fixture-ocr.json', self.knowledge, learned_knowledge=loaded)
        self.assertNotEqual(baseline['items'][0]['product_name'], learned['items'][0]['product_name'])
        self.assertEqual(learned['items'][0]['classification'], 'REVIEW')
        self.assertEqual(learned['items'][0]['line_total'], baseline['items'][0]['line_total'])
        activate(self.repo, self.guard, 'BASELINE', 'fixture-approver', 'Synthetic rollback', action='rollback')
        self.assertIsNone(load_version(self.repo, self.guard, allow_simulated=True))
        self.assertEqual(loaded, load_version(self.repo, self.guard, version['version_id'], allow_simulated=True))
        decide_candidate(self.repo, self.guard, check['candidate_id'], 'revoke', 'fixture-approver', 'Synthetic revoke')
        with self.assertRaisesRegex(FeedbackError, 'revoked'):
            load_version(self.repo, self.guard, version['version_id'], allow_simulated=True)

    def test_duplicate_crop_hash_never_counts_as_independent_support(self):
        common = {'original_image_sha256': None, 'ocr_sha256': None, 'crop_sha256': 'same-crop'}
        events = [dict(common, event_id=str(i), receipt_id=str(i), document_group=str(i), image_sha256=str(i))
                  for i in range(2)]
        self.assertEqual(len(independent_observations(events)), 1)

    def test_context_rule_cannot_apply_to_other_tokens_or_owner_spec_changes(self):
        self.contextual('learn-x', text='CHAIN GUIDE MIO SOUL155')
        self.contextual('learn-y', text='CHAIN GUIDE MIO SOUL155')
        c = generate(self.repo, self.guard)[0]
        self.assertTrue(any('specifications' in issue for issue in c['issues']))
        with self.assertRaises(FeedbackError):
            decide_candidate(self.repo, self.guard, c['candidate_id'], 'approve', 'fixture-approver', 'Synthetic test')

    def test_alias_catalog_conflicts_quarantined_and_valid_alias_approved(self):
        match = 'YAMA BEARING 6004'
        schema = []
        for name, catalog_id in [('alias-a', '1'), ('alias-b', '1'), ('alias-conflict', '2')]:
            row = self.new_receipt(name, description=match, printed=match)
            schema.append(self.from_receipt(row, name, parts(match, catalog_product_id=catalog_id),
                                           learning={'alias': 'equivalent_name'}))
        submit(self.repo, schema)
        one, two = sorted(generate(self.repo, self.guard), key=lambda c: c['rule']['catalog_product_id'])
        self.assertTrue(one['conflicting_candidate_ids'])
        self.assertTrue(any('specifications' in issue for issue in two['issues']))
        decide_candidate(self.repo, self.guard, two['candidate_id'], 'reject', 'fixture-approver', 'Synthetic conflict')
        approved = decide_candidate(self.repo, self.guard, one['candidate_id'], 'approve', 'fixture-approver', 'Synthetic match')
        self.assertEqual(approved['lifecycle'], 'APPROVED')

    def test_supplier_rule_approval_and_baseline_conflict(self):
        for name in ('supplier-first', 'supplier-second'):
            row = self.new_receipt(name, profile='delivery_compound')
            submit(self.repo, [self.from_receipt(row, name, parts(),
                                                learning={'supplier_rule': {'topic': 'purchase_unit', 'value': 'PC'}})])
        rule = generate(self.repo, self.guard)[0]
        self.assertEqual(rule['issues'], [])
        decide_candidate(self.repo, self.guard, rule['candidate_id'], 'approve', 'fixture-approver', 'Synthetic review')
        conflict = self.new_receipt('supplier-conflict', profile='delivery_compound')
        submit(self.repo, [self.from_receipt(conflict, 'conflict-rule', parts(),
                                            learning={'supplier_rule': {'topic': 'code_placement', 'value': 'prefix'}})])
        reports = generate(self.repo, self.guard)
        self.assertTrue(any('Conflicts with verified supplier code position' in r['issues'] for r in reports))

    def test_reserved_receipts_excluded_and_source_changes_block_training(self):
        reserved = next(iter(sorted(self.guard.receipt_ids)))
        self.contextual(reserved)
        self.assertEqual(generate(self.repo, self.guard), [])
        row, _ = self.contextual('nonreserved-receipt')
        path = Path(row[0]['image_path'])
        path.write_bytes(b'changed')
        export = export_dataset(self.repo, self.guard, self.root / 'training', allow_simulated=True)
        self.assertEqual(export['sample_count'], 0)
        self.assertEqual(len(export['skipped']), 1)

    def test_training_crop_preserves_exact_text_and_group_and_isolates_simulation(self):
        row, event = self.contextual('train-ocr-a', group='synthetic-transaction')
        _, written, path, region, reg = self.new_receipt('train-hand-b', group='synthetic-transaction',
                                                        handwritten=True, printed='Example raw text')
        submit(self.repo, [synthetic_decision(written['receipt_id'], reg, written['review_requests'][0], 'training-hand',
                                             {'transcription': 'Example raw text'}, training=region)])
        with self.assertRaises(FeedbackError):
            export_dataset(self.repo, self.guard, self.root / 'blocked')
        output = self.root / 'training'
        manifest = export_dataset(self.repo, self.guard, output, allow_simulated=True)
        self.assertEqual(manifest['sample_count'], 2)
        text = read_json(output / 'ocr_recognition.json')[0]
        hand = read_json(output / 'handwritten_transcription.json')[0]
        self.assertEqual(text['label'], event['fields']['exact_transcription']['value'])
        self.assertEqual(text['split'], hand['split'])
        self.assertEqual(file_digest(output / text['crop_path']), text['crop_sha256'])
        with self.assertRaisesRegex(FeedbackError, 'leakage'):
            validate_dataset([text, hand | {'split': 'validation' if text['split'] == 'train' else 'train'}], self.guard)

    def test_selected_owner_history_and_training_artifacts_are_not_predictions(self):
        fixture = self.new_receipt('layout-example', description='YAMA BEARING 6004', printed='YAMA BEARING 6004')
        rid = fixture[1]['receipt_id']
        extra = supplemental_request(self.repo, rid, fixture[4]['extraction_fingerprint'], 'receipt_layout',
                                     'Verify printed table structure', 'synthetic-fixture', [4, 5, 6, 7])
        submit(self.repo, [self.from_receipt(fixture, 'verified-id', parts('YAMA BEARING 6004', catalog_product_id='1')),
                           synthetic_decision(rid, fixture[4], extra, 'verified-layout', {'layout': 'thermal_two_line'})])
        result = export_dataset(self.repo, self.guard, self.root / 'layout-data', allow_simulated=True)
        self.assertEqual(result['counts']['product_identity'], 1)
        self.assertEqual(result['counts']['layout_extraction'], 1)
        self.assertEqual(result['counts']['ocr_recognition'], 0)

    def test_new_counterevidence_blocks_active_rule_before_candidate_generation(self):
        self.contextual('rule-source-a')
        self.contextual('rule-source-b')
        candidate = generate(self.repo, self.guard)[0]
        decide_candidate(self.repo, self.guard, candidate['candidate_id'], 'approve', 'fixture-approver', 'Synthetic test')
        version = build_version(self.repo, self.guard, 'fixture-approver')
        activate(self.repo, self.guard, version['version_id'], 'fixture-approver', 'Synthetic test')
        self.contextual('opposing-source', text='CHAIN GUIDE MIO SOUL 125')
        with self.assertRaisesRegex(FeedbackError, 'validation conflict'):
            load_version(self.repo, self.guard, allow_simulated=True)

    def test_stale_decision_withdraws_approved_evidence_until_revalidated(self):
        row, first = self.contextual('evidence-a')
        self.contextual('evidence-b')
        candidate = generate(self.repo, self.guard)[0]
        decide_candidate(self.repo, self.guard, candidate['candidate_id'], 'approve', 'fixture-approver', 'Synthetic test')
        version = build_version(self.repo, self.guard, 'fixture-approver')
        activate(self.repo, self.guard, version['version_id'], 'fixture-approver', 'Synthetic test')
        submit(self.repo, [self.from_receipt(row, 'withdraw-correction', action='DEFER', expected_revision=1)])
        with self.assertRaisesRegex(FeedbackError, 'stale evidence'):
            load_version(self.repo, self.guard, allow_simulated=True)


if __name__ == '__main__':
    unittest.main()

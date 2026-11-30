"""Tests for field recovery and review output without loading OCR models."""
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from field_recovery import crop_window, load_crop_evidence, monetary_consensus, run_crop_requests
from footer_recovery import attach_footer_recovery, footer_crop_requests
from invoice_recovery import crop_supported_description_prefix, recover_invoice_fields
from receipt_io import write_json
from receipt_pipeline import process_ocr, setup_recognition
from review_evidence import region_ids_in
from thermal_footer import validate_thermal_footer
from transaction_validation import package_fields, validate_transaction
from test_phase11 import footer_regions, invoice_document, ocr_document, ocr_region, thermal_document


def readings(text, variants=('original', 'contrast'), clean=True):
    return [{'text': text, 'variant': 'lane', 'preprocessing': variant, 'confidence': .93,
             'spatially_clean': clean, 'source_region_ids': [1]}
            for variant in variants]


class FinancialTests(unittest.TestCase):
    def record(self, **updates):
        row = {'transaction_type': 'purchase', 'quantity': 3, 'unit': 'PC', 'unit_cost': '0.10',
               'line_total': '0.30', 'stock_quantity': 3} | updates
        return row | package_fields(row)

    def test_decimal_and_suggestions_are_separate(self):
        row = self.record(suggested_line_total='0.31')
        check = validate_transaction(row)
        self.assertEqual(check['status'], 'consistent')
        self.assertEqual(check['computed_transaction_amount'], '0.30')
        self.assertEqual(check['observed']['line_total'], '0.30')
        self.assertEqual(check['suggested']['line_total'], '0.31')
        self.assertTrue(check['requires_owner_confirmation'])

    def test_missing_fields_and_discount_do_not_infer_observed_values(self):
        check = validate_transaction(self.record(quantity=None, suggested_quantity=3))
        self.assertEqual(check['status'], 'insufficient_observed_fields')
        self.assertIsNone(check['computed_transaction_amount'])
        check = validate_transaction(self.record(discount='0.02', line_total='0.28'))
        self.assertEqual(check['status'], 'adjustment_unverified')
        self.assertIsNone(check['computed_transaction_amount'])
        self.assertEqual(check['gross_assuming_purchase_unit_basis'], '0.30')

    def test_price_basis_requires_evidence(self):
        for unit, size in [('BOX', 12), ('CARTON', 24), ('SET', None), ('PAIR', 2), ('DOZEN', 12)]:
            with self.subTest(unit=unit):
                row = self.record(unit=unit, units_per_package=size, stock_quantity=36)
                self.assertIsNone(row['stock_quantity'])
                self.assertEqual(row['package_quantity'], 3)
                self.assertEqual(row['cost_basis'], 'unverified')
                check = validate_transaction(row)
                self.assertEqual(check['status'], 'consistent_under_assumption')
                self.assertIsNone(check['computed_transaction_amount'])

    def test_pieces_and_verified_legacy_rule_and_returns(self):
        self.assertEqual(self.record()['stock_quantity'], 3)
        self.assertEqual(self.record(units_per_package=1, supplier_quantity_rule_applied=True)
                         ['stock_conversion'], 'verified_supplier_rule')
        self.assertIsNone(self.record(transaction_type='return')['stock_quantity'])
        self.assertIsNone(self.record(stock_quantity=36)['stock_quantity'])

    def test_competing_packages_and_missing_purchase_count(self):
        data = invoice_document()
        data['regions'][5]['text'] = 'OIL 6*1L OR 12*1L'
        one = process_ocr(data, 'fixture.json', setup_recognition())['items'][0]
        self.assertIsNone(one['units_per_package'])
        self.assertIsNone(one['stock_quantity'])
        self.assertTrue(any('Multiple package sizes' in r for r in one['review_reasons']))


class RecoveryTests(unittest.TestCase):
    def test_monetary_votes_separate_punctuation_and_conflicting_values(self):
        self.assertIsNone(monetary_consensus(readings('2.810.00'))['strict_value'])
        self.assertEqual(monetary_consensus(readings('2.810.00'))['proposed_value'], '2810.00')
        self.assertTrue(monetary_consensus(readings('2,810.00') + readings('2,810.01'))['ambiguous'])
        self.assertIsNone(monetary_consensus(readings('2,810.00', clean=False))['proposed_value'])

    def test_merged_invoice_crop_splits_at_supported_identifier_without_rewriting_specs(self):
        raw = 'OIL 15W40 A4251.050.00 9 2,100.00'
        crop = readings('0IL 15W40 A425')
        self.assertEqual(crop_supported_description_prefix(raw, crop), 'OIL 15W40 A425')
        self.assertIsNone(crop_supported_description_prefix(raw, crop[:1]))
        self.assertIsNone(crop_supported_description_prefix('OIL 15W40 A425X 9 2100.00', crop))

    def test_conflicting_invoice_amount_stays_null_and_crops_suggest_independently(self):
        row = {
            'row_id': 1, 'transaction_evidence': {'printed_gross': '20.00', 'adjacent_amount': {'parsed_value': '0.00'}},
            'unit_cost': None, 'line_total': '29.00', 'quantity': None, 'unit': 'BOX',
            'source_regions': {'raw_description': [1], 'unit_cost': [], 'line_total': [2]},
            'raw_description': 'OIL', 'warnings': [],
        }
        extracted = {'layout_extraction_evidence': {'repeated_right_amount_lanes': True}, 'items': [row]}
        recover_invoice_fields(extracted, {'candidates': {'purchase/1/unit_cost': readings('10.00'),
                                                          'purchase/1/line_total': readings('29.00')}})
        self.assertIsNone(row['line_total'])
        self.assertIsNone(row.get('suggested_line_total'))
        self.assertEqual(row['unit_cost'], '10.00')
        self.assertEqual(row['transaction_evidence']['competing_line_totals']['gross'], '20.00')

    def test_footer_crop_recovery_keeps_original_match_status(self):
        poly = [[250, 35], [315, 33], [316, 51], [250, 53]]
        regions = footer_regions(('SUBTOTAL', 4, 43, 70), ('929.00', 250, 35, 66))
        regions[1]['polygon'] = poly
        footer = validate_thermal_footer(regions, {'total_products': 1, 'total_quantity': 1, 'total_amount': '1929.00'}, True)
        request = footer_crop_requests({'footer_validation': footer}, regions)
        self.assertEqual(len(request), 2)
        self.assertEqual(request[0]['source_region_ids'], [2])
        attach_footer_recovery(footer, {'candidates': {'footer/subtotal': readings('1,929.00')}})
        field = footer['fields']['subtotal']
        self.assertEqual((field['raw_value'], field['parsed_value'], field['recovered_printed_value']),
                         ('929.00', '929.00', '1929.00'))
        self.assertEqual(footer['status'], 'needs_review')

    def test_conflicting_fused_unit_cost_cannot_populate_observed_or_suggested_price(self):
        item = {
            'row_id': 1, 'raw_description': 'OIL 15W40 A4251.050.00 9 2,100.00',
            'transaction_evidence': {'printed_gross': '2100.00', 'adjacent_amount': {'parsed_value': '0.00'}},
            'unit_cost': None, 'line_total': '2100.00', 'quantity': None, 'unit': 'CARTON',
            'source_regions': {'raw_description': [1], 'unit_cost': [], 'line_total': [2]},
            'warnings': [],
        }
        result = {'layout_extraction_evidence': {'repeated_right_amount_lanes': True}, 'items': [item]}
        recovered = {'purchase/1/description': readings('OIL 15W40 A425'),
                     'purchase/1/unit_cost': readings('1,050.05')}
        recover_invoice_fields(result, {'candidates': recovered})
        self.assertIsNone(item['unit_cost'])
        self.assertIsNone(item['suggested_unit_cost'])
        self.assertEqual(item['transaction_evidence']['competing_unit_costs']['merged_original'], '1050.00')

    def test_explicit_additional_vat_reconciles_after_observed_discount(self):
        totals = {'total_products': 1, 'total_quantity': 1, 'total_amount': '100.00'}
        footer = validate_thermal_footer(footer_regions(
            ('SUBTOTAL 100.00', 5, 14, 120), ('DISCOUNT 10.00', 5, 40, 120),
            ('PLUS VAT AMOUNT 10.80', 5, 66, 164), ('AMOUNT DUE 100.80', 5, 92, 160)),
            totals, True)
        self.assertEqual(footer['fields']['amount_due']['status'], 'matched')
        self.assertEqual(footer['reconciliation']['amount_due']['additional_vat_observed'], '10.80')

    def test_footer_competing_associations_kept(self):
        regions = footer_regions(('SUBTOTAL', 4, 43, 70), ('929.00', 250, 41, 66), ('930.00', 250, 45, 66))
        footer = validate_thermal_footer(regions, {'total_products': 1, 'total_quantity': 1, 'total_amount': '1929.00'}, True)
        field = footer['fields']['subtotal']
        self.assertEqual(field['status'], 'ambiguous')
        self.assertTrue(field['association_candidates'])
        self.assertIsNone(field['parsed_value'])

    def test_live_crop_audit_rejects_changed_crop_source_and_geometry(self):
        class Model:
            def predict(self, paths, batch_size):
                return [{'input_path': path, 'rec_text': '12.34', 'rec_score': .95} for path in paths]

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            image = base / 'receipt.png'
            ocr = base / 'ocr.json'
            Image.new('RGB', (280, 100), 'white').save(image)
            data = ocr_document(ocr_region(1, '12.34', 30, 15, width=128, height=24))
            data['image_path'] = str(image)
            write_json(ocr, data)
            request = crop_window('footer/test', 'test', [1], 25, 162, 25, 24, 0, 'amount')
            report = run_crop_requests(data, ocr, [request], base / 'cropped', Model())
            cache = base / 'cropped' / 'field_recovery.json'
            write_json(cache, report)
            self.assertEqual(load_crop_evidence(cache, data, ocr, [request]), report)
            with self.assertRaisesRegex(ValueError, 'Stale field'):
                load_crop_evidence(cache, data, ocr, [dict(request, variant='changed')])
            Path(report['candidates']['footer/test'][0]['image_path']).write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'Stale or missing crop'):
                load_crop_evidence(cache, data, ocr, [request])
            ocr.write_text('{}', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'Stale field'):
                load_crop_evidence(cache, data, ocr, [request])


class ReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.knowledge = setup_recognition()

    def test_review_ids_are_stable_and_unresolved_fields_have_provenance(self):
        data = invoice_document()
        data['image_path'] = 'fixture.png'
        first = process_ocr(data, 'fixture.json', self.knowledge)
        second = process_ocr(data, 'fixture.json', self.knowledge)
        self.assertEqual(first['review_requests'], second['review_requests'])
        ids = [r['review_id'] for r in first['review_requests']]
        self.assertEqual(len(ids), len(set(ids)))
        reviews = [r for r in first['review_requests'] if r['kind'] == 'transaction_fields']
        self.assertTrue(any('quantity' in r['fields'] for r in reviews))
        self.assertTrue(all(r['ocr_evidence'] and r['image_path'] and r['record_id'] for r in reviews))
        self.assertTrue(all(r['requires_owner_confirmation'] for r in first['review_requests']))

    def test_unicode_signed_return_is_not_a_purchase(self):
        data = thermal_document()
        data['regions'].append(ocr_region(30, '\u22122 PC', 510, 46, confidence=.4))
        result = process_ocr(data, 'fixture.json', self.knowledge)
        self.assertEqual(result['items'], [])
        request = next(r for r in result['review_requests'] if r['kind'] == 'unresolved_return')
        self.assertEqual(request['source_region_ids'], [30])
        self.assertEqual(request['ocr_evidence'][0]['text'], '\u22122 PC')

    def test_legacy_unresolved_field_maps_keep_original_regions(self):
        unresolved = {'row_id': 7, 'source_regions': {'quantity': [38], 'unit_cost': [44, 45]}}
        self.assertEqual(region_ids_in(unresolved), {38, 44, 45})

    def test_handwritten_groups_have_source_regions(self):
        doc = ocr_document(ocr_region(1, 'ORDER SLIP', 12, 2), ocr_region(2, 'unclear', 12, 55))
        doc['image_path'] = 'fixture.png'
        result = process_ocr(doc, 'fixture.json', self.knowledge)
        self.assertEqual(result['items'], [])
        entries = [r for r in result['review_requests'] if r['kind'] == 'handwriting']
        self.assertTrue(entries)
        self.assertTrue(all(r['ocr_evidence'] and r['fields'] == ['transcription'] for r in entries))


if __name__ == '__main__':
    unittest.main()

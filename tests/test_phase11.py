"""Phase 11 regression tests with synthetic OCR and crop geometry."""
import sys
import tempfile
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from invoice_extractor import extract_invoice, invoice_header
from layout_router import detect_layout
from ocr_candidate_selector import select_retry
from receipt_io import ROOT, file_digest, read_json, write_json
from receipt_pipeline import process_ocr, run_extractor, setup_recognition
from receipt_recognition import load_retry_index
from region_recovery import crop_description
from row_detector import prepare_regions
from thermal_footer import validate_thermal_footer


def ocr_region(rid, text, x, y, width=62, height=16, confidence=.96, polygon=None):
    return {
        'region_id': rid, 'text': text, 'bounding_box': [x, y, x + width, y + height],
        'polygon': polygon, 'confidence': confidence,
    }


def ocr_document(*regions):
    return {'receipt_id': 'fixture', 'regions': list(regions)}


def invoice_document():
    return ocr_document(
        ocr_region(1, 'Item Description/Nature of Service', 90, 30, 210),
        ocr_region(2, 'Quantity', 330, 30),
        ocr_region(3, 'Unit Price', 430, 30),
        ocr_region(4, 'Amount', 570, 30),
        ocr_region(5, 'BOX', 25, 70, 35),
        ocr_region(6, 'MOTOR OIL 6*1L', 101, 70, 176),
        ocr_region(7, '2', 343, 70, 17),
        ocr_region(8, '60.00', 440, 70),
        ocr_region(9, '120.00', 579, 70),
        ocr_region(10, 'SET', 25, 107, 35),
        ocr_region(11, 'CLUTCH PLATE', 101, 107, 176),
        ocr_region(12, '25.00', 440, 107),
        ocr_region(13, '50.00', 579, 107),
        ocr_region(14, 'Sub Total', 103, 148),
        ocr_region(15, '170.00', 579, 148),
        ocr_region(16, '10W-40', 275, 77, 42),
    )


def thermal_document():
    return ocr_document(
        ocr_region(1, 'DESCRIPTION', 4, 15, 100),
        ocr_region(2, 'PRICE', 240, 15),
        ocr_region(3, 'AMOUNT', 360, 15),
        ocr_region(4, 'CHAIN GUIDE MIO', 5, 46, 150),
        ocr_region(5, '2PC', 114, 67),
        ocr_region(6, '12.50', 240, 67),
        ocr_region(7, '25.00', 360, 67),
        ocr_region(8, 'ITEM=1', 5, 94),
        ocr_region(9, 'QTY=2', 114, 94),
        ocr_region(10, 'SUBTOTAL 25.00', 5, 123, 130),
        ocr_region(11, 'TOTAL DISCOUNT 0.00', 5, 149, 160),
        ocr_region(12, 'AMOUNT DUE 25.00', 5, 175, 148),
    )


def footer_regions(*specs):
    return [
        dict(ocr_region(i, text, x, y, width), x=x + width / 2, y=y + 8, height=16)
        for i, (text, x, y, width) in enumerate(specs, 1)
    ]


class CropTests(unittest.TestCase):
    def test_rectification_masks_intersecting_neighbor(self):
        im = Image.new('RGB', (220, 110), 'white')
        draw = ImageDraw.Draw(im)
        draw.rectangle((143, 61, 175, 85), fill='black')
        polygon = [[24, 38], [179, 23], [181, 59], [25, 75]]
        region = ocr_region(1, 'CHAIN GUIDE', 24, 23, 157, 52, polygon=polygon[::-1])
        neighbor = ocr_region(2, '93.00', 143, 61, 32, 24)
        crop, proof = crop_description(im, region, [region, neighbor])
        self.assertEqual(proof['method'], 'perspective')
        self.assertEqual(proof['masked_neighbors'], [{'region_id': 2, 'text': '93.00'}])
        self.assertGreater(crop.width, crop.height)
        self.assertTrue(proof['spatially_clean'])
        self.assertEqual(crop.getextrema(), ((255, 255),) * 3)

    def test_long_edges_are_aligned_after_rotation(self):
        im = Image.new('RGB', (260, 115), 'white')
        polygon = [[15, 10], [220, 51], [215, 73], [10, 32]]
        region = ocr_region(1, 'LONG THIN TEXT LINE', 10, 10, 210, 63, polygon=polygon)
        crop, proof = crop_description(im, region)
        self.assertEqual(proof['method'], 'perspective')
        self.assertGreater(crop.width / crop.height, 8)

    def test_invalid_polygon_uses_clipped_rectangle(self):
        im = Image.new('RGB', (100, 60))
        malformed = ocr_region(1, 'TEXT', 1, 0, polygon=[[1, 0]] * 4)
        crop, proof = crop_description(im, malformed)
        self.assertEqual(proof['method'], 'rectangle_fallback')
        self.assertEqual(proof['crop_box'][:2], [0, 0])
        self.assertGreater(crop.width, 62)

    def test_out_of_image_and_degenerate_box(self):
        im = Image.new('RGB', (100, 60))
        for x, width in ((1000, 10), (5, 0)):
            with self.subTest(x=x, width=width), self.assertRaises(ValueError):
                crop_description(im, ocr_region(1, 'TEXT', x, 4, width))

    def test_substantial_overlap_is_not_clean(self):
        im = Image.new('RGB', (100, 60))
        first = ocr_region(1, 'TEXT', 10, 10, 70, 26)
        other = ocr_region(2, 'MORE', 26, 15, 40, 15)
        _, proof = crop_description(im, first, [other])
        self.assertFalse(proof['spatially_clean'])
        self.assertEqual(proof['masked_neighbors'], [])


class FooterTests(unittest.TestCase):
    totals = {'total_products': 7, 'total_quantity': 34, 'total_amount': '1929.00'}

    def test_suggested_missing_digit_stays_a_mismatch(self):
        regions = footer_regions(('ITEM=7', 6, 5, 40), ('QTY=34', 100, 5, 48),
                                 ('SUBTOTAL', 6, 43, 80), ('929.00', 220, 37, 64),
                                 ('TOTAL DISCOUNT 0.00', 6, 69, 149),
                                 ('AMOUNT DUE', 6, 97, 100), ('1.929.00', 220, 92, 65))
        result = validate_thermal_footer(regions, self.totals, True)
        subtotal = result['fields']['subtotal']
        self.assertEqual((subtotal['raw_value'], subtotal['parsed_value'], subtotal['suggested_value']),
                         ('929.00', '929.00', '1929.00'))
        self.assertEqual(subtotal['status'], 'mismatch')
        self.assertEqual(result['fields']['amount_due']['status'], 'unparsed')
        self.assertIsNone(result['fields']['amount_due']['parsed_value'])
        self.assertEqual(result['status'], 'needs_review')

    def test_parsed_counts_and_unique_footer_values_validate(self):
        regions = footer_regions(('ITEM=', 5, 12, 45), ('7', 96, 10, 12),
                                 ('QTY=34', 5, 35, 55), ('SUBTOTAL 1,929.00', 5, 58, 150),
                                 ('DISCOUNT 0.00', 5, 81, 115), ('AMOUNT DUE 1,929.00', 5, 104, 166))
        result = validate_thermal_footer(regions, self.totals, True)
        self.assertEqual(result['status'], 'validated')
        self.assertEqual(result['fields']['subtotal']['parsed_value'], '1929.00')

    def test_malformed_digits_remain_unparsed_and_spatially_linked(self):
        regions = footer_regions(('SUBTOTAL', 6, 43, 80), ('1,929.OO', 220, 37, 64))
        field = validate_thermal_footer(regions, self.totals, True)['fields']['subtotal']
        self.assertEqual(field['raw_value'], '1,929.OO')
        self.assertIsNone(field['parsed_value'])
        self.assertIsNone(field['suggested_value'])
        self.assertEqual(field['status'], 'unparsed')

    def test_duplicate_labels_are_ambiguous(self):
        regions = footer_regions(('SUBTOTAL 1,929.00', 5, 58, 150), ('SUBTOTAL 929.00', 5, 81, 140))
        result = validate_thermal_footer(regions, self.totals, True)
        field = result['fields']['subtotal']
        self.assertEqual(field['status'], 'ambiguous')
        self.assertEqual(len(field['alternatives']), 2)
        self.assertIsNone(field['computed_reference'])

    def test_incomplete_body_cannot_validate_totals(self):
        regions = footer_regions(('SUBTOTAL 1929.00', 5, 58, 150))
        field = validate_thermal_footer(regions, self.totals, False)['fields']['subtotal']
        self.assertEqual(field['status'], 'parsed')
        self.assertIsNone(field['computed_reference'])


class ExtractionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.knowledge = setup_recognition()

    def test_thermal_contract_and_footer(self):
        record = process_ocr(thermal_document(), 'fixture.json', self.knowledge)
        self.assertEqual(record['layout'], 'thermal_two_line')
        self.assertEqual(record['items'][0]['line_total'], '25.00')
        self.assertEqual(record['footer_validation_status'], 'validated')
        self.assertTrue(record['requires_owner_confirmation'])
        self.assertEqual(record['items'][0]['classification'], 'REVIEW')
        self.assertTrue(record['items'][0]['catalog_candidates'])
        self.assertEqual(record['purchase_totals']['observed_quantity_rows'], 1)
        contract = read_json(ROOT / 'schemas/receipt_output_schema.json')
        with tempfile.TemporaryDirectory() as folder:
            saved = Path(folder) / 'receipt.json'
            write_json(saved, record)
            Draft202012Validator(contract).validate(read_json(saved))

    def test_complex_invoice_keeps_package_and_stock_separate(self):
        data = invoice_document()
        regions = prepare_regions(data['regions'])
        items = extract_invoice(data, regions, invoice_header(regions))['items']
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]['raw_description'], 'MOTOR OIL 6*1L 10W-40')
        self.assertEqual(items[0]['unit_cost'], '60.00')
        self.assertEqual((items[0]['quantity'], items[0]['package_quantity'], items[0]['units_per_package']),
                         (2, 2, 6))
        self.assertIsNone(items[0]['stock_quantity'])
        self.assertEqual(items[1]['unit'], 'SET')
        self.assertIsNone(items[1]['quantity'])
        self.assertIsNone(items[1]['suggested_quantity'])
        totals = process_ocr(data, 'fixture.json', self.knowledge)['purchase_totals']
        self.assertIsNone(totals['total_quantity'])
        self.assertEqual(totals['observed_quantity_sum'], 2)

    def test_merged_header_geometry_retains_shared_source(self):
        data = invoice_document()
        data['regions'] = [data['regions'][0], ocr_region(4, 'Quantity  Unit Price  Amount', 320, 30, 290)
                           ] + data['regions'][4:]
        regions = prepare_regions(data['regions'])
        header = invoice_header(regions)
        self.assertEqual({header[name]['region_id'] for name in ('quantity', 'unit_cost', 'line_total')}, {4})
        result = extract_invoice(data, regions, header)
        self.assertEqual(set(result['layout_extraction_evidence']['merged_header_fields']),
                         {'quantity', 'unit_cost', 'line_total'})
        self.assertEqual(len(result['items']), 2)

    def test_handwritten_keeps_review_groups(self):
        data = invoice_document()
        data['regions'] = [ocr_region(40, 'Order Slip', 6, 4)] + data['regions'][4:]
        result = process_ocr(data, 'fixture.json', self.knowledge)
        self.assertEqual(result['layout'], 'handwritten_order_slip')
        self.assertFalse(result['items'])
        self.assertTrue(result['unresolved_rows'])
        self.assertIsNone(result['purchase_totals'])

    def test_conflicting_layouts_abstain(self):
        thermal = thermal_document()['regions']
        invoice = [dict(r, region_id=r['region_id'] + 50,
                        bounding_box=[r['bounding_box'][0], r['bounding_box'][1] + 300,
                                      r['bounding_box'][2], r['bounding_box'][3] + 300])
                   for r in invoice_document()['regions']]
        decision, _ = detect_layout(prepare_regions(thermal + invoice))
        self.assertTrue(decision['ambiguous'])
        self.assertEqual(decision['layout'], 'unsupported')

    def test_unsupported_and_malformed_ocr(self):
        malformed = ocr_region(1, 'X', 3, 5, width=-1)
        data = ocr_document(malformed, None)
        result = run_extractor(data, 'fixture.json')
        self.assertEqual(result['layout'], 'unsupported')
        self.assertEqual(len(result['discarded_ocr_regions']), 2)
        self.assertFalse(result['items'])
        with self.assertRaisesRegex(ValueError, 'Duplicate OCR region ID'):
            run_extractor(ocr_document(malformed, malformed), 'fixture.json')

    def test_unscoped_returns_and_signed_amounts_require_review(self):
        data = thermal_document()
        for value in ('Return:', '-2 PC', '(25.00)', 'CREDIT NOTE'):
            with self.subTest(value=value):
                trial = dict(data, regions=data['regions'] + [ocr_region(31, value, 510, 46)])
                result = run_extractor(trial, 'fixture.json')
                self.assertEqual(result['layout'], 'thermal_two_line')
                self.assertFalse(result['items'])
                self.assertEqual(result['possible_return_region_ids'], [31])

    def test_scoped_returns_never_classify_as_purchases(self):
        regions = []
        for rid, (text, x, y) in enumerate(
            [('QTY', 10, 24), ('DESCRIPTION', 115, 24), ('UNIT PRICE', 280, 24), ('AMOUNT', 415, 24),
             ('1', 10, 51), ('CHAIN GUIDE', 115, 51), ('22.00', 280, 51), ('22.00', 415, 51),
             ('Return No', 10, 82), ('QTY', 10, 109), ('DESCRIPTION', 115, 109),
             ('UNIT PRICE', 280, 109), ('AMOUNT', 415, 109), ('1', 10, 138),
             ('CHAIN GUIDE', 115, 138), ('22.00', 280, 138), ('22.00', 415, 138),
             ('Sub Total', 10, 168), ('Return', 10, 196)], 1
        ):
            regions.append(ocr_region(rid, text, x, y, 96 if x == 115 else 60))
        result = process_ocr(ocr_document(*regions), 'fixture.json', self.knowledge)
        self.assertEqual(result['layout'], 'tabular')
        self.assertEqual(len(result['items']), 1)
        self.assertEqual(len(result['returns']), 1)
        self.assertIsNone(result['returns'][0]['classification'])
        self.assertEqual(result['returns'][0]['transaction_type'], 'return')
        self.assertEqual(result['calculated_net_total'], '0.00')


class RetryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.knowledge = setup_recognition()

    def compare(self, readings, source_id=2, method='perspective', original='CHAIN GUIDE HIO SOUL125'):
        prepared, vocabulary, profiles, _ = self.knowledge
        item = {'raw_description': original, 'source_regions': {'raw_description': [2]}}
        variants = [{'text': text, 'spatially_clean': clean, 'variant': kind, 'confidence': .98}
                    for text, clean, kind in readings]
        retry = {'transaction_type': 'purchase', 'original_description': original,
                 'region_results': [{'region_id': source_id, 'original_text': original, 'original_confidence': .86,
                                     'crop_provenance': {'method': method, 'source_region_id': source_id},
                                     'candidates': variants}]}
        return select_retry(item, retry, prepared, vocabulary, profiles, None)[1]

    def test_model_recovery_requires_aligned_agreement(self):
        text = 'CHAIN GUIDE MIO SOUL125'
        self.assertTrue(self.compare([(text, True, 'original'), (text, True, 'enhanced')])['changed'])
        self.assertFalse(self.compare([(text, True, 'original')])['changed'])
        self.assertFalse(self.compare([(text, True, 'original'), (text, True, 'original')])['changed'])
        self.assertFalse(self.compare([(text, True, 'original'), (text, False, 'enhanced')])['changed'])
        self.assertFalse(self.compare([(text, True, 'original'), (text, True, 'enhanced')], source_id=3)['changed'])
        self.assertFalse(self.compare([(text, True, 'original'), (text, True, 'enhanced')],
                                      method='rectangle_fallback')['changed'])

    def test_retry_preserves_numeric_specifications(self):
        text = 'CHAIN GUIDE MIO SOUL125'
        audit = self.compare([(text, True, 'original'), (text, True, 'enhanced')],
                             original='CHAIN GUIDE HIO SOUL135')
        self.assertFalse(audit['changed'])
        self.assertTrue(all(c['reason'] == 'Would change observed digits' for c in audit['candidates']))

    def test_retry_fingerprint_mismatch_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            ocr = directory / 'ocr.json'
            image = directory / 'image.png'
            ocr.write_text('{}', encoding='utf-8')
            image.write_bytes(b'receipt')
            data = {'ocr_source': str(ocr), 'image_path': str(image)}
            retry = dict(data, receipt_id='fixture', products=[], ocr_sha256=file_digest(ocr),
                         image_sha256=file_digest(image))
            write_json(directory / 'fixture_description_retry.json', retry)
            self.assertEqual(load_retry_index('fixture', data, directory), {})
            ocr.write_text('{"stale": true}', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'evidence is stale'):
                load_retry_index('fixture', data, directory)


if __name__ == '__main__':
    unittest.main()

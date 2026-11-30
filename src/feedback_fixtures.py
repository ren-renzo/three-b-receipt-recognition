"""Deterministic synthetic receipt artifacts for feedback workflow evaluation."""
from pathlib import Path

from PIL import Image, ImageDraw

from owner_feedback.repository import digest
from receipt_io import write_json
from receipt_pipeline import process_ocr


def region(rid, text, x, y, width=65, height=18):
    return {'region_id': rid, 'text': text, 'bounding_box': [x, y, x + width, y + height],
            'polygon': [[x, y], [x + width, y], [x + width, y + height], [x, y + height]],
            'confidence': .97}


def synthetic_receipt(directory, receipt_id, knowledge, *, description='CHAIN GUIDE HIO SOUL125',
                      printed='CHAIN GUIDE MIO SOUL125', handwritten=False, profile=None):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    if handwritten:
        regions = [region(1, 'ORDER SLIP', 40, 15, 110), region(2, 'QTY', 15, 44),
                   region(3, 'DESCRIPTION', 105, 44), region(4, 'UNIT PRICE', 280, 44),
                   region(5, 'AMOUNT', 380, 44), region(6, description, 80, 84, 190)]
        target = 6
    else:
        regions = [region(1, 'DESCRIPTION', 15, 18, 100), region(2, 'PRICE', 260, 18),
                   region(3, 'AMOUNT', 380, 18), region(4, description, 15, 48, 185),
                   region(5, '2PC', 125, 73), region(6, '12.50', 260, 73), region(7, '25.00', 380, 73),
                   region(8, 'ITEM=1', 8, 108), region(9, 'QTY=2', 120, 108),
                   region(10, 'SUBTOTAL 25.00', 8, 135, 130),
                   region(11, 'TOTAL DISCOUNT 0.00', 8, 160, 160),
                   region(12, 'AMOUNT DUE 25.00', 8, 185, 135)]
        target = 4
    image_path = (directory / f'{receipt_id}.png').resolve()
    ocr_path = (directory / f'{receipt_id}_ocr.json').resolve()
    extraction_path = (directory / f'{receipt_id}_extraction.json').resolve()
    image = Image.new('RGB', (510, 235), 'white')
    drawer = ImageDraw.Draw(image)
    for line in regions:
        x, y, _, _ = line['bounding_box']
        drawer.text((x + 3, y + 4), printed if line['region_id'] == target else line['text'], fill='black')
    drawer.text((350, 220), receipt_id, fill='black')
    # Give each distinct fixture an independently positioned label.
    x, y, _, _ = regions[target - 1]['bounding_box']
    seed = int(digest(receipt_id)[:8], 16)
    drawer.rectangle(regions[target - 1]['bounding_box'], fill='white')
    drawer.text((x + 2 + seed % 17, y + 1 + (seed // 17) % 6), printed, fill='black')
    image.save(image_path)
    data = {'receipt_id': receipt_id, 'image_path': str(image_path), 'regions': regions}
    write_json(ocr_path, data)
    extraction = process_ocr(data, ocr_path, knowledge, supplier_profile=profile)
    write_json(extraction_path, extraction)
    return data, extraction, extraction_path, target


def synthetic_decision(receipt_id, registration, request, event_id, fields=None, action='CORRECT', expected_revision=0,
                       learning=None, training=None):
    result = {
        'schema_version': '1.0', 'event_id': event_id, 'receipt_id': receipt_id,
        'extraction_fingerprint': registration['extraction_fingerprint'], 'review_id': request['review_id'],
        'expected_revision': expected_revision, 'reviewer': 'synthetic-fixture', 'action': action,
        'reason': 'Synthetic fixture for evaluating the feedback workflow',
    }
    if fields is not None:
        result['fields'] = {field: {'source': 'corrected', 'value': value} for field, value in fields.items()}
    if learning:
        result['learning'] = learning
    if training:
        result['training'] = {'region_id': training, 'exact_visible_text': True}
    return result

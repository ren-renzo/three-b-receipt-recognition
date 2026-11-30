"""Identify receipt structures using OCR evidence independent of supplier identity."""
import re

from rapidfuzz.distance import Levenshtein

from column_detector import find_header_row
from invoice_extractor import invoice_header
from row_detector import group_rows
from thermal_extractor import thermal_header, QTY

TABULAR = {'tabular', 'delivery_receipt', 'quotation'}
RETURN_SIGNAL = re.compile(
    r'\b(?:RETURN\s+(?:NO\.?|NUMBER|ITEMS|RECEIPT|AUTHORIZATION|TRANSACTION)|'
    r'CREDIT\s+(?:NOTE|MEMO)|REFUND)\b', re.I)


def detect_layout(regions):
    rows = group_rows(regions)
    candidates = []
    inputs = {}

    def offer(layout, score, evidence, **context):
        candidates.append({'layout': layout, 'score': score, 'evidence': evidence})
        inputs[layout] = context

    header = None
    try:
        row, fields = find_header_row(rows)
        height = max(r['height'] for r in row['regions'])
        header = dict(row, fields=fields, height=height)
    except ValueError:
        pass

    upper = [r for r in regions if not header or r['y_center'] < header['y_center']]
    order_title = next((r for r in upper if re.fullmatch(r'(?:HANDWRITTEN )?ORDER SLIP', r['text'], re.I)), None)
    if order_title:
        offer('handwritten_order_slip', .96 if header else .79,
              [{'signal': 'Order-slip form title', 'region_ids': [order_title['region_id']]}],
              header=header)

    if invoice := invoice_header(regions):
        offer('complex_sales_invoice', .94,
              [{'signal': 'Combined description heading with distinct quantity, unit-price and amount headings',
                'region_ids': [r['region_id'] for r in invoice.values()]}], columns=invoice)

    if thermal := thermal_header(regions):
        columns, start, end, _ = thermal
        descriptions, price, amount = columns
        body_qty = [r for r in regions if start < r['y_center'] < end and QTY.fullmatch(r['text'])
                    and r['x_center'] < price['x_center']]
        totals = [r for r in regions if start < r['y_center'] < end and r['x_center'] > price['x_center']
                  and re.fullmatch(r'[0-9,]+\.[0-9]{2}', r['text'])]
        if body_qty and any(abs(q['y_center'] - t['y_center']) <= q['height']
                            for q in body_qty for t in totals):
            offer('thermal_two_line', .92,
                  [{'signal': 'Description, price and amount headings with separate indented quantities',
                    'region_ids': [descriptions['region_id'], price['region_id'], amount['region_id']]
                                  + [r['region_id'] for r in body_qty]}])

    if header and not order_title:
        layout = 'tabular'
        evidence = [{'signal': 'Aligned quantity, description and monetary headings',
                     'region_ids': [r['region_id'] for r in header['regions']]}]
        for region in upper:
            title = region['text'].strip().upper()
            if title == 'DELIVERY RECEIPT':
                layout = 'delivery_receipt'
            elif any(Levenshtein.normalized_similarity(title, expected) >= .77 for expected in
                     ('QUOTATION', 'QUOTATION SLIP', 'SALES QUOTATION')):
                layout = 'quotation'
            else:
                continue
            evidence.append({'signal': 'Document title', 'region_ids': [region['region_id']]})
            break
        offer(layout, .84 if not invoice else .77, evidence)

    candidates.sort(key=lambda c: c['score'], reverse=True)
    top = candidates[0] if candidates else None
    ambiguous = len(candidates) > 1 and top['score'] - candidates[1]['score'] < .08
    selected = top['layout'] if top and not ambiguous else 'unsupported'
    return {
        'layout': selected, 'score': top['score'] if selected != 'unsupported' else 0,
        'ambiguous': ambiguous, 'candidates': candidates,
        'reason': 'Conflicting layout evidence' if ambiguous else 'No supported structure detected' if not top else None,
    }, inputs.get(selected, {})

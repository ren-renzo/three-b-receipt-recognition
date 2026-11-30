"""Manually review handwritten forms while retaining structured OCR evidence."""
from row_detector import group_rows
from tabular_extractor import is_return_header


def review_handwritten(data, regions, header):
    body = [r for r in regions if not header or r['y_center'] > header['y_center']]
    groups = []
    for row in group_rows(body):
        group = {
            'reason': 'Verify handwriting, quantity, and money against source image',
            'row_id': row['row_id'],
            'text': row['text'],
            'regions': row['regions'],
        }
        if not header:
            group['kind'] = 'unassigned'
        elif is_return_header(row):
            group['kind'] = 'possible_return_section'
        else:
            desc_column = header['fields']['raw_description']['bounding_box']
            price_column = header['fields'].get('unit_cost', header['fields']['line_total'])['x_center']
            description = [r for r in row['regions'] if (desc_column[0] - header['height'] <= r['x_center'] <
                                                          (desc_column[2] + price_column) / 2)
                           and any(c.isalpha() for c in r['text'])]
            group['kind'] = 'possible_item' if description else 'possible_total_or_adjustment'
            group['description_region_ids'] = [r['region_id'] for r in description]
        groups.append(group)
    return {
        'receipt_id': data['receipt_id'], 'items': [], 'returns': [],
        'unresolved_rows': groups, 'unresolved_return_rows': [],
        'footer_validation_status': 'manual_review',
        'layout_extraction_evidence': {'status': 'manual_review', 'review_groups': len(groups)},
    }

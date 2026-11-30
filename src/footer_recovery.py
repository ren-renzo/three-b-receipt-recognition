"""Bounded footer OCR retries that preserve original printed evidence."""
from field_recovery import crop_window, monetary_consensus
from region_recovery import quadrilateral


def footer_crop_requests(result, source):
    footer = result.get('footer_validation') or {}
    by_id = {r['region_id']: r for r in source if isinstance(r, dict) and type(r.get('region_id')) is int}
    requests = []
    for field, entry in footer.get('fields', {}).items():
        # A merged label/value or an ambiguous association cannot safely
        # establish an amount-only crop from its original evidence.
        rid = entry.get('value_region_id')
        if (entry['status'] not in {'mismatch', 'unparsed'} or rid == entry.get('label_region_id')
                or rid not in by_id or field in {'item_count', 'total_quantity'}):
            continue
        value = by_id[rid]
        poly = quadrilateral(value)
        if poly is None:
            continue
        x1, y1, x2, y2 = value['bounding_box']
        height = y2 - y1
        dx = poly[1][0] - poly[0][0]
        slope = max(-.12, min(.12, (poly[1][1] - poly[0][1]) / dx))
        label_right = by_id[entry['label_region_id']]['bounding_box'][2]
        for factor in (.45, .90):
            left = max(x1 - height * factor, label_right + height * .30)
            if left >= x1:
                continue
            requests.append(crop_window(f'footer/{field}', field, [rid], left, x2 + height * .08,
                                        (y1+y2)/2, height * .83, slope, f'left_{factor}'))
    return requests


def attach_footer_recovery(footer, report):
    if not report or not footer:
        return
    for field, entry in footer['fields'].items():
        crops = report['candidates'].get(f'footer/{field}', [])
        if not crops:
            continue
        consensus = monetary_consensus(crops)
        entry['crop_candidates'] = crops
        entry['crop_consensus'] = consensus
        entry['recovered_printed_value'] = consensus['strict_value']
        entry['crop_suggested_value'] = consensus['proposed_value']
        entry['requires_owner_confirmation'] = True
        if entry['recovered_printed_value'] is not None:
            reference = entry['computed_reference']
            entry['crop_agrees_with_computed_reference'] = (
                entry['recovered_printed_value'] == reference if reference is not None else None)

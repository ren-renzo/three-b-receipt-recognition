"""Use receipt-wide column evidence to target merged invoice OCR."""
import re
from collections import defaultdict
from statistics import median

from field_recovery import crop_window, monetary_consensus
from receipt_values import money, money_suggestion
from transaction_validation import PACKAGE_UNITS

MONEY_SUFFIX = re.compile(r'(?<![\d.,])([0-9][0-9,.]*\.[0-9]{2})$')
POSSIBLE_MARK = re.compile(r'\s+\S*[\u00b0\u00ba\u2264\u2265]\S*$')


def key(item, field):
    return f"purchase/{item['row_id']}/{field}"


def invoice_crop_requests(result, source):
    audit = result.get('layout_extraction_evidence', {})
    if not audit.get('repeated_right_amount_lanes'):
        return []
    projection = audit['row_projection']
    height, slope = projection['height'], projection['slope']
    by_id = {r['region_id']: r for r in source if isinstance(r, dict) and type(r.get('region_id')) is int}
    items = result['items']
    reference_costs = [
        (item, by_id[cost[0]]) for item in items
        if (cost := item['source_regions']['unit_cost'])
        and cost[0] not in item['source_regions']['raw_description']
        and item['unit_cost'] is not None
    ]
    if len(reference_costs) < 2:
        return []
    price_right = median(r['bounding_box'][2] for _, r in reference_costs)
    # Estimate the lane from repeated single-field OCR. The printed quantity
    # heading on these forms is over a monetary lane, so it is not cropped.
    anchors = [by_id[item['transaction_evidence']['row_anchor_id']] for item in items]
    ink_height = median(min(r['bounding_box'][3] - r['bounding_box'][1], height * 1.15) for r in anchors)
    amount_height = min(ink_height, height) * .95

    def center_at(ref, x):
        a, b, c, d = ref['bounding_box']
        return (b+d)/2 + slope * (x - (a+c)/2)

    cost_shift = median(center_at(r, price_right) - center_at(by_id[item['transaction_evidence']['row_anchor_id']], price_right)
                        for item, r in reference_costs)
    requests = []
    for item, anchor in zip(items, anchors):
        ids = item['source_regions']
        evidence = item['transaction_evidence']
        described = [by_id[rid] for rid in ids['raw_description']]
        merged = [r for r in described if r['bounding_box'][2] > projection['description_edge']]
        anchor_id = anchor['region_id']
        # Keep the original cost when a distinct printed field was parsed.
        if merged and (item['unit_cost'] is None or set(ids['unit_cost']) & set(ids['raw_description'])):
            for width_factor in (4.30, 3.65):
                left = price_right - height * width_factor
                requests.append(crop_window(key(item, 'unit_cost'), 'unit_cost', ids['raw_description'] + [anchor_id],
                                            left, price_right + height * .32, center_at(anchor, left) + cost_shift,
                                            amount_height * (.78 if width_factor < 4 else 1), slope,
                                            f'lane_{width_factor}'))
        if ids['line_total']:
            amount = by_id[ids['line_total'][0]]
            x1,y1,x2,y2 = amount['bounding_box']
            for offset in (0, .10):
                left = x1 - height * offset
                requests.append(crop_window(key(item, 'line_total'), 'line_total', ids['line_total'] + [anchor_id],
                                            left, x2 + height * .13, (y1+y2)/2,
                                            min(y2-y1, amount_height * 1.12), slope, f'net_{offset}'))
        gross_id = evidence['gross_region_id']
        gross = by_id.get(gross_id)
        if gross:
            x1,y1,x2,y2 = gross['bounding_box']
            requests.append(crop_window(key(item, 'gross'), 'gross', [gross_id],
                                        x1-height*.10, x2+height*.10, (y1+y2)/2,
                                        min(y2-y1, amount_height * 1.12), slope, 'gross_field'))
        for fragment in merged:
            x1, y1, x2, y2 = fragment['bounding_box']
            if gross is None and x2 > projection['quantity_x']:
                # A merged polygon spans price lanes. Locate the apparent gross
                # lane using independently detected gross figures on other rows.
                peers = [by_id[i['transaction_evidence']['gross_region_id']] for i in items
                         if i['transaction_evidence']['gross_region_id'] in by_id]
                if len(peers) >= 2:
                    left = median(r['bounding_box'][0] for r in peers) - height * .18
                    right = median(r['bounding_box'][2] for r in peers) + height * .25
                    requests.append(crop_window(key(item, 'gross'), 'gross', [fragment['region_id'], anchor_id],
                                                left, right, center_at(anchor,left) + cost_shift,
                                                amount_height * .80, slope, 'gross_lane'))
            for fraction in (.24, .08):
                right = min(x2, price_right - height * (4 + fraction))
                if right - x1 > height * 4:
                    requests.append(crop_window(key(item, 'description'), 'description', [fragment['region_id']],
                                                x1, right, center_at(anchor,x1),
                                                ink_height, slope, f'description_{fragment["region_id"]}_{fraction}'))
    return requests


def normalize_suggested_money(text):
    return money(text) if money(text) is not None else money_suggestion(text)


def crop_supported_description_prefix(source_text, readings):
    """Use a repeated terminal identifier to locate a merged receipt field boundary."""
    tokens = defaultdict(set)
    for candidate in readings:
        if not candidate['spatially_clean'] or candidate['confidence'] < .84:
            continue
        match = re.search(r'\b([A-Z][0-9]{2,})$', candidate['text'].upper())
        if match:
            tokens[match[1]].add((candidate['variant'], candidate['preprocessing']))
    supported = [token for token, variants in tokens.items() if len(variants) >= 2]
    if len(supported) != 1:
        return None
    pattern = r'(?<![A-Z0-9])' + re.escape(supported[0]) + r'(?=[0-9]+[.,][0-9])'
    match = re.search(pattern, source_text, re.I)
    if not match:
        return None
    tail = source_text[match.end():]
    first, *rest = tail.split()
    if rest and normalize_suggested_money(first) is not None and MONEY_SUFFIX.search(tail):
        return source_text[:match.end()].rstrip()
    return None


def recover_invoice_fields(result, report):
    """Apply independently corroborated reads, retaining ambiguities and the full audit."""
    if not result.get('layout_extraction_evidence', {}).get('repeated_right_amount_lanes'):
        return
    candidates = report['candidates'] if report else {}
    for item in result['items']:
        evidence = item['transaction_evidence']
        recovered = {field: candidates[key(item, field)] for field in ('description', 'unit_cost', 'line_total', 'gross')
                     if key(item, field) in candidates}
        item['field_recovery'] = recovered
        votes = {field: monetary_consensus(recovered.get(field, []))
                 for field in ('unit_cost', 'line_total', 'gross')}
        evidence['crop_consensus'] = votes
        evidence['original_ocr_amounts'] = {f: item[f] for f in ('unit_cost', 'line_total')}
        adjustment = (evidence.get('adjacent_amount') or {}).get('parsed_value')
        gross_original = evidence['printed_gross']
        gross = votes['gross']['strict_value'] or gross_original or votes['gross']['proposed_value']
        source_text = item['raw_description']
        prefix = crop_supported_description_prefix(source_text, recovered.get('description', []))
        match = MONEY_SUFFIX.search(source_text)
        # A gross-lane crop can precede discovery of competing optical evidence.
        # Its original merged text may still contain an independently printed amount.
        if gross is None and match and any(c['variant'] == 'gross_lane' for c in recovered.get('gross', [])):
            gross_fragment = normalize_suggested_money(match[1])
            if gross_fragment is not None:
                evidence['merged_gross_candidate'] = format(gross_fragment, '.2f')
        if item['unit_cost'] is None:
            fused_cost = normalize_suggested_money(source_text[len(prefix):].split()[0]) if prefix else None
            proposed_cost = votes['unit_cost']['proposed_value']
            conflict = (fused_cost is not None and proposed_cost is not None
                        and format(fused_cost, '.2f') != proposed_cost)
            if conflict:
                evidence['competing_unit_costs'] = {'merged_original': format(fused_cost, '.2f'), 'crop': proposed_cost}
                item['warnings'].append('Original merged price and cropped price disagree')
            # A strict crop may still read neighboring ink. In a layered form
            # accept it only with independent role evidence on that row.
            item['unit_cost'] = (votes['unit_cost']['strict_value']
                                 if gross is not None and not conflict and not votes['unit_cost']['ambiguous'] else None)
            if item['unit_cost'] is not None:
                item['source_regions']['unit_cost'] = sorted({
                    rid for crop in recovered['unit_cost'] if crop['spatially_clean']
                    and (parsed := money(crop['text'])) is not None and format(parsed, '.2f') == item['unit_cost']
                    for rid in crop['source_region_ids']
                })
            item['suggested_unit_cost'] = (proposed_cost if item['unit_cost'] is None and not conflict
                                           and gross is not None else None)
        net = item['line_total']
        if adjustment == '0.00' and gross is not None and net != gross:
            # A printed conflict withdraws the legacy interpretation. A new
            # direct field requires strict net OCR plus a separate gross reading.
            strict_net = votes['line_total']['strict_value']
            optical_net = votes['line_total']['proposed_value']
            item['line_total'] = strict_net if strict_net == gross else None
            item['suggested_line_total'] = optical_net if (item['line_total'] is None and optical_net == gross) else None
            evidence['competing_line_totals'] = {'original_net': net, 'gross': gross, 'crop_net': optical_net}
            item['warnings'].append('Gross and net presentations require confirmation')
        elif item['line_total'] is None:
            item['suggested_line_total'] = votes['line_total']['proposed_value']
        elif gross is None:
            strict_net = votes['line_total']['strict_value']
            merged_gross = evidence.get('merged_gross_candidate')
            # A merged amount is weaker than an isolated reading. A conflict
            # can block selection, but can never promote the merged figure.
            if ((strict_net is not None and strict_net != net)
                    or (adjustment == '0.00' and merged_gross is not None and merged_gross != net)):
                item['line_total'] = None
                item['suggested_line_total'] = strict_net if strict_net != net else None
                evidence['competing_line_totals'] = {'original_net': net, 'crop_net': strict_net,
                                                     'merged_gross': merged_gross}
                item['warnings'].append('Competing printed amounts require confirmation')
        candidates_for_suffix = {value for value in (votes['unit_cost']['proposed_value'], votes['gross']['proposed_value'])
                                 if value is not None}
        if (match and match.start() > 0 and source_text[match.start()-1].isspace()
                and (value := normalize_suggested_money(match[1])) is not None
                and format(value, '.2f') in candidates_for_suffix and recovered.get('description')):
            prefix = source_text[:match.start()].rstrip()
            cleaned = POSSIBLE_MARK.sub('', prefix).strip()
            if cleaned:
                item['suggested_description'] = cleaned
                evidence['description_boundary'] = {
                    'raw_suffix': source_text[len(cleaned):].strip(), 'amount': match[1],
                    'reason': 'Trailing amount agrees with a separate column crop. Verify the removed suffix.',
                }
        if item.get('suggested_description') is None and prefix:
            item['suggested_description'] = prefix
            evidence['description_boundary'] = {
                'raw_suffix': source_text[len(prefix):].strip(),
                'reason': 'Repeated description crops end at the same identifier before merged amounts',
            }
        # The optically recovered gross reading permits a new arithmetic
        # proposal but never creates a directly observed quantity.
        evidence['quantity_observation_note'] = (
            'Layered form has no unambiguous quantity lane' if item['quantity'] is None else None)
        total = money(item['line_total'] or item.get('suggested_line_total') or '')
        cost = money(item['unit_cost'] or '')
        if (item['quantity'] is None and item.get('raw_quantity') is None and adjustment == '0.00'
                and gross is not None and total == money(gross) and cost is not None and cost > 0):
            quotient, remainder = divmod(total, cost)
            if quotient > 0 and remainder == 0:
                item['suggested_quantity'] = int(quotient)
                item['suggested_package_quantity'] = int(quotient) if item['unit'] in PACKAGE_UNITS else None
                evidence['quantity_suggestion'] = 'Exact quotient of corroborated amounts assuming a purchase-unit price'

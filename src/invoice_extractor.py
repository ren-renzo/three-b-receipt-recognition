"""Extract irregular, package-oriented sales invoices from spatial OCR."""
import re
from decimal import Decimal
from statistics import median

from column_detector import identify_header
from quantity_parser import normalize_unit
from receipt_values import MONEY, MISPLACED_GROUPING, amount_string, money, money_suggestion

DESCRIPTION = re.compile(r'^ITEM DESCRIPTION\s*[/|]?\s*NATURE OF SERVICES?\b')
COLUMN_WORDS = re.compile(r'\b(?:PURCHASE QUANTITY|QUANTITY|QTY|UNIT PRICE|UNIT COST|LINE TOTAL|AMOUNT)\b')
PACK_SIZE = re.compile(r'(?<![0-9])([1-9][0-9]*)\s*[*\u00d7X]\s*[0-9]+(?:\.[0-9]+)?\s*(?:ML|L|PCS?|PIECES?)(?![A-Z0-9])', re.I)
MERGED_PRICE = re.compile(r'(?<![\d,.])([0-9]{1,3}(?:[,.][0-9]{3})+\.[0-9]{2}|[0-9]+\.[0-9]{2})$')
SUMMARY = re.compile(r'^(?:SUB\s*TOTAL|GRAND TOTAL|AMOUNT DUE|TOTAL AMOUNT DUE|TOTAL SALES|PAYMENT|VATABLE SALES)\b', re.I)
REVIEW = 'Verify invoice fields against the original image'


def header_fragment(region, text, start, end):
    if (start, end) == (0, len(region['text'])):
        return region
    left, top, right, bottom = region['bounding_box']
    scale = (right - left) / len(region['text'])
    x1, x2 = left + start * scale, left + end * scale
    return dict(region, text=text, x_center=(x1+x2)/2,
                bounding_box=[x1, top, x2, bottom], merged_header=True)


def invoice_header(regions):
    candidates = []
    for source in regions:
        match = DESCRIPTION.match(source['text'].upper())
        if not match:
            continue
        desc = header_fragment(source, match[0], match.start(), match.end())
        columns = {}
        for region in regions:
            if abs(region['y_center'] - desc['y_center']) > desc['height'] * 1.4:
                continue
            offset = match.end() if region is source else 0
            text = region['text'].upper()
            standalone = identify_header(text)
            if standalone in {'quantity', 'unit_cost', 'line_total'}:
                pieces = [(standalone, region)]
            else:
                words = list(COLUMN_WORDS.finditer(text, offset))
                leftover = COLUMN_WORDS.sub('', text[offset:]).strip(' /|:')
                if not words or leftover:
                    continue
                pieces = [(identify_header(word[0].removeprefix('PURCHASE ')),
                           header_fragment(region, word[0], word.start(), word.end()))
                          for word in words]
            for field, header in pieces:
                if header['x_center'] > desc['x_center']:
                    columns.setdefault(field, []).append(header)
        if not all(len(columns.get(field, [])) == 1 for field in ('quantity', 'unit_cost', 'line_total')):
            continue
        headers = {field: hits[0] for field, hits in columns.items()}
        if headers['line_total']['x_center'] > max(headers['quantity']['x_center'], headers['unit_cost']['x_center']):
            candidates.append(dict(headers, raw_description=desc))
    return candidates[0] if len(candidates) == 1 else None


def extract_invoice(data, regions, columns):
    desc_header = columns['raw_description']
    amount_header = columns['line_total']
    h = median(r['height'] for r in columns.values())
    lean = (amount_header['y_center'] - desc_header['y_center']) / (
        amount_header['x_center'] - desc_header['x_center'])
    lean = max(-.12, min(.12, lean))

    def y(region):
        return region['y_center'] - lean * (region['x_center'] - desc_header['x_center'])

    header_end = max(map(y, columns.values())) + h * .45
    footer = [r for r in regions if y(r) > header_end and SUMMARY.match(r['text'])]
    cutoff = min(map(y, footer)) if footer else float('inf')
    body = [r for r in regions if header_end < y(r) < cutoff]
    qty_x = columns['quantity']['x_center']
    cost_x = columns['unit_cost']['x_center']
    amount_x = amount_header['x_center']
    desc_x = desc_header['x_center']
    desc_edge = (desc_x + min(qty_x, cost_x)) / 2
    # Overprinted forms can have orphaned headings over other columns. The
    # monetary lanes are inferred from the distribution of standalone amounts.
    unit_anchors = sorted(
        [r for r in body if normalize_unit(r['text']) and r['x_center'] < desc_edge], key=y)
    amount_anchors = [r for r in body if abs(r['x_center'] - amount_x) <= h * 2.5
                      and (MONEY.fullmatch(r['text']) or MISPLACED_GROUPING.fullmatch(r['text']))]
    anchors = list(unit_anchors)
    for region in sorted(amount_anchors, key=lambda r: (abs(r['x_center'] - amount_x), y(r))):
        if all(abs(y(region) - y(anchor)) >= h * .8 for anchor in anchors):
            anchors.append(region)
    anchors.sort(key=y)
    if not anchors:
        raise ValueError('No supported invoice row anchors')
    blocks = [[] for _ in anchors]
    ambiguous = []
    for region in body:
        ranks = sorted((abs(y(region) - y(anchor)), i) for i, anchor in enumerate(anchors))
        distance, index = ranks[0]
        if distance <= h * .78 and (len(ranks) == 1 or ranks[1][0] - distance >= h * .12):
            blocks[index].append(region)
        else:
            ambiguous.append(region)
    right_edge = (cost_x + amount_x) / 2
    repeated_right_pair = sum(sum(r['x_center'] >= right_edge and bool(MONEY.fullmatch(r['text']))
                                  for r in block) >= 2 for block in blocks) >= 2
    # On a layered form the rightmost repeated lane is the printed net amount,
    # even if the nearest heading falls over a neighboring amount lane.
    items = []
    used = set()
    unresolved = []
    for block, anchor in zip(blocks, anchors):
        block.sort(key=lambda r: r['x_center'])
        descs = [r for r in block if r['bounding_box'][0] < desc_edge
                 and r['bounding_box'][2] > desc_x - h * 4 and re.search('[A-Za-z]', r['text'])
                 and not normalize_unit(r['text'])]
        right = [r for r in block if r['x_center'] >= right_edge
                 and (MONEY.fullmatch(r['text']) or MISPLACED_GROUPING.fullmatch(r['text']))]
        if not descs or not right:
            unresolved.append({'reason': 'Missing description or printed amount anchor', 'regions': block})
            used.update(r['region_id'] for r in block)
            continue
        amount_region = right[-1] if repeated_right_pair or len(right) == 1 else None
        amount = money(amount_region['text']) if amount_region else None
        units = [r for r in block if normalize_unit(r['text'])]
        unit_region = units[0] if len(units) == 1 else None
        unit = normalize_unit(unit_region['text']) if unit_region else None
        central = [r for r in block if desc_edge <= r['x_center'] < right_edge
                   and (MONEY.fullmatch(r['text']) or MISPLACED_GROUPING.fullmatch(r['text']))]
        cost_candidates = [r for r in central if abs(r['x_center'] - cost_x) <= h * 1.6]
        if repeated_right_pair and len(central) >= 2:
            # The first printed monetary lane follows the product text. Check
            # the second alongside the net amount before using it as evidence.
            cost_candidates = central[:1]
        elif repeated_right_pair:
            cost_candidates = [r for r in central if r['x_center'] < min(qty_x, cost_x)]
        cost_region = cost_candidates[0] if len(cost_candidates) == 1 else None
        cost = money(cost_region['text']) if cost_region else None
        price_fragments = []
        descriptions = []
        for region in sorted(descs, key=lambda r: (round((y(r) - y(anchor)) / (h * .75)), r['x_center'])):
            text = region['text']
            end_x = region['bounding_box'][2]
            if (repeated_right_pair and desc_edge < end_x < min(qty_x, cost_x)
                    and (match := MERGED_PRICE.search(text))):
                fragment = match[1]
                prefix = text[:match.start()].rstrip()
                # Keep the raw region and any isolated, ink-like numeric
                # fragment. A fused alphabetic/numeric suffix stays intact.
                if prefix and not prefix[-1].isalnum():
                    pen = re.search(r'\s+[0-9]+[\u00b0\u00ba]$', prefix)
                    if pen:
                        prefix = prefix[:pen.start()]
                    price_fragments.append({'region_id': region['region_id'], 'text': text,
                                            'monetary_fragment': fragment, 'description_prefix': prefix})
                    if cost_region is None and money(fragment) is not None:
                        cost_region, cost = region, money(fragment)
                        text = prefix
            descriptions.append(text)
        raw_description = ' '.join(descriptions)
        total_region_choices = [r for r in central if r is not cost_region]
        gross_region = total_region_choices[-1] if repeated_right_pair and total_region_choices else None
        gross = money(gross_region['text']) if gross_region else None
        adjustment_region = right[-2] if repeated_right_pair and len(right) >= 2 else None
        adjustment = money(adjustment_region['text']) if adjustment_region else None
        qty_candidates = [r for r in block if abs(r['x_center'] - qty_x) <= h * 1.5
                          and re.fullmatch(r'[1-9][0-9]*(?:\s+[A-Z]+)?', r['text'], re.I)
                          and (len(r['text'].split()) == 1 or normalize_unit(r['text'].split()[1]))]
        qty_region = qty_candidates[0] if len(qty_candidates) == 1 else None
        printed_qty = int(qty_region['text'].split()[0]) if qty_region else None
        if qty_region and len(qty_region['text'].split()) == 2:
            embedded_unit = normalize_unit(qty_region['text'].split()[1])
            if unit is not None and unit != embedded_unit:
                unit, printed_qty = None, None
            else:
                unit = embedded_unit
        warnings = [REVIEW]
        if price_fragments:
            warnings.append('Price recovered from a merged OCR region')
        if gross is not None and amount is not None and adjustment == 0 and gross != amount:
            warnings.append('Printed monetary columns disagree')
        quotient = amount / cost if cost is not None and cost > 0 and amount is not None else None
        integer_quotient = (int(quotient) if quotient is not None and quotient > 0
                            and cost * int(quotient) == amount else None)
        quantity = printed_qty if printed_qty is not None and printed_qty == integer_quotient else None
        suggested = integer_quotient if (quantity is None and repeated_right_pair and adjustment == 0
                                        and gross == amount and printed_qty is None) else None
        if quantity is None:
            warnings.append('Printed purchase quantity missing or ambiguous')
        if cost is None or amount is None:
            warnings.append('Printed unit cost or line amount missing or ambiguous')
        sizes = {int(match[1]) for match in PACK_SIZE.finditer(raw_description)}
        units_per_package = next(iter(sizes)) if len(sizes) == 1 and unit in {'BOX', 'CARTON', 'PACK', 'SET'} else None
        if unit in {'BOX', 'CARTON', 'PACK', 'SET'}:
            warnings.append('Package-to-stock conversion requires confirmation')
        if len(sizes) > 1:
            warnings.append('Multiple package sizes found')
        sources = {
            'raw_description': [r['region_id'] for r in descs],
            'quantity': [qty_region['region_id']] if qty_region else [],
            'unit': [unit_region['region_id']] if unit_region else [],
            'unit_cost': [cost_region['region_id']] if cost_region else [],
            'line_total': [amount_region['region_id']] if amount_region else [],
        }
        used.update(rid for ids in sources.values() for rid in ids)

        items.append({
            'row_id': len(items)+1, 'transaction_type': 'purchase',
            'original_description': ' '.join(r['text'] for r in descs),
            'raw_description': raw_description,
            'raw_quantity': qty_region['text'] if qty_region else None,
            'quantity': quantity, 'suggested_quantity': suggested, 'unit': unit,
            'package_quantity': quantity if unit in {'BOX', 'CARTON', 'PACK', 'SET'} else None,
            'suggested_package_quantity': suggested if unit in {'BOX', 'CARTON', 'PACK', 'SET'} else None,
            'units_per_package': units_per_package, 'stock_quantity': quantity if unit == 'PC' else None,
            'unit_cost': amount_string(cost), 'line_total': amount_string(amount),
            'original_price': None, 'discount': None,
            'transaction_evidence': {
                'row_anchor_id': anchor['region_id'],
                'invoice_region_ids': [r['region_id'] for r in block],
                'gross_region_id': gross_region['region_id'] if gross_region else None,
                'printed_gross': amount_string(gross),
                'quantity_suggestion': 'Printed net amount divided by unit cost, corroborated by a matching gross amount and adjacent zero amount' if suggested else None,
                'package_size_source': 'Printed description notation' if units_per_package else None,
                'merged_price_fragments': price_fragments,
                'adjacent_amount': {'region_id': adjustment_region['region_id'],
                                    'raw_value': adjustment_region['text'],
                                    'parsed_value': amount_string(adjustment)}
                                   if adjustment_region else None,
                'monetary_candidates': [
                    {'region_id': r['region_id'], 'text': r['text'],
                     'suggested_value': amount_string(money_suggestion(r['text']))}
                    for r in central + right],
            },
            'source_regions': sources, 'warnings': warnings, 'quantity_warnings': [],
            'status': 'needs_review', 'requires_owner_confirmation': True,
        })
    remaining = [r for r in body if r['region_id'] not in used]
    if remaining:
        unresolved.append({'reason': 'Unassigned invoice text or competing field readings', 'regions': remaining})
    if ambiguous:
        ambiguous_ids = [r['region_id'] for r in ambiguous]
    else:
        ambiguous_ids = []
    return {
        'receipt_id': data['receipt_id'], 'items': items, 'returns': [],
        'unresolved_rows': unresolved, 'unresolved_return_rows': [],
        'footer_regions': [r for r in regions if y(r) >= cutoff],
        'footer_validation_status': 'not_validated',
        'layout_extraction_evidence': {
            'header_region_ids': {field: r['region_id'] for field, r in columns.items()},
            'row_anchors': [r['region_id'] for r in anchors], 'ambiguous_region_ids': ambiguous_ids,
            'repeated_right_amount_lanes': repeated_right_pair,
            'row_projection': {'slope': lean, 'height': h, 'quantity_x': qty_x,
                               'description_edge': desc_edge, 'unit_price_x': cost_x},
            'merged_header_fields': [field for field, r in columns.items() if r.get('merged_header')],
        },
    }

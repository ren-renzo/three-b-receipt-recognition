"""Spatial association and arithmetic checks for thermal receipt footers."""
import re
from decimal import Decimal
from statistics import median

from rapidfuzz.distance import Levenshtein

from receipt_values import amount_string, money, money_suggestion

COUNTS = re.compile(
    r'(?P<label>QTY|I?TEMS?|ITEM COUNT|TOTAL QUANTITY|TOTAL ITEMS?)'
    r'(?:(?:\s*[:=]\s*|\s+)(?P<number>[0-9]+))?\s*[:=]?',
    re.I,
)
AMOUNT_PATTERN = r'[+-]?[0-9][0-9.,OIL|]*[.,][0-9OIL|]{1,3}'
AMOUNT_TOKEN = re.compile(AMOUNT_PATTERN, re.I)
LABELS = {
    'subtotal': ('SUBTOTAL', 'SUB TOTAL'),
    'sales_excluding_vat': ('SALES EXCLUDE VAT', 'SALES EXCLUDING VAT'),
    'discount': ('DISCOUNT', 'TOTAL DISCOUNT'),
    'net_sales': ('NET SALES',),
    'plus_vat_amount': ('PLUS VAT AMOUNT',),
    'amount_due': ('AMOUNT DUE',),
    'cash_tendered': ('CASH',),
    'total_paid': ('TOTAL AMOUNT PAID', 'TOTAL PAID'),
    'change': ('CHANGE',),
    'vatable_sales': ('VATABLE', 'VATABLE SALES'),
    'vat_exempt_sales': ('VAT EXEMPT', 'VAT EXEMPT SALES'),
    'vat_zero_rated_sales': ('VAT ZERO RATED', 'VAT ZERO RATED SALES'),
    'vat_amount': ('VAT', 'VAT AMOUNT'),
}
PAYMENT_HEADER = re.compile(r'^(?:PAYMENT DESC(?:RIPTION)?|AMT TENDERED)$')


def label(text):
    split = re.fullmatch(r'(.+?)[\s:=]+(' + AMOUNT_PATTERN + r')', text, re.I)
    raw = split[2] if split else None
    name = split[1] if split else text
    name = ' '.join(re.sub(r'[^A-Z]+', ' ', name).split())
    scores = sorted(
        ((max(Levenshtein.normalized_similarity(name, alias) for alias in aliases), field)
         for field, aliases in LABELS.items()), reverse=True)
    if scores[0][0] == 1 or (len(name) >= 9 and scores[0][0] >= .77
                             and scores[0][0] - scores[1][0] >= .12):
        return scores[0][1], raw
    return None, None


def evidence(region):
    return {key: region[key] for key in ('region_id', 'text', 'bounding_box')}


def slope(regions):
    angles = []
    for region in regions:
        polygon = region.get('polygon') or []
        if len(polygon) == 4:
            left, right, *_ = polygon
            dx = right[0] - left[0]
            if dx > 2 * region['height']:
                angles.append((right[1] - left[1]) / dx)
    return max(-.15, min(.15, median(angles))) if angles else 0


def associate(labels, values, height, lean):
    """Match each value at most once, keeping the printed row order."""
    labels.sort(key=lambda r: r['y'])
    values.sort(key=lambda r: r['y'])
    rows, cols = len(labels), len(values)
    distance = [[abs(v['y'] - r['y'] - lean * (v['x'] - r['x'])) / height
                 if v['x'] > r['x'] else float('inf') for v in values] for r in labels]
    dp = [[(0., []) for _ in range(cols + 1)] for _ in range(rows + 1)]
    for i in range(1, rows + 1):
        for j in range(1, cols + 1):
            choices = [dp[i-1][j], dp[i][j-1]]
            gap = distance[i-1][j-1]
            if gap <= .87:
                score, pairs = dp[i-1][j-1]
                choices.append((score + 1.05 - gap, pairs + [(i-1, j-1)]))
            dp[i][j] = max(choices, key=lambda result: result[0])
    pairs = dict(dp[-1][-1][1])
    assigned = set(pairs.values())
    for index, region in enumerate(labels):
        j = pairs.get(index)
        if j is None:
            alternatives = [dict(evidence(values[k]), normalized_vertical_distance=round(d, 3))
                            for k, d in enumerate(distance[index]) if d <= .87]
            yield region, None, bool(alternatives), None, alternatives
        else:
            gap = distance[index][j]
            nearby_values = [(k, d) for k, d in enumerate(distance[index])
                             if k != j and d <= .87 and abs(d - gap) < .20]
            nearby_labels = [(i, distance[i][j]) for i in range(rows) if i != index
                             and distance[i][j] <= .87 and abs(distance[i][j] - gap) < .20]
            alternatives = [dict(evidence(values[k]), role='value', normalized_vertical_distance=round(d, 3))
                            for k, d in nearby_values]
            alternatives.extend(dict(evidence(labels[i]), role='label', normalized_vertical_distance=round(d, 3))
                                for i, d in nearby_labels)
            ambiguous = any(k not in assigned for k, _ in nearby_values) or any(i not in pairs for i, _ in nearby_labels)
            yield region, values[j], ambiguous, round(gap, 3), alternatives


def validate_thermal_footer(regions, totals, body_complete):
    fields = {}
    found = []
    values = []
    count_labels = []
    count_values = []
    payment_headers = []
    used = set()
    if regions:
        height = median(r['height'] for r in regions)
        lean = slope(regions)
    for region in regions:
        raw_text = region['text'].strip()
        text = raw_text.upper()
        if PAYMENT_HEADER.fullmatch(text):
            payment_headers.append(evidence(region))
            used.add(region['region_id'])
            continue
        if match := COUNTS.fullmatch(text):
            field = 'total_quantity' if 'Q' in match['label'] else 'item_count'
            if match['number'] is not None:
                region = dict(region, field=field)
                count_labels.append((region, region, False, 0, match['number'], []))
            else:
                found.append(dict(region, field=field, is_count=True))
            continue
        field, embedded = label(text)
        if field:
            region = dict(region, field=field)
            if embedded is not None:
                count_labels.append((region, region, False, 0, embedded, []))
            else:
                found.append(region)
            continue
        if re.fullmatch(r'[0-9]+', text):
            count_values.append(region)
        elif AMOUNT_TOKEN.fullmatch(text):
            values.append(region)
    association = list(count_labels)
    if regions:
        for group, pool in [(True, count_values), (False, values)]:
            matching = associate([r for r in found if bool(r.get('is_count')) == group], pool, height, lean)
            association.extend((r, v, ambiguous, gap, None if v is None else v['text'], alternatives)
                               for r, v, ambiguous, gap, alternatives in matching)
    count_fields = {'item_count', 'total_quantity'}
    for region, value, ambiguous, distance, raw, alternatives in association:
        name = region['field']
        traces = [evidence(region)]
        if value is not None and value['region_id'] != region['region_id']:
            traces.append(evidence(value))
        used.update(r['region_id'] for r in traces)
        is_count = name in count_fields
        parsed = int(raw) if is_count and raw else money(raw) if raw else None
        suggested = money_suggestion(raw) if raw and not is_count and not ambiguous else None
        record = {
            'raw_value': raw, 'parsed_value': None if ambiguous else parsed if is_count else amount_string(parsed),
            'candidate_parsed_value': (parsed if is_count else amount_string(parsed)) if ambiguous else None,
            'suggested_value': amount_string(suggested), 'computed_reference': None,
            'status': 'ambiguous' if ambiguous else 'unparsed' if parsed is None and raw else
                      'missing_value' if raw is None else 'parsed',
            'evidence': traces, 'value_region_id': value['region_id'] if value is not None else None,
            'label_region_id': region['region_id'], 'association_candidates': alternatives,
            'normalized_vertical_distance': distance, 'checks': [],
        }
        if suggested is not None:
            record['checks'].append('Possible misplaced thousands separator')
        if name in fields:
            previous = fields[name]
            records = previous.get('alternatives', [previous]) + [record]
            fields[name] = {'status': 'ambiguous', 'raw_value': None, 'parsed_value': None,
                            'suggested_value': None, 'computed_reference': None,
                            'evidence': [r for option in records for r in option['evidence']],
                            'alternatives': records, 'checks': ['Duplicate footer labels']}
        else:
            fields[name] = record

    def check(name, reference, reason):
        entry = fields.get(name)
        if entry is None or reference is None or entry['status'] in {'ambiguous', 'missing_value'}:
            return
        is_count = name in count_fields
        entry['computed_reference'] = reference if is_count else amount_string(reference)
        entry['checks'].append(reason)
        if entry['parsed_value'] == entry['computed_reference']:
            entry['status'] = 'matched'
        elif entry['parsed_value'] is not None:
            entry['status'] = 'mismatch'
            observed = entry['raw_value']
            expected = entry['computed_reference']
            if not is_count and len(expected) == len(observed) + 1 and expected.endswith(observed):
                entry['suggested_value'] = expected
                entry['checks'].append('Possible missing leading digit')
        elif entry['suggested_value'] == entry['computed_reference']:
            entry['checks'].append('Suggested value agrees with arithmetic; OCR remains unparsed')

    def observed(name):
        entry = fields.get(name, {})
        val = entry.get('parsed_value')
        return Decimal(val) if val is not None and entry['status'] in {'parsed', 'matched'} else None

    reconciliation = {}
    if body_complete:
        check('item_count', totals['total_products'], 'Extracted purchase row count')
        check('total_quantity', totals['total_quantity'], 'Sum of extracted purchase quantities')
        subtotal = Decimal(totals['total_amount'])
        check('subtotal', subtotal, 'Sum of extracted line totals')
        discount = observed('discount')
        plus_vat = observed('plus_vat_amount')
        if discount is not None and 0 <= discount <= subtotal and (plus_vat is None or plus_vat >= 0):
            reference = subtotal - discount + (plus_vat or Decimal(0))
            assumption = ('Item subtotal minus printed discount plus printed additional VAT'
                          if plus_vat else 'Item subtotal minus printed discount')
            check('amount_due', reference, assumption)
            reconciliation['amount_due'] = {'reference': amount_string(reference), 'basis': assumption,
                                            'additional_vat_observed': amount_string(plus_vat)}
        elif discount is not None:
            fields['discount']['status'] = 'mismatch'
            fields['discount']['checks'].append('Printed discount or additional VAT is outside expected range')
        vat = observed('vat_amount')
        # Verify the tax base against the independently read VAT amount.
        if vat is not None and discount is not None and plus_vat == 0:
            tax_base = subtotal - discount - vat
            for field in ('sales_excluding_vat', 'net_sales'):
                check(field, tax_base, 'Extracted item subtotal minus printed discount and VAT')
    cash, paid, change, due = map(observed, ('cash_tendered', 'total_paid', 'change', 'amount_due'))
    if cash is not None and paid is not None and payment_headers:
        check('total_paid', cash, 'Observed cash tendered')
    if paid is not None and due is not None and change is not None:
        check('change', paid - due, 'Observed amount paid minus observed amount due')
    required = ('item_count', 'total_quantity', 'subtotal', 'amount_due')
    statuses = {row['status'] for row in fields.values()}
    reliable = all(fields.get(name, {}).get('status') == 'matched' for name in required)
    status = ('not_found' if not fields else 'validated'
              if reliable and statuses <= {'matched', 'parsed'} else 'needs_review')
    return {
        'status': status, 'fields': fields, 'computed_item_totals': totals,
        'body_complete_for_validation': body_complete, 'payment_headers': payment_headers,
        'missing_required_fields': [name for name in required if name not in fields],
        'reconciliation': reconciliation,
        'payment_method': 'CASH' if payment_headers and 'cash_tendered' in fields else None,
        'unassigned_regions': [evidence(r) for r in regions if r['region_id'] not in used],
        'requires_owner_confirmation': True,
    }

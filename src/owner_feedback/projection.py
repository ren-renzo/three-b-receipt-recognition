"""Deterministically project confirmed receipt values from immutable decisions."""
import json
from collections import defaultdict
from decimal import Decimal

from receipt_values import amount_string, money
from transaction_validation import PACKAGE_UNITS
from owner_feedback.reviews import get_snapshot, item_index, query_requests
from owner_feedback.repository import digest

REQUIRED_FIELDS = {'description', 'quantity', 'unit', 'unit_cost', 'line_total'}
REJECT_EXCLUDES = {'product_identity', 'return', 'missing_product', 'missing_return', 'unresolved_row',
                   'unresolved_return', 'handwriting'}


def validated_record(record_id, transaction_type, observed, confirmed, source_ids, event_ids, *, service_review=False):
    problems = [f'Unconfirmed {field}' for field in sorted(REQUIRED_FIELDS - confirmed.keys())]
    unit = confirmed.get('unit')
    quantity = confirmed.get('quantity')
    per_package = confirmed.get('units_per_package')
    package_count = confirmed.get('package_quantity')
    direct_stock = confirmed.get('stock_quantity')
    default_basis = 'per_piece' if unit == 'PC' else 'unverified'
    if service_review and unit and unit not in PACKAGE_UNITS and unit != 'PC':
        default_basis = 'per_purchase_unit'
    cost_basis = confirmed.get('cost_basis', default_basis)
    stock = None
    if quantity is not None and unit == 'PC':
        stock = quantity
        if direct_stock not in (None, stock):
            problems.append('Confirmed piece count conflicts with stock count')
    elif unit in PACKAGE_UNITS:
        if service_review and any(value is None for value in (package_count, per_package, direct_stock)):
            problems.append('Confirm package count, package size and equivalent piece count')
        if package_count is not None and quantity is not None and package_count != quantity:
            problems.append('Package count conflicts with purchase quantity')
        if direct_stock is not None:
            if not per_package or not package_count or direct_stock != package_count * per_package:
                problems.append('Explicit stock count requires a consistent confirmed package count and size')
            else:
                stock = direct_stock
        if 'cost_basis' in confirmed and cost_basis == 'unverified':
            problems.append('Confirmed price basis remains unverified')
    elif direct_stock is not None:
        problems.append('Stock count has no confirmed purchase unit')
    cost = money(confirmed.get('unit_cost'))
    line = money(confirmed.get('line_total'))
    discount = money(confirmed.get('discount'))
    factor = quantity if cost_basis == 'per_purchase_unit' else stock if cost_basis == 'per_piece' else None
    gross = cost * factor if cost is not None and factor is not None else None
    computed = gross
    if discount not in (None, Decimal(0)):
        basis = confirmed.get('discount_basis')
        if basis == 'fixed_amount' and gross is not None and discount <= gross:
            computed = gross - discount
        elif basis != 'included_in_cost':
            computed = None
            problems.append('Discount basis or amount requires confirmation')
    if computed is not None and line is not None and computed != line:
        problems.append('Confirmed quantity and price do not reconcile with confirmed line total')
    if (line is not None and cost is not None and quantity is not None and computed is None
            and unit in PACKAGE_UNITS):
        problems.append('Package price requires a confirmed cost basis and any applicable stock conversion')
    if problems or transaction_type == 'return':
        stock = None
    return {
        'record_id': record_id, 'transaction_type': transaction_type,
        'origin': 'extraction' if observed is not None else 'manual',
        'observed': observed, 'confirmed': confirmed, 'source_region_ids': sorted(set(source_ids)),
        'inventory_stock_quantity': stock, 'review_event_ids': event_ids,
        'validation': {'status': 'needs_review' if problems else 'verified',
                       'issues': problems, 'computed_gross': amount_string(gross),
                       'computed_transaction_amount': amount_string(computed)},
    }


def reviewed_receipt(repository, receipt_id, fingerprint=None, *, identity_context=None, require_completeness=False):
    with repository.transaction() as db:
        return project_receipt(db, receipt_id, fingerprint, identity_context=identity_context,
                               require_completeness=require_completeness)


def project_receipt(db, receipt_id, fingerprint=None, *, identity_context=None, require_completeness=False):
    snapshot, active = get_snapshot(db, receipt_id, fingerprint)
    fingerprint = snapshot['fingerprint']
    extraction = json.loads(snapshot['payload'])
    history = [json.loads(row['payload']) for row in db.execute(
        'SELECT payload FROM events WHERE fingerprint=? ORDER BY review_id, revision', (fingerprint,))]
    by_revision = {e['event_id']: e for e in history}
    requests = query_requests(db, receipt_id, fingerprint=fingerprint)
    work = {rid: {'type': record['transaction_type'], 'observed': record, 'fields': defaultdict(list),
                  'event_ids': [], 'ids': set(), 'identity_ids': set(record['source_regions'].get('raw_description', []))}
            for rid, record in item_index(extraction).items()}
    exclusions = {}
    pending = []
    document = defaultdict(list)
    confirmed_handwriting = []
    completeness_event = None
    for request in requests:
        rid = request['record_id']
        status = request['historical_state']
        event = by_revision.get(request['latest_event_id'])
        kind = request['kind']
        if status == 'REJECTED' and kind in REJECT_EXCLUDES:
            exclusions[rid or request['review_id']] = event
            continue
        if status != 'RESOLVED':
            pending.append(request)
            continue
        values = {field: entry['value'] for field, entry in event['fields'].items()}
        manual = values.pop('record', values.pop('row', None))
        if manual is not None:
            rid = digest([fingerprint, request['review_id'], 'manual_record'])[:24]
            work[rid] = {'type': manual['transaction_type'], 'observed': None, 'fields': defaultdict(list),
                         'event_ids': [], 'ids': set(), 'identity_ids': set(request['source_region_ids'])}
            values.update({field: value for field, value in manual.items() if field != 'transaction_type'})
        if kind == 'handwriting':
            confirmed_handwriting.append({'review_id': request['review_id'], 'event_id': event['event_id'],
                                          'transcription': values.pop('transcription', None),
                                          'disposition': values.pop('transcription_disposition', None),
                                          'source_region_ids': request['source_region_ids']})
        if rid in work:
            target = work[rid]
            for field, value in values.items():
                target['fields'][field].append((value, event['event_id']))
            target['event_ids'].append(event['event_id'])
            target['ids'].update(request['source_region_ids'])
        elif kind == 'receipt_completeness':
            completeness_event = event['event_id']
        elif kind in {'orientation', 'footer_value', 'receipt_layout', 'receipt_supplier'}:
            for field, value in values.items():
                document[field].append((value, event['event_id']))

    problems = []
    def unambiguous(fields, subject):
        result = {}
        for field, observations in sorted(fields.items()):
            value, _ = observations[0]
            if any(v != value for v, _ in observations[1:]):
                problems.append({'subject': subject, 'field': field, 'reason': 'Conflicting confirmed decisions',
                                 'event_ids': [e for _, e in observations]})
            else:
                result[field] = value
        return result

    printed = unambiguous(document, 'receipt')
    records = []
    claimed = {}
    for rid, entry in sorted(work.items()):
        if rid in exclusions:
            continue
        confirmed = unambiguous(entry['fields'], rid)
        observed_regions = (entry['observed'] or {}).get('source_regions', {})
        source_ids = entry['ids'] | {i for group in observed_regions.values() for i in group}
        record = validated_record(rid, entry['type'], entry['observed'], confirmed, source_ids, entry['event_ids'],
                                  service_review=require_completeness)
        if 'catalog_product_id' in confirmed:
            from owner_feedback.knowledge import identity_issues, knowledge_context

            if identity_context is None:
                identity_context = knowledge_context()
            product = identity_context[0].get(confirmed['catalog_product_id'])
            issues = (identity_issues(confirmed['description'], product['product_name'], identity_context[1], product['category'])
                      if product and confirmed.get('description') else ['Catalog reference or confirmed description is missing'])
            if issues:
                record['validation']['issues'].extend(issues)
                record['validation']['status'] = 'needs_review'
                record['inventory_stock_quantity'] = None
        for region in entry['identity_ids']:
            if region in claimed:
                problems.append({'subject': rid, 'other_record': claimed[region],
                                 'reason': 'Multiple retained records share the same identity region'})
            claimed[region] = rid
        records.append(record)
    pending = [req for req in pending if req['record_id'] not in exclusions]
    purchases = [row for row in records if row['transaction_type'] == 'purchase']
    returns = [row for row in records if row['transaction_type'] == 'return']

    def total(rows):
        values = [money(row['confirmed'].get('line_total')) for row in rows]
        return sum(values, Decimal(0)) if all(val is not None for val in values) else None

    purchase_total, return_total = total(purchases), total(returns)
    if 'subtotal' in printed and purchase_total is not None and money(printed['subtotal']) != purchase_total:
        problems.append({'subject': 'receipt', 'field': 'subtotal',
                         'reason': 'Confirmed printed subtotal differs from confirmed purchases'})
    unresolved_validation = any(row['validation']['issues'] for row in records)
    no_layout = printed.get('layout') is None if require_completeness else printed.get('layout') in (None, 'unsupported')
    if not requests or (extraction['layout'] == 'unsupported' and no_layout):
        problems.append({'subject': 'receipt', 'reason': 'No confirmed supported document review'})
    if require_completeness:
        latest = db.execute('SELECT event_id FROM events WHERE fingerprint=? ORDER BY rowid DESC LIMIT 1',
                            (fingerprint,)).fetchone()
        if not (latest and completeness_event and latest['event_id'] == completeness_event):
            problems.append({'subject': 'receipt', 'reason': 'Confirm completeness after all other review decisions'})
    # A transcription is usable as a text label without serving as an
    # inventory row. Handwritten rows still require an explicit disposition.
    if any(row['transcription'] and row['disposition'] != 'non_transaction' and not any(row['event_id'] in record['review_event_ids'] for record in records)
           for row in confirmed_handwriting):
        problems.append({'subject': 'receipt', 'reason': 'Confirmed handwriting lacks explicit transaction disposition'})
    status = 'SUPERSEDED' if not active else 'FULLY_REVIEWED' if not (pending or problems or unresolved_validation) else 'INCOMPLETE'
    confirmed_totals = {
        'printed': {field: value for field, value in printed.items()
                    if field not in {'layout', 'orientation', 'supplier_profile'}},
        'calculated_purchase_total': amount_string(purchase_total),
        'calculated_return_total': amount_string(return_total),
        'calculated_net_total': amount_string(purchase_total - return_total)
                                if purchase_total is not None and return_total is not None else None,
    }
    return {
        'schema_version': '1.0', 'receipt_id': receipt_id, 'status': status,
        'origin': db.execute('SELECT origin FROM repository WHERE id=1').fetchone()['origin'],
        'extraction_fingerprint': fingerprint, 'original_extraction_path': snapshot['source_path'],
        'source_manifest': json.loads(snapshot['source_manifest']),
        'layout': printed.get('layout'), 'orientation': printed.get('orientation'),
        'items': purchases, 'returns': returns, 'handwriting': confirmed_handwriting,
        'excluded_records': [{'record_id': rid, 'event_id': event['event_id'], 'reason': event['reason'],
                              'original': work[rid]['observed'] if rid in work else None}
                             for rid, event in sorted(exclusions.items())],
        'totals': confirmed_totals, 'unresolved_reviews': pending, 'validation_issues': problems,
        'review_history': [e['event_id'] for e in history], 'inventory_write_authorized': False,
        **({'supplier_profile': printed.get('supplier_profile'), 'completeness_event_id': completeness_event}
           if require_completeness else {}),
    }

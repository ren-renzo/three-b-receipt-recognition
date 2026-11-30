"""Build source-linked confirmation requests for a single extracted receipt."""
import hashlib
import json


def stable_id(receipt_id, subject, region_ids, suffix):
    identity = json.dumps([receipt_id, subject, sorted(set(region_ids)), suffix], ensure_ascii=False)
    return hashlib.sha256(identity.encode('utf-8')).hexdigest()[:24]


def region_ids_in(value):
    if isinstance(value, list):
        return {rid for entry in value for rid in region_ids_in(entry)}
    if not isinstance(value, dict):
        return set()
    ids = {value['region_id']} if type(value.get('region_id')) is int else set()
    if isinstance(value.get('region_ids'), list):
        ids.update(rid for rid in value['region_ids'] if type(rid) is int)
    sources = value.get('source_regions')
    if isinstance(sources, dict):
        ids.update(rid for group in sources.values() if isinstance(group, list)
                   for rid in group if type(rid) is int)
    for key in ('regions', 'evidence', 'region', 'association_candidates'):
        ids.update(region_ids_in(value.get(key)))
    return ids


def build_review_requests(result, data):
    rid = result['receipt_id']
    source = {r['region_id']: r for r in data['regions']
              if isinstance(r, dict) and type(r.get('region_id')) is int}
    requests = []

    def add(kind, record_id, ids, fields, reason, alternatives=None, crops=()):
        unique_ids = sorted(set(ids))
        evidence = [{k: source[i].get(k) for k in ('region_id', 'text', 'bounding_box', 'polygon', 'confidence')}
                    for i in unique_ids if i in source]
        field_key = ','.join(fields)
        requests.append({
            'review_id': stable_id(rid, kind, unique_ids, f'{record_id or ""}/{field_key}'),
            'receipt_id': rid, 'kind': kind, 'record_id': record_id, 'fields': fields,
            'reason': reason, 'source_region_ids': unique_ids, 'ocr_evidence': evidence,
            'image_path': result.get('image_path'),
            'original_image_path': (result.get('image_provenance') or {}).get('original_path'),
            'ocr_source': result['ocr_source'],
            'ocr_sha256': result.get('ocr_sha256'),
            'crop_paths': sorted(set(p for p in crops if p)),
            'alternatives': alternatives, 'requires_owner_confirmation': True,
        })

    for item in result['items'] + result['returns']:
        fields = item['source_regions']
        ids = {i for group in fields.values() for i in group if type(i) is int}
        description_ids = fields.get('raw_description') or ids
        record_id = stable_id(rid, item['transaction_type'], description_ids,
                              str(item['row_id']) if not description_ids else '')
        item['record_id'] = record_id
        recovered = item.get('field_recovery', {})
        retry = item.get('ocr_retry', {})
        desc_crops = [c.get('image_path') for c in retry.get('candidates', [])]
        desc_crops.extend(c.get('image_path') for c in recovered.get('description', []))
        reason = '; '.join(item.get('review_reasons', [])) or 'Confirm receipt record and catalog identity'
        add('product_identity' if item['transaction_type'] == 'purchase' else 'return',
            record_id, ids, ['description'], reason,
            {'original': item['original_description'], 'suggested': item.get('suggested_description')}, desc_crops)
        transaction_fields = ['quantity', 'unit', 'unit_cost', 'line_total']
        suspect = item['financial_validation']['status'] not in ('consistent', 'consistent_under_assumption')
        affected = [f for f in transaction_fields
                    if item.get(f) is None or item.get(f'suggested_{f}') is not None or suspect]
        if affected:
            spelling = f"Transaction validation is {item['financial_validation']['status']}"
            add('transaction_fields', record_id, ids, affected, spelling,
                {'observed': {f: item.get(f) for f in affected},
                 'suggested': {f: item.get(f'suggested_{f}') for f in affected},
                 'conflicts': item.get('transaction_evidence'),
                 'recovery': {f: recovered[f] for f in affected if f in recovered}},
                [entry.get('image_path') for f in affected for entry in recovered.get(f, [])])
        if item['stock_conversion'] == 'requires_confirmation':
            add('package_conversion', record_id, ids, ['units_per_package', 'stock_quantity', 'cost_basis'],
                'Confirm package size, stock conversion and purchase price basis',
                {f: item.get(f) for f in ('package_quantity', 'units_per_package', 'cost_basis')})

    if result.get('orientation_requires_review'):
        add('orientation', None, [], ['orientation'], 'Verify document orientation against the original image')
    footer = result.get('footer_validation') or {}
    for field, entry in footer.get('fields', {}).items():
        if entry['status'] in ('matched', 'parsed') and not entry.get('crop_candidates'):
            continue
        add('footer_value', None, region_ids_in(entry), [field],
            f"Footer evidence is {entry['status']}", entry,
            [c.get('image_path') for c in entry.get('crop_candidates', [])])
    for field in footer.get('missing_required_fields', []):
        add('footer_value', None, region_ids_in(footer.get('unassigned_regions', [])), [field],
            'Required printed footer field was not located')
    for group, kind in [('unresolved_rows', 'unresolved_row'), ('unresolved_return_rows', 'unresolved_return')]:
        for index, entry in enumerate(result[group]):
            ids = region_ids_in(entry)
            purpose = 'handwriting' if result['layout'] == 'handwritten_order_slip' else kind
            add(purpose, stable_id(rid, purpose, ids, str(index) if not ids else ''), ids,
                ['transcription'] if purpose == 'handwriting' else ['row'],
                entry.get('reason', 'Verify unresolved source row'),
                {'kind': entry.get('kind'), 'original_fields': entry.get('original_fields'),
                 'parsed_fields': entry.get('fields'), 'refinement_notes': entry.get('refinement_notes')})
    return requests

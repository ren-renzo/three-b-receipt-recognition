"""Register immutable receipt revisions and append validated owner decisions."""
from pathlib import Path
import json

from catalog_loader import load_catalog
from receipt_io import ROOT, file_digest, read_json
from review_evidence import region_ids_in, stable_id
from owner_feedback.contracts import (
    REVIEW_FIELDS, IDENTITY_FIELDS, TRANSACTION_FIELDS, identifier, text, validate_request, validate_schema,
    validate_supplier_observation, validate_value,
)
from owner_feedback.repository import FeedbackError, LATEST_EVENT, canonical, digest, now

RECORD_KINDS = {'product_identity', 'transaction_fields', 'package_conversion', 'return'}


def local_source(value, extraction_path=None):
    if not value or not isinstance(value, str):
        return None
    path = Path(value)
    if path.is_absolute():
        return path.resolve()
    candidate = ROOT / path
    return candidate.resolve() if candidate.is_file() or not extraction_path else (extraction_path.parent / path).resolve()


def pin_source(value, extraction_path, declared=None):
    path = local_source(value, extraction_path)
    actual = file_digest(path) if path and path.is_file() else None
    if declared and actual and declared != actual:
        raise FeedbackError('Source fingerprint disagrees with the registered extraction')
    return {'path': str(path) if path else None, 'sha256': actual or declared, 'observed': bool(actual)}


def item_index(extraction):
    indexed = {}
    for row in extraction['items'] + extraction['returns']:
        record_id = row.get('record_id') or stable_id(
            extraction['receipt_id'], row['transaction_type'],
            row.get('source_regions', {}).get('raw_description', []), str(row['row_id']))
        if record_id in indexed:
            raise FeedbackError('Duplicate record identifier in extraction')
        indexed[record_id] = row
    return indexed


def check_required_registration(extraction, requests):
    documented = {(request['kind'], frozenset(request['source_region_ids'])) for request in requests}
    for group, kind in [('unresolved_rows', 'unresolved_row'), ('unresolved_return_rows', 'unresolved_return')]:
        for entry in extraction[group]:
            actual_kind = 'handwriting' if extraction['layout'] == 'handwritten_order_slip' else kind
            if (actual_kind, frozenset(region_ids_in(entry))) not in documented:
                raise FeedbackError('Unresolved source rows require registered review requests')
    if extraction.get('orientation_requires_review') and ('orientation', frozenset()) not in documented:
        raise FeedbackError('An unresolved orientation requires a registered review request')
    footer = extraction.get('footer_validation') or {}
    outstanding = set(footer.get('missing_required_fields', []))
    outstanding.update(name for name, field in footer.get('fields', {}).items()
                       if field['status'] not in {'matched', 'parsed'} or field.get('crop_candidates'))
    footer_requests = {field for request in requests if request['kind'] == 'footer_value' for field in request['fields']}
    if outstanding - footer_requests:
        raise FeedbackError('Unresolved footer values require registered review requests')


def snapshot_fingerprint(extraction, source_hashes):
    return digest({'contract': 'receipt_snapshot/1',
                   'payload': {k: v for k, v in extraction.items() if k != 'timing'},
                   'sources': source_hashes})


def register(repository, extraction, extraction_path=None, document_group=None, supersede=None, *, actor=None):
    validate_schema('receipt_output_schema.json', extraction)
    rid = identifier(extraction['receipt_id'], 'receipt_id')
    requests = extraction.get('review_requests')
    if not isinstance(requests, list):
        raise FeedbackError('Registration requires Phase 11.7 review requests. Keep the old artifact and regenerate a review-capable extraction.')
    items = item_index(extraction)
    seen = set()
    covered = set()
    for request in requests:
        validate_request(request, rid)
        review = request['review_id']
        if review in seen:
            raise FeedbackError('Duplicate review identifier in extraction')
        seen.add(review)
        if request.get('ocr_source') != extraction['ocr_source'] or (
                request.get('ocr_sha256') and request['ocr_sha256'] != extraction['ocr_sha256']):
            raise FeedbackError('Review request cites a different OCR source')
        if request.get('image_path') != extraction.get('image_path'):
            raise FeedbackError('Review request cites a different image source')
        if not {e['region_id'] for e in request['ocr_evidence']} <= set(request['source_region_ids']):
            raise FeedbackError('Review request has OCR evidence outside its source regions')
        if request['kind'] in RECORD_KINDS:
            linked = items.get(request['record_id'])
            if linked is None or (request['kind'] in {'product_identity', 'return'} and
                                  (linked['transaction_type'] == 'return') != (request['kind'] == 'return')):
                raise FeedbackError('Record review does not match an extraction record')
            if request['kind'] in {'product_identity', 'return'}:
                covered.add(request['record_id'])
    if set(items) - covered:
        raise FeedbackError('Every original record requires an identity or return review')
    check_required_registration(extraction, requests)

    group = identifier(document_group, 'document group') if document_group is not None else None
    source_path = Path(extraction_path).resolve() if extraction_path is not None else None
    manifest = {
        'image': pin_source(extraction['image_path'], source_path,
                            (extraction.get('image_provenance') or {}).get('ocr_image_sha256')),
        'original_image': pin_source((extraction.get('image_provenance') or {}).get('original_path'),
                                     source_path, (extraction.get('image_provenance') or {}).get('original_sha256')),
        'ocr': pin_source(extraction['ocr_source'], source_path, extraction['ocr_sha256']),
    }
    source_hashes = {entry['sha256'] for entry in manifest.values() if entry['sha256']}
    fingerprint = snapshot_fingerprint(extraction, {key: src['sha256'] for key, src in manifest.items()})
    with repository.transaction(write=True) as db:
        receipt = db.execute('SELECT * FROM receipts WHERE receipt_id=?', (rid,)).fetchone()
        if receipt and group is not None and group != receipt['document_group']:
            raise FeedbackError('The receipt document group is immutable')
        previous = receipt['head'] if receipt else None
        known = db.execute('SELECT fingerprint FROM snapshots WHERE fingerprint=?', (fingerprint,)).fetchone()
        if known:
            return {'receipt_id': rid, 'extraction_fingerprint': fingerprint, 'created': False,
                    'active': previous == fingerprint, 'request_count': len(requests)}
        if previous != supersede:
            raise FeedbackError('Receipt ID already has a different extraction. Supply its current fingerprint to supersede it.'
                                if previous else 'Cannot supersede an unknown extraction')
        # One source document cannot be silently registered under two receipt IDs.
        for value in source_hashes:
            duplicate = db.execute(
                'SELECT receipt_id FROM snapshots WHERE receipt_id<>? AND (image_sha=? OR original_image_sha=? OR ocr_sha=?)',
                (rid, value, value, value)).fetchone()
            if duplicate:
                raise FeedbackError('Source evidence is already registered to a different receipt')
        if not receipt:
            db.execute('INSERT INTO receipts(receipt_id,document_group) VALUES (?,?)', (rid, group or rid))
        db.execute('INSERT INTO snapshots VALUES (?,?,?,?,?,?,?,?,?,?)',
                   (fingerprint, rid, previous, canonical(extraction), str(source_path) if source_path else None,
                    manifest['image']['sha256'], manifest['original_image']['sha256'], manifest['ocr']['sha256'],
                    canonical(manifest), now()))
        db.executemany('INSERT INTO requests VALUES (?,?,?,?,?)',
                       [(fingerprint, req['review_id'], req['kind'], req['record_id'], canonical(req))
                        for req in requests])
        db.execute('UPDATE receipts SET head=? WHERE receipt_id=?', (fingerprint, rid))
        repository.audit(db, 'register_extraction', actor, {'receipt_id': rid, 'fingerprint': fingerprint,
                                                            'supersedes': previous, 'requests': len(requests)})
    return {'receipt_id': rid, 'extraction_fingerprint': fingerprint, 'created': True, 'active': True,
            'request_count': len(requests)}


def get_snapshot(db, receipt_id, fingerprint=None, active_only=False):
    receipt = db.execute('SELECT * FROM receipts WHERE receipt_id=?', (receipt_id,)).fetchone()
    if receipt is None:
        raise FeedbackError('Receipt is not registered')
    requested = fingerprint or receipt['head']
    snapshot = db.execute('SELECT * FROM snapshots WHERE fingerprint=? AND receipt_id=?',
                          (requested, receipt_id)).fetchone()
    if snapshot is None or (active_only and requested != receipt['head']):
        raise FeedbackError('Stale or unknown extraction fingerprint')
    return snapshot, requested == receipt['head']


def last_event(db, fingerprint, review_id):
    return db.execute(LATEST_EVENT, (fingerprint, review_id)).fetchone()


def list_requests(repository, receipt_id=None, kind=None, states=('PENDING', 'DEFERRED'), fingerprint=None):
    if kind and kind not in REVIEW_FIELDS:
        raise FeedbackError('Unknown review kind')
    if fingerprint and not receipt_id:
        raise FeedbackError('An extraction fingerprint requires a receipt ID')
    with repository.transaction() as db:
        return query_requests(db, receipt_id, kind, states, fingerprint)


def query_requests(db, receipt_id=None, kind=None, states=None, fingerprint=None):
    select = """
        SELECT request.*, h.head, s.receipt_id, event.state, event.revision, event.event_id
        FROM requests request JOIN snapshots s ON request.fingerprint=s.fingerprint
        JOIN receipts h ON s.receipt_id=h.receipt_id
        LEFT JOIN events event ON event.fingerprint=request.fingerprint AND event.review_id=request.review_id
            AND event.revision=(SELECT MAX(e.revision) FROM events e
                WHERE e.fingerprint=request.fingerprint AND e.review_id=request.review_id)
    """
    where = ['request.fingerprint=?' if fingerprint else 'request.fingerprint=h.head']
    parameters = [fingerprint] if fingerprint else []
    if receipt_id:
        where.append('s.receipt_id=?')
        parameters.append(receipt_id)
    if kind:
        where.append('request.kind=?')
        parameters.append(kind)
    result = []
    for row in db.execute(select + ' WHERE ' + ' AND '.join(where) + ' ORDER BY s.receipt_id, request.review_id',
                          parameters):
        status = (row['state'] or 'PENDING') if row['head'] == row['fingerprint'] else 'SUPERSEDED'
        if states is None or status in states:
            result.append(json.loads(row['payload']) | {
                'extraction_fingerprint': row['fingerprint'], 'state': status,
                'historical_state': row['state'] or 'PENDING', 'revision': row['revision'] or 0,
                'latest_event_id': row['event_id'],
            })
    return result


def inspect_request(repository, receipt_id, review_id, fingerprint=None):
    with repository.transaction() as db:
        snapshot, _ = get_snapshot(db, receipt_id, fingerprint)
        requests = query_requests(db, receipt_id, fingerprint=snapshot['fingerprint'])
        request = next((r for r in requests if r['review_id'] == review_id), None)
        if request is None:
            raise FeedbackError('Unknown review identifier for this extraction')
        rows = db.execute('SELECT payload FROM events WHERE fingerprint=? AND review_id=? ORDER BY revision',
                          (snapshot['fingerprint'], review_id))
        return {'request': request, 'history': [json.loads(row['payload']) for row in rows],
                'source_manifest': json.loads(snapshot['source_manifest'])}


def supplemental_request(repository, receipt_id, fingerprint, kind, reason, actor, region_ids=()):
    if kind not in {'missing_product', 'missing_return', 'receipt_layout', 'receipt_supplier', 'receipt_completeness'}:
        raise FeedbackError('Unsupported supplemental review kind')
    text(reason, 'reason')
    identifier(actor, 'reviewer')
    if any(type(i) is not int or i <= 0 for i in region_ids):
        raise FeedbackError('Source regions must be positive integers')
    region_ids = sorted(set(region_ids))
    with repository.transaction(write=True) as db:
        snapshot, _ = get_snapshot(db, receipt_id, fingerprint, active_only=True)
        extraction = json.loads(snapshot['payload'])
        sources = json.loads(snapshot['source_manifest'])
        evidence = []
        if region_ids:
            ocr = sources['ocr']
            if not ocr['path'] or not ocr['sha256'] or file_digest(ocr['path']) != ocr['sha256']:
                raise FeedbackError('Pinned OCR evidence is required for supplemental regions')
            data = read_json(ocr['path'])
            evidence = [r for r in data['regions'] if r['region_id'] in region_ids]
            if {e['region_id'] for e in evidence} != set(region_ids):
                raise FeedbackError('Supplemental review includes an unknown OCR region')
        manual = kind in {'missing_product', 'missing_return'}
        review_id = stable_id(receipt_id, kind, region_ids, reason if manual else kind if kind != 'receipt_layout' else 'layout')
        request = {
            'review_id': review_id, 'receipt_id': receipt_id, 'kind': kind, 'record_id': None,
            'fields': sorted(REVIEW_FIELDS[kind]), 'reason': reason,
            'source_region_ids': region_ids, 'ocr_evidence': evidence, 'image_path': extraction['image_path'],
            'ocr_source': extraction['ocr_source'], 'crop_paths': [], 'requires_owner_confirmation': True,
            'alternatives': None,
        }
        validate_request(request, receipt_id)
        prior = db.execute('SELECT payload FROM requests WHERE fingerprint=? AND review_id=?',
                           (fingerprint, review_id)).fetchone()
        if prior:
            if json.loads(prior['payload']) != request:
                raise FeedbackError('Supplemental request already exists with different evidence')
        else:
            db.execute('INSERT INTO requests VALUES (?,?,?,?,?)',
                       (fingerprint, review_id, kind, None, canonical(request)))
            repository.audit(db, 'register_supplemental_review', actor,
                             {'fingerprint': fingerprint, 'review_id': review_id, 'kind': kind})
        return request


def object_or_empty(value):
    return value if isinstance(value, dict) else {}


def field_options(request, record, extraction, field):
    kind = request['kind']
    alternative = request.get('alternatives')
    alt = object_or_empty(alternative)
    observed, suggested, choices = None, None, []
    if field == 'description' and record:
        observed, suggested = alt.get('original', record.get('raw_description')), alt.get('suggested')
        choices = [option['identity'] for option in object_or_empty(record.get('ocr_retry')).get('candidates') or []
                   if isinstance(option, dict) and isinstance(option.get('identity'), str)]
    elif field == 'catalog_product_id' and record:
        suggested = record.get('suggested_product_id') or record.get('matched_product_id')
        suggested = str(suggested) if suggested is not None else None
        choices = [str(candidate['product_id']) for candidate in record.get('catalog_candidates', [])
                   if isinstance(candidate, dict) and type(candidate.get('product_id')) in (int, str)]
    elif kind == 'footer_value':
        observed, suggested = alt.get('parsed_value'), alt.get('suggested_value')
        choices = [row['parsed_value'] for row in alt.get('alternatives') or []
                   if isinstance(row, dict) and row.get('parsed_value') is not None]
        choices.extend(alt[key] for key in ('recovered_printed_value', 'crop_suggested_value', 'candidate_parsed_value')
                       if alt.get(key) is not None)
    elif kind == 'receipt_layout':
        observed = extraction['layout']
    elif record and field != 'exact_transcription':
        observed = record.get(field)
        suggested = record.get(f'suggested_{field}')
        recovered = object_or_empty(alt.get('recovery')).get(field) or []
        choices = [r['text'] for r in recovered if isinstance(r, dict) and isinstance(r.get('text'), str)]
        if field in {'unit_cost', 'line_total', 'discount', 'original_price'}:
            from receipt_values import money
            choices = [format(parsed, '.2f') for value in choices if (parsed := money(value)) is not None]
    if field == 'unit':
        from quantity_parser import normalize_unit
        observed, suggested = normalize_unit(observed), normalize_unit(suggested)
    return {'observed': observed, 'suggested': suggested, 'alternatives': choices}


def resolve_fields(submission, request, record, extraction, catalog_ids):
    action = submission['action']
    entries = submission.get('fields', {})
    required = set(request['fields'])
    permitted = required | (IDENTITY_FIELDS | TRANSACTION_FIELDS
                            if request['kind'] in {'product_identity', 'return'} else set())
    if request['kind'] == 'transaction_fields':
        permitted |= {'discount', 'discount_basis'}
    if request['kind'] == 'handwriting':
        permitted |= {'record', 'transcription_disposition'}
    if request['kind'] == 'package_conversion':
        permitted |= {'catalog_product_id', 'quantity', 'unit', 'package_quantity'}
    if not set(entries) <= permitted:
        raise FeedbackError('Decision includes a field outside the review request')
    if action in {'DEFER', 'REJECT'}:
        if entries:
            raise FeedbackError('Defer and reject decisions carry reasons rather than field values')
        return {}, 'DEFERRED' if action == 'DEFER' else 'REJECTED'
    if not entries and action == 'ACCEPT':
        entries = {}
        for field in sorted(required):
            options = field_options(request, record, extraction, field)
            entries[field] = {'source': 'suggested' if options['suggested'] is not None else 'observed'}
    if not entries:
        raise FeedbackError('An accept or correct decision must resolve at least one field')
    resolved = {}
    for field, entry in sorted(entries.items()):
        source = entry['source']
        if source == 'corrected' and action != 'CORRECT':
            raise FeedbackError('A newly supplied value requires the CORRECT action')
        if field in {'exact_transcription', 'transcription', 'row', 'record', 'orientation',
                     'inspection_complete', 'supplier_profile'} and source != 'corrected':
            raise FeedbackError(f'{field} requires an explicit owner value')
        options = field_options(request, record, extraction, field)
        if source == 'corrected':
            selected = entry['value']
        elif source == 'alternative':
            index = entry['index']
            if type(index) is not int or index >= len(options['alternatives']):
                raise FeedbackError(f'Unknown {field} alternative')
            selected = options['alternatives'][index]
        else:
            selected = options[source]
        value = validate_value(field, selected)
        if field == 'catalog_product_id' and value not in catalog_ids:
            raise FeedbackError('Selected catalog ID does not exist')
        if field in {'row', 'record'}:
            if value.get('catalog_product_id') and value['catalog_product_id'] not in catalog_ids:
                raise FeedbackError('Manual record catalog ID does not exist')
            if request['kind'] in {'unresolved_return', 'missing_return'} and value['transaction_type'] != 'return':
                raise FeedbackError('An unresolved return can only become a return record')
            if request['kind'] == 'missing_product' and value['transaction_type'] != 'purchase':
                raise FeedbackError('A missing product request must resolve to a purchase')
        resolved[field] = {'source': source, 'value': value, **options}
        if source == 'alternative':
            resolved[field]['selected_alternative'] = entry['index']
    if 'transcription_disposition' in resolved and 'record' in resolved:
        raise FeedbackError('A non-transaction transcription cannot also create a transaction')
    completed = required <= resolved.keys()
    return resolved, 'RESOLVED' if completed else 'PENDING'


def checked_provenance(submission, request, fields, state, snapshot, extraction):
    learning = submission.get('learning')
    training = submission.get('training')
    if learning or training:
        if state != 'RESOLVED':
            raise FeedbackError('Learning and training require a resolved review request')
    if learning:
        if 'alias' in learning and (request['kind'] != 'product_identity' or 'catalog_product_id' not in fields):
            raise FeedbackError('Alias learning requires a separately verified catalog product ID')
        if 'contextual_ocr' in learning and (request['kind'] != 'product_identity' or
                                             'exact_transcription' not in fields or not training):
            raise FeedbackError('Contextual OCR learning requires exact source-aligned transcription')
        if 'supplier_rule' in learning:
            if not extraction.get('supplier', {}).get('profile') or request['kind'] not in {
                'product_identity', 'package_conversion', 'transaction_fields', 'footer_value', 'receipt_layout'
            }:
                raise FeedbackError('Supplier rule observations need a verified supplier profile and related review kind')
            rule = validate_supplier_observation(learning['supplier_rule'])
            values = {field: entry['value'] for field, entry in fields.items()}
            topic, payload = rule['topic'], rule['value']
            confirmed_field = {'purchase_unit': 'unit', 'price_basis': 'cost_basis',
                               'discount_basis': 'discount_basis'}.get(topic)
            if confirmed_field and values.get(confirmed_field) != payload:
                raise FeedbackError('Supplier observation must match the explicitly confirmed receipt field')
            if topic == 'package_conversion':
                if (request['kind'] != 'package_conversion'
                        or any(values.get(key) != payload[key] for key in ('catalog_product_id', 'units_per_package'))
                        or values.get('unit') != payload['purchase_unit']
                        or not values.get('package_quantity')
                        or values.get('package_quantity') != values.get('quantity')
                        or values.get('stock_quantity') != values['package_quantity'] * payload['units_per_package']):
                    raise FeedbackError('Supplier conversion requires a checked, product-scoped package observation')
    if training:
        field = 'transcription' if request['kind'] == 'handwriting' else 'exact_transcription'
        if field not in fields or request['kind'] not in {'handwriting', 'product_identity'}:
            raise FeedbackError('Crop training requires a separately entered exact transcription')
        source = next((r for r in request['ocr_evidence'] if r['region_id'] == training['region_id']), None)
        manifest = json.loads(snapshot['source_manifest'])
        if source is None or not source.get('bounding_box'):
            raise FeedbackError('Crop training needs a matching OCR region')
        for key in ('image', 'ocr'):
            pin = manifest[key]
            if not pin['observed'] or not Path(pin['path']).is_file() or file_digest(pin['path']) != pin['sha256']:
                raise FeedbackError('Crop training needs unchanged, pinned source image and OCR files')
        document = read_json(manifest['ocr']['path'])
        original = next((r for r in document['regions'] if r['region_id'] == training['region_id']), None)
        if original is None or any(original.get(key) != source.get(key) for key in ('text', 'bounding_box', 'polygon')):
            raise FeedbackError('Training region disagrees with the immutable source OCR')
        from hashlib import sha256
        from math import ceil, floor
        from PIL import Image

        try:
            with Image.open(manifest['image']['path']) as image:
                x1, y1, x2, y2 = original['bounding_box']
                box = floor(x1), floor(y1), ceil(x2), ceil(y2)
                if not (0 <= x1 < x2 <= image.width and 0 <= y1 < y2 <= image.height):
                    raise FeedbackError('Training region is outside the unchanged source image')
                if (box[2] - box[0]) * (box[3] - box[1]) > 8_000_000:
                    raise FeedbackError('Training region is too large to be an aligned text crop')
                crop = image.crop(box).convert('RGB')
                pixels = sha256(digest(crop.size).encode('ascii') + crop.tobytes()).hexdigest()
        except OSError as error:
            raise FeedbackError('Pinned training image could not be opened') from error
        training = {**training, 'source_crop_sha256': pixels}
    return learning, training


def submit(repository, submissions, *, catalog_products=None):
    if not isinstance(submissions, list) or not submissions or len(submissions) > 1000:
        raise FeedbackError('A feedback batch must contain 1 to 1000 decisions')
    for decision in submissions:
        validate_schema('feedback_decision_schema.json', decision)
        text(decision['reason'], 'reason')
        if type(decision['expected_revision']) is not int:
            raise FeedbackError('Expected revision must be an integer')
        if decision.get('training') and type(decision['training']['region_id']) is not int:
            raise FeedbackError('Training region must be an integer')
    catalog, errors = load_catalog() if catalog_products is None else (catalog_products, [])
    if errors:
        raise FeedbackError('The product catalog could not be loaded')
    catalog_ids = {str(p['product_id']) for p in catalog}
    events = []
    checked_sources = set()
    with repository.transaction(write=True) as db:
        for decision in submissions:
            event_id = decision['event_id']
            input_digest = digest(decision)
            duplicate = db.execute('SELECT payload,input_digest FROM events WHERE event_id=?', (event_id,)).fetchone()
            if duplicate:
                if duplicate['input_digest'] != input_digest:
                    raise FeedbackError('Event identifier was already used for a different decision')
                events.append(json.loads(duplicate['payload']))
                continue
            snapshot, _ = get_snapshot(db, decision['receipt_id'], decision['extraction_fingerprint'], active_only=True)
            if decision['action'] in {'ACCEPT', 'CORRECT'} and snapshot['fingerprint'] not in checked_sources:
                for pin in json.loads(snapshot['source_manifest']).values():
                    if pin['observed'] and (not Path(pin['path']).is_file() or file_digest(pin['path']) != pin['sha256']):
                        raise FeedbackError('Confirmation needs unchanged, pinned source evidence')
                checked_sources.add(snapshot['fingerprint'])
            row = db.execute('SELECT payload FROM requests WHERE fingerprint=? AND review_id=?',
                             (snapshot['fingerprint'], decision['review_id'])).fetchone()
            if row is None:
                raise FeedbackError('Review identifier is not registered on this extraction')
            request = json.loads(row['payload'])
            previous = last_event(db, snapshot['fingerprint'], decision['review_id'])
            revision = previous['revision'] if previous else 0
            if decision['expected_revision'] != revision:
                raise FeedbackError('Stale review revision')
            extraction = json.loads(snapshot['payload'])
            records = item_index(extraction)
            fields, state = resolve_fields(decision, request, records.get(request['record_id']), extraction, catalog_ids)
            learning, training = checked_provenance(decision, request, fields, state, snapshot, extraction)
            previous_id = previous['event_id'] if previous else None
            event = decision | {
                'fields': fields, 'state': state, 'revision': revision + 1, 'supersedes_event_id': previous_id,
                'record_id': request['record_id'], 'kind': request['kind'], 'verified_at': now(),
                'origin': repository.origin(db), 'source_evidence': request,
                'ocr_sha256': snapshot['ocr_sha'], 'image_sha256': snapshot['image_sha'],
                'knowledge_version': (extraction.get('learned_knowledge') or {}).get('version_id', 'BASELINE'),
                'learning': learning, 'training': training,
            }
            validate_schema('feedback_event_schema.json', event)
            db.execute('INSERT INTO events VALUES (?,?,?,?,?,?,?,?)',
                       (event_id, snapshot['fingerprint'], decision['review_id'], revision + 1,
                        previous_id, state, canonical(event), input_digest))
            repository.audit(db, 'submit_feedback', decision['reviewer'],
                             {'event_id': event_id, 'state': state, 'revision': revision + 1})
            events.append(event)
    return events

"""Export versioned training manifests from aligned, verified decisions."""
import hashlib
from io import BytesIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from attribute_extractor import extract_attributes
from receipt_io import file_digest, read_json, write_json
from region_recovery import crop_description
from owner_feedback.knowledge import identity_issues, knowledge_context
from owner_feedback.projection import project_receipt
from owner_feedback.repository import FeedbackError, digest

CATEGORIES = ('ocr_recognition', 'product_identity', 'layout_extraction', 'handwritten_transcription')


def existing_source(source, name):
    value = source.get(name, {})
    path = Path(value['path']) if value.get('path') else None
    if not path or not path.is_file() or not value.get('observed') or file_digest(path) != value.get('sha256'):
        raise FeedbackError(f'Pinned {name} file is missing or changed')
    return path


def dataset_split(group):
    return 'validation' if int(digest(group)[:8], 16) % 5 == 0 else 'train'


def covered_regions(source, ids):
    document = read_json(existing_source(source, 'ocr'))
    index = {r['region_id']: r for r in document['regions'] if isinstance(r, dict) and 'region_id' in r}
    if not ids or any(i not in index for i in ids):
        raise FeedbackError('Training sample needs regions in the source OCR')
    return index, [index[i] for i in sorted(set(ids))]


def sample_metadata(row, category, regions):
    event = row['event']
    ids = [r['region_id'] for r in regions]
    return {
        'sample_id': digest([category, row['image_sha'],
                             [r['bounding_box'] for r in regions]]),
        'category': category, 'receipt_id': event['receipt_id'], 'document_group': row['document_group'],
        'split': dataset_split(row['document_group']), 'source_image_sha256': row['image_sha'],
        'source_original_image_sha256': row['original_image_sha'],
        'source_image_path': row['source_manifest']['image']['path'],
        'source_ocr_sha256': row['ocr_sha'], 'source_ocr_path': row['source_manifest']['ocr']['path'],
        'ocr_region_ids': ids,
        'source_regions': [{'region_id': r['region_id'], 'bounding_box': r['bounding_box'],
                            'polygon': r.get('polygon'), 'text': r.get('text')} for r in regions],
        'verification': {'origin': event['origin'], 'event_id': event['event_id'], 'review_id': event['review_id'],
                         'reviewer': event['reviewer'], 'verified_at': event['verified_at'],
                         'extraction_fingerprint': event['extraction_fingerprint']},
    }


def training_candidates(db, repository, guard):
    for row in repository.effective_events(db):
        if guard.excludes(row):
            continue
        event = row['event']
        fields = {k: entry['value'] for k, entry in event['fields'].items()}
        training = event.get('training')
        identity = event['kind'] == 'product_identity' and 'catalog_product_id' in fields
        layout = event['kind'] == 'receipt_layout'
        if training or identity or layout:
            yield row, fields, training, identity, layout


def crop_sample(row, fields, training):
    evidence = row['event']['source_evidence']['ocr_evidence']
    region_id = training['region_id']
    source = row['source_manifest']
    image_path = existing_source(source, 'image')
    index, regions = covered_regions(source, [region_id])
    region = regions[0]
    reviewed = next((r for r in evidence if r['region_id'] == region_id), None)
    if reviewed is None or any(reviewed.get(k) != region.get(k) for k in ('text', 'bounding_box', 'polygon')):
        raise FeedbackError('Reviewed region differs from the pinned source OCR')
    with Image.open(image_path) as image:
        # Use the checked geometry and retain details about masked neighbors.
        crop, proof = crop_description(image, region, index.values())
        x1, y1, x2, y2 = region['bounding_box']
        if not (0 <= x1 < x2 <= image.width and 0 <= y1 < y2 <= image.height) or not proof['spatially_clean']:
            raise FeedbackError('Crop is outside the image or overlaps unconfirmed text')
    category, field = ('handwritten_transcription', 'transcription') if row['event']['kind'] == 'handwriting' else (
        'ocr_recognition', 'exact_transcription')
    sample = sample_metadata(row, category, regions)
    buffer = BytesIO()
    crop.save(buffer, format='PNG')
    bytes_value = buffer.getvalue()
    crop_digest = hashlib.sha256(bytes_value).hexdigest()
    sample.update(label=fields[field], exact_visible_text=True, crop_geometry=proof,
                  crop_sha256=crop_digest, crop_path=f'crops/{sample["sample_id"]}.png')
    return sample, bytes_value


def identity_sample(row, fields, context):
    event = row['event']
    catalog_id = fields['catalog_product_id']
    product = context[0].get(catalog_id)
    if product is None:
        raise FeedbackError('Catalog ID is stale')
    if identity_issues(fields['description'], product['product_name'], context[1], product['category']):
        raise FeedbackError('Verified description and catalog identity have conflicting specifications')
    original = next((r for r in row['extraction']['items'] if r.get('record_id') == event['record_id']), None)
    if original is None:
        raise FeedbackError('No linked original identity record')
    existing_source(row['source_manifest'], 'image')
    _, regions = covered_regions(row['source_manifest'], original.get('source_regions', {}).get('raw_description') or [])
    sample = sample_metadata(row, 'product_identity', regions)
    sample.update(label={'catalog_product_id': catalog_id, 'verified_description': fields['description'],
                         'attributes': extract_attributes(product['product_name'], context[1], product['category'])},
                  observed_description=original['raw_description'])
    return sample, None


def layout_sample(db, row, fields):
    event = row['event']
    reviewed = project_receipt(db, event['receipt_id'], event['extraction_fingerprint'])
    if reviewed['status'] != 'FULLY_REVIEWED' or fields['layout'] == 'unsupported':
        raise FeedbackError('Layout samples require an explicitly confirmed layout and fully reviewed receipt')
    rows = reviewed['items'] + reviewed['returns']
    if not rows or any(not r['source_region_ids'] for r in rows):
        raise FeedbackError('Layout samples require region-linked verified transactions')
    source = row['source_manifest']
    existing_source(source, 'image')
    _, regions = covered_regions(source, sorted({i for r in rows for i in r['source_region_ids']}))
    sample = sample_metadata(row, 'layout_extraction', regions)
    # Retain checked source and reviewed structure for downstream labeling.
    sample['label'] = {'layout': fields['layout'], 'rows': [
        {'record_id': r['record_id'], 'transaction_type': r['transaction_type'], 'fields': r['confirmed'],
         'ocr_region_ids': r['source_region_ids'], 'feedback_event_ids': r['review_event_ids']} for r in rows
    ]}
    return sample, None


def validate_dataset(samples, guard):
    groups, sources, crop_splits, count = {}, {}, {}, set()
    for sample in samples:
        key = sample['sample_id']
        if key in count:
            raise FeedbackError('Duplicate training sample ID')
        count.add(key)
        group, split = sample['document_group'], sample['split']
        if sample['receipt_id'] in guard.receipt_ids or group in guard.document_groups or (
                {sample['source_image_sha256'], sample.get('source_original_image_sha256'),
                 sample['source_ocr_sha256']} & guard.source_hashes):
            raise FeedbackError('Reserved example reached the training export')
        if groups.setdefault(group, split) != split or sources.setdefault(sample['source_image_sha256'], split) != split:
            raise FeedbackError('Training split leakage through a common document')
        if sample.get('crop_sha256') and crop_splits.setdefault(sample['crop_sha256'], split) != split:
            raise FeedbackError('Training split leakage through a repeated crop')
        if not sample['label'] or not sample['source_regions']:
            raise FeedbackError('Training sample lacks checked source evidence or verified label')


def export_dataset(repository, guard, destination, allow_simulated=False):
    destination = Path(destination)
    if destination.exists():
        raise FeedbackError('Dataset destination already exists')
    generated = {}
    content_ids = {}
    quarantined = set()
    skipped = []
    context = knowledge_context()
    with repository.transaction() as db:
        origin = repository.origin(db)
        if origin != 'OWNER' and not allow_simulated:
            raise FeedbackError('Simulated feedback cannot enter an owner training export')
        for row, fields, training, identity, layout in training_candidates(db, repository, guard):
            operations = []
            if training:
                operations.append(lambda: crop_sample(row, fields, training))
            if identity:
                operations.append(lambda: identity_sample(row, fields, context))
            if layout:
                operations.append(lambda: layout_sample(db, row, fields))
            for operation in operations:
                try:
                    sample, binary = operation()
                    physical_id = sample.get('crop_sha256') or sample['sample_id']
                    cid = ('image_crop' if sample.get('crop_sha256') else sample['category'], physical_id)
                    if cid in quarantined:
                        continue
                    prior = content_ids.get(cid)
                    if prior:
                        old = generated[prior][0]
                        if (old['label'] != sample['label'] or old['split'] != sample['split']
                                or old['category'] != sample['category']):
                            skipped.extend([{'event_id': e, 'reason': 'Competing or cross-split labels for the same evidence'}
                                            for e in (row['event_id'], old['verification']['event_id'])])
                            generated.pop(prior, None)
                            quarantined.add(cid)
                        continue
                    content_ids[cid] = sample['sample_id']
                    generated[sample['sample_id']] = (sample, binary)
                except (ValueError, KeyError, OSError) as error:
                    skipped.append({'event_id': row['event_id'], 'reason': str(error)})
    samples = [entry[0] for _, entry in sorted(generated.items())]
    validate_dataset(samples, guard)
    manifest = {
        'schema_version': '1.0', 'origin': origin, 'reserved_policy_fingerprint': guard.fingerprint,
        'split_strategy': 'document_group_hash_mod_5', 'counts': {
            category: sum(s['category'] == category for s in samples) for category in CATEGORIES
        },
        'sample_count': len(samples), 'skipped': skipped,
        'files': {category: f'{category}.json' for category in CATEGORIES},
        'contents_sha256': digest(samples),
    }
    version = digest(manifest)
    manifest['dataset_version'] = version
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.training-', dir=destination.parent) as temporary:
        staging = Path(temporary) / 'dataset'
        (staging / 'crops').mkdir(parents=True)
        for sample, binary in generated.values():
            if binary is not None:
                (staging / sample['crop_path']).write_bytes(binary)
        for category, name in manifest['files'].items():
            write_json(staging / name, [dict(s, dataset_version=version) for s in samples if s['category'] == category])
        write_json(staging / 'manifest.json', manifest)
        os.rename(staging, destination)
    return manifest

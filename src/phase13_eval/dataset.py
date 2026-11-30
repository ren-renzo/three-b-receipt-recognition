"""Evaluation registration, split audits and read-only overlap checks."""
import itertools
from pathlib import Path
import sqlite3
from contextlib import closing

from PIL import Image, ImageOps
from jsonschema import Draft202012Validator

from owner_feedback.repository import digest
from owner_feedback.splits import SplitGuard
from phase13_eval.freeze import check_file, probe_file, repository_path
from receipt_io import ROOT, read_json, write_json

CATEGORIES = ('development', 'reserved', 'independent', 'adaptive_support', 'adaptive_holdout')
EVALUATED = {'independent', 'adaptive_holdout'}


def validate_schema(name, value):
    schema = read_json(ROOT / 'schemas' / name)
    validator = Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)
    error = next(validator.iter_errors(value), None)
    if error:
        raise ValueError(f'Invalid {name} at {"/".join(map(str, error.absolute_path)) or "root"} ({error.validator})')


def read_registry(path):
    data = read_json(path)
    validate_schema('evaluation_dataset_schema.json', data)
    for sample in data['samples']:
        if Path(sample['receipt_id']).is_reserved():
            raise ValueError('Receipt identifier is a reserved filesystem name')
        for key in ('document_id', 'document_group', 'attested_by'):
            if not sample[key].strip():
                raise ValueError(f'Empty {key}')
    return data


def image_preview(path):
    if path.suffix.lower() in {'.heic', '.heif'}:
        from pillow_heif import register_heif_opener
        register_heif_opener()
    with Image.open(path) as raw:
        gray = ImageOps.exif_transpose(raw).convert('L')
        shape = min(gray.size) / max(gray.size)
        hashes = []
        for angle in (0, 90, 180, 270):
            thumb = gray.rotate(angle, expand=True).resize((9, 8), Image.Resampling.LANCZOS)
            pixels = list(thumb.get_flattened_data())
            bits = 0
            for y in range(8):
                for x in range(8):
                    bits = (bits << 1) | (pixels[9*y+x] > pixels[9*y+x+1])
            hashes.append(bits)
    return shape, hashes


def near_duplicates(entries, threshold=5):
    comparable = []
    unavailable = []
    for row in entries:
        source = row.get('image') or row.get('processed_image')
        if not source:
            unavailable.append(row['receipt_id'])
            continue
        try:
            ratio, hashes = image_preview(check_file(source))
        except (OSError, ValueError, Image.DecompressionBombError):
            unavailable.append(row['receipt_id'])
            continue
        comparable.append((row, source['sha256'], ratio, hashes))
    candidates = []
    for first, second in itertools.combinations(comparable, 2):
        a, ash, ar, ad = first
        b, bsh, br, bd = second
        if ash == bsh or abs(ar-br) > .08:
            continue
        distance = min((x ^ y).bit_count() for x in ad for y in bd)
        if distance <= threshold:
            candidates.append({'receipts': [a['receipt_id'], b['receipt_id']],
                               'categories': [a['category'], b['category']],
                               'image_sha256': sorted([ash, bsh]), 'dhash_distance': distance})
    return candidates, unavailable


def source_signatures(row):
    sources = [row.get('image'), row.get('processed_image'), *row.get('saved_ocr', [])]
    return {source['sha256'] for source in sources if source}


def cross_membership(entries, external, label):
    issues = []
    for row in entries:
        for other in external:
            matches = []
            if row['receipt_id'] == other.get('receipt_id'):
                matches.append('receipt_id')
            if row['document_group'] == other.get('document_group'):
                matches.append('document_group')
            if source_signatures(row) & set(other.get('source_sha256', [])):
                matches.append('source_sha256')
            if matches:
                issues.append({'category': row['category'], 'receipt_id': row['receipt_id'], 'reason': label,
                               'matched_on': matches, 'other_receipt_id': other.get('receipt_id')})
    return issues


def snapshot_support(snapshot):
    return [{
        'receipt_id': support['receipt_id'], 'document_group': support['document_group'],
        'source_sha256': [support.get(key) for key in ('image_sha256', 'original_image_sha256', 'ocr_sha256')
                          if support.get(key)],
    } for entry in snapshot['rules'] for support in entry['support']]


def feedback_membership(path):
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)) as db:
        origin = db.execute('SELECT origin FROM repository WHERE id=1').fetchone()[0]
        if origin != 'OWNER':
            raise ValueError('Only the owner repository belongs in the genuine feedback audit')
        return [{'receipt_id': rid, 'document_group': group, 'source_sha256': [v for v in hashes if v]}
                for rid, group, *hashes in db.execute("""
                    SELECT DISTINCT s.receipt_id, r.document_group, s.image_sha, s.original_image_sha, s.ocr_sha
                    FROM events e JOIN snapshots s ON e.fingerprint=s.fingerprint
                    JOIN receipts r ON s.receipt_id=r.receipt_id
                """)]


def training_membership(paths):
    members = []
    for directory in paths:
        manifest = read_json(directory / 'manifest.json')
        if manifest.get('origin') != 'OWNER':
            raise ValueError('A simulated export cannot stand in for genuine training membership')
        samples = []
        for name in manifest['files'].values():
            if Path(name).name != name:
                raise ValueError('Invalid training manifest path')
            rows = read_json(directory / name)
            if not isinstance(rows, list) or any(s.get('dataset_version') != manifest['dataset_version'] for s in rows):
                raise ValueError('Training export version mismatch')
            samples.extend(rows)
        if len(samples) != manifest.get('sample_count'):
            raise ValueError('Training export membership count mismatch')
        body = [{k: v for k, v in sample.items() if k != 'dataset_version'}
                for sample in sorted(samples, key=lambda row: row['sample_id'])]
        if (digest(body) != manifest.get('contents_sha256') or
                digest({k: v for k, v in manifest.items() if k != 'dataset_version'}) != manifest['dataset_version']):
            raise ValueError('Training export content fingerprint differs')
        for sample in samples:
            members.append({'receipt_id': sample['receipt_id'], 'document_group': sample['document_group'],
                            'source_sha256': [sample[k] for k in ('source_image_sha256',
                                'source_original_image_sha256', 'source_ocr_sha256') if sample.get(k)]})
    return members


def audit_dataset(manifest, registries=(), *, feedback=(), training=(), snapshot=None, visual=True):
    legacy = manifest['source_index']
    entries = list(legacy['development'] + legacy['reserved'])
    documents = []
    issues = []
    approvals = {}
    for path in registries:
        registry = read_registry(path)
        documents.append(probe_file(path))
        category = registry['category']
        for sample in registry['samples']:
            expected = 'feedback_support' if category == 'adaptive_support' else 'unseen'
            if sample['prior_use'] != expected:
                issues.append({'receipt_id': sample['receipt_id'], 'reason': 'Invalid prior-use attestation'})
            entries.append(dict(sample, category=category, group_provenance='explicit'))
        for row in registry.get('duplicate_reviews', []):
            pair = tuple(sorted(row['image_sha256']))
            prior = approvals.get(pair)
            if prior and prior != row['decision']:
                issues.append({'reason': 'Contradictory duplicate reviews', 'image_sha256': list(pair)})
            approvals[pair] = row['decision']
    for entry in entries:
        for source in [entry.get('image'), entry.get('processed_image'), *entry.get('saved_ocr', [])]:
            if source:
                try:
                    check_file(source)
                except ValueError as error:
                    issues.append({'receipt_id': entry['receipt_id'], 'reason': str(error)})
    for a, b in itertools.combinations(entries, 2):
        collisions = [k for k in ('receipt_id', 'document_id') if a[k] == b[k]]
        if a['category'] != b['category'] and a['document_group'] == b['document_group']:
            collisions.append('cross_split_document_group')
        if source_signatures(a) & source_signatures(b):
            collisions.append('duplicate_source_sha256')
        if collisions:
            issues.append({'receipts': [a['receipt_id'], b['receipt_id']], 'reason': 'Duplicate or leaked source',
                           'matched_on': collisions})
    heldout = [row for row in entries if row['category'] in EVALUATED | {'reserved'}]
    issues.extend(cross_membership(heldout, feedback, 'Feedback membership overlap'))
    issues.extend(cross_membership(heldout, training, 'Training membership overlap'))
    if snapshot:
        issues.extend(cross_membership(heldout, snapshot_support(snapshot), 'Knowledge support overlap'))
    near, unassessed = near_duplicates(entries) if visual else ([], [])
    by_receipt = {entry['receipt_id']: entry for entry in entries}
    for pair in near:
        reviewed = approvals.get(tuple(pair['image_sha256']))
        pair['review_disposition'] = reviewed
        intersects = set(pair['categories']) & EVALUATED
        first, second = (by_receipt[rid] for rid in pair['receipts'])
        same_split_group = (first['category'], first['document_group']) == (second['category'], second['document_group'])
        if intersects and reviewed != 'distinct_documents' and not same_split_group:
            issues.append({'receipts': pair['receipts'], 'reason': 'Near duplicate requires an explicit review'})
    for rid in unassessed:
        if any(r['receipt_id'] == rid and r['category'] in EVALUATED for r in entries):
            issues.append({'receipt_id': rid, 'reason': 'Visual duplicate check unavailable'})
    return {
        'manifest_id': manifest['manifest_id'], 'registries': documents, 'dataset': entries,
        'counts': {key: sum(row['category'] == key for row in entries) for key in CATEGORIES},
        'blocking_issues': issues, 'near_duplicate_candidates': near,
        'visual_check_unavailable': unassessed, 'visual_check_executed': visual,
        'membership': {'feedback_sources': len(feedback), 'training_samples': len(training),
                       'learned_snapshot': snapshot['version_id'] if snapshot else None,
                       'training_scope': 'Explicitly supplied owner exports'},
        'annotation_check': 'Ground truth is validated by the separate scoring stage',
    }


def guard_for_evaluation(registries, path=None):
    builtin = SplitGuard.load(path)
    ids, groups, hashes = set(builtin.receipt_ids), set(builtin.document_groups), set(builtin.source_hashes)
    for path in registries:
        data = read_registry(path)
        if data['category'] in EVALUATED:
            for row in data['samples']:
                ids.add(row['receipt_id'])
                groups.add(row['document_group'])
                hashes.update(source_signatures(row))
    return SplitGuard(frozenset(ids), frozenset(groups), frozenset(hashes))


def register_sample(registry, category, receipt_id, document_id, document_group, image, annotation,
                    attested_by, saved_ocr=None):
    value = read_registry(registry) if registry.exists() else {
        'schema_version': '1.0', 'category': category, 'samples': [],
    }
    if value['category'] != category or any(row['receipt_id'] == receipt_id for row in value['samples']):
        raise ValueError('Registry category or receipt ID conflicts with existing registration')
    sample = {
        'receipt_id': receipt_id, 'document_id': document_id, 'document_group': document_group,
        'image': probe_file(image), 'annotation': repository_path(annotation),
        'prior_use': 'feedback_support' if category == 'adaptive_support' else 'unseen',
        'attested_by': attested_by,
    }
    if saved_ocr:
        sample['saved_ocr'] = [probe_file(saved_ocr)]
    value['samples'].append(sample)
    validate_schema('evaluation_dataset_schema.json', value)
    write_json(registry, value)
    return sample


def write_template(path, entry):
    if path.exists():
        raise ValueError('Annotation template already exists')
    value = {'schema_version': '1.0', 'receipt_id': entry['receipt_id'], 'document_id': entry['document_id'],
             'document_group': entry['document_group'], 'image_sha256': entry['image']['sha256'],
             'supplier': None, 'document_type': None, 'expected_layout': None, 'expected_ambiguous': None,
             'verified': False, 'verified_by': None, 'items': [], 'returns': [], 'footer': None}
    validate_schema('evaluation_annotation_schema.json', value)
    write_json(path, value)
    return value

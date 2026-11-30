"""Read genuine owner feedback counts without writing to the repository."""
import json
from contextlib import closing
from pathlib import Path
import sqlite3

from owner_feedback.projection import project_receipt


def owner_status(path):
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        if db.execute('SELECT origin FROM repository WHERE id=1').fetchone()['origin'] != 'OWNER':
            raise ValueError('Owner feedback reporting requires the genuine owner repository')
        db.execute('BEGIN')
        events = [json.loads(row['payload']) for row in db.execute('SELECT payload FROM events')]
        status = db.execute('SELECT version_id FROM active_knowledge WHERE id=1').fetchone()['version_id']
        receipts = [r[0] for r in db.execute('SELECT receipt_id FROM receipts ORDER BY receipt_id')]
        from owner_feedback.reviews import query_requests
        requests = query_requests(db)
        reviewed = [project_receipt(db, rid) for rid in receipts]
        return {
            'origin': 'OWNER', 'registered_receipts': len(receipts), 'active_knowledge': status or 'BASELINE',
            'pending_requests': sum(row['state'] == 'PENDING' for row in requests),
            'deferred_requests': sum(row['state'] == 'DEFERRED' for row in requests),
            'submitted_decisions': len(events),
            'corrected_fields': sum(field['source'] == 'corrected' for e in events for field in e['fields'].values()),
            'accepted_suggestions': sum(field['source'] in {'suggested', 'alternative'}
                                        for e in events if e['action'] == 'ACCEPT' for field in e['fields'].values()),
            'reject_decisions': sum(e['action'] == 'REJECT' for e in events),
            'defer_decisions': sum(e['action'] == 'DEFER' for e in events),
            'fully_reviewed_receipts': sum(r['status'] == 'FULLY_REVIEWED' for r in reviewed),
            'resolved_feedback_events_with_learning_directives': sum(
                row['state'] == 'RESOLVED' and bool(event.get('learning'))
                for row in requests for event in events if event['event_id'] == row['latest_event_id']),
            'verified_learning_observations': db.execute('SELECT COUNT(*) FROM observations').fetchone()[0],
            'review_completion_seconds': None,
            'review_timing_status': 'No genuine review-session timing is available.',
        }



def score_confirmed(annotation, original, reviewed):
    """Grade only explicit owner values on rows linked without using those values."""
    from phase13_eval.alignment import align
    from phase13_eval.annotations import FIELDS
    from phase13_eval.scoring import Counts, format_metrics, same

    counts = Counts()
    linked = 0
    sections = {}
    for key in ('items', 'returns'):
        previous = original[key]
        confirmed = {row['record_id']: row for row in reviewed[key] if row['origin'] == 'extraction'}
        matched, ambiguous = align(annotation[key], previous, original.get('ocr_sha256'))
        sections[key] = {'reference_rows': len(annotation[key]), 'linked_rows': len(matched),
                         'ambiguous_links': len(ambiguous),
                         'manual_rows_without_original_alignment': sum(r['origin'] == 'manual' for r in reviewed[key])}
        for i, truth in enumerate(annotation[key]):
            target = previous[matched[i][0]] if i in matched else {}
            row = confirmed.get(target.get('record_id'), {}).get('confirmed', {})
            linked += bool(row)
            mapping = {'exact_transcription': 'visible_description', 'description': 'normalized_identity',
                       'catalog_product_id': 'catalog_product_id'} | {field: field for field in FIELDS}
            for field, label in mapping.items():
                prefix = f'{key}.{field}'
                value = truth.get(label)
                if value is None:
                    counts.record(f'{prefix}.confirmed_precision', unknown=1)
                    counts.record(f'{prefix}.confirmed_coverage', unknown=1)
                    continue
                supplied = row.get(field)
                counts.record(f'{prefix}.confirmed_coverage', int(supplied is not None), 1)
                counts.record(f'{prefix}.confirmed_precision',
                              int(supplied is not None and same(field, value, supplied)), int(supplied is not None))
    return {'status': 'measured' if linked else 'pending_genuine_row_confirmations',
            'sections': sections, 'metrics': format_metrics(counts.values),
            'method': 'Confirmed values are graded only on original aligned rows. Manual rows require explicit links.'}


def score_owner_receipt(path, manifest, receipt_id):
    """Score a development receipt that has genuine owner decisions in the local repository."""
    from phase13_eval.annotations import load_ground_truth
    from phase13_eval.reports import catalog_ids
    from owner_feedback.reviews import get_snapshot
    matches = [entry for entry in manifest['source_index']['development'] if entry['receipt_id'] == receipt_id]
    if len(matches) != 1:
        raise ValueError('Only the development queue participates in this owner-assisted experiment')
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN')
        if db.execute('SELECT origin FROM repository WHERE id=1').fetchone()['origin'] != 'OWNER':
            raise ValueError('Only genuine owner decisions can be scored in this workflow')
        snapshot, _ = get_snapshot(db, receipt_id)
        reviewed = project_receipt(db, receipt_id, snapshot['fingerprint'])
        original = json.loads(snapshot['payload'])
    annotation, source = load_ground_truth(matches[0], catalog_ids())
    report = score_confirmed(annotation, original, reviewed)
    return {'schema_version': '1.0', 'category': 'owner_reviewed_development', 'receipt_id': receipt_id,
            'manifest_id': manifest['manifest_id'], 'engine_version': manifest['engine_version'],
            'catalog_version': manifest['catalog_version'], 'extraction_fingerprint': snapshot['fingerprint'],
            'annotation': source, 'review_history_count': len(reviewed['review_history']), **report}

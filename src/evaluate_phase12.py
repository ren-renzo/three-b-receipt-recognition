"""Measure the Phase 12 workflow using only explicitly simulated decisions."""
from pathlib import Path
from tempfile import TemporaryDirectory

from feedback_fixtures import synthetic_decision, synthetic_receipt
from owner_feedback.knowledge import activate, build_version, decide_candidate, generate, load_version
from owner_feedback.projection import reviewed_receipt
from owner_feedback.repository import FeedbackError, Repository
from owner_feedback.reviews import list_requests, register, submit, supplemental_request
from owner_feedback.splits import SplitGuard
from owner_feedback.training import export_dataset
from receipt_io import file_digest, read_json, write_json
from receipt_pipeline import process_ocr, setup_recognition

DESCRIPTION = 'CHAIN GUIDE MIO SOUL125'


def verified_fields(description=DESCRIPTION, **extras):
    return {'description': description, 'quantity': 2, 'unit': 'PC', 'unit_cost': '12.50',
            'line_total': '25.00'} | extras


def evaluate(output, baseline, guard):
    output, baseline = Path(output), Path(baseline)
    if output.exists():
        raise FeedbackError('Evaluation output already exists. Choose a fresh directory.')
    report = read_json(baseline / 'consolidated_development_evaluation.json')
    guard = SplitGuard(guard.receipt_ids | {'synthetic-holdout'}, guard.document_groups, guard.source_hashes)
    knowledge = setup_recognition()
    output.mkdir(parents=True)
    input_paths = [baseline / f"{row['receipt_id']}_pipeline.json" for row in report['receipts']]
    initial_hashes = {path: file_digest(path) for path in input_paths}
    with TemporaryDirectory(dir=output) as temporary:
        repo = Repository(Path(temporary) / 'simulation.sqlite3')
        repo.initialize('SIMULATED')
        registrations = [register(repo, read_json(path), path) for path in input_paths]
        original_request_count = len(list_requests(repo))
        idempotent = sum(not register(repo, read_json(path), path)['created'] for path in input_paths)
        observations = []
        cases = output / 'synthetic_sources'
        for rid in ('syntax-source-a', 'syntax-source-bb', 'synthetic-holdout'):
            data, extraction, extraction_path, region = synthetic_receipt(cases, rid, knowledge)
            registration = register(repo, extraction, extraction_path)
            request = next(q for q in extraction['review_requests'] if q['kind'] == 'product_identity')
            observations.append(synthetic_decision(
                rid, registration, request, f'edit-{rid}', verified_fields(exact_transcription=DESCRIPTION),
                learning={'contextual_ocr': True}, training=region,
            ))
        name = 'synthetic-alias'
        label = 'YAMA BEARING 6004'
        _, extraction, path, _ = synthetic_receipt(cases, name, knowledge, description=label, printed=label)
        registration = register(repo, extraction, path)
        request = extraction['review_requests'][0]
        observations.append(synthetic_decision(name, registration, request, 'identify-bearing',
                                               verified_fields(label, catalog_product_id='1'),
                                               learning={'alias': 'equivalent_name'}))
        layout = supplemental_request(repo, name, registration['extraction_fingerprint'], 'receipt_layout',
                                      'Synthetic layout verification', 'synthetic-fixture', [4, 5, 6, 7])
        observations.append(synthetic_decision(name, registration, layout, 'verify-layout',
                                               {'layout': 'thermal_two_line'}))
        name = 'synthetic-handwriting'
        _, extraction, path, region = synthetic_receipt(
            cases, name, knowledge, handwritten=True, printed='Handwritten fixture text')
        registration = register(repo, extraction, path)
        observations.append(synthetic_decision(name, registration, extraction['review_requests'][0], 'transcribe-line',
                                               {'transcription': 'Handwritten fixture text'}, training=region))

        stored = submit(repo, observations)
        replay = submit(Repository(repo.path), observations)
        reviewed = reviewed_receipt(repo, 'syntax-source-a')
        attempts_blocked = {}
        stale = observations[0] | {'event_id': 'new-stale-event'}
        try:
            submit(repo, [stale])
            attempts_blocked['stale_revision'] = False
        except FeedbackError:
            attempts_blocked['stale_revision'] = True

        generated = generate(repo, guard)
        ocr_candidate = next(row for row in generated if row['rule']['kind'] == 'contextual_ocr')
        weak_alias = next(row for row in generated if row['rule']['kind'] == 'product_alias')
        try:
            decide_candidate(repo, guard, weak_alias['candidate_id'], 'approve',
                             'synthetic-adjudicator', 'Synthetic insufficient support test')
            attempts_blocked['insufficient_support'] = False
        except FeedbackError:
            attempts_blocked['insufficient_support'] = True
        decide_candidate(repo, guard, ocr_candidate['candidate_id'], 'approve', 'synthetic-adjudicator',
                         'Synthetic explicit policy approval')
        version = build_version(repo, guard, 'synthetic-adjudicator')
        activate(repo, guard, version['version_id'], 'synthetic-adjudicator', 'Synthetic activation')
        active = load_version(repo, guard, allow_simulated=True)
        replay_results = []
        for name, category, source_description in [
            ('syntax-source-a', 'same corrected source', 'CHAIN GUIDE HIO SOUL125'),
            ('new-synthetic-source', 'distinct synthetic image, same rule context', 'CHAIN GUIDE HIO SOUL125'),
            ('different-context', 'distinct synthetic image, different specification', 'CHAIN GUIDE HIO SOUL155'),
        ]:
            if name == 'syntax-source-a':
                data = read_json(cases / f'{name}_ocr.json')
            else:
                data, _, _, _ = synthetic_receipt(cases, name, knowledge, description=source_description)
            path = cases / f'{name}_ocr.json'
            before = process_ocr(data, path, knowledge)['items'][0]
            after = process_ocr(data, path, knowledge, learned_knowledge=active)['items'][0]
            replay_results.append({
                'case': category, 'baseline_description': before['product_name'], 'learned_description': after['product_name'],
                'rule_applied': bool(after.get('learned_suggestion')), 'classification': after['classification'],
            })
        activate(repo, guard, 'BASELINE', 'synthetic-adjudicator', 'Synthetic rollback', action='rollback')
        rolled_back = load_version(repo, guard, allow_simulated=True) is None
        export = export_dataset(repo, guard, output / 'synthetic_training', allow_simulated=True)
        result = {
            'schema_version': '1.0', 'origin': 'SIMULATED', 'genuine_owner_events': 0,
            'automatic_extraction_development': report['summary'],
            'registration': {'development_receipts': len(registrations), 'development_requests': original_request_count,
                             'idempotent_registrations': idempotent,
                             'source_files_unchanged': all(file_digest(path) == value for path, value in initial_hashes.items())},
            'feedback_replay': {'events_stored': len(stored), 'idempotent_replays': sum(a == b for a, b in zip(stored, replay)),
                                'blocked_attempts': attempts_blocked},
            'reviewed_fixture': {'status': reviewed['status'], 'confirmed_description_matches_fixture':
                                 reviewed['items'][0]['confirmed']['description'] == DESCRIPTION,
                                 'calculated_net_total': reviewed['totals']['calculated_net_total']},
            'knowledge': {'candidates': len(generated), 'activated_candidates': len(version['rules']),
                          'independent_support': len(ocr_candidate['independent_support']),
                          'version_id': version['version_id'], 'rolled_back': rolled_back,
                          'recognition_cases': replay_results},
            'training': export,
            'limitations': ['Synthetic decisions and policies were isolated in a temporary simulated repository.',
                            'Development results are automatic extraction metrics with learned knowledge disabled.',
                            'The distinct fixture image exercises an exact matched context; generalization is unmeasured.'],
        }
        if (not all(attempts_blocked.values()) or not rolled_back or reviewed['status'] != 'FULLY_REVIEWED'
                or [row['rule_applied'] for row in replay_results] != [True, True, False]):
            raise FeedbackError('A simulated feedback workflow check failed')
        write_json(output / 'phase12_evaluation.json', result)
    return result

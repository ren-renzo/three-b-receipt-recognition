"""Compare baseline and approved knowledge against exactly the same inputs."""
from collections import Counter
from pathlib import Path

from evaluate_thermal import compact
from phase13_eval.dataset import cross_membership, snapshot_support
from phase13_eval.freeze import check_file, input_plan, probe_file
from phase13_eval.reports import load_prediction, score_predictions
from phase13_eval.runner import run_predictions
from receipt_io import ROOT, read_json, write_json

NUMERIC = ('quantity', 'unit_cost', 'line_total', 'package_quantity', 'units_per_package', 'stock_quantity', 'discount')


def shared_ocr_plans(manifest, entries, output):
    plans = []
    needs_image = []
    for row in entries:
        if row.get('saved_ocr'):
            plan = input_plan(row, prefer_image=False)
            document = read_json(check_file(plan['source']))
            provenance = document.get('image_provenance') or {}
            if (provenance.get('original_sha256') != row['image']['sha256'] and
                    (plan.get('ocr_image') or {}).get('sha256') != row['image']['sha256']):
                raise ValueError('Adaptive saved OCR does not prove alignment with its registered original image')
            plans.append((row['receipt_id'], plan))
        else:
            needs_image.append((row['receipt_id'], input_plan(row)))
    if needs_image:
        generated = run_predictions(manifest, 'adaptive_holdout', needs_image, output / 'shared_image_stage')
        for row in generated['receipts']:
            prediction = load_prediction(row)
            if prediction:
                path = ROOT / prediction['ocr_source']
                data = read_json(path)
                plan = {'input_mode': 'saved_ocr', 'source': probe_file(path)}
                if data.get('image_path'):
                    plan['ocr_image'] = probe_file(ROOT / data['image_path'])
            else:
                plan = {'input_mode': 'unavailable', 'source': None, 'upstream_error': row.get('error')}
            plans.append((row['receipt_id'], plan))
    return sorted(plans)


def paired_outcomes(baseline, learned, output):
    if baseline['input_plan_sha256'] != learned['input_plan_sha256']:
        raise ValueError('Adaptive runs used different input fingerprints')
    changes = Counter()
    log = []
    for a, b in zip(baseline['receipts'], learned['receipts'], strict=True):
        if a['receipt_id'] != b['receipt_id']:
            raise ValueError('Adaptive receipt ordering differs')
        rid = a['receipt_id']
        before, after = load_prediction(a), load_prediction(b)
        if not before or not after:
            changes['processing_failures'] += 1
            log.append({'receipt_id': rid, 'status': 'failed_arm', 'baseline': a['status'], 'learned': b['status']})
            continue
        first, second = (read_json(output / arm / f'{rid}.json') for arm in ('baseline_score', 'learned_score'))
        by_reference = {r['expected_row_id']: r for r in first['purchase']['row_checks']} if first['annotation_status'] == 'scored' else {}
        after_reference = {r['expected_row_id']: r for r in second['purchase']['row_checks']} if second['annotation_status'] == 'scored' else {}
        first_items = {r['row_id']: r for r in before['items']}
        second_items = {r['row_id']: r for r in after['items']}
        changes['numeric_rows_compared'] += len(first_items.keys() & second_items.keys())
        changes['unpaired_rows'] += len(first_items.keys() ^ second_items.keys())
        changes['rows_considered_for_rules'] += len(second_items)
        changes['rules_applied'] += sum(bool(item.get('learned_suggestion')) for item in second_items.values())
        changes['rule_abstentions_or_no_scope_match'] += sum(not item.get('learned_suggestion') for item in second_items.values())
        for row_id in sorted(first_items.keys() & second_items.keys()):
            x, y = first_items[row_id], second_items[row_id]
            changed = [field for field in NUMERIC if x.get(field) != y.get(field)]
            changes['rows_with_numeric_changes'] += bool(changed)
            changes['product_identity_changes'] += x['product_name'] != y['product_name']
            if changed:
                log.append({'receipt_id': rid, 'row_id': row_id, 'numeric_changes': changed})
        for row_id in sorted(by_reference.keys() & after_reference.keys()):
            x, y = by_reference[row_id], after_reference[row_id]
            if not x['visible_reference']:
                continue
            reference = compact(x['visible_reference'])
            p, q = reference == compact(x['recognized']), reference == compact(y['recognized'])
            changes['description_reference_rows'] += 1
            changes['corrected_descriptions'] += not p and q
            changes['new_description_errors'] += p and not q
            learned_item = second_items.get(y['predicted_row_id'], {})
            if learned_item.get('learned_suggestion'):
                changes['rule_applications_with_visible_truth'] += 1
                changes['rules_with_wrong_visible_proposal'] += not q
            if p != q:
                log.append({'receipt_id': rid, 'expected_row_id': row_id, 'before_correct': p,
                            'after_correct': q, 'rule': learned_item.get('learned_suggestion')})
        changes['baseline_review_requests'] += len(before['review_requests'])
        changes['learned_review_requests'] += len(after['review_requests'])
    return {'counts': dict(changes), 'changes': log}


def compare_knowledge(manifest, audit, snapshot, output):
    if not snapshot or snapshot['origin'] != 'OWNER':
        raise ValueError('Genuine adaptive evaluation requires an approved, activated owner knowledge version')
    rows = [row for row in audit['dataset'] if row['category'] == 'adaptive_holdout']
    if not rows:
        raise ValueError('No genuine post-learning holdout receipts are registered')
    if audit['blocking_issues'] or cross_membership(rows, snapshot_support(snapshot), 'Knowledge support overlap'):
        raise ValueError('Adaptive holdout fails leakage checks')
    output.mkdir(parents=True, exist_ok=False)
    plans = shared_ocr_plans(manifest, rows, output)
    a = run_predictions(manifest, 'adaptive_holdout', plans, output / 'baseline_predictions')
    b = run_predictions(manifest, 'adaptive_holdout', plans, output / 'learned_predictions', snapshot=snapshot)
    baseline = score_predictions(manifest, a, audit, output / 'baseline_score')
    learned = score_predictions(manifest, b, audit, output / 'learned_score')
    comparison = paired_outcomes(a, b, output)
    report = {'category': 'genuine_adaptive_holdout', 'engine_version': manifest['engine_version'],
              'catalog_version': manifest['catalog_version'], 'baseline_knowledge': 'BASELINE',
              'learned_knowledge': snapshot['version_id'], 'input_plan_sha256': b['input_plan_sha256'],
              'baseline': baseline, 'learned': learned, 'comparison': comparison,
              'limitations': ['Identical OCR input is used for each arm. OCR recognition is evaluated separately.',
                              'Visible-reference changes describe reading differences. Catalog identity requires verified labels.']}
    write_json(output / 'comparison.json', report)
    return report

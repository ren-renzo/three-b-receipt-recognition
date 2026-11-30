"""Score preserved predictions and produce partitioned evaluation reports."""
from collections import defaultdict
from pathlib import Path

from catalog_loader import load_catalog
from phase13_eval.annotations import load_ground_truth
from phase13_eval.dataset import validate_schema
from phase13_eval.freeze import check_file, fingerprint, probe_file, verify_manifest
from phase13_eval.scoring import aggregate, receipt_report
from receipt_io import read_json, write_json

METHOD = [
    'Metrics pool numerators and denominators. Each per-layout report uses annotated expected layout.',
    'The overall summary is accompanied by input-mode partitions. Saved OCR is a conditional extraction experiment.',
    'Matching uses pinned OCR region overlap when available, then ordered visible-text evidence. No monetary or quantity field participates in matching.',
    'Pairs with a near-equivalent global alignment are withheld from matches and reported as missing and extra.',
    'Visible text and normalized identity use different targets. Punctuation and digits remain in strict and compact measurements.',
    'Unknown ground truth is reported separately. Missing applicable predictions count as incorrect and lower coverage.',
    'Suggestion precision is conditional on suggestions issued. Suggestion coverage uses all applicable rows.',
    'CER and WER include deletions for missing expected descriptions. Extra extracted rows count in structural precision.',
    'Literal specification retention tests the annotated string. Structured attributes and catalog IDs require independently verified labels.',
    'Legacy document groups are provisional. Small samples have descriptive results without uncertainty intervals.',
    'Cluster-bootstrap intervals require at least ten eligible document groups for the metric.',
]


def catalog_ids():
    data, errors = load_catalog()
    if errors:
        raise ValueError('Cannot load frozen catalog for evaluation')
    return {str(row['product_id']) for row in data}


def load_prediction(run_entry):
    if run_entry['status'] == 'failed':
        return None
    document = read_json(check_file(run_entry['prediction']))
    validate_schema('receipt_output_schema.json', document)
    if document['receipt_id'] != run_entry['receipt_id']:
        raise ValueError('Prediction receipt ID differs from the frozen input')
    return document


def check_run(manifest, run, audit):
    if run['manifest_id'] != manifest['manifest_id'] or (
            run['engine_version'], run['catalog_version']) != (manifest['engine_version'], manifest['catalog_version']):
        raise ValueError('Prediction manifest does not match the frozen experiment')
    category = run['category']
    entries = {row['receipt_id']: row for row in audit['dataset'] if row['category'] == category}
    ids = [row['receipt_id'] for row in run['receipts']]
    if len(ids) != len(set(ids)) or set(ids) != entries.keys():
        raise ValueError('Prediction receipt set differs from the registered category')
    plans = [(item['receipt_id'], item['input']) for item in run['receipts']]
    if fingerprint(plans) != run['input_plan_sha256']:
        raise ValueError('Prediction receipt plan hash differs')
    for item in run['receipts']:
        entry = entries[item['receipt_id']]
        if item['input_mode'] != item['input']['input_mode']:
            raise ValueError('Input-mode metadata differs across the prediction record')
        source = item['input'].get('source')
        if item['input_mode'] == 'original_image' and source != entry.get('image'):
            raise ValueError('Original-image prediction cites a different source image')
        if source:
            check_file(source)
        if item['input_mode'] == 'saved_ocr' and category != 'adaptive_holdout' and source not in entry.get('saved_ocr', []):
            raise ValueError('Saved OCR prediction has no frozen source reference')
    return entries


def legacy_group_audit(entries, frozen_catalog):
    identities = defaultdict(list)
    incomplete = []
    for entry in entries:
        if entry['category'] not in {'development', 'reserved'}:
            continue
        try:
            truth, proof = load_ground_truth(entry, frozen_catalog)
        except (OSError, ValueError, KeyError):
            incomplete.append(entry['receipt_id'])
            continue
        supplier = truth.get('supplier')
        number = proof['document_number']
        if supplier and number:
            key = (' '.join(supplier.upper().split()), str(number).strip().upper())
            identities[key].append(entry)
        else:
            incomplete.append(entry['receipt_id'])
    return {
        'partitions_compared': ['development', 'reserved'],
        'cross_split_matches': [[r['receipt_id'] for r in rows]
                                for rows in identities.values() if len({r['category'] for r in rows}) > 1],
        'unavailable_document_identifiers': incomplete,
        'method': 'Supplier and document-number comparison in the scoring stage',
    }


def score_predictions(manifest, run, audit, output):
    verify_manifest(manifest)
    if audit['manifest_id'] != manifest['manifest_id']:
        raise ValueError('Dataset audit belongs to a different freeze')
    entries = check_run(manifest, run, audit)
    output.mkdir(parents=True, exist_ok=False)
    expected_catalog = catalog_ids()
    rows = []
    annotation_checks = []
    document_signatures = defaultdict(list)
    metadata = {k: run[k] for k in ('category', 'engine_version', 'catalog_version', 'knowledge_version',
                                  'manifest_id')}
    for prediction in run['receipts']:
        rid = prediction['receipt_id']
        try:
            annotation, verification = load_ground_truth(entries[rid], expected_catalog)
        except (OSError, ValueError, KeyError) as error:
            row = {**metadata, 'receipt_id': rid, 'input_mode': prediction['input_mode'],
                   'prediction_status': prediction['status'], 'annotation_status': 'unscored',
                   'reason': str(error), 'prediction': prediction.get('prediction')}
            write_json(output / f'{rid}.json', row)
            annotation_checks.append({'receipt_id': rid, 'status': 'unscored', 'reason': str(error)})
            continue
        result = load_prediction(prediction)
        if result and (result.get('learned_knowledge') or {}).get('version_id', 'BASELINE') != run['knowledge_version']:
            raise ValueError('Prediction knowledge version differs from the run manifest')
        row = receipt_report(annotation, result, prediction, metadata)
        row['annotation'] = verification
        row['annotation_status'] = 'scored'
        rows.append(row)
        annotation_checks.append({'receipt_id': rid, 'status': 'verified', **verification})
        if verification['document_number'] and annotation.get('supplier'):
            document_signatures[(annotation['supplier'], verification['document_number'])].append(rid)
        write_json(output / f'{rid}.json', row)

    layouts = sorted({r['expected_layout'] for r in rows if r['expected_layout']})
    modes = sorted({r['input_mode'] for r in rows})
    by_layout = {layout: aggregate(rows, lambda row: row['expected_layout'] == layout) for layout in layouts}
    input_partitions = {mode: aggregate(rows, lambda row: row['input_mode'] == mode) for mode in modes}
    confusion = defaultdict(lambda: defaultdict(int))
    for r in rows:
        confusion[r['expected_layout'] or 'unknown_reference'][r['predicted_layout'] or 'no_result'] += 1
    report = {
        **metadata, 'attempted_receipts': len(run['receipts']),
        'prediction_failures': sum(row['status'] == 'failed' for row in run['receipts']),
        'unscored_annotations': len(run['receipts']) - len(rows), 'summary': aggregate(rows),
        'annotation_checks': annotation_checks, 'layout_confusion': {k: dict(v) for k, v in confusion.items()},
        'by_layout': by_layout, 'by_input_mode': input_partitions,
        'legacy_document_number_rechecks': [group for group in document_signatures.values() if len(group) > 1],
        'dataset_blocking_issues': audit['blocking_issues'], 'integrity_audit_sha256': fingerprint(audit),
        'legacy_cross_split_group_audit': legacy_group_audit(audit['dataset'], expected_catalog),
        'scoring_sources': [probe_file(Path(__file__).parent / filename) for filename in (
            'alignment.py', 'annotations.py', 'scoring.py', 'reports.py')],
        'method': METHOD,
    }
    for layout, metrics in by_layout.items():
        write_json(output / f'layout_{layout}.json', {**metadata, **metrics})
    for mode, metrics in input_partitions.items():
        write_json(output / f'input_{mode}.json', {**metadata, **metrics})
    failures = []
    for row in rows:
        failures.extend({**case, 'receipt_id': row['receipt_id'], 'source': row['source'],
                         'annotation': row['annotation']['file']} for case in row['failures'])
    failure_analysis = {
        **metadata, 'cases': failures, 'counts': report['summary']['failure_counts'],
        'provenance': 'Character edit categories are diagnostic candidates. Capture defects require image inspection.',
    }
    write_json(output / 'failure_analysis.json', failure_analysis)
    write_json(output / 'consolidated.json', report)
    return report

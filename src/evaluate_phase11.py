"""Evaluate all annotated development receipts through the unified pipeline."""
import argparse
from collections import Counter
from pathlib import Path

from evaluate_domain_accuracy import identity
from evaluate_thermal import align, compact, distance, equal, normalize, pct
from field_recovery import crop_evidence_runner
from receipt_io import ROOT, read_json, write_json
from receipt_pipeline import process_ocr, setup_recognition

FIELDS = ('quantity', 'unit', 'unit_cost', 'line_total', 'units_per_package')
SUGGESTION_FIELDS = ('quantity', 'unit_cost', 'line_total')
LAYOUTS = {'quotation': 'quotation', 'quotation_slip': 'quotation', 'delivery_receipt': 'delivery_receipt',
           'order_slip': 'handwritten_order_slip'}
FOOTER_KEYS = {'item_count': 'total_lines', 'total_quantity': 'total_quantity',
               'amount_due': 'receipt_total', 'cash_tendered': 'payments', 'total_paid': 'payments'}
DEFAULT_OUTPUT = ROOT / 'outputs' / 'phase11' / 'evaluation'
LIMITS = [
    'Development split only. Annotations are used for evaluation and layout labels.',
    'Rows are aligned monotonically using extracted text, independent of transaction values.',
    'Strict descriptions normalize casing and whitespace, and omit verified supplier suffixes from reference identities.',
    'CER counts missing expected descriptions as deletions. Extra rows are reported in row precision.',
    'Specification-level accuracy requires independently annotated attributes. Package size is reported when annotated.',
    'Catalog classification counts describe the output. Classification accuracy requires verified catalog IDs or review labels.',
]


def score_records(expected, predicted, receipt_id, domain=False, pairs=None):
    expected = [dict(row, raw_description=identity(row['raw_description'], receipt_id)[0])
                for row in expected]
    if pairs is None:
        pairs = align(expected, predicted)
    by_expected = {i: (j, sim) for i, j, sim in pairs}
    matched = {j for _, j, _ in pairs}
    metrics = Counter()
    denominators = Counter()
    rows = []
    for index, target in enumerate(expected):
        j, similarity = by_expected.get(index, (None, None))
        record = predicted[j] if j is not None else {}
        proposed = record.get('product_name' if domain else 'raw_description')
        raw = target['raw_description']
        strict = bool(record) and normalize(raw) == normalize(proposed)
        compact_match = bool(record) and compact(raw) == compact(proposed)
        metrics.update(strict=int(strict), compact=int(compact_match),
                       edits=distance(compact(raw), compact(proposed)), chars=len(compact(raw)))
        checks = {}
        for field in FIELDS:
            if target.get(field) is None:
                continue
            denominators[field] += 1
            checks[field] = equal(field, target[field], record.get(field))
            metrics[field] += checks[field]
        complete = strict and all(checks.values())
        metrics['complete'] += complete
        suggested_values = {}
        for field in SUGGESTION_FIELDS:
            name = f'suggested_{field}'
            suggested = record.get(name)
            if suggested is not None and target.get(field) is not None:
                denominators[name] += 1
                metrics[name] += equal(field, target[field], suggested)
                suggested_values[field] = suggested
        rows.append({'expected_row_id': target['row_id'], 'observed_row_id': record.get('row_id'),
                     'alignment_similarity': round(similarity, 4) if similarity is not None else None,
                     'strict_description': strict, 'compact_description': compact_match,
                     'transaction_fields': checks, 'complete_strict_record': complete,
                     'suggested_quantity': suggested_values.get('quantity'), 'suggested_values': suggested_values})
    return {
        'expected_products': len(expected), 'predicted_products': len(predicted), 'matched_products': len(pairs),
        'row_precision_pct': pct(len(pairs), len(predicted)),
        'row_recall_pct': pct(len(pairs), len(expected)),
        'row_f1_pct': pct(2 * len(pairs), len(predicted) + len(expected)),
        'strict_correct': metrics['strict'], 'strict_accuracy_pct': pct(metrics['strict'], len(expected)),
        'compact_correct': metrics['compact'], 'compact_accuracy_pct': pct(metrics['compact'], len(expected)),
        'character_edits': metrics['edits'], 'reference_characters': metrics['chars'],
        'compact_CER_pct': pct(metrics['edits'], metrics['chars']),
        'complete_strict_records': metrics['complete'],
        'complete_strict_accuracy_pct': pct(metrics['complete'], len(expected)),
        'numeric_fields': {field: {'correct': metrics[field], 'applicable': denominators[field],
                                   'accuracy_pct': pct(metrics[field], denominators[field])}
                           for field in (*FIELDS, *(f'suggested_{f}' for f in SUGGESTION_FIELDS))},
        'missing_rows': [row['row_id'] for i, row in enumerate(expected) if i not in by_expected],
        'extra_rows': [row['row_id'] for j, row in enumerate(predicted) if j not in matched],
        'row_checks': rows,
    }


def evaluate_receipt(annotation, result):
    if annotation.get('verified') is not True or annotation['receipt_id'] != result['receipt_id']:
        raise ValueError('A matching verified annotation is required')
    rid = result['receipt_id']
    expected = annotation['items']
    items = result['items']
    pairs = align(expected, items)
    expected_codes = {i: identity(row['raw_description'], rid)[1] for i, row in enumerate(expected)}
    codes = [(expected_codes[i], items[j].get('supplier_code')) for i, j, _ in pairs]
    kind = annotation['document_type']
    expected_layout = LAYOUTS.get(kind)
    if kind == 'sales_invoice':
        expected_layout = 'thermal_two_line' if 'vatable_sales' in annotation else 'complex_sales_invoice'
    footer = result.get('footer_validation') or {}
    footer_checks = {}
    for name, entry in footer.get('fields', {}).items():
        reference = annotation.get(FOOTER_KEYS.get(name, name))
        if reference is None:
            continue
        footer_checks[name] = {
            'status': entry['status'],
            'parsed_matches_reference': equal(name, reference, entry['parsed_value']),
            'suggested_matches_reference': (equal(name, reference, entry['suggested_value'])
                                           if entry['suggested_value'] is not None else None),
            'crop_printed_matches_reference': (equal(name, reference, entry['recovered_printed_value'])
                                               if entry.get('recovered_printed_value') is not None else None),
            'crop_suggestion_matches_reference': (equal(name, reference, entry['crop_suggested_value'])
                                                   if entry.get('crop_suggested_value') is not None else None),
        }
    reviews = result.get('review_requests', [])
    return {
        'review_completeness': {
            'requests': len(reviews),
            'with_ocr_evidence': sum(bool(r['ocr_evidence']) for r in reviews),
            'with_source_image': sum(bool(r['image_path']) for r in reviews),
            'with_crop': sum(bool(r['crop_paths']) for r in reviews),
            'by_kind': dict(Counter(r['kind'] for r in reviews)),
        },
        'receipt_id': rid,
        'layout': result['layout'], 'expected_layout': expected_layout,
        'routing_correct': result['layout'] == expected_layout,
        'routing_evidence': result['layout_detection'],
        'ocr_source': result['ocr_source'], 'ocr_sha256': result['ocr_sha256'],
        'structure': score_records(expected, items, rid, pairs=pairs),
        'domain': score_records(expected, items, rid, domain=True, pairs=pairs),
        'returns': score_records(annotation.get('returns', []), result['returns'], rid),
        'supplier_codes': {
            'expected': sum(code is not None for code in expected_codes.values()),
            'correctly_extracted': sum(code is not None and code == observed for code, observed in codes),
            'unexpected_extractions': sum(observed is not None and observed != code for code, observed in codes)
                                      + sum(item.get('supplier_code') is not None for j, item in enumerate(items)
                                            if j not in {index for _, index, _ in pairs}),
        },
        'unresolved_rows': len(result['unresolved_rows']),
        'unresolved_return_rows': len(result['unresolved_return_rows']),
        'discarded_ocr_regions': len(result['discarded_ocr_regions']),
        'retry_suggestions': sum(bool(i['ocr_retry']['changed']) for i in items),
        'footer_validation_status': result['footer_validation_status'],
        'footer_checks': footer_checks,
        'payment_method_match': (annotation.get('payment_method') == footer.get('payment_method')
                                 if 'payment_method' in annotation else None),
        'classification_counts': dict(Counter(i['classification'] for i in items)),
        'classification_accuracy': None,
        'timing': result['timing'],
    }


def aggregate(reports):
    metrics = Counter()
    correct = Counter()
    applicable = Counter()
    classifications = Counter()
    supplier_codes = Counter()
    review_coverage = Counter()
    review_kinds = Counter()
    for report in reports:
        for name in ('expected_products', 'predicted_products', 'matched_products',
                     'strict_correct', 'compact_correct', 'reference_characters', 'character_edits',
                     'complete_strict_records'):
            metrics[name] += report['domain'][name]
        for name, field in report['domain']['numeric_fields'].items():
            correct[name] += field['correct']
            applicable[name] += field['applicable']
        classifications.update(report['classification_counts'])
        supplier_codes.update(report['supplier_codes'])
        reviews = report.get('review_completeness', {})
        review_coverage.update({k: v for k, v in reviews.items() if k != 'by_kind'})
        review_kinds.update(reviews.get('by_kind', {}))
    return {
        'receipts': len(reports), 'routing_correct': sum(r['routing_correct'] for r in reports),
        **metrics,
        'row_precision_pct': pct(metrics['matched_products'], metrics['predicted_products']),
        'row_recall_pct': pct(metrics['matched_products'], metrics['expected_products']),
        'row_f1_pct': pct(2 * metrics['matched_products'], metrics['predicted_products'] + metrics['expected_products']),
        'strict_accuracy_pct': pct(metrics['strict_correct'], metrics['expected_products']),
        'compact_accuracy_pct': pct(metrics['compact_correct'], metrics['expected_products']),
        'compact_CER_pct': pct(metrics['character_edits'], metrics['reference_characters']),
        'complete_strict_accuracy_pct': pct(metrics['complete_strict_records'], metrics['expected_products']),
        'numeric_fields': {field: {'correct': correct[field], 'applicable': applicable[field],
                                   'accuracy_pct': pct(correct[field], applicable[field])}
                           for field in applicable},
        'matched_returns': sum(r['returns']['matched_products'] for r in reports),
        'expected_returns': sum(r['returns']['expected_products'] for r in reports),
        'unresolved_rows': sum(r['unresolved_rows'] for r in reports),
        'unresolved_return_rows': sum(r['unresolved_return_rows'] for r in reports),
        'supplier_codes': dict(supplier_codes),
        'review_completeness': {**review_coverage, 'by_kind': dict(review_kinds)},
        'classification_counts': dict(classifications),
        'classification_accuracy': None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument('--thermal-retry-dir', type=Path)
    crops = parser.add_mutually_exclusive_group()
    crops.add_argument('--recover-fields', action='store_true', help='Generate invoice and footer crop evidence for the development split')
    crops.add_argument('--field-recovery-dir', type=Path, help='Use evidence under RECEIPT_ID/field_recovery.json')
    parser.add_argument('--baseline-dir', type=Path, help='Compare against previous development evaluation files')
    parser.add_argument('--tabular-retry-dir', type=Path, default=ROOT / 'outputs' / 'description_retry')
    args = parser.parse_args()
    split = read_json(ROOT / 'dataset/splits/development.json')
    reserved = set(read_json(ROOT / 'dataset/splits/test.json')['receipt_ids'])
    if set(split['receipt_ids']) & reserved or split['split'] != 'development':
        parser.error('Development and reserved splits must be distinct')
    knowledge = setup_recognition()
    reports = []
    line_recognizer = None
    for rid in split['receipt_ids']:
        annotation = read_json(ROOT / 'dataset/annotations' / f'{rid}.json')
        deskewed = ROOT / 'outputs/deskew' / f'{rid}_deskewed_ocr.json'
        corrected = ROOT / 'outputs/ocr_corrected' / f'{rid}_ocr.json'
        path = deskewed if deskewed.is_file() else corrected
        data = read_json(path)
        # Evaluation setup for the previously verified profile and saved retry evidence.
        supplier_profile = 'delivery_compound' if rid == 'receipt_003' else None
        retry_dir = args.thermal_retry_dir if rid == 'receipt_022' else args.tabular_retry_dir
        field_runner = None
        if args.recover_fields:
            def field_runner(requests):
                nonlocal line_recognizer
                if line_recognizer is None:
                    from description_retry import initialize_line_recognizer
                    line_recognizer = initialize_line_recognizer()
                directory = args.output_dir / 'field_evidence' / rid
                return crop_evidence_runner(data, path, directory, line_recognizer)(requests)
        elif args.field_recovery_dir:
            evidence_path = args.field_recovery_dir / rid / 'field_recovery.json'
            if evidence_path.is_file():
                field_runner = crop_evidence_runner(data, path, evidence_path)
        result = process_ocr(data, path, knowledge, supplier_profile, retry_dir, field_runner=field_runner)
        report = evaluate_receipt(annotation, result)
        write_json(args.output_dir / f'{rid}_pipeline.json', result)
        write_json(args.output_dir / f'{rid}_evaluation.json', report)
        reports.append(report)
        print(rid, result['layout'], report['domain']['matched_products'], report['routing_correct'])
    by_layout = {layout: [r for r in reports if r['layout'] == layout]
                 for layout in sorted({r['layout'] for r in reports})}
    for layout, receipts in by_layout.items():
        write_json(args.output_dir / f'{layout}_evaluation.json',
                   {'layout': layout, 'summary': aggregate(receipts), 'receipts': receipts, 'limitations': LIMITS})
    summary = aggregate(reports)
    summaries = {k: aggregate(v) for k, v in by_layout.items()}
    if args.baseline_dir:
        before = read_json(args.baseline_dir / 'consolidated_development_evaluation.json')
        old_receipts = {r['receipt_id']: r for r in before['receipts']}
        if set(old_receipts) != {r['receipt_id'] for r in reports}:
            parser.error('Baseline contains a different development receipt set')
        write_json(args.output_dir / 'baseline_comparison.json', {
            'consolidated': {'before': before['summary'], 'after': summary},
            'layouts': {k: {'before': before['layout_summaries'].get(k), 'after': v} for k, v in summaries.items()},
            'receipts': {r['receipt_id']: {'before': old_receipts[r['receipt_id']], 'after': r} for r in reports},
        })
    write_json(args.output_dir / 'consolidated_development_evaluation.json',
               {'summary': summary, 'layout_summaries': summaries,
                'receipts': reports, 'limitations': LIMITS})
    print(f"Matched {summary['matched_products']}/{summary['expected_products']} purchases. "
          f"Correct layout for {summary['routing_correct']}/{summary['receipts']} receipts.")


if __name__ == '__main__':
    main()

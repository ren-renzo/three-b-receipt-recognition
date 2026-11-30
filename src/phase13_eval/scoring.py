"""Compute auditable metric counts and source-linked failure classifications."""
from collections import Counter, defaultdict
from difflib import SequenceMatcher
import json
import random

from evaluate_thermal import compact, distance, normalize, pct
from quantity_parser import normalize_unit
from receipt_values import money
from phase13_eval.alignment import align
from phase13_eval.annotations import ATTRIBUTES, FIELDS, FOOTER_AMOUNT_FIELDS
from phase13_eval.freeze import PROTOCOL

MONEY_FIELDS = {'unit_cost', 'line_total', 'discount'} | FOOTER_AMOUNT_FIELDS
CLASSIFICATIONS = ('EXISTING', 'NEW', 'REVIEW')
REMEDIES = {
    'layout_routing': 'Review layout evidence and broaden future layout coverage.',
    'missing_purchase': 'Inspect source row detection and capture additional layout examples.',
    'extra_purchase': 'Inspect source regions for duplicate rows, continuations or footer text.',
    'missing_return': 'Verify separate return sections and return labels.',
    'extra_return': 'Review source evidence for misplaced or duplicated return rows.',
    'alignment_ambiguous': 'Verify the row pairing from the source before assigning field errors.',
    'ocr_substitution_candidate': 'Compare the source characters and collect exact verified transcriptions.',
    'ocr_omission_candidate': 'Inspect cropping, print quality and potential truncated source regions.',
    'ocr_insertion_candidate': 'Inspect neighboring characters, merged regions and source attribution.',
    'description_reconstruction': 'Review the identity suggestion against verified text and specifications.',
    'incorrect_quantity': 'Verify field association and the purchase quantity with the owner.',
    'financial_field_error': 'Check price lanes and preserve the source-linked owner review.',
    'unverified_package_conversion': 'Collect explicit owner confirmation of package and price basis.',
    'footer_error': 'Inspect printed footer evidence separately from calculated values.',
    'specification_disagreement': 'Compare verified specifications before accepting the catalog or description.',
    'catalog_identity_error': 'Check independently verified identity and frozen catalog coverage.',
    'handwritten_review': 'Retain manual transcription and a source-linked review.',
    'orientation_review': 'Verify image orientation and source capture.',
    'engine_failure': 'Inspect the recorded input and the processing exception.',
}


def canonical_attribute(value):
    if isinstance(value, dict):
        return {key: canonical_attribute(member) for key, member in sorted(value.items())}
    if isinstance(value, list):
        return sorted((canonical_attribute(member) for member in value),
                      key=lambda item: json.dumps(item, sort_keys=True, default=str))
    return normalize(value) if isinstance(value, str) else value


def same(field, expected, actual):
    if actual is None:
        return expected is None
    if field in MONEY_FIELDS:
        value = money(expected)
        return value is not None and value == money(actual)
    if field == 'unit':
        return normalize_unit(expected) is not None and normalize_unit(expected) == normalize_unit(actual)
    if field == 'catalog_product_id':
        return str(expected) == str(actual)
    if isinstance(expected, (dict, list)):
        return canonical_attribute(expected) == canonical_attribute(actual)
    if isinstance(expected, str):
        return normalize(expected) == normalize(actual)
    return expected == actual and type(expected) is type(actual)


class Counts:
    def __init__(self):
        self.values = defaultdict(lambda: [0, 0, 0])

    def record(self, key, numerator=0, denominator=0, unknown=0):
        value = self.values[key]
        value[0] += numerator
        value[1] += denominator
        value[2] += unknown

    def field(self, label, field, expected, observed, suggestion=None, verified_absent=False, matched=True):
        applicable = expected is not None or verified_absent
        if not applicable:
            for suffix in ('accuracy', 'coverage', 'suggestion_precision', 'suggestion_coverage'):
                self.record(f'{label}.{suffix}', unknown=1)
            return None
        correct = matched and same(field, expected, observed)
        self.record(f'{label}.accuracy', int(correct), 1)
        self.record(f'{label}.coverage', int(observed is not None or verified_absent and correct), 1)
        self.record(f'{label}.suggestion_precision', int(suggestion is not None and same(field, expected, suggestion)),
                    int(suggestion is not None))
        self.record(f'{label}.suggestion_coverage', int(suggestion is not None), 1)
        return correct


def predicted_attr(row, key):
    values = row.get('product_attributes') or {}
    specifications = values.get('specifications') or {}
    if key == 'product_type':
        return (values.get('product_type') or {}).get('values')
    top = {'brand': 'brands', 'compatibility': 'compatibility', 'position': 'positions', 'variant': 'variants',
           'product_model': 'product_models'}
    codes = {'bearing_code': 'bearing_codes', 'battery_model': 'battery_models'}
    return values.get(top[key]) if key in top else specifications.get(codes.get(key, key))


def text_scores(counts, label, truth, candidate):
    if truth is None:
        for key in ('strict', 'compact', 'cer', 'wer', 'missing'):
            counts.record(f'{label}.{key}', unknown=1)
        return None
    expected, observed = normalize(truth), normalize(candidate)
    strict = bool(observed) and expected == observed
    a, b = compact(expected), compact(observed)
    counts.record(f'{label}.strict', int(strict), 1)
    counts.record(f'{label}.compact', int(bool(b) and a == b), 1)
    counts.record(f'{label}.cer', distance(a, b), len(a))
    counts.record(f'{label}.wer', distance(expected.split(), observed.split()), len(expected.split()))
    counts.record(f'{label}.missing', int(not observed), 1)
    return strict


def failure(kind, record=None, expected=None, field=None, **details):
    record = record or {}
    return {'category': kind, 'remediation': REMEDIES[kind], 'field': field,
            'expected_row_id': (expected or {}).get('row_id'),
            'predicted_row_id': record.get('row_id'), 'record_id': record.get('record_id'),
            'source_region_ids': record.get('source_regions', {}), **details}


def compare_section(counts, prefix, expected, predicted, ocr_sha, review_ids, failures):
    matched, ambiguous = align(expected, predicted, ocr_sha)
    used = {j for j, _ in matched.values()}
    counts.record(f'{prefix}.row.precision', len(matched), len(predicted))
    counts.record(f'{prefix}.row.recall', len(matched), len(expected))
    counts.record(f'{prefix}.row.f1', 2 * len(matched), len(expected) + len(predicted))
    missing = [row['row_id'] for i, row in enumerate(expected) if i not in matched]
    extra = [row['row_id'] for j, row in enumerate(predicted) if j not in used]
    failures.extend(failure(f'missing_{prefix}', expected=expected[i]) for i in range(len(expected)) if i not in matched)
    failures.extend(failure(f'extra_{prefix}', predicted[j]) for j in range(len(predicted)) if j not in used)
    failures.extend(failure('alignment_ambiguous', match=item) for item in ambiguous)
    rows = []
    for i, reference in enumerate(expected):
        j, evidence = matched.get(i, (None, None))
        row = predicted[j] if j is not None else {}
        truth = reference.get('visible_description')
        raw = row.get('raw_description')
        recognized = row.get('product_name') or row.get('suggested_description') or raw
        observed_correct = text_scores(counts, f'{prefix}.visible_ocr', truth, raw)
        visible_correct = text_scores(counts, f'{prefix}.recognized_vs_visible', truth, recognized)
        identity_correct = text_scores(counts, f'{prefix}.normalized_identity',
                                       reference.get('normalized_identity'), recognized)
        if row and truth:
            if not observed_correct:
                differences = SequenceMatcher(None, compact(truth), compact(raw), autojunk=False).get_opcodes()
                for tag, category in [('replace', 'ocr_substitution_candidate'), ('delete', 'ocr_omission_candidate'),
                                      ('insert', 'ocr_insertion_candidate')]:
                    if any(diff[0] == tag for diff in differences):
                        failures.append(failure(category, row, reference, raw=raw, expected_visible=truth))
            if observed_correct and not visible_correct:
                failures.append(failure('description_reconstruction', row, reference, recognized=recognized))
        checks = {}
        for field in FIELDS:
            correct = counts.field(f'{prefix}.transaction.{field}', field, reference.get(field), row.get(field),
                                   row.get(f'suggested_{field}'))
            checks[field] = correct
            if row and correct is False:
                kind = ('incorrect_quantity' if field in {'quantity', 'unit'} else 'financial_field_error'
                        if field in MONEY_FIELDS else 'unverified_package_conversion')
                failures.append(failure(kind, row, reference, field, observed=row.get(field),
                                        reference_value=reference.get(field)))
        verified = [val for val in checks.values() if val is not None]
        counts.record(f'{prefix}.complete_transaction_record', int(bool(verified) and all(verified)), int(bool(verified)),
                      unknown=int(not verified))
        annotated_core = all(checks[field] is not None for field in ('quantity', 'unit', 'unit_cost', 'line_total'))
        counts.record(f'{prefix}.fully_annotated_transaction_record', int(annotated_core and all(verified)),
                      int(annotated_core), unknown=int(not annotated_core))
        complete = bool(truth) and bool(verified)
        counts.record(f'{prefix}.complete_strict_record', int(complete and visible_correct and all(verified)),
                      int(complete), unknown=int(not complete))
        literal = reference.get('literal_specification')
        retain = bool(literal and compact(literal) in compact(recognized))
        counts.record(f'{prefix}.literal_specification_retention', int(retain), int(bool(literal)), int(not literal))
        if literal and not retain and row:
            failures.append(failure('specification_disagreement', row, reference, 'literal_specification',
                                    reference_value=literal, recognized=recognized))
        codes = reference.get('supplier_code')
        counts.field(f'{prefix}.supplier_code', 'supplier_code', codes, row.get('supplier_code'),
                     verified_absent='supplier_code' in reference.get('verified_absent', []), matched=bool(row))
        attribute_conflict = False
        for attribute in ATTRIBUTES:
            value = (reference.get('attributes') or {}).get(attribute)
            actual = predicted_attr(row, attribute)
            check = counts.field(f'{prefix}.attributes.{attribute}', attribute, value, actual)
            if check is False and actual:
                attribute_conflict = True
                failures.append(failure('specification_disagreement', row, reference, attribute,
                                        reference_value=value, observed=actual))
        rid = row.get('record_id')
        review = rid in review_ids
        counts.field(f'{prefix}.review_requirement', 'expected_review', reference.get('expected_review'),
                     review if row else None)
        catalog_id = reference.get('catalog_product_id')
        catalog_match = counts.field(f'{prefix}.catalog_id', 'catalog_product_id', catalog_id,
                                     row.get('matched_product_id'), row.get('suggested_product_id'))
        ranked = [str(candidate['product_id']) for candidate in row.get('catalog_candidates', [])
                  if candidate.get('product_id') is not None]
        for k in (1, 3, 5):
            counts.record(f'{prefix}.catalog_top_{k}_recall', int(catalog_id is not None and str(catalog_id) in ranked[:k]),
                          int(catalog_id is not None), int(catalog_id is None))
        if catalog_id is not None and row.get('matched_product_id') is not None:
            counts.record(f'{prefix}.incorrect_catalog_match_rate', int(catalog_match is False), 1)
            if catalog_match is False:
                failures.append(failure('catalog_identity_error', row, reference, 'catalog_product_id',
                                        reference_value=catalog_id, observed=row.get('matched_product_id')))
        counts.record(f'{prefix}.specification_conflict_escape_rate',
                      int(attribute_conflict and row.get('classification') == 'EXISTING'), int(attribute_conflict))
        classification = reference.get('classification')
        guess = row.get('classification')
        counts.field(f'{prefix}.classification', 'classification', classification, guess)
        if classification is not None:
            for name in CLASSIFICATIONS:
                true_positive = int(classification == guess == name)
                counts.record(f'{prefix}.classification.{name}.precision', true_positive, int(guess == name))
                counts.record(f'{prefix}.classification.{name}.recall', true_positive, int(classification == name))
        rows.append({'expected_row_id': reference['row_id'], 'predicted_row_id': row.get('row_id'),
                     'alignment': evidence, 'visible_reference': truth, 'visible_ocr': raw, 'recognized': recognized,
                     'field_matches': checks, 'normalized_identity_match': identity_correct,
                     'source_regions': row.get('source_regions', {}), 'catalog_id_match': catalog_match})
    return {'expected_records': len(expected), 'predicted_records': len(predicted), 'matched_records': len(matched),
            'missing_rows': missing, 'extra_rows': extra, 'ambiguous_alignments': ambiguous, 'row_checks': rows}


def receipt_report(annotation, result, run_entry, metadata):
    counts, failures = Counts(), []
    if not result:
        failures.append(failure('engine_failure', processing_error=run_entry.get('error')))
        result = {}
    layout = result.get('layout')
    expected_layout = annotation['expected_layout']
    result_status = result.get('status')
    counts.field('layout', 'layout', expected_layout, layout)
    counts.field('layout.ambiguous', 'expected_ambiguous', annotation.get('expected_ambiguous'),
                 (result.get('layout_detection') or {}).get('ambiguous'))
    counts.record('layout.unsupported_detection', int(layout == 'unsupported' and expected_layout == 'unsupported'),
                  int(expected_layout == 'unsupported'))
    if expected_layout is not None:
        counts.record('layout.incorrect_route_rate', int(layout != expected_layout), 1)
        if layout != expected_layout:
            failures.append(failure('layout_routing', expected_layout=expected_layout, predicted_layout=layout,
                                    layout_evidence=result.get('layout_detection')))
    if layout == 'handwritten_order_slip':
        failures.append(failure('handwritten_review', unresolved_groups=len(result['unresolved_rows'])))
    if result.get('orientation_requires_review'):
        failures.append(failure('orientation_review', orientation=(result.get('image_provenance') or {}).get('orientation')))
    requests = result.get('review_requests', [])
    review_ids = {q['record_id'] for q in requests if q.get('record_id')}
    items = compare_section(counts, 'purchase', annotation['items'], result.get('items', []),
                            result.get('ocr_sha256'), review_ids, failures)
    returns = compare_section(counts, 'return', annotation['returns'], result.get('returns', []),
                              result.get('ocr_sha256'), review_ids, failures)
    footer = result.get('footer_validation') or {}
    for field, reference in (annotation.get('footer') or {}).items():
        entry = footer.get('fields', {}).get(field, {})
        observed = footer.get('payment_method') if field == 'payment_method' else entry.get('parsed_value')
        correct = counts.field(f'footer.{field}', field, reference, observed, entry.get('suggested_value'))
        if correct is False:
            failures.append(failure('footer_error', field=field, reference_value=reference, observed=observed,
                                    source_evidence=entry.get('evidence', []), status=entry.get('status')))
    for key, predicate in [('image', lambda r: bool(r.get('image_path'))),
                           ('ocr', lambda r: bool(r.get('ocr_evidence'))),
                           ('crop', lambda r: bool(r.get('crop_paths')))]:
        counts.record(f'review.requests_with_{key}_evidence', sum(predicate(row) for row in requests), len(requests))
    return {
        **metadata, 'receipt_id': annotation['receipt_id'], 'document_group': annotation['document_group'],
        'input_mode': run_entry['input_mode'], 'prediction_status': run_entry['status'],
        'expected_layout': expected_layout, 'predicted_layout': layout, 'result_status': result_status,
        'source': {'input': run_entry['input'], 'prediction': run_entry.get('prediction'),
                   'ocr_source': result.get('ocr_source'), 'ocr_sha256': result.get('ocr_sha256')},
        'purchase': items, 'returns': returns, 'review_requests': len(requests),
        'classification_counts': dict(Counter(row.get('classification') for row in result.get('items', []))),
        'footer_validation_status': result.get('footer_validation_status'),
        'metrics': format_metrics(counts.values), 'failures': failures, 'performance': run_entry.get('performance'),
    }


def format_metrics(counts):
    return {key: {'numerator': n, 'denominator': d, 'percentage': pct(n, d), 'unknown_ground_truth': unknown}
            for key, (n, d, unknown) in sorted(counts.items())}


def aggregate(rows, select=None):
    select = select or (lambda row: True)
    chosen = [row for row in rows if select(row)]
    grouped = defaultdict(lambda: defaultdict(lambda: [0, 0, 0]))
    totals = Counts()
    for row in chosen:
        for key, metric in row['metrics'].items():
            n, d, unknown = metric['numerator'], metric['denominator'], metric['unknown_ground_truth']
            totals.record(key, n, d, unknown)
            pair = grouped[row['document_group']][key]
            pair[0] += n
            pair[1] += d
    metrics = format_metrics(totals.values)
    b = PROTOCOL['bootstrap']
    for key, metric in metrics.items():
        groups = [pair[key] for _, pair in sorted(grouped.items()) if pair[key][1]]
        metric['evaluated_document_groups'] = len(groups)
        if len(groups) >= b['min_document_groups']:
            rng = random.Random(b['seed'])
            sample = []
            for _ in range(b['replicates']):
                clusters = rng.choices(groups, k=len(groups))
                sample.append(sum(pair[0] for pair in clusters) / sum(pair[1] for pair in clusters))
            sample.sort()
            metric['cluster_bootstrap_95_pct'] = [round(100 * sample[int(q * (len(sample)-1))], 2)
                                                   for q in (.025, .975)]
    return {
        'receipts': len(chosen), 'expected_layouts': sorted({r['expected_layout'] for r in chosen if r['expected_layout']}),
        'input_modes': sorted({r['input_mode'] for r in chosen}),
        'document_groups': len(grouped), 'failed_receipts': sum(r['prediction_status'] == 'failed' for r in chosen),
        'purchase_records': {field: sum(r['purchase'][field] for r in chosen)
                             for field in ('expected_records', 'predicted_records', 'matched_records')},
        'return_records': {field: sum(r['returns'][field] for r in chosen)
                           for field in ('expected_records', 'predicted_records', 'matched_records')},
        'review_requests': sum(row['review_requests'] for row in chosen),
        'metrics': metrics,
        'failure_counts': dict(Counter(failure['category'] for row in chosen for failure in row['failures'])),
    }

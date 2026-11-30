"""Run layout routing and receipt extraction from an image or saved OCR."""
import argparse
import math
import re
import tempfile
from pathlib import Path
from time import perf_counter

from candidate_ranker import prepare_catalog
from column_detector import find_header_row
from catalog_loader import load_catalog, validate_catalog
from handwritten_extractor import review_handwritten
from field_recovery import crop_evidence_runner
from footer_recovery import attach_footer_recovery, footer_crop_requests
from invoice_recovery import invoice_crop_requests, recover_invoice_fields
from invoice_extractor import extract_invoice
from layout_router import RETURN_SIGNAL, TABULAR, detect_layout
from receipt_io import ROOT, file_digest, read_json, write_json
from receipt_recognition import evaluate_item, index_retry_products, load_retry_index
from row_detector import group_rows, prepare_regions
from review_evidence import build_review_requests
from transaction_validation import package_fields, validate_transaction
from supplier_code_extractor import load_supplier_profiles
from tabular_extractor import calculate_totals, extract_tabular, is_return_header, is_summary_row
from thermal_extractor import extract_thermal
from vocabulary_builder import load_vocabulary, normalize_vocabulary

SIGNED_AMOUNT = re.compile(r'^(?:[-\u2212]\s*[0-9]|\([0-9,]+\.[0-9]{2}\)$)')
SIGNED_FIELD = re.compile(
    r'(?:^|\s)[-\u2212]\s*[0-9]+(?:[.,][0-9]+)*(?:\s+(?:PCS?|BOX|CARTON|SET)\b|\s|$)', re.I)
RETURN_ROW = re.compile(r'^\s*(?:RETURNS?\s*$|RETURNED\s+|RETURN\s*[:#]|CREDIT\s*[:#])', re.I)


def setup_recognition():
    products, errors = load_catalog()
    invalid, catalog_warnings = validate_catalog(products)
    if errors or invalid:
        raise ValueError(f'Invalid product catalog: {errors + invalid}')
    vocabulary = normalize_vocabulary(load_vocabulary())
    return prepare_catalog(products, vocabulary), vocabulary, load_supplier_profiles(), catalog_warnings


def read_regions(data):
    if not isinstance(data, dict) or not isinstance(data.get('receipt_id'), str) or not data['receipt_id'].strip():
        raise ValueError('OCR input must identify the receipt')
    if not isinstance(data.get('regions'), list):
        raise ValueError('OCR input must contain a regions array')
    good, bad = [], []
    seen = set()
    for region in data['regions']:
        rid = region.get('region_id') if isinstance(region, dict) else None
        if type(rid) is int and rid > 0:
            if rid in seen:
                raise ValueError(f'Duplicate OCR region ID: {rid}')
            seen.add(rid)
        if (type(rid) is not int or rid <= 0
                or not isinstance(region.get('text'), str)):
            bad.append({'reason': 'Malformed region ID or text', 'region': region})
            continue
        box = region.get('bounding_box')
        confidence = region.get('confidence')
        if (not isinstance(box, (list, tuple)) or len(box) != 4
                or not all(type(v) in (int, float) and abs(v) <= 1e6 and math.isfinite(v) for v in box)
                or box[0] >= box[2] or box[1] >= box[3]
                or type(confidence) not in (int, float) or not 0 <= confidence <= 1):
            bad.append({'reason': 'Malformed region bounds or confidence', 'region': region})
            continue
        polygon = region.get('polygon')
        if polygon is not None and (not isinstance(polygon, list) or len(polygon) != 4
                or not all(isinstance(p, list) and len(p) == 2 and
                           all(type(v) in (int,float) and abs(v) <= 1e6 and math.isfinite(v) for v in p)
                           for p in polygon)):
            region = dict(region, polygon=None)
        if confidence < .5 or not region['text'].strip():
            bad.append({'reason': 'Empty or low-confidence OCR reading', 'region': region})
        else:
            good.append(region)
    return good, bad


def review_only(data, message, regions):
    return {
        'receipt_id': data['receipt_id'], 'items': [], 'returns': [],
        'unresolved_rows': [{'reason': message, 'regions': regions}],
        'unresolved_return_rows': [], 'footer_validation_status': 'not_validated',
    }


def transaction_risks(regions, layout):
    # Recognized tabular return sections are extracted separately by the
    # legacy strategy. Unscoped return indicators and signed amounts fail safe.
    rows = group_rows(regions) if layout in TABULAR else []
    legacy_excluded_ids = set()
    if rows:
        header, _ = find_header_row(rows)
        return_section = False
        footer = False
        for row in rows:
            if row['row_id'] < header['row_id']:
                continue
            footer |= is_summary_row(row)
            return_section |= row['row_id'] > header['row_id'] and is_return_header(row)
            if footer or return_section:
                legacy_excluded_ids.update(r['region_id'] for r in row['regions'])
    return [
        r['region_id'] for r in regions
        if (SIGNED_AMOUNT.match(r['text']) or SIGNED_FIELD.search(r['text']) or RETURN_ROW.match(r['text'])
            or RETURN_SIGNAL.search(r['text']))
        and r['region_id'] not in legacy_excluded_ids
    ]


def run_extractor(data, ocr_source, supplier_profile=None, profiles=None):
    valid, discarded = read_regions(data)
    usable = dict(data, regions=valid)
    regions = prepare_regions(valid)
    decision, context = detect_layout(regions)
    layout = decision['layout']
    flags = transaction_risks(regions, layout)
    flags.extend(
        r['region_id'] for e in discarded if e['reason'] == 'Empty or low-confidence OCR reading'
        if (r := e['region'])['confidence'] >= .25
        and (SIGNED_AMOUNT.match(r['text']) or SIGNED_FIELD.search(r['text']) or RETURN_ROW.match(r['text']) or RETURN_SIGNAL.search(r['text']))
    )
    try:
        if layout == 'handwritten_order_slip':
            result = review_handwritten(usable, regions, context['header'])
        elif flags:
            result = review_only(usable, 'Possible return, credit or signed transaction requires manual review', regions)
            result['unresolved_return_rows'] = [
                r for r in valid + [entry['region'] for entry in discarded if isinstance(entry['region'], dict)]
                if r.get('region_id') in flags
            ]
        elif layout in TABULAR:
            result = extract_tabular(usable, ocr_source, supplier_profile, profiles)
        elif layout == 'thermal_two_line':
            result = extract_thermal(usable)
        elif layout == 'complex_sales_invoice':
            result = extract_invoice(usable, regions, context['columns'])
        else:
            result = review_only(usable, decision['reason'], regions)
    except ValueError as error:
        result = review_only(usable, str(error), regions)
    result.update(layout=layout, layout_detection=decision, discarded_ocr_regions=discarded,
                  ocr_source=ocr_source, image_path=data.get('image_path'),
                  orientation_requires_review=data.get('orientation_requires_review', False),
                  possible_return_region_ids=flags)
    return result


def common_item(item, recognized=None, orientation_requires_review=False):
    record = dict(item)
    for field in ('quantity', 'suggested_quantity', 'suggested_unit_cost', 'suggested_line_total', 'unit', 'units_per_package',
                  'stock_quantity', 'unit_cost', 'line_total', 'raw_quantity'):
        record.setdefault(field, None)
    record.update(package_fields(record))
    invoice_amount = (record.get('transaction_evidence') or {}).get('adjacent_amount') or {}
    record['financial_validation'] = validate_transaction(
        record, invoice_amount.get('parsed_value') not in (None, '0.00'))
    record['requires_owner_confirmation'] = True
    record['original_description'] = record.get('original_description') or record.get('raw_description')
    record.setdefault('suggested_description', None)
    record['review_reasons'] = list(dict.fromkeys(record.get('warnings', []) + record.get('quantity_warnings', [])))
    if orientation_requires_review:
        record['review_reasons'].append('Orientation requires verification')
    financial_status = record['financial_validation']['status']
    if financial_status in {'mismatch', 'adjustment_unverified', 'price_basis_unverified'}:
        record['review_reasons'].append(f'Transaction validation is {financial_status}')
    if recognized is None:  # Returns retain transaction evidence and are never classified as purchases.
        record.update(classification=None, catalog_candidates=[], product_attributes=None, stock_quantity=None)
        return record
    classification = recognized['debug']['classification_result']
    ranking = classification['ranking']
    audit = recognized['debug']['ocr_retry']
    description = recognized['product_name']
    if description != record.get('raw_description'):
        record['suggested_description'] = description
    require_financial_review = financial_status in {'mismatch', 'adjustment_unverified', 'price_basis_unverified'}
    record.update(
        product_name=description,
        product_attributes=ranking['receipt_attributes'],
        catalog_candidates=ranking['top_candidates'],
        supplier_code=classification.get('supplier_code'),
        identity_classification=recognized['identity_classification'],
        classification='REVIEW' if orientation_requires_review or require_financial_review else recognized['classification'],
        matched_product_id=None if orientation_requires_review or require_financial_review else recognized['matched_product_id'],
        suggested_product_id=recognized['suggested_product_id'],
        ocr_retry=audit,
        possible_annotation=audit.get('possible_annotation'),
        recognition_provenance={
            key: value for key, value in classification.items() if key not in {'ranking', 'review_candidates'}
        } | {'supplier_code_extraction': ranking.get('supplier_code_extraction')},

    )
    if recognized.get('learned_suggestion'):
        record['learned_suggestion'] = recognized['learned_suggestion']
    if recognized['classification'] == 'REVIEW' and recognized['reason']:
        record['review_reasons'].append(recognized['reason'])
    return record


def summarize_observed_totals(records):
    if not records:
        return None
    totals = calculate_totals(records)
    quantity_count = sum(item.get('quantity') is not None for item in records)
    amount_count = sum(item.get('line_total') is not None for item in records)
    by_unit = {}
    for item in records:
        if item.get('unit') is not None and item.get('quantity') is not None:
            by_unit[item['unit']] = by_unit.get(item['unit'], 0) + item['quantity']
    return {
        **totals,
        'total_quantity': totals['total_quantity'] if quantity_count == len(records) else None,
        'observed_quantity_sum': totals['total_quantity'] if quantity_count else None,
        'total_amount': totals['total_amount'] if amount_count else None,
        'observed_quantity_rows': quantity_count,
        'observed_line_total_rows': amount_count,
        'quantity_by_unit': by_unit,
    }


def process_ocr(data, ocr_source, knowledge, supplier_profile=None, retry_dir=None, retry_runner=None,
                field_runner=None, learned_knowledge=None):
    start = perf_counter()
    prepared, vocabulary, profiles, catalog_warnings = knowledge
    if supplier_profile is not None and supplier_profile not in profiles:
        raise ValueError(f'Unknown supplier profile: {supplier_profile}')
    extraction = run_extractor(data, str(ocr_source), supplier_profile, profiles)
    rid = extraction['receipt_id']
    retry_report = None
    retries = {}
    if extraction['items']:
        if retry_runner:
            retry_report = retry_runner(extraction)
            retries = index_retry_products(rid, retry_report)
        elif retry_dir:
            retries = load_retry_index(rid, extraction, retry_dir)
    field_report = None
    if extraction['layout'] == 'complex_sales_invoice':
        requests = invoice_crop_requests(extraction, data['regions']) if field_runner else []
        field_report = field_runner(requests) if requests else None
        recover_invoice_fields(extraction, field_report)
    elif extraction['layout'] == 'thermal_two_line' and field_runner:
        requests = footer_crop_requests(extraction, data['regions'])
        field_report = field_runner(requests) if requests else None
        attach_footer_recovery(extraction.get('footer_validation'), field_report)
    orientation = extraction['orientation_requires_review']
    purchases = [
        common_item(item, evaluate_item(item, prepared, vocabulary, profiles,
                                       supplier_profile, retries.get(item['row_id']),
                                       learned_knowledge, extraction['layout']), orientation)
        for item in extraction['items'] if item.get('transaction_type') == 'purchase'
    ]
    returns = [common_item(item, orientation_requires_review=orientation) for item in
               extraction['returns'] + [i for i in extraction['items'] if i.get('transaction_type') == 'return']]
    unresolved = extraction['unresolved_rows']
    unresolved_returns = extraction['unresolved_return_rows']
    result = {
        **extraction,
        'schema_version': '1.0',
        'ocr_sha256': file_digest(ocr_source) if Path(ocr_source).is_file() else None,
        'image_provenance': data.get('image_provenance'),
        'supplier': {'profile': supplier_profile, 'name': profiles.get(supplier_profile, {}).get('supplier_name'),
                     'source': 'explicit_profile' if supplier_profile else 'unidentified'},
        'items': purchases,
        'returns': returns,
        'purchase_totals': summarize_observed_totals(purchases),
        'return_totals': summarize_observed_totals(returns),
        'footer_validation': extraction.get('footer_validation'),
        'footer_regions': extraction.get('footer_regions', []),
        'possible_annotations': extraction.get('possible_annotations', []),
        'retry_failures': [] if retry_report is None else retry_report['failures'],
        'field_recovery_failures': [] if field_report is None else field_report['failures'],
        'status': 'needs_review' if (orientation or unresolved or unresolved_returns or not purchases
                                    or any(e['reason'].startswith('Malformed') for e in extraction['discarded_ocr_regions'])
                                    or (retry_report and retry_report['failures'])
                                    or (field_report and field_report['failures'])
                                    or extraction['footer_validation_status'] == 'needs_review'
                                    or any(i['classification'] == 'REVIEW' for i in purchases))
                  else 'extracted',
        'requires_owner_confirmation': True,
        'catalog_warnings': catalog_warnings,
        'timing': {'ocr_seconds': data.get('processing_time_seconds'),
                   'image_stage_seconds': (data.get('image_provenance') or {}).get('elapsed_seconds'),
                   'field_recovery_seconds': field_report['elapsed_seconds'] if field_report else None,
                   'field_recovery_mode': field_report.get('mode') if field_report else None},
    }
    if learned_knowledge:
        result['learned_knowledge'] = {
            'version_id': learned_knowledge['version_id'], 'origin': learned_knowledge['origin'],
            'applied_rules': sorted({item['learned_suggestion']['candidate_id'] for item in purchases
                                     if item.get('learned_suggestion')}),
        }
    result['review_requests'] = build_review_requests(result, data)
    result['timing']['extraction_and_recognition_seconds'] = round(perf_counter() - start, 3)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--ocr-json', type=Path)
    source.add_argument('--image', type=Path)
    parser.add_argument('--receipt-id', help='Receipt ID for an image, or expected ID for saved OCR')
    parser.add_argument('--supplier-profile', help='Explicit verified supplier profile')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--work-dir', type=Path, default=ROOT / 'outputs' / 'receipt_pipeline')
    retry = parser.add_mutually_exclusive_group()
    retry.add_argument('--retry-dir', type=Path, help='Directory with existing source-aligned retry reports')
    retry.add_argument('--retry-descriptions', action='store_true', help='Rerun OCR on description crops')
    recovery = parser.add_mutually_exclusive_group()
    recovery.add_argument('--recover-fields', action='store_true', help='Use line OCR on invoice and thermal footer fields')
    recovery.add_argument('--field-evidence', type=Path, help='Reuse source-verified field crop OCR evidence')
    parser.add_argument('--knowledge-db', type=Path, help='Use approved active knowledge from this local feedback repository')
    parser.add_argument('--knowledge-version', help='Version to replay, or BASELINE to disable learned rules')
    parser.add_argument('--reserved-split', type=Path, help='Additional holdout manifest for knowledge validation')
    parser.add_argument('--no-deskew', action='store_true', help='Skip image deskew estimation')
    args = parser.parse_args()
    try:
        if args.output.resolve() in {p.resolve() for p in (args.image, args.ocr_json) if p is not None}:
            raise ValueError('Output must differ from input')
        knowledge = setup_recognition()
        learned_knowledge = None
        if args.knowledge_version not in (None, 'BASELINE') and not args.knowledge_db:
            raise ValueError('Specify --knowledge-db to load a knowledge version')
        if args.knowledge_db and args.knowledge_version != 'BASELINE':
            from owner_feedback.knowledge import load_version
            from owner_feedback.repository import Repository
            from owner_feedback.splits import SplitGuard

            learned_knowledge = load_version(Repository(args.knowledge_db), SplitGuard.load(args.reserved_split),
                                             args.knowledge_version)
        workspace = None
        model = None
        if args.ocr_json:
            ocr_source = args.ocr_json.resolve()
            data = read_json(ocr_source)
            if args.receipt_id and (not isinstance(data, dict) or args.receipt_id != data.get('receipt_id')):
                raise ValueError('Requested receipt ID does not match saved OCR')
        else:
            from receipt_image import recognize_image
            rid = args.receipt_id or args.image.stem
            args.work_dir.mkdir(parents=True, exist_ok=True)
            workspace = Path(tempfile.mkdtemp(prefix='receipt-', dir=args.work_dir))
            data, ocr_source, model = recognize_image(args.image, rid, workspace, not args.no_deskew)

        def live_retry(extraction):
            from description_retry import initialize_line_recognizer, retry_products
            from ocr_engine import initialize_ocr
            if not data.get('image_path'):
                raise ValueError('Description retry requires an image_path in saved OCR evidence')
            retry_workspace = workspace
            if retry_workspace is None:
                args.work_dir.mkdir(parents=True, exist_ok=True)
                retry_workspace = Path(tempfile.mkdtemp(prefix='receipt-', dir=args.work_dir))
            report = retry_products(model or initialize_ocr(), extraction, data, ocr_source,
                                    retry_workspace / 'description_retry', initialize_line_recognizer())
            write_json(retry_workspace / 'retry_report.json', report)
            return report

        def recover_fields(requests):
            from description_retry import initialize_line_recognizer
            if not data.get('image_path'):
                raise ValueError('Field recovery requires the source image_path')
            field_workspace = workspace
            if field_workspace is None:
                args.work_dir.mkdir(parents=True, exist_ok=True)
                field_workspace = Path(tempfile.mkdtemp(prefix='receipt-', dir=args.work_dir))
            runner = crop_evidence_runner(data, ocr_source, field_workspace / 'field_recovery',
                                          initialize_line_recognizer())
            return runner(requests)

        field_runner = (recover_fields if args.recover_fields else
                        crop_evidence_runner(data, ocr_source, args.field_evidence) if args.field_evidence else None)
        result = process_ocr(data, ocr_source, knowledge, args.supplier_profile, args.retry_dir,
                             live_retry if args.retry_descriptions else None, field_runner, learned_knowledge)
        write_json(args.output, result)
        print(f"{result['layout']} | {len(result['items'])} purchases | {len(result['returns'])} returns | {result['status']}")
    except (ValueError, OSError) as error:
        parser.exit(2, f'{error}\n')


if __name__ == '__main__':
    main()

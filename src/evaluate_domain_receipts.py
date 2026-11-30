"""Phase 10.9A: run product classification on saved receipt extractions.
No OCR rerun or inventory writes. Counts are not accuracy measurements.
"""
import argparse
import json
from collections import Counter
from pathlib import Path

from catalog_loader import load_catalog, validate_catalog
from vocabulary_builder import load_vocabulary, normalize_vocabulary
from candidate_ranker import prepare_catalog
from supplier_code_extractor import load_supplier_profiles
from ocr_candidate_selector import select_retry

ROOT = Path(__file__).resolve().parent.parent
INPUT = ROOT / 'outputs' / 'tabular'
OUTPUT = ROOT / 'outputs' / 'evaluation' / 'domain_receipt_evaluation.json'
RETRY_DIR = ROOT / 'outputs' / 'description_retry'


def load_retry_index(receipt_id, data):
    path = RETRY_DIR / f'{receipt_id}_description_retry.json'
    if not path.exists():
        return {}
    retry = json.loads(path.read_text(encoding='utf-8-sig'))
    if retry.get('receipt_id') != receipt_id or retry.get('ocr_source') != data.get('ocr_source') or retry.get('image_path') != data.get('image_path'):
        raise ValueError(f'Retry source mismatch: {path}; regenerate retry or use --no-retry')
    index = {}
    for product in retry['products']:
        if product.get('transaction_type') != 'purchase':
            continue
        key = product['product_id']
        if key in index:
            raise ValueError(f'Duplicate retry product: {receipt_id}/{key}')
        index[key] = product
    return index


def evaluate_item(item, prepared, vocabulary, profiles, profile, retry=None):
    raw = item.get('raw_description') or ''
    description = item.get('suggested_description') or raw
    result, retry_audit = select_retry(item, retry, prepared, vocabulary, profiles, profile)
    # Upstream suggestions may themselves contain recognition changes.
    # Do not promote uncertain rows to import-ready products.
    reasons = []
    if retry_audit['changed']:
        reasons.append('Alternative OCR candidate requires verification')
    if description != raw:
        reasons.append('Upstream description suggestion requires verification')
    if item.get('warnings') or item.get('quantity_warnings') or item.get('status') == 'needs_review':
        reasons.append('Upstream extraction requires review')
    for field in ('quantity', 'unit_cost', 'line_total'):
        if item.get(field) is None:
            reasons.append(f'Missing {field}')
    status = 'REVIEW' if reasons else result['classification']
    return {
        'row_id': item.get('row_id'),
        'product_name': result['matching_description'],
        'quantity': item.get('quantity'),
        'unit': item.get('unit'),
        'unit_cost': item.get('unit_cost'),
        'line_total': item.get('line_total'),
        'classification': status,
        'identity_classification': result['classification'],
        'matched_product_id': result['matched_product_id'] if status == 'EXISTING' else None,
        'suggested_product_id': result['matched_product_id'] or retry_audit.get('suggested_product_id'),
        'reason': '; '.join(reasons) if reasons else result['reason'],
        'requires_owner_confirmation': True,
        'debug': {'source_item': item, 'classification_result': result, 'ocr_retry': retry_audit},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--receipt', action='append', help='Receipt ID; repeat for multiple receipts. Default: all saved tabular files.')
    parser.add_argument('--supplier-profile', action='append', default=[], metavar='RECEIPT_ID=PROFILE', help='Explicitly select verified supplier profile per receipt.')
    parser.add_argument('--no-retry', action='store_true', help='Disable cached retry selection for baseline comparison.')
    args = parser.parse_args()
    profiles = load_supplier_profiles()
    selected = {}
    for entry in args.supplier_profile:
        receipt, sep, profile = entry.partition('=')
        if not sep or not receipt or profile not in profiles:
            parser.error(f'Invalid supplier profile assignment: {entry}')
        selected[receipt] = profile
    files = sorted(INPUT.glob('*_tabular.json'))
    if args.receipt:
        files = [p for p in files if p.name.removesuffix('_tabular.json') in args.receipt]
        missing = set(args.receipt) - {p.name.removesuffix('_tabular.json') for p in files}
        if missing:
            parser.error(f'Missing receipt files: {sorted(missing)}')
    if not files:
        parser.error(f'No saved tabular receipt files in {INPUT}')
    products, errors = load_catalog()
    validation_errors, warnings = validate_catalog(products)
    if errors or validation_errors:
        raise SystemExit(str(errors + validation_errors))
    vocabulary = normalize_vocabulary(load_vocabulary())
    prepared = prepare_catalog(products, vocabulary)
    reports = []
    counts = Counter()
    identity_counts = Counter()
    for path in files:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
        receipt_id = data.get('receipt_id') or path.name.removesuffix('_tabular.json')
        profile = selected.get(receipt_id)
        retries = {} if args.no_retry else load_retry_index(receipt_id, data)
        rows = [evaluate_item(item, prepared, vocabulary, profiles, profile, retries.get(item['row_id'])) for item in data['items']]
        # Returns are preserved separately and never treated as incoming stock.
        returns = data.get('returns', [])
        row_counts = Counter(row['classification'] for row in rows)
        counts.update(row_counts)
        identity_counts.update(row['identity_classification'] for row in rows)
        print(f'\n{receipt_id} | profile={profile} | purchases={len(rows)} | returns={len(returns)}')
        for row in rows:
            print(f"  {row['row_id']} | {row['classification']} | {row['product_name']} | ID={row['matched_product_id']}")
        print(dict(row_counts))
        for row in rows:
            audit = row['debug']['ocr_retry']
            if audit['changed']:
                print(f"  RETRY {row['row_id']} | {audit['selected_source']} | {audit['selected_text']} | {audit['reason']}")
        reports.append({'receipt_id': receipt_id, 'supplier_profile': profile,
                        'items': rows, 'returns_not_classified': returns,
                        'unresolved_rows': data.get('unresolved_rows', []),
                        'unresolved_return_rows': data.get('unresolved_return_rows', []),
                        'orientation_requires_review': data.get('orientation_requires_review'),
                        'requires_owner_confirmation': True})
    summary = {'receipts': len(reports), 'catalog_products': len(products),
               'purchase_rows': sum(counts.values()),
               'retry_suggestions_selected': sum(row['debug']['ocr_retry']['changed'] for report in reports for row in report['items']),
               'classification_counts': {k: counts[k] for k in ('EXISTING', 'NEW', 'REVIEW')},
               'identity_classification_counts': {k: identity_counts[k] for k in ('EXISTING', 'NEW', 'REVIEW')},
               'returns_not_classified': sum(len(r['returns_not_classified']) for r in reports),
               'unresolved_rows': sum(len(r['unresolved_rows']) for r in reports)}
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps({'summary': summary, 'warnings': warnings, 'receipts': reports}, indent=2, ensure_ascii=False, default=str), encoding='utf-8')
    print('\nDOMAIN RECEIPT EVALUATION SUMMARY\n' + json.dumps(summary, indent=2))
    print(f'\nSaved to: {OUTPUT}')


if __name__ == '__main__':
    main()

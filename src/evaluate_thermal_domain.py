"""Apply shared domain recognition to saved thermal records, then evaluate separately."""
import argparse
import json
from collections import Counter
from pathlib import Path
from copy import deepcopy
from catalog_loader import load_catalog, validate_catalog
from vocabulary_builder import load_vocabulary, normalize_vocabulary
from candidate_ranker import prepare_catalog
from supplier_code_extractor import load_supplier_profiles
from evaluate_domain_receipts import evaluate_item, load_retry_index
from evaluate_thermal import evaluate, FIELDS

ROOT = Path(__file__).resolve().parent.parent


def recognize(data, prepared, vocabulary, profiles, retries=None):
    if data.get('layout') != 'thermal_two_line':
        raise ValueError('Expected thermal_two_line extraction')
    ids = [i['row_id'] for i in data['items']]
    if len(ids) != len(set(ids)):
        raise ValueError('Duplicate source row IDs')
    rows = []
    for item in data['items']:
        row = evaluate_item(deepcopy(item), prepared, vocabulary, profiles, None,
                            (retries or {}).get(item['row_id']))
        if row['row_id'] != item['row_id'] or any(row[f] != item[f] for f in FIELDS):
            raise ValueError('Domain recognition changed row ID or transaction field')
        # Thermal layout and orientation remain experimental regardless of identity.
        row['classification'] = 'REVIEW'
        row['matched_product_id'] = None
        row['requires_owner_confirmation'] = True
        rows.append(row)
    return {'receipt_id': data['receipt_id'], 'layout': data['layout'],
            'ocr_source': data.get('ocr_source'), 'image_path': data.get('image_path'),
            'orientation_requires_review': data.get('orientation_requires_review'),
            'requires_owner_confirmation': True, 'items': rows,
            'returns_not_classified': data.get('returns', []),
            'unresolved_rows': data.get('unresolved_rows', []),
            'unresolved_return_rows': data.get('unresolved_return_rows', []),
            'purchase_totals': data['purchase_totals'],
            'footer_validation_status': data.get('footer_validation_status'),
            'summary': {'purchase_rows': len(rows),
                        'classification_counts': dict(Counter(r['classification'] for r in rows)),
                        'identity_classification_counts': dict(Counter(r['identity_classification'] for r in rows)),
                        'retry_suggestions_selected': sum(bool(r['debug']['ocr_retry']['changed']) for r in rows)}}


def compare(annotation, extraction, domain):
    if domain['receipt_id'] != extraction['receipt_id']:
        raise ValueError('Domain receipt ID mismatch')
    raw = evaluate(annotation, extraction)
    refined = deepcopy(extraction)
    by_id = {r['row_id']: r for r in domain['items']}
    if len(by_id) != len(domain['items']) or set(by_id) != {r['row_id'] for r in extraction['items']}:
        raise ValueError('Domain row coverage mismatch')
    for item in refined['items']:
        result = by_id[item['row_id']]
        if any(result[f] != item[f] for f in FIELDS):
            raise ValueError('Transaction field changed')
        item['raw_description'] = result['product_name']
    final = evaluate(annotation, refined)
    pairs = lambda report: [(r['expected_row_id'], r['predicted_row_id']) for r in report['rows']]
    if pairs(raw) != pairs(final):
        raise ValueError('Description alignment changed; inspect matches manually before comparing scores')
    return {'receipt_id': extraction['receipt_id'], 'baseline': raw['summary'],
            'domain': final['summary'], 'recognition': domain['summary'],
            'numeric_fields_preserved': True, 'rows': [dict(r, baseline_description=b['predicted_description']) for b,r in zip(raw['rows'],final['rows'])],
            'limitations': raw['limitations'] + ['No classification truth; all thermal rows require review.']}


def save(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False, default=str), encoding='utf-8')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--receipt', default='receipt_022')
    p.add_argument('--use-retry', action='store_true', help='Use aligned cached crop OCR evidence; default is baseline without retry')
    args = p.parse_args(); rid = args.receipt
    if not rid.startswith('receipt_') or not rid[8:].isdigit(): p.error('Invalid receipt ID')
    data = json.loads((ROOT/'outputs'/'thermal'/f'{rid}_thermal.json').read_text(encoding='utf-8-sig'))
    if data['receipt_id'] != rid: p.error('Receipt ID mismatch')
    products, errors = load_catalog(); validation_errors, warnings = validate_catalog(products)
    if errors or validation_errors: raise SystemExit(str(errors + validation_errors))
    vocabulary = normalize_vocabulary(load_vocabulary())
    retries = load_retry_index(rid, data) if args.use_retry else {}
    if args.use_retry and not retries: p.error('No cached retry evidence found')
    report = recognize(data, prepare_catalog(products, vocabulary), vocabulary, load_supplier_profiles(), retries)
    report['catalog_warnings'] = warnings
    suffix = '_retry' if args.use_retry else ''
    out = ROOT/'outputs'/'evaluation'
    save(out/f'{rid}_thermal_domain{suffix}.json', report)
    for row in report['items']:
        print(f"{row['row_id']} | {row['classification']} | {row['product_name']}")
    annotation = json.loads((ROOT/'dataset'/'annotations'/f'{rid}.json').read_text(encoding='utf-8-sig'))
    metrics = compare(annotation, data, report)
    save(out/f'{rid}_thermal_domain{suffix}_evaluation.json', metrics)
    print(json.dumps({k:v for k,v in metrics.items() if k != 'rows'}, indent=2, ensure_ascii=False))

if __name__ == '__main__': main()

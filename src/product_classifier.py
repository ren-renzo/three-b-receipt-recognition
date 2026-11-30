"""Conservative product classification; all results require owner confirmation."""
import json
from collections import Counter
from pathlib import Path

from catalog_loader import load_catalog, validate_catalog, compact_text
from vocabulary_builder import load_vocabulary, normalize_vocabulary
from candidate_ranker import prepare_catalog, rank_candidates, canonicalize_text
from supplier_code_extractor import load_supplier_profiles

ROOT_DIR = Path(__file__).resolve().parent.parent
OUTPUT_PATH = ROOT_DIR / 'outputs' / 'classification' / 'classification_test.json'
CLOSE_CONFLICT_SIMILARITY = 55.0  # Experimental, not a calibrated probability.


def canonical_words(text, vocabulary):
    # Preserve punctuation and repeated words, unlike a loose token set.
    return Counter(canonicalize_text(text, vocabulary).split())


def classify_ranking(ranking, vocabulary):
    original = ranking['original_description']
    suggested = ranking['suggested_description']
    identity = ranking.get("matching_description", suggested)
    supplier = ranking.get("supplier_code_extraction") or {}
    attributes = ranking['receipt_attributes']
    candidates = ranking['all_candidates']
    eligible = [c for c in candidates if c['is_relevant'] and not c['blocked_by_conflict']]
    changed_chars = compact_text(original) != compact_text(suggested)
    exact = [c for c in eligible if canonical_words(identity, vocabulary) ==
             canonical_words(c['product_name'], vocabulary) and
             not c['uncertain_attributes']]
    close_conflicts = [c for c in candidates if c['blocked_by_conflict'] and
                       max(c['score_components']['compact_similarity'],
                           c['score_components']['token_similarity']) >= CLOSE_CONFLICT_SIMILARITY and
                       any(c['score_components'][k] > 0 for k in
                           ('brand', 'product_type', 'specification', 'compatibility'))]
    status = 'REVIEW'
    matched_id = None
    if not original.strip():
        reason = 'Empty description'
    elif changed_chars:
        reason = 'OCR character correction requires verification'
    elif supplier.get('extraction_method') in {'catalog_supported_suffix', 'model_supported_suffix'}:
        reason = 'Joined supplier suffix requires verification'
    elif len(exact) == 1 and len(eligible) == 1:
        status = 'EXISTING'
        matched_id = exact[0]['product_id']
        reason = 'Unique canonical name match without recognized attribute conflicts or missing fields'
    elif eligible:
        reason = 'Potential match, but identity or variant is uncertain'
    elif close_conflicts:
        reason = 'Similar catalog product has conflicting attributes; verify OCR and variant'
    elif not candidates:
        reason = 'Empty catalog; cannot assess product identity'
    elif attributes['product_type']['source'] != 'product_name':
        reason = 'Product type is unknown or inferred'
    elif len(attributes['product_type']['values']) != 1:
        reason = 'Product type is ambiguous'
    else:
        status = 'NEW'
        reason = 'Recognized product type and no plausible catalog match; proposed new product'
    return {
        'classification': status,
        'reason': reason,
        'original_description': original,
        'suggested_description': suggested,
        'matching_description': identity,
        'supplier_profile': ranking.get('supplier_profile'),
        'supplier_code': ranking.get('supplier_code'),
        'matched_product_id': matched_id,
        'review_candidates': eligible[:3] if eligible else close_conflicts[:3],
        'requires_owner_confirmation': True,
        'ranking': ranking,
    }


def classify_product(description, prepared_catalog, vocabulary, category=None, supplier_profile=None, supplier_profiles=None):
    return classify_ranking(rank_candidates(description, prepared_catalog, vocabulary, category=category, supplier_profile=supplier_profile, supplier_profiles=supplier_profiles), vocabulary)


def main():
    products, loading_errors = load_catalog()
    validation_errors, warnings = validate_catalog(products)
    if loading_errors or validation_errors:
        raise SystemExit(str(loading_errors + validation_errors))
    vocabulary = normalize_vocabulary(load_vocabulary())
    prepared = prepare_catalog(products, vocabulary)
    # Development fixtures based on the current 13-product snapshot.
    cases = [
        ('BEARING YAMA 6004', 'EXISTING', 1),
        ('YAMA BEARING 6301', 'EXISTING', 2),
        ('MAKOTO CLUTCH CABLE RAIDER150I', 'EXISTING', 3),
        ('SUNTAL CLUTCH CABLE TMX SUPREMO', 'EXISTING', 4),
        ('MOTOTEK PENETRATING OIL 160ML', 'EXISTING', 5),
        ('FCC CLUTCH LINING 4PCS/SET HD3', 'EXISTING', 6),
        ('VORMAX REAR SPROCKET RAIDER 150 428-42T', 'EXISTING', 7),
        ('YSK FRONT SPROCKET BLACK 428 14T VEGA/STX', 'EXISTING', 8),
        ('PETRON 4T 200ML', 'EXISTING', 9),
        ('SYPOWER 12N3L', 'EXISTING', 10),
        ('SYPOWER YTX5A', 'EXISTING', 11),
        ('OTAKA SPROCKET BOLT BC175', 'EXISTING', 12),
        ('SMASH115 KICKER', 'EXISTING', 13),
        ('BEARING YAMA 6302 ZZ', 'REVIEW', None),
        ('YSK FRONT SPROCKET 428-15T VEGA/STX', 'REVIEW', None),
        ('SYP0WER12N3LCAS', 'REVIEW', None),
        ('SYP0WERI2N3LCAS', 'REVIEW', None),
        ('CARBURET0R28MM', 'REVIEW', None),
        ('0TAKA BRAKESH0E XRM110', 'REVIEW', None),
        ('CARBURETOR 28MM', 'NEW', None),
        ('', 'REVIEW', None),
    ]
    results = []
    profiles = load_supplier_profiles()
    supplier_cases = [
        ("SYPOWER 12N3L CAS", "EXISTING", 10),
        ("SYPOWER 12N3LCAS", "REVIEW", None),
        ("SYP0WER12N3LCAS", "REVIEW", None),
        ("SYP0WERI2N3LCAS", "REVIEW", None),
        ("SYPOWER YB4L ELS", "REVIEW", None),
        ("OTAKA CDI LF110LUS", "REVIEW", None),
    ]
    cases = [(*case, None) for case in cases] + [(*case, "delivery_compound") for case in supplier_cases]
    cases.append(("SYPOWER 12N3L CAS", "REVIEW", None, None))
    for description, expected, expected_id, profile in cases:
        result = classify_product(description, prepared, vocabulary, supplier_profile=profile, supplier_profiles=profiles)
        result['expected'] = expected
        result['test_supplier_profile'] = profile
        result['expected_product_id'] = expected_id
        result['passed'] = (result['classification'] == expected and
                            result['matched_product_id'] == expected_id)
        results.append(result)
        print(f"\n{description or '(empty)'}\n  {result['classification']} | ID: {result['matched_product_id']}\n  {result['reason']}\n  Test: {'PASSED' if result['passed'] else 'FAILED'}")
    summary = {'total_tests': len(results), 'passed': sum(r['passed'] for r in results),
               'failed': sum(not r['passed'] for r in results),
               'classification_counts': dict(Counter(r['classification'] for r in results))}
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(json.dumps({'summary': summary, 'warnings': warnings, 'results': results},
                                      indent=4, ensure_ascii=False, default=str), encoding='utf-8')
    print('\nCLASSIFICATION SUMMARY\n' + json.dumps(summary, indent=4))
    print(f'\nSaved to: {OUTPUT_PATH}')
    if summary['failed']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()

"""Supplier suffix suggestions. Joined suffixes always require human review."""
import json
import re
from pathlib import Path
from catalog_loader import load_catalog, validate_catalog, normalize_text, compact_text

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT_DIR / 'knowledge' / 'supplier_aliases.json'
OUTPUT_DIR = ROOT_DIR / 'outputs' / 'supplier_codes'


def load_supplier_profiles():
    return json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'))['supplier_profiles']


def extract_supplier_code(description, profiles, supplier_profile=None, products=None, vocabulary=None):
    text = normalize_text(description)
    result = dict(original_description=description, matching_description=text,
                  supplier_profile=supplier_profile, supplier_code=None,
                  extraction_method=None, requires_confirmation=True, evidence=None)
    profile = profiles.get(supplier_profile)
    if not profile or profile.get('code_position') != 'suffix':
        return result
    codes = sorted({normalize_text(c) for c in profile['known_codes'] if c}, key=lambda c: (-len(c), c))
    names = {compact_text(p['product_name']) for p in (products or [])}
    vocabulary = vocabulary or {}
    # Exact known terms only; no character repair or numeric rewriting here.
    models = sorted({compact_text(m) for m in vocabulary.get('motorcycle_models', [])
                     if any(c.isdigit() for c in m)}, key=lambda m: (-len(m), m))
    types = vocabulary.get('product_types', [])
    brands = vocabulary.get('brands', [])
    def recognized_term(value, terms):
        return any(re.search(r'(?<![A-Z0-9])' + r'\s*'.join(map(re.escape, t.split())) + r'(?![A-Z0-9])', value) for t in terms if t)
    def accept(identity, code, method, evidence):
        result.update(matching_description=identity, supplier_code=code,
                      extraction_method=method, evidence=evidence)
        return result
    # Explicit suffix takes precedence over joined alternatives.
    for code in codes:
        match = re.search(r'\s+' + re.escape(code) + r'$', text)
        if match and text[:match.start()].strip():
            return accept(text[:match.start()].strip(), code, 'explicit_suffix', 'Separate suffix token')
    for code in codes:
        if not text.endswith(code):
            continue
        identity = text[:-len(code)].strip()
        if not identity:
            continue
        if compact_text(identity) in names:
            # Preserve a known full catalog identity if suffix is part of it.
            if compact_text(text) in names:
                continue
            return accept(identity, code, 'catalog_supported_suffix', 'Exact compact catalog identity')
        rules = profile.get('joined_suffix_rules', {})
        if not rules.get('motorcycle_model_supported') or code not in rules.get('allowed_codes', []):
            continue
        if compact_text(text) in names:
            continue
        # Require a complete standalone model token at the end of the proposed
        # identity, plus independently recognized brand and product type.
        # Do not strip joined battery, dimensions, or arbitrary part numbers.
        for model in models:
            pattern = r'(?<![A-Z0-9])' + r'\s*'.join(map(re.escape, model)) + r'$'
            match = re.search(pattern, identity)
            if not match:
                continue
            prefix = identity[:match.start()].strip()
            if recognized_term(prefix, brands) and recognized_term(prefix, types):
                return accept(identity, code, 'model_supported_suffix', {'motorcycle_model': model, 'rule': 'recognized brand and product type plus terminal model'})
    return result


def main():
    from vocabulary_builder import load_vocabulary, normalize_vocabulary
    products, errors = load_catalog()
    validation_errors, warnings = validate_catalog(products)
    if errors or validation_errors:
        raise SystemExit(str(errors + validation_errors))
    vocab = normalize_vocabulary(load_vocabulary())
    profiles = load_supplier_profiles()
    profile = 'delivery_compound'
    cases = [
        ('SYPOWER 12N3L CAS','CAS',profile),('SYPOWER 12N3LCAS','CAS',profile),
        ('SYPOWER YB4L ELS','ELS',profile),('OTAKA BRAKE SHOE XRM110/GD110 REAR AS','AS',profile),
        ('OTAKA MAIN SWITCH CB125 LCS','LCS',profile),('OTAKA CDI LF110 LUS','LUS',profile),
        ('OTAKA BRAKE ARM TMX155 R UN','UN',profile),('OTAKA BRAKE ARM XRM R',None,profile),
        ('SYPOWER YTX5A',None,profile),('BEARING YAMA 6004',None,profile),('OIL SEAL 100X80X14',None,profile),
        ('SYPOWER I2N3LCAS',None,profile),('SYPOWER YB4LELS',None,profile),('SYPOWER 12N3L CAS',None,None),
        ('OTAKA CDI LF110LUS','LUS',profile),('OTAKA CDI LF110LUS',None,None),
        ('OTAKA CDI LF110LUSX',None,profile),('OTAKA CDI XXLF110LUS',None,profile),
        ('OTAKA LF110LUS',None,profile),('CDI LF110LUS',None,profile),
        ('0TAKACDTLF110LUS',None,profile),('OTAKA CDI LF110AS',None,profile),
    ]
    results = []
    for text, code, selected in cases:
        r = extract_supplier_code(text, profiles, selected, products, vocab)
        expected_identity = text[:-len(code)].strip() if code else text
        r.update(expected_code=code, passed=r['supplier_code']==code and r['matching_description']==expected_identity and r['requires_confirmation'])
        results.append(r)
        print(f"{text} -> {r['matching_description']} | {r['supplier_code']} | {'PASSED' if r['passed'] else 'FAILED'}")
    summary = dict(total_tests=len(results), passed=sum(r['passed'] for r in results), failed=sum(not r['passed'] for r in results))
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUTPUT_DIR/'supplier_code_test.json').write_text(json.dumps(dict(summary=summary,results=results,warnings=warnings),indent=2),encoding='utf-8')
    print(json.dumps(summary,indent=2))
    if summary['failed']:
        raise SystemExit(1)

if __name__ == '__main__':
    main()

"""Run from project root: python src/test_advanced_segmentation.py"""
from text_segmenter import segment_description, refine_description
from vocabulary_builder import load_vocabulary, normalize_vocabulary
from catalog_loader import compact_text, normalize_text

CASES = [
    ('CARBURET0R28MM', 'CARBURET0R 28MM', 'CARBURETOR 28MM'),
    ('YAMALUBEAUTOMATIC', 'YAMALUBE AUTOMATIC', 'YAMALUBE AUTOMATIC'),
    ('INTERIOR/TUBE-MC-LEO275X18', 'INTERIOR/TUBE-MC-LEO 275X18', None),
    ('XRM110/GD110REAR', 'XRM110/GD110 REAR', None),
    ('YSKSPROCKET 428-14T', 'YSK SPROCKET 428-14T', None),
    ('OTAKABRAKE ARM XRM R', 'OTAKA BRAKE ARM XRM R', None),
    ('OTAKA BRAKE ARMTMX155 R UN', 'OTAKA BRAKE ARM TMX155 R UN', None),
    ('SYP0WERI2N3LCAS', 'SYP0WER I2N3LCAS', 'SYPOWER I2N3LCAS'),
    ('SYP0WER12N3LCAS', 'SYP0WER 12N3LCAS', 'SYPOWER 12N3LCAS'),
    ('SYP0WERYB4L ELS', 'SYP0WER YB4L ELS', 'SYPOWER YB4L ELS'),
    ('0TAKABRAKESH0E XRM110', '0TAKA BRAKESH0E XRM110', 'OTAKA BRAKE SHOE XRM110'),
    ('SYPOWER YTX5A', 'SYPOWER YTX5A', None),
    ('12N3L', '12N3L', None),
    ('100X80X14', '100X80X14', None),
    ('428-14T', '428-14T', None),
    ('10W-40', '10W-40', None),
    ('RAIDER150I', 'RAIDER150I', None),
    ('XRM110', 'XRM110', None),
    ('ABCYSKSPROCKET123', 'ABCYSKSPROCKET123', None),
    ('YSKUNKNOWN', 'YSKUNKNOWN', None),
    ('0TAKACDTLF110LUS', '0TAKACDTLF110LUS', None),
    ('', '', None),
]

def run(vocabulary):
    failed = 0
    for raw, expected, suggested in CASES:
        result = refine_description(raw, vocabulary)
        actual = result['segmented_description']
        ok = (actual == expected and compact_text(actual) == compact_text(normalize_text(raw))
              and (suggested is None or result['suggested_description'] == suggested))
        print(f'{raw!r} -> {actual!r} | {"PASSED" if ok else "FAILED"}')
        if not ok:
            print('Expected:', expected, 'Suggested:', result['suggested_description'])
            failed += 1
    print(f'Passed: {len(CASES)-failed}/{len(CASES)}')
    return failed

if __name__ == '__main__':
    raise SystemExit(bool(run(normalize_vocabulary(load_vocabulary()))))

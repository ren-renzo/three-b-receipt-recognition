"""Development regression fixtures, not independent receipt accuracy."""
from catalog_loader import compact_text
from vocabulary_builder import load_vocabulary, normalize_vocabulary
from text_segmenter import refine_description
from attribute_extractor import extract_attributes


def main():
    v = normalize_vocabulary(load_vocabulary())
    cases = [
        ('KUJIRA FUELXAMKCAP XRM110/125', 'KUJIRA FUEL TANK CAP XRM110/125'),
        ('KUJIRA FUELXANKCAP XRM110/125', 'KUJIRA FUEL TANK CAP XRM110/125'),
        ('0TAKACDTLF110LUS', 'OTAKA CDI LF110LUS'),
        ('OTAKA CDT LF110', 'OTAKA CDI LF110'),
        ('CDT', 'CDT'),
        ('UNKNOWN CDT LF110', 'UNKNOWN CDT LF110'),
        ('OTAKA CDT LF1100', 'OTAKA CDT LF1100'),
        ('OTAKA CDT XXLF110', 'OTAKA CDT XXLF110'),
        ('SYPOWER 12N3L', 'SYPOWER 12N3L'),
        ('OIL SEAL 100X80X14', 'OIL SEAL 100X80X14'),
        ('YSK SPROCKET 428-14T', 'YSK SPROCKET 428-14T'),
        ('OIL 10W-40 800ML', 'OIL 10W-40 800ML'),
        ('OTAKA CDI LF110', 'OTAKA CDI LF110'),
    ]
    types = [('CABLE CLUTCH YSK', ['CLUTCH CABLE']), ('YSK CLUTCH CABLE', ['CLUTCH CABLE']),
             ('OIL-YAMALUBE AUTOMATIC 800ML', ['OIL']), ('OIL SEAL 100X80X14', ['OIL SEAL']),
             ('PENETRATING OIL MOTOTEK 160ML', ['PENETRATING OIL']), ('GEAR OIL 100ML', ['GEAR OIL'])]
    results = []
    for raw, expected in cases:
        r = refine_description(raw, v)
        actual = r['suggested_description']
        passed = actual == expected and compact_text(raw) == compact_text(r['segmented_description']) and r['requires_confirmation']
        results.append(passed)
        print(f'{raw} -> {actual} | {"PASSED" if passed else "FAILED"}')
    for raw, expected in types:
        actual = extract_attributes(raw, v)['product_type']['values']
        passed = actual == expected
        results.append(passed)
        print(f'{raw} -> {actual} | {"PASSED" if passed else "FAILED"}')
    print(f'Passed: {sum(results)}/{len(results)}')
    if not all(results): raise SystemExit(1)

if __name__ == '__main__': main()

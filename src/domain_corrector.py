
import json
import re

from pathlib import Path

from vocabulary_builder import (
    load_vocabulary,
    normalize_vocabulary
)

from catalog_loader import (
    normalize_text,
    compact_text
)


# ==============================
# 1. CONFIGURATION
# ==============================

ROOT_DIR = Path(__file__).resolve().parent.parent

OUTPUT_DIR = ROOT_DIR / "outputs" / "domain_correction"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

CORRECTION_GROUPS = [
    "brands",
    "product_types"
]

OCR_CONFUSIONS = {
    ("0", "O"),
    ("1", "I"),
    ("1", "L"),
    ("5", "S"),
    ("8", "B")
}

MIN_CORRECTION_LENGTH = 5


# ==============================
# 2. BUILD CORRECTION TERMS
# ==============================

def build_correction_terms(vocabulary):

    terms = {}

    for group in CORRECTION_GROUPS:

        for term in vocabulary[group]:

            compact = compact_text(term)

            # Only alphabetic vocabulary terms.
            # Exclude model and numeric codes.
            if not compact.isalpha():
                continue

            terms.setdefault(
                compact, []
            ).append({
                "term": term,
                "group": group
            })

    return terms


# ==============================
# 3. CREATE OCR PATTERN
# ==============================

def create_term_pattern(term):

    characters = compact_text(term)

    parts = []

    for character in characters:

        alternatives = [character]

        for observed, expected in OCR_CONFUSIONS:

            if expected == character:

                alternatives.append(observed)

        alternatives = sorted(
            set(alternatives)
        )

        if len(alternatives) > 1:

            parts.append(
                "[" + "".join(alternatives) + "]"
            )

        else:

            parts.append(
                re.escape(character)
            )

    return re.compile(
        r"\s*".join(parts)
    )


# ==============================
# 4. VALIDATE CHARACTER CHANGES
# ==============================

def analyze_changes(observed, expected):

    observed = compact_text(observed)

    expected = compact_text(expected)

    if len(observed) != len(expected):
        return None

    changes = []

    for index, (old, new) in enumerate(
        zip(observed, expected)
    ):

        if old == new:
            continue

        if (old, new) not in OCR_CONFUSIONS:
            return None

        changes.append({
            "position": index,
            "observed": old,
            "expected": new
        })

    # Limit character changes to one per term.
    if len(changes) > 1:
        return None

    if changes and len(expected) < (
        MIN_CORRECTION_LENGTH
    ):
        return None

    return changes


# ==============================
# 5. CHECK WORD BOUNDARIES
# ==============================

def has_safe_boundaries(text, start, end):

    before = text[start - 1] if start else ""

    after = text[end] if end < len(text) else ""

    left_safe = (
        not before
        or not before.isalnum()
    )

    right_safe = (
        not after
        or not after.isalnum()
    )

    return left_safe and right_safe


# ==============================
# 6. FIND CORRECTION CANDIDATES
# ==============================

def find_candidates(text, vocabulary):

    terms = build_correction_terms(vocabulary)

    candidates = []

    for compact, entries in terms.items():

        pattern = create_term_pattern(compact)

        for match in pattern.finditer(text):

            observed = match.group()

            changes = analyze_changes(
                observed,
                compact
            )

            if changes is None:
                continue

            for entry in entries:

                expected = entry["term"]

                if observed == expected:
                    continue

                safe_boundaries = (
                    has_safe_boundaries(
                        text,
                        match.start(),
                        match.end()
                    )
                )

                # Ambiguous embedded substitutions
                # must remain review-only candidates.
                candidates.append({

                    "original": observed,

                    "replacement": expected,

                    "group": entry["group"],

                    "start": match.start(),

                    "end": match.end(),

                    "character_changes": changes,

                    "correction_type": (
                        "ocr_confusion"
                        if changes
                        else "whitespace"
                    ),

                    "safe_boundaries":
                        safe_boundaries,

                    "requires_confirmation": True
                })

    return candidates


# ==============================
# 7. RESOLVE OVERLAPPING CANDIDATES
# ==============================

def select_candidates(candidates):

    ordered = sorted(

        candidates,

        key=lambda candidate: (

            -int(candidate["safe_boundaries"]),

            -(
                candidate["end"]
                - candidate["start"]
            ),

            len(candidate["character_changes"]),

            candidate["start"]
        )
    )

    selected = []

    for candidate in ordered:

        overlaps = any(

            candidate["start"] < existing["end"]

            and candidate["end"] > existing["start"]

            for existing in selected

        )

        if overlaps:
            continue

        # Do not apply character substitutions
        # inside an unsegmented alphanumeric string.
        if not candidate["safe_boundaries"]:
            continue

        selected.append(candidate)

    return sorted(
        selected,
        key=lambda candidate: candidate["start"]
    )


# ==============================
# 8. BUILD SUGGESTED DESCRIPTION
# ==============================

def apply_candidates(text, candidates):

    result = text

    for candidate in sorted(

        candidates,

        key=lambda item: item["start"],

        reverse=True

    ):

        start = candidate["start"]

        end = candidate["end"]

        result = (

            result[:start]

            + candidate["replacement"]

            + result[end:]
        )

    return normalize_text(result)


# ==============================
# 9. DOMAIN CORRECTION
# ==============================

def contextual_candidates(text, vocabulary):
    """Suggest bounded type corrections only between recognized brand/model anchors.

    No model or suffix characters are replaced. All edits require review.
    """
    results = []
    for brand in vocabulary['brands']:
        brand_pattern = create_term_pattern(brand).pattern
        for bm in re.finditer(r'(?<![A-Z0-9])' + brand_pattern, text):
            brand_changes = analyze_changes(bm.group(), brand)
            if brand_changes is None:
                continue
            for model in vocabulary['motorcycle_models']:
                model_compact = compact_text(model)
                # Numeric model anchor is exact; do not infer model digits.
                if not any(c.isdigit() for c in model_compact):
                    continue
                mp = r'\s*'.join(map(re.escape, model_compact))
                for mm in re.finditer(mp + r'(?![0-9])', text[bm.end():]):
                    start = bm.end() + mm.start()
                    end = bm.end() + mm.end()
                    observed = compact_text(text[bm.end():start])
                    if not observed.isalpha():
                        continue
                    # Preserve any trailing model suffix verbatim. Only permit
                    # a short alphabetic suffix, slash compatibility, or boundary.
                    tail = text[end:]
                    if tail and tail[0].isalnum() and not re.match(r'^[A-Z]{2,3}(?![A-Z0-9])', tail):
                        continue
                    options = []
                    for term in vocabulary['product_types']:
                        expected = compact_text(term)
                        if not expected.isalpha() or len(expected) != len(observed):
                            continue
                        changes = [(i,a,b) for i,(a,b) in enumerate(zip(observed, expected)) if a != b]
                        if not changes:
                            options.append((0, term, changes)); continue
                        words = term.split()
                        if term == 'CDI' and len(changes) == 1:
                            options.append((1, term, changes))
                        elif (len(expected) >= 9 and len(words) >= 3 and len(changes) <= 2
                              and observed.startswith(words[0]) and observed.endswith(words[-1])):
                            options.append((len(changes), term, changes))
                    if not options:
                        continue
                    minimum = min(x[0] for x in options)
                    winners = [x for x in options if x[0] == minimum]
                    if minimum == 0 or len(winners) != 1:
                        continue
                    _, term, changes = winners[0]
                    # Include model anchor in replacement to insert a boundary,
                    # but copy its observed spelling and all trailing text.
                    original = text[bm.start():end]
                    replacement = brand + ' ' + term + ' ' + mm.group()
                    results.append({'original': original, 'replacement': replacement,
                        'group': 'product_types', 'start': bm.start(), 'end': end,
                        'character_changes': [{'position': i, 'observed': a, 'expected': b} for i,a,b in changes],
                        'brand_changes': brand_changes, 'correction_type': 'contextual_type_suggestion',
                        'safe_boundaries': True, 'requires_confirmation': True,
                        'evidence': {'brand': brand, 'model': model, 'observed_type': observed}})
    # If different interpretations overlap, abstain from contextual edits.
    unique = {(r['start'],r['end'],r['replacement']):r for r in results}
    records = list(unique.values())
    return [r for r in records if not any(r is not q and r['start'] < q['end'] and q['start'] < r['end'] for q in records)]


def correct_description(description, vocabulary):

    text = normalize_text(description)

    candidates = find_candidates(
        text,
        vocabulary
    )

    candidates.extend(contextual_candidates(text, vocabulary))

    selected = select_candidates(
        candidates
    )

    suggested = apply_candidates(
        text,
        selected
    )

    return {

        "original_description": description,

        "normalized_description": text,

        "suggested_description": suggested,

        "changed": suggested != text,

        "total_candidates": len(candidates),

        "selected_candidates": selected,

        "all_candidates": candidates,

        "requires_confirmation": True
    }


# ==============================
# 10. DISPLAY RESULTS
# ==============================

def display_result(result):

    print("\n" + "-" * 70)

    print(
        f"Original : "
        f"{result['original_description']}"
    )

    print(
        f"Suggested: "
        f"{result['suggested_description']}"
    )

    print(
        f"Candidates: "
        f"{result['total_candidates']}"
    )

    for correction in result["selected_candidates"]:

        print(

            f"  {correction['original']}"

            f" -> {correction['replacement']}"

            f" ({correction['correction_type']})"
        )


# ==============================
# 11. TEST PROGRAM
# ==============================

def main():

    vocabulary = normalize_vocabulary(
        load_vocabulary()
    )

    samples = [

        "SYP0WER 12N3L CAS",

        "CARBURET0R 28MM",

        "0TAKA BRAKESH0E XRM110/GD110 REAR AS",

        "OTAKA MAINSWITCH CB125 LCS",

        "1101 @ FENDERCLAMP MAKAPAL RED NO",

        "OTAKA BRAKE ARM TMX155 R UN",

        "SYP0WERI2N3LCAS",

        "OTAKABRAKE ARM XRM R",

        "0TAKACDTLF110LUS",

        "BEARING YAMA 6004",

        "OIL 10W-40 800ML",

        "SPROCKET YSK 428-14T VEGA FRONT",

        "OIL SEAL 100X80X14",

        "INNER TUBE 275X18"
    ]

    results = []

    for sample in samples:

        result = correct_description(
            sample,
            vocabulary
        )

        results.append(result)

        display_result(result)

    summary = {

        "total_samples": len(results),

        "changed_descriptions": sum(

            result["changed"]

            for result in results
        ),

        "unchanged_descriptions": sum(

            not result["changed"]

            for result in results
        ),

        "selected_corrections": sum(

            len(result["selected_candidates"])

            for result in results
        )
    }

    report = {

        "summary": summary,

        "results": results
    }

    output_path = (
        OUTPUT_DIR / "domain_correction_test.json"
    )

    with open(
        output_path,
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            report,
            file,
            indent=4,
            ensure_ascii=False
        )

    print("\n" + "=" * 70)

    print("DOMAIN CORRECTION SUMMARY")

    print("=" * 70)

    print(json.dumps(summary, indent=4))

    print(f"\nSaved to: {output_path}")


if __name__ == "__main__":
    main()

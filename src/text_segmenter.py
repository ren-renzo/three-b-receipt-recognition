
import json
import re

from pathlib import Path

from catalog_loader import (
    normalize_text,
    compact_text
)

from vocabulary_builder import (
    load_vocabulary,
    normalize_vocabulary
)

from domain_corrector import (
    create_term_pattern,
    analyze_changes,
    correct_description
)


# ==============================
# 1. CONFIGURATION
# ==============================

ROOT_DIR = Path(__file__).resolve().parent.parent

OUTPUT_DIR = (
    ROOT_DIR / "outputs" / "segmentation"
)

OUTPUT_DIR.mkdir(
    parents=True,
    exist_ok=True
)

SEGMENTATION_GROUPS = [
    "brands",
    "product_types",
    "motorcycle_models",
    "positions",
    "variants"
]

MIN_TERM_LENGTH = 4


# ==============================
# 2. BUILD TERM PATTERNS
# ==============================

def build_patterns(vocabulary):

    patterns = []

    for group in SEGMENTATION_GROUPS:

        for term in vocabulary[group]:

            compact = compact_text(term)

            if len(compact) < MIN_TERM_LENGTH and group != "brands":
                continue

            if compact.isalpha():

                pattern = create_term_pattern(
                    term
                )

            else:

                # Numerical model codes must
                # match exactly.

                pattern = re.compile(
                    r"\s*".join(
                        re.escape(character)
                        for character in compact
                    )
                )

            patterns.append({

                "term": term,

                "group": group,

                "compact": compact,

                "pattern": pattern
            })

    return patterns


# ==============================
# 3. FIND EMBEDDED TERMS
# ==============================

def find_embedded_terms(text, patterns):

    matches = []

    for entry in patterns:

        for match in entry["pattern"].finditer(
            text
        ):

            observed = match.group()

            if entry["compact"].isalpha():

                changes = analyze_changes(
                    observed,
                    entry["compact"]
                )

                if changes is None:
                    continue

            else:

                if compact_text(observed) != (
                    entry["compact"]
                ):
                    continue

                changes = []

            matches.append({

                "term": entry["term"],

                "group": entry["group"],

                "observed": observed,

                "start": match.start(),

                "end": match.end(),

                "character_changes": changes
            })

    return matches


# ==============================
# 4. RESOLVE OVERLAPS
# ==============================

def resolve_matches(matches):

    ordered = sorted(

        matches,

        key=lambda match: (

            len(match["character_changes"]),

            -(match["end"] - match["start"]),

            match["start"]
        )
    )

    selected = []

    for candidate in ordered:

        overlaps = any(

            candidate["start"] < existing["end"]

            and candidate["end"] > existing["start"]

            for existing in selected
        )

        if not overlaps:

            selected.append(candidate)

    return sorted(

        selected,

        key=lambda match: match["start"]
    )


# ==============================
# 5. IDENTIFY SAFE SEGMENTATION
# ==============================

# Only allow supported attribute combinations within complete tokens.
ADJACENT_GROUPS = {
    ("brands", "product_types"), ("product_types", "brands"),
    ("brands", "variants"), ("product_types", "motorcycle_models"),
    ("motorcycle_models", "positions"), ("motorcycle_models", "variants"),
    ("product_types", "positions"), ("positions", "product_types"),
}
SPEC_TOKEN = re.compile(
    r"(?:[0-9]+(?:\.[0-9]+)?(?:X[0-9]+(?:\.[0-9]+)?){1,2}"
    r"|[0-9]+(?:\.[0-9]+)?(?:MM|CM|ML|LITER|L)"
    r"|[0-9]{1,2}W-[0-9]{1,2}|[0-9]{3}-[0-9]+T"
    r"|[0-9]{4}(?:ZZ|2RS|RS|Z)?)"
)
# A battery-shaped suffix is a segmentation cue, not a verified model.
BATTERY_TAIL = re.compile(r"(?:[0-9IL]{1,2}N[0-9]+[A-Z0-9]*|Y[A-Z]{1,3}[0-9]+[A-Z0-9]*)")


def find_boundaries(text, matches):
    boundaries = {}
    by_start = {m["start"]: m for m in matches}
    def record(pos, left, right, reason):
        boundaries[pos] = {"position": pos, "reason": reason,
                           "left_term": left, "right_term": right}
    def left_safe(pos):
        return pos == 0 or not text[pos-1].isalnum()
    def right_safe(pos):
        return pos == len(text) or not text[pos].isalnum()
    for first in matches:
        if not left_safe(first["start"]):
            continue
        chain = []
        current = first
        while True:
            end = current["end"]
            if right_safe(end):
                for args in chain: record(*args)
                break
            following = by_start.get(end)
            if following and (current["group"], following["group"]) in ADJACENT_GROUPS:
                # Short brands are exact-only and require a known adjacent term.
                chain.append((end, current["term"], following["term"], "Adjacent vocabulary terms"))
                current = following
                continue
            tail = re.match(r"[A-Z0-9.\-]+", text[end:])
            if tail and current["group"] in ("brands", "product_types"):
                value = tail.group()
                valid = SPEC_TOKEN.fullmatch(value) or (current["group"] == "brands" and BATTERY_TAIL.fullmatch(value))
                if valid and right_safe(end + len(value)):
                    # Avoid splitting a short brand from a bare arbitrary code.
                    if len(compact_text(current["term"])) >= 4 or not value.isdigit():
                        for args in chain: record(*args)
                        record(end, current["term"], value, "Recognized specification boundary")
            break
    return [boundaries[pos] for pos in sorted(boundaries)]


# ==============================
# 6. APPLY BOUNDARIES
# ==============================

def apply_boundaries(text, boundaries):

    result = text

    for boundary in sorted(

        boundaries,

        key=lambda item: item["position"],

        reverse=True
    ):

        position = boundary["position"]

        result = (

            result[:position]

            + " "

            + result[position:]
        )

    result = normalize_text(result)

    # Segmentation must not add, remove,
    # or replace non-whitespace characters.

    if compact_text(result) != compact_text(text):

        raise ValueError(
            "Segmentation changed original characters"
        )

    return result


# ==============================
# 7. SEGMENT DESCRIPTION
# ==============================

def segment_description(
    description,
    vocabulary
):

    text = normalize_text(description)

    patterns = build_patterns(vocabulary)

    matches = find_embedded_terms(
        text,
        patterns
    )

    selected = resolve_matches(matches)

    boundaries = find_boundaries(
        text,
        selected
    )

    segmented = apply_boundaries(
        text,
        boundaries
    )

    return {

        "original_description": description,

        "normalized_description": text,

        "segmented_description": segmented,

        "changed": segmented != text,

        "boundaries": boundaries,

        "recognized_terms": selected,

        "requires_confirmation": True
    }


# ==============================
# 8. DOMAIN-ASSISTED RECOGNITION
# ==============================

def refine_description(
    description,
    vocabulary
):

    segmentation = segment_description(
        description,
        vocabulary
    )

    correction = correct_description(

        segmentation["segmented_description"],

        vocabulary
    )

    return {

        "original_description": description,

        "segmented_description":
            segmentation["segmented_description"],

        "suggested_description":
            correction["suggested_description"],

        "segmentation": segmentation,

        "domain_correction": correction,

        "requires_confirmation": True
    }


# ==============================
# 9. DISPLAY RESULTS
# ==============================

def display_result(result):

    print("\n" + "-" * 70)

    print(
        f"Original : "
        f"{result['original_description']}"
    )

    print(
        f"Segmented: "
        f"{result['segmented_description']}"
    )

    print(
        f"Suggested: "
        f"{result['suggested_description']}"
    )

    for boundary in result[
        "segmentation"
    ]["boundaries"]:

        print(
            f"  Boundary: "
            f"{boundary['reason']}"
        )

    for correction in result[
        "domain_correction"
    ]["selected_candidates"]:

        print(
            f"  Correction: "
            f"{correction['original']}"
            f" -> "
            f"{correction['replacement']}"
        )


# ==============================
# 10. TEST PROGRAM
# ==============================

def main():

    vocabulary = normalize_vocabulary(
        load_vocabulary()
    )

    samples = [

        "OTAKABRAKE ARM XRM R",

        "SYP0WERI2N3LCAS",

        "SYP0WER12N3LCAS",

        "SYP0WERYB4L ELS",

        "0TAKABRAKESH0E XRM110",

        "0TAKACDTLF110LUS",

        "OTAKA MAINSWITCH CB125 LCS",

        "CARBURET0R28MM",

        "YSKSPROCKET 428-14T",

        "BEARING YAMA 6004",

        "SYPOWER YTX5A",

        "OIL SEAL 100X80X14",

        "INNER TUBE 275X18",

        "OIL 10W-40 800ML"
    ]

    results = []

    for sample in samples:

        result = refine_description(
            sample,
            vocabulary
        )

        results.append(result)

        display_result(result)

    summary = {

        "total_samples": len(results),

        "segmented_samples": sum(

            result["segmentation"]["changed"]

            for result in results
        ),

        "changed_descriptions": sum(

            normalize_text(
                result["original_description"]
            )

            != result["suggested_description"]

            for result in results
        ),

        "total_boundaries": sum(

            len(
                result["segmentation"]["boundaries"]
            )

            for result in results
        ),

        "total_domain_corrections": sum(

            len(
                result["domain_correction"][
                    "selected_candidates"
                ]
            )

            for result in results
        )
    }

    report = {

        "summary": summary,

        "results": results
    }

    output_path = (
        OUTPUT_DIR / "segmentation_test.json"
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

    print("TEXT SEGMENTATION SUMMARY")

    print("=" * 70)

    print(json.dumps(summary, indent=4))

    print(f"\nSaved to: {output_path}")


if __name__ == "__main__":
    main()

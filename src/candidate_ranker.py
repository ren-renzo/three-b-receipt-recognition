import json
import re

from pathlib import Path
from collections import Counter

from rapidfuzz import fuzz

from catalog_loader import (
    load_catalog,
    validate_catalog,
    normalize_text,
    compact_text
)

from vocabulary_builder import (
    load_vocabulary,
    normalize_vocabulary
)

from attribute_extractor import (
    extract_attributes,
    find_terms,
    resolve_overlaps
)

from text_segmenter import (
    refine_description
)

from specification_validator import (
    compare_attributes
)

from supplier_code_extractor import (
    load_supplier_profiles,
    extract_supplier_code
)

MIN_RELEVANCE_SCORE = 45.0

MIN_TEXT_SIMILARITY = 55.0

# ==============================
# 1. CONFIGURATION
# ==============================

ROOT_DIR = Path(__file__).resolve().parent.parent

OUTPUT_DIR = (
    ROOT_DIR / "outputs" / "ranking"
)

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

TOP_K = 3

WEIGHTS = {
    "compact_similarity": 0.30,
    "token_similarity": 0.30,
    "brand": 0.10,
    "product_type": 0.10,
    "specification": 0.15,
    "compatibility": 0.05
}

SPECIFICATION_FIELDS = {
    "volume_ml",
    "dimensions",
    "mm_sizes",
    "packaging",
    "bearing_codes",
    "battery_models",
    "sprocket_specification",
    "oil_viscosity",
    "oil_engine_type"
}


# ==============================
# 2. TOKENIZE PRODUCT TEXT
# ==============================

def canonicalize_text(text, vocabulary):

    text = normalize_text(text)

    matches = find_terms(
        text,
        vocabulary["motorcycle_models"]
    )

    matches = resolve_overlaps(matches)

    # Normalize recognized motorcycle model names.
    for match in reversed(matches):

        start = match["start"]
        end = match["end"]

        text = (
            text[:start]
            + match["value"].replace(" ", "")
            + text[end:]
        )

    # Normalize equivalent sprocket formats.
    if re.search(
        r"\bSPROCKET\b",
        text
    ):

        text = re.sub(
            r"(?<![A-Z0-9])"
            r"(\d{3})[\s-]+(\d{1,3})\s*T"
            r"(?![A-Z0-9])",
            r"\1-\2T",
            text
        )

    return normalize_text(text)

def tokenize(text):

    return re.findall(

        r"[A-Z0-9]+"
        r"(?:[./-][A-Z0-9]+)*",

        normalize_text(text)
    )


# ==============================
# 3. TEXT SIMILARITY
# ==============================

def calculate_text_similarity(left, right):

    compact_score = fuzz.ratio(

        compact_text(left),

        compact_text(right)
    )

    token_score = fuzz.token_sort_ratio(

        " ".join(tokenize(left)),

        " ".join(tokenize(right))
    )

    return {

        "compact_similarity":
            compact_score,

        "token_similarity":
            token_score
    }


# ==============================
# 4. ATTRIBUTE SCORE
# ==============================

def get_field_score(comparisons, field):

    for comparison in comparisons:

        if comparison["field"] != field:
            continue

        status = comparison["status"]

        if status == "match":
            return 100.0

        if status == "partial_match":
            return 50.0

    return 0.0


# ==============================
# 5. SPECIFICATION SCORE
# ==============================

def calculate_specification_score(
    comparisons
):

    relevant = [

        item

        for item in comparisons

        if item["field"] in SPECIFICATION_FIELDS

        and item["status"] != "not_available"
    ]

    if not relevant:
        return 0.0

    scores = {

        "match": 100.0,

        "partial_match": 50.0,

        "missing": 0.0,

        "conflict": 0.0
    }

    return sum(

        scores.get(item["status"], 0.0)

        for item in relevant

    ) / len(relevant)


# ==============================
# 6. COMPARE ADDITIONAL TEXT
# ==============================

def compare_additional_text(left, right):

    left_tokens = Counter(
        tokenize(left)
    )

    right_tokens = Counter(
        tokenize(right)
    )

    left_only = list(

        (left_tokens - right_tokens).elements()
    )

    right_only = list(

        (right_tokens - left_tokens).elements()
    )

    return {

        "receipt_only_tokens": sorted(
            left_only
        ),

        "catalog_only_tokens": sorted(
            right_only
        ),

        "has_difference": bool(
            left_only or right_only
        )
    }


# ==============================
# 7. PREPARE PRODUCT CATALOG
# ==============================

def prepare_catalog(products, vocabulary):

    prepared = []

    for product in products:

        attributes = extract_attributes(

            product["product_name"],

            vocabulary,

            product["category"]
        )

        prepared.append({

            "product": product,

            "attributes": attributes
        })

    return prepared


# ==============================
# 8. SCORE INDIVIDUAL CANDIDATE
# ==============================

def score_candidate(

    description,

    receipt_attributes,

    catalog_entry,
    vocabulary

):

    product = catalog_entry["product"]

    catalog_attributes = (
        catalog_entry["attributes"]
    )

    canonical_receipt = canonicalize_text(
    description,
    vocabulary
)

    canonical_catalog = canonicalize_text(
        product["product_name"],
        vocabulary
    )

    similarity = calculate_text_similarity(
        canonical_receipt,
        canonical_catalog
    )

    validation = compare_attributes(

        receipt_attributes,

        catalog_attributes
    )

    comparisons = validation["comparisons"]

    components = {

        **similarity,

        "brand": get_field_score(
            comparisons, "brands"
        ),

        "product_type": get_field_score(
            comparisons, "product_type"
        ),

        "specification":
            calculate_specification_score(
                comparisons
            ),

        "compatibility": get_field_score(
            comparisons, "compatibility"
        )
    }

    score = sum(

        components[field] * weight

        for field, weight in WEIGHTS.items()
    )

    additional_text = compare_additional_text(
        canonical_receipt,
        canonical_catalog
    )

    blocked = (

        validation["status"] == "CONFLICT"
    )

    exact_compact_match = (

        compact_text(description)

        == product["compact_name"]
    )

    exact_token_match = (

        bool(tokenize(canonical_receipt))
        and not additional_text["has_difference"]
    )

    return {

        "product_id": product["product_id"],

        "product_name": product["product_name"],

        "category": product["category"],

        "sku": product["sku"],

        "score": round(score, 2),

        "score_components": {

            field: round(value, 2)

            for field, value in components.items()
        },

        "validation_status":
            validation["status"],

        "matched_attributes":
            validation["matched_attributes"],

        "conflicting_attributes":
            validation["conflicting_attributes"],

        "uncertain_attributes":
            validation["uncertain_attributes"],

        "additional_text": additional_text,

        "exact_compact_match":
            exact_compact_match,

        "exact_token_match":
            exact_token_match,

        "blocked_by_conflict": blocked,

        "requires_owner_confirmation": True
    }


# ==============================
# 9. RANK CANDIDATES
# ==============================

def check_candidate_relevance(candidate):

    if candidate["blocked_by_conflict"]:
        return False

    if candidate["exact_compact_match"] or candidate["exact_token_match"]:
        return True

    components = candidate["score_components"]
    supporting_evidence = any(
        components[field] > 0
        for field in ("brand", "product_type", "specification", "compatibility")
    )
    text_similarity = max(
        components["compact_similarity"],
        components["token_similarity"]
    )

    return (
        candidate["score"] >= MIN_RELEVANCE_SCORE
        and text_similarity >= MIN_TEXT_SIMILARITY
        and supporting_evidence
    )


def rank_candidates(

    description,

    prepared_catalog,

    vocabulary,

    category=None,

    top_k=TOP_K,
    supplier_profile=None,
    supplier_profiles=None

):

    refinement = refine_description(

        description,

        vocabulary
    )

    suggested = (
        refinement["suggested_description"]
    )

    # Apply supplier rules only for an explicitly selected profile.
    if supplier_profiles is None:
        supplier_profiles = (
            load_supplier_profiles() if supplier_profile is not None else {}
        )

    supplier_result = extract_supplier_code(
        suggested,
        supplier_profiles,
        supplier_profile=supplier_profile,
        products=[entry["product"] for entry in prepared_catalog],
        vocabulary=vocabulary
    )
    matching_description = supplier_result["matching_description"]

    receipt_attributes = extract_attributes(

        matching_description,

        vocabulary,

        category
    )

    candidates = []

    for entry in prepared_catalog:

        candidate = score_candidate(
            matching_description,
            receipt_attributes,
            entry,
            vocabulary
        )

        candidate["is_relevant"] = check_candidate_relevance(candidate)

        candidates.append(candidate)

    # Conflicting products must always
    # rank below non-conflicting products.

    candidates.sort(

        key=lambda candidate: (

            candidate["blocked_by_conflict"],

            not candidate["is_relevant"],

            -candidate["score"],

            candidate["product_id"]
        )
    )

    for rank, candidate in enumerate(

        candidates,

        start=1
    ):

        candidate["rank"] = rank

    eligible = [

        candidate

        for candidate in candidates

        if not candidate["blocked_by_conflict"]
        and candidate["is_relevant"]
    ]

    best_candidate = (

        eligible[0]

        if eligible

        else None
    )

    score_margin = None

    if len(eligible) >= 2:

        score_margin = round(

            eligible[0]["score"]

            - eligible[1]["score"],

            2
        )

    return {

        "original_description": description,

        "suggested_description": suggested,
        "matching_description": matching_description,
        "supplier_profile": supplier_profile,
        "supplier_code": supplier_result["supplier_code"],
        "supplier_code_extraction": supplier_result,

        "receipt_attributes": receipt_attributes,

        "refinement": refinement,

        "total_catalog_products":
            len(candidates),

        "eligible_candidates":
            len(eligible),

        "blocked_candidates": sum(
            candidate["blocked_by_conflict"]
            for candidate in candidates
        ),

        "irrelevant_candidates": sum(
            not candidate["is_relevant"]
            and not candidate["blocked_by_conflict"]
            for candidate in candidates
        ),

        "best_candidate": best_candidate,

        "score_margin": score_margin,

        "top_candidates":
            candidates[:top_k],

        "top_relevant_candidates":
            eligible[:top_k],

        "all_candidates": candidates,

        "requires_owner_confirmation": True
    }


# ==============================
# 10. DISPLAY RANKING RESULTS
# ==============================

def display_result(result):

    print("\n" + "=" * 70)

    print(
        f"Original : "
        f"{result['original_description']}"
    )

    print(
        f"Suggested: "
        f"{result['suggested_description']}"
    )

    print(
        f"Eligible candidates: "
        f"{result['eligible_candidates']}"
    )

    print(
        f"Blocked candidates : "
        f"{result['blocked_candidates']}"
    )

    print(f"Irrelevant candidates: {result['irrelevant_candidates']}")
    print(f"Matching description: {result['matching_description']}")
    print(f"Supplier profile: {result['supplier_profile']}")
    print(f"Supplier code: {result['supplier_code']}")

    print(
        f"Score margin: "
        f"{result['score_margin']}"
    )

    for candidate in result["top_candidates"]:

        print("\n" + "-" * 65)

        print(
            f"Rank #{candidate['rank']}"
        )

        print(
            f"Product ID : "
            f"{candidate['product_id']}"
        )

        print(
            f"Product    : "
            f"{candidate['product_name']}"
        )

        print(
            f"Score      : "
            f"{candidate['score']:.2f}/100"
        )

        print(
            f"Validation : "
            f"{candidate['validation_status']}"
        )

        print(
            f"Blocked    : "
            f"{candidate['blocked_by_conflict']}"
        )

        print(f"Relevant   : {candidate['is_relevant']}")

        for item in candidate[
            "conflicting_attributes"
        ]:

            print(

                f"  CONFLICT: {item['field']}"

                f" | {item['left']}"

                f" vs {item['right']}"
            )

        extra = candidate["additional_text"]

        if extra["has_difference"]:

            print(

                "  Receipt-only tokens: "

                f"{extra['receipt_only_tokens']}"
            )

            print(

                "  Catalog-only tokens: "

                f"{extra['catalog_only_tokens']}"
            )


# ==============================
# 11. TEST PROGRAM
# ==============================

def main():

    products, loading_errors = load_catalog()

    validation_errors, warnings = (
        validate_catalog(products)
    )

    errors = loading_errors + validation_errors

    if errors:

        for error in errors:
            print(error)

        raise SystemExit(1)

    vocabulary = normalize_vocabulary(
        load_vocabulary()
    )

    prepared_catalog = prepare_catalog(

        products,

        vocabulary
    )

    samples = [

        "BEARING YAMA 6004",

        "YAMA BEARING 6301",

        "BEARING YAMA 6302 ZZ",

        "MAKOTO CLUTCH CABLE RAIDER150I",

        "SUNTAL CLUTCH CABLE TMX SUPREMO",

        "MOTOTEK PENETRATING OIL 160ML",

        "FCC CLUTCH LINING 4PCS/SET HD3",

        "VORMAX REAR SPROCKET RAIDER 150 428-42T",

        "YSK FRONT SPROCKET BLACK 428 14T VEGA/STX",

        "YSK FRONT SPROCKET 428-15T VEGA/STX",

        "PETRON 4T 200ML",

        "SYPOWER 12N3L",

        "SYP0WER12N3LCAS",

        "SYP0WERI2N3LCAS",

        "SYPOWER YTX5A",

        "OTAKA SPROCKET BOLT BC175",

        "SMASH115 KICKER",

        "CARBURET0R28MM",

        "0TAKA BRAKESH0E XRM110"
    ]

    results = []

    for sample in samples:

        result = rank_candidates(

            sample,

            prepared_catalog,

            vocabulary
        )

        results.append(result)

        display_result(result)

    # Separate supplier-specific regression tests. The original 19
    # samples remain unchanged and run without a supplier profile.
    profiles = load_supplier_profiles()
    profile = "delivery_compound"
    supplier_samples = [
        ("SYPOWER 12N3L CAS", profile, "CAS", "SYPOWER 12N3L", 10),
        ("SYP0WER12N3LCAS", profile, "CAS", "SYPOWER 12N3L", 10),
        ("SYP0WERI2N3LCAS", profile, None, "SYPOWER I2N3LCAS", None),
        ("SYPOWER YB4L ELS", profile, "ELS", "SYPOWER YB4L", None),
        ("OTAKA MAIN SWITCH CB125 LCS", profile, "LCS", "OTAKA MAIN SWITCH CB125", None),
        ("OTAKA BRAKE ARM TMX155 R UN", profile, "UN", "OTAKA BRAKE ARM TMX155 R", None),
        ("SYPOWER 12N3L CAS", None, None, "SYPOWER 12N3L CAS", None),
        ("SYPOWER 12N3LCAS", None, None, "SYPOWER 12N3LCAS", None),
    ]
    supplier_tests = []
    for sample, selected_profile, code, identity, expected_id in supplier_samples:
        result = rank_candidates(
            sample, prepared_catalog, vocabulary,
            supplier_profile=selected_profile,
            supplier_profiles=profiles
        )
        best = result["best_candidate"]
        # Only assert an ID when a specific catalog match is expected.
        checks = {
            "supplier_code": result["supplier_code"] == code,
            "matching_description": result["matching_description"] == identity,
            "expected_candidate": expected_id is None or (
                best is not None and best["product_id"] == expected_id
                and best["validation_status"] == "COMPATIBLE"
            ),
            "owner_confirmation": result["requires_owner_confirmation"] is True,
        }
        result["test_checks"] = checks
        result["passed"] = all(checks.values())
        supplier_tests.append(result)
        display_result(result)
        print("Supplier test:", "PASSED" if result["passed"] else "FAILED")

    summary = {
        "supplier_tests": len(supplier_tests),
        "supplier_tests_passed": sum(r["passed"] for r in supplier_tests),
        "supplier_tests_failed": sum(not r["passed"] for r in supplier_tests),

        "total_samples": len(results),

        "total_catalog_products":
            len(products),

        "samples_with_relevant_candidates":
            sum(

                result["best_candidate"] is not None

                for result in results
            ),

        "samples_with_exact_compact_match":
            sum(

                any(

                    candidate["exact_compact_match"]

                    and not candidate[
                        "blocked_by_conflict"
                    ]

                    for candidate in result[
                        "all_candidates"
                    ]
                )

                for result in results
            ),

        "total_irrelevant_comparisons": sum(
            result["irrelevant_candidates"] for result in results
        ),

        "total_blocked_comparisons":
            sum(

                result["blocked_candidates"]

                for result in results
            )
    }

    report = {

        "summary": summary,

        "weights": WEIGHTS,

        "warnings": warnings,

        "results": results,
        "supplier_tests": supplier_tests
    }

    output_path = (

        OUTPUT_DIR / "candidate_ranking_test.json"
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

            ensure_ascii=False,

            default=str
        )

    print("\n" + "=" * 70)

    print("CANDIDATE RANKING SUMMARY")

    print("=" * 70)

    print(json.dumps(summary, indent=4))

    print(f"\nSaved to: {output_path}")


if __name__ == "__main__":
    main()

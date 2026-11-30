
import json
import re

from pathlib import Path
from collections import Counter

from rapidfuzz import fuzz
from rapidfuzz.distance import Levenshtein


# ==============================
# 1. CONFIGURATION
# ==============================

ROOT_DIR = Path(__file__).resolve().parent.parent

RETRY_DIR = ROOT_DIR / "outputs" / "description_retry"

EVALUATION_DIR = ROOT_DIR / "outputs" / "evaluation"

OUTPUT_DIR = ROOT_DIR / "outputs" / "description_evaluation"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

RECEIPT_ID = "receipt_003"

STRATEGIES = [
    "baseline",
    "original",
    "enhanced",
    "sharpened",
    "highest_confidence",
    "majority_vote",
    "oracle"
]


# ==============================
# 2. LOAD JSON
# ==============================

def load_json(path):

    with open(path, "r", encoding="utf-8-sig") as file:
        return json.load(file)


# ==============================
# 3. NORMALIZE DESCRIPTION
# ==============================

def normalize_text(value):

    return " ".join(
        str(value or "").upper().split()
    )


def compact_text(value):

    return re.sub(
        r"\s+",
        "",
        normalize_text(value)
    )


# ==============================
# 4. CREATE EXPECTED RECORD INDEX
# ==============================

def create_expected_index(report):

    index = {}

    for section, transaction_type in [
        ("purchases", "purchase"),
        ("returns", "return")
    ]:

        for match in report[section]["matched_products"]:

            predicted = match["predicted"]

            key = (
                transaction_type,
                predicted["row_id"]
            )

            if key in index:
                raise ValueError(
                    f"Duplicate product key: {key}"
                )

            index[key] = match["expected"]

    return index


# ==============================
# 5. BUILD RECOGNITION CANDIDATES
# ==============================

def build_candidates(product):

    regions = product["region_results"]

    # This experiment supports one description
    # region per product.
    if len(regions) != 1:

        raise ValueError(
            "Expected exactly one description region"
        )

    region = regions[0]

    candidates = [

        {
            "source": "baseline",

            "text": product["original_description"],

            "confidence": region["original_confidence"]
        }
    ]

    for candidate in region["candidates"]:

        if not candidate.get("text"):
            continue

        if candidate.get("confidence") is None:
            continue

        candidates.append({

            "source": candidate["variant"],

            "text": candidate["text"],

            "confidence": candidate["confidence"]
        })

    return candidates


# ==============================
# 6. SELECT HIGHEST CONFIDENCE
# ==============================

def select_highest_confidence(candidates):

    return max(
        candidates,
        key=lambda item: item["confidence"]
    )


# ==============================
# 7. SELECT MAJORITY CANDIDATE
# ==============================

def select_majority(candidates):

    votes = Counter(
        compact_text(candidate["text"])
        for candidate in candidates
    )

    baseline = compact_text(
        candidates[0]["text"]
    )

    # Prefer the baseline when votes are tied.
    selected_text = max(

        votes,

        key=lambda text: (
            votes[text],
            text == baseline
        )
    )

    matching = [

        candidate
        for candidate in candidates

        if compact_text(candidate["text"])
        == selected_text
    ]

    return select_highest_confidence(
        matching
    )


# ==============================
# 8. ORACLE SELECTION
# EVALUATION ONLY
# ==============================

def select_oracle(candidates, expected):

    expected_text = compact_text(expected)

    return max(

        candidates,

        key=lambda item: (

            -Levenshtein.distance(
                expected_text,
                compact_text(item["text"])
            ),

            normalize_text(item["text"])
            == normalize_text(expected),

            item["confidence"]
        )
    )


# ==============================
# 9. COMPARE DESCRIPTION
# ==============================

def compare_description(expected, candidate):

    predicted = candidate["text"]

    expected_compact = compact_text(expected)

    predicted_compact = compact_text(predicted)

    return {

        "source": candidate["source"],

        "text": predicted,

        "confidence": candidate["confidence"],

        "exact_match": (
            normalize_text(expected)
            == normalize_text(predicted)
        ),

        "compact_match": (
            expected_compact == predicted_compact
        ),

        "similarity": round(

            fuzz.ratio(
                expected_compact,
                predicted_compact
            ),

            2
        ),

        "edit_distance": Levenshtein.distance(
            expected_compact,
            predicted_compact
        ),

        "expected_characters": len(
            expected_compact
        )
    }


# ==============================
# 10. EVALUATE PRODUCT
# ==============================

def evaluate_product(product, expected):

    candidates = build_candidates(product)

    expected_description = expected[
        "raw_description"
    ]

    selections = {
        candidate["source"]: candidate
        for candidate in candidates
    }

    selections["highest_confidence"] = (
        select_highest_confidence(candidates)
    )

    selections["majority_vote"] = (
        select_majority(candidates)
    )

    selections["oracle"] = select_oracle(
        candidates,
        expected_description
    )

    results = {}

    for strategy in STRATEGIES:

        candidate = selections.get(strategy)

        if candidate is None:

            results[strategy] = None

            continue

        results[strategy] = compare_description(

            expected_description,

            candidate
        )

    return {

        "product_id": product["product_id"],

        "transaction_type":
            product["transaction_type"],

        "expected_description":
            expected_description,

        "baseline_description":
            product["original_description"],

        "strategies": results
    }


# ==============================
# 11. CALCULATE METRICS
# ==============================

def calculate_metrics(records, strategy):

    exact_matches = 0
    compact_matches = 0

    available = 0

    improved = 0
    degraded = 0

    total_similarity = 0

    total_edit_distance = 0
    total_expected_characters = 0

    for record in records:

        baseline = record["strategies"]["baseline"]

        result = record["strategies"].get(strategy)

        if result is None:

            total_expected_characters += len(
                compact_text(
                    record["expected_description"]
                )
            )

            total_edit_distance += len(
                compact_text(
                    record["expected_description"]
                )
            )

            if baseline["compact_match"]:
                degraded += 1

            continue

        available += 1

        exact_matches += int(
            result["exact_match"]
        )

        compact_matches += int(
            result["compact_match"]
        )

        total_similarity += result["similarity"]

        total_edit_distance += result[
            "edit_distance"
        ]

        total_expected_characters += result[
            "expected_characters"
        ]

        if (
            result["edit_distance"]
            < baseline["edit_distance"]
        ):
            improved += 1

        elif (
            result["edit_distance"]
            > baseline["edit_distance"]
        ):
            degraded += 1

    total = len(records)

    return {

        "available_predictions": available,

        "total_products": total,

        "exact_matches": exact_matches,

        "compact_matches": compact_matches,

        "exact_accuracy": round(
            exact_matches / total * 100,
            2
        ) if total else None,

        "compact_accuracy": round(
            compact_matches / total * 100,
            2
        ) if total else None,

        "average_similarity": round(
            total_similarity / total,
            2
        ) if total else None,

        "character_error_rate": round(
            total_edit_distance
            / total_expected_characters
            * 100,
            2
        ) if total_expected_characters else None,

        "improved_products": improved,

        "degraded_products": degraded
    }


# ==============================
# 12. DISPLAY PRODUCT RESULTS
# ==============================

def display_product(record):

    print("\n" + "-" * 70)

    print(
        f"Product: {record['product_id']}"
    )

    print(
        f"Expected: "
        f"{record['expected_description']}"
    )

    for strategy, result in record["strategies"].items():

        if result is None:

            print(f"{strategy:22}: N/A")

            continue

        print(
            f"{strategy:22}: "
            f"{result['text']}"
        )

        print(
            f"{'':22}  "
            f"Similarity: {result['similarity']}% | "
            f"Edit distance: {result['edit_distance']}"
        )


# ==============================
# 13. MAIN PROGRAM
# ==============================

def main():

    retry_report = load_json(

        RETRY_DIR
        / f"{RECEIPT_ID}_description_retry.json"
    )

    evaluation_report = load_json(

        EVALUATION_DIR
        / f"{RECEIPT_ID}_tabular_evaluation.json"
    )

    expected_index = create_expected_index(
        evaluation_report
    )

    records = []

    failures = []

    print("=" * 70)
    print("DESCRIPTION RECOGNITION EVALUATION")
    print("=" * 70)

    for product in retry_report["products"]:

        try:

            key = (
                product["transaction_type"],
                product["product_id"]
            )

            expected = expected_index[key]

            result = evaluate_product(
                product,
                expected
            )

            records.append(result)

            display_product(result)

        except Exception as error:

            failures.append({

                "product_id": product["product_id"],

                "error": str(error)
            })

            print(f"FAILED: {error}")

    summary = {

        strategy: calculate_metrics(
            records,
            strategy
        )

        for strategy in STRATEGIES
    }

    print("\n" + "=" * 70)
    print("RECOGNITION STRATEGY SUMMARY")
    print("=" * 70)

    for strategy, metrics in summary.items():

        print(f"\nStrategy: {strategy}")

        for field, value in metrics.items():

            print(
                f"{field:25}: {value}"
            )

    report = {

        "receipt_id": RECEIPT_ID,

        "evaluated_products": len(records),

        "failures": failures,

        "complete_evaluation": (
            not failures
            and len(records)
            == len(expected_index)
        ),

        "summary": summary,

        "records": records
    }

    output_path = (

        OUTPUT_DIR
        / f"{RECEIPT_ID}_description_evaluation.json"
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

    print(f"\nEvaluated: {len(records)}")

    print(f"Failed: {len(failures)}")

    print(f"Saved to: {output_path}")


if __name__ == "__main__":
    main()

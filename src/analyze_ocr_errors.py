
import json
import re

from pathlib import Path
from collections import Counter
from difflib import SequenceMatcher


# ==============================
# 1. PATH CONFIGURATION
# ==============================

ROOT_DIR = Path(__file__).resolve().parent.parent

EVALUATION_DIR = (
    ROOT_DIR / "outputs" / "evaluation"
)

OUTPUT_DIR = (
    ROOT_DIR / "outputs" / "error_analysis"
)

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

TARGET_RECEIPTS = [
    "receipt_001",
    "receipt_003",
    "receipt_007"
]


# ==============================
# 2. LOAD JSON
# ==============================

def load_json(path):

    with open(
        path,
        "r",
        encoding="utf-8-sig"
    ) as file:

        return json.load(file)


# ==============================
# 3. NORMALIZE TEXT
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
# 4. IDENTIFY CHARACTER ERRORS
# ==============================

def get_character_errors(
    expected,
    predicted
):

    expected = compact_text(expected)

    predicted = compact_text(predicted)

    matcher = SequenceMatcher(
        None,
        predicted,
        expected,
        autojunk=False
    )

    errors = []

    for operation, i1, i2, j1, j2 in (
        matcher.get_opcodes()
    ):

        if operation == "equal":
            continue

        original = predicted[i1:i2]

        replacement = expected[j1:j2]

        error_types = {
            "replace": "substitution",
            "insert": "missing_characters",
            "delete": "extra_characters"
        }

        errors.append({

            "type": error_types[operation],

            "predicted_text": original,

            "expected_text": replacement,

            "predicted_position": i1,

            "expected_position": j1,

            "contains_digits": bool(
                re.search(
                    r"[0-9]",
                    original + replacement
                )
            )
        })

    return errors


# ==============================
# 5. ANALYZE DESCRIPTION
# ==============================

def analyze_description(
    expected,
    predicted
):

    normalized_expected = normalize_text(
        expected
    )

    normalized_predicted = normalize_text(
        predicted
    )

    if normalized_expected == normalized_predicted:

        return {
            "status": "exact_match",
            "errors": []
        }

    if (
        compact_text(expected)
        == compact_text(predicted)
    ):

        return {
            "status": "whitespace_only",
            "errors": []
        }

    return {

        "status": "character_mismatch",

        "errors": get_character_errors(
            expected,
            predicted
        )
    }


# ==============================
# 6. ANALYZE PRODUCT
# ==============================

def analyze_product(
    receipt_id,
    transaction_type,
    matched_product
):

    expected = matched_product["expected"]

    predicted = matched_product["predicted"]

    expected_description = expected.get(
        "raw_description", ""
    )

    predicted_description = predicted.get(
        "raw_description", ""
    )

    suggested_description = predicted.get(
        "suggested_description"
    )

    original_analysis = analyze_description(
        expected_description,
        predicted_description
    )

    suggested_analysis = None

    if suggested_description:

        suggested_analysis = analyze_description(
            expected_description,
            suggested_description
        )

    return {

        "receipt_id": receipt_id,

        "transaction_type": transaction_type,

        "expected_row_id": expected.get(
            "row_id"
        ),

        "predicted_row_id": predicted.get(
            "row_id"
        ),

        "expected_description":
            expected_description,

        "predicted_description":
            predicted_description,

        "suggested_description":
            suggested_description,

        "original_analysis":
            original_analysis,

        "suggested_analysis":
            suggested_analysis,

        "source_rows": predicted.get(
            "source_rows", []
        ),

        "source_regions": predicted.get(
            "source_regions", {}
        )
    }


# ==============================
# 7. DISPLAY PRODUCT ERRORS
# ==============================

def display_product(result):

    analysis = result["original_analysis"]

    if analysis["status"] == "exact_match":
        return

    print("\n" + "-" * 65)

    print(f"Receipt: {result['receipt_id']}")

    print(
        f"Transaction: "
        f"{result['transaction_type']}"
    )

    print(
        f"Expected: "
        f"{result['expected_description']}"
    )

    print(
        f"Predicted: "
        f"{result['predicted_description']}"
    )

    print(
        f"Error category: "
        f"{analysis['status']}"
    )

    for error in analysis["errors"]:

        print(
            f"  {error['type']}: "
            f"{error['predicted_text']!r}"
            f" -> "
            f"{error['expected_text']!r}"
        )

        if error["contains_digits"]:

            print(
                "  WARNING: Digit-related mismatch"
            )

    if result["suggested_description"]:

        print(
            f"Suggested: "
            f"{result['suggested_description']}"
        )

        print(
            f"Suggested status: "
            f"{result['suggested_analysis']['status']}"
        )


# ==============================
# 8. GENERATE SUMMARY
# ==============================

def generate_summary(results):

    categories = Counter()

    character_errors = Counter()

    substitutions = Counter()

    digit_related_records = 0

    improved_suggestions = 0

    for result in results:

        analysis = result["original_analysis"]

        categories[analysis["status"]] += 1

        has_digit_error = False

        for error in analysis["errors"]:

            character_errors[
                error["type"]
            ] += 1

            if error["contains_digits"]:

                has_digit_error = True

            if error["type"] == "substitution":

                original = error[
                    "predicted_text"
                ]

                replacement = error[
                    "expected_text"
                ]

                substitutions[
                    f"{original} -> {replacement}"
                ] += 1

        if has_digit_error:

            digit_related_records += 1

        suggested = result.get(
            "suggested_analysis"
        )

        if (
            suggested
            and analysis["status"]
                == "character_mismatch"
            and suggested["status"] in {
                "exact_match",
                "whitespace_only"
            }
        ):

            improved_suggestions += 1

    return {

        "total_records": len(results),

        "description_categories":
            dict(categories),

        "character_error_types":
            dict(character_errors),

        "frequent_substitutions":
            dict(substitutions.most_common()),

        "digit_related_records":
            digit_related_records,

        "successful_continuation_suggestions":
            improved_suggestions
    }


# ==============================
# 9. MAIN PROGRAM
# ==============================

def main():

    results = []

    evaluated_receipts = []

    failures = []

    print("=" * 70)
    print("3B RECEIPT ENGINE - OCR ERROR ANALYSIS")
    print("=" * 70)

    for receipt_id in TARGET_RECEIPTS:

        path = (
            EVALUATION_DIR
            / f"{receipt_id}_tabular_evaluation.json"
        )

        try:

            report = load_json(path)

            receipt_results = []

            for section, transaction_type in [
                ("purchases", "purchase"),
                ("returns", "return")
            ]:

                matched_products = report[
                    section
                ]["matched_products"]

                for matched_product in matched_products:

                    result = analyze_product(
                        receipt_id,
                        transaction_type,
                        matched_product
                    )

                    receipt_results.append(result)

            results.extend(receipt_results)

            evaluated_receipts.append(receipt_id)

        except Exception as error:

            failures.append({

                "receipt_id": receipt_id,

                "error": str(error)
            })

            print(
                f"FAILED: {receipt_id}: {error}"
            )

    for result in results:

        display_product(result)

    summary = generate_summary(results)

    summary["evaluated_receipts"] = (
        evaluated_receipts
    )

    summary["failures"] = failures

    summary["complete_analysis"] = not failures

    print("\n" + "=" * 70)
    print("OCR ERROR ANALYSIS SUMMARY")
    print("=" * 70)

    print(
        json.dumps(
            summary,
            indent=4,
            ensure_ascii=False
        )
    )

    report = {

        "summary": summary,

        "records": results
    }

    output_path = (
        OUTPUT_DIR
        / "ocr_error_analysis.json"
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

    print(f"\nReport saved to: {output_path}")


if __name__ == "__main__":
    main()

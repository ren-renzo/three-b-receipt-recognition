
import json
import re

from decimal import Decimal, InvalidOperation
from pathlib import Path

from rapidfuzz import fuzz

from quantity_parser import normalize_unit


# ==============================
# 1. CONFIGURATION
# ==============================

ROOT_DIR = Path(__file__).resolve().parent.parent

ANNOTATIONS_DIR = ROOT_DIR / "dataset" / "annotations"

PREDICTIONS_DIR = ROOT_DIR / "outputs" / "tabular"

OUTPUT_DIR = ROOT_DIR / "outputs" / "evaluation"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

TARGET_RECEIPTS = [
    "receipt_001",
    "receipt_003",
    "receipt_007"
]

MATCH_THRESHOLD = 75

METRICS = [
    "description",
    "description_compact",
    "suggested_description",
    "suggested_description_compact",
    "quantity",
    "unit",
    "unit_cost",
    "line_total",
    "complete_row"
]


# ==============================
# 2. LOAD AND SAVE JSON
# ==============================

def load_json(path):

    with open(path, "r", encoding="utf-8-sig") as file:

        return json.load(file)


def save_json(data, path):

    with open(path, "w", encoding="utf-8") as file:

        json.dump(
            data,
            file,
            indent=4,
            ensure_ascii=False
        )


# ==============================
# 3. NORMALIZATION
# ==============================

def normalize_text(value):

    if value is None:
        return ""

    return " ".join(
        str(value).upper().split()
    )


def compact_text(value):

    return re.sub(
        r"\s+",
        "",
        normalize_text(value)
    )


def normalize_number(value):

    if value is None:
        return None

    try:

        number = Decimal(
            str(value).replace(",", "")
        )

        return number if number.is_finite() else None

    except (InvalidOperation, ValueError):

        return None


# ==============================
# 4. COMPARE FIELDS
# ==============================

def compare_text(expected, predicted, compact=False):

    if not normalize_text(expected):
        return None

    normalizer = (
        compact_text
        if compact
        else normalize_text
    )

    return (
        normalizer(expected)
        == normalizer(predicted)
    )


def compare_numbers(expected, predicted):

    expected_value = normalize_number(expected)

    predicted_value = normalize_number(predicted)

    if expected_value is None:
        return None

    if predicted_value is None:
        return False

    return expected_value == predicted_value


def compare_units(expected, predicted):

    if not normalize_text(expected):
        return None

    expected_unit = (
        normalize_unit(expected)
        or normalize_text(expected)
    )

    predicted_unit = (
        normalize_unit(predicted)
        or normalize_text(predicted)
    )

    return expected_unit == predicted_unit


# ==============================
# 5. PRODUCT SIMILARITY
# ==============================

def description_similarity(expected, predicted):

    expected_text = compact_text(
        expected.get("raw_description")
    )

    predicted_text = compact_text(
        predicted.get("raw_description")
    )

    if not expected_text or not predicted_text:

        return 0.0

    return fuzz.ratio(
        expected_text,
        predicted_text
    )


# ==============================
# 6. MATCH PRODUCTS
# ==============================

def match_products(expected, predicted):

    candidates = []

    for expected_index, expected_item in enumerate(expected):

        for predicted_index, predicted_item in enumerate(predicted):

            similarity = description_similarity(
                expected_item,
                predicted_item
            )

            if similarity >= MATCH_THRESHOLD:

                candidates.append((
                    similarity,
                    expected_index,
                    predicted_index
                ))

    candidates.sort(
        key=lambda item: (
            -item[0],
            abs(item[1] - item[2])
        )
    )

    matched_expected = set()
    matched_predicted = set()

    matches = []

    for similarity, expected_index, predicted_index in candidates:

        if expected_index in matched_expected:
            continue

        if predicted_index in matched_predicted:
            continue

        matched_expected.add(expected_index)

        matched_predicted.add(predicted_index)

        matches.append({
            "expected_index": expected_index,

            "predicted_index": predicted_index,

            "similarity": round(
                similarity, 2
            )
        })

    missing = [
        item
        for index, item in enumerate(expected)
        if index not in matched_expected
    ]

    unexpected = [
        item
        for index, item in enumerate(predicted)
        if index not in matched_predicted
    ]

    return matches, missing, unexpected


# ==============================
# 7. EVALUATE PRODUCT FIELDS
# ==============================

def evaluate_product(expected, predicted):

    expected_description = expected.get(
        "raw_description"
    )

    predicted_description = predicted.get(
        "raw_description"
    )

    suggested_description = predicted.get(
        "suggested_description"
    ) or predicted_description

    checks = {

        "description": compare_text(
            expected_description,
            predicted_description
        ),

        "description_compact": compare_text(
            expected_description,
            predicted_description,
            compact=True
        ),

        "suggested_description": compare_text(
            expected_description,
            suggested_description
        ),

        "suggested_description_compact": compare_text(
            expected_description,
            suggested_description,
            compact=True
        ),

        "quantity": compare_numbers(
            expected.get("quantity"),
            predicted.get("quantity")
        ),

        "unit": compare_units(
            expected.get("unit"),
            predicted.get("unit")
        ),

        "unit_cost": compare_numbers(
            expected.get("unit_cost"),
            predicted.get("unit_cost")
        ),

        "line_total": compare_numbers(
            expected.get("line_total"),
            predicted.get("line_total")
        )
    }

    required_checks = [
        checks["description"],
        checks["quantity"],
        checks["unit"],
        checks["unit_cost"],
        checks["line_total"]
    ]

    applicable_checks = [
    value
    for value in required_checks
    if value is not None
]

    checks["complete_row"] = (
        bool(applicable_checks)
        and all(applicable_checks)
    )

    return checks


# ==============================
# 8. PERCENTAGE
# ==============================

def percentage(correct, total):

    if total == 0:
        return None

    return round(
        correct / total * 100,
        2
    )


# ==============================
# 9. FIELD APPLICABILITY
# ==============================

def is_applicable(item, metric):

    if metric == "complete_row":
        return True

    if "description" in metric:

        return bool(
            normalize_text(
                item.get("raw_description")
            )
        )

    if metric == "unit":

        return bool(
            normalize_text(
                item.get("unit")
            )
        )

    return normalize_number(
        item.get(metric)
    ) is not None


# ==============================
# 10. EVALUATE SECTION
# ==============================

def evaluate_section(expected, predicted):

    matches, missing, unexpected = match_products(
        expected,
        predicted
    )

    details = []

    correct_counts = {
        metric: 0
        for metric in METRICS
    }

    applicable_counts = {
        metric: sum(
            is_applicable(item, metric)
            for item in expected
        )
        for metric in METRICS
    }

    for match in matches:

        expected_item = expected[
            match["expected_index"]
        ]

        predicted_item = predicted[
            match["predicted_index"]
        ]

        checks = evaluate_product(
            expected_item,
            predicted_item
        )

        for metric, correct in checks.items():

            if correct is True:

                correct_counts[metric] += 1

        details.append({
            "expected": expected_item,

            "predicted": predicted_item,

            "similarity": match["similarity"],

            "checks": checks
        })

    matched_count = len(matches)

    precision = percentage(
        matched_count,
        len(predicted)
    )

    recall = percentage(
        matched_count,
        len(expected)
    )

    f1_score = percentage(
        2 * matched_count,
        len(expected) + len(predicted)
    )

    field_accuracy = {
        metric: percentage(
            correct_counts[metric],
            applicable_counts[metric]
        )
        for metric in METRICS
    }

    return {

        "expected_count": len(expected),

        "predicted_count": len(predicted),

        "matched_count": matched_count,

        "precision": precision,

        "recall": recall,

        "f1_score": f1_score,

        "field_accuracy": field_accuracy,

        "correct_counts": correct_counts,

        "applicable_counts": applicable_counts,

        "matched_products": details,

        "missing_products": missing,

        "unexpected_products": unexpected
    }


# ==============================
# 11. EXTRACT ANNOTATION SECTIONS
# ==============================

def get_annotation_returns(annotation):

    returns = annotation.get("returns") or []

    if not isinstance(returns, list):

        raise ValueError(
            "Unsupported annotation returns structure"
        )

    return returns


# ==============================
# 12. EVALUATE RECEIPT
# ==============================

def evaluate_receipt(receipt_id):

    annotation = load_json(
        ANNOTATIONS_DIR / f"{receipt_id}.json"
    )

    prediction = load_json(
        PREDICTIONS_DIR
        / f"{receipt_id}_tabular.json"
    )

    purchases = evaluate_section(
        annotation["items"],
        prediction["items"]
    )

    returns = evaluate_section(
        get_annotation_returns(annotation),
        prediction.get("returns", [])
    )

    return {
        "receipt_id": receipt_id,

        "purchases": purchases,

        "returns": returns,

        "unresolved_purchase_rows": len(
            prediction.get("unresolved_rows", [])
        ),

        "unresolved_return_rows": len(
            prediction.get(
                "unresolved_return_rows", []
            )
        ),

        "requires_owner_confirmation":
            prediction.get(
                "requires_owner_confirmation",
                True
            )
    }


# ==============================
# 13. DISPLAY EVALUATION
# ==============================

def format_percentage(value):

    if value is None:
        return "N/A"

    return f"{value:.2f}%"


def display_section(title, result):

    print("\n" + title)

    print("-" * 65)

    print(
        f"Expected products : "
        f"{result['expected_count']}"
    )

    print(
        f"Predicted products: "
        f"{result['predicted_count']}"
    )

    print(
        f"Matched products  : "
        f"{result['matched_count']}"
    )

    for metric in (
        "precision",
        "recall",
        "f1_score"
    ):

        print(
            f"{metric:30}: "
            f"{format_percentage(result[metric])}"
        )

    print("\nFIELD ACCURACY")

    for metric, accuracy in result["field_accuracy"].items():

        correct = result["correct_counts"][metric]

        applicable = result["applicable_counts"][metric]

        print(
            f"{metric:30}: "
            f"{format_percentage(accuracy):>8} "
            f"({correct}/{applicable})"
        )


# ==============================
# 14. AGGREGATE METRICS
# ==============================

def aggregate_sections(sections):

    expected = sum(
        section["expected_count"]
        for section in sections
    )

    predicted = sum(
        section["predicted_count"]
        for section in sections
    )

    matched = sum(
        section["matched_count"]
        for section in sections
    )

    correct_counts = {
        metric: sum(
            section["correct_counts"][metric]
            for section in sections
        )
        for metric in METRICS
    }

    applicable_counts = {
        metric: sum(
            section["applicable_counts"][metric]
            for section in sections
        )
        for metric in METRICS
    }

    return {
        "expected_count": expected,

        "predicted_count": predicted,

        "matched_count": matched,

        "precision": percentage(
            matched, predicted
        ),

        "recall": percentage(
            matched, expected
        ),

        "f1_score": percentage(
            2 * matched,
            expected + predicted
        ),

        "field_accuracy": {
            metric: percentage(
                correct_counts[metric],
                applicable_counts[metric]
            )
            for metric in METRICS
        },

        "correct_counts": correct_counts,

        "applicable_counts": applicable_counts
    }


# ==============================
# 15. MAIN PROGRAM
# ==============================

def main():

    reports = []
    failures = []

    for receipt_id in TARGET_RECEIPTS:

        print("\n" + "=" * 70)

        print(f"EVALUATING: {receipt_id}")

        print("=" * 70)

        try:

            report = evaluate_receipt(receipt_id)

            reports.append(report)

            display_section(
                "PURCHASE EVALUATION",
                report["purchases"]
            )

            if (
                report["returns"]["expected_count"]
                or report["returns"]["predicted_count"]
            ):

                display_section(
                    "RETURN EVALUATION",
                    report["returns"]
                )

            save_json(
                report,
                OUTPUT_DIR
                / f"{receipt_id}_tabular_evaluation.json"
            )

        except Exception as error:

            failures.append({
                "receipt_id": receipt_id,
                "error": str(error)
            })

            print(f"FAILED: {error}")

    purchase_summary = aggregate_sections([
        report["purchases"]
        for report in reports
    ])

    return_summary = aggregate_sections([
        report["returns"]
        for report in reports
    ])

    overall_summary = aggregate_sections([
        section
        for report in reports
        for section in (
            report["purchases"],
            report["returns"]
        )
    ])

    summary = {

        "target_receipts": len(TARGET_RECEIPTS),

        "evaluated_receipts": len(reports),

        "complete_evaluation": not failures,

        "failures": failures,

        "purchase_summary": purchase_summary,

        "return_summary": return_summary,

        "overall_summary": overall_summary
    }

    print("\n" + "=" * 70)

    print("MULTI-RECEIPT EVALUATION SUMMARY")

    print("=" * 70)

    print(f"Evaluated: {len(reports)}")

    print(f"Failed: {len(failures)}")

    if failures:
        print("WARNING: Evaluation is partial.")

    display_section(
        "ALL PURCHASE RECORDS",
        purchase_summary
    )

    display_section(
        "ALL RETURN RECORDS",
        return_summary
    )

    display_section(
        "OVERALL PERFORMANCE",
        overall_summary
    )

    save_json(
        summary,
        OUTPUT_DIR / "tabular_batch_evaluation.json"
    )

    print("\nEvaluation reports saved.")


if __name__ == "__main__":
    main()

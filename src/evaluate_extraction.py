
import json
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from rapidfuzz import fuzz


# ==============================
# 1. PATH CONFIGURATION
# ==============================

ROOT_DIR = Path(__file__).resolve().parent.parent

ANNOTATIONS_DIR = ROOT_DIR / "dataset" / "annotations"
PREDICTIONS_DIR = ROOT_DIR / "outputs" / "refined"
OUTPUT_DIR = ROOT_DIR / "outputs" / "evaluation"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

MIN_MATCH_SCORE = 75.0


# ==============================
# 2. LOAD JSON
# ==============================

def load_json(path):

    if not path.is_file():
        raise FileNotFoundError(path)

    with open(path, "r", encoding="utf-8-sig") as file:
        return json.load(file)


# ==============================
# 3. NORMALIZE VALUES
# ==============================

def normalize_text(value):

    if value is None:
        return ""

    value = str(value).upper().strip()

    return re.sub(r"\s+", " ", value)

def normalize_compact_text(value):

    text = normalize_text(value)

    return re.sub(r"\s+", "", text)


def normalize_number(value):

    if value is None:
        return None

    try:

        number = Decimal(
            str(value).replace(",", "").strip()
        )

        return number if number.is_finite() else None

    except InvalidOperation:
        return None


def compare_numbers(expected, predicted):

    expected = normalize_number(expected)
    predicted = normalize_number(predicted)

    return (
        expected is not None
        and predicted is not None
        and expected == predicted
    )


# ==============================
# 4. DESCRIPTION SIMILARITY
# ==============================

def description_similarity(expected, predicted):

    expected = normalize_text(
        expected.get("raw_description")
    )

    predicted = normalize_text(
        predicted.get("raw_description")
    )

    if not expected or not predicted:
        return 0.0

    return fuzz.ratio(expected, predicted)


# ==============================
# 5. ALIGN PRODUCT ENTRIES
# ==============================

def match_products(expected_items, predicted_items):

    candidates = []

    for expected_index, expected in enumerate(
        expected_items
    ):

        for predicted_index, predicted in enumerate(
            predicted_items
        ):

            score = description_similarity(
                expected,
                predicted
            )

            if score >= MIN_MATCH_SCORE:

                candidates.append({
                    "expected_index": expected_index,
                    "predicted_index": predicted_index,
                    "score": score
                })

    candidates.sort(
        key=lambda candidate: (
            -candidate["score"],
            abs(
                candidate["expected_index"]
                - candidate["predicted_index"]
            )
        )
    )

    matched_expected = set()
    matched_predicted = set()

    matches = []

    for candidate in candidates:

        expected_index = candidate["expected_index"]
        predicted_index = candidate["predicted_index"]

        if (
            expected_index in matched_expected
            or predicted_index in matched_predicted
        ):
            continue

        matched_expected.add(expected_index)
        matched_predicted.add(predicted_index)

        matches.append(candidate)

    matches.sort(
        key=lambda match: match["expected_index"]
    )

    missing = [
        item
        for index, item in enumerate(expected_items)
        if index not in matched_expected
    ]

    unexpected = [
        item
        for index, item in enumerate(predicted_items)
        if index not in matched_predicted
    ]

    return matches, missing, unexpected


# ==============================
# 6. EVALUATE INDIVIDUAL PRODUCT
# ==============================

def evaluate_product(expected, predicted, score):

    expected_description = normalize_text(
        expected.get("raw_description")
    )

    predicted_description = normalize_text(
        predicted.get("raw_description")
    )

    checks = {

        "description": (
            bool(expected_description)
            and expected_description
            == predicted_description
        ),

        "quantity": compare_numbers(
            expected.get("quantity"),
            predicted.get("quantity")
        ),

        "unit": (
            bool(normalize_text(expected.get("unit")))
            and normalize_text(expected.get("unit"))
            == normalize_text(predicted.get("unit"))
        ),

        "unit_cost": compare_numbers(
            expected.get("unit_cost"),
            predicted.get("unit_cost")
        ),

        "line_total": compare_numbers(
            expected.get("line_total"),
            predicted.get("line_total")
        ),

        "description_compact": (
            bool(expected_description)
            and normalize_compact_text(expected_description)
            == normalize_compact_text(predicted_description)
),
    }

    errors = []

    for field, correct in checks.items():

        if not correct:

            source_field = (
                "raw_description"
                if field in {
                    "description",
                    "description_compact"
                }
                else field
            )

            errors.append({
                "field": source_field,
                "expected": expected.get(source_field),
                "predicted": predicted.get(source_field)
            })

    return {
        "expected_row_id": expected.get("row_id"),
        "predicted_row_id": predicted.get("row_id"),

        "expected_description": expected.get(
            "raw_description"
        ),

        "predicted_description": predicted.get(
            "raw_description"
        ),

        "description_similarity": round(score, 2),

        "checks": checks,

        "complete_match": all(checks.values()),

        "errors": errors
    }


# ==============================
# 7. CALCULATE METRICS
# ==============================

def percentage(numerator, denominator):

    if denominator == 0:
        return None

    return round(
        (numerator / denominator) * 100,
        2
    )


def calculate_metrics(
    evaluations,
    expected_count,
    predicted_count
):

    matched_count = len(evaluations)

    precision = (
        matched_count / predicted_count
        if predicted_count else 0
    )

    recall = (
        matched_count / expected_count
        if expected_count else 0
    )

    f1 = (
        2 * precision * recall
        / (precision + recall)
        if precision + recall else 0
    )

    metrics = {
        "expected_products": expected_count,
        "predicted_products": predicted_count,
        "matched_products": matched_count,

        "precision": round(precision * 100, 2),
        "recall": round(recall * 100, 2),
        "f1_score": round(f1 * 100, 2)
    }

    fields = [
    "description",
    "description_compact",
    "quantity",
    "unit",
    "unit_cost",
    "line_total"
    ]

    for field in fields:

        correct = sum(
            result["checks"][field]
            for result in evaluations
        )

        # Missing products count against accuracy.
        metrics[f"{field}_accuracy"] = percentage(
            correct,
            expected_count
        )

    complete_matches = sum(
        result["complete_match"]
        for result in evaluations
    )

    metrics["complete_row_accuracy"] = percentage(
        complete_matches,
        expected_count
    )

    metrics["average_description_similarity"] = (
        round(
            sum(
                result["description_similarity"]
                for result in evaluations
            ) / matched_count,
            2
        )
        if matched_count else None
    )

    return metrics


# ==============================
# 8. EVALUATE RECEIPT
# ==============================

def evaluate_receipt(receipt_id):

    annotation = load_json(
        ANNOTATIONS_DIR / f"{receipt_id}.json"
    )

    prediction = load_json(
        PREDICTIONS_DIR
        / f"{receipt_id}_refined.json"
    )

    if annotation.get("verified") is not True:

        raise ValueError(
            "Ground truth annotation is not verified."
        )

    if (
        annotation.get("receipt_id") != receipt_id
        or prediction.get("receipt_id") != receipt_id
    ):

        raise ValueError("Receipt ID mismatch.")

    expected_items = annotation["items"]
    predicted_items = prediction["items"]

    matches, missing, unexpected = match_products(
        expected_items,
        predicted_items
    )

    evaluations = []

    for match in matches:

        expected = expected_items[
            match["expected_index"]
        ]

        predicted = predicted_items[
            match["predicted_index"]
        ]

        evaluations.append(
            evaluate_product(
                expected,
                predicted,
                match["score"]
            )
        )

    metrics = calculate_metrics(
        evaluations,
        len(expected_items),
        len(predicted_items)
    )

    return {
        "receipt_id": receipt_id,

        "metrics": metrics,

        "missing_products": missing,
        "unexpected_products": unexpected,

        "unresolved_rows": prediction.get(
            "unresolved_rows", []
        ),

        "product_evaluations": evaluations
    }


# ==============================
# 9. SAVE EVALUATION REPORT
# ==============================

def save_evaluation(data):

    path = OUTPUT_DIR / (
        f"{data['receipt_id']}_refined_evaluation.json"
    )

    with open(path, "w", encoding="utf-8") as file:

        json.dump(
            data,
            file,
            indent=4,
            ensure_ascii=False
        )

    print(f"\nReport saved to: {path}")


# ==============================
# 10. DISPLAY RESULTS
# ==============================

def display_results(data):

    print("\n" + "=" * 70)
    print("3B RECEIPT ENGINE - ACCURACY EVALUATION")
    print("=" * 70)

    for metric, value in data["metrics"].items():

        label = metric.replace("_", " ").title()

        if metric in {
            "expected_products",
            "predicted_products",
            "matched_products"
        }:

            print(f"{label:32}: {value}")

        elif value is None:

            print(f"{label:32}: N/A")

        else:

            print(f"{label:32}: {value:.2f}%")

    print("\n" + "=" * 70)
    print("DETECTED ERRORS")
    print("=" * 70)

    for result in data["product_evaluations"]:

        if not result["errors"]:
            continue

        print(
            f"\nProduct: "
            f"{result['expected_description']}"
        )

        for error in result["errors"]:

            print(f"  Field     : {error['field']}")
            print(f"  Expected  : {error['expected']}")
            print(f"  Predicted : {error['predicted']}")

    print("\nMISSING PRODUCTS")

    for item in data["missing_products"]:

        print(
            f"- {item.get('raw_description')}"
        )

    print("\nUNEXPECTED PRODUCTS")

    for item in data["unexpected_products"]:

        print(
            f"- {item.get('raw_description')}"
        )

    print(
        f"\nUnresolved rows: "
        f"{len(data['unresolved_rows'])}"
    )


# ==============================
# 11. MAIN PROGRAM
# ==============================

def main():

    receipt_id = "receipt_001"

    evaluation = evaluate_receipt(receipt_id)

    save_evaluation(evaluation)

    display_results(evaluation)


if __name__ == "__main__":
    main()

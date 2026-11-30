
import json
from pathlib import Path
from decimal import Decimal
from jsonschema import Draft202012Validator, FormatChecker


# ==============================
# 1. PATH CONFIGURATION
# ==============================

ROOT_DIR = Path(__file__).resolve().parent.parent

ANNOTATIONS_DIR = ROOT_DIR / "dataset" / "annotations"
PROCESSED_DIR = ROOT_DIR / "dataset" / "processed"
SCHEMA_PATH = ROOT_DIR / "schemas" / "annotation_schema.json"


# ==============================
# 2. LOAD JSON
# ==============================

def load_json(path):
    with open(path, "r", encoding="utf-8-sig") as file:
        return json.load(file)


# ==============================
# 3. SCHEMA VALIDATION
# ==============================

def validate_schema(data, validator):
    errors = []

    for error in validator.iter_errors(data):
        location = ".".join(str(p) for p in error.absolute_path)

        errors.append(
            f"Schema error at {location or 'root'}: "
            f"{error.message}"
        )

    return errors


# ==============================
# 4. PRODUCT ROW VALIDATION
# ==============================

def validate_rows(items, section):
    errors = []
    warnings = []
    row_ids = set()

    total_quantity = 0
    total_amount = Decimal("0.00")
    complete_amounts = True

    for item in items:
        row_id = item["row_id"]

        if row_id in row_ids:
            errors.append(
                f"{section}: Duplicate row ID {row_id}"
            )

        row_ids.add(row_id)

        quantity = item["quantity"]
        total_quantity += quantity

        unit_cost = item["unit_cost"]
        line_total = item["line_total"]

        if line_total is None:
            complete_amounts = False

        else:
            total_amount += Decimal(line_total)

        if unit_cost is None or line_total is None:
            warnings.append(
                f"{section} row {row_id}: Missing monetary value"
            )
            continue

        expected_amount = Decimal(quantity) * Decimal(unit_cost)
        actual_amount = Decimal(line_total)

        if expected_amount != actual_amount:
            errors.append(
                f"{section} row {row_id}: "
                f"{quantity} x {unit_cost} = "
                f"{expected_amount}, not {actual_amount}"
            )

    return (
        errors,
        warnings,
        total_quantity,
        total_amount,
        complete_amounts
    )


# ==============================
# 5. RECEIPT VALIDATION
# ==============================

def validate_receipt(data):
    errors = []
    warnings = []

    filename = data["filename"]
    image_path = PROCESSED_DIR / filename

    if not image_path.is_file():
        errors.append(f"Image not found: {filename}")

    if not data["verified"]:
        warnings.append("Annotation is not manually verified")

    # Price lists do not contain purchase transactions.
    if data["document_type"] == "price_list":
        return errors, warnings

    items = data["items"]
    returns = data.get("returns", [])

    if not items:
        warnings.append("No purchase items found")

    (
        item_errors,
        item_warnings,
        total_quantity,
        total_amount,
        complete_amounts
    ) = validate_rows(items, "Purchase")

    errors.extend(item_errors)
    warnings.extend(item_warnings)

    # Validate number of product lines.
    if "total_lines" in data:
        if data["total_lines"] != len(items):
            errors.append(
                f"Line count mismatch: "
                f"expected {len(items)}, "
                f"found {data['total_lines']}"
            )

    # Validate total purchase quantity.
    if data.get("total_quantity") is not None:
        if data["total_quantity"] != total_quantity:
            errors.append(
                f"Quantity mismatch: "
                f"calculated {total_quantity}, "
                f"recorded {data['total_quantity']}"
            )

    # Validate quantities grouped by purchase unit.
    if "quantity_by_unit" in data:
        calculated_units = {}

        for item in items:
            unit = item.get("unit") or "UNKNOWN"

            calculated_units[unit] = (
                calculated_units.get(unit, 0)
                + item["quantity"]
            )

        if calculated_units != data["quantity_by_unit"]:
            errors.append(
                f"Quantity by unit mismatch: "
                f"calculated {calculated_units}, "
                f"recorded {data['quantity_by_unit']}"
            )

    # Validate subtotals.
    subtotal_fields = [
        "subtotal",
        "calculated_subtotal",
        "page_subtotal"
    ]

    if complete_amounts:
        for field in subtotal_fields:
            if data.get(field) is not None:
                recorded = Decimal(data[field])

                if recorded != total_amount:
                    warnings.append(
                        f"{field} mismatch: "
                        f"calculated {total_amount}, "
                        f"recorded {recorded}. "
                        f"Manual review required."
                    )

    # Validate returned products.
    (
        return_errors,
        return_warnings,
        return_quantity,
        return_amount,
        complete_returns
    ) = validate_rows(returns, "Return")

    errors.extend(return_errors)
    warnings.extend(return_warnings)

    if data.get("total_return_quantity") is not None:
        if data["total_return_quantity"] != return_quantity:
            errors.append(
                "Return quantity mismatch"
            )

    if complete_returns and data.get("return_total") is not None:
        recorded_return = Decimal(data["return_total"])

        if recorded_return != return_amount:
            warnings.append(
                f"Return total mismatch: "
                f"calculated {return_amount}, "
                f"recorded {recorded_return}"
            )

    # Check final transaction total.
    if complete_amounts and complete_returns:
        expected_total = total_amount

        expected_total += Decimal(
            data.get("freight") or "0.00"
        )

        expected_total += Decimal(
            data.get("adjustment") or "0.00"
        )

        expected_total -= Decimal(
            data.get("discount") or "0.00"
        )

        expected_total -= Decimal(
            data.get("additional_discount") or "0.00"
        )

        expected_total -= Decimal(
            data.get("return_total") or str(return_amount)
        )

        if data.get("receipt_total") is not None:
            recorded_total = Decimal(data["receipt_total"])

            if expected_total != recorded_total:
                warnings.append(
                    f"Receipt total mismatch: "
                    f"calculated {expected_total}, "
                    f"recorded {recorded_total}. "
                    f"Check discounts, taxes and adjustments."
                )

    return errors, warnings


# ==============================
# 6. MAIN VALIDATION PROCESS
# ==============================

def main():
    schema = load_json(SCHEMA_PATH)

    Draft202012Validator.check_schema(schema)

    validator = Draft202012Validator(
        schema,
        format_checker=FormatChecker()
    )

    annotation_files = sorted(
        ANNOTATIONS_DIR.glob("*.json")
    )

    if not annotation_files:
        print("No annotation files found.")
        return 1

    passed = 0
    failed = 0
    review = 0

    receipt_ids = set()

    print("=" * 60)
    print("3B RECEIPT ENGINE - ANNOTATION VALIDATOR")
    print("=" * 60)

    for path in annotation_files:
        print(f"\nChecking: {path.name}")

        errors = []
        warnings = []

        try:
            data = load_json(path)

            errors.extend(
                validate_schema(data, validator)
            )

            # Only run business validation
            # when the JSON structure is valid.
            if not errors:
                receipt_id = data["receipt_id"]

                if receipt_id in receipt_ids:
                    errors.append(
                        f"Duplicate receipt ID: {receipt_id}"
                    )

                receipt_ids.add(receipt_id)

                receipt_errors, receipt_warnings = (
                    validate_receipt(data)
                )

                errors.extend(receipt_errors)
                warnings.extend(receipt_warnings)

        except (json.JSONDecodeError, OSError) as error:
            errors.append(str(error))

        if errors:
            failed += 1
            print("[FAILED]")

        elif warnings:
            review += 1
            print("[NEEDS REVIEW]")

        else:
            passed += 1
            print("[PASSED]")

        for error in errors:
            print(f"  ERROR: {error}")

        for warning in warnings:
            print(f"  WARNING: {warning}")

    print("\n" + "=" * 60)
    print("VALIDATION SUMMARY")
    print("=" * 60)

    print(f"Total annotations : {len(annotation_files)}")
    print(f"Passed            : {passed}")
    print(f"Needs review      : {review}")
    print(f"Failed            : {failed}")

    print("=" * 60)

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

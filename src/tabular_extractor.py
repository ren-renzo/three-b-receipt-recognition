
import argparse
import json
import re
import traceback

from decimal import Decimal
from pathlib import Path
from column_refiner import refine_column_rows
from continuation_refiner import refine_continuations
from spatial_refiner import refine_spatial_descriptions

from row_detector import (
    prepare_regions,
    group_rows
)

from column_detector import (
    find_header_row,
    create_columns,
    assign_columns
)

from product_extractor import (
    extract_products,
    validate_products
)

from text_normalizer import (
    normalize_product_description
)


# ==============================
# 1. PATH CONFIGURATION
# ==============================

ROOT_DIR = Path(__file__).resolve().parent.parent

OCR_DIR = ROOT_DIR / "outputs" / "ocr_corrected"
DESKEW_DIR = ROOT_DIR / "outputs" / "deskew"

OUTPUT_DIR = ROOT_DIR / "outputs" / "tabular"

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

    with open(path, "r", encoding="utf-8-sig") as file:

        return json.load(file)


# ==============================
# 3. SELECT OCR SOURCE
# ==============================

def get_ocr_path(receipt_id):

    if receipt_id == "receipt_003":

        return (
            DESKEW_DIR
            / f"{receipt_id}_deskewed_ocr.json"
        )

    return OCR_DIR / f"{receipt_id}_ocr.json"


# ==============================
# 4. IDENTIFY TRANSACTION SECTIONS
# ==============================

def is_return_header(row):

    text = row["text"].strip().upper()

    return bool(
        re.search(
            r"\bRETURN\s+(NO\.?|NUMBER|ITEMS)\b",
            text
        )
    )


def is_summary_row(row):

    text = row["text"].strip().upper()

    return bool(
        re.match(
            r"^(#\s*OF\s*(ITEMS|LINES)"
            r"|NO\.?\s*OF\s*LINES"
            r"|TOTAL\s*QUANTITY"
            r"|SUB\s*TOTAL"
            r"|TOTAL\b"
            r"|PAYMENTS?\b"
            r"|BALANCE\b"
            r"|REMARKS\b)",
            text
        )
    )


# ==============================
# 5. SPLIT TRANSACTION SECTIONS
# ==============================

def split_sections(rows, header_row_id):

    purchase_rows = []
    return_rows = []

    return_reference = None

    section = "purchase"

    for row in rows:

        if row["row_id"] < header_row_id:
            continue

        if is_return_header(row):

            section = "return"

            return_reference = row["text"]

            continue

        if is_summary_row(row):
            break

        if section == "purchase":

            purchase_rows.append(row)

        elif section == "return":

            return_rows.append(row)

    return {
        "purchase_rows": purchase_rows,
        "return_rows": return_rows,
        "return_reference": return_reference
    }


# ==============================
# 6. NORMALIZE PRODUCTS
# ==============================

def normalize_products(products, transaction_type):

    for product in products:

        product["original_description"] = (
            product["raw_description"]
        )

        product["raw_description"] = (
            normalize_product_description(
                product["raw_description"]
            )
        )

        product["transaction_type"] = (
            transaction_type
        )

    return products


# ==============================
# 7. EXTRACT SECTION
# ==============================

def extract_section(rows, transaction_type, ocr_data, quantity_rules=None):

    if not rows:

        return {
            "items": [],
            "unresolved_rows": [],
            "columns": [],
            "status": "empty"
        }

    header_row, headers = find_header_row(rows)

    columns = create_columns(headers)

    column_rows = assign_columns(
    rows,
    header_row,
    columns
    )

    column_rows = refine_column_rows(
    column_rows,
    columns
    )

    products, unresolved_rows = extract_products(
        column_rows, quantity_rules=quantity_rules
    )

    products = normalize_products(
        products,
        transaction_type
    )

    products = validate_products(products)

    products, unresolved_rows = refine_continuations(
        products,
        unresolved_rows
    )

    products, unresolved_rows = refine_spatial_descriptions(
        products,
        unresolved_rows,
        ocr_data
    )

    return {
        "items": products,

        "unresolved_rows": unresolved_rows,

        "columns": columns,

        "header_row_id": header_row["row_id"],

        "status": "processed"
    }


# ==============================
# 8. CALCULATE TOTALS
# ==============================

def calculate_totals(products):

    total_quantity = sum(
        product["quantity"]
        for product in products
        if product["quantity"] is not None
    )

    total_amount = sum(
        (
            Decimal(product["line_total"])
            for product in products
            if product["line_total"] is not None
        ),
        Decimal("0.00")
    )

    return {
        "total_products": len(products),

        "total_quantity": total_quantity,

        "total_amount": format(
            total_amount, ".2f"
        )
    }


# ==============================
# 9. PROCESS RECEIPT
# ==============================

def process_receipt(receipt_id, supplier_profile=None, supplier_profiles=None):

    ocr_path = get_ocr_path(receipt_id)
    data = load_json(ocr_path)
    if data.get("receipt_id") != receipt_id:
        raise ValueError(f"OCR receipt ID mismatch: {ocr_path}")
    return extract_tabular(data, ocr_path.relative_to(ROOT_DIR).as_posix(),
                           supplier_profile, supplier_profiles)


def extract_tabular(data, ocr_source, supplier_profile=None, supplier_profiles=None):
    """Run the existing tabular strategy on caller-supplied OCR evidence."""
    if supplier_profile is not None and supplier_profile not in (supplier_profiles or {}):
        raise ValueError(f"Unknown supplier profile: {supplier_profile}")
    quantity_rules = (supplier_profiles or {}).get(supplier_profile, {}).get("quantity_rules")

    regions = prepare_regions(
        data["regions"]
    )

    rows = group_rows(regions)

    header_row, _ = find_header_row(rows)

    sections = split_sections(
        rows,
        header_row["row_id"]
    )

    purchases = extract_section(
        sections["purchase_rows"],
        "purchase",
        data,
        quantity_rules=quantity_rules
    )

    # Do not silently discard an unsupported
    # return section.

    try:

        returns = extract_section(
            sections["return_rows"],
            "return",
            data
        )

    except ValueError as error:

        returns = {
            "items": [],

            "unresolved_rows":
                sections["return_rows"],

            "columns": [],

            "status": "needs_review",

            "error": str(error)
        }

    purchase_totals = calculate_totals(
        purchases["items"]
    )

    return_totals = calculate_totals(
        returns["items"]
    )

    purchase_amount = Decimal(
        purchase_totals["total_amount"]
    )

    return_amount = Decimal(
        return_totals["total_amount"]
    )

    footer_start = next((row["row_id"] for row in rows
                         if row["row_id"] > header_row["row_id"] and is_summary_row(row)), None)
    footer_regions = [region for row in rows for region in row["regions"]
                      if footer_start is not None and row["row_id"] >= footer_start]

    return {
        "receipt_id": data["receipt_id"],
        "supplier_profile": supplier_profile,
        "ocr_source": ocr_source,

        "image_path": data.get("image_path"),

        "orientation_requires_review":
            data.get(
                "orientation_requires_review",
                False
            ),

        "requires_owner_confirmation": True,

        "items": purchases["items"],

        "returns": returns["items"],

        "return_reference":
            sections["return_reference"],

        "purchase_totals": purchase_totals,

        "return_totals": return_totals,

        "calculated_net_total": (
        format(
            purchase_amount - return_amount,
            ".2f"
        )
        if (
            purchases["items"]
            and not purchases["unresolved_rows"]
            and not returns["unresolved_rows"]
            and all(
                product["line_total"] is not None
                for product in (
                    purchases["items"]
                    + returns["items"]
                )
            )
        )
        else None
    ),

        "footer_regions": footer_regions,
        "footer_validation_status": "not_validated",
        "purchase_columns": purchases["columns"],

        "return_columns": returns["columns"],

        "unresolved_rows":
            purchases["unresolved_rows"],

        "unresolved_return_rows":
            returns["unresolved_rows"],

        "return_status": returns["status"]
    }


# ==============================
# 10. SAVE RESULTS
# ==============================

def save_results(data):

    receipt_id = data["receipt_id"]

    output_path = (
        OUTPUT_DIR
        / f"{receipt_id}_tabular.json"
    )

    with open(
        output_path,
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            data,
            file,
            indent=4,
            ensure_ascii=False
        )

    print(f"\nSaved to: {output_path}")


# ==============================
# 11. DISPLAY PRODUCT DETAILS
# ==============================

def display_products(products):

    for product in products:

        print("\n" + "-" * 60)

        print(
            f"Product: "
            f"{product['raw_description']}"
        )

        print(
            f"Raw quantity : "
            f"{product.get('raw_quantity')}"
        )

        print(
            f"Quantity     : "
            f"{product['quantity']}"
        )

        print(
            f"Unit         : "
            f"{product['unit']}"
        )

        print(
            f"Unit cost    : "
            f"{product['unit_cost']}"
        )

        print(
            f"Line total   : "
            f"{product['line_total']}"
        )

        print(
            f"Status       : "
            f"{product['status']}"
        )

        if product.get("suggested_description"):

            print(
                f"Suggested description: "
                f"{product['suggested_description']}"
            )

        for warning in product["warnings"]:

            print(f"WARNING: {warning}")


# ==============================
# 12. DISPLAY SUMMARY
# ==============================

def display_results(data):

    print("\nPURCHASE PRODUCTS")

    display_products(data["items"])

    print("\nRETURN PRODUCTS")

    display_products(data["returns"])

    print("\n" + "=" * 60)

    print("EXTRACTION SUMMARY")

    print("=" * 60)

    purchases = data["purchase_totals"]
    returns = data["return_totals"]

    print(
        f"Purchase products : "
        f"{purchases['total_products']}"
    )

    print(
        f"Purchase quantity : "
        f"{purchases['total_quantity']}"
    )

    print(
        f"Purchase subtotal : "
        f"{purchases['total_amount']}"
    )

    print(
        f"Return products   : "
        f"{returns['total_products']}"
    )

    print(
        f"Return amount     : "
        f"{returns['total_amount']}"
    )

    print(
        f"Calculated net    : "
        f"{data['calculated_net_total']}"
    )

    print(
        f"Unresolved rows   : "
        f"{len(data['unresolved_rows'])}"
    )

    print(
        f"Unresolved returns: "
        f"{len(data['unresolved_return_rows'])}"
    )

    print("\nUNRESOLVED PURCHASE ROWS")

    for row in data["unresolved_rows"]:
        print(row)

    print("\nUNRESOLVED RETURN ROWS")

    for row in data["unresolved_return_rows"]:
        print(row)


# ==============================
# 13. MAIN PROGRAM
# ==============================

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--supplier-profile", action="append", default=[],
                        metavar="RECEIPT_ID=PROFILE")
    args = parser.parse_args()
    profiles = {}
    assignments = {}
    if args.supplier_profile:
        profiles = load_json(ROOT_DIR / "knowledge" / "supplier_aliases.json")["supplier_profiles"]
    for assignment in args.supplier_profile:
        receipt_id, separator, profile = assignment.partition("=")
        if not separator or receipt_id not in TARGET_RECEIPTS or profile not in profiles or receipt_id in assignments:
            parser.error(f"Invalid or duplicate supplier profile assignment: {assignment}")
        assignments[receipt_id] = profile

    successful = 0
    failed = 0

    for receipt_id in TARGET_RECEIPTS:

        print("\n" + "=" * 70)

        print(f"RECEIPT: {receipt_id}")

        print("=" * 70)

        try:

            data = process_receipt(receipt_id, assignments.get(receipt_id), profiles)

            save_results(data)

            display_results(data)

            successful += 1

        except Exception as error:

            print(f"FAILED: {error}")

            traceback.print_exc()

            failed += 1

    print("\n" + "=" * 70)

    print("BATCH TABULAR EXTRACTION SUMMARY")

    print("=" * 70)

    print(f"Successful: {successful}")
    print(f"Failed    : {failed}")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

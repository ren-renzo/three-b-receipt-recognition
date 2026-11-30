
import json
import re
from decimal import Decimal
from pathlib import Path
from statistics import median
from text_normalizer import normalize_product_description
from quantity_parser import parse_purchase_quantity


# ==============================
# 1. PATH CONFIGURATION
# ==============================

ROOT_DIR = Path(__file__).resolve().parent.parent

COLUMNS_DIR = ROOT_DIR / "outputs" / "columns"
OUTPUT_DIR = ROOT_DIR / "outputs" / "products"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


# ==============================
# 2. LOAD COLUMN RESULTS
# ==============================

def load_columns(receipt_id):

    path = COLUMNS_DIR / f"{receipt_id}_columns.json"

    with open(path, "r", encoding="utf-8") as file:
        return json.load(file)


# ==============================
# 3. NORMALIZE VALUES
# ==============================

def parse_quantity(value):

    if not value:
        return None

    value = value.strip()

    # Accept ordinary positive integer quantities.
    if re.fullmatch(r"[0-9]+", value):

        quantity = int(value)

        return quantity if quantity > 0 else None

    return None


def parse_money(value):

    if not value:
        return None

    value = value.strip().replace(",", "")

    # Reject ambiguous or malformed values.
    if not re.fullmatch(r"[0-9]+\.[0-9]{2}", value):
        return None

    return format(Decimal(value), ".2f")


def normalize_description(value):

    if not value:
        return None

    # Normalize whitespace without changing specifications.
    return " ".join(value.split())


# ==============================
# 4. IDENTIFY PRODUCT ROWS
# ==============================


def is_product_row(fields):

    parsed_quantity = parse_purchase_quantity(
        fields.get("quantity"),
        fields.get("unit")
    )

    quantity = parsed_quantity["quantity"]

    description = fields.get("raw_description")

    has_price = bool(
        fields.get("unit_cost")
        or fields.get("line_total")
    )

    return (
        quantity is not None
        and bool(description)
        and has_price
    )



# ==============================
# 5. CREATE PRODUCT RECORD
# ==============================


def create_product(row, product_id, quantity_rules=None):

    fields = row["fields"]

    parsed_quantity = parse_purchase_quantity(
        fields.get("quantity"),
        fields.get("unit"),
        quantity_rules=quantity_rules
    )

    product = {
        "row_id": product_id,

        "raw_description": normalize_description(
            fields.get("raw_description")
        ),

        "raw_quantity": parsed_quantity[
            "raw_quantity"
        ],

        "raw_unit": fields.get("unit"),
        "supplier_quantity_rule_applied": parsed_quantity["supplier_rule_applied"],

        "quantity": parsed_quantity[
            "quantity"
        ],

        "unit": parsed_quantity[
            "unit"
        ],

        "quantity_format": parsed_quantity[
            "format"
        ],

        "compound_factor": parsed_quantity[
            "compound_factor"
        ],

        "units_per_package": parsed_quantity[
            "units_per_package"
        ],

        "stock_quantity": parsed_quantity[
            "stock_quantity"
        ],

        "original_price": parse_money(
            fields.get("original_price")
        ),

        "discount": parse_money(
            fields.get("discount")
        ),

        "unit_cost": parse_money(
            fields.get("unit_cost")
        ),

        "line_total": parse_money(
            fields.get("line_total")
        ),

        "source_rows": [
            row["row_id"]
        ],

        "source_regions": row.get(
            "source_regions", {}
        ).copy(),

        "quantity_warnings": (
            parsed_quantity["warnings"].copy()
        ),

        "warnings": (
            parsed_quantity["warnings"].copy()
        ),
        "document_row_number": row.get(
            "document_row_number"
        ),

        "original_fields": row.get(
            "original_fields", fields
        ).copy(),

        "refinement_notes": row.get(
            "refinement_notes", []
        ).copy(),
    }

    return product


# ==============================
# 6. IDENTIFY CONTINUATION ROW
# ==============================

def is_continuation_row(fields):

    if not fields.get("raw_description"):
        return False

    # Only merge description-only rows.
    other_fields = [
        field for field, value in fields.items()
        if field != "raw_description" and value
    ]

    return not other_fields


# ==============================
# 7. MERGE DESCRIPTION
# ==============================

def merge_description(product, row):

    description = row["fields"]["raw_description"]

    product["raw_description"] = normalize_description(
        product["raw_description"] + " " + description
    )

    product["source_rows"].append(row["row_id"])

    for field, region_ids in row.get(
        "source_regions", {}
    ).items():

        existing = product["source_regions"].setdefault(
            field, []
        )

        existing.extend(region_ids)


# ==============================
# 8. EXTRACT PRODUCTS
# ==============================

def extract_products(rows, quantity_rules=None):

    products = []
    unresolved_rows = []

    current_product = None
    last_y = None

    # Estimate spacing between product rows.
    anchors = [
        row["y_center"]
        for row in rows
        if is_product_row(row["fields"])
    ]

    gaps = [
        current - previous
        for previous, current in zip(
            anchors, anchors[1:]
        )
        if current > previous
    ]

    max_merge_gap = (
        median(gaps) * 0.8 if gaps else 0
    )

    for row in rows:

        fields = row["fields"]
        current_y = row["y_center"]

        # Start a new product.
        if is_product_row(fields):

            current_product = create_product(
                row,
                len(products) + 1,
                quantity_rules=quantity_rules
            )

            products.append(current_product)

            last_y = current_y

        # Attach nearby continuation descriptions.
        elif (
            current_product is not None
            and is_continuation_row(fields)
            and last_y is not None
            and 0 <= current_y - last_y <= max_merge_gap
        ):

            merge_description(
                current_product,
                row
            )

            last_y = current_y

        # Preserve uncertain rows for manual review.
        else:

            unresolved_rows.append(row)

            current_product = None
            last_y = None

    return products, unresolved_rows


# ==============================
# 9. VALIDATE PRODUCT VALUES
# ==============================


def validate_products(products):

    for product in products:

        warnings = list(
            product.get("warnings", [])
        )

        if product.get("refinement_notes"):
        
            warnings.append(
                "Column refinement requires confirmation"
            )

        quantity = product["quantity"]

        unit_cost = product["unit_cost"]

        line_total = product["line_total"]

        if not product["unit"]:

            warnings.append(
                "Missing purchase unit"
            )

        if (
            quantity is None
            or unit_cost is None
            or line_total is None
        ):

            warnings.append(
                "Missing or invalid numeric information"
            )

        else:

            expected = (
                Decimal(quantity)
                * Decimal(unit_cost)
            )

            actual = Decimal(line_total)

            if expected != actual:

                warnings.append(
                    f"Amount mismatch: "
                    f"expected {expected}, "
                    f"found {actual}"
                )

        # Do not expose a stock conversion when arithmetic is unverified.
        if product.get("supplier_quantity_rule_applied") and (
            quantity is None or unit_cost is None or line_total is None
            or Decimal(quantity) * Decimal(unit_cost) != Decimal(line_total)
        ):
            product["stock_quantity"] = None

        # Remove duplicate warnings.
        product["warnings"] = list(
            dict.fromkeys(warnings)
        )

        product["status"] = (
            "needs_review"
            if product["warnings"]
            else "extracted"
        )

    return products


# ==============================
# 10. SAVE PRODUCT RESULTS
# ==============================

def save_products(
    receipt_id,
    products,
    unresolved_rows
):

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

    output = {
        "receipt_id": receipt_id,

        "total_products": len(products),

        "extracted_quantity": total_quantity,

        "calculated_subtotal": format(
            total_amount, ".2f"
        ),

        "unresolved_row_count": len(
            unresolved_rows
        ),

        "requires_owner_confirmation": True,

        "items": products,

        "unresolved_rows": unresolved_rows
    }

    path = (
        OUTPUT_DIR
        / f"{receipt_id}_products.json"
    )

    with open(path, "w", encoding="utf-8") as file:

        json.dump(
            output,
            file,
            indent=4,
            ensure_ascii=False
        )

    print(f"\nSaved to: {path}")

    return output


# ==============================
# 11. DISPLAY RESULTS
# ==============================

def display_results(data):

    print("\n" + "=" * 70)
    print("EXTRACTED PRODUCTS")
    print("=" * 70)

    for product in data["items"]:

        print(
            f"\nPRODUCT {product['row_id']:03d}"
        )

        print(
            f"Description : "
            f"{product['raw_description']}"
        )

        print(
            f"Quantity    : {product['quantity']}"
        )

        print(
            f"Unit        : {product['unit']}"
        )

        print(
            f"Unit Cost   : {product['unit_cost']}"
        )

        print(
            f"Line Total  : {product['line_total']}"
        )

        print(
            f"Source Rows : {product['source_rows']}"
        )

        print(
            f"Status      : {product['status']}"
        )

        for warning in product["warnings"]:
            print(f"WARNING: {warning}")

    print("\n" + "=" * 70)
    print("EXTRACTION SUMMARY")
    print("=" * 70)

    print(
        f"Total products  : {data['total_products']}"
    )

    print(
        f"Total quantity  : {data['extracted_quantity']}"
    )

    print(
        f"Subtotal        : {data['calculated_subtotal']}"
    )

    print(
        f"Unresolved rows : "
        f"{data['unresolved_row_count']}"
    )



# ==============================
# 12. MAIN PROGRAM
# ==============================

def main():

    receipt_id = "receipt_001"

    data = load_columns(receipt_id)

    products, unresolved_rows = extract_products(
        data["rows"]
    )

    # Normalize product descriptions.
    for product in products:

        product["original_description"] = (
            product["raw_description"]
        )

        product["raw_description"] = (
            normalize_product_description(
                product["raw_description"]
            )
        )

    # Validate all products after normalization.
    products = validate_products(products)

    output = save_products(
        receipt_id,
        products,
        unresolved_rows
    )

    display_results(output)


if __name__ == "__main__":
    main()


import csv
import json
import re
import unicodedata

from pathlib import Path
from collections import Counter, defaultdict


# ==============================
# 1. CONFIGURATION
# ==============================

ROOT_DIR = Path(__file__).resolve().parent.parent

CATALOG_PATH = (
    ROOT_DIR / "knowledge" / "product_catalog.csv"
)

OUTPUT_DIR = ROOT_DIR / "outputs" / "catalog"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

REQUIRED_COLUMNS = {
    "product_id",
    "name",
    "description",
    "product_name",
    "category",
    "sku",
    "barcode"
}


# ==============================
# 2. CLEAN FIELD VALUES
# ==============================

def clean_value(value):

    if value is None:
        return None

    value = str(value).strip()

    if not value or value.upper() == "NULL":
        return None

    return value


# ==============================
# 3. NORMALIZE PRODUCT TEXT
# ==============================

def normalize_text(value):

    if value is None:
        return ""

    value = unicodedata.normalize(
        "NFC", str(value)
    )

    value = value.upper()

    value = re.sub(
        r"\s+",
        " ",
        value
    )

    return value.strip()


def compact_text(value):

    return re.sub(
        r"\s+",
        "",
        normalize_text(value)
    )


# ==============================
# 4. CREATE PRODUCT RECORD
# ==============================

def create_product(row):

    product_id = int(row["product_id"])

    if product_id <= 0:

        raise ValueError(
            "Product ID must be positive"
        )

    name = clean_value(row["name"])

    description = clean_value(
        row["description"]
    )

    product_name = clean_value(
        row["product_name"]
    )

    category = clean_value(
        row["category"]
    )

    sku = clean_value(row["sku"])

    barcode = clean_value(row["barcode"])

    required_values = {
        "name": name,
        "product_name": product_name,
        "category": category,
        "sku": sku,
        "barcode": barcode
    }

    for field, value in required_values.items():

        if not value:

            raise ValueError(
                f"Missing required value: {field}"
            )

    return {

        "product_id": product_id,

        "name": name,

        "description": description,

        "product_name": product_name,

        "category": category,

        "sku": sku,

        "barcode": barcode,

        "normalized_name": normalize_text(
            product_name
        ),

        "compact_name": compact_text(
            product_name
        ),

        "normalized_category": normalize_text(
            category
        )
    }


# ==============================
# 5. LOAD PRODUCT CATALOG
# ==============================

def load_catalog(path=CATALOG_PATH):

    products = []

    errors = []

    with open(
        path,
        "r",
        encoding="utf-8-sig",
        newline=""
    ) as file:

        reader = csv.DictReader(file)

        available_columns = set(
            reader.fieldnames or []
        )

        missing_columns = (
            REQUIRED_COLUMNS - available_columns
        )

        if missing_columns:

            raise ValueError(
                f"Missing CSV columns: "
                f"{sorted(missing_columns)}"
            )

        for row_number, row in enumerate(
            reader,
            start=2
        ):

            try:

                product = create_product(row)

                products.append(product)

            except (
                ValueError,
                TypeError,
                KeyError
            ) as error:

                errors.append({
                    "csv_row": row_number,
                    "error": str(error)
                })

    return products, errors


# ==============================
# 6. VALIDATE PRODUCT CATALOG
# ==============================

def validate_catalog(products):

    errors = []
    warnings = []

    for field in [
        "product_id",
        "sku",
        "barcode"
    ]:

        counts = Counter(
            product[field]
            for product in products
        )

        duplicates = [

            value

            for value, count in counts.items()

            if count > 1
        ]

        for value in duplicates:

            errors.append({
                "field": field,
                "value": value,
                "error": "Duplicate identifier"
            })

    name_counts = Counter(
        product["compact_name"]
        for product in products
    )

    for name, count in name_counts.items():

        if count > 1:

            warnings.append({
                "field": "product_name",
                "value": name,
                "warning": (
                    "Possible duplicate product name"
                )
            })

    if not products:

        errors.append({
            "error": "Product catalog is empty"
        })

    return errors, warnings


# ==============================
# 7. BUILD PRODUCT INDEXES
# ==============================

def build_indexes(products):

    indexes = {

        "by_id": {},

        "by_sku": {},

        "by_barcode": {},

        "by_category": defaultdict(list),

        "by_compact_name": defaultdict(list)
    }

    for product in products:

        indexes["by_id"][
            product["product_id"]
        ] = product

        indexes["by_sku"][
            product["sku"]
        ] = product

        indexes["by_barcode"][
            product["barcode"]
        ] = product

        indexes["by_category"][
            product["normalized_category"]
        ].append(product)

        indexes["by_compact_name"][
            product["compact_name"]
        ].append(product)

    return indexes


# ==============================
# 8. GENERATE CATALOG SUMMARY
# ==============================

def generate_summary(products):

    categories = Counter(
        product["normalized_category"]
        for product in products
    )

    return {

        "total_products": len(products),

        "total_categories": len(categories),

        "category_distribution": dict(
            categories.most_common()
        ),

        "unique_skus": len({
            product["sku"]
            for product in products
        }),

        "unique_barcodes": len({
            product["barcode"]
            for product in products
        }),

        "missing_descriptions": sum(
            product["description"] is None
            for product in products
        )
    }


# ==============================
# 9. SAVE VALIDATED CATALOG
# ==============================

def save_catalog(
    products,
    summary,
    warnings
):

    output_path = (
        OUTPUT_DIR / "catalog.json"
    )

    report = {

        "source": CATALOG_PATH.relative_to(
            ROOT_DIR
        ).as_posix(),

        "valid": True,

        "summary": summary,

        "warnings": warnings,

        "products": products
    }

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

    print(f"\nSaved to: {output_path}")


# ==============================
# 10. DISPLAY PRODUCTS
# ==============================

def display_products(products):

    for product in products:

        print("\n" + "-" * 65)

        print(
            f"Product ID : "
            f"{product['product_id']}"
        )

        print(
            f"Original   : "
            f"{product['product_name']}"
        )

        print(
            f"Normalized : "
            f"{product['normalized_name']}"
        )

        print(
            f"Compact    : "
            f"{product['compact_name']}"
        )

        print(
            f"Category   : "
            f"{product['category']}"
        )

        print(
            f"SKU        : "
            f"{product['sku']}"
        )


# ==============================
# 11. MAIN PROGRAM
# ==============================

def main():

    print("=" * 70)

    print("3B RECEIPT ENGINE - PRODUCT CATALOG")

    print("=" * 70)

    products, loading_errors = load_catalog()

    validation_errors, warnings = (
        validate_catalog(products)
    )

    errors = (
        loading_errors + validation_errors
    )

    if errors:

        print("\nCATALOG VALIDATION FAILED")

        for error in errors:

            print(error)

        raise SystemExit(1)

    indexes = build_indexes(products)

    summary = generate_summary(products)

    display_products(products)

    print("\n" + "=" * 70)

    print("CATALOG SUMMARY")

    print("=" * 70)

    print(
        json.dumps(
            summary,
            indent=4
        )
    )

    print(f"\nValidation errors: {len(errors)}")

    print(f"Warnings         : {len(warnings)}")

    print("\nCATALOG INDEXES")

    for name, index in indexes.items():

        print(f"{name:20}: {len(index)}")

    save_catalog(
        products,
        summary,
        warnings
    )


if __name__ == "__main__":
    main()

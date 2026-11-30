
import json
from pathlib import Path

from product_extractor import validate_products
from ocr_retry import VALID_UNITS, MIN_CONFIDENCE


# ==============================
# 1. PATH CONFIGURATION
# ==============================

ROOT_DIR = Path(__file__).resolve().parent.parent

PRODUCTS_DIR = ROOT_DIR / "outputs" / "products"
RETRY_DIR = ROOT_DIR / "outputs" / "retry"
OUTPUT_DIR = ROOT_DIR / "outputs" / "refined"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


# ==============================
# 2. LOAD JSON
# ==============================

def load_json(path):

    with open(path, "r", encoding="utf-8-sig") as file:
        return json.load(file)


# ==============================
# 3. REFINE PRODUCT RESULTS
# ==============================

def refine_products(product_data, retry_data):

    if (
        product_data["receipt_id"]
        != retry_data["receipt_id"]
    ):
        raise ValueError("Receipt ID mismatch.")

    products = product_data["items"]

    retry_results = {
        result["row_id"]: result
        for result in retry_data["results"]
    }

    recovered_count = 0

    for product in products:

        row_id = product["row_id"]

        retry = retry_results.get(row_id)

        if retry is None:
            continue

        # Never overwrite an existing unit.
        if product.get("unit"):
            continue

        suggested_unit = retry.get("suggested_unit")
        confidence = retry.get("confidence")

        if (
            retry.get("status") == "recovered_candidate"
            and suggested_unit in VALID_UNITS
            and confidence is not None
            and confidence >= MIN_CONFIDENCE
        ):

            product["original_unit"] = product.get("unit")

            product["unit"] = suggested_unit

            product["unit_source"] = "targeted_ocr_retry"

            product["unit_confidence"] = confidence

            product["unit_requires_confirmation"] = True

            product["unit_retry_evidence"] = {
                "crop_box": retry.get("crop_box"),
                "candidates": retry.get("candidates", [])
            }

            recovered_count += 1

            print(f"\nProduct {row_id}")
            print(f"Description: {product['raw_description']}")
            print(f"Recovered unit: {suggested_unit}")
            print(f"Confidence: {confidence * 100:.2f}%")

    return products, recovered_count


# ==============================
# 4. REVALIDATE PRODUCTS
# ==============================


def revalidate_products(products):

    for product in products:

        warnings = product.get(
            "quantity_warnings", []
        ).copy()

        if product.get("unit"):

            warnings = [
                warning
                for warning in warnings
                if warning not in {
                    "Missing purchase unit",
                    "Missing or unrecognized purchase unit"
                }
            ]

        product["warnings"] = warnings

    products = validate_products(products)

    for product in products:

        if product.get("unit_requires_confirmation"):

            product["warnings"].append(
                "Recovered unit requires owner confirmation"
            )

            product["status"] = "needs_review"

    return products



# ==============================
# 5. SAVE REFINED RESULTS
# ==============================

def save_results(data):

    receipt_id = data["receipt_id"]

    output_path = (
        OUTPUT_DIR / f"{receipt_id}_refined.json"
    )

    with open(output_path, "w", encoding="utf-8") as file:

        json.dump(
            data,
            file,
            indent=4,
            ensure_ascii=False
        )

    print(f"\nSaved to: {output_path}")


# ==============================
# 6. MAIN PROGRAM
# ==============================

def main():

    receipt_id = "receipt_001"

    product_data = load_json(
        PRODUCTS_DIR / f"{receipt_id}_products.json"
    )

    retry_data = load_json(
        RETRY_DIR / f"{receipt_id}_retry.json"
    )

    products, recovered_count = refine_products(
        product_data,
        retry_data
    )

    products = revalidate_products(products)

    product_data["items"] = products

    product_data["recovered_fields"] = recovered_count

    product_data["requires_owner_confirmation"] = True

    save_results(product_data)

    print("\n" + "=" * 60)
    print("RESULT REFINEMENT SUMMARY")
    print("=" * 60)

    print(f"Total products: {len(products)}")
    print(f"Recovered fields: {recovered_count}")

    print(
        "Needs review:",
        sum(
            product["status"] == "needs_review"
            for product in products
        )
    )


if __name__ == "__main__":
    main()

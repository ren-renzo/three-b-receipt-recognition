
import json
from pathlib import Path

from PIL import Image, ImageOps
from ocr_engine import initialize_ocr


# ==============================
# 1. PATH CONFIGURATION
# ==============================

ROOT_DIR = Path(__file__).resolve().parent.parent

OUTPUT_DIR = ROOT_DIR / "outputs" / "retry"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

VALID_UNITS = {
    "PC", "PCS",
    "SET", "SETS",
    "BOX", "BOXES",
    "CARTON", "CTN",
    "PAIR", "PAIRS",
    "PACK", "PK",
    "DOZEN", "DZ"
}

MIN_CONFIDENCE = 0.85


# ==============================
# 2. LOAD JSON
# ==============================

def load_json(path):

    with open(path, "r", encoding="utf-8-sig") as file:
        return json.load(file)


# ==============================
# 3. FIND MISSING UNITS
# ==============================

def find_missing_units(products):

    return [
        product
        for product in products
        if not product.get("unit")
    ]


# ==============================
# 4. CALCULATE CROP AREA
# ==============================

def get_unit_crop(
    product,
    columns,
    regions,
    image_size
):

    unit_column = next(
        (
            column for column in columns
            if column["field"] == "unit"
        ),
        None
    )

    if unit_column is None:
        return None

    quantity_ids = product.get(
        "source_regions", {}
    ).get("quantity", [])

    quantity_regions = [
        region for region in regions
        if region["region_id"] in quantity_ids
    ]

    if len(quantity_regions) != 1:
        return None

    box = quantity_regions[0]["bounding_box"]

    text_height = box[3] - box[1]
    padding = text_height * 0.20

    width, height = image_size

    left = max(
        0, int(unit_column["x_min"])
    )

    right_boundary = unit_column["x_max"]

    right = min(
        width,
        int(right_boundary)
        if right_boundary is not None
        else width
    )

    top = max(
        0, int(box[1] - padding)
    )

    bottom = min(
        height, int(box[3] + padding)
    )

    if right <= left or bottom <= top:
        return None

    return (left, top, right, bottom)


# ==============================
# 5. ENHANCE CROPPED IMAGE
# ==============================

def enhance_crop(image):

    image = ImageOps.grayscale(image)

    image = ImageOps.autocontrast(image)

    image = image.resize(
        (
            image.width * 2,
            image.height * 2
        ),
        Image.Resampling.LANCZOS
    )

    image = ImageOps.expand(
        image,
        border=20,
        fill=255
    )

    return image.convert("RGB")


# ==============================
# 6. RETRY TEXT RECOGNITION
# ==============================

def recognize_unit(ocr, image_path):

    results = ocr.predict(
        input=str(image_path)
    )

    candidates = []

    for result in results:

        for text, score in zip(
            result["rec_texts"],
            result["rec_scores"],
            strict=True
        ):

            text = text.strip().upper()

            candidates.append({
                "text": text,
                "confidence": float(score)
            })

    valid = [
        candidate for candidate in candidates
        if (
            candidate["text"] in VALID_UNITS
            and candidate["confidence"]
            >= MIN_CONFIDENCE
        )
    ]

    distinct_units = {
        candidate["text"]
        for candidate in valid
    }

    if len(distinct_units) == 1:

        best = max(
            valid,
            key=lambda candidate:
                candidate["confidence"]
        )

        return best, candidates

    return None, candidates


# ==============================
# 7. MAIN PROGRAM
# ==============================

def main():

    receipt_id = "receipt_001"

    ocr_data = load_json(
        ROOT_DIR / "outputs" / "ocr"
        / f"{receipt_id}_ocr.json"
    )

    column_data = load_json(
        ROOT_DIR / "outputs" / "columns"
        / f"{receipt_id}_columns.json"
    )

    product_data = load_json(
        ROOT_DIR / "outputs" / "products"
        / f"{receipt_id}_products.json"
    )

    missing = find_missing_units(
        product_data["items"]
    )

    print(f"Missing units: {len(missing)}")

    if not missing:
        print("No OCR retry required.")
        return

    image_path = (
        ROOT_DIR / "dataset" / "processed"
        / ocr_data["filename"]
    )

    with Image.open(image_path) as source:

        image = source.convert("RGB")

    ocr = initialize_ocr()

    report = []

    for product in missing:

        row_id = product["row_id"]

        print("\n" + "=" * 60)
        print(product["raw_description"])

        crop_box = get_unit_crop(
            product,
            column_data["columns"],
            ocr_data["regions"],
            image.size
        )

        entry = {
            "row_id": row_id,
            "original_unit": product.get("unit"),
            "crop_box": crop_box,
            "suggested_unit": None,
            "confidence": None,
            "candidates": [],
            "status": "needs_review"
        }

        if crop_box is None:

            print("Unable to locate missing field.")

            report.append(entry)

            continue

        cropped = image.crop(crop_box)

        original_crop_path = (
            OUTPUT_DIR
            / f"{receipt_id}_row_{row_id}_crop.png"
        )

        cropped.save(original_crop_path)

        enhanced = enhance_crop(cropped)

        enhanced_path = (
            OUTPUT_DIR
            / f"{receipt_id}_row_{row_id}_enhanced.png"
        )

        enhanced.save(enhanced_path)

        best, candidates = recognize_unit(
            ocr,
            enhanced_path
        )

        entry["candidates"] = candidates

        if best:

            entry["suggested_unit"] = best["text"]
            entry["confidence"] = best["confidence"]
            entry["status"] = "recovered_candidate"

            print(f"Suggested unit: {best['text']}")

            print(
                f"Confidence: "
                f"{best['confidence'] * 100:.2f}%"
            )

        else:

            print("Unit could not be recovered reliably.")

        print(f"Candidates: {candidates}")

        report.append(entry)

    output_path = (
        OUTPUT_DIR / f"{receipt_id}_retry.json"
    )

    with open(output_path, "w", encoding="utf-8") as file:

        json.dump(
            {
                "receipt_id": receipt_id,
                "requires_owner_confirmation": True,
                "results": report
            },
            file,
            indent=4,
            ensure_ascii=False
        )

    print(f"\nRetry report saved to: {output_path}")


if __name__ == "__main__":
    main()

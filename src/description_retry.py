
import json
import math

from pathlib import Path
from PIL import Image, ImageOps, ImageFilter

from ocr_engine import initialize_ocr


# ==============================
# 1. CONFIGURATION
# ==============================

ROOT_DIR = Path(__file__).resolve().parent.parent

TABULAR_DIR = ROOT_DIR / "outputs" / "tabular"

OUTPUT_DIR = ROOT_DIR / "outputs" / "description_retry"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

TARGET_RECEIPTS = ["receipt_003"]


# ==============================
# 2. LOAD JSON
# ==============================

def load_json(path):

    with open(path, "r", encoding="utf-8-sig") as file:
        return json.load(file)


# ==============================
# 3. CREATE REGION INDEX
# ==============================

def create_region_index(ocr_data):

    return {
        region["region_id"]: region
        for region in ocr_data["regions"]
    }


# ==============================
# 4. CROP TEXT REGION
# ==============================

def crop_region(image, region):

    x1, y1, x2, y2 = region["bounding_box"]

    height = max(1, y2 - y1)

    padding = max(4, int(height * 0.10))

    crop_box = (
        max(0, math.floor(x1 - padding)),
        max(0, math.floor(y1 - padding)),
        min(image.width, math.ceil(x2 + padding)),
        min(image.height, math.ceil(y2 + padding))
    )

    if (
        crop_box[2] <= crop_box[0]
        or crop_box[3] <= crop_box[1]
    ):

        raise ValueError("Invalid region boundaries")

    return image.crop(crop_box), crop_box


# ==============================
# 5. PREPARE IMAGE VARIANTS
# ==============================

def prepare_variants(crop):

    original = ImageOps.expand(
        crop.convert("RGB"),
        border=20,
        fill="white"
    )

    grayscale = ImageOps.grayscale(crop)

    enhanced = ImageOps.autocontrast(
        grayscale
    )

    enlarged = enhanced.resize(
        (
            enhanced.width * 2,
            enhanced.height * 2
        ),
        Image.Resampling.LANCZOS
    )

    sharpened = enlarged.filter(
        ImageFilter.UnsharpMask(
            radius=1.5,
            percent=120,
            threshold=3
        )
    )

    return {

        "original": original,

        "enhanced": ImageOps.expand(
            enlarged.convert("RGB"),
            border=20,
            fill="white"
        ),

        "sharpened": ImageOps.expand(
            sharpened.convert("RGB"),
            border=20,
            fill="white"
        )
    }


# ==============================
# 6. RECOGNIZE CROP
# ==============================

def recognize_crop(ocr, image_path):

    recognized = []

    results = ocr.predict(
        input=str(image_path)
    )

    for result in results:

        texts = result["rec_texts"]

        scores = result["rec_scores"]

        boxes = result["rec_boxes"]

        for text, score, box in zip(
            texts,
            scores,
            boxes,
            strict=True
        ):

            if not text.strip():
                continue

            recognized.append({

                "text": text.strip(),

                "confidence": float(score),

                "bounding_box": [
                    int(value)
                    for value in box
                ]
            })

    if not recognized:

        return {
            "text": None,
            "confidence": None,
            "regions": []
        }

    # Each crop represents one text region.
    # Sort detected fragments left to right.
    recognized.sort(
        key=lambda item: item["bounding_box"][0]
    )

    text = " ".join(
        item["text"]
        for item in recognized
    )

    confidence = sum(
        item["confidence"]
        for item in recognized
    ) / len(recognized)

    return {

        "text": text,

        "confidence": round(confidence, 6),

        "regions": recognized
    }


# ==============================
# 7. RETRY DESCRIPTION REGION
# ==============================

def retry_region(
    ocr,
    image,
    region,
    receipt_dir
):

    region_id = region["region_id"]

    region_dir = (
        receipt_dir / f"region_{region_id}"
    )

    region_dir.mkdir(
        parents=True,
        exist_ok=True
    )

    crop, crop_box = crop_region(
        image,
        region
    )

    variants = prepare_variants(crop)

    candidates = []

    for variant_name, variant_image in variants.items():

        image_path = (
            region_dir / f"{variant_name}.png"
        )

        variant_image.save(image_path)

        result = recognize_crop(
            ocr,
            image_path
        )

        candidates.append({

            "variant": variant_name,

            "image_path": image_path.relative_to(
                ROOT_DIR
            ).as_posix(),

            **result
        })

    return {

        "region_id": region_id,

        "original_text": region["text"],

        "original_confidence": region["confidence"],

        "crop_box": list(crop_box),

        "candidates": candidates,

        "requires_confirmation": True
    }


# ==============================
# 8. DISPLAY CANDIDATES
# ==============================

def display_result(result):

    print(
        f"\nOriginal region: "
        f"{result['original_text']}"
    )

    print(
        f"Original confidence: "
        f"{result['original_confidence'] * 100:.2f}%"
    )

    for candidate in result["candidates"]:

        confidence = candidate["confidence"]

        confidence_text = (
            f"{confidence * 100:.2f}%"
            if confidence is not None
            else "N/A"
        )

        print(
            f"  {candidate['variant']:12} | "
            f"{confidence_text:8} | "
            f"{candidate['text']}"
        )


# ==============================
# 9. PROCESS RECEIPT
# ==============================

def process_receipt(ocr, receipt_id):

    prediction = load_json(
        TABULAR_DIR
        / f"{receipt_id}_tabular.json"
    )

    ocr_path = (
        ROOT_DIR / prediction["ocr_source"]
    )

    ocr_data = load_json(ocr_path)

    image_path = (
        ROOT_DIR / ocr_data["image_path"]
    )

    region_index = create_region_index(
        ocr_data
    )

    receipt_dir = OUTPUT_DIR / receipt_id

    receipt_dir.mkdir(
        parents=True,
        exist_ok=True
    )

    products = (
        prediction["items"]
        + prediction.get("returns", [])
    )

    reports = []

    failures = []

    region_cache = {}

    with Image.open(image_path) as source:

        image = source.convert("RGB")

        for product in products:

            print("\n" + "=" * 65)

            print(
                f"Product: "
                f"{product['raw_description']}"
            )

            region_ids = product.get(
                "source_regions", {}
            ).get(
                "raw_description", []
            )

            region_results = []

            if not region_ids:

                failures.append({
                    "product_id": product["row_id"],
                    "transaction_type": product.get(
                        "transaction_type"
                    ),
                    "error": "Missing description regions"
                })

            for region_id in region_ids:

                try:

                    if region_id not in region_index:

                        raise ValueError(
                            f"Missing region {region_id}"
                        )

                    if region_id not in region_cache:

                        region_cache[region_id] = retry_region(
                            ocr,
                            image,
                            region_index[region_id],
                            receipt_dir
                        )

                    result = region_cache[region_id]

                    region_results.append(result)

                    display_result(result)

                except Exception as error:

                    failures.append({

                        "product_id": product["row_id"],

                        "transaction_type": product.get(
                            "transaction_type"
                        ),

                        "region_id": region_id,

                        "error": str(error)
                    })

                    print(f"FAILED: {error}")

            reports.append({

                "product_id": product["row_id"],

                "transaction_type": product.get(
                    "transaction_type"
                ),

                "original_description":
                    product["raw_description"],

                "region_results": region_results
            })

    return {

        "receipt_id": receipt_id,

        "ocr_source": prediction["ocr_source"],

        "image_path": ocr_data["image_path"],

        "total_products": len(products),

        "retried_regions": len(region_cache),

        "failures": failures,

        "requires_owner_confirmation": True,

        "products": reports
    }


# ==============================
# 10. MAIN PROGRAM
# ==============================

def main():

    ocr = initialize_ocr()

    for receipt_id in TARGET_RECEIPTS:

        try:

            report = process_receipt(
                ocr,
                receipt_id
            )

            output_path = (
                OUTPUT_DIR
                / f"{receipt_id}_description_retry.json"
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

            print("\n" + "=" * 70)

            print("DESCRIPTION RETRY SUMMARY")

            print("=" * 70)

            print(f"Receipt: {receipt_id}")

            print(
                f"Products: "
                f"{report['total_products']}"
            )

            print(
                f"Retried regions: "
                f"{report['retried_regions']}"
            )

            print(
                f"Failures: "
                f"{len(report['failures'])}"
            )

            print(f"Saved to: {output_path}")

        except Exception as error:

            print(
                f"FAILED: {receipt_id}: {error}"
            )


if __name__ == "__main__":
    main()

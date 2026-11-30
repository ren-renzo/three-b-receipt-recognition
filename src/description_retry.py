
import argparse
import json

from pathlib import Path
from PIL import Image, ImageOps, ImageFilter

from region_recovery import annotation_variants, crop_description, rectangle, rectangular_box
from receipt_io import file_digest, write_json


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
    """Legacy rectangular crop for comparison."""
    bounds = rectangle(region)
    padding = max(4, int((bounds[3] - bounds[1]) * 0.10))
    box = rectangular_box(image, bounds, padding)
    return image.crop(box), box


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
    receipt_dir,
    neighbors=(),
    line_recognizer=None,
):

    region_id = region["region_id"]

    region_dir = (
        receipt_dir / f"region_{region_id}"
    )

    region_dir.mkdir(
        parents=True,
        exist_ok=True
    )

    crop, provenance = crop_description(image, region, neighbors)
    variants = prepare_variants(crop)
    split = annotation_variants(crop) if provenance["method"] == "perspective" else None
    annotation = None
    if split:
        printed, marking, annotation = split
        if not annotation["touches_crop_corner"]:
            variants["printed_candidate"] = prepare_variants(printed)["enhanced"]
        annotation_path = region_dir / "possible_annotation.png"
        marking.save(annotation_path)
        annotation["image_path"] = annotation_path.resolve().as_posix()
        annotation["source_region_id"] = region_id
        annotation["original_region_text"] = region["text"]
        annotation["ocr_reading"] = recognize_crop(ocr, annotation_path)

    candidates = []
    for name, variant_image in variants.items():
        image_path = region_dir / f"{name}.png"
        variant_image.save(image_path)
        result = recognize_crop(ocr, image_path)
        if len(result["regions"]) > 1:
            centers = [(r["bounding_box"][1] + r["bounding_box"][3]) / 2
                       for r in result["regions"]]
            heights = [r["bounding_box"][3] - r["bounding_box"][1] for r in result["regions"]]
            result["multiple_lines"] = max(centers) - min(centers) > max(heights) * .65
        candidates.append({
            "variant": name,
            "image_path": image_path.resolve().as_posix(),
            "spatially_clean": provenance["spatially_clean"] and not result.get("multiple_lines", False),
            "annotation_split": name == "printed_candidate",
            **result,
        })
        if line_recognizer is not None and name in {"original", "enhanced", "printed_candidate"}:
            for reading in line_recognizer.predict(str(image_path), batch_size=1):
                candidates.append({
                    "variant": f"{name}_line",
                    "image_path": image_path.resolve().as_posix(),
                    "text": reading["rec_text"].strip(),
                    "confidence": float(reading["rec_score"]),
                    "regions": [],
                    "spatially_clean": provenance["spatially_clean"],
                    "annotation_split": name == "printed_candidate",
                })
    return {
        "region_id": region_id,
        "original_text": region["text"],
        "original_confidence": region["confidence"],
        "crop_box": provenance["crop_box"],
        "crop_provenance": provenance,
        "possible_annotation": annotation,
        "candidates": candidates,
        "requires_confirmation": True,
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

def process_receipt(ocr, receipt_id, layout="tabular", output_dir=OUTPUT_DIR, line_recognizer=None):

    prediction = load_json(
        (TABULAR_DIR if layout == "tabular" else ROOT_DIR / "outputs" / "thermal")
        / f"{receipt_id}_{layout}.json"
    )

    if prediction.get("receipt_id") != receipt_id:
        raise ValueError("Prediction receipt ID mismatch")
    ocr_path = (
        ROOT_DIR / prediction["ocr_source"]
    )

    ocr_data = load_json(ocr_path)

    image_path = (
        ROOT_DIR / ocr_data["image_path"]
    )

    if ocr_data.get("receipt_id") != receipt_id or ocr_data.get("image_path") != prediction.get("image_path"):
        raise ValueError("OCR source mismatch")

    return retry_products(ocr, prediction, ocr_data, ocr_path, output_dir / receipt_id,
                          line_recognizer, verbose=True)


def retry_products(ocr, prediction, ocr_data, ocr_path, receipt_dir, line_recognizer=None, verbose=False):
    image_path = ROOT_DIR / ocr_data["image_path"]
    region_index = create_region_index(ocr_data)
    products = prediction["items"] + prediction.get("returns", [])
    reports = []
    failures = []
    region_cache = {}
    with Image.open(image_path) as source:
        image = source.convert("RGB")
        for product in products:
            row_id = product["row_id"]
            transaction_type = product.get("transaction_type")
            if verbose:
                print(f"\nProduct: {product['raw_description']}")
            region_ids = product.get("source_regions", {}).get("raw_description", [])
            region_results = []
            if not region_ids:
                failures.append({"product_id": row_id, "transaction_type": transaction_type,
                                 "error": "Missing description regions"})
            for region_id in region_ids:
                try:
                    if region_id not in region_index:
                        raise ValueError(f"Missing region {region_id}")
                    if region_id not in region_cache:
                        region_cache[region_id] = retry_region(
                            ocr, image, region_index[region_id], receipt_dir, ocr_data["regions"], line_recognizer
                        )
                    result = region_cache[region_id]
                    region_results.append(result)
                    if verbose:
                        display_result(result)
                except (ValueError, OSError, RuntimeError) as error:
                    failures.append({"product_id": row_id, "transaction_type": transaction_type,
                                     "region_id": region_id, "error": str(error)})
            reports.append({"product_id": row_id, "transaction_type": transaction_type,
                            "original_description": product["raw_description"], "region_results": region_results})

    return {
        "receipt_id": prediction["receipt_id"],
        "ocr_source": prediction["ocr_source"],
        "image_path": ocr_data["image_path"],
        "ocr_sha256": file_digest(ocr_path),
        "image_sha256": file_digest(image_path),
        "total_products": len(products),
        "retried_regions": len(region_cache),
        "failures": failures,
        "requires_owner_confirmation": True,
        "products": reports,
    }


def initialize_line_recognizer():
    from paddleocr import TextRecognition

    return TextRecognition(model_name="PP-OCRv5_mobile_rec", device="cpu",
                           cpu_threads=2, enable_mkldnn=False)


# ==============================
# 10. MAIN PROGRAM
# ==============================

def main():

    parser = argparse.ArgumentParser()
    parser.add_argument("--receipt", action="append")
    parser.add_argument("--layout", choices=["tabular", "thermal"], default="tabular")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--recognize-line", action="store_true",
                        help="Retry aligned crops with the same PP-OCRv5 mobile recognition model")
    args = parser.parse_args()
    if args.layout == "thermal" and not args.receipt:
        parser.error("Specify --receipt for thermal layout")
    from ocr_engine import initialize_ocr

    output_dir = args.output_dir or OUTPUT_DIR
    ocr = initialize_ocr()
    line_recognizer = initialize_line_recognizer() if args.recognize_line else None
    failed = False
    for receipt_id in args.receipt or TARGET_RECEIPTS:

        try:

            report = process_receipt(
                ocr,
                receipt_id, args.layout, output_dir, line_recognizer
            )

            output_path = (
                output_dir
                / f"{receipt_id}_description_retry.json"
            )

            write_json(output_path, report)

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

            failed = True
            print(
                f"FAILED: {receipt_id}: {error}"
            )
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

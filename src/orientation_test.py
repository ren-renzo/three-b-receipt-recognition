
import json
from pathlib import Path
from statistics import mean

from PIL import Image

from ocr_engine import (
    initialize_ocr,
    recognize_receipt
)

from row_detector import (
    prepare_regions,
    group_rows
)


# ==============================
# 1. PATH CONFIGURATION
# ==============================

ROOT_DIR = Path(__file__).resolve().parent.parent

PROCESSED_DIR = ROOT_DIR / "dataset" / "processed"

OUTPUT_DIR = ROOT_DIR / "outputs" / "orientation"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

ROTATION_ANGLES = [90, 270]


# ==============================
# 2. ROTATE IMAGE
# ==============================

def rotate_image(image, angle):

    return image.rotate(
        angle,
        expand=True
    )


# ==============================
# 3. ANALYZE ORIENTATION
# ==============================

def analyze_orientation(data):

    regions = prepare_regions(
        data["regions"]
    )

    rows = group_rows(regions)

    confidence = (
        mean(
            region["confidence"]
            for region in data["regions"]
        ) * 100
        if data["regions"] else 0
    )

    return {
        "total_regions": data["total_regions"],

        "average_confidence": round(
            confidence, 2
        ),

        "horizontal_rows": len(rows),

        "rows": rows
    }


# ==============================
# 4. DISPLAY RESULTS
# ==============================

def display_results(angle, analysis):

    print("\n" + "=" * 70)

    print(f"ROTATION: {angle} DEGREES")

    print("=" * 70)

    print(
        f"Total regions      : "
        f"{analysis['total_regions']}"
    )

    print(
        f"Average confidence : "
        f"{analysis['average_confidence']}%"
    )

    print(
        f"Horizontal rows    : "
        f"{analysis['horizontal_rows']}"
    )

    print("\nRECOGNIZED ROWS")

    for row in analysis["rows"]:

        print(
            f"[ROW {row['row_id']:03d}] "
            f"{row['text']}"
        )


# ==============================
# 5. MAIN PROGRAM
# ==============================

def main():

    receipt_id = "receipt_007"

    image_path = (
        PROCESSED_DIR
        / "IMG_5166.HEIC.png"
    )

    with Image.open(image_path) as source:

        image = source.convert("RGB")

    ocr = initialize_ocr()

    summary = []

    for angle in ROTATION_ANGLES:

        rotated = rotate_image(
            image,
            angle
        )

        rotated_path = (
            OUTPUT_DIR
            / f"{receipt_id}_rotation_{angle}.png"
        )

        rotated.save(rotated_path)

        data = recognize_receipt(
            ocr,
            rotated_path,
            receipt_id
        )

        analysis = analyze_orientation(data)

        report = {
            "receipt_id": receipt_id,
            "rotation_angle": angle,
            "image_path": str(rotated_path),
            "analysis": analysis,
            "ocr": data
        }

        report_path = (
            OUTPUT_DIR
            / f"{receipt_id}_rotation_{angle}.json"
        )

        with open(
            report_path,
            "w",
            encoding="utf-8"
        ) as file:

            json.dump(
                report,
                file,
                indent=4,
                ensure_ascii=False
            )

        display_results(angle, analysis)

        summary.append({
            "angle": angle,

            "total_regions":
                analysis["total_regions"],

            "average_confidence":
                analysis["average_confidence"],

            "horizontal_rows":
                analysis["horizontal_rows"]
        })

    print("\n" + "=" * 70)
    print("ORIENTATION TEST SUMMARY")
    print("=" * 70)

    for result in summary:

        print(
            f"{result['angle']} degrees | "
            f"Regions: {result['total_regions']} | "
            f"Confidence: "
            f"{result['average_confidence']}% | "
            f"Rows: {result['horizontal_rows']}"
        )


if __name__ == "__main__":
    main()

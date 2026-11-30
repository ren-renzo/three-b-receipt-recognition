
import json
import math
from pathlib import Path
from statistics import median, mean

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

OCR_DIR = ROOT_DIR / "outputs" / "ocr_corrected"

OUTPUT_DIR = ROOT_DIR / "outputs" / "deskew"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

MIN_CONFIDENCE = 0.85
MIN_ASPECT_RATIO = 2.5

MIN_SKEW_ANGLE = 0.30
MAX_SKEW_ANGLE = 15.0

MIN_REGIONS = 5


# ==============================
# 2. LOAD JSON
# ==============================

def load_json(path):

    with open(path, "r", encoding="utf-8-sig") as file:
        return json.load(file)


# ==============================
# 3. CALCULATE EDGE ANGLE
# ==============================

def calculate_angle(point_a, point_b):

    dx = point_b[0] - point_a[0]
    dy = point_b[1] - point_a[1]

    angle = math.degrees(
        math.atan2(dy, dx)
    )

    # Normalize to -90 to +90 degrees.
    angle = (angle + 90) % 180 - 90

    return angle


# ==============================
# 4. ESTIMATE REGION ANGLE
# ==============================

def get_region_angle(region):

    if region["confidence"] < MIN_CONFIDENCE:
        return None

    if not region["text"].strip():
        return None

    polygon = region.get("polygon")

    if not polygon or len(polygon) != 4:
        return None

    p1, p2, p3, p4 = polygon

    top_width = math.dist(p1, p2)
    bottom_width = math.dist(p4, p3)

    left_height = math.dist(p1, p4)
    right_height = math.dist(p2, p3)

    width = (top_width + bottom_width) / 2
    height = (left_height + right_height) / 2

    if height <= 0:
        return None

    if width / height < MIN_ASPECT_RATIO:
        return None

    top_angle = calculate_angle(p1, p2)

    bottom_angle = calculate_angle(p4, p3)

    # Reject inconsistent polygon edges.
    if abs(top_angle - bottom_angle) > 3:
        return None

    angle = (top_angle + bottom_angle) / 2

    if abs(angle) > MAX_SKEW_ANGLE:
        return None

    return angle


# ==============================
# 5. ESTIMATE DOCUMENT SKEW
# ==============================

def estimate_skew(regions):

    candidates = []

    for region in regions:

        angle = get_region_angle(region)

        if angle is not None:

            candidates.append({
                "region_id": region["region_id"],
                "text": region["text"],
                "angle": angle
            })

    if len(candidates) < MIN_REGIONS:

        return {
            "estimated_angle": None,
            "candidate_count": len(candidates),
            "status": "insufficient_regions",
            "candidates": candidates
        }

    angles = [
        candidate["angle"]
        for candidate in candidates
    ]

    estimated_angle = median(angles)

    deviations = [
        abs(angle - estimated_angle)
        for angle in angles
    ]

    dispersion = median(deviations)

    status = "estimated"

    if dispersion > 2.0:
        status = "inconsistent_angles"

    elif abs(estimated_angle) < MIN_SKEW_ANGLE:
        status = "already_aligned"

    return {
        "estimated_angle": round(
            estimated_angle, 4
        ),

        "angle_dispersion": round(
            dispersion, 4
        ),

        "candidate_count": len(candidates),

        "status": status,

        "candidates": candidates
    }


# ==============================
# 6. DESKEW IMAGE
# ==============================

def deskew_image(image, angle):

    return image.rotate(
        angle,
        resample=Image.Resampling.BICUBIC,
        expand=True,
        fillcolor=(255, 255, 255)
    )


# ==============================
# 7. ANALYZE OCR RESULTS
# ==============================

def analyze_ocr(data):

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
        "total_regions": len(data["regions"]),
        "average_confidence": round(
            confidence, 2
        ),
        "horizontal_rows": len(rows),
        "rows": rows
    }


# ==============================
# 8. DISPLAY ROWS
# ==============================

def display_rows(title, analysis):

    print("\n" + "=" * 70)
    print(title)
    print("=" * 70)

    print(
        f"Regions: {analysis['total_regions']}"
    )

    print(
        f"Confidence: "
        f"{analysis['average_confidence']}%"
    )

    print(
        f"Horizontal rows: "
        f"{analysis['horizontal_rows']}"
    )

    print("\nRECOGNIZED ROWS")

    for row in analysis["rows"]:

        print(
            f"[ROW {row['row_id']:03d}] "
            f"{row['text']}"
        )


# ==============================
# 9. SAVE REPORT
# ==============================

def save_report(receipt_id, report):

    path = (
        OUTPUT_DIR
        / f"{receipt_id}_deskew_report.json"
    )

    with open(path, "w", encoding="utf-8") as file:

        json.dump(
            report,
            file,
            indent=4,
            ensure_ascii=False
        )

    print(f"\nReport saved to: {path}")


# ==============================
# 10. MAIN PROGRAM
# ==============================

def main():

    receipt_id = "receipt_003"

    original_ocr = load_json(
        OCR_DIR / f"{receipt_id}_ocr.json"
    )

    image_path = (
        ROOT_DIR / original_ocr["image_path"]
    )

    estimate = estimate_skew(
        original_ocr["regions"]
    )

    before = analyze_ocr(original_ocr)

    report = {
        "receipt_id": receipt_id,
        "skew_estimation": estimate,
        "before": before,
        "after": None
    }

    print("=" * 70)
    print("DOCUMENT SKEW ESTIMATION")
    print("=" * 70)

    print(f"Receipt: {receipt_id}")

    print(
        f"Candidate regions: "
        f"{estimate['candidate_count']}"
    )

    print(
        f"Estimated angle: "
        f"{estimate['estimated_angle']}"
    )

    print(
        f"Angle dispersion: "
        f"{estimate.get('angle_dispersion')}"
    )

    print(f"Status: {estimate['status']}")

    if estimate["status"] != "estimated":

        print(
            "No reliable deskew correction "
            "will be applied."
        )

        save_report(receipt_id, report)

        return

    angle = estimate["estimated_angle"]

    with Image.open(image_path) as source:

        image = source.convert("RGB")

        corrected = deskew_image(
            image,
            angle
        )

    corrected_path = (
        OUTPUT_DIR
        / f"{receipt_id}_deskewed.png"
    )

    corrected.save(corrected_path)

    print(
        f"\nApplied deskew rotation: "
        f"{angle} degrees"
    )

    ocr = initialize_ocr()

    corrected_ocr = recognize_receipt(
        ocr,
        corrected_path,
        receipt_id
    )

    corrected_ocr["image_path"] = (
        corrected_path.relative_to(ROOT_DIR)
        .as_posix()
    )

    corrected_ocr["deskew_angle"] = angle

    ocr_path = (
        OUTPUT_DIR
        / f"{receipt_id}_deskewed_ocr.json"
    )

    with open(ocr_path, "w", encoding="utf-8") as file:

        json.dump(
            corrected_ocr,
            file,
            indent=4,
            ensure_ascii=False
        )

    after = analyze_ocr(corrected_ocr)

    report["after"] = after

    report["corrected_image"] = (
        corrected_ocr["image_path"]
    )

    display_rows("BEFORE DESKEWING", before)

    display_rows("AFTER DESKEWING", after)

    save_report(receipt_id, report)


if __name__ == "__main__":
    main()

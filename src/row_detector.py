
import json
from pathlib import Path
from statistics import median


# ==============================
# 1. PATH CONFIGURATION
# ==============================

ROOT_DIR = Path(__file__).resolve().parent.parent

OCR_DIR = ROOT_DIR / "outputs" / "ocr"
OUTPUT_DIR = ROOT_DIR / "outputs" / "rows"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

MIN_CONFIDENCE = 0.50


# ==============================
# 2. LOAD OCR RESULTS
# ==============================

def load_ocr_results(receipt_id):

    path = OCR_DIR / f"{receipt_id}_ocr.json"

    with open(path, "r", encoding="utf-8") as file:
        return json.load(file)


# ==============================
# 3. PREPARE TEXT REGIONS
# ==============================

def prepare_regions(regions):

    prepared = []

    for region in regions:

        text = region["text"].strip()

        if not text:
            continue

        if region["confidence"] < MIN_CONFIDENCE:
            continue

        x_min, y_min, x_max, y_max = (
            region["bounding_box"]
        )

        prepared.append({
            **region,
            "text": text,
            "x_center": (x_min + x_max) / 2,
            "y_center": (y_min + y_max) / 2,
            "width": x_max - x_min,
            "height": y_max - y_min
        })

    return prepared


# ==============================
# 4. GROUP HORIZONTAL ROWS
# ==============================

def group_rows(regions):

    if not regions:
        return []

    typical_height = median(
        region["height"] for region in regions
    )

    y_tolerance = typical_height * 0.65

    sorted_regions = sorted(
        regions,
        key=lambda region: region["y_center"]
    )

    rows = []

    for region in sorted_regions:

        candidates = [
            row for row in rows
            if abs(
                region["y_center"] - row["y_center"]
            ) <= y_tolerance
        ]

        if candidates:

            closest_row = min(
                candidates,
                key=lambda row: abs(
                    region["y_center"] - row["y_center"]
                )
            )

            closest_row["regions"].append(region)

            closest_row["y_center"] = median(
                item["y_center"]
                for item in closest_row["regions"]
            )

        else:

            rows.append({
                "y_center": region["y_center"],
                "regions": [region]
            })

    rows.sort(key=lambda row: row["y_center"])

    for row_id, row in enumerate(rows, start=1):

        row["row_id"] = row_id

        row["regions"].sort(
            key=lambda region: region["x_center"]
        )

        row["text"] = " | ".join(
            region["text"]
            for region in row["regions"]
        )

    return rows


# ==============================
# 5. SAVE GROUPED ROWS
# ==============================

def save_rows(receipt_id, rows, raw_count, kept_count):

    output = {
        "receipt_id": receipt_id,
        "original_regions": raw_count,
        "retained_regions": kept_count,
        "excluded_regions": raw_count - kept_count,
        "total_rows": len(rows),
        "rows": rows
    }

    output_path = (
        OUTPUT_DIR / f"{receipt_id}_rows.json"
    )

    with open(output_path, "w", encoding="utf-8") as file:

        json.dump(
            output,
            file,
            indent=4,
            ensure_ascii=False
        )

    print(f"\nSaved to: {output_path}")


# ==============================
# 6. DISPLAY RESULTS
# ==============================

def display_rows(rows):

    print("\n" + "=" * 70)
    print("DETECTED HORIZONTAL ROWS")
    print("=" * 70)

    for row in rows:

        print(
            f"[ROW {row['row_id']:03d}] "
            f"{row['text']}"
        )

    print("\n" + "=" * 70)
    print(f"Total detected rows: {len(rows)}")
    print("=" * 70)


# ==============================
# 7. MAIN PROGRAM
# ==============================

def main():

    receipt_id = "receipt_001"

    data = load_ocr_results(receipt_id)

    regions = prepare_regions(data["regions"])

    rows = group_rows(regions)

    save_rows(
        receipt_id,
        rows,
        len(data["regions"]),
        len(regions)
    )

    display_rows(rows)


if __name__ == "__main__":
    main()

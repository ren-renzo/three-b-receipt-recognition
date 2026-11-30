
import json
from pathlib import Path
from statistics import mean, median

from row_detector import prepare_regions, group_rows
from column_detector import find_header_row


# ==============================
# 1. PATH CONFIGURATION
# ==============================

ROOT_DIR = Path(__file__).resolve().parent.parent

OCR_DIR = ROOT_DIR / "outputs" / "ocr_corrected"
SPLITS_DIR = ROOT_DIR / "dataset" / "splits"
OUTPUT_DIR = ROOT_DIR / "outputs" / "layouts_corrected"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


# ==============================
# 2. LOAD JSON
# ==============================

def load_json(path):

    with open(path, "r", encoding="utf-8-sig") as file:

        return json.load(file)


# ==============================
# 3. ANALYZE OCR REGIONS
# ==============================

def analyze_regions(regions):

    nonempty = [
        region
        for region in regions
        if region["text"].strip()
    ]

    low_confidence = [
        region
        for region in nonempty
        if region["confidence"] < 0.85
    ]

    heights = [
        region["bounding_box"][3]
        - region["bounding_box"][1]
        for region in nonempty
    ]

    return {
        "total_regions": len(regions),

        "empty_regions": (
            len(regions) - len(nonempty)
        ),

        "low_confidence_regions": len(
            low_confidence
        ),

        "average_confidence": (
            round(
                mean(
                    region["confidence"]
                    for region in regions
                ) * 100,
                2
            )
            if regions else 0
        ),

        "median_text_height": (
            median(heights) if heights else 0
        ),

        "low_confidence_texts": [
            {
                "region_id": region["region_id"],
                "text": region["text"],
                "confidence": region["confidence"]
            }
            for region in low_confidence
        ]
    }


# ==============================
# 4. ANALYZE TABLE STRUCTURE
# ==============================

def analyze_table(rows):

    try:

        header_row, headers = find_header_row(
            rows
        )

        return {
            "header_detected": True,
            "header_row_id": header_row["row_id"],
            "detected_headers": list(
                headers.keys()
            ),
            "header_count": len(headers),
            "error": None
        }

    except ValueError as error:

        return {
            "header_detected": False,
            "header_row_id": None,
            "detected_headers": [],
            "header_count": 0,
            "error": str(error)
        }


# ==============================
# 5. ANALYZE DOCUMENT
# ==============================

def analyze_document(receipt_id):

    data = load_json(
        OCR_DIR / f"{receipt_id}_ocr.json"
    )

    raw_regions = data["regions"]

    statistics = analyze_regions(
        raw_regions
    )

    regions = prepare_regions(
        raw_regions
    )

    rows = group_rows(regions)

    table = analyze_table(rows)

    return {
        "receipt_id": receipt_id,
        "filename": data["filename"],
        "statistics": statistics,
        "table_analysis": table,
        "total_horizontal_rows": len(rows),
        "rows": rows
    }


# ==============================
# 6. SAVE INDIVIDUAL REPORT
# ==============================

def save_report(report):

    receipt_id = report["receipt_id"]

    path = (
        OUTPUT_DIR
        / f"{receipt_id}_layout.json"
    )

    with open(path, "w", encoding="utf-8") as file:

        json.dump(
            report,
            file,
            indent=4,
            ensure_ascii=False
        )


# ==============================
# 7. DISPLAY DOCUMENT ANALYSIS
# ==============================

def display_report(report):

    statistics = report["statistics"]

    table = report["table_analysis"]

    print("\n" + "=" * 70)

    print(
        f"RECEIPT: {report['receipt_id']}"
    )

    print("=" * 70)

    print(
        f"Image              : "
        f"{report['filename']}"
    )

    print(
        f"Total regions      : "
        f"{statistics['total_regions']}"
    )

    print(
        f"Average confidence : "
        f"{statistics['average_confidence']}%"
    )

    print(
        f"Empty regions      : "
        f"{statistics['empty_regions']}"
    )

    print(
        f"Low confidence     : "
        f"{statistics['low_confidence_regions']}"
    )

    print(
        f"Horizontal rows    : "
        f"{report['total_horizontal_rows']}"
    )

    print(
        f"Table header found : "
        f"{table['header_detected']}"
    )

    print(
        f"Detected headers   : "
        f"{table['detected_headers']}"
    )

    print("\nRECOGNIZED ROWS")
    print("-" * 70)

    for row in report["rows"]:

        print(
            f"[ROW {row['row_id']:03d}] "
            f"{row['text']}"
        )


# ==============================
# 8. MAIN PROGRAM
# ==============================

def main():

    split = load_json(
        SPLITS_DIR / "development.json"
    )

    reports = []

    failures = []

    for receipt_id in split["receipt_ids"]:

        try:

            report = analyze_document(
                receipt_id
            )

            save_report(report)

            display_report(report)

            reports.append(report)

        except Exception as error:

            print(
                f"\nFAILED: {receipt_id}: {error}"
            )

            failures.append({
                "receipt_id": receipt_id,
                "error": str(error)
            })

    print("\n" + "=" * 70)
    print("LAYOUT ANALYSIS SUMMARY")
    print("=" * 70)

    for report in reports:

        receipt_id = report["receipt_id"]

        found = report[
            "table_analysis"
        ]["header_detected"]

        header_status = (
            "DETECTED"
            if found
            else "NOT DETECTED"
        )

        print(
            f"{receipt_id:15} | "
            f"{report['total_horizontal_rows']:3} rows | "
            f"Header: {header_status}"
        )

    summary = {
        "analyzed_receipts": len(reports),
        "failed_receipts": len(failures),

        "results": [
            {
                "receipt_id": report["receipt_id"],
                "statistics": report["statistics"],
                "table_analysis": report["table_analysis"],
                "total_horizontal_rows":
                    report["total_horizontal_rows"]
            }
            for report in reports
        ],

        "failures": failures
    }

    with open(
        OUTPUT_DIR / "layout_summary.json",
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            summary,
            file,
            indent=4,
            ensure_ascii=False
        )


if __name__ == "__main__":
    main()

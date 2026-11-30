
import json
import time
from pathlib import Path

from ocr_engine import (
    initialize_ocr,
    recognize_receipt,
    save_results
)


# ==============================
# 1. PATH CONFIGURATION
# ==============================

ROOT_DIR = Path(__file__).resolve().parent.parent

ANNOTATIONS_DIR = ROOT_DIR / "dataset" / "annotations"
PROCESSED_DIR = ROOT_DIR / "dataset" / "processed"
SPLITS_DIR = ROOT_DIR / "dataset" / "splits"
OCR_DIR = ROOT_DIR / "outputs" / "ocr"

SKIP_EXISTING = True


# ==============================
# 2. LOAD JSON
# ==============================

def load_json(path):

    with open(path, "r", encoding="utf-8-sig") as file:
        return json.load(file)


# ==============================
# 3. LOAD DEVELOPMENT RECEIPTS
# ==============================

def load_development_receipts():

    split = load_json(
        SPLITS_DIR / "development.json"
    )

    return split["receipt_ids"]


# ==============================
# 4. CHECK EXISTING OCR
# ==============================

def has_valid_output(receipt_id, filename):

    path = OCR_DIR / f"{receipt_id}_ocr.json"

    if not path.is_file():
        return False

    try:

        data = load_json(path)

        return (
            data.get("receipt_id") == receipt_id
            and data.get("filename") == filename
            and bool(data.get("regions"))
        )

    except (OSError, ValueError):

        return False


# ==============================
# 5. PROCESS DATASET
# ==============================

def process_dataset():

    receipt_ids = load_development_receipts()

    print("=" * 70)
    print("3B RECEIPT ENGINE - BATCH OCR")
    print("=" * 70)

    print(f"Development receipts: {len(receipt_ids)}")

    ocr = None

    report = []

    start_time = time.perf_counter()

    for index, receipt_id in enumerate(
        receipt_ids,
        start=1
    ):

        print("\n" + "-" * 70)

        print(
            f"[{index}/{len(receipt_ids)}] "
            f"{receipt_id}"
        )

        try:

            annotation = load_json(
                ANNOTATIONS_DIR / f"{receipt_id}.json"
            )

            if annotation.get("receipt_id") != receipt_id:
                raise ValueError("Annotation ID mismatch")

            filename = annotation["filename"]

            image_path = PROCESSED_DIR / filename

            if not image_path.is_file():
                raise FileNotFoundError(image_path)

            if (
                SKIP_EXISTING
                and has_valid_output(receipt_id, filename)
            ):

                print("SKIPPED: OCR output already exists.")

                report.append({
                    "receipt_id": receipt_id,
                    "status": "skipped"
                })

                continue

            # Initialize model only once.
            if ocr is None:
                ocr = initialize_ocr()

            data = recognize_receipt(
                ocr,
                image_path,
                receipt_id
            )

            save_results(data)

            print(
                f"Regions: {data['total_regions']}"
            )

            print(
                f"Processing time: "
                f"{data['processing_time_seconds']}s"
            )

            report.append({
                "receipt_id": receipt_id,
                "status": "success",
                "total_regions": data["total_regions"],
                "processing_time_seconds":
                    data["processing_time_seconds"]
            })

        except Exception as error:

            print(f"FAILED: {error}")

            report.append({
                "receipt_id": receipt_id,
                "status": "failed",
                "error": str(error)
            })

    elapsed = time.perf_counter() - start_time

    return report, elapsed


# ==============================
# 6. SAVE BATCH REPORT
# ==============================

def save_report(report, elapsed):

    output = {
        "split": "development",

        "total_receipts": len(report),

        "successful": sum(
            item["status"] == "success"
            for item in report
        ),

        "skipped": sum(
            item["status"] == "skipped"
            for item in report
        ),

        "failed": sum(
            item["status"] == "failed"
            for item in report
        ),

        "total_processing_time_seconds":
            round(elapsed, 2),

        "results": report
    }

    OCR_DIR.mkdir(parents=True, exist_ok=True)

    path = OCR_DIR / "batch_report.json"

    with open(path, "w", encoding="utf-8") as file:

        json.dump(
            output,
            file,
            indent=4,
            ensure_ascii=False
        )

    return output


# ==============================
# 7. MAIN PROGRAM
# ==============================

def main():

    report, elapsed = process_dataset()

    summary = save_report(report, elapsed)

    print("\n" + "=" * 70)
    print("BATCH OCR SUMMARY")
    print("=" * 70)

    print(
        f"Total receipts : "
        f"{summary['total_receipts']}"
    )

    print(
        f"Successful     : "
        f"{summary['successful']}"
    )

    print(
        f"Skipped        : "
        f"{summary['skipped']}"
    )

    print(
        f"Failed         : "
        f"{summary['failed']}"
    )

    print(
        f"Total time     : "
        f"{summary['total_processing_time_seconds']}s"
    )


if __name__ == "__main__":
    main()

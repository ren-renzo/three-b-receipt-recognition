
import json
from pathlib import Path

from PIL import Image, ImageChops

from ocr_engine import (
    initialize_ocr,
    recognize_receipt
)


# ==============================
# 1. PATH CONFIGURATION
# ==============================

ROOT_DIR = Path(__file__).resolve().parent.parent

PROCESSED_DIR = ROOT_DIR / "dataset" / "processed"

CORRECTED_DIR = ROOT_DIR / "outputs" / "corrected"

BASELINE_DIR = ROOT_DIR / "outputs" / "ocr"

OUTPUT_DIR = ROOT_DIR / "outputs" / "ocr_corrected"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


# ==============================
# 2. LOAD AND SAVE JSON
# ==============================

def load_json(path):

    with open(path, "r", encoding="utf-8-sig") as file:
        return json.load(file)


def save_json(data, path):

    with open(path, "w", encoding="utf-8") as file:

        json.dump(
            data,
            file,
            indent=4,
            ensure_ascii=False
        )


# ==============================
# 3. VERIFY IDENTICAL IMAGES
# ==============================

def images_are_identical(first_path, second_path):

    with Image.open(first_path) as first:
        with Image.open(second_path) as second:

            if first.size != second.size:
                return False

            difference = ImageChops.difference(
                first.convert("RGB"),
                second.convert("RGB")
            )

            return difference.getbbox() is None


# ==============================
# 4. PROCESS CORRECTED DOCUMENTS
# ==============================

def main():

    preprocessing = load_json(
        CORRECTED_DIR / "preprocessing_report.json"
    )

    ocr = None

    reports = []

    print("=" * 70)
    print("CORRECTED OCR PROCESSING")
    print("=" * 70)

    for entry in preprocessing["results"]:

        receipt_id = entry["receipt_id"]

        print("\n" + "-" * 60)
        print(f"Receipt: {receipt_id}")

        try:

            if entry["status"] == "failed":
                raise ValueError("Preprocessing failed.")

            original_path = (
                PROCESSED_DIR
                / entry["original_filename"]
            )

            corrected_path = (
                CORRECTED_DIR
                / entry["corrected_filename"]
            )

            baseline_path = (
                BASELINE_DIR
                / f"{receipt_id}_ocr.json"
            )

            data = None

            if (
                entry["applied_rotation"] == 0
                and baseline_path.is_file()
                and images_are_identical(
                    original_path,
                    corrected_path
                )
            ):

                baseline = load_json(baseline_path)

                if (
                    baseline.get("receipt_id") == receipt_id
                    and baseline.get("filename")
                    == entry["original_filename"]
                    and baseline.get("regions")
                ):

                    data = baseline

            if data is not None:

                processing_mode = "reused"

                print("Reusing baseline OCR results.")

            else:

                processing_mode = "reprocessed"

                if ocr is None:
                    ocr = initialize_ocr()

                data = recognize_receipt(
                    ocr,
                    corrected_path,
                    receipt_id
                )

            # Preserve image provenance.
            data["original_filename"] = (
                entry["original_filename"]
            )

            data["filename"] = (
                entry["corrected_filename"]
            )

            data["image_path"] = (
                corrected_path.relative_to(ROOT_DIR)
                .as_posix()
            )

            data["applied_rotation"] = (
                entry["applied_rotation"]
            )

            data["orientation_confidence"] = (
                entry["orientation_confidence"]
            )

            data["orientation_requires_review"] = (
                entry["requires_review"]
            )

            data["processing_mode"] = processing_mode

            output_path = (
                OUTPUT_DIR
                / f"{receipt_id}_ocr.json"
            )

            save_json(data, output_path)

            reports.append({
                "receipt_id": receipt_id,
                "status": processing_mode,
                "total_regions": data["total_regions"],
                "requires_review": entry["requires_review"]
            })

            print(f"Mode: {processing_mode}")
            print(f"Regions: {data['total_regions']}")
            print(
                f"Orientation review: "
                f"{entry['requires_review']}"
            )

            print(f"Saved: {output_path}")

        except Exception as error:

            reports.append({
                "receipt_id": receipt_id,
                "status": "failed",
                "error": str(error)
            })

            print(f"FAILED: {error}")

    # ==============================
    # 5. SAVE PROCESSING REPORT
    # ==============================

    summary = {
        "total_documents": len(reports),

        "reused": sum(
            item["status"] == "reused"
            for item in reports
        ),

        "reprocessed": sum(
            item["status"] == "reprocessed"
            for item in reports
        ),

        "failed": sum(
            item["status"] == "failed"
            for item in reports
        ),

        "results": reports
    }

    save_json(
        summary,
        OUTPUT_DIR / "processing_report.json"
    )

    print("\n" + "=" * 70)
    print("CORRECTED OCR SUMMARY")
    print("=" * 70)

    print(f"Total documents : {summary['total_documents']}")
    print(f"Reused          : {summary['reused']}")
    print(f"Reprocessed     : {summary['reprocessed']}")
    print(f"Failed          : {summary['failed']}")


if __name__ == "__main__":
    main()

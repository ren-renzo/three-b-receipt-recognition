
import json
from pathlib import Path
from PIL import Image


# ==============================
# 1. PATH CONFIGURATION
# ==============================

ROOT_DIR = Path(__file__).resolve().parent.parent

PROCESSED_DIR = ROOT_DIR / "dataset" / "processed"

ORIENTATION_DIR = ROOT_DIR / "outputs" / "orientation"

OUTPUT_DIR = ROOT_DIR / "outputs" / "corrected"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

MIN_ORIENTATION_CONFIDENCE = 0.80

VALID_ANGLES = {0, 90, 180, 270}


# ==============================
# 2. LOAD JSON
# ==============================

def load_json(path):

    with open(path, "r", encoding="utf-8-sig") as file:
        return json.load(file)


# ==============================
# 3. DETERMINE CORRECTION
# ==============================

def determine_rotation(prediction):

    if prediction.get("status") != "success":

        return 0, "needs_review"

    angle = prediction.get("predicted_angle")

    confidence = prediction.get("confidence", 0)

    if angle not in VALID_ANGLES:

        return 0, "needs_review"

    if confidence < MIN_ORIENTATION_CONFIDENCE:

        return 0, "needs_review"

    if angle == 0:

        return 0, "unchanged"

    return angle, "rotated"


# ==============================
# 4. CORRECT IMAGE
# ==============================

def correct_image(image, angle):

    if angle == 0:

        return image.copy()

    return image.rotate(
        angle,
        expand=True
    )


# ==============================
# 5. PROCESS DOCUMENT
# ==============================

def process_document(prediction):

    receipt_id = prediction["receipt_id"]

    filename = prediction["filename"]

    source_path = PROCESSED_DIR / filename

    if not source_path.is_file():

        raise FileNotFoundError(source_path)

    rotation, status = determine_rotation(
        prediction
    )

    with Image.open(source_path) as source:

        image = source.convert("RGB")

        original_size = image.size

        corrected = correct_image(
            image,
            rotation
        )

        corrected_size = corrected.size

        output_filename = (
            f"{receipt_id}_corrected.png"
        )

        output_path = OUTPUT_DIR / output_filename

        corrected.save(output_path)

    return {
        "receipt_id": receipt_id,

        "original_filename": filename,

        "corrected_filename": output_filename,

        "predicted_angle": prediction.get(
            "predicted_angle"
        ),

        "orientation_confidence": prediction.get(
            "confidence"
        ),

        "applied_rotation": rotation,

        "original_size": list(original_size),

        "corrected_size": list(corrected_size),

        "status": status,

        "requires_review": status == "needs_review"
    }


# ==============================
# 6. DISPLAY RESULT
# ==============================

def display_result(result):

    print("\n" + "-" * 60)

    print(f"Receipt          : {result['receipt_id']}")

    print(
        f"Predicted angle  : "
        f"{result['predicted_angle']}"
    )

    print(
        f"Applied rotation : "
        f"{result['applied_rotation']}"
    )

    print(
        f"Original size    : "
        f"{result['original_size']}"
    )

    print(
        f"Corrected size   : "
        f"{result['corrected_size']}"
    )

    print(f"Status           : {result['status']}")


# ==============================
# 7. MAIN PROGRAM
# ==============================

def main():

    predictions = load_json(
        ORIENTATION_DIR
        / "orientation_predictions.json"
    )

    reports = []

    print("=" * 70)
    print("AUTOMATIC IMAGE PREPROCESSING")
    print("=" * 70)

    for prediction in predictions:

        try:

            result = process_document(
                prediction
            )

            reports.append(result)

            display_result(result)

        except Exception as error:

            reports.append({
                "receipt_id": prediction["receipt_id"],
                "status": "failed",
                "error": str(error)
            })

            print(
                f"FAILED: "
                f"{prediction['receipt_id']}: "
                f"{error}"
            )

    report = {
        "total_documents": len(reports),

        "rotated": sum(
            item["status"] == "rotated"
            for item in reports
        ),

        "unchanged": sum(
            item["status"] == "unchanged"
            for item in reports
        ),

        "needs_review": sum(
            item["status"] == "needs_review"
            for item in reports
        ),

        "failed": sum(
            item["status"] == "failed"
            for item in reports
        ),

        "results": reports
    }

    report_path = (
        OUTPUT_DIR / "preprocessing_report.json"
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

    print("\n" + "=" * 70)
    print("PREPROCESSING SUMMARY")
    print("=" * 70)

    print(f"Total documents : {report['total_documents']}")
    print(f"Rotated         : {report['rotated']}")
    print(f"Unchanged       : {report['unchanged']}")
    print(f"Needs review    : {report['needs_review']}")
    print(f"Failed          : {report['failed']}")

    print(f"\nReport saved to: {report_path}")


if __name__ == "__main__":
    main()

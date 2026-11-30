
import json
from pathlib import Path

from paddleocr import DocImgOrientationClassification


# ==============================
# 1. PATH CONFIGURATION
# ==============================

ROOT_DIR = Path(__file__).resolve().parent.parent

PROCESSED_DIR = ROOT_DIR / "dataset" / "processed"
ANNOTATIONS_DIR = ROOT_DIR / "dataset" / "annotations"
SPLITS_DIR = ROOT_DIR / "dataset" / "splits"

OUTPUT_DIR = ROOT_DIR / "outputs" / "orientation"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


# ==============================
# 2. INITIALIZE CLASSIFIER
# ==============================

def initialize_classifier():

    print("Initializing orientation classifier...")

    model = DocImgOrientationClassification(
        model_name="PP-LCNet_x1_0_doc_ori",
        device="cpu",
        cpu_threads=2,
        enable_mkldnn=False
    )

    print("Orientation classifier initialized.")

    return model


# ==============================
# 3. LOAD JSON
# ==============================

def load_json(path):

    with open(path, "r", encoding="utf-8-sig") as file:

        return json.load(file)


# ==============================
# 4. PREDICT ORIENTATION
# ==============================

def predict_orientation(model, image_path):

    results = model.predict(
        input=str(image_path),
        batch_size=1
    )

    for result in results:

        label = result["label_names"][0]

        confidence = float(
            result["scores"][0]
        )

        angle = int(
            str(label).replace("°", "")
        )

        return {
            "predicted_angle": angle,
            "confidence": round(confidence, 6)
        }

    raise ValueError(
        "No orientation prediction returned."
    )


# ==============================
# 5. CLASSIFY DEVELOPMENT DATASET
# ==============================

def main():

    split = load_json(
        SPLITS_DIR / "development.json"
    )

    model = initialize_classifier()

    reports = []

    print("\n" + "=" * 70)
    print("DOCUMENT ORIENTATION CLASSIFICATION")
    print("=" * 70)

    for receipt_id in split["receipt_ids"]:

        try:

            annotation = load_json(
                ANNOTATIONS_DIR
                / f"{receipt_id}.json"
            )

            filename = annotation["filename"]

            image_path = (
                PROCESSED_DIR / filename
            )

            if not image_path.is_file():

                raise FileNotFoundError(
                    image_path
                )

            prediction = predict_orientation(
                model,
                image_path
            )

            angle = prediction["predicted_angle"]

            confidence = prediction["confidence"]

            reports.append({
                "receipt_id": receipt_id,
                "filename": filename,
                **prediction,
                "status": "success"
            })

            print(f"\nReceipt    : {receipt_id}")
            print(f"Image      : {filename}")
            print(f"Angle      : {angle} degrees")

            print(
                f"Confidence : "
                f"{confidence * 100:.2f}%"
            )

        except Exception as error:

            reports.append({
                "receipt_id": receipt_id,
                "status": "failed",
                "error": str(error)
            })

            print(f"\nFAILED: {receipt_id}: {error}")

    output_path = (
        OUTPUT_DIR
        / "orientation_predictions.json"
    )

    with open(
        output_path,
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            reports,
            file,
            indent=4,
            ensure_ascii=False
        )

    print("\n" + "=" * 70)
    print("ORIENTATION SUMMARY")
    print("=" * 70)

    for report in reports:

        if report["status"] == "success":

            print(
                f"{report['receipt_id']:15} | "
                f"{report['predicted_angle']:3} degrees | "
                f"{report['confidence'] * 100:.2f}%"
            )

        else:

            print(
                f"{report['receipt_id']:15} | FAILED"
            )

    print(f"\nSaved to: {output_path}")


if __name__ == "__main__":
    main()

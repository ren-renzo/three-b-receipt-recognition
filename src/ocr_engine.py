
import json
import time
from pathlib import Path


# ==============================
# 1. PATH CONFIGURATION
# ==============================

ROOT_DIR = Path(__file__).resolve().parent.parent

PROCESSED_DIR = ROOT_DIR / "dataset" / "processed"
OUTPUT_DIR = ROOT_DIR / "outputs" / "ocr"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


# ==============================
# 2. INITIALIZE OCR ENGINE
# ==============================

def initialize_ocr():
    from paddleocr import PaddleOCR

    print("Initializing PaddleOCR...", flush=True)

    ocr = PaddleOCR(
        text_detection_model_name="PP-OCRv5_mobile_det",
        text_recognition_model_name="PP-OCRv5_mobile_rec",

        # CPU configuration
        device="cpu",
        cpu_threads=2,
        enable_mkldnn=False,

        # Document preprocessing
        use_doc_orientation_classify=False,
        use_doc_unwarping=False,
        use_textline_orientation=False,

        # Memory and recognition settings
        text_recognition_batch_size=1,
        text_det_limit_side_len=1600,
        text_det_limit_type="max",
        text_rec_score_thresh=0.0
    )

    print("PaddleOCR initialized successfully.")

    return ocr


# ==============================
# 3. RECOGNIZE RECEIPT TEXT
# ==============================

def recognize_receipt(ocr, image_path, receipt_id, visualization_dir=OUTPUT_DIR):

    if not image_path.is_file():
        raise FileNotFoundError(image_path)

    print(f"\nProcessing: {image_path.name}", flush=True)

    start_time = time.perf_counter()

    results = ocr.predict(input=str(image_path))

    processing_time = time.perf_counter() - start_time

    text_regions = []

    for result in results:

        texts = result["rec_texts"]
        scores = result["rec_scores"]
        polygons = result["rec_polys"]
        boxes = result["rec_boxes"]

        for index, (text, score, polygon, box) in enumerate(
            zip(texts, scores, polygons, boxes, strict=True),
            start=len(text_regions) + 1
        ):

            region = {
                "region_id": index,
                "text": text,
                "confidence": round(float(score), 6),
                "polygon": polygon.tolist(),
                "bounding_box": box.tolist()
            }

            text_regions.append(region)

        # Generate OCR visualization
        if visualization_dir is not None:
            result.save_to_img(str(visualization_dir))

    output = {
        "receipt_id": receipt_id,
        "filename": image_path.name,
        "model": "PP-OCRv5 Mobile",
        "device": "cpu",
        "processing_time_seconds": round(processing_time, 2),
        "total_regions": len(text_regions),
        "regions": text_regions
    }

    return output


# ==============================
# 4. SAVE OCR RESULTS
# ==============================

def save_results(data):

    receipt_id = data["receipt_id"]

    output_path = OUTPUT_DIR / f"{receipt_id}_ocr.json"

    with open(output_path, "w", encoding="utf-8") as file:

        json.dump(
            data,
            file,
            indent=4,
            ensure_ascii=False
        )

    print(f"\nResults saved to: {output_path}")


# ==============================
# 5. DISPLAY RECOGNIZED TEXT
# ==============================

def display_results(data):

    print("\n" + "=" * 70)
    print("OCR RECOGNITION RESULTS")
    print("=" * 70)

    for region in data["regions"]:

        confidence = region["confidence"] * 100

        print(
            f"[{region['region_id']:03d}] "
            f"[{confidence:.2f}%] "
            f"{region['text']}"
        )

    print("\n" + "=" * 70)
    print("OCR SUMMARY")
    print("=" * 70)

    print(f"Receipt ID      : {data['receipt_id']}")
    print(f"Total regions   : {data['total_regions']}")
    print(f"Processing time : {data['processing_time_seconds']}s")

    if data["regions"]:

        average_confidence = sum(
            region["confidence"]
            for region in data["regions"]
        ) / len(data["regions"])

        print(
            f"Avg confidence  : "
            f"{average_confidence * 100:.2f}%"
        )


# ==============================
# 6. MAIN PROGRAM
# ==============================

def main():

    receipt_id = "receipt_001"

    image_path = (
        PROCESSED_DIR / "IMG_5160.HEIC.png"
    )

    if not image_path.is_file():
        raise FileNotFoundError(image_path)

    ocr = initialize_ocr()

    data = recognize_receipt(
        ocr,
        image_path,
        receipt_id
    )

    save_results(data)
    display_results(data)


if __name__ == "__main__":
    main()

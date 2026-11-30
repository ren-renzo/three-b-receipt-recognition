
import json
from pathlib import Path

from row_detector import (
    prepare_regions,
    group_rows
)

from column_detector import (
    find_header_row,
    create_columns
)


ROOT_DIR = Path(__file__).resolve().parent.parent

OCR_DIR = ROOT_DIR / "outputs" / "ocr_corrected"

DESKEW_DIR = ROOT_DIR / "outputs" / "deskew"

OUTPUT_DIR = ROOT_DIR / "outputs" / "headers"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


def load_json(path):

    with open(path, "r", encoding="utf-8-sig") as file:

        return json.load(file)


def get_ocr_path(receipt_id):

    if receipt_id == "receipt_003":

        # Use the successfully deskewed candidate
        # for this development experiment.
        return (
            DESKEW_DIR
            / f"{receipt_id}_deskewed_ocr.json"
        )

    return OCR_DIR / f"{receipt_id}_ocr.json"


def test_header(receipt_id):

    path = get_ocr_path(receipt_id)

    data = load_json(path)

    regions = prepare_regions(
        data["regions"]
    )

    rows = group_rows(regions)

    header_row, headers = find_header_row(
        rows
    )

    columns = create_columns(headers)

    report = {
        "receipt_id": receipt_id,

        "ocr_source": path.relative_to(
            ROOT_DIR
        ).as_posix(),

        "header_row_id": header_row["row_id"],

        "header_text": header_row["text"],

        "detected_headers": headers,

        "columns": columns
    }

    output_path = (
        OUTPUT_DIR
        / f"{receipt_id}_headers.json"
    )

    with open(
        output_path, "w", encoding="utf-8"
    ) as file:

        json.dump(
            report,
            file,
            indent=4,
            ensure_ascii=False
        )

    print(f"Header row: {header_row['row_id']}")
    print(f"Header: {header_row['text']}")

    print("\nCOLUMN MAPPING")

    for column in columns:

        print(
            f"{column['header']:25} "
            f"-> {column['field']}"
        )


def main():

    split = load_json(
        ROOT_DIR
        / "dataset"
        / "splits"
        / "development.json"
    )

    detected = 0
    not_detected = 0
    failed = 0

    for receipt_id in split["receipt_ids"]:

        print("\n" + "=" * 70)
        print(f"RECEIPT: {receipt_id}")
        print("=" * 70)

        try:

            test_header(receipt_id)

            detected += 1

        except ValueError as error:

            print(f"NOT DETECTED: {error}")

            not_detected += 1

        except Exception as error:

            print(f"FAILED: {error}")

            failed += 1

    print("\n" + "=" * 70)
    print("HEADER DETECTION SUMMARY")
    print("=" * 70)

    print(f"Detected     : {detected}")
    print(f"Not detected : {not_detected}")
    print(f"Failed       : {failed}")


if __name__ == "__main__":
    main()

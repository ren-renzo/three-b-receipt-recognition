
import json

from pathlib import Path
from PIL import Image, ImageDraw


# ==============================
# 1. CONFIGURATION
# ==============================

ROOT_DIR = Path(__file__).resolve().parent.parent

TABULAR_DIR = ROOT_DIR / "outputs" / "tabular"

OUTPUT_DIR = ROOT_DIR / "outputs" / "spatial_analysis"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

TARGETS = [
    {
        "receipt_id": "receipt_003",
        "product_id": 3,
        "include_unresolved": True
    },
    {
        "receipt_id": "receipt_007",
        "product_id": 1,
        "include_unresolved": False
    }
]


# ==============================
# 2. LOAD JSON
# ==============================

def load_json(path):

    with open(
        path,
        "r",
        encoding="utf-8-sig"
    ) as file:

        return json.load(file)


# ==============================
# 3. REGION GEOMETRY
# ==============================

def describe_region(region, field):

    x1, y1, x2, y2 = region["bounding_box"]

    return {
        "region_id": region["region_id"],

        "text": region["text"],

        "field": field,

        "confidence": region["confidence"],

        "bounding_box": [
            int(x1),
            int(y1),
            int(x2),
            int(y2)
        ],

        "x_center": (x1 + x2) / 2,

        "y_center": (y1 + y2) / 2,

        "width": x2 - x1,

        "height": y2 - y1,

        "polygon": region.get("polygon")
    }


# ==============================
# 4. COLLECT PRODUCT REGIONS
# ==============================

def collect_product_regions(
    product,
    region_index
):

    regions = []

    for field, region_ids in product.get(
        "source_regions", {}
    ).items():

        for region_id in region_ids:

            region = region_index.get(region_id)

            if region is None:
                continue

            regions.append(
                describe_region(region, field)
            )

    return regions


# ==============================
# 5. COLLECT NEARBY UNRESOLVED
# ==============================

def collect_unresolved_regions(
    prediction,
    product,
    region_index
):

    regions = []

    source_rows = product.get(
        "source_rows", []
    )

    if not source_rows:
        return regions

    last_row = max(source_rows)

    for row in prediction.get(
        "unresolved_rows", []
    ):

        if row["row_id"] != last_row + 1:
            continue

        for field, region_ids in row.get(
            "source_regions", {}
        ).items():

            for region_id in region_ids:

                region = region_index.get(
                    region_id
                )

                if region is None:
                    continue

                regions.append(

                    describe_region(
                        region,
                        f"unresolved_{field}"
                    )
                )

    return regions


# ==============================
# 6. DRAW BOUNDING BOXES
# ==============================

def create_debug_image(
    image_path,
    regions,
    output_path
):

    if not regions:

        raise ValueError(
            "No regions available"
        )

    padding = 40

    with Image.open(image_path) as source:

        image = source.convert("RGB")

        x1 = max(
            0,
            min(
                r["bounding_box"][0]
                for r in regions
            ) - padding
        )

        y1 = max(
            0,
            min(
                r["bounding_box"][1]
                for r in regions
            ) - padding
        )

        x2 = min(
            image.width,
            max(
                r["bounding_box"][2]
                for r in regions
            ) + padding
        )

        y2 = min(
            image.height,
            max(
                r["bounding_box"][3]
                for r in regions
            ) + padding
        )

        crop = image.crop(
            (x1, y1, x2, y2)
        )

    raw_path = output_path.with_name(
        output_path.stem + "_raw.png"
    )

    crop.save(raw_path)

    draw = ImageDraw.Draw(crop)

    for region in regions:

        bx1, by1, bx2, by2 = (
            region["bounding_box"]
        )

        box = (
            bx1 - x1,
            by1 - y1,
            bx2 - x1,
            by2 - y1
        )

        field = region["field"]

        if field.startswith("unresolved"):

            color = "red"

        elif field == "raw_description":

            color = "blue"

        else:

            color = "green"

        draw.rectangle(
            box,
            outline=color,
            width=4
        )

        label = str(region["region_id"])

        draw.text(
            (box[0], max(0, box[1] - 18)),
            label,
            fill=color,
            stroke_width=1,
            stroke_fill="white"
        )

    crop.save(output_path)

    return {
        "crop_box": [x1, y1, x2, y2],
        "raw_crop": raw_path.relative_to(
            ROOT_DIR
        ).as_posix(),
        "debug_image": output_path.relative_to(
            ROOT_DIR
        ).as_posix()
    }


# ==============================
# 7. DISPLAY GEOMETRY
# ==============================

def display_regions(regions):

    print("\nREGION GEOMETRY")
    print("-" * 70)

    for region in sorted(
        regions,
        key=lambda item: (
            item["y_center"],
            item["x_center"]
        )
    ):

        print(
            f"Region ID : {region['region_id']}"
        )

        print(
            f"Text      : {region['text']}"
        )

        print(
            f"Field     : {region['field']}"
        )

        print(
            f"X center  : {region['x_center']:.2f}"
        )

        print(
            f"Y center  : {region['y_center']:.2f}"
        )

        print(
            f"Height    : {region['height']:.2f}"
        )

        print(
            f"Box       : {region['bounding_box']}"
        )

        print("-" * 70)


# ==============================
# 8. ANALYZE TARGET PRODUCT
# ==============================

def analyze_target(target):

    receipt_id = target["receipt_id"]

    product_id = target["product_id"]

    prediction = load_json(

        TABULAR_DIR
        / f"{receipt_id}_tabular.json"
    )

    ocr_data = load_json(

        ROOT_DIR / prediction["ocr_source"]
    )

    image_path = (
        ROOT_DIR / ocr_data["image_path"]
    )

    region_index = {

        region["region_id"]: region

        for region in ocr_data["regions"]
    }

    product = next(

        item

        for item in prediction["items"]

        if item["row_id"] == product_id
    )

    regions = collect_product_regions(
        product,
        region_index
    )

    if target["include_unresolved"]:

        regions.extend(

            collect_unresolved_regions(
                prediction,
                product,
                region_index
            )
        )

    print("\n" + "=" * 70)

    print(f"Receipt: {receipt_id}")

    print(f"Product: {product_id}")

    print(
        f"Description: "
        f"{product['raw_description']}"
    )

    print("=" * 70)

    display_regions(regions)

    output_path = (

        OUTPUT_DIR
        / f"{receipt_id}_product_{product_id}.png"
    )

    image_report = create_debug_image(
        image_path,
        regions,
        output_path
    )

    return {

        "receipt_id": receipt_id,

        "product_id": product_id,

        "description":
            product["raw_description"],

        "image_path":
            ocr_data["image_path"],

        "regions": regions,

        **image_report
    }


# ==============================
# 9. MAIN PROGRAM
# ==============================

def main():

    reports = []

    failures = []

    for target in TARGETS:

        try:

            reports.append(
                analyze_target(target)
            )

        except Exception as error:

            failures.append({
                "target": target,
                "error": str(error)
            })

            print(f"FAILED: {error}")

    output_path = (
        OUTPUT_DIR / "spatial_report.json"
    )

    with open(
        output_path,
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            {
                "reports": reports,
                "failures": failures
            },
            file,
            indent=4,
            ensure_ascii=False
        )

    print("\n" + "=" * 70)
    print("SPATIAL ANALYSIS SUMMARY")
    print("=" * 70)

    print(f"Analyzed: {len(reports)}")
    print(f"Failed: {len(failures)}")
    print(f"Saved to: {output_path}")


if __name__ == "__main__":
    main()

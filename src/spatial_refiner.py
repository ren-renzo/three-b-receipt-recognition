
import re

from copy import deepcopy
from statistics import median

from text_normalizer import (
    normalize_product_description
)


# ==============================
# 1. CONFIGURATION
# ==============================

LINE_TOLERANCE_FACTOR = 0.50

MAX_LEFT_EDGE_FACTOR = 0.50

MAX_VERTICAL_GAP_FACTOR = 0.50


# ==============================
# 2. REGION GEOMETRY
# ==============================

def get_geometry(region):

    x1, y1, x2, y2 = region["bounding_box"]

    return {
        "x1": x1,
        "y1": y1,
        "x2": x2,
        "y2": y2,

        "x_center": (x1 + x2) / 2,

        "y_center": (y1 + y2) / 2,

        "height": max(1, y2 - y1)
    }


# ==============================
# 3. CREATE REGION INDEX
# ==============================

def create_region_index(ocr_data):

    return {
        region["region_id"]: region
        for region in ocr_data["regions"]
    }


# ==============================
# 4. GET DESCRIPTION REGIONS
# ==============================

def get_description_regions(
    product,
    region_index
):

    region_ids = product.get(
        "source_regions", {}
    ).get(
        "raw_description", []
    )

    return [
        region_index[region_id]

        for region_id in region_ids

        if region_id in region_index
    ]


# ==============================
# 5. LINE-AWARE SORTING
# ==============================

def sort_description_regions(regions):

    if not regions:
        return []

    typical_height = median(
        get_geometry(region)["height"]
        for region in regions
    )

    tolerance = (
        typical_height
        * LINE_TOLERANCE_FACTOR
    )

    ordered = sorted(
        regions,

        key=lambda region: (
            get_geometry(region)["y_center"],
            get_geometry(region)["x1"]
        )
    )

    lines = []

    for region in ordered:

        geometry = get_geometry(region)

        matching_line = None

        for line in lines:

            if abs(
                geometry["y_center"]
                - line["y_center"]
            ) <= tolerance:

                matching_line = line
                break

        if matching_line is None:

            lines.append({
                "y_center":
                    geometry["y_center"],

                "regions": [region]
            })

        else:

            matching_line["regions"].append(
                region
            )

            matching_line["y_center"] = median(
                get_geometry(item)["y_center"]

                for item
                in matching_line["regions"]
            )

    lines.sort(
        key=lambda line: line["y_center"]
    )

    result = []

    for line in lines:

        line_regions = sorted(
            line["regions"],

            key=lambda region:
                get_geometry(region)["x1"]
        )

        result.extend(line_regions)

    return result


# ==============================
# 6. BUILD DESCRIPTION
# ==============================

def build_description(regions):

    ordered_regions = (
        sort_description_regions(regions)
    )

    description = " ".join(
        region["text"].strip()

        for region in ordered_regions

        if region["text"].strip()
    )

    return normalize_product_description(
        description
    )


def compact_text(value):

    return re.sub(
        r"\s+",
        "",
        str(value or "").upper()
    )


# ==============================
# 7. ADD SPATIAL SUGGESTION
# ==============================

def add_suggestion(
    product,
    description,
    reason,
    evidence
):

    if compact_text(description) == compact_text(
        product["raw_description"]
    ):

        return

    candidate = {
        "description": description,
        "reason": reason,
        "evidence": evidence,
        "requires_confirmation": True
    }

    suggestions = product.setdefault(
        "spatial_candidates", []
    )

    if candidate not in suggestions:

        suggestions.append(candidate)

    # Preserve any existing suggestion.
    if not product.get("suggested_description"):

        product["suggested_description"] = (
            description
        )

    warning = (
        "Spatial description refinement "
        "requires confirmation"
    )

    warnings = product.setdefault(
        "warnings", []
    )

    if warning not in warnings:
        warnings.append(warning)

    product["status"] = "needs_review"

    print("\nSPATIAL CORRECTION CANDIDATE")

    print(f"Original : {product['raw_description']}")
    print(f"Suggested: {description}")
    print(f"Reason   : {reason}")


# ==============================
# 8. REFINE READING ORDER
# ==============================

def refine_reading_order(
    product,
    region_index
):

    regions = get_description_regions(
        product,
        region_index
    )

    if len(regions) < 2:
        return

    original = product["raw_description"]

    ordered = sort_description_regions(
        regions
    )

    description = build_description(
        ordered
    )

    # Ensure no non-whitespace characters
    # were added or removed.
    if sorted(compact_text(original)) != sorted(
        compact_text(description)
    ):

        return

    add_suggestion(
        product,
        description,

        "Line-aware reading order",

        {
            "original_region_order": [
                region["region_id"]
                for region in regions
            ],

            "suggested_region_order": [
                region["region_id"]
                for region in ordered
            ]
        }
    )


# ==============================
# 9. CHECK CONTINUATION GEOMETRY
# ==============================

def check_continuation_geometry(
    previous_region,
    candidate_region
):

    previous = get_geometry(
        previous_region
    )

    candidate = get_geometry(
        candidate_region
    )

    typical_height = median([
        previous["height"],
        candidate["height"]
    ])

    left_difference = abs(
        previous["x1"] - candidate["x1"]
    )

    vertical_gap = (
        candidate["y1"] - previous["y2"]
    )

    if candidate["y_center"] <= previous["y_center"]:
        return None

    if left_difference > (
        typical_height * MAX_LEFT_EDGE_FACTOR
    ):
        return None

    if vertical_gap < -typical_height * 0.25:
        return None

    if vertical_gap > (
        typical_height * MAX_VERTICAL_GAP_FACTOR
    ):
        return None

    return {
        "left_edge_difference": left_difference,
        "vertical_gap": vertical_gap,
        "typical_height": typical_height
    }


# ==============================
# 10. REFINE MISASSIGNED TEXT
# ==============================

def refine_misassigned_continuation(
    product,
    unresolved_rows,
    region_index
):

    source_rows = product.get(
        "source_rows", []
    )

    description_regions = (
        get_description_regions(
            product,
            region_index
        )
    )

    if not source_rows or not description_regions:
        return

    last_source_row = max(source_rows)

    previous_region = (
        sort_description_regions(
            description_regions
        )[-1]
    )

    for row in unresolved_rows:

        if row["row_id"] != last_source_row + 1:
            continue

        nonempty_fields = {
            field: value

            for field, value
            in row["fields"].items()

            if value
        }

        # Only inspect isolated text
        # incorrectly assigned to quantity.
        if set(nonempty_fields) != {"quantity"}:
            continue

        text = nonempty_fields["quantity"]

        # Reject numeric quantities.
        if re.search(r"[0-9]", text):
            continue

        if not re.search(r"[A-Za-z]", text):
            continue

        region_ids = row.get(
            "source_regions", {}
        ).get("quantity", [])

        if len(region_ids) != 1:
            continue

        region = region_index.get(
            region_ids[0]
        )

        if region is None:
            continue

        geometry = check_continuation_geometry(
            previous_region,
            region
        )

        if geometry is None:
            continue

        description = build_description(
            description_regions + [region]
        )

        add_suggestion(
            product,
            description,

            "Spatially aligned description continuation",

            {
                "source_row": row["row_id"],

                "region_id": region["region_id"],

                "original_field": "quantity",

                "suggested_field":
                    "raw_description",

                "geometry": geometry,

                "original_row": deepcopy(row)
            }
        )


# ==============================
# 11. REFINE PRODUCTS
# ==============================

def refine_spatial_descriptions(
    products,
    unresolved_rows,
    ocr_data
):

    products = deepcopy(products)

    region_index = create_region_index(
        ocr_data
    )

    for product in products:

        refine_reading_order(
            product,
            region_index
        )

        refine_misassigned_continuation(
            product,
            unresolved_rows,
            region_index
        )

    # Keep unresolved rows until confirmed.
    return products, unresolved_rows

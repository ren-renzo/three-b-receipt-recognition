
import json

from decimal import Decimal
from pathlib import Path

from vocabulary_builder import (
    load_vocabulary,
    normalize_vocabulary
)

from attribute_extractor import (
    extract_attributes
)


# ==============================
# 1. CONFIGURATION
# ==============================

ROOT_DIR = Path(__file__).resolve().parent.parent

OUTPUT_DIR = (
    ROOT_DIR / "outputs" / "validation"
)

OUTPUT_DIR.mkdir(
    parents=True,
    exist_ok=True
)


TYPE_ALIASES = {
    "BALL BEARING": "BEARING",
    "KICKER": "KICK STARTER",
    "INTERIOR": "INNER TUBE"
}


# ==============================
# 2. NORMALIZE PRODUCT TYPES
# ==============================

def normalize_types(values):

    return {

        TYPE_ALIASES.get(value, value)

        for value in values

    }


# ==============================
# 3. COMPARE ATTRIBUTE VALUES
# ==============================

def compare_values(field, left, right):

    left = set(left)
    right = set(right)

    if not left and not right:

        status = "not_available"

    elif not left or not right:

        status = "missing"

    elif left == right:

        status = "match"

    elif left.intersection(right):

        status = "partial_match"

    else:

        status = "conflict"

    return {

        "field": field,

        "left": sorted(left),

        "right": sorted(right),

        "status": status
    }


# ==============================
# 4. NORMALIZE VOLUME
# ==============================

def normalize_volumes(values):

    normalized = []

    for item in values:

        value = Decimal(item["value"])

        unit = item["unit"]

        if unit == "LITER":

            value *= Decimal("1000")

        normalized.append(
            value
        )

    return normalized


# ==============================
# 5. NORMALIZE DIMENSIONS
# ==============================

def normalize_dimensions(values):

    return [

        tuple(
            Decimal(value)
            for value in item["values"]
        )

        for item in values
    ]


# ==============================
# 6. NORMALIZE MM SIZES
# ==============================

def normalize_mm_sizes(values):

    return [

        Decimal(item["value"])

        for item in values
    ]


# ==============================
# 7. NORMALIZE PACKAGING
# ==============================

def normalize_packaging(values):

    return [

        (
            item["units_per_package"],
            item["package_unit"]
        )

        for item in values
    ]


# ==============================
# 8. NORMALIZE BEARING CODES
# ==============================

def normalize_bearing_codes(values):

    return [

        value.replace(" ", "").upper()

        for value in values
    ]


# ==============================
# 9. NORMALIZE OIL VISCOSITY
# ==============================

def normalize_viscosity(values):

    return [

        value.replace(" ", "").upper()

        for value in values
    ]


# ==============================
# 10. COMPARE SPROCKET SPECS
# ==============================

def compare_sprocket(left, right):

    comparisons = []

    left_pairs = [

        (
            item["chain_size"],
            item["teeth"]
        )

        for item in left
    ]

    right_pairs = [

        (
            item["chain_size"],
            item["teeth"]
        )

        for item in right
    ]

    comparisons.append(

        compare_values(

            "sprocket_specification",

            left_pairs,

            right_pairs

        )
    )

    return comparisons


# ==============================
# 11. COMPARE SPECIFICATIONS
# ==============================

def compare_specifications(left, right):

    results = []

    results.append(

        compare_values(

            "volume_ml",

            normalize_volumes(
                left["volume"]
            ),

            normalize_volumes(
                right["volume"]
            )
        )
    )

    results.append(

        compare_values(

            "dimensions",

            normalize_dimensions(
                left["dimensions"]
            ),

            normalize_dimensions(
                right["dimensions"]
            )
        )
    )

    results.append(

        compare_values(

            "mm_sizes",

            normalize_mm_sizes(
                left["mm_sizes"]
            ),

            normalize_mm_sizes(
                right["mm_sizes"]
            )
        )
    )

    results.append(

        compare_values(

            "packaging",

            normalize_packaging(
                left["packaging"]
            ),

            normalize_packaging(
                right["packaging"]
            )
        )
    )

    results.append(

        compare_values(

            "bearing_codes",

            normalize_bearing_codes(
                left["bearing_codes"]
            ),

            normalize_bearing_codes(
                right["bearing_codes"]
            )
        )
    )

    results.append(

        compare_values(

            "battery_models",

            left["battery_models"],

            right["battery_models"]
        )
    )

    results.extend(

        compare_sprocket(

            left["sprocket"],

            right["sprocket"]
        )
    )

    results.append(

        compare_values(

            "oil_viscosity",

            normalize_viscosity(
                left["oil"].get(
                    "viscosity", []
                )
            ),

            normalize_viscosity(
                right["oil"].get(
                    "viscosity", []
                )
            )
        )
    )

    results.append(

        compare_values(

            "oil_engine_type",

            left["oil"].get(
                "engine_types", []
            ),

            right["oil"].get(
                "engine_types", []
            )
        )
    )

    return results


# ==============================
# 12. COMPARE PRODUCT ATTRIBUTES
# ==============================

def compare_attributes(left, right):

    comparisons = [

        compare_values(

            "product_type",

            normalize_types(
                left["product_type"]["values"]
            ),

            normalize_types(
                right["product_type"]["values"]
            )
        )
    ]

    for field in [

        "brands",

        "compatibility",

        "positions",

        "colors",

        "variants"

    ]:

        comparisons.append(

            compare_values(

                field,

                left[field],

                right[field]

            )
        )

    specification_results = (
        compare_specifications(

            left["specifications"],

            right["specifications"]

        )
    )

    comparisons.extend(
        specification_results
    )

    conflicts = [

        item

        for item in comparisons

        if item["status"] == "conflict"
    ]

    matches = [

        item

        for item in comparisons

        if item["status"] == "match"
    ]

    uncertain = [

        item

        for item in comparisons

        if item["status"] in {
            "missing",
            "partial_match"
        }
    ]

    specification_matches = [

        item

        for item in specification_results

        if item["status"] == "match"
    ]

    type_matches = any(

        item["field"] == "product_type"

        and item["status"] == "match"

        for item in comparisons
    )

    if conflicts:

        status = "CONFLICT"

    elif (
        specification_matches
        and type_matches
        and not uncertain
    ):

        status = "COMPATIBLE"

    else:

        status = "INSUFFICIENT_EVIDENCE"

    return {

        "status": status,

        "left_product":
            left["original_name"],

        "right_product":
            right["original_name"],

        "matched_attributes":
            matches,

        "conflicting_attributes":
            conflicts,

        "uncertain_attributes":
            uncertain,

        "comparisons":
            comparisons,

        "requires_owner_confirmation": True
    }


# ==============================
# 13. VALIDATE PRODUCT PAIR
# ==============================

def validate_product_pair(
    left_name,
    right_name,
    vocabulary,
    left_category=None,
    right_category=None
):

    left = extract_attributes(

        left_name,

        vocabulary,

        left_category
    )

    right = extract_attributes(

        right_name,

        vocabulary,

        right_category
    )

    return compare_attributes(

        left,

        right
    )


# ==============================
# 14. DISPLAY RESULTS
# ==============================

def display_result(result):

    print("\n" + "-" * 70)

    print(
        f"Left : {result['left_product']}"
    )

    print(
        f"Right: {result['right_product']}"
    )

    print(
        f"Status: {result['status']}"
    )

    for item in result[
        "matched_attributes"
    ]:

        print(

            f"  MATCH: {item['field']}"

            f" = {item['left']}"
        )

    for item in result[
        "conflicting_attributes"
    ]:

        print(

            f"  CONFLICT: {item['field']}"

            f" | {item['left']}"

            f" != {item['right']}"
        )

    for item in result[
        "uncertain_attributes"
    ]:

        print(

            f"  UNCERTAIN: {item['field']}"

            f" | {item['left']}"

            f" vs {item['right']}"
        )


# ==============================
# 15. TEST PROGRAM
# ==============================

def main():

    vocabulary = normalize_vocabulary(
        load_vocabulary()
    )

    samples = [

        {
            "left": "Bearing YAMA 6004",
            "right": "Bearing YAMA 6301",
            "expected": "CONFLICT"
        },

        {
            "left": "Bearing YAMA 6004",
            "right": "YAMA Bearing 6004",
            "expected": "COMPATIBLE"
        },

        {
            "left": "Bearing YAMA 6004 ZZ",
            "right": "Bearing YAMA 6004 2RS",
            "expected": "CONFLICT"
        },

        {
            "left": "Sprocket YSK 428-14T Front",
            "right": "Sprocket YSK 428-15T Front",
            "expected": "CONFLICT"
        },

        {
            "left": "Sprocket YSK 428-14T Front",
            "right": "YSK Front Sprocket 428 14T",
            "expected": "COMPATIBLE"
        },

        {
            "left": "Sprocket YSK 428-14T Front",
            "right": "Sprocket YSK 428-14T Rear",
            "expected": "CONFLICT"
        },

        {
            "left": "Battery SYPOWER 12N3L",
            "right": "Battery SYPOWER YTX5A",
            "expected": "CONFLICT"
        },

        {
            "left": "Battery SYPOWER 12N3L",
            "right": "Battery SYPOWER",
            "expected": "INSUFFICIENT_EVIDENCE"
        },

        {
            "left": "Engine Oil PETRON 1LITER",
            "right": "Engine Oil PETRON 1000ML",
            "expected": "COMPATIBLE"
        },

        {
            "left": "Engine Oil PETRON 800ML",
            "right": "Engine Oil PETRON 1LITER",
            "expected": "CONFLICT"
        },

        {
            "left": "Engine Oil PETRON 10W-40",
            "right": "Engine Oil PETRON 20W-50",
            "expected": "CONFLICT"
        },

        {
            "left": "Oil Seal 100X80X14",
            "right": "Oil Seal 100X80X15",
            "expected": "CONFLICT"
        },

        {
            "left": "Clutch Lining FCC 4PCS/SET HD3",
            "right": "Clutch Lining FCC 5PCS/SET HD3",
            "expected": "CONFLICT"
        },

        {
            "left": "Clutch Cable MAKOTO RAIDER 150I",
            "right": "Clutch Cable MAKOTO TMX155",
            "expected": "CONFLICT"
        },

        {
            "left": "Sprocket Bolt OTAKA BC175",
            "right": "Sprocket OTAKA BC175",
            "expected": "CONFLICT"
        },

        {
            "left": "Battery SYPOWER 12N3L",
            "right": "Battery SYPOWER 12N3L CAS",
            "expected": "COMPATIBLE"
        }
    ]

    results = []

    for sample in samples:

        result = validate_product_pair(

            sample["left"],

            sample["right"],

            vocabulary
        )

        result["expected"] = (
            sample["expected"]
        )

        result["passed"] = (

            result["status"]
            == sample["expected"]
        )

        results.append(result)

        display_result(result)

        print(
            "Test:",
            "PASSED"
            if result["passed"]
            else "FAILED"
        )

    summary = {

        "total_tests": len(results),

        "passed": sum(

            result["passed"]

            for result in results
        ),

        "failed": sum(

            not result["passed"]

            for result in results
        ),

        "conflicts_detected": sum(

            result["status"] == "CONFLICT"

            for result in results
        ),

        "compatible_pairs": sum(

            result["status"] == "COMPATIBLE"

            for result in results
        ),

        "insufficient_evidence": sum(

            result["status"]
            == "INSUFFICIENT_EVIDENCE"

            for result in results
        )
    }

    report = {

        "summary": summary,

        "results": results
    }

    output_path = (

        OUTPUT_DIR

        / "specification_validation_test.json"
    )

    with open(

        output_path,

        "w",

        encoding="utf-8"

    ) as file:

        json.dump(

            report,

            file,

            indent=4,

            ensure_ascii=False,

            default=str
        )

    print("\n" + "=" * 70)

    print("SPECIFICATION VALIDATION SUMMARY")

    print("=" * 70)

    print(json.dumps(summary, indent=4))

    print(f"\nSaved to: {output_path}")


if __name__ == "__main__":
    main()

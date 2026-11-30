import json
import re

from pathlib import Path

from catalog_loader import (
    load_catalog,
    validate_catalog,
    normalize_text
)

from vocabulary_builder import (
    load_vocabulary,
    normalize_vocabulary
)


# ==============================
# 1. CONFIGURATION
# ==============================

ROOT_DIR = Path(__file__).resolve().parent.parent

OUTPUT_DIR = ROOT_DIR / "outputs" / "attributes"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


CATEGORY_TYPE_HINTS = {
    "BATTERY": "BATTERY",
    "BEARING": "BEARING",
    "LUBES": "OIL",
    "KICK STARTER": "KICK STARTER"
}


ATTRIBUTE_GROUPS = [
    "brands",
    "product_types",
    "motorcycle_models",
    "positions",
    "variants"
]


COLORS = {
    "BLACK",
    "WHITE",
    "RED",
    "BLUE",
    "GREEN",
    "YELLOW",
    "VIOLET",
    "SILVER",
    "GOLD"
}


# ==============================
# 2. FIND VOCABULARY TERMS
# ==============================

def find_terms(text, terms):

    matches = []

    for term in terms:

        pattern = (
            r"(?<![A-Z0-9])"
            + r"\s*".join(
                re.escape(part)
                for part in term.split()
            )
            + r"(?![A-Z0-9])"
        )

        for match in re.finditer(pattern, text):

            matches.append({
                "value": term,
                "matched_text": match.group(),
                "start": match.start(),
                "end": match.end()
            })

    return matches


# ==============================
# 3. RESOLVE OVERLAPPING TERMS
# ==============================

def resolve_overlaps(matches):

    ordered = sorted(
        matches,

        key=lambda match: (
            -(match["end"] - match["start"]),
            match["start"]
        )
    )

    selected = []

    for candidate in ordered:

        overlaps = any(

            candidate["start"] < existing["end"]

            and candidate["end"] > existing["start"]

            for existing in selected

        )

        if not overlaps:

            selected.append(candidate)

    return sorted(
        selected,
        key=lambda match: match["start"]
    )


# ==============================
# 4. EXTRACT KNOWN ATTRIBUTES
# ==============================

def extract_known_attributes(text, vocabulary):

    attributes = {}

    evidence = {}

    for group in ATTRIBUTE_GROUPS:

        terms = vocabulary[group]
        if group == "product_types":
            terms = list(dict.fromkeys([*terms, "OIL", "CABLE CLUTCH", "CABLE BRAKE", "CABLE THROTTLE"]))
        matches = find_terms(text, terms)
        if group == "product_types":
            aliases = {"CABLE CLUTCH": "CLUTCH CABLE", "CABLE BRAKE": "BRAKE CABLE", "CABLE THROTTLE": "THROTTLE CABLE"}
            for match in matches:
                match["value"] = aliases.get(match["value"], match["value"])

        matches = resolve_overlaps(matches)

        attributes[group] = list(
            dict.fromkeys(
                match["value"]
                for match in matches
            )
        )

        evidence[group] = matches

    return attributes, evidence


# ==============================
# 5. EXTRACT VOLUME
# ==============================

def extract_volume(text):

    pattern = (
        r"(?<![A-Z0-9.])"
        r"(\d+(?:\.\d+)?)\s*"
        r"(ML|LITER|LITERS|L)"
        r"(?![A-Z0-9])"
    )

    volumes = []

    for match in re.finditer(pattern, text):

        unit = match.group(2)

        if unit in {"L", "LITERS"}:
            unit = "LITER"

        volumes.append({
            "value": match.group(1),
            "unit": unit,
            "raw": match.group()
        })

    return volumes


# ==============================
# 6. EXTRACT PACKAGING
# ==============================

def extract_packaging(text):

    pattern = (
        r"(?<![A-Z0-9])"
        r"(\d+)\s*"
        r"(?:PCS|PC|PIECES)"
        r"\s*/\s*"
        r"(SET|BOX|PACK|CARTON)"
        r"(?![A-Z0-9])"
    )

    packaging = []

    for match in re.finditer(pattern, text):

        packaging.append({
            "units_per_package": int(
                match.group(1)
            ),
            "package_unit": match.group(2),
            "raw": match.group()
        })

    return packaging


# ==============================
# 7. EXTRACT DIMENSIONS
# ==============================

def extract_dimensions(text):

    pattern = (
        r"(?<![A-Z0-9.])"
        r"\d+(?:\.\d+)?"
        r"(?:\s*[X×]\s*"
        r"\d+(?:\.\d+)?){1,2}"
        r"(?![A-Z0-9.])"
    )

    dimensions = []

    for match in re.finditer(pattern, text):

        raw = match.group()

        values = re.split(
            r"\s*[X×]\s*",
            raw
        )

        dimensions.append({
            "values": values,
            "raw": raw
        })

    return dimensions


# ==============================
# 8. EXTRACT MILLIMETER SIZE
# ==============================

def extract_mm_sizes(text):

    pattern = (
        r"(?<![A-Z0-9.])"
        r"(\d+(?:\.\d+)?)"
        r"\s*MM"
        r"(?![A-Z0-9])"
    )

    return [
        {
            "value": match.group(1),
            "unit": "MM",
            "raw": match.group()
        }

        for match in re.finditer(pattern, text)
    ]


# ==============================
# 9. EXTRACT SPROCKET SPECS
# ==============================

def extract_sprocket_specs(text):

    pattern = (
        r"(?<![A-Z0-9])"
        r"(\d{3})"
        r"[\s/-]+"
        r"(\d{1,3})\s*T"
        r"(?![A-Z0-9])"
    )

    results = []

    for match in re.finditer(pattern, text):

        results.append({
            "chain_size": match.group(1),
            "teeth": int(match.group(2)),
            "raw": match.group()
        })

    return results


# ==============================
# 10. EXTRACT OIL SPECIFICATIONS
# ==============================

def extract_oil_specs(text):

    viscosity_pattern = (
        r"(?<![A-Z0-9])"
        r"\d{1,2}W\s*-\s*\d{1,2}"
        r"(?![A-Z0-9])"
    )

    engine_pattern = (
        r"(?<![A-Z0-9])"
        r"(2T|4T)"
        r"(?![A-Z0-9])"
    )

    return {
        "viscosity": re.findall(
            viscosity_pattern,
            text
        ),

        "engine_types": re.findall(
            engine_pattern,
            text
        )
    }


# ==============================
# 11. EXTRACT BEARING CODES
# ==============================

def extract_bearing_codes(text):

    pattern = (
        r"(?<![A-Z0-9])"
        r"\d{4}"
        r"(?:\s*(?:2RS|ZZ|RS|Z))?"
        r"(?![A-Z0-9])"
    )

    return [
        match.group()

        for match in re.finditer(pattern, text)
    ]


# ==============================
# 12. EXTRACT BATTERY MODELS
# ==============================

def extract_battery_models(text):

    patterns = [

        r"(?<![A-Z0-9])"
        r"\d{1,2}N\d{1,2}"
        r"[A-Z0-9]*(?:-[A-Z0-9]+)*"
        r"(?![A-Z0-9])",

        r"(?<![A-Z0-9])"
        r"Y[A-Z]{1,3}\d{1,3}"
        r"[A-Z0-9]*(?:-[A-Z0-9]+)*"
        r"(?![A-Z0-9])"

    ]

    models = []

    for pattern in patterns:

        models.extend(
            re.findall(pattern, text)
        )

    return list(dict.fromkeys(models))


# ==============================
# 13. INFER PRODUCT TYPE
# ==============================

def infer_product_type(
    product_types,
    category
):

    if product_types:

        return {
            "values": product_types,
            "source": "product_name",
            "requires_confirmation": False
        }

    category = normalize_text(category)

    candidate = CATEGORY_TYPE_HINTS.get(
        category
    )

    if candidate:

        return {
            "values": [candidate],
            "source": "category_inference",
            "requires_confirmation": True
        }

    return {
        "values": [],
        "source": "unknown",
        "requires_confirmation": True
    }


# ==============================
# 14. MAIN ATTRIBUTE EXTRACTION
# ==============================

def infer_type_from_specifications(text, product_type):

    # Preserve explicitly recognized product types.
    if product_type["values"]:
        return product_type

    candidates = []

    battery_models = extract_battery_models(text)

    if battery_models:
        candidates.append("BATTERY")

    oil_specs = extract_oil_specs(text)
    volume = extract_volume(text)

    if volume and (
        oil_specs["engine_types"]
        or oil_specs["viscosity"]
    ):
        candidates.append("OIL")

    if len(candidates) == 1:

        return {
            "values": candidates,
            "source": "specification_inference",
            "requires_confirmation": True
        }

    return product_type

def extract_attributes(
    product_name,
    vocabulary,
    category=None
):

    text = normalize_text(product_name)

    known, evidence = extract_known_attributes(
        text,
        vocabulary
    )

    product_type = infer_product_type(
        known["product_types"],
        category
    )

    product_type = infer_type_from_specifications(
        text,
        product_type
    )

    product_types = set(
        product_type["values"]
    )

    specifications = {
        "volume": extract_volume(text),

        "packaging": extract_packaging(text),

        "dimensions": extract_dimensions(text),

        "mm_sizes": extract_mm_sizes(text),

        "sprocket": [],

        "bearing_codes": [],

        "battery_models": [],

        "oil": {}
    }

    if "SPROCKET" in product_types:

        specifications["sprocket"] = (
            extract_sprocket_specs(text)
        )

    if product_types.intersection({
        "BEARING",
        "BALL BEARING"
    }):

        specifications["bearing_codes"] = (
            extract_bearing_codes(text)
        )

    if "BATTERY" in product_types:

        specifications["battery_models"] = (
            extract_battery_models(text)
        )

    if any(
        "OIL" in value
        for value in product_types
    ):

        specifications["oil"] = (
            extract_oil_specs(text)
        )

    colors = [
        value

        for value in known["variants"]

        if value in COLORS
    ]

    variants = [
        value

        for value in known["variants"]

        if value not in COLORS
    ]

    return {

        "original_name": product_name,

        "normalized_name": text,

        "category": category,

        "product_type": product_type,

        "brands": known["brands"],

        "compatibility":
            known["motorcycle_models"],

        "positions": known["positions"],

        "colors": colors,

        "variants": variants,

        "specifications": specifications,

        "term_evidence": evidence,

        "requires_owner_confirmation": True
    }


# ==============================
# 15. DISPLAY ATTRIBUTES
# ==============================

def display_attributes(result):

    print("\n" + "-" * 65)

    print(
        f"Product ID: {result['product_id']}"
    )

    print(
        f"Product: {result['original_name']}"
    )

    print(
        f"Category: {result['category']}"
    )

    print(
        f"Product type: "
        f"{result['product_type']['values']}"
    )

    print(
        f"Type source: "
        f"{result['product_type']['source']}"
    )

    for field in [
        "brands",
        "compatibility",
        "positions",
        "colors",
        "variants"
    ]:

        print(f"{field:20}: {result[field]}")

    print("Specifications:")

    for field, values in (
        result["specifications"].items()
    ):

        if has_specification(values):

            print(f"  {field}: {values}")


# ==============================
# 16. MAIN PROGRAM
# ==============================

def has_specification(value):

    if isinstance(value, dict):

        return any(
            has_specification(item)
            for item in value.values()
        )

    if isinstance(value, list):

        return any(
            has_specification(item)
            for item in value
        )

    return value is not None and value != ""

def main():

    print("=" * 70)

    print("3B RECEIPT ENGINE - ATTRIBUTE EXTRACTOR")

    print("=" * 70)

    products, loading_errors = load_catalog()

    validation_errors, warnings = (
        validate_catalog(products)
    )

    errors = loading_errors + validation_errors

    if errors:

        for error in errors:
            print(error)

        raise SystemExit(1)

    vocabulary = normalize_vocabulary(
        load_vocabulary()
    )

    results = []

    for product in products:

        attributes = extract_attributes(

            product["product_name"],

            vocabulary,

            product["category"]

        )

        attributes["product_id"] = (
            product["product_id"]
        )

        results.append(attributes)

        display_attributes(attributes)

    summary = {

        "total_products": len(results),

        "recognized_product_types": sum(

            bool(result["product_type"]["values"])

            for result in results
        ),

        "inferred_product_types": sum(

            result["product_type"]["source"]
            in {"category_inference", "specification_inference"}

            for result in results
        ),

        "recognized_brands": sum(

            bool(result["brands"])

            for result in results
        ),

        "recognized_compatibility": sum(

            bool(result["compatibility"])

            for result in results
        ),

        "products_with_specifications": sum(
            has_specification(result["specifications"])
            for result in results
        )
    }

    report = {

        "summary": summary,

        "products": results,

        "warnings": warnings
    }

    output_path = (
        OUTPUT_DIR / "product_attributes.json"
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
            ensure_ascii=False
        )

    print("\n" + "=" * 70)

    print("ATTRIBUTE EXTRACTION SUMMARY")

    print("=" * 70)

    print(json.dumps(summary, indent=4))

    print(f"\nSaved to: {output_path}")


if __name__ == "__main__":
    main()

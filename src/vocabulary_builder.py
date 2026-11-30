
import json
import re

from pathlib import Path
from collections import Counter

from catalog_loader import (
    load_catalog,
    validate_catalog,
    normalize_text,
    compact_text
)


# ==============================
# 1. CONFIGURATION
# ==============================

ROOT_DIR = Path(__file__).resolve().parent.parent

VOCABULARY_PATH = (
    ROOT_DIR / "knowledge" / "domain_vocabulary.json"
)

OUTPUT_DIR = ROOT_DIR / "outputs" / "vocabulary"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

VOCABULARY_GROUPS = [
    "brands",
    "product_types",
    "motorcycle_models",
    "positions",
    "variants",
    "units"
]


# ==============================
# 2. LOAD STATIC VOCABULARY
# ==============================

def load_vocabulary():

    with open(
        VOCABULARY_PATH,
        "r",
        encoding="utf-8-sig"
    ) as file:

        data = json.load(file)

    for group in VOCABULARY_GROUPS:

        if group not in data:

            raise ValueError(
                f"Missing vocabulary group: {group}"
            )

        if not isinstance(data[group], list):

            raise ValueError(
                f"Vocabulary group must be a list: {group}"
            )

        if not all(
            isinstance(term, str) and term.strip()
            for term in data[group]
        ):

            raise ValueError(
                f"Invalid vocabulary term in: {group}"
            )

    return data


# ==============================
# 3. NORMALIZE VOCABULARY
# ==============================

def normalize_vocabulary(data):

    normalized = {}

    for group in VOCABULARY_GROUPS:

        normalized[group] = sorted({

            normalize_text(term)

            for term in data[group]

            if normalize_text(term)

        })

    aliases = {}

    for canonical, values in data.get(
        "aliases", {}
    ).items():

        aliases[normalize_text(canonical)] = sorted({

            normalize_text(value)

            for value in values

            if normalize_text(value)

        })

    normalized["aliases"] = aliases

    return normalized


# ==============================
# 4. EXTRACT CATALOG TOKENS
# ==============================

def extract_catalog_tokens(products):

    tokens = Counter()

    for product in products:

        name = product["normalized_name"]

        product_tokens = re.findall(

            r"[A-Z0-9]+"
            r"(?:[./-][A-Z0-9]+)*",

            name

        )

        tokens.update(product_tokens)

    return tokens


# ==============================
# 5. EXTRACT SPECIFICATION CANDIDATES
# ==============================

def extract_specification_candidates(products):

    specifications = {}

    for product in products:

        name = product["normalized_name"]

        tokens = re.findall(

            r"[A-Z0-9]+"
            r"(?:[./-][A-Z0-9]+)*",

            name

        )

        for token in tokens:

            if not re.search(r"\d", token):
                continue

            specifications.setdefault(
                token,
                set()
            ).add(
                product["product_id"]
            )

    return {

        token: sorted(product_ids)

        for token, product_ids
        in sorted(specifications.items())

    }


# ==============================
# 6. BUILD TERM INDEX
# ==============================

def build_term_index(vocabulary):

    index = {}

    for group in VOCABULARY_GROUPS:

        for term in vocabulary[group]:

            key = compact_text(term)

            entry = {
                "term": term,
                "group": group,
                "source": "static_vocabulary"
            }

            index.setdefault(
                key, []
            ).append(entry)

    return index


# ==============================
# 7. IDENTIFY CATALOG TERM CANDIDATES
# ==============================

def identify_known_terms(product, vocabulary):

    name = product["normalized_name"]

    matches = {}

    for group in VOCABULARY_GROUPS:

        candidates = []

        for term in vocabulary[group]:

            pattern = (

                r"(?<![A-Z0-9])"

                + r"\s*".join(
                    re.escape(part)
                    for part in term.split()
                )

                + r"(?![A-Z0-9])"

            )

            if re.search(pattern, name):

                candidates.append(term)

        matches[group] = sorted(

            set(candidates),

            key=lambda value: (
                -len(value),
                value
            )

        )

    return matches


# ==============================
# 8. ANALYZE CATALOG KNOWLEDGE
# ==============================

def analyze_catalog(products, vocabulary):

    results = []

    for product in products:

        matches = identify_known_terms(
            product,
            vocabulary
        )

        results.append({

            "product_id":
                product["product_id"],

            "product_name":
                product["product_name"],

            "category":
                product["category"],

            "candidate_attributes":
                matches

        })

    return results


# ==============================
# 9. GENERATE SUMMARY
# ==============================

def generate_summary(
    products,
    vocabulary,
    tokens,
    specifications
):

    return {

        "total_catalog_products":
            len(products),

        "vocabulary_counts": {

            group: len(vocabulary[group])

            for group in VOCABULARY_GROUPS

        },

        "total_static_terms": sum(

            len(vocabulary[group])

            for group in VOCABULARY_GROUPS

        ),

        "unique_catalog_tokens":
            len(tokens),

        "specification_candidates":
            len(specifications)

    }


# ==============================
# 10. DISPLAY CATALOG ANALYSIS
# ==============================

def display_analysis(results):

    for result in results:

        print("\n" + "-" * 65)

        print(
            f"Product ID: {result['product_id']}"
        )

        print(
            f"Product: {result['product_name']}"
        )

        print(
            f"Category: {result['category']}"
        )

        for group, candidates in (
            result["candidate_attributes"].items()
        ):

            value = (
                ", ".join(candidates)
                if candidates
                else "None"
            )

            print(f"{group:20}: {value}")


# ==============================
# 11. SAVE JSON
# ==============================

def save_json(data, path):

    with open(
        path,
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            data,
            file,
            indent=4,
            ensure_ascii=False
        )

    print(f"\nSaved to: {path}")


# ==============================
# 12. MAIN PROGRAM
# ==============================

def main():

    print("=" * 70)
    print("3B RECEIPT ENGINE - VOCABULARY BUILDER")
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

    raw_vocabulary = load_vocabulary()

    vocabulary = normalize_vocabulary(
        raw_vocabulary
    )

    tokens = extract_catalog_tokens(
        products
    )

    specifications = (
        extract_specification_candidates(
            products
        )
    )

    term_index = build_term_index(
        vocabulary
    )

    analysis = analyze_catalog(
        products,
        vocabulary
    )

    summary = generate_summary(
        products,
        vocabulary,
        tokens,
        specifications
    )

    display_analysis(analysis)

    report = {

        "version": raw_vocabulary.get(
            "version"
        ),

        "summary": summary,

        "vocabulary": vocabulary,

        "catalog_tokens": dict(
            tokens.most_common()
        ),

        "specification_candidates":
            specifications,

        "term_index": term_index,

        "catalog_analysis": analysis,

        "warnings": warnings

    }

    print("\n" + "=" * 70)
    print("VOCABULARY SUMMARY")
    print("=" * 70)

    print(
        json.dumps(
            summary,
            indent=4
        )
    )

    save_json(

        report,

        OUTPUT_DIR / "domain_knowledge.json"

    )


if __name__ == "__main__":
    main()

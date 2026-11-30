
import re

from copy import deepcopy


# ==============================
# 1. CONFIGURATION
# ==============================

PRICE_FIELDS = {
    "original_price",
    "unit_cost",
    "discount",
    "line_total"
}

SPECIFICATION_PATTERN = re.compile(
    r"^(?=.*[0-9])[A-Z0-9/\-.\s]+$",
    flags=re.IGNORECASE
)


# ==============================
# 2. CHECK DESCRIPTION
# ==============================

def is_specification_candidate(text):

    if not text:
        return False

    text = text.strip()

    if not SPECIFICATION_PATTERN.fullmatch(text):
        return False

    # Pure numeric values are ambiguous.
    if not re.search(r"[A-Z]", text, re.IGNORECASE):
        return False

    return True


# ==============================
# 3. CHECK NOISE
# ==============================

def is_possible_noise(text):

    if not text:
        return False

    # Do not discard text containing digits
    # because it may represent financial data.
    if re.search(r"[0-9]", text):
        return False

    return bool(
        re.search(r"[A-Z]", text, re.IGNORECASE)
    )


# ==============================
# 4. FIND PREVIOUS PRODUCT
# ==============================

def find_previous_product(products, row_id):

    for product in reversed(products):

        source_rows = product.get(
            "source_rows", []
        )

        if not source_rows:
            continue

        last_row = max(source_rows)

        if last_row + 1 == row_id:

            return product

    return None


# ==============================
# 5. CHECK CONTINUATION
# ==============================

def analyze_continuation(row):

    fields = row["fields"]

    description = fields.get(
        "raw_description"
    )

    if not is_specification_candidate(
        description
    ):

        return None

    if fields.get("quantity"):
        return None

    if fields.get("unit"):
        return None

    excluded_fields = {}

    for field, value in fields.items():

        if not value:
            continue

        if field == "raw_description":
            continue

        if field not in PRICE_FIELDS:
            return None

        if not is_possible_noise(value):
            return None

        excluded_fields[field] = value

    return {
        "description": description.strip(),

        "excluded_fields": excluded_fields
    }


# ==============================
# 6. REFINE CONTINUATIONS
# ==============================

def refine_continuations(
    products,
    unresolved_rows
):

    products = deepcopy(products)

    remaining_rows = []

    for row in unresolved_rows:

        candidate = analyze_continuation(row)

        if candidate is None:

            remaining_rows.append(row)

            continue

        product = find_previous_product(
            products,
            row["row_id"]
        )

        if product is None:

            remaining_rows.append(row)

            continue

        original_description = (
            product["raw_description"]
        )

        suggested_description = (
            original_description
            + " "
            + candidate["description"]
        )

        refinement = {
            "source_row": row["row_id"],

            "original_description":
                original_description,

            "suggested_description":
                suggested_description,

            "continuation_text":
                candidate["description"],

            "excluded_fields":
                candidate["excluded_fields"],

            "source_regions":
                row.get("source_regions", {}),

            "original_row":
                deepcopy(row),

            "requires_confirmation": True
        }

        product.setdefault(
            "continuation_candidates", []
        ).append(refinement)

        product["suggested_description"] = (
            suggested_description
        )

        product["warnings"].append(
            "Possible description continuation "
            "requires confirmation"
        )

        product["status"] = "needs_review"

        # Keep the row unresolved until
        # its association is confirmed.
        remaining_rows.append(row)

        print("\nCONTINUATION CANDIDATE")

        print(
            f"Original: {original_description}"
        )

        print(
            f"Suggested: {suggested_description}"
        )

        print(
            f"Excluded text: "
            f"{candidate['excluded_fields']}"
        )

    return products, remaining_rows

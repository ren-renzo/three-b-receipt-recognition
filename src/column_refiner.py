
import re
from copy import deepcopy
from decimal import Decimal


# ==============================
# 1. FIELD PATTERNS
# ==============================

ROW_QUANTITY_PATTERN = re.compile(
    r"^([0-9]+)\s+"
    r"([0-9]+\s*[xX×]\s*[0-9]+)$"
)

MONEY_PATTERN = re.compile(
    r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)"
    r"\.[0-9]{2}"
)


# ==============================
# 2. IDENTIFY LAYOUT
# ==============================

def identify_layout(columns):

    fields = {
        column["field"]
        for column in columns
    }

    if (
        "secondary_description" in fields
        and "quantity" in fields
        and "unit_cost" in fields
        and "line_total" in fields
    ):

        return "delivery_compound"

    return "standard"


# ==============================
# 3. SEPARATE DOCUMENT ROW NUMBER
# ==============================

def refine_quantity(row):

    fields = row["fields"]

    value = fields.get("quantity")

    if not value:
        return

    match = ROW_QUANTITY_PATTERN.fullmatch(
        value.strip()
    )

    if match is None:
        return

    row["document_row_number"] = int(
        match.group(1)
    )

    fields["quantity"] = match.group(2)

    row["refinement_notes"].append({
        "field": "quantity",
        "original": value,
        "refined": fields["quantity"],
        "reason": "Separated document row number"
    })


# ==============================
# 4. PARSE STRICT MONEY
# ==============================

def parse_decimal(value):

    if not value:
        return None

    value = str(value).strip()

    if not MONEY_PATTERN.fullmatch(value):
        return None

    return Decimal(value.replace(",", ""))


# ==============================
# 5. REFINE LINE TOTAL
# ==============================

def refine_line_total(row):

    fields = row["fields"]

    value = fields.get("line_total")

    if not value:
        return

    # Do not modify an already valid amount.
    if parse_decimal(value) is not None:
        return

    # Recognize one amount followed by
    # a known extraneous OCR token.
    match = re.fullmatch(
        r"(\S+)\s+(00|DO)",
        value.strip(),
        flags=re.IGNORECASE
    )

    if match is None:
        return

    candidate = parse_decimal(
        match.group(1)
    )

    if candidate is None:
        return

    quantity_match = re.fullmatch(
        r"([0-9]+)\s*[xX×]\s*1",
        fields.get("quantity", "")
    )

    if quantity_match is None:
        return

    quantity = int(
        quantity_match.group(1)
    )

    unit_cost = parse_decimal(
        fields.get("unit_cost")
    )

    if unit_cost is None:
        return

    # Only accept a candidate supported
    # by the extracted row arithmetic.
    if Decimal(quantity) * unit_cost != candidate:
        return

    fields["line_total"] = match.group(1)

    row["refinement_notes"].append({
        "field": "line_total",
        "original": value,
        "refined": fields["line_total"],
        "excluded_text": match.group(2),
        "reason": (
            "Amount candidate agrees with "
            "quantity and unit cost"
        )
    })


# ==============================
# 6. REFINE COLUMN ROWS
# ==============================

def refine_column_rows(rows, columns):

    refined_rows = deepcopy(rows)

    layout = identify_layout(columns)

    for row in refined_rows:

        row["original_fields"] = (
            row["fields"].copy()
        )

        row["refinement_notes"] = []

        row["layout_type"] = layout

        if layout == "delivery_compound":

            refine_quantity(row)

            refine_line_total(row)

    return refined_rows


# ==============================
# 7. TEST
# ==============================

def main():

    sample_rows = [
        {
            "row_id": 8,
            "fields": {
                "quantity": "12 3x1",
                "raw_description": "BATTERY",
                "unit_cost": "365.00",
                "line_total": "1,095.00 00"
            }
        }
    ]

    sample_columns = [
        {"field": "quantity"},
        {"field": "raw_description"},
        {"field": "secondary_description"},
        {"field": "unit_cost"},
        {"field": "line_total"}
    ]

    results = refine_column_rows(
        sample_rows,
        sample_columns
    )

    for row in results:

        print("Original:")
        print(row["original_fields"])

        print("\nRefined:")
        print(row["fields"])

        print("\nDocument row number:")
        print(row.get("document_row_number"))

        print("\nRefinement notes:")
        print(row["refinement_notes"])


if __name__ == "__main__":
    main()

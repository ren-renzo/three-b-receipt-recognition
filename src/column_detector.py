
import json
import re
from pathlib import Path


# ==============================
# 1. PATH CONFIGURATION
# ==============================

ROOT_DIR = Path(__file__).resolve().parent.parent

ROWS_DIR = ROOT_DIR / "outputs" / "rows"
OUTPUT_DIR = ROOT_DIR / "outputs" / "columns"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


# ==============================
# 2. HEADER DEFINITIONS
# ==============================


HEADER_ALIASES = {

    "quantity": {
        "QTY",
        "QUANTITY"
    },

    "unit": {
        "UNIT",
        "UOM"
    },

    "raw_description": {
        "PRODUCT DESCRIPTION",
        "ITEM DESCRIPTION",
        "DESCRIPTION",
        "PARTICULARS",
        "PRODUCT NAME",
        "ITEMS",
        "ARTICLES",
        "ITEM DESCRIPTION NATURE OF SERVICE"
    },

    "location": {
        "LOC",
        "LOCATION"
    },

    "secondary_description": {
        "CHINESENAME",
        "CHINESE NAME"
    },

    "original_price": {
        "SRP"
    },

    "generic_price": {
        "PRICE"
    },

    "discount": {
        "DISCOUNT",
        "DISC"
    },

    "unit_cost": {
        "UNIT PRICE",
        "UNIT COST",
        "U PRICE",
        "UPRICE"
    },

    "line_total": {
        "AMOUNT",
        "EXTENDED",
        "LINE TOTAL",
        "TOTAL PRICE"
    }
}



# ==============================
# 3. NORMALIZE HEADER TEXT
# ==============================

def normalize_header(text):

    text = text.upper().strip()
    text = re.sub(r"[^A-Z0-9 ]", "", text)

    return " ".join(text.split())


def identify_header(text):

    normalized = normalize_header(text)

    for field, aliases in HEADER_ALIASES.items():

        if normalized in aliases:
            return field

    return None


# ==============================
# 4. LOAD GROUPED ROWS
# ==============================

def load_rows(receipt_id):

    path = ROWS_DIR / f"{receipt_id}_rows.json"

    with open(path, "r", encoding="utf-8") as file:
        return json.load(file)


# ==============================
# 5. FIND HEADER ROW
# ==============================


def resolve_header_context(headers):

    resolved = headers.copy()

    if "generic_price" not in resolved:
        return resolved

    price_header = resolved.pop("generic_price")

    # If UNIT PRICE already exists,
    # PRICE represents the original price.
    if "unit_cost" in resolved:

        if "original_price" not in resolved:

            resolved["original_price"] = price_header

        else:

            resolved["secondary_price"] = price_header

    # If there is no explicit UNIT PRICE,
    # PRICE becomes the unit cost candidate.
    else:

        resolved["unit_cost"] = price_header

    return resolved





def find_header_row(rows):

    best_row = None
    best_headers = {}

    required_fields = {
        "quantity",
        "raw_description",
        "line_total"
    }

    for row in rows:

        headers = {}

        for region in row["regions"]:

            field = identify_header(
                region["text"]
            )

            if field is None:
                continue

            headers[field] = {
                "text": region["text"],

                "x_center": region["x_center"],

                "bounding_box": region["bounding_box"]
            }

        # Resolve ambiguous column meanings.
        headers = resolve_header_context(
            headers
        )

        if not required_fields.issubset(
            headers.keys()
        ):
            continue

        if len(headers) > len(best_headers):

            best_row = row
            best_headers = headers

    if best_row is None:

        raise ValueError(
            "No compatible table header detected."
        )

    return best_row, best_headers



# ==============================
# 6. CREATE COLUMN BOUNDARIES
# ==============================

def create_columns(headers):

    sorted_headers = sorted(
        headers.items(),
        key=lambda item: item[1]["x_center"]
    )

    columns = []

    for index, (field, header) in enumerate(
        sorted_headers
    ):

        current_box = header["bounding_box"]

        if index == 0:

            left = 0

        else:

            previous = sorted_headers[index - 1][1]
            previous_box = previous["bounding_box"]

            left = (
                previous_box[2] + current_box[0]
            ) / 2

        if index == len(sorted_headers) - 1:

            right = None

        else:

            next_header = sorted_headers[index + 1][1]
            next_box = next_header["bounding_box"]

            right = (
                current_box[2] + next_box[0]
            ) / 2

        columns.append({
            "field": field,
            "header": header["text"],
            "x_min": left,
            "x_max": right
        })

    # Adjust the boundary between UNIT and DESCRIPTION.
    for index in range(len(columns) - 1):

        current = columns[index]
        following = columns[index + 1]

        if (
            current["field"] == "unit"
            and following["field"] == "raw_description"
        ):

            box = headers["unit"]["bounding_box"]

            header_height = box[3] - box[1]

            boundary = box[2] + (header_height * 0.15)

            current["x_max"] = boundary
            following["x_min"] = boundary

    return columns



# ==============================
# 7. ASSIGN TEXT TO COLUMN
# ==============================

def find_column(region, columns):

    x = region["x_center"]

    for column in columns:

        left = column["x_min"]
        right = column["x_max"]

        if x >= left and (
            right is None or x < right
        ):

            return column["field"]

    return None


# ==============================
# 8. IDENTIFY TABLE END
# ==============================

def is_footer(row):

    footer_patterns = [
        r"^#\s*OF\s*ITEMS\b",
        r"^#\s*OF\s*LINES\b",
        r"^SUBTOTAL\b",
        r"^TOTAL\s*:",
        r"^PAYMENT\b",
        r"^BALANCE\b",
        r"^NET\s*TOTAL\b"
    ]

    for region in row["regions"]:

        text = region["text"].strip().upper()

        for pattern in footer_patterns:

            if re.search(pattern, text):
                return True

    return False


# ==============================
# 9. ASSIGN ROW FIELDS
# ==============================

def assign_columns(rows, header_row, columns):

    table_rows = []

    for row in rows:

        if row["row_id"] <= header_row["row_id"]:
            continue

        if is_footer(row):
            break

        fields = {}
        source_regions = {}

        for region in row["regions"]:

            field = find_column(region, columns)

            if field is None:
                continue

            fields.setdefault(field, [])
            source_regions.setdefault(field, [])

            fields[field].append(region["text"])

            source_regions[field].append(
                region["region_id"]
            )

        combined_fields = {
            field: " ".join(values)
            for field, values in fields.items()
        }

        table_rows.append({
            "row_id": row["row_id"],
            "y_center": row["y_center"],
            "fields": combined_fields,
            "source_regions": source_regions
        })

    return table_rows


# ==============================
# 10. SAVE RESULTS
# ==============================

def save_results(
    receipt_id,
    header_row,
    columns,
    table_rows
):

    output = {
        "receipt_id": receipt_id,
        "header_row_id": header_row["row_id"],
        "total_columns": len(columns),
        "columns": columns,
        "total_table_rows": len(table_rows),
        "rows": table_rows
    }

    path = OUTPUT_DIR / f"{receipt_id}_columns.json"

    with open(path, "w", encoding="utf-8") as file:

        json.dump(
            output,
            file,
            indent=4,
            ensure_ascii=False
        )

    print(f"\nSaved to: {path}")


# ==============================
# 11. DISPLAY RESULTS
# ==============================

def display_results(columns, table_rows):

    print("\n" + "=" * 70)
    print("DETECTED COLUMNS")
    print("=" * 70)

    for column in columns:

        print(
            f"{column['field']:20} | "
            f"{column['x_min']} - "
            f"{column['x_max']}"
        )

    print("\n" + "=" * 70)
    print("STRUCTURED TABLE ROWS")
    print("=" * 70)

    for row in table_rows:

        print(f"\nROW {row['row_id']}")

        for field, value in row["fields"].items():

            print(f"  {field:20}: {value}")


# ==============================
# 12. MAIN PROGRAM
# ==============================

def main():

    receipt_id = "receipt_001"

    data = load_rows(receipt_id)

    header_row, headers = find_header_row(
        data["rows"]
    )

    columns = create_columns(headers)

    table_rows = assign_columns(
        data["rows"],
        header_row,
        columns
    )

    save_results(
        receipt_id,
        header_row,
        columns,
        table_rows
    )

    display_results(columns, table_rows)


if __name__ == "__main__":
    main()

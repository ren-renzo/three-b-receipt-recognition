
import re


# ==============================
# 1. WHITESPACE NORMALIZATION
# ==============================

def normalize_whitespace(text):

    return " ".join(text.split())


# ==============================
# 2. PARENTHESIS SPACING
# ==============================

def normalize_parentheses(text):

    # Example: BUSINESS(RED) -> BUSINESS (RED)
    text = re.sub(
        r"(?<=[A-Za-z0-9])\(",
        " (",
        text
    )

    # Example: (RED)1LITER -> (RED) 1LITER
    text = re.sub(
        r"\)(?=[A-Za-z0-9])",
        ") ",
        text
    )

    return text


# ==============================
# 3. NORMALIZE DESCRIPTION
# ==============================

def normalize_product_description(text):

    if not text:
        return None

    original = text

    text = normalize_whitespace(text)

    text = normalize_parentheses(text)

    text = normalize_whitespace(text)

    # Ensure that no non-whitespace characters
    # were changed during normalization.
    original_compact = re.sub(
        r"\s+", "", original
    )

    normalized_compact = re.sub(
        r"\s+", "", text
    )

    if original_compact != normalized_compact:

        return normalize_whitespace(original)

    return text


# ==============================
# 4. INITIAL TEST
# ==============================

if __name__ == "__main__":

    samples = [
        "CAM TENSIONER (ADJUSTER TENSIONER)MK",
        "OIL-YAMALUBE BUSINESS(RED)1LITER",
        "OIL-SUZUKI ECSTAR R500010W-40(MA)",
        "INTERIOR/TUBE-MC-LEO275X18",
        "OIL SEAL 100X80X14"
    ]

    for sample in samples:

        normalized = normalize_product_description(
            sample
        )

        print(f"Original   : {sample}")
        print(f"Normalized : {normalized}")
        print("-" * 60)

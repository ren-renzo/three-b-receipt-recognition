import re

UNIT_ALIASES = {
    "PC": "PC", "PCS": "PC", "PIECE": "PC", "PIECES": "PC",
    "SET": "SET", "SETS": "SET", "BOX": "BOX", "BOXES": "BOX",
    "CARTON": "CARTON", "CARTONS": "CARTON", "CTN": "CARTON",
    "PAIR": "PAIR", "PAIRS": "PAIR", "PACK": "PACK", "PACKS": "PACK",
    "PK": "PACK", "DOZEN": "DOZEN", "DZ": "DOZEN"
}


def normalize_unit(value):
    return UNIT_ALIASES.get(str(value).strip().upper()) if value else None


def create_result(value):
    return {
        "raw_quantity": value, "quantity": None, "unit": None,
        "compound_factor": None, "units_per_package": None,
        "stock_quantity": None, "format": "unknown", "warnings": [],
        "requires_review": False, "supplier_rule_applied": False
    }


def parse_purchase_quantity(value, separate_unit=None, quantity_rules=None):
    result = create_result(value)
    warnings = result["warnings"]
    if value is None or not str(value).strip():
        warnings.append("Missing quantity" if value is None else "Empty quantity")
        result["requires_review"] = True
        return result
    text = str(value).strip().upper().replace("×", "X")
    if re.fullmatch(r"[0-9]+", text):
        result.update(quantity=int(text), format="integer")
    elif match := re.fullmatch(r"([0-9]+)\s*X\s*([0-9]+)", text):
        result.update(quantity=int(match[1]), compound_factor=int(match[2]), format="compound")
        warnings.append("Confirm supplier compound quantity notation")
    elif match := re.fullmatch(r"([0-9]+)\s*([A-Z]+)", text):
        result.update(quantity=int(match[1]), unit=normalize_unit(match[2]), format="quantity_with_unit")
        if result["unit"] is None:
            warnings.append(f"Unknown unit: {match[2]}")
    elif match := re.fullmatch(r"([0-9]+)\s*([A-Z][A-Z0-9]*)", text):
        result.update(quantity=int(match[1]), format="suspected_ocr_error")
        warnings.append(f"Unrecognized unit text: {match[2]}")
    else:
        warnings.append(f"Unsupported quantity format: {text}")
    if separate_unit:
        normalized_separate = normalize_unit(separate_unit)
        if normalized_separate is None:
            warnings.append(f"Unknown separate unit: {separate_unit}")
        elif result["unit"] is None:
            result["unit"] = normalized_separate
        elif result["unit"] != normalized_separate:
            warnings.append("Conflicting purchase units")
    quantity = result["quantity"]
    if quantity is not None and quantity <= 0:
        result["quantity"] = None
        warnings.append("Quantity must be positive")
    factor = result["compound_factor"]
    if factor is not None and factor <= 0:
        warnings.append("Compound factor must be positive")

    # Only the owner-confirmed x1 interpretation is supported.
    rules = quantity_rules or {}
    confirmed = (
        rules.get("interpretation_confirmed") is True
        and rules.get("format") == "compound"
        and factor == 1 and 1 in rules.get("confirmed_multipliers", [])
        and normalize_unit(rules.get("default_unit")) == "PC"
        and result["format"] == "compound" and result["quantity"] is not None
    )
    if confirmed:
        if separate_unit and normalize_unit(separate_unit) != "PC":
            warnings.append("Separate unit conflicts with confirmed supplier quantity rule")
        else:
            result.update(unit="PC", units_per_package=1,
                          stock_quantity=result["quantity"], supplier_rule_applied=True)
            warnings.remove("Confirm supplier compound quantity notation")
    if result["unit"] is None:
        warnings.append("Missing or unrecognized purchase unit")
    result["requires_review"] = bool(warnings)
    return result


def main():
    rules = {"format": "compound", "interpretation_confirmed": True,
             "confirmed_multipliers": [1], "default_unit": "PC"}
    cases = [
        ("3x1", None, rules, 3, "PC", 3, False),
        ("6x1", None, rules, 6, "PC", 6, False),
        ("13x1", None, rules, 13, "PC", 13, False),
        ("10×1", None, rules, 10, "PC", 10, False),
        ("4 X 1", "PCS", rules, 4, "PC", 4, False),
        ("3x1", None, None, 3, None, None, True),
        ("2x12", None, rules, 2, None, None, True),
        ("2x24", None, rules, 2, None, None, True),
        ("3x1", "BOX", rules, 3, "BOX", None, True),
        ("3x1", "???", rules, 3, None, None, True),
        ("0x1", None, rules, None, None, None, True),
        ("3x0", None, rules, 3, None, None, True),
        ("10PCS", None, rules, 10, "PC", None, False),
        ("20PC5", None, rules, 20, None, None, True),
        ("5 pes", None, None, 5, None, None, True),
        ("2 CARTON", None, rules, 2, "CARTON", None, False),
        ("50", "PC", None, 50, "PC", None, False),
        ("0", "PC", None, None, "PC", None, True),
        ("ABC", None, None, None, None, None, True),
        (None, None, None, None, None, None, True),
        ("2 SET", None, rules, 2, "SET", None, False),
        ("3x1", None, {**rules, "interpretation_confirmed": False}, 3, None, None, True),
    ]
    passed = 0
    for value, unit, config, *expected in cases:
        result = parse_purchase_quantity(value, unit, config)
        actual = [result[k] for k in ("quantity", "unit", "stock_quantity", "requires_review")]
        ok = actual == expected
        passed += ok
        print(f"{value!s:10} | {unit!s:6} | {actual} | {'PASSED' if ok else 'FAILED'}")
        if not ok:
            print("Expected:", expected)
    print(f"Passed: {passed}/{len(cases)}")
    if passed != len(cases):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
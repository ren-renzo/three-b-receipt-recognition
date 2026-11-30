"""Store immutable catalog snapshots and adapt them to the existing ranker."""
from catalog_loader import REQUIRED_COLUMNS, create_product, load_catalog, validate_catalog
from candidate_ranker import prepare_catalog
from owner_feedback.repository import digest
from supplier_code_extractor import load_supplier_profiles
from vocabulary_builder import load_vocabulary, normalize_vocabulary

from .config import ServiceError


def check(products):
    fatal, warnings = validate_catalog(products)
    for key in ("sku", "barcode"):
        raw = [row[key].casefold() for row in products]
        if len(set(raw)) != len(raw):
            fatal.append("duplicate " + key)
    if fatal:
        raise ServiceError(422, "invalid_or_duplicate_catalog_product")
    return products, warnings


def baseline():
    products, errors = load_catalog()
    if errors:
        raise ValueError("Invalid baseline catalog")
    return check(products)[0]


def snapshot(rows):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 30_000:
        raise ServiceError(422, "invalid_catalog")
    import re
    products = []
    for row in rows:
        if (not isinstance(row, dict) or row.keys() != REQUIRED_COLUMNS
                or any(value is not None and (not isinstance(value, str) or len(value) > 1024)
                       for value in row.values())
                or not isinstance(row["product_id"], str)
                or not re.fullmatch("[1-9][0-9]{0,29}", row["product_id"])):
            raise ServiceError(422, "invalid_catalog_product")
        try:
            products.append(create_product(row))
        except ValueError as error:
            raise ServiceError(422, "invalid_catalog_product") from error
    return check(sorted(products, key=lambda p: p["product_id"]))[0]


def version(products):
    return digest(sorted(products, key=lambda p: p["product_id"]))


def context(products):
    products, warnings = check(products)
    vocabulary = normalize_vocabulary(load_vocabulary())
    return prepare_catalog(products, vocabulary), vocabulary, load_supplier_profiles(), warnings

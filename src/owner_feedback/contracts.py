"""Validate typed Phase 12 decisions and adapt Phase 11.7 review requests."""
import re
from functools import lru_cache

from jsonschema import Draft202012Validator

from quantity_parser import normalize_unit
from receipt_io import ROOT, read_json
from receipt_values import money
from owner_feedback.repository import FeedbackError

ID = re.compile('[A-Za-z0-9][A-Za-z0-9._-]{0,127}')
HEX24 = re.compile('[a-f0-9]{24}')
SHA256 = re.compile('[a-f0-9]{64}')
LAYOUTS = {'tabular', 'delivery_receipt', 'quotation', 'thermal_two_line', 'complex_sales_invoice',
           'handwritten_order_slip', 'unsupported'}
PRICE_BASIS = {'per_piece', 'per_purchase_unit', 'unverified'}
COUNT_FIELDS = {'total_quantity', 'item_count'}
FOOTER_LITERALS = {'payment_method'}
FOOTER_AMOUNTS = {
    'subtotal', 'sales_excluding_vat', 'discount', 'net_sales', 'plus_vat_amount', 'amount_due',
    'cash_tendered', 'total_paid', 'change', 'vatable_sales', 'vat_exempt_sales', 'vat_zero_rated_sales',
    'vat_amount',
}
TRANSACTION_FIELDS = {'quantity', 'unit', 'unit_cost', 'line_total', 'discount', 'original_price', 'discount_basis'}
PACKAGE_FIELDS = {'units_per_package', 'stock_quantity', 'cost_basis', 'package_quantity'}
IDENTITY_FIELDS = {'description', 'catalog_product_id', 'exact_transcription'}
REVIEW_FIELDS = {
    'product_identity': IDENTITY_FIELDS,
    'transaction_fields': TRANSACTION_FIELDS,
    'package_conversion': PACKAGE_FIELDS,
    'return': IDENTITY_FIELDS | TRANSACTION_FIELDS | PACKAGE_FIELDS,
    'footer_value': COUNT_FIELDS | FOOTER_AMOUNTS | FOOTER_LITERALS,
    'orientation': {'orientation'},
    'handwriting': {'transcription', 'record', 'transcription_disposition'},
    'unresolved_row': {'row', 'record'},
    'unresolved_return': {'row', 'record'},
    'missing_product': {'record'},
    'missing_return': {'record'},
    'receipt_layout': {'layout'},
    'receipt_supplier': {'supplier_profile'},
    'receipt_completeness': {'inspection_complete'},
}
SUPPLIER_TOPICS = {'code_placement', 'quantity_notation', 'package_conversion', 'purchase_unit',
                   'price_basis', 'discount_basis', 'terminology', 'column_semantics', 'footer_convention'}


def identifier(value, name, pattern=ID):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise FeedbackError(f'Invalid {name}')
    return value


def text(value, name, limit=4096):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or '\x00' in value:
        raise FeedbackError(f'Invalid {name}')
    return value


def whole(value, field, minimum=1):
    if type(value) is not int or not minimum <= value <= 1_000_000_000:
        raise FeedbackError(f'{field} must be an integer in range')
    return value


def amount(value, field):
    # Reject floats and locale-dependent parsing in owner submissions.
    if not isinstance(value, str) or len(value) > 32 or not re.fullmatch(r'[0-9]+\.[0-9]{2}', value):
        raise FeedbackError(f'{field} must be a nonnegative decimal string with two fractional digits')
    return format(money(value), '.2f')


@lru_cache
def schema_validator(name):
    path = ROOT / 'schemas' / name
    return Draft202012Validator(read_json(path))


def validate_schema(name, value):
    error = next(schema_validator(name).iter_errors(value), None)
    if error:
        location = '/'.join(str(piece) for piece in error.absolute_path)
        # Validation errors can contain the receipt or document itself.
        raise FeedbackError(f'Invalid {name} at {location or "root"} ({error.validator})')


def validate_supplier_observation(value):
    if not isinstance(value, dict) or set(value) != {'topic', 'value'} or value['topic'] not in SUPPLIER_TOPICS:
        raise FeedbackError('Unknown supplier rule topic or fields')
    topic, rule = value['topic'], value['value']
    if topic == 'package_conversion':
        if not isinstance(rule, dict) or set(rule) != {'purchase_unit', 'stock_unit', 'units_per_package', 'catalog_product_id'}:
            raise FeedbackError('Package conversion requires explicit product, unit and count scope')
        if rule['purchase_unit'] not in {'BOX', 'SET', 'CARTON', 'PACK', 'PAIR', 'DOZEN'} or rule['stock_unit'] != 'PC':
            raise FeedbackError('Unsupported package conversion units')
        whole(rule['units_per_package'], 'units_per_package')
        identifier(rule['catalog_product_id'], 'catalog_product_id')
    elif topic in {'code_placement', 'price_basis', 'discount_basis', 'quantity_notation', 'purchase_unit'}:
        choices = {
            'code_placement': {'prefix', 'suffix', 'separate_column', 'none'},
            'price_basis': PRICE_BASIS - {'unverified'},
            'discount_basis': {'fixed_amount', 'percentage', 'included_in_cost', 'none'},
            'quantity_notation': {'compound', 'integer', 'quantity_with_unit'},
        }
        if not isinstance(rule, str) or (normalize_unit(rule) != rule if topic == 'purchase_unit'
                                         else rule not in choices[topic]):
            raise FeedbackError(f'Invalid {topic} observation')
    else:
        # Store typed terminology and semantics as explicit mappings.
        if not isinstance(rule, dict) or set(rule) != {'source', 'meaning'}:
            raise FeedbackError(f'{topic} requires source and meaning')
        for field in ('source', 'meaning'):
            text(rule[field], f'{topic}.{field}', 256)
            if re.search(r'\d[.,]\d{2}\b', rule[field]):
                raise FeedbackError('Historical monetary values cannot define general supplier rules')
    return value


def validate_value(field, value):
    if field == 'inspection_complete':
        if (not isinstance(value, dict) or set(value) != {'missed_rows_inspected', 'return_sections_inspected'}
                or any(flag is not True for flag in value.values())):
            raise FeedbackError('Inspect missed rows and return sections before confirming completeness')
        return value
    if field == 'supplier_profile':
        from supplier_code_extractor import load_supplier_profiles

        if not isinstance(value, str) or value not in load_supplier_profiles():
            raise FeedbackError('Unknown supplier profile')
        return value
    if field in {'quantity', 'units_per_package', 'package_quantity', 'stock_quantity'} | COUNT_FIELDS:
        return whole(value, field, minimum=0 if field in COUNT_FIELDS else 1)
    if field in {'unit_cost', 'line_total', 'discount', 'original_price'} | FOOTER_AMOUNTS:
        return amount(value, field)
    if field == 'unit':
        if not isinstance(value, str) or normalize_unit(value) != value:
            raise FeedbackError('Use a canonical purchase unit, such as PC, BOX, CARTON or SET')
        return value
    if field == 'catalog_product_id':
        return identifier(value, field)
    if field in {'description', 'exact_transcription', 'transcription', 'payment_method'}:
        return text(value, field)
    if field == 'orientation' and type(value) is int and value in {0, 90, 180, 270}:
        return value
    if field == 'discount_basis' and isinstance(value, str) and value in {'fixed_amount', 'included_in_cost'}:
        return value
    if field == 'cost_basis' and isinstance(value, str) and value in PRICE_BASIS:
        return value
    if field == 'transcription_disposition' and value == 'non_transaction':
        return value
    if field == 'layout' and isinstance(value, str) and value in LAYOUTS:
        return value
    if field in {'row', 'record'}:
        return validate_record(value)
    raise FeedbackError(f'Invalid value for {field}')


def validate_record(value):
    permitted = {'transaction_type', 'description', 'catalog_product_id'} | TRANSACTION_FIELDS | PACKAGE_FIELDS
    required = {'transaction_type', 'description', 'quantity', 'unit', 'unit_cost', 'line_total'}
    if not isinstance(value, dict) or not required <= set(value) <= permitted:
        raise FeedbackError('Manual record requires transaction_type, description, quantity, unit, unit_cost and line_total')
    if value['transaction_type'] not in ('purchase', 'return'):
        raise FeedbackError('Invalid manual transaction type')
    return {field: validate_value(field, entry) if field != 'transaction_type' else entry
            for field, entry in value.items()}


def validate_request(request, receipt_id):
    if not isinstance(request, dict):
        raise FeedbackError('Review request must be an object')
    validate_schema('registered_review_schema.json', request)
    if request['receipt_id'] != receipt_id:
        raise FeedbackError('Review request receipt does not match extraction')
    if not set(request['fields']) <= REVIEW_FIELDS[request['kind']]:
        raise FeedbackError('Request contains fields outside its review kind')

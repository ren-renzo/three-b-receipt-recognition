"""Conservative financial and stock interpretation for extracted receipt rows."""
from decimal import Decimal

from receipt_values import amount_string, money

PACKAGE_UNITS = frozenset({'BOX', 'CARTON', 'SET', 'PACK', 'PAIR', 'DOZEN'})
MONEY_FIELDS = ('unit_cost', 'line_total')


def package_fields(record):
    unit = record.get('unit')
    qty = record.get('quantity')
    purchase = record.get('transaction_type') == 'purchase'
    packaged = unit in PACKAGE_UNITS
    verified_rule = (record.get('supplier_quantity_rule_applied') is True
                     and unit == 'PC' and record.get('units_per_package') == 1
                     and record.get('stock_quantity') == qty)
    return {
        'package_quantity': qty if packaged else None,
        'suggested_package_quantity': record.get('suggested_quantity') if packaged else None,
        'stock_quantity': (qty if verified_rule else record.get('stock_quantity'))
                          if purchase and unit == 'PC' and qty is not None
                          and record.get('stock_quantity') == qty else None,
        'cost_basis': 'per_piece' if unit == 'PC' else 'unverified',
        'stock_conversion': 'verified_supplier_rule' if purchase and verified_rule else
                            'direct_piece' if purchase and unit == 'PC' and qty is not None
                            and record.get('stock_quantity') == qty else
                            'requires_confirmation' if purchase and packaged else 'unavailable',
    }


def validate_transaction(record, footer_or_invoice_adjustment_unverified=False):
    """Reconcile direct field readings and retain the assumptions behind each check."""
    qty = record.get('quantity')
    cost, total = (money(record.get(field) or '') for field in MONEY_FIELDS)
    discount = money(record.get('discount') or '')
    gross = cost * qty if cost is not None and qty is not None else None
    known_basis = record.get('cost_basis') == 'per_piece'
    # A column titled discount does not establish amount versus percentage,
    # or whether the OCR unit cost already includes it.
    adjustment_unknown = (footer_or_invoice_adjustment_unverified or discount not in (None, Decimal(0)))
    if gross is None or total is None:
        status = 'insufficient_observed_fields'
    elif adjustment_unknown:
        status = 'adjustment_unverified'
    elif not known_basis:
        status = 'consistent_under_assumption' if gross == total else 'price_basis_unverified'
    else:
        status = 'consistent' if gross == total else 'mismatch'
    return {
        'status': status,
        'observed': {field: record.get(field) for field in ('quantity', *MONEY_FIELDS)},
        'suggested': {field: record.get(f'suggested_{field}') for field in ('quantity', *MONEY_FIELDS)},
        'computed_transaction_amount': amount_string(gross) if known_basis and not adjustment_unknown else None,
        'gross_assuming_purchase_unit_basis': amount_string(gross),
        'observed_line_minus_assumed_gross': amount_string(total - gross) if total is not None and gross is not None else None,
        'cost_basis': record.get('cost_basis', 'unverified'),
        'source_region_ids': record.get('source_regions', {}),
        'requires_owner_confirmation': True,
    }

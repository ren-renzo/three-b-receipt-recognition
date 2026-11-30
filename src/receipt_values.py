"""Strict OCR number parsing and separately retained punctuation suggestions."""
import re
from decimal import Decimal

MONEY = re.compile(r'[+-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)\.[0-9]{2}')
MISPLACED_GROUPING = re.compile(r'[+-]?[0-9]{1,3}(?:\.[0-9]{3})+\.[0-9]{2}')


def money(text):
    return Decimal(text.replace(',', '')) if isinstance(text, str) and MONEY.fullmatch(text) else None


def money_suggestion(text):
    if isinstance(text, str) and MISPLACED_GROUPING.fullmatch(text):
        return Decimal(text.replace('.', '', text.count('.') - 1))
    return None


def amount_string(amount):
    return format(amount, '.2f') if amount is not None else None

"""Receipt file IO, including reproducible source fingerprints."""
import hashlib
import json
import os
import tempfile
from pathlib import Path
from decimal import Decimal

ROOT = Path(__file__).resolve().parent.parent


def reject_constant(value):
    raise ValueError(f'Non-finite JSON value: {value}')


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'), parse_constant=reject_constant)


def encode_value(value):
    if isinstance(value, Decimal) and value.is_finite():
        return str(value)
    raise TypeError(f'Cannot serialize {type(value).__name__}')


def file_digest(path):
    with Path(path).open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as output:
            temp = Path(output.name)
            json.dump(value, output, indent=2, ensure_ascii=False, allow_nan=False, default=encode_value)
            output.write('\n')
        os.replace(temp, path)
        temp = None
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)

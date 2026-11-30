"""Read verified ground truth only after the annotation-free prediction stage."""
from evaluate_phase11 import LAYOUTS
from phase13_eval.dataset import validate_schema
from phase13_eval.freeze import probe_file
from quantity_parser import normalize_unit
from receipt_io import ROOT, read_json

LEGACY_FOOTER = {
    'total_lines': 'item_count', 'total_quantity': 'total_quantity', 'subtotal': 'subtotal',
    'page_subtotal': 'page_subtotal', 'receipt_total': 'amount_due', 'discount': 'discount',
    'net_sales': 'net_sales', 'vat_amount': 'vat_amount', 'payments': 'total_paid',
    'change': 'change', 'sales_excluding_vat': 'sales_excluding_vat',
    'plus_vat_amount': 'plus_vat_amount', 'vatable_sales': 'vatable_sales',
    'vat_exempt_sales': 'vat_exempt_sales', 'vat_zero_rated_sales': 'vat_zero_rated_sales',
    'payment_method': 'payment_method',
}
FOOTER_COUNTS = {'item_count', 'total_quantity'}
FOOTER_AMOUNT_FIELDS = set(LEGACY_FOOTER.values()) - FOOTER_COUNTS - {'payment_method'}
FIELDS = ('quantity', 'unit', 'unit_cost', 'line_total', 'discount', 'package_quantity',
          'units_per_package', 'cost_basis', 'stock_quantity')
ATTRIBUTES = ('product_type', 'brand', 'compatibility', 'product_model', 'bearing_code', 'battery_model',
              'sprocket', 'dimensions', 'volume', 'position', 'variant', 'packaging')


def check_rows(annotation, catalog_ids, strict):
    for section in ('items', 'returns'):
        rows = annotation.get(section, [])
        ids = [row['row_id'] for row in rows]
        if len(ids) != len(set(ids)) or strict and ids != sorted(ids):
            raise ValueError('Ground truth row IDs must be unique and ordered for a registered annotation')
        for row in rows:
            if strict:
                for key in ('row_id', 'quantity', 'package_quantity', 'units_per_package', 'stock_quantity'):
                    if row.get(key) is not None and type(row[key]) is not int:
                        raise ValueError(f'{key} must be a JSON integer in ground truth')
                if row.get('supplier_code') is not None and 'supplier_code' in row.get('verified_absent', []):
                    raise ValueError('Supplier code is simultaneously present and verified absent')
            if row.get('unit') is not None and normalize_unit(row['unit']) is None and strict:
                raise ValueError('Unrecognized purchase unit in verified annotation')
            cid = row.get('catalog_product_id')
            if cid is not None and str(cid) not in catalog_ids:
                raise ValueError('Verified catalog ID is absent from frozen catalog')
            if row.get('classification') == 'EXISTING' and cid is None:
                raise ValueError('EXISTING ground truth requires a verified catalog ID')
            if row.get('classification') == 'NEW' and cid is not None:
                raise ValueError('NEW classification contradicts the verified catalog ID')


def adapt_legacy(value):
    layout = LAYOUTS.get(value['document_type'])
    if value['document_type'] == 'unknown':
        layout = 'unsupported'
    elif value['document_type'] == 'sales_invoice':
        layout = 'thermal_two_line' if 'vatable_sales' in value else 'complex_sales_invoice'

    def adapt(row):
        return {
            'row_id': row['row_id'], 'visible_description': row.get('raw_description'),
            'literal_specification': row.get('specification'), 'supplier_code': row.get('supplier_code'),
            **{name: row.get(name) for name in FIELDS},
        }

    return {
        'receipt_id': value['receipt_id'], 'document_id': value.get('document_number'),
        'supplier': value.get('supplier'), 'document_type': value['document_type'],
        'expected_layout': layout, 'expected_ambiguous': None,
        'items': [adapt(row) for row in value['items']],
        'returns': [adapt(row) for row in value.get('returns', [])],
        'footer': {label: value[key] for key, label in LEGACY_FOOTER.items()
                   if value.get(key) is not None},
    }


def load_ground_truth(entry, catalog_ids):
    legacy = entry['category'] in {'reserved', 'development'}
    path = ROOT / ('dataset/annotations/' + entry['receipt_id'] + '.json' if legacy else entry['annotation'])
    annotation = read_json(path)
    validate_schema('annotation_schema.json' if legacy else 'evaluation_annotation_schema.json', annotation)
    if annotation['receipt_id'] != entry['receipt_id'] or annotation['verified'] is not True:
        raise ValueError('Annotation is unverified or belongs to a different receipt')
    if legacy:
        for source_key in ('image', 'processed_image'):
            if entry.get(source_key):
                a = annotation['filename'].casefold()
                b = entry[source_key]['path'].replace('\\', '/').rsplit('/', 1)[-1].casefold()
                if a not in {b, b + '.png'}:
                    raise ValueError('Verified annotation filename does not match registered source')
        value = adapt_legacy(annotation)
    else:
        if not annotation['verified_by'] or not annotation['verified_by'].strip():
            raise ValueError('Verified ground truth requires a verifier')
        if (annotation['image_sha256'] != entry['image']['sha256'] or
                any(annotation[key] != entry[key] for key in ('document_id', 'document_group'))):
            raise ValueError('Ground truth source image or document identity does not match registration')
        allowed = FOOTER_AMOUNT_FIELDS | FOOTER_COUNTS | {'payment_method'}
        for key, item in (annotation.get('footer') or {}).items():
            if key not in allowed:
                raise ValueError('Unknown verified footer field')
            if item is not None:
                from receipt_values import money
                if key in FOOTER_AMOUNT_FIELDS and money(item) is None:
                    raise ValueError('Verified footer amounts must be decimal strings')
                if key in FOOTER_COUNTS and type(item) is not int:
                    raise ValueError('Verified footer counts must be integers')
                if key == 'payment_method' and not isinstance(item, str):
                    raise ValueError('Verified payment method must be text')
        value = annotation
    check_rows(value, catalog_ids, strict=not legacy)
    value = dict(value, document_group=entry['document_group'])
    row_counts = {section: {name: sum(row.get(name) is not None for row in value[section])
                            for name in ('visible_description', 'normalized_identity', 'catalog_product_id', 'classification',
                                         *FIELDS, 'attributes', 'supplier_code')}
                  for section in ('items', 'returns')}
    provenance = {'file': probe_file(path), 'format': 'legacy_verified' if legacy else 'phase13_verified',
                  'applicable_row_fields': row_counts, 'document_number': value.get('document_id') if legacy else None}
    return value, provenance

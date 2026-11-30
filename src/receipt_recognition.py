"""Apply shared product recognition while retaining extraction review state."""
from pathlib import Path

from ocr_candidate_selector import select_retry
from receipt_io import ROOT, file_digest, read_json

RETRY_DIR = ROOT / "outputs" / "description_retry"


def evaluate_item(item, prepared, vocabulary, profiles, profile, retry=None,
                  learned_knowledge=None, layout=None):
    raw = item.get('raw_description') or ''
    description = item.get('suggested_description') or raw
    result, retry_audit = select_retry(item, retry, prepared, vocabulary, profiles, profile)
    # Upstream suggestions may themselves contain recognition changes.
    # Do not promote uncertain rows to import-ready products.
    reasons = []
    learned_proof = None
    if learned_knowledge and not retry_audit['changed']:
        from owner_feedback.runtime import apply_learned

        result, learned_proof = apply_learned(item, result, learned_knowledge, prepared, vocabulary,
                                             profiles, profile, layout)
        if learned_proof:
            reasons.append('Learned suggestion requires owner verification')
    if retry_audit['changed']:
        reasons.append('Alternative OCR candidate requires verification')
    if description != raw:
        reasons.append('Upstream description suggestion requires verification')
    if item.get('warnings') or item.get('quantity_warnings') or item.get('status') == 'needs_review':
        reasons.append('Upstream extraction requires review')
    for field in ('quantity', 'unit_cost', 'line_total'):
        if item.get(field) is None:
            reasons.append(f'Missing {field}')
    status = 'REVIEW' if reasons else result['classification']
    return {
        'row_id': item.get('row_id'),
        'product_name': result['matching_description'],
        'quantity': item.get('quantity'),
        'unit': item.get('unit'),
        'unit_cost': item.get('unit_cost'),
        'line_total': item.get('line_total'),
        'classification': status,
        'identity_classification': result['classification'],
        'matched_product_id': result['matched_product_id'] if status == 'EXISTING' else None,
        'suggested_product_id': result['matched_product_id'] or retry_audit.get('suggested_product_id'),
        'reason': '; '.join(reasons) if reasons else result['reason'],
        'requires_owner_confirmation': True,
        'debug': {'source_item': item, 'classification_result': result, 'ocr_retry': retry_audit},
        **({'learned_suggestion': learned_proof} if learned_proof else {}),
    }


def load_retry_index(receipt_id, data, retry_dir=RETRY_DIR):
    directory = Path(retry_dir).resolve()
    path = (directory / f'{receipt_id}_description_retry.json').resolve()
    if path.parent != directory:
        raise ValueError('Invalid receipt ID for cached retry lookup')
    if not path.exists():
        return {}
    retry = read_json(path)
    def source_path(path_value):
        if path_value is not None and not isinstance(path_value, str):
            raise ValueError(f'Invalid source path in retry evidence: {path}')
        return (ROOT / path_value).resolve() if path_value else None

    if (not isinstance(retry, dict) or retry.get('receipt_id') != receipt_id or
            any(source_path(retry.get(key)) != source_path(data.get(key))
                for key in ('ocr_source', 'image_path'))):
        raise ValueError(f'Retry source mismatch: {path}; regenerate or omit cached retry evidence')
    for digest_key, path_key in [('ocr_sha256', 'ocr_source'), ('image_sha256', 'image_path')]:
        if retry.get(digest_key) and (not data.get(path_key)
                                      or retry[digest_key] != file_digest(source_path(data[path_key]))):
            raise ValueError(f'Retry evidence is stale: {path} ({path_key} changed)')
    return index_retry_products(receipt_id, retry)


def index_retry_products(receipt_id, retry):
    index = {}
    products = retry.get('products')
    if not isinstance(products, list):
        raise ValueError(f'Missing retry products list for {receipt_id}')
    for product in products:
        if not isinstance(product, dict):
            raise ValueError(f'Invalid retry product for {receipt_id}')
        if product.get('transaction_type') != 'purchase':
            continue
        key = product.get('product_id')
        if type(key) is not int or key <= 0:
            raise ValueError(f'Invalid retry row ID for {receipt_id}')
        if key in index:
            raise ValueError(f'Duplicate retry product: {receipt_id}/{key}')
        index[key] = product
    return index

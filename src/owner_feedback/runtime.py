"""Apply a validated knowledge snapshot as conservative recognition evidence."""
from catalog_loader import normalize_text
from owner_feedback.knowledge import identity_issues
from product_classifier import classify_product


def apply_learned(item, baseline, snapshot, prepared, vocabulary, profiles, supplier_profile, layout):
    if not snapshot:
        return baseline, None
    observed = normalize_text(item.get('raw_description') or '')
    rules = [
        entry for entry in snapshot['rules'] if entry['rule']['kind'] in {'product_alias', 'contextual_ocr'}
        and entry['rule']['supplier_profile'] == supplier_profile and entry['rule']['layout'] == layout
        and entry['rule']['observed'] == observed
    ]
    if len(rules) != 1:
        return baseline, None
    entry = rules[0]
    rule = entry['rule']
    if (item.get('suggested_description') and normalize_text(item['suggested_description']) != observed
            and normalize_text(item['suggested_description']) != normalize_text(rule['replacement'])):
        return baseline, None
    if identity_issues(observed, rule['replacement'], vocabulary):
        return baseline, None
    result = classify_product(rule['replacement'], prepared, vocabulary, supplier_profile=supplier_profile,
                              supplier_profiles=profiles)
    if rule['kind'] == 'product_alias':
        catalog_id = rule['catalog_product_id']
        # Require the existing ranker to endorse the same catalog identity.
        if str(result['matched_product_id']) != catalog_id:
            return baseline, None
        original_target = next((c for c in baseline['ranking']['all_candidates']
                                if str(c['product_id']) == catalog_id), None)
        if original_target is None or original_target['blocked_by_conflict']:
            return baseline, None
    proof = {
        'version_id': snapshot['version_id'], 'candidate_id': entry['candidate_id'],
        'kind': rule['kind'], 'observed': observed, 'suggested_description': result['matching_description'],
        'baseline_description': baseline['matching_description'],
        'suggested_catalog_id': rule.get('catalog_product_id'),
        'supporting_event_ids': [source['event_id'] for source in entry['support']],
        'requires_owner_confirmation': True,
    }
    return result, proof

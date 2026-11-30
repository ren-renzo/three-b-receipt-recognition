"""Conservative retry selection. No annotations, OCR reruns or inventory writes."""
import math
import re
from collections import Counter
from catalog_loader import compact_text
from product_classifier import classify_product


def evidence(result):
    ranking = result['ranking']
    attrs = ranking['receipt_attributes']
    best = ranking.get('best_candidate') or {}
    exact = bool(best.get('exact_compact_match') and not best.get('blocked_by_conflict')
                 and not best.get('uncertain_attributes') and ranking['eligible_candidates'] == 1)
    specs = attrs['specifications']
    return {'exact_catalog': exact, 'brands': sorted(attrs['brands']),
            'types': sorted(attrs['product_type']['values']),
            'battery_models': sorted(specs.get('battery_models', [])),
            'compatibility': sorted(attrs['compatibility']),
            'positions': sorted(attrs['positions']),
            'supplier_code': result.get('supplier_code'),
            'candidate_id': best.get('product_id') if exact else None,
            'specifications': specs}


def select_retry(item, retry, prepared, vocabulary, profiles, profile):
    raw = item.get('raw_description') or ''
    description = item.get('suggested_description') or raw
    def classify(text):
        return classify_product(text, prepared, vocabulary, supplier_profile=profile, supplier_profiles=profiles)
    baseline = classify(description)
    audit = {'selected_source': 'baseline', 'changed': False, 'reason': 'No retry evidence', 'candidates': []}
    def finish(result=baseline):
        return result, audit
    if not retry:
        return finish()
    # A crop does not contain separately recovered continuations or reordered lines.
    if description != raw:
        audit['reason'] = 'Preserve upstream spatial/continuation suggestion'
        return finish()
    regions = retry.get('region_results', [])
    ids = item.get('source_regions', {}).get('raw_description', [])
    if (retry.get('transaction_type') != 'purchase' or len(regions) != 1 or len(ids) != 1
            or regions[0].get('region_id') != ids[0]
            or compact_text(retry.get('original_description') or '') != compact_text(raw)
            or compact_text(regions[0].get('original_text') or '') != compact_text(raw)):
        audit['reason'] = 'Retry evidence does not align with a single current description region'
        return finish()
    region = regions[0]
    base = evidence(baseline)
    audit['baseline_evidence'] = base
    def valid_conf(value):
        return isinstance(value, (int, float)) and math.isfinite(value) and 0 <= value <= 1
    options = [c for c in region.get('candidates', []) if c.get('text') and valid_conf(c.get('confidence'))]
    votes = Counter(compact_text(c['text']) for c in options)
    eligible = []
    for c in options:
        result = classify(c['text'])
        ev = evidence(result)
        reason = 'No stronger identity evidence'
        priority = 0
        if compact_text(result['matching_description']) == compact_text(baseline['matching_description']):
            reason = 'Same refined identity; keep baseline'
        elif base['exact_catalog']:
            reason = 'Baseline already has exact catalog support'
        elif (not set(base['brands']).issubset(ev['brands']) or
              not set(base['types']).issubset(ev['types']) or
              not set(base['compatibility']).issubset(ev['compatibility']) or
              not set(base['positions']).issubset(ev['positions']) or
              (base['supplier_code'] and base['supplier_code'] != ev['supplier_code'])):
            reason = 'Would lose recognized attributes or supplier evidence'
        elif any(value and value != ev['specifications'].get(key)
                 for key, value in base['specifications'].items()):
            reason = 'Would change an already recognized specification'
        elif c['confidence'] < 0.80 or (valid_conf(region.get('original_confidence')) and c['confidence'] < region['original_confidence'] - 0.15):
            reason = 'Insufficient OCR confidence for a suggestion'
        elif ev['exact_catalog'] and not base['exact_catalog']:
            priority = 2
            reason = 'Retry reading has unique exact catalog support; owner verification required'
        elif (ev['battery_models'] and not base['battery_models'] and ev['brands']
              and ev['types'] == ['BATTERY'] and not base['exact_catalog']
              and re.findall(r'\d+', raw) == re.findall(r'\d+', c['text'])):
            priority = 1
            reason = 'Retry recovers a recognized battery model and brand without changing digit sequence'
        entry = {'source': c.get('variant'), 'text': c['text'], 'confidence': c['confidence'],
                 'votes': votes[compact_text(c['text'])], 'identity': result['matching_description'],
                 'evidence': ev, 'priority': priority, 'reason': reason}
        audit['candidates'].append(entry)
        if priority:
            eligible.append((entry, result))
    if not eligible:
        audit['reason'] = 'No sufficiently supported alternative; retain baseline'
        return finish()
    highest = max(e['priority'] for e, _ in eligible)
    finalists = [(e, r) for e, r in eligible if e['priority'] == highest]
    if len({compact_text(e['identity']) for e, _ in finalists}) != 1:
        audit['reason'] = 'Conflicting supported alternatives; retain baseline for review'
        return finish()
    entry, result = max(finalists, key=lambda pair: (pair[0]['votes'], pair[0]['confidence']))
    audit.update(selected_source=entry['source'], changed=True, reason=entry['reason'], selected_text=entry['text'], suggested_product_id=entry['evidence']['candidate_id'])
    return finish(result)

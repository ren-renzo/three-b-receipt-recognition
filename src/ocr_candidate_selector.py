"""Conservative retry selection. No annotations, OCR reruns or inventory writes."""
import math
import re
from collections import defaultdict
from rapidfuzz.distance import Levenshtein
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
    if not isinstance(retry, dict) or not retry:
        return finish()
    # A crop does not contain separately recovered continuations or reordered lines.
    if description != raw:
        audit['reason'] = 'Preserve upstream spatial/continuation suggestion'
        return finish()
    regions = retry.get('region_results', [])
    ids = item.get('source_regions', {}).get('raw_description', [])
    if (not isinstance(regions, list) or len(regions) != 1 or not isinstance(regions[0], dict)
            or retry.get('transaction_type') != 'purchase' or len(ids) != 1
            or regions[0].get('region_id') != ids[0]
            or compact_text(retry.get('original_description') or '') != compact_text(raw)
            or compact_text(regions[0].get('original_text') or '') != compact_text(raw)):
        audit['reason'] = 'Retry evidence does not align with a single current description region'
        return finish()
    region = regions[0]
    base = evidence(baseline)
    audit['baseline_evidence'] = base
    audit['crop_provenance'] = region.get('crop_provenance')
    audit['possible_annotation'] = region.get('possible_annotation')
    def valid_conf(value):
        return isinstance(value, (int, float)) and math.isfinite(value) and 0 <= value <= 1
    spatial = region.get('crop_provenance') or {}
    if not isinstance(spatial, dict) or (spatial and spatial.get('source_region_id') != ids[0]):
        audit['reason'] = 'Crop provenance does not match the current description region'
        return finish()
    candidates = region.get('candidates')
    if not isinstance(candidates, list):
        return finish()
    options = [c for c in candidates if isinstance(c, dict) and isinstance(c.get('text'), str)
               and c['text'].strip() and valid_conf(c.get('confidence'))]
    support = defaultdict(set)
    for candidate in options:
        if (not spatial or candidate.get('spatially_clean') is True) and isinstance(candidate.get('variant'), str):
            support[compact_text(candidate['text'])].add(candidate['variant'])
    digit_sequence = re.findall(r'\d+', raw)
    words = re.findall(r'[A-Z0-9]+', raw.upper())
    eligible = []
    for c in options:
        result = classify(c['text'])
        ev = evidence(result)
        reason = 'No stronger identity evidence'
        priority = 0
        if spatial and c.get('spatially_clean') is not True:
            reason = 'Crop contains overlapping or off-line OCR evidence'
        elif spatial and digit_sequence != re.findall(r'\d+', c['text']):
            reason = 'Would change observed digits'
        elif compact_text(result['matching_description']) == compact_text(baseline['matching_description']):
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
        elif (spatial.get('method') == 'perspective' and ev['types']
              and set(ev['compatibility']) - set(base['compatibility'])
              and not c.get('annotation_split')
              and len(support[compact_text(c['text'])]) >= 2):
            alternative_words = re.findall(r'[A-Z0-9]+', c['text'].upper())
            changes = [(a, b) for a, b in zip(words, alternative_words) if a != b]
            if (len(words) == len(alternative_words) and len(changes) == 1
                    and changes[0][0].isalpha() and len(changes[0][0]) >= 3
                    and Levenshtein.distance(*changes[0]) == 1
                    and any(changes[0][1] in model.split() for model in ev['compatibility'])):
                priority = 1
                reason = 'Repeated aligned readings recover a known motorcycle model via one local edit'

        entry = {'source': c.get('variant'), 'text': c['text'], 'confidence': c['confidence'],
                 'votes': len(support[compact_text(c['text'])]), 'identity': result['matching_description'],
                 'evidence': ev, 'priority': priority, 'reason': reason}
        audit['candidates'].append(entry)
        entry.update(spatially_clean=c.get('spatially_clean'), annotation_split=c.get('annotation_split', False),
                     image_path=c.get('image_path'))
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

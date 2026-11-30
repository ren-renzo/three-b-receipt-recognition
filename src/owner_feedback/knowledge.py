"""Generate, validate and explicitly version locally approved reusable knowledge."""
from collections import Counter
from difflib import SequenceMatcher
import json
import re

from attribute_extractor import extract_attributes
from catalog_loader import load_catalog, normalize_text, validate_catalog
from specification_validator import validate_product_pair
from supplier_code_extractor import load_supplier_profiles
from vocabulary_builder import load_vocabulary, normalize_vocabulary
from owner_feedback.contracts import identifier, text
from owner_feedback.repository import FeedbackError, canonical, digest, now

AVAILABLE = {'APPROVED', 'ACTIVE', 'SUPERSEDED'}
MIN_SUPPORT = 2


def knowledge_context():
    products, errors = load_catalog()
    invalid, _ = validate_catalog(products)
    if errors or invalid:
        raise FeedbackError('The baseline catalog is invalid')
    vocabulary = normalize_vocabulary(load_vocabulary())
    profiles = load_supplier_profiles()
    baseline = digest({'products': products, 'vocabulary': vocabulary, 'profiles': profiles})
    return {str(p['product_id']): p for p in products}, vocabulary, profiles, baseline


def edits(old, new, tokens=False):
    left, right = (old.split(), new.split()) if tokens else (old, new)
    aligner = SequenceMatcher(None, left, right, autojunk=False)
    return [{'operation': code, 'source_span': [a, b], 'target_span': [c, d],
             'observed': left[a:b], 'verified': right[c:d]}
            for code, a, b, c, d in aligner.get_opcodes() if code != 'equal']


def protected_tokens(value):
    return Counter(token for token in re.findall('[A-Z0-9]+(?:[./-][A-Z0-9]+)*', normalize_text(value))
                   if any(ch.isdigit() for ch in token))


def identity_issues(observed, verified, vocabulary, category=None):
    result = validate_product_pair(observed, verified, vocabulary, right_category=category)
    conflicts = result['conflicting_attributes']
    issues = []
    if conflicts:
        issues.append('Recognized product attributes conflict')
    if protected_tokens(observed) != protected_tokens(verified):
        issues.append('Numerical or alphanumeric specifications differ')
    a = extract_attributes(observed, vocabulary)
    b = extract_attributes(verified, vocabulary, category)
    for key in ('brands', 'compatibility', 'positions', 'variants', 'colors'):
        if not set(a[key]) <= set(b[key]):
            issues.append(f'Recognized {key} would be lost')
    return issues


def source_identity(row):
    event = row['event']
    evidence = event['source_evidence']
    return {
        'event_id': row['event_id'], 'receipt_id': event['receipt_id'], 'document_group': row['document_group'],
        'extraction_fingerprint': event['extraction_fingerprint'], 'image_sha256': row['image_sha'],
        'original_image_sha256': row['original_image_sha'], 'ocr_sha256': row['ocr_sha'],
        'source_region_ids': evidence['source_region_ids'], 'crop_paths': evidence['crop_paths'],
        'crop_sha256': (event.get('training') or {}).get('source_crop_sha256'),
    }


def independent_observations(observations):
    seen_receipts, seen_groups, seen_hashes = set(), set(), set()
    independent = []
    for row in sorted(observations, key=lambda o: o['event_id']):
        hashes = {row[k] for k in ('image_sha256', 'original_image_sha256', 'ocr_sha256') if row[k]}
        if row.get('crop_sha256'):
            hashes.add(row['crop_sha256'])
        if not hashes or row['receipt_id'] in seen_receipts or row['document_group'] in seen_groups or hashes & seen_hashes:
            continue
        independent.append(row)
        seen_receipts.add(row['receipt_id'])
        seen_groups.add(row['document_group'])
        seen_hashes.update(hashes)
    return independent


def event_rules(row, context):
    event, extraction = row['event'], row['extraction']
    directives = event.get('learning') or {}
    if not directives:
        return
    fields = {key: data['value'] for key, data in event['fields'].items()}
    supplier = extraction['supplier'].get('profile')
    layout = extraction['layout']
    source = event['source_evidence']
    record = next((item for item in extraction['items'] if item.get('record_id') == event['record_id']), None)
    if 'alias' in directives and record:
        observed = normalize_text(record['raw_description'])
        target = context[0].get(fields['catalog_product_id'])
        if observed and target:
            rule = {
                'kind': 'product_alias', 'observed': observed, 'replacement': target['product_name'],
                'catalog_product_id': fields['catalog_product_id'], 'alias_type': directives['alias'],
                'supplier_profile': supplier, 'layout': layout,
                'attributes': extract_attributes(target['product_name'], context[1], target['category']),
            }
            yield rule
    if 'contextual_ocr' in directives and record:
        region = next(r for r in source['ocr_evidence'] if r['region_id'] == event['training']['region_id'])
        observed = normalize_text(region['text'])
        verified = normalize_text(fields['exact_transcription'])
        if observed and observed == normalize_text(record['raw_description']) and observed != verified:
            yield {
                'kind': 'contextual_ocr', 'observed': observed, 'replacement': verified,
                'supplier_profile': supplier, 'layout': layout,
                'character_edits': edits(observed, verified), 'token_edits': edits(observed, verified, tokens=True),
                'attributes': extract_attributes(verified, context[1]),
            }
    if 'supplier_rule' in directives:
        yield {'kind': 'supplier_rule', 'supplier_profile': supplier, **directives['supplier_rule']}


def rule_key(rule):
    if rule['kind'] == 'supplier_rule':
        value = rule['value']
        scope = [value.get('catalog_product_id'), value.get('purchase_unit'), value.get('source')] if isinstance(value, dict) else []
        return digest(['supplier', rule['supplier_profile'], rule['topic'], scope])
    return digest(['recognition', rule['supplier_profile'], rule['layout'], rule['observed']])


def rule_issues(rule, context):
    catalog, vocabulary, profiles, _ = context
    supplier = rule.get('supplier_profile')
    if supplier is not None and supplier not in profiles:
        return ['Supplier profile is no longer verified']
    if rule['kind'] == 'supplier_rule':
        profile = profiles.get(supplier)
        if not profile:
            return ['A known supplier profile is required']
        topic, value = rule['topic'], rule['value']
        if topic == 'code_placement' and profile.get('code_position') not in (None, value):
            return ['Conflicts with verified supplier code position']
        quantity = profile.get('quantity_rules', {})
        if topic == 'quantity_notation' and quantity.get('interpretation_confirmed') and quantity['format'] != value:
            return ['Conflicts with verified supplier quantity notation']
        if topic == 'purchase_unit' and quantity.get('interpretation_confirmed') and quantity.get('default_unit') != value:
            return ['Conflicts with verified supplier purchase unit']
        if topic == 'package_conversion' and value['catalog_product_id'] not in catalog:
            return ['Package conversion catalog reference is stale']
        return []
    target = catalog.get(rule.get('catalog_product_id'))
    if rule['kind'] == 'product_alias':
        if not target or target['product_name'] != rule['replacement']:
            return ['Catalog identity or display name has changed']
        if rule['alias_type'] == 'supplier_abbreviation' and supplier is None:
            return ['Supplier abbreviations require a verified supplier profile']
    return identity_issues(rule['observed'], rule['replacement'], vocabulary, target['category'] if target else None)


def live_observations(db, repository, context, guard):
    observed = {}
    for row in repository.effective_events(db):
        if guard.excludes(row) or not row['event'].get('learning'):
            continue
        if row['event']['record_id'] and db.execute("""
            SELECT 1 FROM requests q
            JOIN events e ON e.fingerprint=q.fingerprint AND e.review_id=q.review_id
            WHERE q.fingerprint=? AND q.record_id=? AND q.kind='product_identity' AND e.state='REJECTED'
              AND e.revision=(SELECT MAX(p.revision) FROM events p WHERE p.fingerprint=e.fingerprint AND p.review_id=e.review_id)
            """, (row['event']['extraction_fingerprint'], row['event']['record_id'])).fetchone():
            continue
        for rule in event_rules(row, context):
            candidate = digest(rule)
            entry = observed.setdefault(candidate, {'rule': rule, 'observations': []})
            entry['observations'].append(source_identity(row))
    return observed


def explain(candidates, active_observations, context):
    competing = {}
    for candidate_id, observation in sorted(active_observations.items()):
        row = candidates.get(candidate_id)
        if row is None or row['lifecycle'] not in {'REJECTED', 'REVOKED'}:
            competing.setdefault(rule_key(observation['rule']), []).append(candidate_id)
    results = {}
    for candidate_id, row in candidates.items():
        rule = json.loads(row['rule'])
        received = active_observations.get(candidate_id, {}).get('observations', [])
        support = independent_observations(received)
        conflicts = [other for other in competing.get(row['rule_key'], []) if other != candidate_id]
        issues = rule_issues(rule, context)
        if len(support) < MIN_SUPPORT:
            issues.append(f'At least {MIN_SUPPORT} independent source documents are required')
        if conflicts:
            issues.append('Competing proposed rules cover the same scope')
        results[candidate_id] = {
            'candidate_id': candidate_id, 'rule': rule, 'lifecycle': row['lifecycle'], 'issues': issues,
            'conflicting_candidate_ids': conflicts, 'observations': len(received), 'independent_support': support,
        }
    return results


def refresh(db, repository, guard, context):
    observations = live_observations(db, repository, context, guard)
    for cid, entry in observations.items():
        rule = entry['rule']
        db.execute('INSERT OR IGNORE INTO candidates VALUES (?,?,?,?,?,?,?)',
                   (cid, rule_key(rule), rule['kind'], canonical(rule), 'CANDIDATE', None, '{}'))
        db.executemany('INSERT OR IGNORE INTO observations VALUES (?,?,?)', [
            (cid, row['event_id'], canonical(row)) for row in entry['observations']
        ])
    candidates = {r['candidate_id']: r for r in db.execute('SELECT * FROM candidates')}
    reports = explain(candidates, observations, context)
    for cid, report in reports.items():
        state = report['lifecycle']
        if state in {'CANDIDATE', 'PENDING_VALIDATION'}:
            state = 'PENDING_VALIDATION' if report['issues'] else 'CANDIDATE'
        report['lifecycle'] = state
        db.execute('UPDATE candidates SET report=?,lifecycle=? WHERE candidate_id=?',
                   (canonical(report), state, cid))
    return candidates, observations, reports


def generate(repository, guard, *, actor=None, reason=None):
    with repository.transaction(write=True) as db:
        _, _, reports = refresh(db, repository, guard, knowledge_context())
        repository.audit(db, 'generate_candidates', actor,
                         {'candidates': len(reports), **({'reason': reason} if reason is not None else {})})
        return list(reports.values())


def candidate_reports(repository, guard):
    with repository.transaction() as db:
        context = knowledge_context()
        rows = {r['candidate_id']: r for r in db.execute('SELECT * FROM candidates ORDER BY candidate_id')}
        return list(explain(rows, live_observations(db, repository, context, guard), context).values())


def decide_candidate(repository, guard, candidate_id, action, actor, reason):
    identifier(actor, 'knowledge reviewer')
    text(reason, 'reason')
    with repository.transaction(write=True) as db:
        rows, _, reports = refresh(db, repository, guard, knowledge_context())
        if candidate_id not in rows:
            raise FeedbackError('Unknown knowledge candidate')
        current = rows[candidate_id]['lifecycle']
        report = reports[candidate_id]
        approval = rows[candidate_id]['approval']
        if action == 'approve':
            if current not in {'CANDIDATE', 'PENDING_VALIDATION', 'APPROVED'} or report['issues']:
                raise FeedbackError('Candidate cannot be approved. ' + '; '.join(report['issues']))
            state = 'APPROVED'
            approval = canonical({'reviewer': actor, 'reason': reason, 'approved_at': now(),
                                  'events': [s['event_id'] for s in report['independent_support']]})
        elif action == 'reject' and current in {'CANDIDATE', 'PENDING_VALIDATION', 'APPROVED'}:
            state = 'REJECTED'
        elif action == 'revoke' and current in AVAILABLE:
            state = 'REVOKED'
        else:
            raise FeedbackError('Invalid knowledge lifecycle transition')
        db.execute('UPDATE candidates SET lifecycle=?, approval=? WHERE candidate_id=?',
                   (state, approval, candidate_id))
        repository.audit(db, f'{action}_candidate', actor,
                         {'candidate_id': candidate_id, 'prior_state': current, 'state': state, 'reason': reason})
        return report | {'lifecycle': state, 'approval': json.loads(approval) if approval else None}


def build_version(repository, guard, actor, candidate_ids=(), *, reason=None):
    identifier(actor, 'knowledge reviewer')
    context = knowledge_context()
    with repository.transaction(write=True) as db:
        rows, live, reports = refresh(db, repository, guard, context)
        ids = sorted(set(candidate_ids) or {cid for cid, row in rows.items()
                                           if row['lifecycle'] in {'APPROVED', 'ACTIVE'}})
        if not ids:
            raise FeedbackError('No approved knowledge candidates selected')
        manifest = []
        for cid in ids:
            row = rows.get(cid)
            if not row or row['lifecycle'] not in AVAILABLE or reports[cid]['issues']:
                raise FeedbackError(f'Candidate {cid} is unavailable or has unresolved validation issues')
            approval = json.loads(row['approval'])
            evidence = independent_observations([s for s in live[cid]['observations']
                                                 if s['event_id'] in approval['events']])
            if len(evidence) < MIN_SUPPORT:
                raise FeedbackError('Previously approved supporting decisions are stale')
            manifest.append({'candidate_id': cid, 'rule': json.loads(row['rule']), 'approval': approval,
                             'support': evidence, 'validation': {'issues': []}})
        value = {'schema_version': '1.0', 'baseline_fingerprint': context[3],
                 'reserved_policy_fingerprint': guard.fingerprint, 'origin': repository.origin(db), 'rules': manifest}
        version_id = digest(value)
        db.execute('INSERT OR IGNORE INTO knowledge_versions VALUES (?,?,?,?)',
                   (version_id, canonical(value), now(), actor))
        repository.audit(db, 'build_knowledge_version', actor, {'version_id': version_id, 'candidates': ids,
                                                                **({'reason': reason} if reason is not None else {})})
        return {'version_id': version_id, **value}


def verified_version(db, repository, guard, version_id, allow_simulated=False):
    origin = repository.origin(db)
    if origin == 'SIMULATED' and not allow_simulated:
        raise FeedbackError('Simulated knowledge is isolated from normal recognition')
    if version_id == 'BASELINE':
        return None
    if version_id is None:
        version_id = db.execute('SELECT version_id FROM active_knowledge WHERE id=1').fetchone()['version_id']
        if version_id is None:
            return None
    row = db.execute('SELECT payload FROM knowledge_versions WHERE version_id=?', (version_id,)).fetchone()
    if not row:
        raise FeedbackError('Unknown knowledge version')
    payload = json.loads(row['payload'])
    if digest(payload) != version_id or payload['origin'] != origin:
        raise FeedbackError('Knowledge snapshot integrity check failed')
    context = knowledge_context()
    if payload['baseline_fingerprint'] != context[3]:
        raise FeedbackError('Baseline catalog or vocabulary changed. Knowledge needs explicit revalidation.')
    if payload['reserved_policy_fingerprint'] != guard.fingerprint:
        raise FeedbackError('Reserved evaluation policy changed. Knowledge needs explicit revalidation.')
    # Only rules from a version that has previously been made active may be replayed outside activation.
    current = {r['candidate_id']: r for r in db.execute('SELECT * FROM candidates')}
    live = live_observations(db, repository, context, guard)
    reports = explain(current, live, context)
    for entry in payload['rules']:
        cid = entry['candidate_id']
        state = current.get(cid)
        if state is None or state['lifecycle'] not in AVAILABLE or json.loads(state['rule']) != entry['rule']:
            raise FeedbackError('Snapshot contains an unavailable or revoked rule')
        observed = {s['event_id'] for s in live.get(cid, {}).get('observations', [])}
        approved = [s for s in entry['support'] if s['event_id'] in observed]
        if len(independent_observations(approved)) < MIN_SUPPORT or reports[cid]['issues']:
            raise FeedbackError('Snapshot contains stale evidence or a validation conflict')
    return {'version_id': version_id, **payload}


def activate(repository, guard, version_id, actor, reason, action='activate'):
    identifier(actor, 'knowledge reviewer')
    text(reason, 'reason')
    with repository.transaction(write=True) as db:
        if action == 'rollback' and version_id != 'BASELINE' and not was_activated(db, version_id):
            raise FeedbackError('Rollback requires a previously activated version')
        value = verified_version(db, repository, guard, version_id, allow_simulated=True)
        previous = db.execute('SELECT version_id FROM active_knowledge WHERE id=1').fetchone()['version_id']
        next_id = value['version_id'] if value else None
        db.execute("UPDATE candidates SET lifecycle='SUPERSEDED' WHERE lifecycle='ACTIVE'")
        if value:
            db.executemany("UPDATE candidates SET lifecycle='ACTIVE' WHERE candidate_id=?",
                           [(entry['candidate_id'],) for entry in value['rules']])
        db.execute('UPDATE active_knowledge SET version_id=? WHERE id=1', (next_id,))
        repository.audit(db, f'{action}_knowledge', actor, {'from': previous, 'to': next_id, 'reason': reason})
        return {'version_id': next_id or 'BASELINE', 'previous': previous or 'BASELINE'}


def was_activated(db, version_id):
    return any(json.loads(entry['details']).get('to') == version_id for entry in db.execute(
        "SELECT details FROM audit WHERE action IN ('activate_knowledge','rollback_knowledge')"))


def load_version(repository, guard, version_id=None, allow_simulated=False):
    with repository.transaction() as db:
        value = verified_version(db, repository, guard, version_id, allow_simulated)
        if value and not was_activated(db, value['version_id']):
            raise FeedbackError('This knowledge version has never been activated')
        return value

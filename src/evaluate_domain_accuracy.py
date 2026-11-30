"""Offline development evaluation. Never changes receipt data or inventory."""
import argparse
import json
import re
import unicodedata
from collections import Counter
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Owner-confirmed suffixes; evaluation only, scoped to this receipt.
CONFIRMED_CODES = {'receipt_003': {'CAS', 'ELS', 'AS', 'LCS', 'LUS', 'UN'}}

def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))

def norm(s):
    return ' '.join(unicodedata.normalize('NFC', s or '').upper().split())

def compact(s):
    return ''.join(norm(s).split())

def identity(s, receipt_id):
    s = norm(s)
    words = s.rsplit(' ', 1)
    if len(words) == 2 and words[1] in CONFIRMED_CODES.get(receipt_id, set()):
        return words[0], words[1]
    return s, None

def distance(a, b):
    prev = list(range(len(b)+1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(cur[-1]+1, prev[j]+1, prev[j-1]+(x != y)))
        prev = cur
    return prev[-1]

def numeric(v):
    return None if v is None else Decimal(str(v).replace(',', ''))

def unit(v):
    v = norm(v)
    return 'PC' if v in {'PC','PCS','PIECE','PIECES'} else v

def summarize(rows):
    out = {'matched_rows': len(rows), 'description_metrics': {}, 'numeric_fields': {}, 'review_reasons': dict(Counter(r['reason'] for r in rows if r['classification']=='REVIEW')), 'upstream_warnings': dict(Counter(w for r in rows for w in r['warnings'])), 'new_to_review': sum(r['identity_classification']=='NEW' and r['classification']=='REVIEW' for r in rows)}
    for stage in ('raw','spatial','domain'):
        vals = [r['metrics'][stage] for r in rows]
        n = len(vals); chars = sum(v['reference_chars'] for v in vals)
        out['description_metrics'][stage] = {'strict_correct':sum(v['strict'] for v in vals), 'compact_correct':sum(v['compact'] for v in vals), 'compact_accuracy_pct':round(100*sum(v['compact'] for v in vals)/n,2) if n else None, 'compact_CER_pct':round(100*sum(v['edits'] for v in vals)/chars,2) if chars else None}
    for field in ('quantity','unit','unit_cost','line_total'):
        vals = [r['numeric_checks'][field] for r in rows if r['numeric_checks'][field] is not None]
        out['numeric_fields'][field] = {'correct':sum(vals),'applicable':len(vals),'accuracy_pct':round(100*sum(vals)/len(vals),2) if vals else None, 'preserved':sum(r['preserved'][field] for r in rows)}
    out['supplier_codes'] = {'expected':sum(r['expected_supplier_code'] is not None for r in rows),'correctly_extracted':sum(r['expected_supplier_code'] is not None and r['expected_supplier_code']==r['extracted_supplier_code'] for r in rows),'unexpected_extractions':sum(r['extracted_supplier_code'] is not None and r['extracted_supplier_code']!=r['expected_supplier_code'] for r in rows)}
    out['classification_counts'] = dict(Counter(r['classification'] for r in rows))
    out['classification_accuracy'] = None # requires independently verified catalog IDs and review labels
    return out

def evaluate(domain, evaluations):
    rows=[]; coverage=[]
    for receipt in domain['receipts']:
        rid=receipt['receipt_id']; ev=evaluations[rid]['purchases']; pairs=ev['matched_products']
        by_id={p['predicted']['row_id']:p for p in pairs}
        if len(by_id)!=len(pairs): raise ValueError(f'Duplicate matched row IDs: {rid}')
        items=receipt['items']; ids=[i['row_id'] for i in items]
        if len(set(ids))!=len(ids): raise ValueError(f'Duplicate domain row IDs: {rid}')
        coverage.append({'receipt_id':rid,'expected_count':ev['expected_count'],'domain_rows':len(items),'matched_ids':len(set(ids)&set(by_id)),'unmatched_domain_ids':sorted(set(ids)-set(by_id)), 'missing_domain_ids':sorted(set(by_id)-set(ids)),'unresolved_rows':len(receipt['unresolved_rows'])})
        for item in items:
            if item['row_id'] not in by_id: continue
            pair=by_id[item['row_id']]; expected=pair['expected']; pred=pair['predicted']; src=item['debug']['source_item']; cl=item['debug']['classification_result']
            if src['raw_description']!=pred['raw_description']: raise ValueError(f'Stale row join: {rid}/{item["row_id"]}')
            target, code=identity(expected['raw_description'],rid)
            # Strip only confirmed standalone codes on upstream baseline strings, not domain output.
            raw=identity(pred['raw_description'],rid)[0]
            spatial=identity(pred.get('suggested_description') or pred['raw_description'],rid)[0]
            final=item['product_name']; metrics={}
            for stage, val in [('raw',raw),('spatial',spatial),('domain',final)]:
                metrics[stage]={'strict':norm(val)==target,'compact':compact(val)==compact(target),'edits':distance(compact(target),compact(val)), 'reference_chars':len(compact(target))}
            checks={}; preserved={}
            for field in ('quantity','unit','unit_cost','line_total'):
                fn=unit if field=='unit' else numeric
                checks[field]=None if expected.get(field) is None else fn(item.get(field))==fn(expected[field])
                preserved[field]=fn(item.get(field))==fn(src.get(field))
            rows.append({'receipt_id':rid,'row_id':item['row_id'],'expected_row_id':expected['row_id'],'expected_identity':target,'raw_identity':raw,'spatial_identity':spatial,'domain_identity':final,'metrics':metrics,'numeric_checks':checks,'preserved':preserved,'expected_supplier_code':code,'extracted_supplier_code':cl.get('supplier_code'),'classification':item['classification'],'identity_classification':item['identity_classification'],'reason':item['reason'],'warnings':sorted(set(src.get('warnings',[])+src.get('quantity_warnings',[])))})
    return {'summary':summarize(rows),'per_receipt':{r['receipt_id']:summarize([x for x in rows if x['receipt_id']==r['receipt_id']]) for r in coverage},'coverage':coverage,'rows':rows,'limitations':['Development receipts only; conditional on matched rows.','Raw means extracted tabular description, not raw OCR regions.','Baseline identities exclude confirmed standalone supplier suffixes; final output is evaluated unchanged.','No verified catalog identity or review ground truth; classification accuracy is not measured.','Specification-level accuracy requires separately annotated attributes.','Returns excluded.']}

def main():
    p=argparse.ArgumentParser(); p.add_argument('--domain',type=Path,default=ROOT/'outputs/evaluation/domain_receipt_evaluation.json'); p.add_argument('--tabular',type=Path,nargs='+'); p.add_argument('--output',type=Path,default=ROOT/'outputs/evaluation/domain_accuracy_report.json'); a=p.parse_args()
    domain=load(a.domain); paths=a.tabular or [a.domain.parent/f'{r["receipt_id"]}_tabular_evaluation.json' for r in domain['receipts']]; evs=[load(x) for x in paths]; report=evaluate(domain,{e['receipt_id']:e for e in evs}); a.output.parent.mkdir(parents=True,exist_ok=True); a.output.write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding='utf-8'); print(json.dumps(report['summary'],indent=2)); print(f'Saved to: {a.output}')

if __name__=='__main__': main()

"""Evaluate saved thermal extraction against verified annotations; never used for extraction."""
import argparse
import json
from pathlib import Path
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher
from collections import Counter

ROOT = Path(__file__).resolve().parent.parent
FIELDS = ('quantity', 'unit', 'unit_cost', 'line_total')


def normalize(text):
    return ' '.join(str(text or '').upper().split())


def compact(text):
    return ''.join(normalize(text).split())


def distance(a, b):
    row = list(range(len(b)+1))
    for i, x in enumerate(a, 1):
        new = [i]
        for j, y in enumerate(b, 1):
            new.append(min(row[j]+1, new[-1]+1, row[j-1]+(x != y)))
        row = new
    return row[-1]


def unit(value):
    s = normalize(value)
    return {'PCS':'PC', 'PIECE':'PC', 'PIECES':'PC'}.get(s,s)


def equal(field, expected, actual):
    if actual is None: return False
    if field == 'unit': return unit(expected) == unit(actual)
    try:
        a,b = Decimal(str(expected)), Decimal(str(actual))
        return a.is_finite() and b.is_finite() and a == b
    except (InvalidOperation, ValueError, TypeError):
        return False


def align(expected, predicted):
    # Monotonic, description-only alignment. No quantities or prices used to match.
    # A low similarity is left unmatched; ties prefer matching in reading order.
    n,m=len(expected),len(predicted)
    dp=[[(0.0,[]) for _ in range(m+1)] for _ in range(n+1)]
    for i in range(1,n+1):
        for j in range(1,m+1):
            a=compact(expected[i-1].get('raw_description'))
            b=compact(predicted[j-1].get('raw_description'))
            sim=SequenceMatcher(None,a,b,autojunk=False).ratio() if a and b else 0
            choices=[dp[i-1][j],dp[i][j-1]]
            if sim>=.65:
                score,pairs=dp[i-1][j-1]
                choices.insert(0,(score+sim-.65,pairs+[(i-1,j-1,sim)]))
            dp[i][j]=max(choices,key=lambda x:(x[0],len(x[1])))
    return dp[n][m][1]


def pct(n,d): return round(100*n/d,2) if d else None


def evaluate(annotation, extraction):
    if annotation.get('verified') is not True: raise ValueError('Verified annotation required')
    if not annotation.get('receipt_id') or annotation['receipt_id']!=extraction.get('receipt_id'): raise ValueError('Receipt ID mismatch')
    expected,predicted=annotation['items'],extraction['items']
    for rows in (expected,predicted):
        ids=[r['row_id'] for r in rows]
        if len(ids)!=len(set(ids)): raise ValueError('Duplicate row IDs')
    pairs=align(expected,predicted)
    matched={i:(j,s) for i,j,s in pairs}; used={j for _,j,_ in pairs}
    counts=Counter(); applicable=Counter(); rows=[]; edits=chars=0
    for i,e in enumerate(expected):
        j,sim=matched.get(i,(None,None)); p=predicted[j] if j is not None else {}
        a,b=normalize(e['raw_description']),normalize(p.get('raw_description'))
        ca,cb=compact(a),compact(b)
        strict=bool(p) and a==b; same=bool(p) and ca==cb
        counts['strict']+=strict; counts['compact']+=same
        err=distance(ca,cb); edits+=err; chars+=len(ca)
        checks={}
        for field in FIELDS:
            if e.get(field) is None: checks[field]=None; continue
            applicable[field]+=1; checks[field]=equal(field,e[field],p.get(field)); counts[field]+=checks[field]
        complete=strict and all(v for v in checks.values() if v is not None)
        counts['complete']+=complete
        rows.append({'expected_row_id':e['row_id'],'predicted_row_id':p.get('row_id'),'description_similarity':round(sim,4) if sim is not None else None,'expected_description':e['raw_description'],'predicted_description':p.get('raw_description'),'strict_match':strict,'compact_match':same,'character_edits':err,'field_checks':checks,'complete_strict_record':complete})
    n,m,k=len(expected),len(predicted),len(pairs)
    precision=k/m if m else 0; recall=k/n if n else 0
    totals=extraction.get('purchase_totals',{})
    summary={'expected_products':n,'predicted_products':m,'matched_products':k,'row_precision_pct':pct(k,m),'row_recall_pct':pct(k,n),'row_f1_pct':round(200*precision*recall/(precision+recall),2) if precision+recall else 0,'description_metrics':{'strict_correct':counts['strict'],'strict_accuracy_pct':pct(counts['strict'],n),'compact_correct':counts['compact'],'compact_accuracy_pct':pct(counts['compact'],n),'compact_CER_pct':pct(edits,chars)},'numeric_fields':{f:{'correct':counts[f],'applicable':applicable[f],'accuracy_pct':pct(counts[f],applicable[f])} for f in FIELDS},'complete_strict_records':counts['complete'],'complete_strict_accuracy_pct':pct(counts['complete'],n),'computed_totals':totals,'quantity_total_matches_annotation':equal('quantity',annotation['total_quantity'],totals.get('total_quantity')) if annotation.get('total_quantity') is not None else None,'item_subtotal_matches_annotation':equal('line_total',annotation['subtotal'],totals.get('total_amount')) if annotation.get('subtotal') is not None else None,'footer_validation_status':extraction.get('footer_validation_status'),'unresolved_groups':len(extraction.get('unresolved_rows',[])),'classification_accuracy':None}
    return {'receipt_id':annotation['receipt_id'],'summary':summary,'rows':rows,'unmatched_expected_ids':[e['row_id'] for i,e in enumerate(expected) if i not in matched],'unmatched_predicted_ids':[p['row_id'] for j,p in enumerate(predicted) if j not in used],'limitations':['Description-only monotonic alignment uses a heuristic similarity threshold of 0.65; verify ambiguous matches.','CER includes missing expected descriptions, not unmatched extra predictions; row precision reports extras separately.','Computed subtotal comparison does not validate printed footer OCR.','Development data, not independent accuracy.']}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--receipt',default='receipt_022'); parser.add_argument('--annotation',type=Path); parser.add_argument('--prediction',type=Path); parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    a=args.annotation or ROOT/'dataset'/'annotations'/f'{args.receipt}.json'
    p=args.prediction or ROOT/'outputs'/'thermal'/f'{args.receipt}_thermal.json'
    out=args.output or ROOT/'outputs'/'evaluation'/f'{args.receipt}_thermal_evaluation.json'
    report=evaluate(json.loads(a.read_text(encoding='utf-8-sig')),json.loads(p.read_text(encoding='utf-8-sig')))
    if report['receipt_id']!=args.receipt: parser.error('Requested receipt ID mismatch')
    out.parent.mkdir(parents=True,exist_ok=True); out.write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding='utf-8')
    print(json.dumps(report['summary'],indent=2)); print('Saved to:',out)

if __name__=='__main__': main()

"""Experimental two-line thermal receipt parser; no annotations or inventory writes."""
import argparse
import json
import re
from decimal import Decimal
from pathlib import Path
from statistics import median

from thermal_footer import validate_thermal_footer

ROOT = Path(__file__).resolve().parent.parent
QTY = re.compile(r'([1-9][0-9]*)\s*(PC|PCS|SET|BOX|PACK|CARTON|PAIR)', re.I)
MONEY = re.compile(r'(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)\.[0-9]{2}')
FOOTER = re.compile(r'^(?:QTY\s*[:=]|I?TEMS?\s*[:=]|ITEM COUNT\b|SUB\s*TOTAL\b|AMOUNT DUE\b|TOTAL\b|PAYMENT\b)', re.I)


def thermal_header(regions):
    if not regions:
        return None
    height = median(r['height'] for r in regions)
    headers = []
    for desc in regions:
        if desc['text'].upper() != 'DESCRIPTION':
            continue
        near = [r for r in regions if abs(r['y_center'] - desc['y_center']) <= height]
        prices = [r for r in near if r['text'].upper() in {'PRICE', 'UNIT PRICE'}]
        amounts = [r for r in near if r['text'].upper() == 'AMOUNT']
        if len(prices) == len(amounts) == 1 and desc['x_center'] < prices[0]['x_center'] < amounts[0]['x_center']:
            if any(r['text'].upper() in {'QTY', 'QUANTITY'} for r in near):
                continue
            headers.append((desc, prices[0], amounts[0]))
    if len(headers) != 1:
        return None
    start = max(r['y_center'] for r in headers[0]) + height * .5
    ends = [r['y_center'] for r in regions if r['y_center'] > start and FOOTER.match(r['text'])]
    return (headers[0], start, min(ends), height) if ends else None


def extract_thermal(data):
    regions = []
    for r in data['regions']:
        x1,y1,x2,y2 = r['bounding_box']
        if r['confidence'] >= .5 and r['text'].strip() and x2>x1 and y2>y1:
            regions.append(dict(r, text=r['text'].strip(), x=(x1+x2)/2, y=(y1+y2)/2, left=x1, height=y2-y1))
    if not regions:
        raise ValueError('No usable thermal OCR regions')
    spatial = [{**r, 'x_center': r['x'], 'y_center': r['y']} for r in regions]
    header = thermal_header(spatial)
    if header is None:
        raise ValueError('Expected thermal headings and footer')
    (ds, ps, am), start, end, h = header
    index = {r['region_id']: r for r in regions}
    d, p, a = (index[r['region_id']] for r in (ds, ps, am))
    split = (p['x']+a['x'])/2
    price_left = p['x']-(a['x']-p['x'])*.55
    body = [r for r in regions if start<r['y']<end]
    # A description begins near the printed left margin; price and quantity
    # lines are indented. Do not use description box center (long names span price columns).
    descs = sorted([r for r in body if abs(r['left']-d['left'])<=h*1.5 and re.search('[A-Za-z]',r['text']) and not QTY.fullmatch(r['text']) and not MONEY.fullmatch(r['text'])],key=lambda r:r['y'])
    if not descs: raise ValueError('No left-aligned description anchors')
    items=[]; unresolved=[]; used=set()
    def ids(rs): return [r['region_id'] for r in rs]
    for i, desc in enumerate(descs):
        upper = descs[i+1]['y'] if i+1<len(descs) else end
        block = [r for r in body if desc['y']<r['y']<upper and r['region_id'] not in used]
        qs=[r for r in block if QTY.fullmatch(r['text']) and r['x']<price_left]
        ps=[r for r in block if MONEY.fullmatch(r['text']) and price_left<=r['x']<split]
        ts=[r for r in block if MONEY.fullmatch(r['text']) and r['x']>=split]
        if not (len(qs)==len(ps)==len(ts)==1) or max([r['y'] for r in qs+ps+ts])-min([r['y'] for r in qs+ps+ts])>h:
            unresolved.append({'reason':'Missing or ambiguous transaction details','region_ids':ids([desc]+block)}); continue
        q,pr,t=qs[0],ps[0],ts[0]
        qty,unit=QTY.fullmatch(q['text']).groups(); qty=int(qty); unit=unit.upper(); unit='PC' if unit=='PCS' else unit
        cost=Decimal(pr['text'].replace(',','')); total=Decimal(t['text'].replace(',',''))
        selected=[desc,q,pr,t]; used.update(ids(selected))
        warnings=['Experimental thermal layout requires owner verification']
        if qty*cost!=total: warnings.append('Quantity times unit cost does not match line total')
        if data.get('orientation_requires_review'): warnings.append('Orientation requires verification')
        items.append({'row_id':len(items)+1,'transaction_type':'purchase','raw_description':desc['text'],'original_description':desc['text'],'raw_quantity':q['text'],'raw_unit':unit,'quantity':qty,'unit':unit,'stock_quantity':qty if unit=='PC' else None,'unit_cost':format(cost,'.2f'),'line_total':format(total,'.2f'),'original_price':None,'discount':None,'source_rows':[], 'source_regions':{'raw_description':ids([desc]),'quantity':ids([q]),'unit_cost':ids([pr]),'line_total':ids([t])},'warnings':warnings,'quantity_warnings':[],'status':'needs_review','requires_owner_confirmation':True})
    body_complete = not unresolved and bool(items) and not any(
        'Quantity times unit cost does not match line total' in i['warnings'] for i in items
    )
    extra=[r for r in body if r['region_id'] not in used]
    if extra: unresolved.append({'reason':'Unassigned OCR regions; possible handwritten notes or continuation','regions':[{'region_id':r['region_id'],'text':r['text']} for r in extra]})
    amount=sum((Decimal(i['line_total']) for i in items),Decimal(0))
    footer=[{'region_id':r['region_id'],'text':r['text'],'bounding_box':r['bounding_box']} for r in regions if r['y']>=end]
    totals = {'total_products': len(items), 'total_quantity': sum(i['quantity'] for i in items),
              'total_amount': format(amount, '.2f')}
    possible_annotations = [
        {'region_id': r['region_id'], 'text': r['text'], 'bounding_box': r['bounding_box'],
         'reason': 'Text outside the assigned description and transaction lanes',
         'requires_owner_confirmation': True}
        for r in extra if not QTY.fullmatch(r['text']) and not MONEY.fullmatch(r['text'])
    ]
    body_complete &= not any(QTY.fullmatch(r['text']) or MONEY.fullmatch(r['text']) for r in extra)
    footer_validation = validate_thermal_footer([r for r in regions if r['y'] >= end], totals, body_complete)
    return {'receipt_id':data['receipt_id'],'layout':'thermal_two_line','image_path':data.get('image_path'),'orientation_requires_review':data.get('orientation_requires_review',False),'requires_owner_confirmation':True,'items':items,'returns':[],'unresolved_rows':unresolved,'possible_annotations':possible_annotations,'unresolved_return_rows':[],'purchase_totals':totals,'return_totals':{'total_products':0,'total_quantity':0,'total_amount':'0.00'},'calculated_net_total':None,'footer_regions':footer,'footer_validation':footer_validation,'footer_validation_status':footer_validation['status'],'excluded_low_confidence_regions':[r['region_id'] for r in data['regions'] if r['confidence']<.5]}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--receipt',default='receipt_022')
    parser.add_argument('--input',type=Path)
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    path=args.input or ROOT/'outputs'/'ocr_corrected'/f'{args.receipt}_ocr.json'
    data=json.loads(path.read_text(encoding='utf-8-sig'))
    if data['receipt_id']!=args.receipt: parser.error('Receipt ID mismatch')
    report=extract_thermal(data); report['ocr_source']=str(path)
    out=args.output or ROOT/'outputs'/'thermal'/f'{args.receipt}_thermal.json'
    out.parent.mkdir(parents=True,exist_ok=True); out.write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding='utf-8')
    for item in report['items']: print(f"{item['row_id']} | {item['raw_description']} | {item['quantity']} {item['unit']} | {item['unit_cost']} | {item['line_total']}")
    print(json.dumps(report['purchase_totals'],indent=2)); print('Unresolved:',report['unresolved_rows']); print('Saved to:',out)

if __name__=='__main__': main()

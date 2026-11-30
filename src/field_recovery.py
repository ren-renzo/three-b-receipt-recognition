"""Read isolated invoice and footer fields with the existing line OCR model."""
import hashlib
import json
from collections import defaultdict
from pathlib import Path
from time import perf_counter

from PIL import Image, ImageFilter, ImageOps

from receipt_io import ROOT, file_digest, read_json, write_json
from receipt_values import amount_string, money, money_suggestion
from region_recovery import crop_description


def crop_window(key, field, region_ids, left, right, center_y, height, slope, variant):
    y1, y2 = center_y - height / 2, center_y + height / 2
    dy = slope * (right - left)
    polygon = [[left, y1], [right, y1 + dy], [right, y2 + dy], [left, y2]]
    return {
        'key': key, 'field': field, 'variant': variant,
        'source_region_ids': sorted(set(region_ids)),
        'polygon': [[round(float(x), 3), round(float(y), 3)] for x, y in polygon],
    }


def run_crop_requests(data, ocr_path, requests, output, recognizer):
    """OCR a bounded batch of source-linked crops. Geometry and text remain in the audit."""
    start = perf_counter()
    image_path = ROOT / data['image_path']
    raw = {r['region_id']: r for r in data['regions'] if isinstance(r, dict) and type(r.get('region_id')) is int}
    output.mkdir(parents=True, exist_ok=True)
    pending, results = {}, defaultdict(list)
    failures = [{'request': r, 'reason': 'Receipt field crop budget exhausted'} for r in requests[64:]]
    with Image.open(image_path) as source:
        image = source.convert('RGB')
        for index, request in enumerate(requests[:64]):
            polygon = request['polygon']
            xs, ys = zip(*polygon)
            try:
                existing = [raw[rid] for rid in request['source_region_ids']]
                # Windows with no source intersection have no OCR provenance.
                if not existing or not any(r['bounding_box'][0] < max(xs) and r['bounding_box'][2] > min(xs)
                                           and r['bounding_box'][1] < max(ys) and r['bounding_box'][3] > min(ys)
                                           for r in existing):
                    raise ValueError('Window does not overlap a cited OCR region')
                target = {
                    'region_id': -1, 'polygon': polygon,
                    'bounding_box': [min(xs), min(ys), max(xs), max(ys)],
                }
                excluded = set(request['source_region_ids'])
                neighbors = [r for rid, r in raw.items() if rid not in excluded and r.get('bounding_box')]
                crop, geometry = crop_description(image, target, neighbors)
                gray = ImageOps.autocontrast(crop.convert('L'))
                sharpened = gray.filter(ImageFilter.UnsharpMask(radius=1.4, percent=125, threshold=2))
                for name, variant_image in [('original', crop), ('contrast', gray), ('sharpened', sharpened)]:
                    destination = (output / f'{index:03d}_{name}.png').resolve()
                    ImageOps.expand(variant_image.convert('RGB'), border=10, fill='white').save(destination)
                    pending[destination] = {**request, 'preprocessing': name, 'geometry': geometry,
                                            'image_path': destination.as_posix(), 'crop_sha256': file_digest(destination),
                                            'spatially_clean': geometry['spatially_clean']
                                                               and geometry['method'] == 'perspective'}
            except (KeyError, IndexError, TypeError, ValueError, OSError) as error:
                failures.append({'request': request, 'reason': str(error)})
    for reading in recognizer.predict([str(p) for p in pending], batch_size=4) if pending else ():
        path = Path(reading['input_path']).resolve()
        if path not in pending:
            raise ValueError('Recognizer returned a result for an unknown crop')
        evidence = pending.pop(path)
        results[evidence['key']].append({
            **evidence, 'text': reading['rec_text'].strip(), 'confidence': float(reading['rec_score']),
        })
    failures.extend({'request': request, 'reason': 'No OCR result for this crop'} for request in pending.values())
    return {
        'receipt_id': data['receipt_id'], 'image_path': str(image_path.resolve()),
        'image_sha256': file_digest(image_path), 'ocr_sha256': file_digest(ocr_path),
        'request_sha256': request_digest(requests), 'elapsed_seconds': round(perf_counter() - start, 3),
        'candidates': dict(results), 'failures': failures,
    }


def request_digest(requests):
    encoded = json.dumps(requests, sort_keys=True, separators=(',', ':')).encode()
    return hashlib.sha256(encoded).hexdigest()


def load_crop_evidence(path, data, ocr_path, requests):
    result = read_json(path)
    if not isinstance(result, dict) or not isinstance(result.get('candidates'), dict) or not isinstance(result.get('failures'), list):
        raise ValueError('Malformed field crop evidence')
    image_path = ROOT / data['image_path']
    if (result.get('receipt_id') != data['receipt_id'] or result.get('ocr_sha256') != file_digest(ocr_path)
            or result.get('image_path') != str(image_path.resolve())
            or result.get('image_sha256') != file_digest(image_path)
            or result.get('request_sha256') != request_digest(requests)):
        raise ValueError('Stale field crop evidence. Regenerate crops with the current source and geometry.')
    planned = {(r['key'], r['variant']): r for r in requests}
    for key, entries in result['candidates'].items():
        if not isinstance(entries, list):
            raise ValueError('Malformed field crop readings')
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError('Malformed field crop reading')
            plan = planned.get((key, entry.get('variant')))
            if plan is None or any(entry.get(k) != v for k, v in plan.items()):
                raise ValueError('Field crop reading does not match its planned source region')
            crop_name = entry.get('image_path')
            if not isinstance(crop_name, str):
                raise ValueError('Missing field crop path')
            crop_path = Path(crop_name).resolve()
            if (crop_path.parent != path.resolve().parent or not crop_path.is_file()
                    or entry.get('crop_sha256') != file_digest(crop_path)):
                raise ValueError('Stale or missing crop image')
            if (entry.get('preprocessing') not in {'original', 'contrast', 'sharpened'}
                    or type(entry.get('spatially_clean')) is not bool):
                raise ValueError('Invalid field crop variant')
            if (not isinstance(entry.get('text'), str) or type(entry.get('confidence')) not in (int, float)
                    or not 0 <= entry['confidence'] <= 1):
                raise ValueError('Malformed field crop text or confidence')
    return result


def crop_evidence_runner(data, ocr_path, directory, recognizer=None):
    """Read or generate a cache after routing has established the crop geometry."""
    def run(requests):
        if not requests:
            return None
        if recognizer is None:
            return {**load_crop_evidence(directory, data, ocr_path, requests), 'mode': 'cached'}
        report = run_crop_requests(data, ocr_path, requests, directory, recognizer)
        write_json(directory / 'field_recovery.json', report)
        return {**report, 'mode': 'live'}

    return run


def monetary_consensus(candidates):
    """Return coherent crop readings with strict parses and punctuation repairs distinguished."""
    groups = defaultdict(lambda: {'strict': set(), 'all': set()})
    for entry in candidates:
        if entry.get('spatially_clean') is not True or entry['confidence'] < .82:
            continue
        text = entry['text']
        parsed = money(text)
        value = parsed if parsed is not None else money_suggestion(text)
        if value is None or value < 0:
            continue
        key = (entry['variant'], entry['preprocessing'])
        groups[value]['all'].add(key)
        if parsed is not None:
            groups[value]['strict'].add(key)
    supported = [(value, counts) for value, counts in groups.items() if len(counts['all']) >= 2]
    proposed = amount_string(supported[0][0]) if len(supported) == 1 else None
    strict = (proposed if proposed is not None and len(supported[0][1]['strict']) >= 2 else None)
    return {
        'strict_value': strict, 'proposed_value': proposed,
        'alternatives': [{'value': amount_string(value), 'support': len(counts['all']),
                          'strict_support': len(counts['strict'])} for value, counts in sorted(groups.items())],
        'ambiguous': len(supported) > 1,
    }

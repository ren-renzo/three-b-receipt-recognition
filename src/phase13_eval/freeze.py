"""Build and verify a reproducible, annotation-free execution manifest."""
import csv
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import subprocess

import psutil

from receipt_io import ROOT, file_digest, read_json, write_json

MODEL_NAMES = ('PP-OCRv5_mobile_det', 'PP-OCRv5_mobile_rec', 'PP-LCNet_x1_0_doc_ori')
MODEL_FILES = ('config.json', 'inference.json', 'inference.pdiparams', 'inference.yml')
ALIGNMENT = {'visible_similarity': .82, 'relative_order_window': .18, 'ambiguity_margin': .06,
             'source_anchor': 'OCR SHA-256 and overlap with description region IDs'}
PROTOCOL = {
    'version': 'phase13/1',
    'knowledge_version': 'BASELINE',
    'reserved': {'prefer_original_image': True, 'allow_saved_ocr_fallback': True, 'deskew': True,
                 'description_retry': False, 'field_recovery': False, 'supplier_profile': None},
    'independent': {'deskew': True, 'description_retry': False, 'field_recovery': False, 'supplier_profile': None},
    'adaptive': {'shared_input': 'identical_saved_ocr', 'description_retry': False, 'field_recovery': False},
    'benchmark': {'receipt_id': 'receipt_022', 'deskew': True, 'image_repetitions': 3,
                  'saved_ocr_repetitions': 5, 'optional_recovery_repetitions': 2},
    'alignment': ALIGNMENT,
    'bootstrap': {'min_document_groups': 10, 'replicates': 1000, 'seed': 13013},
}


def fingerprint(value):
    content = json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(content.encode()).hexdigest()


def repository_path(path):
    path = Path(path).resolve()
    return path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else path.as_posix()


def probe_file(path):
    path = Path(path)
    return {'path': repository_path(path), 'sha256': file_digest(path), 'bytes': path.stat().st_size}


def check_file(entry, prefix=ROOT):
    source = prefix / entry['path']
    if not source.is_file() or file_digest(source) != entry['sha256']:
        raise ValueError(f"Frozen file missing or changed: {entry['path']}")
    return source


def git_value(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT, text=True, encoding='utf-8').rstrip()


def source_inventory():
    return [
        probe_file(path) for path in sorted((ROOT / 'src').rglob('*.py'))
        if 'phase13_eval' not in path.relative_to(ROOT / 'src').parts and path.name != 'evaluate_phase13.py'
    ]


def dependency_versions():
    names = {}
    for entry in metadata.distributions():
        name = entry.metadata.get('Name')
        if name:
            names[name.lower().replace('_', '-')] = entry.version
    return dict(sorted(names.items()))


def cache_directory():
    configured = os.environ.get('PADDLE_PDX_CACHE_HOME')
    return (Path(configured) if configured else Path.home() / '.paddlex') / 'official_models'


def model_inventory():
    base = cache_directory()
    return {
        model: {'cache_available': (base / model).is_dir(), 'files': [
            probe_file(base / model / name) for name in MODEL_FILES if (base / model / name).is_file()
        ]}
        for model in MODEL_NAMES
    }


def legacy_inputs():
    with (ROOT / 'dataset/metadata.csv').open(encoding='utf-8-sig', newline='') as source:
        metadata_rows = {row['receipt_id']: row for row in csv.DictReader(source)}
    partitions = {}
    for split_file, category in [('development.json', 'development'), ('test.json', 'reserved')]:
        partition = read_json(ROOT / 'dataset/splits' / split_file)
        ids = partition['receipt_ids']
        if len(ids) != len(set(ids)):
            raise ValueError(f'Duplicate IDs in {split_file}')
        entries = []
        for rid in ids:
            if not rid.startswith('receipt_') or not rid.removeprefix('receipt_').isdigit():
                raise ValueError('Unexpected receipt identifier in legacy split')
            row = metadata_rows.get(rid)
            saved = [ROOT / 'outputs' / sub / f'{rid}{suffix}' for sub, suffix in [
                ('deskew', '_deskewed_ocr.json'), ('ocr_corrected', '_ocr.json'), ('ocr', '_ocr.json'),
            ]]
            filename = row['filename'] if row else None
            if filename and Path(filename).name != filename:
                raise ValueError('Invalid metadata filename')
            processed = ROOT / 'dataset/processed' / filename if filename else None
            image = ROOT / 'dataset/raw' / filename.removesuffix('.png') if filename else None
            entries.append({
                'receipt_id': rid, 'category': category, 'document_id': rid, 'document_group': rid,
                'group_provenance': 'legacy provisional receipt ID',
                'image': probe_file(image) if image and image.is_file() else None,
                'processed_image': probe_file(processed) if processed and processed.is_file() else None,
                'saved_ocr': [probe_file(p) for p in saved if p.is_file()],
            })
        partitions[category] = entries
    if {r['receipt_id'] for r in partitions['development']} & {r['receipt_id'] for r in partitions['reserved']}:
        raise ValueError('Development and reserved splits overlap')
    return partitions


def freeze(path):
    if path.exists():
        raise ValueError('Manifest already exists. Use a new path for a new freeze.')
    config_paths = [*sorted((ROOT / 'knowledge').glob('*')), ROOT / 'requirements-ocr.txt', ROOT / 'requirements.txt',
                    ROOT / 'schemas/receipt_output_schema.json']
    inputs = legacy_inputs()
    source = source_inventory()
    deps = dependency_versions()
    models = model_inventory()
    catalog = probe_file(ROOT / 'knowledge/product_catalog.csv')
    engine_version = fingerprint({'sources': source, 'configuration': [probe_file(p) for p in config_paths],
                                  'packages': deps, 'models': models, 'python': platform.python_version()})
    value = {
        'schema_version': '1.0', 'engine_version': engine_version, 'catalog_version': catalog['sha256'],
        'git': {'commit': git_value('rev-parse', 'HEAD'),
                'worktree_status': git_value('status', '--porcelain=v1', '--untracked-files=all').splitlines()},
        'python': platform.python_version(), 'dependency_versions': deps,
        'sources': source, 'configuration': [probe_file(p) for p in config_paths],
        'splits': [probe_file(ROOT / 'dataset/splits' / name) for name in ('development.json', 'test.json')],
        'source_index': inputs, 'metadata_file': probe_file(ROOT / 'dataset/metadata.csv'), 'models': models,
        'hardware': {'os': platform.platform(), 'machine': platform.machine(),
                     'processor': platform.processor(), 'logical_cores': psutil.cpu_count(),
                     'physical_cores': psutil.cpu_count(logical=False), 'ram_bytes': psutil.virtual_memory().total},
        'runtime': {
            'ocr': {'models': MODEL_NAMES[:2], 'device': 'cpu', 'threads': 2, 'mkldnn': False,
                    'text_detection_max_side': 1600, 'recognition_batch_size': 1, 'score_threshold': 0.0,
                    'unwarping': False, 'textline_orientation': False},
            'orientation': {'model': MODEL_NAMES[2], 'confidence_floor': .8, 'angles': [0, 90, 180, 270]},
            'deskew': {'minimum_angle': .30, 'maximum_angle': 15, 'confidence_floor': .85,
                       'minimum_aspect_ratio': 2.5, 'minimum_regions': 5},
            'routing': {'ambiguity_margin': .08, 'supplier_independent': True,
                        'rule_source': 'src/layout_router.py'},
        },
        'protocol': PROTOCOL,
    }
    value['manifest_id'] = fingerprint(value)
    write_json(path, value)
    return value


def verify_manifest(manifest, needs_models=False):
    if fingerprint({k: v for k, v in manifest.items() if k != 'manifest_id'}) != manifest['manifest_id']:
        raise ValueError('Manifest integrity verification failed')
    if fingerprint(manifest['protocol']) != fingerprint(PROTOCOL):
        raise ValueError('Evaluation protocol has changed since freeze')
    if source_inventory() != manifest['sources']:
        raise ValueError('Frozen engine source has changed')
    if platform.python_version() != manifest['python'] or dependency_versions() != manifest['dependency_versions']:
        raise ValueError('Python version or dependency set changed since freeze')
    for item in [*manifest['configuration'], *manifest['splits'], manifest['metadata_file']]:
        check_file(item)
    if needs_models:
        if model_inventory() != manifest['models']:
            raise ValueError('Available OCR model files changed since freeze')
        if any(not {Path(f['path']).name for f in model['files']} >= set(MODEL_FILES[1:])
               for model in manifest['models'].values()):
            raise ValueError('A required local OCR model is unavailable in the frozen cache')
    return manifest


def input_plan(entry, prefer_image=True):
    image = entry.get('image')
    saved = entry.get('saved_ocr') or []
    if image and prefer_image:
        return {'input_mode': 'original_image', 'source': image}
    if saved:
        plan = {'input_mode': 'saved_ocr', 'source': saved[0]}
        # Validate the corresponding image if the OCR document pins one.
        data = read_json(check_file(saved[0]))
        ref = data.get('image_path')
        claimed = (data.get('image_provenance') or {}).get('ocr_image_sha256')
        if ref and (path := ROOT / ref).is_file():
            value = probe_file(path)
            if claimed and value['sha256'] != claimed:
                raise ValueError('Saved OCR source image fingerprint differs')
            plan['ocr_image'] = value
        return plan
    return {'input_mode': 'unavailable', 'source': None}

"""Benchmark the frozen CPU pipeline on a development receipt."""
from pathlib import Path
from statistics import median
from time import perf_counter

from phase13_eval.freeze import input_plan, verify_manifest
from phase13_eval.runner import run_one
from receipt_io import write_json


def summarize(runs):
    def stats(values):
        return {'minimum': min(values), 'median': median(values), 'maximum': max(values), 'n': len(values)}
    return {
        'wall_seconds': stats([r['wall_seconds'] for r in runs]),
        'process_cpu_seconds': stats([r['process_cpu_seconds'] for r in runs]),
        'cpu_core_equivalents_pct': stats([r['cpu_core_equivalents_pct'] for r in runs]),
        'peak_sampled_rss_bytes': max(r['peak_sampled_process_rss_bytes'] for r in runs),
        'artifact_bytes': stats([r['generated_artifact_bytes'] for r in runs]),
        'receipts_per_minute': round(60 * len(runs) / sum(r['wall_seconds'] for r in runs), 2),
        'stage_seconds': {key: stats([r['stages'][key]['seconds'] for r in runs if key in r['stages']])
                          for key in sorted({key for r in runs for key in r['stages']})},
    }


def benchmark(manifest, output, repository_path=None):
    verify_manifest(manifest, needs_models=True)
    config = manifest['protocol']['benchmark']
    rid = config['receipt_id']
    sample = next(row for row in manifest['source_index']['development'] if row['receipt_id'] == rid)
    output.mkdir(parents=True, exist_ok=False)
    image, saved = input_plan(sample), input_plan(sample, prefer_image=False)
    if image['input_mode'] != 'original_image' or saved['input_mode'] != 'saved_ocr':
        raise ValueError('Benchmark requires frozen original image and saved OCR inputs')
    warm = {}
    runs = {}
    for scenario, plan, repetitions, recover, models in [
        ('fresh_image', image, config['image_repetitions'], False, warm),
        ('saved_ocr_replay', saved, config['saved_ocr_repetitions'], False, None),
        ('saved_ocr_with_live_recovery', saved, config['optional_recovery_repetitions'], True, warm),
    ]:
        runs[scenario] = []
        for i in range(repetitions):
            series = run_one(rid, plan, output / scenario / str(i+1),
                             deskew=config['deskew'], warm_models=models,
                             description_retry=recover, field_recovery=recover)
            runs[scenario].append({'run': i+1, 'input_mode': plan['input_mode'], 'timing': series['timing'],
                                   **series['performance']})
    knowledge = None
    if repository_path and Path(repository_path).is_file():
        from owner_feedback.knowledge import load_version
        from owner_feedback.repository import Repository
        from owner_feedback.splits import SplitGuard
        guard = SplitGuard.load()
        instants = []
        for _ in range(config['saved_ocr_repetitions']):
            start = perf_counter()
            knowledge_version = load_version(Repository(repository_path), guard)
            instants.append(perf_counter() - start)
        knowledge = {'n': len(instants), 'median_seconds': round(median(instants), 6),
                     'maximum_seconds': round(max(instants), 6),
                     'version': knowledge_version['version_id'] if knowledge_version else 'BASELINE',
                     'database_file_bytes': Path(repository_path).stat().st_size,
                     'growth': 'Unmeasured. No genuine feedback writes during the benchmark.'}
    image_runs = runs['fresh_image']
    model_bytes = sum(f['bytes'] for cfg in manifest['models'].values() for f in cfg['files'])
    value = {
        'engine_version': manifest['engine_version'], 'catalog_version': manifest['catalog_version'],
        'knowledge_version': 'BASELINE', 'manifest_id': manifest['manifest_id'],
        'category': 'development_performance', 'receipt_id': rid, 'hardware': manifest['hardware'],
        'frozen_model_payload_bytes': model_bytes, 'feedback_lookup': knowledge,
        'summaries': {'cold_models_in_fresh_python': summarize(image_runs[:1]),
                      'warm_reused_models': summarize(image_runs[1:]),
                      'saved_ocr_replay': summarize(runs['saved_ocr_replay']),
                      'saved_ocr_live_recovery': summarize(runs['saved_ocr_with_live_recovery'])},
        'runs': runs,
        'limitations': [
            'Cold means new model objects in this Python process with existing model files and uncontrolled OS caches.',
            'Image runs use fresh document OCR. Replay uses historical document OCR. Recovery benchmarks rerun crop OCR.',
            'Stage timers can be nested. Image I/O and preprocessing are reported as the residual of the image stage.',
            'RSS is sampled every 20 ms and includes model memory retained in this process.',
            'CPU utilization is process CPU time over wall time, expressed as a percentage of one logical core.',
            'Measurements describe this workstation and one development receipt.',
        ],
    }
    write_json(output / 'benchmark.json', value)
    return value

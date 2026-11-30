"""Run the existing engine without opening annotation files."""
from collections import defaultdict
from contextlib import ExitStack, contextmanager
from functools import wraps
from pathlib import Path
from threading import Event, Thread
from time import perf_counter
from unittest.mock import patch

import psutil

from phase13_eval.freeze import check_file, fingerprint, input_plan, probe_file, verify_manifest
from receipt_io import read_json, write_json


class Measurements:
    def __init__(self):
        self.values = defaultdict(list)
        self.process = psutil.Process()
        self.peak = self.process.memory_info().rss
        self._stop = Event()
        self._poll = Thread(target=self.sample, daemon=True)

    def sample(self):
        while not self._stop.wait(.02):
            self.peak = max(self.peak, self.process.memory_info().rss)

    def __enter__(self):
        self.start = perf_counter()
        self.cpu_start = sum(self.process.cpu_times()[:2])
        self._poll.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._poll.join()
        self.peak = max(self.peak, self.process.memory_info().rss)
        self.elapsed = perf_counter() - self.start
        self.cpu = sum(self.process.cpu_times()[:2]) - self.cpu_start

    def wrap(self, name, function):
        @wraps(function)
        def measured(*args, **kwargs):
            start = perf_counter()
            try:
                return function(*args, **kwargs)
            finally:
                self.values[name].append(perf_counter() - start)
        return measured

    def total(self, name):
        return sum(self.values.get(name, ()))

    def report(self):
        totals = {key: {'seconds': round(sum(values), 6), 'calls': len(values)}
                  for key, values in self.values.items()}
        if 'image_stage' in self.values:
            stages = ('initialize_orientation', 'initialize_document_ocr', 'orientation_prediction',
                      'skew_estimation', 'deskew_transform', 'document_ocr')
            residual = self.total('image_stage') - sum(self.total(key) for key in stages)
            totals['image_io_preprocessing_and_provenance_residual'] = {'seconds': round(max(0., residual), 6)}
            if self.values['document_ocr']:
                totals['initial_ocr'] = {'seconds': round(self.values['document_ocr'][0], 6), 'calls': 1}
                totals['deskew_ocr'] = {'seconds': round(sum(self.values['document_ocr'][1:]), 6),
                                        'calls': len(self.values['document_ocr']) - 1}
        if 'layout_and_extraction' in totals:
            totals['structural_extraction_and_input_validation'] = {
                'seconds': round(max(0., self.total('layout_and_extraction') - self.total('layout_routing')), 6)}
        return {'stages': totals, 'wall_seconds': round(self.elapsed, 6), 'process_cpu_seconds': round(self.cpu, 6),
                'cpu_core_equivalents_pct': round(100 * self.cpu / self.elapsed, 2),
                'peak_sampled_process_rss_bytes': self.peak, 'rss_poll_interval_seconds': .02}


@contextmanager
def profile_engine(meter, image=False, warm_models=None):
    import product_classifier
    import receipt_pipeline

    targets = {
        receipt_pipeline: {'run_extractor': 'layout_and_extraction', 'detect_layout': 'layout_routing',
                           'evaluate_item': 'domain_recognition_including_catalog',
                           'build_review_requests': 'review_evidence'},
        product_classifier: {'rank_candidates': 'catalog_ranking'},
    }
    if image:
        import receipt_image
        targets[receipt_image] = {'predict_orientation': 'orientation_prediction', 'estimate_skew': 'skew_estimation',
                                  'deskew_image': 'deskew_transform', 'recognize_receipt': 'document_ocr'}
    with ExitStack() as stack:
        for module, names in targets.items():
            for attribute, name in names.items():
                stack.enter_context(patch.object(module, attribute,
                                                 meter.wrap(name, getattr(module, attribute))))
        if image:
            for attribute, name in [('initialize_classifier', 'initialize_orientation'),
                                    ('initialize_ocr', 'initialize_document_ocr')]:
                factory = getattr(receipt_image, attribute)
                if warm_models is not None and attribute in warm_models:
                    function = lambda attr=attribute: warm_models[attr]
                    name += '_cached_lookup'
                else:
                    def function(attr=attribute, create=factory):
                        model = create()
                        if warm_models is not None:
                            warm_models[attr] = model
                        return model
                stack.enter_context(patch.object(receipt_image, attribute, meter.wrap(name, function)))
        yield receipt_pipeline


def run_one(rid, plan, directory, *, deskew=True, knowledge_snapshot=None, warm_models=None,
            description_retry=False, field_recovery=False):
    mode = plan['input_mode']
    if mode == 'unavailable':
        raise ValueError('Original image and saved OCR are unavailable')
    source = check_file(plan['source'])
    if plan.get('ocr_image'):
        check_file(plan['ocr_image'])
    directory.mkdir(parents=True, exist_ok=False)
    with Measurements() as meter, profile_engine(meter, mode == 'original_image', warm_models) as pipeline:
        prepared = meter.wrap('recognition_configuration', pipeline.setup_recognition)()
        document_model = None
        if mode == 'original_image':
            from receipt_image import recognize_image
            data, ocr, document_model = meter.wrap('image_stage', recognize_image)(
                source, rid, directory / 'image_work', deskew)
        elif mode == 'saved_ocr':
            ocr = source
            data = meter.wrap('saved_ocr_load', read_json)(ocr)
            if not isinstance(data, dict) or data.get('receipt_id') != rid:
                raise ValueError('Saved OCR receipt ID does not match frozen input')
        else:
            raise ValueError('Unknown prediction mode')

        line_models = warm_models if warm_models is not None else {}
        def get_line_model():
            from description_retry import initialize_line_recognizer
            if 'line' not in line_models:
                line_models['line'] = meter.wrap('initialize_line_recognizer', initialize_line_recognizer)()
            return line_models['line']

        def retry(extraction):
            from description_retry import retry_products
            from ocr_engine import initialize_ocr
            model = document_model or line_models.get('initialize_ocr')
            if model is None:
                model = meter.wrap('initialize_document_ocr', initialize_ocr)()
                line_models['initialize_ocr'] = model
            report = meter.wrap('description_recovery', retry_products)(
                model, extraction, data, ocr, directory / 'description_retry', get_line_model())
            write_json(directory / 'description_retry.json', report)
            return report

        def recover(requests):
            from field_recovery import crop_evidence_runner
            runner = crop_evidence_runner(data, ocr, directory / 'field_recovery', get_line_model())
            return meter.wrap('financial_field_recovery', runner)(requests)

        result = pipeline.process_ocr(data, ocr, prepared, retry_runner=retry if description_retry else None,
                                      field_runner=recover if field_recovery else None,
                                      learned_knowledge=knowledge_snapshot)
        meter.wrap('prediction_artifact_write', write_json)(directory / 'prediction.json', result)
    artifact_bytes = sum(p.stat().st_size for p in directory.rglob('*') if p.is_file())
    return {'prediction': probe_file(directory / 'prediction.json'), 'timing': result['timing'],
            'performance': meter.report() | {'generated_artifact_bytes': artifact_bytes}}


def run_predictions(manifest, category, plans, output, snapshot=None):
    image_needed = any(plan['input_mode'] == 'original_image' for _, plan in plans)
    verify_manifest(manifest, needs_models=image_needed)
    output.mkdir(parents=True, exist_ok=False)
    rows = []
    settings = manifest['protocol']['adaptive' if category == 'adaptive_holdout' else category]
    for rid, plan in plans:
        meta = {'receipt_id': rid, 'input_mode': plan['input_mode'], 'input': plan,
                'status': 'failed', 'prediction': None}
        try:
            measured = run_one(rid, plan, output / rid, deskew=settings.get('deskew', True),
                               knowledge_snapshot=snapshot, description_retry=settings['description_retry'],
                               field_recovery=settings['field_recovery'])
            meta.update(measured, status='predicted')
        except Exception as error:
            # A processing failure remains a row in the evaluation manifest.
            meta['error'] = {'type': type(error).__name__, 'message': str(error)}
        rows.append(meta)
    run = {'schema_version': '1.0', 'manifest_id': manifest['manifest_id'], 'category': category,
           'engine_version': manifest['engine_version'], 'catalog_version': manifest['catalog_version'],
           'knowledge_version': snapshot['version_id'] if snapshot else 'BASELINE', 'receipts': rows,
           'input_plan_sha256': fingerprint(plans)}
    write_json(output / 'prediction_manifest.json', run)
    return run


def frozen_reserved_plans(manifest):
    return [(entry['receipt_id'], input_plan(entry)) for entry in manifest['source_index']['reserved']]

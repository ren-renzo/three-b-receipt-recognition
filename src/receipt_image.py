"""Preprocess and recognize a single user-supplied image on CPU."""
from pathlib import Path
from time import perf_counter

from PIL import Image, ImageOps

from deskew_test import deskew_image, estimate_skew
from ocr_engine import initialize_ocr, recognize_receipt
from orientation_classifier import initialize_classifier, predict_orientation
from preprocessor import correct_image, determine_rotation
from receipt_io import file_digest, write_json


def recognize_image(path, receipt_id, work_dir, use_deskew=True, *, models=None, on_stage=None):
    began = perf_counter()
    work_dir = Path(work_dir).resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    normalized_path = work_dir / 'normalized.png'
    corrected_path = work_dir / 'oriented.png'
    if Path(path).suffix.lower() in {'.heic', '.heif'}:
        from pillow_heif import register_heif_opener
        register_heif_opener()
    try:
        with Image.open(path) as source:
            image = ImageOps.exif_transpose(source).convert('RGB')
    except (OSError, Image.DecompressionBombError) as error:
        raise ValueError(f'Cannot open receipt image: {path}') from error
    image.save(normalized_path)

    if on_stage:
        on_stage('orientation')
    orientation = predict_orientation(models[0] if models else initialize_classifier(), normalized_path)
    rotation, status = determine_rotation(dict(orientation, status='success'))
    image = correct_image(image, rotation)
    image.save(corrected_path)
    if on_stage:
        on_stage('document_ocr')
    ocr = models[1] if models else initialize_ocr()
    result = recognize_receipt(ocr, corrected_path, receipt_id, visualization_dir=None)
    first_output = work_dir / 'oriented_ocr.json'
    write_json(first_output, dict(result, image_path=str(corrected_path)))
    skew = estimate_skew(result['regions']) if use_deskew else {'status': 'disabled'}
    if skew['status'] == 'estimated':
        if on_stage:
            on_stage('deskew_ocr')
        corrected_path = work_dir / 'deskewed.png'
        deskew_image(image, skew['estimated_angle']).save(corrected_path)
        result = recognize_receipt(ocr, corrected_path, receipt_id, visualization_dir=None)
    result.update(
        image_path=str(corrected_path),
        orientation_requires_review=status == 'needs_review',
        image_provenance={
            'original_path': str(Path(path).resolve()),
            'original_sha256': file_digest(path),
            'ocr_image_sha256': file_digest(corrected_path),
            'orientation': dict(orientation, applied_rotation=rotation, status=status),
            'deskew': {k: v for k, v in skew.items() if k != 'candidates'},
            'oriented_ocr_source': str(first_output),
            'elapsed_seconds': round(perf_counter() - began, 3),
        },
    )
    target = work_dir / 'ocr.json'
    write_json(target, result)
    return result, target, ocr

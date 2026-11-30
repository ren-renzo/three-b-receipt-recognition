"""Shared exclusion policy for learning and training export."""
from pathlib import Path
from dataclasses import dataclass

from receipt_io import ROOT, file_digest, read_json
from owner_feedback.repository import FeedbackError, digest

DEFAULT_RESERVED = ROOT / 'dataset' / 'splits' / 'test.json'


@dataclass(frozen=True)
class SplitGuard:
    receipt_ids: frozenset
    document_groups: frozenset
    source_hashes: frozenset

    @classmethod
    def load(cls, path=None):
        manifest = Path(path or DEFAULT_RESERVED)
        paths = {manifest.resolve()}
        if DEFAULT_RESERVED.is_file():
            paths.add(DEFAULT_RESERVED.resolve())
        receipts, groups, hashes = set(), set(), set()
        for source in paths:
            if not source.is_file():
                raise FeedbackError('A reserved split manifest is required for learning or export')
            data = read_json(source)
            if (not isinstance(data, dict) or data.get('split') not in {'test', 'reserved'}
                    or not isinstance(data.get('receipt_ids'), list)):
                raise FeedbackError('Invalid reserved split manifest')
            for k, target in [('receipt_ids', receipts), ('document_groups', groups), ('source_sha256', hashes)]:
                values = data.get(k, [])
                if not isinstance(values, list) or not all(isinstance(v, str) and v for v in values):
                    raise FeedbackError('Invalid reserved split entry')
                target.update(values)
        for receipt in receipts:
            # Existing holdout source hashes are used exclusively as exclusions.
            if Path(receipt).name != receipt or receipt in {'.', '..'}:
                raise FeedbackError('Invalid reserved receipt identifier')
            related = [ROOT / 'outputs' / sub / f'{receipt}{suffix}' for sub, suffix in (
                ('ocr_corrected', '_ocr.json'), ('ocr', '_ocr.json'), ('deskew', '_deskewed_ocr.json'),
            )]
            for output in related:
                if output.is_file():
                    hashes.add(file_digest(output))
                    source = read_json(output).get('image_path')
                    if isinstance(source, str) and (image := ROOT / source).is_file():
                        hashes.add(file_digest(image))
            annotation = ROOT / 'dataset' / 'annotations' / f'{receipt}.json'
            if annotation.is_file():
                filename = read_json(annotation).get('filename')
                if isinstance(filename, str) and Path(filename).name == filename:
                    processed = ROOT / 'dataset' / 'processed' / filename
                    raw = ROOT / 'dataset' / 'raw' / filename.removesuffix('.png')
                    hashes.update(file_digest(p) for p in (processed, raw) if p.is_file())
        return cls(frozenset(receipts), frozenset(groups), frozenset(hashes))

    @property
    def fingerprint(self):
        return digest([sorted(self.receipt_ids), sorted(self.document_groups), sorted(self.source_hashes)])

    def excludes(self, row):
        return (row['event']['receipt_id'] in self.receipt_ids
                or row['document_group'] in self.document_groups
                or bool(self.source_hashes & {row['image_sha'], row['original_image_sha'], row['ocr_sha']}))

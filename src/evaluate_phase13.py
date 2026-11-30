"""Freeze, audit, run, score and compare receipt evaluation experiments."""
import argparse
import json
import os
from pathlib import Path

from phase13_eval.annotations import load_ground_truth
from phase13_eval.dataset import (
    audit_dataset, feedback_membership, guard_for_evaluation, read_registry, register_sample, training_membership,
    write_template,
)
from phase13_eval.freeze import freeze, input_plan, verify_manifest
from receipt_io import ROOT, read_json, write_json

DEFAULT_MANIFEST = ROOT / 'outputs/phase13/frozen_baseline.json'
DEFAULT_OWNER = ROOT / 'outputs/phase12/feedback.sqlite3'


def configure():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    freezing = commands.add_parser('freeze')
    freezing.add_argument('--output', type=Path, default=DEFAULT_MANIFEST)
    for name in ('audit-dataset', 'predict', 'score', 'compare-knowledge', 'benchmark'):
        command = commands.add_parser(name)
        command.add_argument('--manifest', type=Path, default=DEFAULT_MANIFEST)
        command.add_argument('--output', type=Path, required=True)
        command.add_argument('--owner-db', type=Path, default=DEFAULT_OWNER)
        if name != 'benchmark':
            command.add_argument('--registry', type=Path, action='append', default=[])
            command.add_argument('--training-export', type=Path, action='append', default=[])
        if name == 'predict':
            command.add_argument('--category', choices=['reserved', 'independent'], required=True)
        if name == 'score':
            command.add_argument('--predictions', type=Path, required=True)
        if name == 'compare-knowledge':
            command.add_argument('--knowledge-version', required=True)
            command.add_argument('--reserved-split', type=Path, required=True)
    guard = commands.add_parser('protect-splits', help='Export a Phase 12 holdout exclusion manifest before knowledge is built')
    guard.add_argument('--registry', type=Path, action='append', required=True)
    guard.add_argument('--output', type=Path, required=True)
    guard.add_argument('--reserved-split', type=Path)
    owner = commands.add_parser('owner-status')
    owner.add_argument('--owner-db', type=Path, default=DEFAULT_OWNER)
    owner.add_argument('--output', type=Path, required=True)
    review = commands.add_parser('score-reviewed')
    review.add_argument('--receipt', required=True)
    review.add_argument('--manifest', type=Path, default=DEFAULT_MANIFEST)
    review.add_argument('--owner-db', type=Path, default=DEFAULT_OWNER)
    review.add_argument('--output', type=Path, required=True)
    register = commands.add_parser('register')
    register.add_argument('--registry', type=Path, required=True)
    register.add_argument('--category', required=True, choices=['independent', 'adaptive_support', 'adaptive_holdout'])
    register.add_argument('--receipt', required=True)
    register.add_argument('--document-id', required=True)
    register.add_argument('--document-group', required=True)
    register.add_argument('--image', type=Path, required=True)
    register.add_argument('--annotation', type=Path, required=True)
    register.add_argument('--attested-by', required=True)
    register.add_argument('--saved-ocr', type=Path)
    for name in ('template', 'validate-annotation'):
        tool = commands.add_parser(name)
        tool.add_argument('--registry', type=Path, required=True)
        tool.add_argument('--receipt', required=True)
        if name == 'template':
            tool.add_argument('--output', type=Path, required=True)
        else:
            tool.add_argument('--manifest', type=Path, default=DEFAULT_MANIFEST)
    return parser


def new_report(path, value):
    if path.exists():
        raise ValueError('Output already exists. Choose a new path.')
    write_json(path, value)
    return value


def selected_entry(registry, receipt):
    data = read_registry(registry)
    result = [dict(row, category=data['category']) for row in data['samples'] if row['receipt_id'] == receipt]
    if len(result) != 1:
        raise ValueError('Receipt ID is missing or repeated in the registry')
    return result[0]


def dispatch(args):
    action = args.command
    if action == 'freeze':
        manifest = freeze(args.output)
        return {'manifest_id': manifest['manifest_id'], 'engine_version': manifest['engine_version'],
                'manifest': str(args.output)}
    if action == 'register':
        return register_sample(args.registry, args.category, args.receipt, args.document_id,
                               args.document_group, args.image, args.annotation, args.attested_by, args.saved_ocr)
    if action == 'protect-splits':
        guard = guard_for_evaluation(args.registry, args.reserved_split)
        new_report(args.output, {'split': 'reserved', 'receipt_ids': sorted(guard.receipt_ids),
                                 'document_groups': sorted(guard.document_groups),
                                 'source_sha256': sorted(guard.source_hashes)})
        return {'holdout_manifest': str(args.output), 'protected_receipt_ids': len(guard.receipt_ids)}
    if action == 'owner-status':
        from phase13_eval.feedback_audit import owner_status
        return new_report(args.output, owner_status(args.owner_db))
    if action == 'template':
        return write_template(args.output, selected_entry(args.registry, args.receipt))
    manifest = verify_manifest(read_json(args.manifest))
    if action == 'score-reviewed':
        from phase13_eval.feedback_audit import score_owner_receipt
        return new_report(args.output, score_owner_receipt(args.owner_db, manifest, args.receipt))
    if action == 'validate-annotation':
        from phase13_eval.reports import catalog_ids
        _, proof = load_ground_truth(selected_entry(args.registry, args.receipt), catalog_ids())
        return proof
    if action == 'benchmark':
        from phase13_eval.performance import benchmark
        return benchmark(manifest, args.output, args.owner_db)['summaries']

    snapshot = None
    if action == 'compare-knowledge':
        from owner_feedback.knowledge import load_version
        from owner_feedback.repository import Repository
        from owner_feedback.splits import SplitGuard
        approved_guard = SplitGuard.load(args.reserved_split)
        required_guard = guard_for_evaluation(args.registry)
        if (not required_guard.receipt_ids <= approved_guard.receipt_ids or
                not required_guard.document_groups <= approved_guard.document_groups or
                not required_guard.source_hashes <= approved_guard.source_hashes):
            raise ValueError('Knowledge approval guard must protect all registered holdout inputs')
        snapshot = load_version(Repository(args.owner_db), approved_guard, args.knowledge_version)
    feedback = feedback_membership(args.owner_db)
    training = training_membership(args.training_export)
    audit = audit_dataset(manifest, args.registry, feedback=feedback, training=training, snapshot=snapshot)
    if action == 'audit-dataset':
        new_report(args.output, audit)
        return {'blocking_issues': audit['blocking_issues'], 'counts': audit['counts'], 'report': str(args.output)}
    if action == 'predict':
        from phase13_eval.runner import run_predictions
        if audit['blocking_issues']:
            raise ValueError('Dataset audit found blockers. Run audit-dataset for details.')
        plans = [(row['receipt_id'], input_plan(row)) for row in audit['dataset'] if row['category'] == args.category]
        if not plans:
            raise ValueError('No genuine receipts are registered for this category')
        row = run_predictions(manifest, args.category, plans, args.output)
        return {'receipts': len(row['receipts']), 'failed': sum(r['status'] == 'failed' for r in row['receipts']),
                'prediction_manifest': str(args.output / 'prediction_manifest.json')}
    if action == 'score':
        from phase13_eval.reports import score_predictions
        return score_predictions(manifest, read_json(args.predictions), audit, args.output)['summary']
    if action == 'compare-knowledge':
        from phase13_eval.adaptive import compare_knowledge
        return compare_knowledge(manifest, audit, snapshot, args.output)['comparison']
    raise ValueError('Unknown evaluation command')


def main():
    parser = configure()
    args = parser.parse_args()
    try:
        # This disables Paddlex host checks. The manifest requires the same cached model payload.
        os.environ.setdefault('PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK', 'True')
        result = dispatch(args)
        print(json.dumps(result, ensure_ascii=True, indent=2))
    except (ValueError, OSError, KeyError) as error:
        parser.exit(2, f'{error}\n')


if __name__ == '__main__':
    main()

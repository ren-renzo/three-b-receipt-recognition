"""Operate the local receipt feedback repository and approved knowledge."""
import argparse
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from receipt_io import ROOT, read_json, write_json
from owner_feedback.contracts import REVIEW_FIELDS
from owner_feedback.knowledge import activate, build_version, candidate_reports, decide_candidate, generate
from owner_feedback.projection import reviewed_receipt
from owner_feedback.repository import FeedbackError, Repository
from owner_feedback.reviews import inspect_request, list_requests, register, submit, supplemental_request
from owner_feedback.splits import SplitGuard
from owner_feedback.training import export_dataset

DEFAULT_DB = ROOT / 'outputs' / 'phase12' / 'feedback.sqlite3'


def publish_json(path, value):
    if path.exists():
        raise FeedbackError('Export target already exists. Choose a new path.')
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as directory:
        draft = Path(directory) / 'export.json'
        write_json(draft, value)
        os.link(draft, path)


def configure_cli():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=DEFAULT_DB)
    parser.add_argument('--reserved-split', type=Path, help='Additional manifest of held-out receipts and documents')
    commands = parser.add_subparsers(dest='command', required=True)
    init = commands.add_parser('init', help='Initialize or migrate an independent SQLite database')
    init.add_argument('--origin', choices=['OWNER', 'SIMULATED'])
    ingest = commands.add_parser('register', help='Register an immutable extraction and its review requests')
    ingest.add_argument('extraction', type=Path)
    ingest.add_argument('--document-group')
    ingest.add_argument('--supersede', metavar='CURRENT_FINGERPRINT')
    listing = commands.add_parser('list', help='List pending and deferred reviews by default')
    listing.add_argument('--receipt')
    listing.add_argument('--kind', choices=sorted(REVIEW_FIELDS))
    listing.add_argument('--fingerprint')
    listing.add_argument('--state', nargs='+', choices=['PENDING', 'DEFERRED', 'RESOLVED', 'REJECTED', 'SUPERSEDED', 'ALL'],
                         default=['PENDING', 'DEFERRED'])
    inspect = commands.add_parser('inspect')
    inspect.add_argument('--receipt', required=True)
    inspect.add_argument('--review', required=True)
    inspect.add_argument('--fingerprint')
    add = commands.add_parser('add-review', help='Register a missing row or a layout confirmation')
    add.add_argument('--receipt', required=True)
    add.add_argument('--fingerprint', required=True)
    add.add_argument('--kind', required=True, choices=['missing_product', 'receipt_layout'])
    add.add_argument('--reviewer', required=True)
    add.add_argument('--reason', required=True)
    add.add_argument('--region', type=int, action='append', default=[])
    decision = commands.add_parser('submit', help='Submit a JSON decision or atomic batch')
    decision.add_argument('decisions', type=Path)
    reviewed = commands.add_parser('export-reviewed')
    reviewed.add_argument('--receipt', required=True)
    reviewed.add_argument('--fingerprint')
    reviewed.add_argument('--output', type=Path, required=True)
    commands.add_parser('generate-candidates')
    commands.add_parser('candidates', help='Inspect current candidate validation and conflicts')
    decide = commands.add_parser('decide-candidate')
    decide.add_argument('candidate_id')
    decide.add_argument('action', choices=['approve', 'reject', 'revoke'])
    decide.add_argument('--reviewer', required=True)
    decide.add_argument('--reason', required=True)
    build = commands.add_parser('build-version')
    build.add_argument('--reviewer', required=True)
    build.add_argument('--candidate', action='append', default=[])
    for name in ('activate', 'rollback'):
        selection = commands.add_parser(name)
        selection.add_argument('version_id', help='Snapshot ID or BASELINE')
        selection.add_argument('--reviewer', required=True)
        selection.add_argument('--reason', required=True)
    training = commands.add_parser('export-training')
    training.add_argument('--output', type=Path, required=True)
    audit = commands.add_parser('audit')
    audit.add_argument('--limit', default=100, type=int)
    evaluate = commands.add_parser('evaluate', help='Run synthetic evaluation in its own temporary SIMULATED repository')
    evaluate.add_argument('--output-dir', type=Path, required=True)
    evaluate.add_argument('--baseline-dir', type=Path, default=ROOT / 'outputs' / 'phase12' / 'baseline')
    return parser


def dispatch(args):
    repository = Repository(args.db)
    command = args.command
    if command == 'init':
        return repository.initialize(args.origin)
    if command == 'register':
        return register(repository, read_json(args.extraction), args.extraction, args.document_group, args.supersede)
    if command == 'list':
        states = None if 'ALL' in args.state else args.state
        return list_requests(repository, args.receipt, args.kind, states, args.fingerprint)
    if command == 'inspect':
        return inspect_request(repository, args.receipt, args.review, args.fingerprint)
    if command == 'add-review':
        return supplemental_request(repository, args.receipt, args.fingerprint, args.kind,
                                    args.reason, args.reviewer, args.region)
    if command == 'submit':
        payload = read_json(args.decisions)
        return submit(repository, [payload] if isinstance(payload, dict) else payload)
    if command == 'export-reviewed':
        result = reviewed_receipt(repository, args.receipt, args.fingerprint)
        publish_json(args.output, result)
        return {'receipt_id': result['receipt_id'], 'status': result['status'], 'output': str(args.output)}
    if command == 'audit':
        if not 1 <= args.limit <= 10000:
            raise FeedbackError('Audit limit must be between 1 and 10000')
        with repository.transaction() as db:
            return [dict(row) | {'details': json.loads(row['details'])}
                    for row in db.execute('SELECT * FROM audit ORDER BY id DESC LIMIT ?', (args.limit,))]
    guard = SplitGuard.load(args.reserved_split)
    if command == 'generate-candidates':
        return generate(repository, guard)
    if command == 'candidates':
        return candidate_reports(repository, guard)
    if command == 'decide-candidate':
        return decide_candidate(repository, guard, args.candidate_id, args.action, args.reviewer, args.reason)
    if command == 'build-version':
        return build_version(repository, guard, args.reviewer, args.candidate)
    if command in {'activate', 'rollback'}:
        return activate(repository, guard, args.version_id, args.reviewer, args.reason, command)
    if command == 'export-training':
        return export_dataset(repository, guard, args.output)
    if command == 'evaluate':
        from evaluate_phase12 import evaluate
        return evaluate(args.output_dir, args.baseline_dir, guard)
    raise FeedbackError('Unknown feedback command')


def main():
    parser = configure_cli()
    args = parser.parse_args()
    try:
        result = dispatch(args)
        print(json.dumps(result, default=str, indent=2))
    except (ValueError, OSError, sqlite3.Error) as error:
        parser.exit(2, f'{error}\n')


if __name__ == '__main__':
    main()

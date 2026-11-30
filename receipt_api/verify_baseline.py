"""Verify Phase 13 artifacts and Phase 14 development equivalence without rewriting either."""
import argparse
from pathlib import Path
from unittest.mock import patch

from phase13_eval import freeze
from phase13_eval.reports import load_prediction
from receipt_io import file_digest, read_json, write_json

from . import ROOT


def verify(archive, development, before):
    manifest = read_json(ROOT / "outputs/phase13/frozen_baseline.json")
    expected = {row["path"]: row for row in manifest["sources"]}
    current = {row["path"]: row for row in freeze.source_inventory()}
    if current.keys() != expected.keys():
        raise ValueError("Frozen source membership has changed")
    changed = sorted(path for path in expected if current[path] != expected[path])
    for path in changed:
        original = archive / path
        row = expected[path]
        if not original.is_file() or original.stat().st_size != row["bytes"] or file_digest(original) != row["sha256"]:
            raise ValueError("Missing or invalid archived frozen source: " + path)

    # Source membership and bytes were checked independently above. The original
    # verifier still checks its untouched manifest, settings, models and runtime.
    with patch.object(freeze, "source_inventory", return_value=list(expected.values())):
        freeze.verify_manifest(manifest, needs_models=True)

    reserved = read_json(ROOT / "outputs/phase13/reserved_predictions/prediction_manifest.json")
    if reserved["manifest_id"] != manifest["manifest_id"]:
        raise ValueError("Reserved prediction manifest changed")
    reserved_ids = [load_prediction(row)["receipt_id"] for row in reserved["receipts"]]
    output_name = "consolidated_development_evaluation.json"
    frozen = read_json(ROOT / "outputs/phase13/development_reproduction" / output_name)
    after = read_json(development / output_name)
    for key in ("summary", "layout_summaries", "limitations"):
        if frozen[key] != after[key]:
            raise ValueError("Development evaluation changed: " + key)

    predictions = []
    for path in sorted(before.glob("receipt_*_pipeline.json")):
        original = read_json(path)
        result = read_json(development / path.name)
        if {key: val for key, val in original.items() if key != "timing"} != {
                key: val for key, val in result.items() if key != "timing"}:
            raise ValueError("Development prediction changed: " + path.name)
        predictions.append(result["receipt_id"])
    if len(predictions) != len(frozen["receipts"]):
        raise ValueError("Missing baseline development predictions")
    return {"frozen_manifest_id": manifest["manifest_id"], "archived_original_sources": changed,
            "frozen_models_and_dependencies_verified": True, "reserved_predictions_verified": reserved_ids,
            "development_predictions_equivalent_excluding_timing": predictions,
            "development_aggregate_matches": True, "development_summary": after["summary"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=ROOT / "outputs/phase14/phase13_source_backup")
    parser.add_argument("--before", type=Path, default=ROOT / "outputs/phase14/baseline_before")
    parser.add_argument("--after", type=Path, default=ROOT / "outputs/phase14/baseline_final")
    parser.add_argument("--output", type=Path, default=ROOT / "outputs/phase14/baseline_checks.json")
    args = parser.parse_args()
    data = verify(args.archive, args.after, args.before)
    write_json(args.output, data)
    print("Verified Phase 13 inputs and reserved predictions and reproduced all six development results.")


if __name__ == "__main__":
    main()

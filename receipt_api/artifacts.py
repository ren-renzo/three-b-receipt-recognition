"""Private receipt artifacts and path-free public evidence."""
import re
import shutil
from pathlib import Path
from time import time

from receipt_io import file_digest, read_json

from .config import ServiceError
from .store import new_id

PATH_KEYS = {"path", "ocr_source", "crop_paths", "diagnostics", "raw_image", "source_image"}
ID_KEYS = {"product_id", "matched_product_id", "suggested_product_id", "catalog_product_id"}
ABSOLUTE = re.compile(r"(?:[A-Za-z]:[\\/]|\\\\|(?:^|[\s'\"])/(?:[^/\s]+/))")
MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
        ".heic": "image/heic", ".json": "application/json"}
SCRATCH_NAMES = {
    "incoming": re.compile("upload-[a-z0-9_]{8}"),
    "receipts": re.compile("[a-f0-9]{32}[.](jpg|png|heic)"),
    "attempts": re.compile("[a-f0-9]{32}"),
}


def url(receipt, artifact):
    return f"/api/v1/receipts/{receipt}/artifacts/{artifact}"


def safe(value, paths=None, key=""):
    paths = paths or {}
    if isinstance(value, dict):
        return {name: safe(item, paths, name) for name, item in value.items()}
    if isinstance(value, list):
        return [safe(item, paths, key) for item in value]
    if isinstance(value, str):
        normalized = value.replace("\\", "/").casefold()
        if normalized in paths:
            return paths[normalized]
        if key in PATH_KEYS or key.endswith(("_path", "_paths", "_source_path")):
            return None
        if ABSOLUTE.search(value):
            return "[redacted]"
    if key in ID_KEYS and type(value) is int:
        return str(value)
    return value


def evidence_map(store, receipt, rows):
    return {store.path(row["path"]).as_posix().casefold(): url(receipt, row["id"]) for row in rows}


def kind(path, directory):
    if path.name == "extraction.json":
        return "extraction"
    if path.name == "diagnostic.json":
        return "diagnostic"
    section = path.relative_to(directory).parts[0]
    if section in {"field_recovery", "description_recovery"}:
        return section
    return "ocr" if path.suffix == ".json" else "processed_image"


def collect(store, directory):
    records = []
    for path in sorted(directory.rglob("*")):
        if path.is_file() and path.suffix in MIME:
            relative = store.relative(path)
            records.append((new_id(), relative, path.stat().st_size, file_digest(path), kind(path, directory)))
    return records


def cleanup(store):
    """Delete only aged scratch paths unreachable from the original receipt or artifact index."""
    removed = 0
    cutoff = time() - store.settings.retention
    with store.tx(True) as db:
        protected = {row[0] for row in db.execute("SELECT path FROM artifacts")}
        protected.update(row[0] for row in db.execute("SELECT source FROM jobs"))
        active = {row[0] for row in db.execute("SELECT owner FROM jobs WHERE owner IS NOT NULL")}
        for name in ("incoming", "receipts", "attempts"):
            root = store.path(name)
            for path in root.iterdir():
                if (not SCRATCH_NAMES[name].fullmatch(path.name)
                        or path.is_symlink() or not path.resolve().is_relative_to(root)):
                    continue
                if path.stat().st_mtime >= cutoff or path.name in active:
                    continue
                relative = store.relative(path)
                if relative in protected or any(item.startswith(relative + "/") for item in protected):
                    continue
                if path.is_dir():
                    if any(p.is_file() and p.stat().st_mtime >= cutoff for p in path.rglob("*")):
                        continue
                    shutil.rmtree(path)
                else:
                    path.unlink()
                removed += 1
    return removed


def checked_path(store, row):
    path = store.path(row["path"])
    if not path.is_file() or file_digest(path) != row["sha256"]:
        raise ServiceError(503, "evidence_integrity_error")
    return path


def read_result(store, job):
    if job["state"] != "COMPLETED":
        raise ServiceError(409, "result_unavailable")
    rows = store.artifacts(job["receipt_id"])
    match = next((row for row in rows if row["path"] == job["result"]), None)
    if match is None:
        raise ServiceError(503, "evidence_integrity_error")
    path = checked_path(store, match)
    return read_json(path), path, rows

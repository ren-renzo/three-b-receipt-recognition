"""Validated operator configuration. Settings are never serialized to HTTP."""
from dataclasses import dataclass, field
import hmac
import ipaddress
import json
import os
from pathlib import Path
import re

from . import ROOT

SCOPES = {"recognition", "review", "catalog_admin", "knowledge_admin"}
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}\Z")
FORMATS = {"JPEG": "jpg", "PNG": "png", "HEIF": "heic"}


class ServiceError(Exception):
    def __init__(self, status, code):
        self.status, self.code = status, code


@dataclass(frozen=True)
class Credential:
    actor: str
    tenant: str
    scopes: frozenset
    token: bytes = field(repr=False)


@dataclass(frozen=True)
class Settings:
    storage: Path
    jobs: Path
    feedback: Path
    credentials: tuple = field(repr=False)
    host: str = "127.0.0.1"
    port: int = 8765
    mode: str = "local"
    max_upload: int = 15 * 1024**2
    max_json: int = 4 * 1024**2
    max_pixels: int = 20_000_000
    max_dimension: int = 6000
    formats: tuple = tuple(FORMATS)
    queue_size: int = 12
    concurrency: int = 1
    timeout: int = 240
    max_attempts: int = 3
    lease: int = 20
    quota: int = 4 * 1024**3
    attempt_bytes: int = 196 * 1024**2
    retention: int = 7 * 86_400
    upload_slots: int = 4
    requests_per_minute: int = 180
    origins: tuple = ()
    log_level: str = "INFO"
    model_cache: Path | None = None
    defaults: dict = field(default_factory=lambda: {
        "deskew": True, "description_recovery": False, "financial_recovery": False,
        "supplier_profile": None,
    })

    @classmethod
    def from_env(cls, *, require_auth=True):
        def env(key, default=None):
            return os.getenv("RECEIPT_API_" + key, default)

        def number(key, default, low, high):
            value = int(env(key, str(default)))
            if not low <= value <= high:
                raise ValueError("Invalid numeric setting " + key)
            return value

        root = Path(env("STORAGE", str(ROOT / "outputs/phase14/private"))).resolve()
        credentials = []
        tokens = set()
        actors = set()
        for row in json.loads(env("CREDENTIALS", "[]")):
            actor, tenant = row["actor"], row["tenant"]
            token = row["token"].encode("ascii")
            scopes = frozenset(row["scopes"])
            if (not IDENTIFIER.fullmatch(actor) or not IDENTIFIER.fullmatch(tenant)
                    or not 32 <= len(token) <= 512 or not re.fullmatch(rb"[!-~]+", token)
                    or not scopes or not scopes <= SCOPES
                    or token in tokens or actor in actors):
                raise ValueError("Invalid or duplicate service credential")
            credentials.append(Credential(actor, tenant, scopes, token))
            tokens.add(token)
            actors.add(actor)
        host, mode = env("HOST", "127.0.0.1"), env("MODE", "local")
        if (require_auth and not credentials) or not ipaddress.ip_address(host).is_loopback or mode not in {"local", "test"}:
            raise ValueError("Loopback mode and at least one service credential are required")
        formats = tuple(env("FORMATS", "JPEG,PNG,HEIF").split(","))
        origins = tuple(filter(None, env("ORIGINS", "").split(",")))
        if any(item not in FORMATS for item in formats):
            raise ValueError("Invalid image format")
        from urllib.parse import urlsplit
        for origin in origins:
            parts = urlsplit(origin)
            if (parts.scheme not in {"http", "https"} or not parts.hostname
                    or parts.username or parts.password or parts.path or parts.query or parts.fragment
                    or "*" in origin):
                raise ValueError("Invalid CORS origin")
        defaults = cls(root, root / "jobs.sqlite3", root / "feedback.sqlite3", ()).defaults
        overrides = json.loads(env("DEFAULT_OPTIONS", "{}"))
        if not isinstance(overrides, dict) or not overrides.keys() <= defaults.keys():
            raise ValueError("Invalid default recognition options")
        defaults.update(overrides)
        if any(type(defaults[key]) is not bool for key in ("deskew", "description_recovery", "financial_recovery")):
            raise ValueError("Default recognition switches must be booleans")
        from supplier_code_extractor import load_supplier_profiles
        if defaults["supplier_profile"] is not None and (
            not isinstance(defaults["supplier_profile"], str)
            or defaults["supplier_profile"] not in load_supplier_profiles()
        ):
            raise ValueError("Invalid default supplier profile")
        cache = Path(env("MODEL_CACHE")).resolve() if env("MODEL_CACHE") else None
        if cache and not cache.is_dir():
            raise ValueError("Model cache directory is missing")
        log_level = env("LOG_LEVEL", "INFO")
        if log_level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
            raise ValueError("Invalid log level")
        jobs = Path(env("JOB_DB", str(root / "jobs.sqlite3"))).resolve()
        feedback = Path(env("FEEDBACK_DB", str(root / "feedback.sqlite3"))).resolve()
        if jobs == feedback:
            raise ValueError("Job and feedback databases must be distinct")
        return cls(root, jobs, feedback, tuple(credentials), host, number("PORT", 8765, 1024, 65535), mode,
                   max_upload=number("MAX_UPLOAD", 15*1024**2, 1024, 100*1024**2),
                   max_json=number("MAX_JSON", 4*1024**2, 1024, 32*1024**2),
                   max_pixels=number("MAX_PIXELS", 20_000_000, 1, 45_000_000),
                   max_dimension=number("MAX_DIMENSION", 6000, 1, 12000), formats=formats,
                   queue_size=number("QUEUE_SIZE", 12, 1, 1000),
                   concurrency=number("WORKERS", 1, 1, 1),
                   timeout=number("TIMEOUT_SECONDS", 240, 5, 3600),
                   max_attempts=number("MAX_ATTEMPTS", 3, 1, 10),
                   lease=number("LEASE_SECONDS", 20, 5, 120),
                   quota=number("QUOTA_BYTES", 4*1024**3, 1024**2, 1024**4),
                   attempt_bytes=number("ATTEMPT_BYTES", 196*1024**2, 1024**2, 1024**3),
                   retention=number("ORPHAN_RETENTION_SECONDS", 7*86400, 3600, 365*86400),
                   upload_slots=number("UPLOAD_SLOTS", 4, 1, 16),
                   requests_per_minute=number("REQUESTS_PER_MINUTE", 180, 10, 6000),
                   origins=origins, log_level=log_level, model_cache=cache, defaults=defaults)

    def authenticate(self, header, scope):
        scheme, _, token = header.partition(" ")
        actor = None
        if scheme.lower() == "bearer" and 32 <= len(token) <= 512:
            given = token.encode("utf-8")
            for credential in self.credentials:
                if hmac.compare_digest(given, credential.token):
                    actor = credential
        if actor is None:
            raise ServiceError(401, "authentication_required")
        if scope and scope not in actor.scopes:
            raise ServiceError(403, "scope_required")
        return actor

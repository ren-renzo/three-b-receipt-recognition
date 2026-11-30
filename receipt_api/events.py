"""Structured service audit output containing operational identifiers only."""
import json
import logging

from . import VERSION

LOGGER = logging.getLogger("receipt_api")


def configure(level):
    if not LOGGER.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        LOGGER.addHandler(handler)
    LOGGER.setLevel(level)
    LOGGER.propagate = False


def log(event, **fields):
    LOGGER.info(json.dumps({"event": event, "service_version": VERSION, **fields},
                           separators=(",", ":")))

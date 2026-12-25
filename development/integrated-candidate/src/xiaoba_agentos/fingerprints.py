"""Byte-compatible fingerprints for stored records and files."""

import hashlib
import json
from pathlib import Path
from typing import Any


def canonical_json(value: Any) -> str:
    """Legacy records permit non-finite numbers. Keep their exact encoding."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def strict_json(value: Any) -> str:
    """Scores, review receipts and validation records reject NaN and infinity."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def json_digest(value: Any) -> str:
    return sha256_text(canonical_json(value))


def strict_json_digest(value: Any) -> str:
    return sha256_text(strict_json(value))


def sha256_file(path: Path) -> str:
    """Hash from a single open stream without holding the whole file in memory."""
    with path.open("rb", buffering=0) as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()

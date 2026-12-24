"""Classifications shared by input inspection and execution."""

import json
import os
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path


class InputAssessmentError(ValueError):
    status: str


class ReadError(InputAssessmentError):
    status = "read-error"


class SourceInputReject(InputAssessmentError):
    status = "source-input-reject"


def read_artifact(path, description):
    """Read a saved model, table or dictionary needed by the selected operation."""
    try:
        return Path(path).read_bytes()
    except OSError as exc:
        raise ReadError(f"{description}: {exc}") from exc


def source_file_key(path):
    path = Path(path).resolve()
    stat = path.stat()
    return str(path), stat.st_size, stat.st_mtime_ns


BATCH_SOURCE_DIGEST = "TSCB_BATCH_SOURCE_DIGEST"
_source_digest = ContextVar("batch_source_digest", default=None)


@contextmanager
def use_batch_source_digest(binding):
    token = _source_digest.set(binding)
    try:
        yield
    finally:
        _source_digest.reset(token)


def batch_source_digest(path):
    """Reuse the batch parent's digest only for the same physical file state."""
    binding = _source_digest.get() or os.environ.get(BATCH_SOURCE_DIGEST)
    if binding is not None:
        name, size, mtime, digest = json.loads(binding)
        if (name, size, mtime) == source_file_key(path):
            return digest
    return None

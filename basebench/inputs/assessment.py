"""Classifications shared by input inspection and execution."""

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

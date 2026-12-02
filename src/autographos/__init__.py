"""AutographOS Verify API client."""
from .client import (
    API_VERSION,
    FileError,
    FileResult,
    VerifyClient,
    VerifyFile,
    VerifyResponse,
    default_request_id,
)
from .errors import VerifyError, VerifyResponseError

__version__ = "0.0.1"
__all__ = [
    "API_VERSION",
    "FileError",
    "FileResult",
    "VerifyClient",
    "VerifyError",
    "VerifyFile",
    "VerifyResponse",
    "VerifyResponseError",
    "default_request_id",
]

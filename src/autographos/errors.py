from typing import Optional


class VerifyError(Exception):
    """A request-level failure. `retryable` says whether sending the same request again can help."""

    def __init__(self, code: str, http_status: Optional[int], retryable: bool, message: str = "") -> None:
        super().__init__("%s%s" % (code, (": " + message) if message else ""))
        self.code = code
        self.http_status = http_status
        self.retryable = retryable
        self.message = message


class VerifyResponseError(Exception):
    """Verify answered 200 but the body doesn't match the v1 contract. Treat as a failure:
    never act on a badge from a response that raised this."""

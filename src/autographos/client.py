"""Client for AutographOS Verify API v1.

One call verifies 1-25 files that belong to one claim. The response is checked against the
v1 contract before anything is returned: a body that doesn't match raises
VerifyResponseError, so a caller never acts on a badge it couldn't parse.
"""
import base64
import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

import requests

from .errors import VerifyError, VerifyResponseError

API_VERSION = "1"
MAX_FILES = 25

BADGES = ("verified", "altered", "high_risk", "needs_review", "not_checked")
MATCH_TYPES = ("exact", "perceptual", "none")

ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,64}")
REQUEST_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")
CODE_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
REF_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
VERSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,31}")
SHA256_RE = re.compile(r"[0-9a-f]{64}")
TIME_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?(Z|[+-]\d{2}:\d{2})")
MAX_REASONS = 32
MAX_RETRY_AFTER = 30.0


@dataclass(frozen=True)
class VerifyFile:
    """One file to verify. file_id is your stable id for the stored file (1-64 of [A-Za-z0-9._:-])."""

    file_id: str
    content: bytes
    sha256: str = ""

    def digest(self) -> str:
        return self.sha256 or hashlib.sha256(self.content).hexdigest()


@dataclass(frozen=True)
class FileError:
    code: str
    retryable: bool
    message: str = ""


@dataclass(frozen=True)
class FileResult:
    """Verify's answer for one file. `raw` is the full result object from the API."""

    file_id: str
    status: str
    badge: str
    passed: bool
    match_type: str
    reasons: List[str]
    error: Optional[FileError]
    raw: Dict[str, Any] = field(repr=False)

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    @property
    def registry_status(self) -> Optional[str]:
        """registered, submitted, unregistered, unavailable or not_applicable (None on a file error)."""
        registry = self.raw.get("registry")
        return registry.get("status") if isinstance(registry, dict) else None

    @property
    def certificate(self) -> Optional[Dict[str, Any]]:
        """The registry certificate block for a registered or just-submitted photo, else None."""
        registry = self.raw.get("registry")
        cert = registry.get("certificate") if isinstance(registry, dict) else None
        return cert if isinstance(cert, dict) else None

    def sealed_envelopes(self) -> Dict[str, bytes]:
        """The sealed capture record(s) for a photo minted in this call, segment -> DER bytes
        (CMS AuthEnvelopedData encrypted to your key). Verify returns them only once, in the
        response that minted them, so store them if you need them. Empty when there are none."""
        cert = self.certificate or {}
        envelopes = cert.get("sealed_envelopes")
        if not isinstance(envelopes, dict):
            return {}
        out = {}
        for segment, value in envelopes.items():
            if isinstance(segment, str) and isinstance(value, str):
                out[segment] = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        return out


@dataclass(frozen=True)
class VerifyResponse:
    request_id: str
    claim_id: str
    verification_id: str
    rules_version: str
    verified_at: str
    replayed: bool
    results: List[FileResult]
    raw: Dict[str, Any] = field(repr=False)


def default_request_id(claim_id: str, files: Sequence[VerifyFile]) -> str:
    """Stable for the same claim and the same ordered files, so a retry replays the
    earlier answer instead of counting as a new submission."""
    listing = "\n".join(f.file_id + ":" + f.digest() for f in files)
    return "req:" + hashlib.sha256((claim_id + "\n" + listing).encode("utf-8")).hexdigest()[:40]


class VerifyClient:
    """
    client = VerifyClient(api_key, url="https://<host>/v1/verify")
    response = client.verify("clm_123", [VerifyFile("photo-1", data)])
    """

    def __init__(
        self,
        api_key: str,
        url: str,
        connect_timeout: float = 5.0,
        read_timeout: float = 60.0,
        max_retries: int = 1,
        session: Optional[requests.Session] = None,
    ) -> None:
        if not api_key:
            raise ValueError("api_key is required")
        if not url.startswith("https://"):
            raise ValueError("url must be https")
        self.api_key = api_key
        self.url = url
        self.timeout = (connect_timeout, read_timeout)
        self.max_retries = max(0, int(max_retries))
        self.session = session or requests.Session()

    def verify(
        self,
        claim_id: str,
        files: Sequence[VerifyFile],
        request_id: Optional[str] = None,
    ) -> VerifyResponse:
        """Verify 1-25 files of one claim. Results come back in the order of `files`.

        Raises VerifyError for a request-level failure (check .retryable) and
        VerifyResponseError when the answer doesn't match the v1 contract.
        """
        files = list(files)
        check_request(claim_id, files)
        digests = [f.digest() for f in files]
        request_id = request_id or default_request_id(claim_id, files)
        if not REQUEST_ID_RE.fullmatch(request_id):
            raise ValueError("request_id must be 1-128 characters from [A-Za-z0-9._:-]")

        request_part = json.dumps({
            "request_id": request_id,
            "claim_id": claim_id,
            "files": [{"file_id": f.file_id, "sha256": d} for f, d in zip(files, digests)],
        })
        # The request part must come first, then one file part per files[] entry, in order.
        # filename is always "file": real names can carry personal data.
        parts = [("request", (None, request_part, "application/json"))]
        parts += [("file", ("file", f.content, "application/octet-stream")) for f in files]
        headers = {"X-API-Key": self.api_key, "Accept": "application/json"}

        attempt = 0
        while True:
            try:
                resp = self.session.post(
                    self.url, headers=headers, files=parts, timeout=self.timeout, allow_redirects=False
                )
            except requests.RequestException as exc:
                error = VerifyError("network_error", None, True, str(exc.__class__.__name__))
                wait = 2.0
            else:
                if resp.status_code == 200:
                    return parse_response(json_body(resp), request_id, files, digests)
                error = error_from(resp)
                wait = retry_after(resp)
            if not error.retryable or attempt >= self.max_retries:
                raise error
            attempt += 1
            time.sleep(wait)

    def health(self) -> Dict[str, Any]:
        """GET the health endpoint that belongs to the verify URL: <base>/v1/health for a
        .../v1/verify URL, else <verify URL>/health (the hosted service serves .../verify/health).
        Raises VerifyError if not ok."""
        base = self.url.rstrip("/")
        if base.endswith("/v1/verify") and not base.endswith("/functions/v1/verify"):
            url = base[: -len("/verify")] + "/health"
        else:
            url = base + "/health"
        resp = self.session.get(url, timeout=self.timeout, allow_redirects=False)
        body = json_body(resp)
        if resp.status_code != 200 or not isinstance(body, dict):
            raise VerifyError("unavailable", resp.status_code, True, "health check failed")
        return body


def check_request(claim_id: str, files: List[VerifyFile]) -> None:
    if not isinstance(claim_id, str) or not ID_RE.fullmatch(claim_id):
        raise ValueError("claim_id must be 1-64 characters from [A-Za-z0-9._:-]")
    if not 1 <= len(files) <= MAX_FILES:
        raise ValueError("send 1-%d files per call" % MAX_FILES)
    seen = set()
    for f in files:
        if not isinstance(f, VerifyFile):
            raise TypeError("files must be VerifyFile objects")
        if not ID_RE.fullmatch(f.file_id):
            raise ValueError("file_id must be 1-64 characters from [A-Za-z0-9._:-]")
        if f.file_id in seen:
            raise ValueError("duplicate file_id: " + f.file_id)
        seen.add(f.file_id)
        if not isinstance(f.content, (bytes, bytearray)):
            raise TypeError("content must be bytes")
        if f.sha256 and not SHA256_RE.fullmatch(f.sha256):
            raise ValueError("sha256 must be 64 lowercase hex characters")


def json_body(resp: requests.Response) -> Any:
    try:
        return resp.json()
    except ValueError:
        return None


def error_from(resp: requests.Response) -> VerifyError:
    status = resp.status_code
    body = json_body(resp)
    err = body.get("error") if isinstance(body, dict) else None
    if isinstance(err, dict) and isinstance(err.get("code"), str):
        retryable = err.get("retryable")
        if not isinstance(retryable, bool):
            retryable = status == 429 or status >= 500
        return VerifyError(err["code"], status, retryable, str(err.get("message") or ""))
    # A non-JSON 5xx (for example a Cloud Run timeout) is always retryable.
    return VerifyError("http_%d" % status, status, status == 429 or status >= 500, "")


def retry_after(resp: requests.Response) -> float:
    try:
        return min(MAX_RETRY_AFTER, max(0.0, float(resp.headers.get("Retry-After", "2"))))
    except ValueError:
        return 2.0


def fail(reason: str) -> VerifyResponseError:
    return VerifyResponseError("response does not match the v1 contract: " + reason)


def parse_response(body: Any, request_id: str, files: List[VerifyFile], digests: List[str]) -> VerifyResponse:
    if not isinstance(body, dict):
        raise fail("body is not a JSON object")
    if body.get("request_id") != request_id:
        raise fail("request_id")
    results = body.get("results")
    if not isinstance(results, list) or len(results) != len(files):
        raise fail("results length")
    ref, rules, at = body.get("verification_id"), body.get("rules_version"), body.get("verified_at")
    if not (isinstance(ref, str) and REF_RE.fullmatch(ref)):
        raise fail("verification_id")
    if not (isinstance(rules, str) and VERSION_RE.fullmatch(rules)):
        raise fail("rules_version")
    if not (isinstance(at, str) and TIME_RE.fullmatch(at)):
        raise fail("verified_at")
    parsed = [parse_result(r, f.file_id, d) for r, f, d in zip(results, files, digests)]
    return VerifyResponse(
        request_id=request_id,
        claim_id=str(body.get("claim_id", "")),
        verification_id=ref,
        rules_version=rules,
        verified_at=at,
        replayed=body.get("replayed") is True,
        results=parsed,
        raw=body,
    )


def parse_result(result: Any, file_id: str, digest: str) -> FileResult:
    if not isinstance(result, dict) or result.get("file_id") != file_id:
        raise fail("file_id order")
    badge, passed, match_type = result.get("badge"), result.get("pass"), result.get("match_type")
    if badge not in BADGES:
        raise fail("badge")
    if not isinstance(passed, bool) or passed != (badge == "verified"):
        raise fail("pass")
    if match_type not in MATCH_TYPES:
        raise fail("match_type")
    reasons = result.get("reasons")
    if not isinstance(reasons, list) or len(reasons) > MAX_REASONS:
        raise fail("reasons")
    for reason in reasons:
        if not (isinstance(reason, str) and CODE_RE.fullmatch(reason)):
            raise fail("reason code")
    status = result.get("status")
    error = None
    if status == "ok":
        facts = result.get("file")
        if not isinstance(facts, dict) or facts.get("sha256") != digest:
            raise fail("file.sha256")
    elif status == "error":
        err = result.get("error")
        if (badge != "not_checked" or not isinstance(err, dict)
                or not (isinstance(err.get("code"), str) and CODE_RE.fullmatch(err["code"]))
                or not isinstance(err.get("retryable"), bool)):
            raise fail("file error")
        error = FileError(err["code"], err["retryable"], str(err.get("message") or ""))
    else:
        raise fail("status")
    return FileResult(
        file_id=file_id,
        status=status,
        badge=badge,
        passed=passed,
        match_type=match_type,
        reasons=list(reasons),
        error=error,
        raw=result,
    )

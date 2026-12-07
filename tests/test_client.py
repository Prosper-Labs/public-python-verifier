import hashlib
import json

import pytest
import requests

from autographos import VerifyClient, VerifyError, VerifyFile, VerifyResponseError, default_request_id

URL = "https://verify.example.test/v1/verify"
KEY = "avk_test_aaaaaaaaaaaa_" + "b" * 52
PHOTO = b"\xff\xd8\xff fake jpeg bytes"
PHOTO_SHA = hashlib.sha256(PHOTO).hexdigest()


class FakeResponse:
    def __init__(self, status, body=None, text=None, headers=None):
        self.status_code = status
        self.body = body
        self.text = text
        self.headers = headers or {}

    def json(self):
        if self.body is None:
            raise ValueError("no json")
        return self.body


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.responses.pop(0)


def ok_body(request_id, results):
    return {
        "api_version": "1",
        "rules_version": "2026-11-24-draft",
        "verification_id": "ver_01JABCDEFGHJKMNPQRSTVWXYZ0",
        "request_id": request_id,
        "claim_id": "clm_1",
        "replayed": False,
        "verified_at": "2026-12-02T23:00:00Z",
        "results": results,
    }


def ok_result(file_id="f1", sha=PHOTO_SHA, badge="verified"):
    return {
        "index": 0, "file_id": file_id, "status": "ok", "error": None, "badge": badge,
        "pass": badge == "verified", "match_type": "exact", "reasons": ["registry_exact"],
        "file": {"sha256": sha},
    }


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr("autographos.client.time.sleep", lambda s: None)


def client(responses, **kw):
    session = FakeSession(responses)
    return VerifyClient(KEY, URL, session=session, **kw), session


def test_verify_ok_and_request_layout():
    files = [VerifyFile("f1", PHOTO)]
    rid = default_request_id("clm_1", files)
    c, s = client([FakeResponse(200, ok_body(rid, [ok_result()]))])
    resp = c.verify("clm_1", files)
    assert resp.results[0].badge == "verified" and resp.results[0].passed and resp.results[0].ok
    url, kw = s.calls[0]
    assert url == URL and kw["headers"]["X-API-Key"] == KEY
    assert kw["allow_redirects"] is False
    parts = kw["files"]
    assert parts[0][0] == "request" and parts[1] == ("file", ("file", PHOTO, "application/octet-stream"))
    sent = json.loads(parts[0][1][1])
    assert sent == {"request_id": rid, "claim_id": "clm_1", "files": [{"file_id": "f1", "sha256": PHOTO_SHA}]}


def test_request_id_is_stable_and_depends_on_files():
    a = default_request_id("clm_1", [VerifyFile("f1", PHOTO)])
    assert a == default_request_id("clm_1", [VerifyFile("f1", PHOTO)])
    assert a != default_request_id("clm_1", [VerifyFile("f1", PHOTO + b"x")])


def test_file_error_result():
    files = [VerifyFile("f1", PHOTO)]
    result = {
        "file_id": "f1", "status": "error", "badge": "not_checked", "pass": False, "match_type": "none",
        "reasons": ["corrupt_file"], "error": {"code": "corrupt_file", "retryable": False, "message": "x"},
    }
    c, _ = client([FakeResponse(200, ok_body("r1", [result]))])
    r = c.verify("clm_1", files, request_id="r1").results[0]
    assert not r.ok and r.error.code == "corrupt_file" and r.error.retryable is False


@pytest.mark.parametrize("mutate", [
    lambda b: b.update(request_id="other"),
    lambda b: b.update(results=[]),
    lambda b: b.update(verified_at="yesterday"),
    lambda b: b["results"][0].update(badge="great"),
    lambda b: b["results"][0].update(**{"pass": True, "badge": "altered"}),
    lambda b: b["results"][0].update(file={"sha256": "0" * 64}),
    lambda b: b["results"][0].update(file_id="f2"),
    lambda b: b["results"][0].update(reasons=["Bad Code"]),
])
def test_bad_response_fails_closed(mutate):
    body = ok_body("r1", [ok_result()])
    mutate(body)
    c, _ = client([FakeResponse(200, body)])
    with pytest.raises(VerifyResponseError):
        c.verify("clm_1", [VerifyFile("f1", PHOTO)], request_id="r1")


def test_non_retryable_error_raises_without_retry():
    body = {"error": {"code": "unauthorized", "message": "nope", "retryable": False}}
    c, s = client([FakeResponse(401, body)])
    with pytest.raises(VerifyError) as e:
        c.verify("clm_1", [VerifyFile("f1", PHOTO)])
    assert e.value.code == "unauthorized" and not e.value.retryable and len(s.calls) == 1


def test_retryable_then_ok():
    files = [VerifyFile("f1", PHOTO)]
    rid = default_request_id("clm_1", files)
    c, s = client([FakeResponse(502, text="<html>"), FakeResponse(200, ok_body(rid, [ok_result()]))])
    assert c.verify("clm_1", files).results[0].badge == "verified"
    assert len(s.calls) == 2


def test_network_error_retried_then_raised():
    c, s = client([requests.ConnectionError(), requests.ConnectionError()])
    with pytest.raises(VerifyError) as e:
        c.verify("clm_1", [VerifyFile("f1", PHOTO)])
    assert e.value.code == "network_error" and e.value.retryable and len(s.calls) == 2


@pytest.mark.parametrize("claim, files", [
    ("bad claim", [VerifyFile("f1", PHOTO)]),
    ("clm_1", []),
    ("clm_1", [VerifyFile("f1", PHOTO), VerifyFile("f1", PHOTO)]),
    ("clm_1", [VerifyFile("f%d" % i, PHOTO) for i in range(26)]),
    ("clm_1", [VerifyFile("f1", PHOTO, sha256="ABC")]),
])
def test_invalid_requests_rejected_locally(claim, files):
    c, s = client([])
    with pytest.raises(ValueError):
        c.verify(claim, files)
    assert s.calls == []


def test_requires_https():
    with pytest.raises(ValueError):
        VerifyClient(KEY, "http://insecure.test/v1/verify")


def test_health_url():
    c, s = client([FakeResponse(200, {"status": "ok", "api_version": "1"})])
    assert c.health()["status"] == "ok"
    assert s.calls[0][0] == "https://verify.example.test/v1/health"


def test_health_url_hosted():
    s = FakeSession([FakeResponse(200, {"status": "ok"})])
    c = VerifyClient(KEY, url="https://abc.supabase.co/functions/v1/verify", session=s)
    assert c.health()["status"] == "ok"
    assert s.calls[0][0] == "https://abc.supabase.co/functions/v1/verify/health"


def test_registry_and_sealed_envelopes():
    import base64 as b64
    sealed = b"\x30\x82 sealed der"
    result = ok_result()
    result["registry"] = {
        "status": "submitted",
        "certificate": {"path": "payloads/x.cer", "sealed_envelopes": {
            "capture": b64.urlsafe_b64encode(sealed).decode().rstrip("=")}},
    }
    request_id = default_request_id("clm_1", [VerifyFile("f1", PHOTO)])
    s = FakeSession([FakeResponse(200, ok_body(request_id, [result]))])
    r = VerifyClient(KEY, url=URL, session=s).verify("clm_1", [VerifyFile("f1", PHOTO)]).results[0]
    assert r.registry_status == "submitted"
    assert r.certificate["path"] == "payloads/x.cer"
    assert r.sealed_envelopes() == {"capture": sealed}


def test_no_registry_block():
    request_id = default_request_id("clm_1", [VerifyFile("f1", PHOTO)])
    s = FakeSession([FakeResponse(200, ok_body(request_id, [ok_result()]))])
    r = VerifyClient(KEY, url=URL, session=s).verify("clm_1", [VerifyFile("f1", PHOTO)]).results[0]
    assert r.certificate is None and r.sealed_envelopes() == {}

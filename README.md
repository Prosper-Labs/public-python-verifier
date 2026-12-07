# autographos

Python client for the AutographOS Verify API (v1). It sends 1–25 files of one claim and returns a
badge per file: `verified`, `altered`, `high_risk`, `needs_review` or `not_checked`.

```
pip install autographos
```

Depends only on `requests`. No native code, no file or OS access.

**Docs:** [Quickstart](docs/quickstart.md) · [API reference](docs/api-reference.md) ·
[OpenAPI spec](docs/openapi.yaml)

## Use

```python
from autographos import VerifyClient, VerifyFile, VerifyError, VerifyResponseError

client = VerifyClient(api_key, url="https://qfgehheqewlqjkcjvmwz.supabase.co/functions/v1/verify")

try:
    response = client.verify("clm_123", [VerifyFile("photo-1", photo_bytes)])
except VerifyError as e:
    # Request-level failure. Retry later only if e.retryable.
    ...
except VerifyResponseError:
    # The answer didn't match the v1 contract. Never act on it.
    ...

for result in response.results:          # same order as the files you sent
    print(result.file_id, result.badge, result.reasons)
    if not result.ok:
        print("not checked:", result.error.code, "retryable:", result.error.retryable)
```

- **Safe retries.** If you don't pass `request_id`, one is derived from the claim and the exact
  files, so sending the same request again replays the earlier answer instead of counting as a
  new submission.
- **Fails closed.** Every 200 response is checked against the v1 contract (ids, order, digests,
  badge/pass consistency). Anything off raises `VerifyResponseError`.
- **Retries.** Network errors, 429 and 5xx are retried once by default (`max_retries`), honouring
  `Retry-After` up to 30 s.
- **Privacy.** File parts are always sent with the name `file`, since real file names can carry
  personal data. The full API result (including any GPS) is in `result.raw`; store it only where
  your access rules allow.

- **Registry.** `result.registry_status`, `result.certificate` and `result.sealed_envelopes()`
  (the sealed capture record, returned only in the response that registered the photo).

`result.raw` and `response.raw` hold the full JSON for fields this client doesn't model yet
(`c2pa`, `matches`, PDF `items`).

## Releasing

Bump `version` in `pyproject.toml` and `__version__` in `src/autographos/__init__.py`, then publish
a GitHub release tagged `v<version>`. The `publish` workflow tests, builds and uploads to PyPI
through Trusted Publishing.

## License

MIT

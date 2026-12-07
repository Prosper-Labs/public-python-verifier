# Quickstart: verify claim photos from Python

This guide takes you from nothing to a badge for every photo in a claim. It takes about ten
minutes. The full field-by-field contract is in the [API reference](api-reference.md), and a
machine-readable spec is in [openapi.yaml](openapi.yaml).

## What Verify does

You send the files of one claim (photos and PDF reports, up to 25 per call). For each file,
Verify answers with one of five badges:

| Badge | What a reviewer should take from it |
|---|---|
| `verified` | These exact bytes carry cryptographic proof of capture: an AutographOS registry record, or a trusted camera C2PA signature. |
| `altered` | The file was signed once, but it's been changed since: edited, mirrored, or its content no longer matches its signature. |
| `high_risk` | Strong sign of fraud: an AI-generated image, a broken signature, or the same (or a near-identical) photo in a **different** claim. |
| `needs_review` | Nothing proves or disproves it. Most ordinary photos land here. It's a normal outcome, not an alarm. |
| `not_checked` | Verify couldn't read the file (unsupported format, corrupt, too large). `error.code` says why. |

`reasons` explains each badge with short codes, most severe first, for example
`["duplicate_other_claim", "no_provenance"]`. The [reference](api-reference.md#reason-codes)
lists them all.

Verify never stores your files. It keeps a fingerprint per file (its SHA-256 and a perceptual
hash), scoped to your account, so it can spot the same photo turning up in another of your
claims.

## 1. Install

```bash
pip install autographos
```

Python 3.10 or newer. The only dependency is `requests`. There's no native code, and the client
never touches the file system.

**If your runtime can't install packages** (for example a serverless function with an
allowlist), copy `src/autographos/client.py` and `errors.py` into your project. They're plain
Python and MIT licensed.

## 2. Get a key and the URL

We issue you an API key per environment. It looks like `avk_test_<12 chars>_<52 chars>`. Test keys
belong to a separate test account, so rehearsals never mix with production fingerprints.

| | |
|---|---|
| Verify URL | `https://qfgehheqewlqjkcjvmwz.supabase.co/functions/v1/verify` |
| Auth | `X-API-Key: <your key>` header (the client sets it) |

Keep the key in your secret store, never in code or logs. Check that you can reach the service:

```python
from autographos import VerifyClient

client = VerifyClient(api_key, url="https://qfgehheqewlqjkcjvmwz.supabase.co/functions/v1/verify")
print(client.health())   # {"status": "ok", "api_version": "1", "rules_version": "...", ...}
```

## 3. Verify a claim

```python
from autographos import VerifyClient, VerifyFile, VerifyError, VerifyResponseError

files = [
    VerifyFile("evidence-101", open("front.jpg", "rb").read()),
    VerifyFile("evidence-102", open("report.pdf", "rb").read()),
]

try:
    response = client.verify("claim-8812", files)
except VerifyError as e:
    # The whole request failed. Try again later only if e.retryable is True.
    print("request failed:", e.code, "retryable:", e.retryable)
    raise
except VerifyResponseError:
    # The answer didn't match the v1 contract. Treat it as a failure: never act on it.
    raise

for result in response.results:          # same order as `files`
    print(result.file_id, result.badge, result.reasons)
```

`file_id` is **your** stable id for the stored file, such as the database row id. It's what
Verify reports back when the same photo shows up in a later claim, so don't use the file name
(names can carry personal data, and the client never sends them).

`claim_id` is your opaque claim reference. Use the same one for every call about that claim:
duplicates inside one claim are fine, duplicates across claims are what raise `high_risk`.

## 4. Store the answer

Write at least these onto your evidence record:

| Field | From |
|---|---|
| badge | `result.badge` |
| passed | `result.passed` (true only for `verified`) |
| reasons | `result.reasons` |
| verification id | `response.verification_id` (quote it when you contact us about a result) |
| rules version | `response.rules_version` |
| full result | `result.raw` (the JSON object for this file) |

`result.raw` holds everything the client doesn't model yet: the C2PA summary, the registry
certificate, the list of earlier matches and the photos found inside PDFs. Store it where your
access rules allow, because it can describe where and when a photo was taken.

## 5. Retries are safe

If you don't pass `request_id`, the client derives one from the claim and the exact files. Sending
the same request again (after a timeout, say) replays the earlier answer instead of counting the
photos as a second submission, which would otherwise flag them as duplicates.

- Network errors, `429` and `5xx` are retried once by default (`max_retries=1`), honouring
  `Retry-After` up to 30 s.
- A file can fail on its own while the rest succeed: `result.ok` is False, the badge is
  `not_checked`, and `result.error.retryable` says whether sending that file again can help.
- If you add files to a claim later, that's a new request: send the new files (or the whole
  claim again) and you'll get a new `request_id` automatically.

## 6. Registered photos and sealed capture records

Photos taken in the AutographOS app are signed on the phone and registered before upload, so they
come back `verified` with reason `registry_exact`. We don't trust capture details stored inside a
photo (EXIF can be edited and C2PA can be stripped): the capture record lives in the registry
certificate instead, sealed so that only you can open it.

Verify can also register a photo for you on first sight, when it arrives with a valid camera C2PA
signature (for example a phone camera with Content Credentials on). Then
`result.registry_status` is `submitted`, and the response carries that photo's sealed capture
record. This is the only time Verify hands it out:

```python
for result in response.results:
    envelopes = result.sealed_envelopes()        # {"capture": <DER bytes>} or {}
    if envelopes:
        save_sealed_record(result.file_id, envelopes["capture"])
```

The record is a CMS AuthEnvelopedData encrypted to your organisation's key, with a salted
commitment per field in the public certificate (`result.certificate["field_commitments"]`), so
anything you decrypt can be checked against the certificate. Opening it and comparing the location
and time against the claim's loss happens on your side, with your key. Ask us for the reference
implementation.

## 7. Calling it from a TaruviBase function

The pattern we run in our TaruviBase sandbox:

1. The app uploads the claim's files to a storage bucket and writes one row per file
   (`evidence`), then a `claim_submissions` row once the claim is complete.
2. A function triggered by that submission row loads the claim's evidence rows and their bytes,
   and makes **one** Verify call for the whole claim.
3. It writes badge, reasons and the full result back onto each evidence row, and returns only a
   status code (so no claim data lands in the run history).
4. A scheduled sweep every 15 minutes retries rows whose call failed with a retryable error.

The function body is essentially:

```python
response = client.verify(claim_id, [VerifyFile(row["id"], read_bytes(row)) for row in rows])
for row, result in zip(rows, response.results):
    update_row(row["id"], badge=result.badge, passed=result.passed,
               reasons=result.reasons, verify_result=result.raw)
```

## Limits

25 files per call, 50 MiB per file, 120 megapixels per image, 300 pages per PDF. JPEG, PNG,
WebP, HEIC/HEIF and PDF are supported; anything else comes back `not_checked` /
`unsupported_media`. See [limits](api-reference.md#limits).

## Getting help

Send us the `verification_id` and `rules_version` of the response you're asking about. Never send
API keys, and don't send photos unless we ask.

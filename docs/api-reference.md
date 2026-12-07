# Verify API v1 reference

This is the contract the Python client implements. Use it if you call Verify from another
language, or need a field the client doesn't model yet (everything is in `result.raw`). The same
contract as an OpenAPI 3.1 file: [openapi.yaml](openapi.yaml). For a guided start, see the
[quickstart](quickstart.md).

Status: v1, rules version `2026-12-03-draft`. Additive changes (new fields, new reason codes,
new `checks`) can arrive without a version bump, so ignore fields you don't know. Anything that
removes or changes a field gets a new API version.

## Endpoints

| Method and path | Auth | Purpose |
|---|---|---|
| `POST {base}/verify` | API key | Verify 1–25 files that belong to one claim. |
| `GET {base}/verify/health` | none | Liveness. `{"status": "ok", "api_version": "1", "rules_version": "…"}` |

`{base}` is `https://qfgehheqewlqjkcjvmwz.supabase.co/functions/v1`. HTTPS only. All data is
processed in the US.

There's no endpoint to fetch an earlier answer, because Verify doesn't keep responses. To get an
answer again, repeat the same `POST` with the same `request_id`.

## Authentication

Send `X-API-Key: avk_<live|test>_<key_id>_<secret>` on every `POST`. Keys anywhere else (query
string, body, `Authorization`) are rejected. Each key belongs to one customer account; all
duplicate matching stays inside that account. A missing, malformed, unknown or revoked key gets
`401 unauthorized`.

## Request

`Content-Type: multipart/form-data`, with the parts in this order:

1. `request` (`application/json`): the request object below. It must be the first part.
2. `file`: one part per `files[]` entry, in the same order, `application/octet-stream`. Send
   `filename="file"`: Verify ignores the name, and real names can carry personal data.

```json
{
  "request_id": "req:6c1f…",
  "claim_id": "claim-8812",
  "files": [
    {"file_id": "evidence-101", "sha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"},
    {"file_id": "evidence-102", "sha256": "60303ae22b998861bce3b28f33eec1be758a213c86c93c076dbe9f558c11c752"}
  ]
}
```

| Field | Rules |
|---|---|
| `request_id` | 1–128 of `[A-Za-z0-9._:-]`. The same value every time you send this logical request. |
| `claim_id` | 1–64 of `[A-Za-z0-9._:-]`. Opaque to Verify. |
| `files[].file_id` | 1–64 of `[A-Za-z0-9._:-]`, unique in the request. Your stable id for the stored file. |
| `files[].sha256` | 64 lowercase hex: the SHA-256 of that file part. A mismatch fails that file with `digest_mismatch`. |

Unknown fields are a `400`.

### `request_id`: safe retries

- Same `request_id`, same claim and files: Verify replays the first answer (`"replayed": true`)
  without counting the files again.
- Same `request_id` with a different claim or different files: `409 request_id_conflict`.
- Same `request_id` while the first call is still running: `409 request_in_progress`, retry after
  `Retry-After`.
- A known `file_id` arriving with a different `sha256`: `409 file_id_conflict`.

The Python client derives `request_id` from the claim and the ordered `(file_id, sha256)` list.

## Response

`200` whenever the request itself was valid, even if some files couldn't be checked.

```json
{
  "api_version": "1",
  "rules_version": "2026-12-03-draft",
  "verification_id": "ver_01JABCDEFGHJKMNPQRSTVWXYZ0",
  "request_id": "req:6c1f…",
  "claim_id": "claim-8812",
  "replayed": false,
  "verified_at": "2026-12-07T15:02:11Z",
  "elapsed_ms": 812,
  "engine": {"c2pa": "…", "trust_list": "…", "pdq_threshold": 31, "pixel_checks": true},
  "results": [ … one per file, in request order … ]
}
```

### Per-file result

| Field | Type | Notes |
|---|---|---|
| `index`, `file_id` | int, string | Position and id, echoed from the request. |
| `status` | `ok` \| `error` | `error`: the file couldn't be checked, see `error`. |
| `error` | object \| null | `{code, retryable, message}`, see [file errors](#file-level-errors). |
| `badge` | enum | `verified`, `altered`, `high_risk`, `needs_review`, `not_checked`. |
| `pass` | bool | True exactly when `badge` is `verified`. |
| `reasons` | string[] | [Reason codes](#reason-codes), most severe first. The first explains the badge. |
| `match_type` | enum | `exact`, `perceptual` or `none`: how evidence relates to these bytes. Not a verdict. |
| `match_basis` | string[] | What's behind `match_type`: `registry`, `c2pa`, `fingerprint`. |
| `file` | object | `sha256`, `registry_digest` (same digest, base64url), `media_type`, `size_bytes`, `width`, `height`, `page_count` (PDF), `pdq` (perceptual hash, hex), `pdq_quality` (0–100). |
| `registry` | object \| null | [Registry](#registry). |
| `c2pa` | object \| null | The C2PA manifest summary (signer, signing time, validation state, actions), or null when there's none. |
| `matches` | object[] | Up to 5 earlier files **in your account** that are the same or look the same. See [matches](#matches). |
| `items` | object[] \| null | PDFs only: one result (same shape, plus `item`, `kind`, `page`, `page_coverage`) per photo found in the PDF. |
| `items_skipped` | object \| null | PDFs only: e.g. `{"too_small": 3, "over_limit": 0}`. |
| `checks` | object | `screen_photo` (images) or `report_consistency` (PDFs), both `{"status": "not_run"}` in v1. |
| `elapsed_ms` | int | Time spent on this file. |

Two fields are on their way out and shouldn't be built on: `capture` (capture details read from
the file) and `checks.location`. We don't trust location and time stored in a file. The trusted
copy is the sealed capture record described under [registry](#registry), which you open on your
side.

### Registry

| Field | Notes |
|---|---|
| `status` | `registered` (a registry record exists for these exact bytes), `submitted` (Verify registered it in this call, see below), `unregistered`, `unavailable` (temporary; the file gets `registry_unavailable`), or `not_applicable` (a PDF itself). |
| `certificate` | Null unless `registered` or `submitted`. |

`certificate` fields: `path`, `serial`, `subject_digest` (equals `file.registry_digest`),
`signer_key_digest`, `minted_at`, `profile` (`autograph/1` phone, `autograph-c2pa/2` registered by
Verify), `parent_digest`, `sealed_metadata`, `metadata_commitment`, `field_commitments`,
`sealed_envelopes`, `c2pa_manifest_digest`, `origin` (`capture` or `ai_generated`), and
`attestation` (`status` `verified`/`pending`, `checked_by` `registry_ci`/`autograph_verify`, plus
the phone's `security_level`, `verified_boot`, `bootloader_locked`).

**Sealed capture records.** `sealed_envelopes` maps a segment name (`capture`) to a base64url
CMS AuthEnvelopedData encrypted to your organisation's key. It's present only in the response that
registered the photo (`status: submitted`); keep it, because Verify doesn't hand it out again.
`field_commitments` (`{segment: {field: digest}}`, digest = SHA-256(salt ‖ CBOR(value))) lets you
check each decrypted field against the public certificate, and later disclose a single field
without the rest.

### Matches

| Field | Notes |
|---|---|
| `file_id`, `item` | The earlier file, and its PDF item index (or null). |
| `claim_id`, `same_claim` | The earlier file's claim, and whether it's this claim. |
| `kind`, `distance` | `exact` (same SHA-256, distance 0) or `perceptual` (PDQ distance ≤ 31 of 256). |
| `transform` | `none`, `rotate_90`, `rotate_180`, `rotate_270`, `flip_horizontal`, `flip_vertical`, `transpose`, `transverse`. |
| `first_seen_at`, `badge` | When the earlier file was first seen, and its badge. |
| `c2pa_signer`, `c2pa_signed_at` | What the earlier file's C2PA said (a stripped copy still shows what the original carried). |

## Badges

Verify takes the most severe level among the reasons that apply:
`high_risk` > `altered` > `needs_review` > `not_checked` > `verified`. If nothing applies, the file
gets `no_provenance` and `needs_review`.

### Reason codes

| Code | Level | Meaning |
|---|---|---|
| `registry_exact` | verified | A registry record exists for these exact bytes. |
| `c2pa_trusted_capture` | verified | Valid C2PA from a trusted camera, content intact, no edits. |
| `c2pa_ai_generated` | high_risk | C2PA says the image was AI-generated. |
| `registry_ai_generated` | high_risk | The registry record says AI-generated. |
| `c2pa_invalid` | high_risk | The C2PA signature or manifest is broken. |
| `duplicate_other_claim` | high_risk | The exact file was already submitted in a different claim. |
| `similar_other_claim` | high_risk | A near-identical photo (including rotated or flipped) is in a different claim. |
| `c2pa_content_mismatch` | altered | The pixels no longer match the C2PA signature. |
| `c2pa_edited` | altered | C2PA records edits after capture. |
| `mirrored_copy` | altered | A mirrored copy of an earlier verified photo. |
| `copy_of_verified` | needs_review | A copy of an earlier verified photo (for example re-encoded by a chat app). |
| `c2pa_untrusted` | needs_review | Valid C2PA, but from a signer that isn't on the trust list. |
| `c2pa_not_camera` | needs_review | Valid C2PA, but not a camera capture. |
| `pdf_full_page_image` | needs_review | A PDF page that's one big image (scanned or flattened); its photos can't be separated. |
| `pdf_items_truncated` | needs_review | More than 50 photos in the PDF; the rest weren't checked. |
| `pdf_items_not_checked` | needs_review | Some photos in the PDF couldn't be checked. |
| `no_provenance` | needs_review | Nothing proves or disproves the file. |
| `pdf_no_photos` | not_checked | The PDF has no photos to check. |
| `duplicate_same_claim` | info | The same file appears again in this claim (fine). |
| `similar_same_claim` | info | A similar photo appears in this claim (fine). |
| `pdq_low_quality` | info | Too little detail for perceptual matching (e.g. a blank wall). |

A file that fails gets its [error code](#file-level-errors) as its only reason.

## Errors

### Request-level errors

Any non-`200` has the body
`{"error": {"code": "…", "message": "…", "retryable": false, "request_id": "…"}}`.

| HTTP | `code` | Retry? |
|---|---|---|
| 400 | `invalid_request` | no |
| 401 | `unauthorized` | no |
| 403 | `forbidden` (account suspended) | no |
| 404 / 405 | `not_found` / `method_not_allowed` | no |
| 409 | `request_id_conflict`, `file_id_conflict` | no |
| 409 | `request_in_progress` | yes, after `Retry-After` |
| 413 | `payload_too_large` | no |
| 415 | `unsupported_content_type` | no |
| 429 | `rate_limited` (reserved, not enforced yet) | yes, after `Retry-After` |
| 500 / 503 | `internal_error` / `unavailable` | yes |

Treat any non-JSON `5xx` (a gateway timeout, say) as retryable.

### File-level errors

In `results[i].error`; the request still returns `200`, and the badge is `not_checked`.

| `code` | Retry? | When |
|---|---|---|
| `unsupported_media` | no | Not JPEG, PNG, WebP, HEIC/HEIF or PDF (detected from the bytes). |
| `corrupt_file` | no | Couldn't be decoded. |
| `file_too_large` | no | Over 50 MiB. |
| `image_too_large` | no | Over 120 megapixels. |
| `encrypted_pdf` | no | Password-protected PDF. |
| `pdf_too_complex` | no | More than 300 pages. |
| `digest_mismatch` | yes | `sha256` didn't match the bytes received. |
| `processing_timeout` | yes | Over the 20 s per-file budget. |
| `registry_unavailable` | yes | The registry couldn't be read. |
| `internal_error` | yes | |

## Limits

| Limit | Value |
|---|---|
| Files per request | 25 (more: split into several calls, each with its own `request_id`) |
| File size | 50 MiB |
| Request body | 60 MiB |
| Image size | 120 megapixels |
| PDF | 300 pages; 50 photos checked; images under 256 px skipped |
| Time | 20 s per file |
| Matches returned | 5 per file or item |

## Data handling

- File bytes are processed in memory and never written to disk or storage.
- Verify keeps, per file and PDF photo, a fingerprint: SHA-256, perceptual hash, C2PA summary,
  your `file_id` and `claim_id`, the badge and timestamps. It's used only to match your later
  uploads, never other customers'.
- Responses aren't stored. Logs carry no digests, keys or response data.

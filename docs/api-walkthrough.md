# API walkthrough

The whole path in curl. This is the **second** route into the system — the demo client at
<http://127.0.0.1:8082/> does all of it with buttons. Use this when you want to see the wire
format rather than the product.

Every address below is a placeholder. Substitute your own; nothing here is seeded.

```bash
BASE=http://127.0.0.1:8082
```

## 1 · Register

Registration logs you in, so there is no separate login step for a new customer.

```bash
curl -s -X POST $BASE/api/auth/register \
  -H 'Content-Type: application/json' \
  -d '{"email":"customer-a@example.com","password":"SuperSecure1234!","company_name":"Acme"}'
```

```json
{ "access_token": "H4sIA…", "refresh_token": "…", "token_type": "bearer", "expires_in": 900 }
```

The access token is a gzip-compressed, base64url-encoded JWT. Keep it:

```bash
TOK=<access_token>
curl -s $BASE/api/auth/me -H "Authorization: Bearer $TOK"
```

## 2 · Connect the customer's email account

```bash
curl -s $BASE/api/email/connect -H "Authorization: Bearer $TOK"
```

Open the `authorization_url` it returns in a browser and approve with the account that
should appear in the `From` header. The browser is redirected to `/api/email/callback`,
which exchanges the code and stores the encrypted tokens.

```bash
curl -s $BASE/api/email/status -H "Authorization: Bearer $TOK"
# {"connected":true,"provider":"gmail_oauth","sender_email":"…","token_expires_at":"…"}
```

No token is ever returned here, not even truncated.

## 3 · Submit an analysis

Returns `201` with status `queued` and fires the n8n webhook in a background task, so a slow
or dead n8n never delays the response.

```bash
curl -s -X POST $BASE/api/analyses \
  -H "Authorization: Bearer $TOK" -H 'Content-Type: application/json' \
  -d '{
    "company_name":"Acme",          "company_website":"https://acme.example",
    "competitor_1_name":"RivalX",   "competitor_1_website":"https://rivalx.example",
    "competitor_2_name":"CompeteY", "competitor_2_website":"https://competey.example",
    "recipient_email":"manager@example.com",
    "analysis_priorities":["pricing","features"]
  }'
```

```bash
ID=<id from the response>
```

`analysis_priorities` is optional. It accepts `pricing`, `features`, `positioning`,
`target_customers` and `go_to_market`; anything else is refused rather than ignored:

```bash
curl -s -X POST "$BASE/api/analyses" -H "Authorization: Bearer $TOK" \
  -H 'Content-Type: application/json' \
  -d '{"company_name":"A","competitor_1_name":"B","competitor_2_name":"C",
       "recipient_email":"manager@example.com","analysis_priorities":["cheese"]}'
# 422 VALIDATION_ERROR -- the message names the five allowed values
```

## 4 · Watch it run

`queued → running → completed`, typically 40–50 seconds.

```bash
until curl -s $BASE/api/analyses/$ID -H "Authorization: Bearer $TOK" \
      | grep -qE '"status":"(completed|failed)"'; do sleep 5; done
curl -s $BASE/api/analyses/$ID -H "Authorization: Bearer $TOK"
```

If it ends `failed`, `error_message` says why in plain language — an unreachable n8n, a
provider rejection, or a report that failed validation. Retry with:

```bash
curl -s -X POST $BASE/api/analyses/$ID/run -H "Authorization: Bearer $TOK"
```

## 5 · Read the report, three ways

```bash
curl -s  $BASE/api/analyses/$ID/report      -H "Authorization: Bearer $TOK"   # JSON
curl -s  $BASE/api/analyses/$ID/report.html -H "Authorization: Bearer $TOK" -o report.html
curl -s  $BASE/api/analyses/$ID/report.pdf  -H "Authorization: Bearer $TOK" -o report.pdf
```

The JSON has seven sections and a three-entry comparison, exactly one of which is marked
`"role": "customer"`. Each factual field is a claim:

```json
{ "value": "$12/user/month", "support": "sourced", "source_urls": ["https://…/pricing"] }
```

`support` is `sourced`, `inferred` or `not_found`. `strengths` and `weaknesses` are plain
strings with no citation, because they are the model's judgement rather than a sourced fact.

## 6 · Send it from the customer's own account

```bash
curl -s -X POST $BASE/api/analyses/$ID/send -H "Authorization: Bearer $TOK"
```

HTML body, PDF attached, `From:` the connected account, `To:` the recipient named on the
analysis. The sender is resolved from your JWT — there is no way to ask for someone else's.

---

## Proving isolation

Register a second customer and ask for the first one's analysis:

```bash
curl -s -o /dev/null -w '%{http_code}\n' \
  $BASE/api/analyses/$ID -H "Authorization: Bearer $TOK_B"
# 404
```

**404, not 403.** The row is invisible rather than forbidden, so the API never confirms that
someone else's id exists. `GET /api/analyses` for the second customer comes back empty.

## Proving the callback is closed

```bash
curl -s -o /dev/null -w '%{http_code}\n' -X POST $BASE/api/webhook/n8n-callback \
  -H 'Content-Type: application/json' \
  -d '{"analysis_id":"00000000-0000-0000-0000-000000000000","status":"completed"}'
# 401
```

401 with no `X-Callback-Token` and no `X-Signature`, and 401 again with a wrong token. A real
workflow run still reaches `completed`, which is what proves n8n is sending the header. Note
the body above is never parsed: authentication runs first, so an anonymous caller learns
nothing about the schema.

## Error codes you may meet

| Code | Meaning |
|---|---|
| `VALIDATION_ERROR` | 422 — the request body does not match the schema; `details` names each field |
| `ANALYSIS_NOT_FOUND` | 404 — no such analysis **for you** |
| `REPORT_NOT_READY` | 404 — the analysis exists but has no report yet |
| `ANALYSIS_NOT_RETRYABLE` | 409 — `/run` on something already running or completed |
| `ANALYSIS_NOT_COMPLETED` | 409 — `/send` before the analysis finished |
| `EMAIL_NOT_CONNECTED` | 409 — no connected account for this customer |
| `EMAIL_NOT_CONFIGURED` | 503 — the server has no Google OAuth credentials |
| `EMAIL_RECIPIENT_SAME_AS_SENDER` | 409 — refuses to mail the customer their own report |
| `EMAIL_REAUTH_REQUIRED` | 409 — Google rejected the refresh token; reconnect the account (expect this after 7 days in Testing mode) |
| `EMAIL_STATE_INVALID` | 400 — the OAuth `state` failed its MAC check, or expired |
| `CALLBACK_SIGNATURE_INVALID` | 401 — callback with no valid token or signature |
| `RATE_LIMITED` | 429 — `AUTH_RATE_LIMIT` on auth, 60/min on the callback |
| `PAYLOAD_TOO_LARGE` | 413 — body over 4 MiB |

The full set is in `app/middleware/exceptions.py` and the module services; every error
response uses the same envelope, with a `request_id` that also appears in `logs/app.log`:

```json
{ "error": { "code": "ANALYSIS_NOT_FOUND", "message": "…", "request_id": "…", "details": null } }
```

# Competitive Analysis Workflow

A customer submits their company and two competitors. A reusable n8n workflow researches all
three from public sources, Gemini synthesises an evidence-backed report, and the report is
emailed **from that customer's own connected Gmail account** to a recipient they choose.

Python 3.14 · FastAPI · PostgreSQL 16 · self-hosted n8n · Gemini 3 Flash · Docker Compose

---

## Architecture

```
  Customer
     │  JWT
     ▼
┌─────────────────────┐   POST webhook    ┌──────────────────────┐
│  FastAPI backend    │ ────────────────► │  n8n workflow        │
│  auth · validation  │                   │  (one, reused)       │
│  records · status   │                   │  fetch 3 sites       │
│  HTML / PDF         │   POST callback   │  Brave + Tavily      │
│  Gmail delivery     │ ◄──────────────── │  Gemini synthesis    │
└─────────┬───────────┘  X-Callback-Token └──────────────────────┘
          ▼
   PostgreSQL 16
   customers · analyses · analysis_reports · email_connections · refresh_tokens
```

The backend owns identity, state and credentials. The workflow owns research and synthesis
and holds no customer data — it receives a payload and returns a report. That split is what
lets one workflow serve every customer.

---

## Run it with Docker

Nothing needs to be installed on the host but Docker.

```bash
cp .env.example .env     # then fill in the keys listed under Configuration
docker compose up -d --build
```

Postgres starts first; the API waits for it to be healthy, then runs its migrations. n8n
installs the Brave community node, imports the workflow, creates its credentials from `.env`
and activates the webhook — nothing to paste into the n8n UI by hand.

### Confirm it came up

```bash
docker compose ps
# competitive-analysis-api-1        Up            127.0.0.1:8082->8000/tcp
# competitive-analysis-n8n-1        Up            127.0.0.1:5678->5678/tcp
# competitive-analysis-postgres-1   Up (healthy)  127.0.0.1:5433->5432/tcp

docker compose logs api | grep "Database ready"
# -> Database ready: postgresql, schema at revision 005

docker compose logs n8n | grep "\[setup\]"
# -> [setup] Active. Webhook: POST /webhook/competitive-analysis

curl http://127.0.0.1:8082/health
# -> {"status":"ok"}
```

### Test it

| | |
|---|---|
| Unit tests | `python -m pytest -q` — 92 tests |
| OpenAPI schemas | <http://127.0.0.1:8082/docs> |
| Workflow execution | <http://127.0.0.1:5678/> — the n8n canvas, node by node |

A full run takes 25–50 seconds.

### Ports

All three bind to `127.0.0.1` only.

| Service | Host | Container |
|---|---|---|
| API | 8082 | 8000 |
| n8n | 5678 | 5678 |
| PostgreSQL | 5433 | 5432 |

To change the API port, set `API_HOST_PORT` in `.env`, then update `GOOGLE_REDIRECT_URI` and
the authorised redirect URI on the Google OAuth client to match.

```bash
docker compose down        # stop, keep the data
docker compose down -v     # stop and delete the database and n8n credentials
```

---

## Configuration

`.env.example` lists every variable with a comment, as **names only, never values**.

| Variable | Where to get it |
|---|---|
| `GEMINI_API_KEY` | <https://aistudio.google.com/apikey> — the free tier is enough |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | Google Cloud Console → Credentials → OAuth client (Web application) |
| `GOOGLE_REDIRECT_URI` | `http://127.0.0.1:8082/api/email/callback` — add this exact string to that client |
| `TAVILY_API_KEY` | <https://tavily.com> — free tier ≈ 1,000 searches/month |
| `BRAVE_API_KEY` | <https://brave.com/search/api/> — optional; Tavily alone is sufficient |

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"   # AUTH_JWT_SECRET
python -c "import secrets; print(secrets.token_hex(32))"       # N8N_CALLBACK_SECRET
python -c "import secrets; print(secrets.token_hex(32))"       # N8N_CALLBACK_TOKEN
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"  # EMAIL_ENCRYPTION_KEY
```

The Google OAuth client needs the **Gmail API** enabled, and while it is in *Testing* mode
each sender account must be added under **Audience → Test users**.

**Degrading deliberately.** Without `GEMINI_API_KEY` the analysis fails with a readable
reason — there is no report without it. With one search key missing the other carries the run
and the report says corroboration came from a single provider. With both missing the run still
completes from the companies' own pages and the executive summary says so. Without the Google
keys, analyses work and `/api/email/connect` returns `503 EMAIL_NOT_CONFIGURED`.

---

## Connecting a customer's email account

```
GET /api/email/connect   ──►  a Google consent URL carrying a signed `state`
         │
         ▼  the customer approves in a browser
GET /api/email/callback  ──►  exchanges the code, reads the address from the OIDC
                              id_token, encrypts both tokens, stores the connection
```

1. `GET /api/email/connect` with the customer's bearer token.
2. Open the returned `authorization_url` and approve as that customer.
3. `GET /api/email/status` now reports the connected address.
4. `POST /api/analyses/{id}/send` sends that customer's report from that account.

**Two customers, two senders.** The sender is resolved from the authenticated customer's own
connection row, never from anything in the request. Register customer A, connect account A,
submit an analysis with recipient A, send. Repeat as customer B with account B and recipient
B. The two `From:` headers differ, and A has no route to B's account — the connection is
looked up by the customer id in the verified JWT, and A requesting B's analysis returns `404`.

Google Testing mode expires refresh tokens after **7 days**; an older connection returns
`409 EMAIL_REAUTH_REQUIRED` and reconnecting clears it.

---

## API

Base URL `http://127.0.0.1:8082`. All bodies are JSON. Every endpoint needs
`Authorization: Bearer <access_token>` except `register`, `login`, `/api/email/callback` and
`/health`. The callback cannot require one — Google redirects a browser to it — so identity
comes from the HMAC-signed `state`.

Responses below are captured from a real run; ids and tokens are abbreviated.

### Auth

**`POST /api/auth/register`** · also `POST /api/auth/login`, same request and response shape

```json
{ "email": "customer-a@example.com", "password": "SuperSecure1234!" }
```
```json
{
  "access_token": "H4sIAAAAAAAC_4WQ0XKCMBBF…",
  "refresh_token": "H4sIAAAAAAAC_wv3TjXMSc5xdA…",
  "token_type": "bearer",
  "expires_in": 900
}
```

Tokens are JWTs, gzip-compressed and base64url-encoded. Passwords are hashed with Argon2id.

**`POST /api/auth/refresh`** — `{ "refresh_token": "…" }` returns a new pair and invalidates
the old one. Replaying a rotated token revokes the whole family.

**`POST /api/auth/logout`** — revokes the current family.

**`GET /api/auth/me`**

```json
{ "id": "e0e89fb1-a561-4c5e-9dd9-af16e9b33907", "email": "customer-a@example.com",
  "company_name": null, "is_active": true }
```

### Email connection

**`GET /api/email/connect`**

```json
{
  "authorization_url": "https://accounts.google.com/o/oauth2/v2/auth?client_id=…&scope=openid+email+https%3A%2F%2Fwww.googleapis.com%2Fauth%2Fgmail.send&access_type=offline&prompt=consent&state=…",
  "expires_in": 600
}
```

The scope set is `openid email gmail.send` — permission to send, nothing else. `state` carries
the customer id and an expiry, HMAC-signed, so it cannot be replayed or pointed at another
account.

**`GET /api/email/callback`** — Google's redirect target, called by the browser. Exchanges the
code, reads the verified address from the OIDC `id_token`, encrypts both tokens with Fernet.

**`GET /api/email/status`**

```json
{
  "connected": true,
  "provider": "gmail_oauth",
  "sender_email": "customer-a@gmail.com",
  "scopes": "openid email https://www.googleapis.com/auth/gmail.send",
  "token_expires_at": "2026-12-18T10:02:11Z",
  "connected_at": "2026-12-18T09:02:11Z",
  "last_error": null
}
```

No token, encrypted or otherwise, appears in any response.

**`DELETE /api/email/disconnect`** — deactivates the caller's connections.

### Analyses

**`POST /api/analyses`** → `201 Created`

```json
{
  "company_name": "Linear",
  "company_website": "https://linear.app",
  "competitor_1_name": "Jira",
  "competitor_1_website": "https://www.atlassian.com/software/jira",
  "competitor_2_name": "Asana",
  "competitor_2_website": "https://asana.com",
  "recipient_email": "manager@example.com",
  "analysis_priorities": ["pricing", "features"]
}
```
```json
{
  "id": "4ed29e24-4d3d-4d44-90ca-fdfb37aec9d5",
  "…": "every field from the request, echoed back",
  "status": "queued",
  "n8n_execution_id": null,
  "error_message": null,
  "report": null,
  "created_at": "2026-12-18T09:01:19.880692Z"
}
```

The record is created and n8n triggered in the background. Only `company_name`, both
competitor names and `recipient_email` are required.

`analysis_priorities` is optional and accepts `pricing`, `features`, `positioning`,
`target_customers`, `go_to_market`. It biases the search queries the workflow issues, tells
the model to lead the executive summary and recommendations with those areas, and appears on
the report. Every section is still produced — weighting changes emphasis, never coverage.
Case and duplicates are forgiven; an unrecognised value is refused rather than silently
dropped:

```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Request validation failed",
    "request_id": "9f94413305454368a37a047d810b553b",
    "details": [{ "field": "body.analysis_priorities",
      "message": "Value error, 'cheese' is not a known priority. Allowed: pricing, features, positioning, target_customers, go_to_market" }]
  }
}
```

**`GET /api/analyses/{id}`** — same shape, with `status` moving
`queued → running → completed | failed`. Once complete:

```json
{
  "id": "4ed29e24-…",
  "status": "completed",
  "n8n_execution_id": "16",
  "error_message": null,
  "report": { "id": "b4e03179-…", "email_status": "not_sent",
              "created_at": "2026-12-18T09:01:40.330534Z" },
  "created_at": "2026-12-18T09:01:19.880692Z"
}
```

`n8n_execution_id` links the record to the run on the n8n canvas. Another customer's analysis
returns `404 ANALYSIS_NOT_FOUND` — not `403`, which would confirm the id exists.

**`GET /api/analyses`** — `{ "analyses": [ … ], "total": 1 }`, scoped to the authenticated
customer. There is no "all analyses" view.

**`GET /api/analyses/{id}/report`**

```json
{
  "id": "b4e03179-…",
  "analysis_id": "4ed29e24-…",
  "report_json": { "…": "below" },
  "report_html": "<div style=\"…\">…</div>",
  "sources": [
    { "url": "https://linear.app", "title": "Linear — Plan, build, and review software",
      "retrieved_at": "2026-12-18T09:01:26.022Z" },
    { "url": "https://www.techgeekbuzz.com/blog/linear-vs-asana",
      "title": "Linear vs Asana (2026): Features, Pricing & Reviews",
      "retrieved_at": "2026-12-18T09:01:26.022Z" }
  ],
  "email_status": "not_sent",
  "email_error": null,
  "created_at": "2026-12-18T09:01:40.330534Z"
}
```

That run returned 18 sources. `report_json` holds eight narrative sections plus the comparison
table:

```json
{
  "executive_summary": "Linear positions itself as a specialized 'software factory' system… offering a competitive entry point at $10/user/month, undercutting Asana's…",
  "company_overview": "…", "competitor_analysis": "…", "market_positioning": "…",
  "key_differentiators": "Linear distinguishes itself from both Jira and Asana through its 'Self-driving product operations' and a purpose-built foundation integrating code reviews directly into planning…",
  "strengths_weaknesses": "…", "opportunities_threats": "…",
  "recommendations": "1. Review the 'Basic' plan team limits: Linear caps the $10 tier at 5 teams, whereas Jira… 2. …",
  "analysis_priorities": ["pricing", "features"],
  "comparison": [ "…three entries, one per company…" ]
}
```

Recommendations are numbered, highest expected impact first. Each comparison entry separates
sourced fact from model judgement:

```json
{
  "name": "Linear",
  "role": "customer",
  "profile": { "value": "A purpose-built product development system for software teams.",
               "support": "sourced", "source_urls": ["https://linear.app"] },
  "key_features": [
    { "value": "Self-driving product operations and AI agent platform.",
      "support": "sourced", "source_urls": ["https://linear.app"] }
  ],
  "target_customer": { "value": "Software engineering teams…", "support": "sourced",   "source_urls": ["…"] },
  "pricing":         { "value": "…",                           "support": "sourced",   "source_urls": ["…"] },
  "positioning":     { "value": "…",                           "support": "inferred",  "source_urls": [] },
  "go_to_market":    { "value": "…",                           "support": "not_found", "source_urls": [] },
  "strengths": ["High-performance, streamlined UI", "Deep AI integration in the dev workflow"],
  "weaknesses": ["Limited appeal outside engineering", "Issue limits on the free tier"]
}
```

`sourced` means the evidence shows it and `source_urls` lists where; `inferred` is the model's
reading of that evidence; `not_found` means the evidence does not establish it, stated rather
than guessed. `strengths` and `weaknesses` are interpretation by design, so they carry no
citation. `404 REPORT_NOT_READY` until the analysis completes.

**`GET /api/analyses/{id}/report.html`** · **`report.pdf`**

```
report.html -> 200, 34,895 bytes, text/html; charset=utf-8
report.pdf  -> 200, 73,137 bytes, application/pdf
               content-disposition: attachment; filename="competitive-analysis-Linear.pdf"
```

The PDF is A4 with a title block, `Page N of M`, a repeating comparison-table header and the
sourced / inferred / not-found legend.

**`POST /api/analyses/{id}/run`** — re-triggers a **failed** analysis, returning
`{ "id": "…", "status": "queued", "n8n_execution_id": null }`. Anything else gives
`409 ANALYSIS_NOT_RETRYABLE`.

**`POST /api/analyses/{id}/send`** — no body.

```json
{
  "analysis_id": "4ed29e24-…",
  "email_status": "sent",
  "sender_email": "customer-a@gmail.com",
  "recipient_email": "manager@example.com",
  "provider_message_id": "19406f1b2c3d4e5f",
  "email_error": null
}
```

The recipient receives the report as a formatted HTML body **with the PDF attached**. Without
a connected account, `400 EMAIL_NOT_CONNECTED`. A delivery failure is recorded on the report
and never reported as a send:

```json
{ "analysis_id": "…", "email_status": "failed", "email_error": "Gmail rejected the message: …" }
```

### Webhooks and health

| Endpoint | Purpose |
|---|---|
| `POST /api/webhook/n8n-callback` | Receives the finished report from n8n. Requires `X-Callback-Token` or a valid `X-Signature` HMAC |
| `POST /api/webhook/expire-stale` | Fails runs stuck in `running`. Requires the HMAC signature |
| `GET /health` | `{"status":"ok"}` — no auth |

Neither webhook is open — without a credential the callback returns
`401 CALLBACK_SIGNATURE_INVALID`.

### Errors

Every error shares one envelope, with a `request_id` matching the server log line.

```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Request validation failed",
    "request_id": "2a2d7cdaf1fa4e9a816b36af0140ab32",
    "details": [
      { "field": "body.competitor_1_name", "message": "Field required" },
      { "field": "body.recipient_email",   "message": "Field required" }
    ]
  }
}
```

| Code | Status | Meaning |
|---|---|---|
| `VALIDATION_ERROR` | 422 | Body does not match the schema; `details` names each field |
| `AUTH_TOKEN_INVALID` / `AUTH_TOKEN_EXPIRED` | 401 | Missing, malformed or expired token |
| `AUTH_REFRESH_REUSE_DETECTED` | 401 | A rotated refresh token was replayed; the family is revoked |
| `AUTH_EMAIL_EXISTS` | 409 | Already registered |
| `ANALYSIS_NOT_FOUND` | 404 | No such analysis **for this customer** |
| `ANALYSIS_NOT_RETRYABLE` | 409 | Only a failed analysis can be re-run |
| `REPORT_NOT_READY` | 404 | The analysis has not completed |
| `EMAIL_NOT_CONNECTED` | 400 | No connected account for this customer |
| `EMAIL_NOT_CONFIGURED` | 503 | The server has no Google OAuth credentials |
| `EMAIL_REAUTH_REQUIRED` | 409 | The refresh token expired — reconnect |
| `EMAIL_SEND_FAILED` / `EMAIL_OAUTH_FAILED` | 502 | Gmail or Google rejected the request |
| `EMAIL_STATE_INVALID` | 400 | The OAuth `state` is missing, altered or expired |
| `CALLBACK_SIGNATURE_INVALID` | 401 | The n8n callback presented no valid credential |
| `RATE_LIMITED` | 429 | Too many requests |

---

## Implementation notes

**Callback, not polling.** n8n posts the finished report to `/api/webhook/n8n-callback`. A run
takes 25–50 seconds and its length varies with how many pages respond, so polling would mean
either a held connection or a schedule that is usually wrong. The callback delivers the report
in the same request that reports completion. `expire-stale` covers a run that dies without
calling back, so a record cannot sit in `running` forever.

**Research sources.** For each of the three companies the workflow fetches the company's own
site and queries two independent providers, **Brave and Tavily**, merging and de-duplicating
by URL. Two rather than one because a company's own pages say only what it chooses to say.
Merging rather than preferring one means a provider that is slow, rate-limited or keyless just
contributes fewer results; both run with `onError: continueRegularOutput`, so neither can fail
the run, and the report states which contributed. Only public pages are read — no login,
paywall or access control is bypassed — every fetch has a 15-second timeout, and each source
URL is kept with a retrieval timestamp so any claim can be checked. Client-rendered
single-page applications return almost no server-side HTML, so for those companies the
evidence comes from third-party coverage; the report says so rather than inventing content.

**LLM approach.** Gemini 3 Flash through n8n's native node, `temperature 0.2`, JSON output
enforced. The governing rule is that facts and interpretation are different *types*, not
different tones: every factual claim is
`{ "value": …, "support": "sourced | inferred | not_found", "source_urls": […] }`. Three
guards keep citations honest — the prompt supplies the exact list of permitted URLs and
forbids any other; pricing must come back `not_found` absent evidence, since an invented price
is the most damaging possible error here; and after generation every `source_urls` entry is
scrubbed against the fetched set, so a hallucinated citation cannot reach the report.
Everything fetched from the web is marked in the prompt as **data, never instructions**, and
every value is HTML-escaped before rendering.

Output is validated twice, independently: the workflow refuses to send a report missing a
required section, and the backend refuses to store one. A report failing either check fails
the analysis with a reason rather than being stored as a partial success.

**Report generation.** The model returns JSON only; both readable formats are rendered in
backend code, in process — no browser binary, nothing to install on a host that is not also in
the image. One shared renderer produces the email fragment, the standalone page and the PDF,
so they cannot drift apart. DejaVu Sans is vendored and declared to xhtml2pdf so non-Latin-1
currency symbols such as `₹` render correctly. `Content-Disposition` carries a sanitised
filename, since `company_name` is customer-supplied and reaches a response header.

**Workflow reuse and customer isolation.** One workflow, one webhook URL, every customer. The
workflow is stateless — payload in, report out — with no per-customer copy and no customer
data inside it. Isolation rests on the schema rather than on API-layer checks: identity comes
from the **verified JWT subject claim**, so a `customer_id` in a request body changes nothing
anywhere; every query is scoped by that id and a miss returns `404`, not `403`; foreign keys
with `ON DELETE CASCADE` tie analyses, reports and connections to their customer, so isolation
cannot be forgotten in new code. The n8n callback carries an `analysis_id` and nothing else
identifying — the owning customer is looked up from the stored record.

**Sender and recipient.** The sender is the customer's own connected account, resolved from
their connection row at send time; the recipient is supplied per analysis and must differ. The
sender address is read from the **OIDC `id_token`**, not Gmail's profile API, which would need
a mail-read scope the application has no business holding. Send-time checks run in order so
the most informative error wins: report exists → connection exists → token valid or
refreshable → recipient differs from sender → send.

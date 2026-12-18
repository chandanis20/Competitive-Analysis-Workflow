# n8n workflow

`competitive-analysis-workflow.json` is the reusable workflow the backend triggers.
It is imported automatically — `docker compose up` loads it into the n8n container
before n8n starts, so there is nothing to paste by hand.

## How the auto-setup works

- `./n8n` is mounted read-only at `/workflows` in the container.
- `entrypoint.sh` installs the community nodes in `N8N_EXTRA_NODES`, runs
  `n8n import:workflow`, and then `exec n8n start`.
- The install lands in the `n8n-data` volume, so it happens once and later
  starts just log `already installed`.
- The workflow carries a fixed `id` (`competitive-analysis`), so each restart
  **updates** the same row instead of adding a duplicate.
- Import never blocks startup: if the file is broken, n8n still comes up so the
  UI is reachable.

## Credentials

Credentials are deliberately left out of the exported workflow, because they
hold secrets. The entrypoint recreates them from the environment instead, with
the fixed ids the workflow refers to:

| Node | Credential (id) | `.env` key |
|---|---|---|
| `Gemini: Synthesize Report` | `googlePalmApi` (`gemini-api`) | `GEMINI_API_KEY` |
| `Search` | `braveSearchApi` (`brave-api`) | `BRAVE_API_KEY` |
| `Tavily Search` | `httpHeaderAuth` (`tavily-api`) | `TAVILY_API_KEY` |

A **blank key still creates the credential**, which is the point: activation
only checks that a credential exists, so the workflow activates and registers
its webhook either way, and a node with a blank key fails per request instead of
taking the whole webhook down.

Only `GEMINI_API_KEY` is actually required — there is no report without it. Both
search nodes are wired in series with `onError: continueRegularOutput`, so the
run completes without their keys and the report says corroboration was
unavailable.

The entrypoint writes the keys to `/tmp` inside the container with owner-only
permissions and deletes the file the moment the import finishes, so the
plaintext does not outlive it. `/workflows` is mounted read-only, so nothing
can be written back into the repo.

## Activation

`n8n import:workflow` always deactivates — honouring the JSON's `active` field
needs queue or multi-main mode, and this is a single-main deployment. So the
entrypoint runs `n8n publish:workflow` as a second step. Until that succeeds the
production webhook is unregistered and the backend gets:

```
The requested webhook "POST competitive-analysis" is not registered.
```

## The Brave community node

`Search` is `@brave/n8n-nodes-brave-search`, which is not bundled in the
`n8nio/n8n` image. The entrypoint installs it, with one detail that matters:

```sh
npm install @brave/n8n-nodes-brave-search --omit=peer
```

The package declares no dependencies of its own, only a peer dependency on
`n8n-workflow`. npm 7+ installs peer dependencies by default, and that pulls in
`isolated-vm`, which needs python3/make/g++ to compile and fails in this image.
n8n already provides `n8n-workflow` at runtime, so omitting the peer is correct
rather than a workaround — the install drops to one package and about 11
seconds.

## Known limitation of the self-hosted container

`Search` and `Gemini: Synthesize Report` both reference **"Gateway credits"**
(`__aiGatewayManaged`), n8n Cloud's managed-credential feature, which does not
exist self-hosted. Both need real API keys instead.

`Search` is wired in series with `Tavily Search`, both with
`onError: continueRegularOutput`, so the analysis still completes when one of
them returns nothing.

## Re-exporting

Copy the workflow from the n8n canvas and overwrite the JSON, then re-add the
four top-level keys the clipboard format leaves out, or import will fail on a
`NOT NULL` constraint for `name`:

```json
{ "id": "competitive-analysis", "name": "Competitive Analysis", "active": false,
  "nodes": [...], "connections": {...}, "settings": { "executionOrder": "v1" } }
```

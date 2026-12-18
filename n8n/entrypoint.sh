#!/bin/sh
# Brings n8n up ready to run: installs the community nodes the workflow needs,
# creates its credentials from environment variables, imports the workflow,
# activates it, then hands over to n8n.
#
# Invoked as `sh /workflows/entrypoint.sh` so the file does not need its exec bit
# set, which a Windows bind mount does not reliably carry.
set -e

WORKFLOW=/workflows/competitive-analysis-workflow.json
WORKFLOW_ID=competitive-analysis
NODES_DIR=/home/node/.n8n/nodes

# The image's own entrypoint does this before starting n8n; overriding the
# entrypoint means doing it here or losing custom CA support.
if [ -d /opt/custom-certificates ]; then
  echo "[setup] Trusting custom certificates from /opt/custom-certificates."
  export NODE_OPTIONS="--use-openssl-ca $NODE_OPTIONS"
  export SSL_CERT_DIR=/opt/custom-certificates
  c_rehash /opt/custom-certificates
fi

# --- community nodes --------------------------------------------------------
# The workflow's "Search" node ships outside n8n, so without this the canvas
# shows an unrecognised node type and the workflow refuses to activate.
#
# --omit=peer is what makes this work at all. The package itself has no
# dependencies, but it peer-depends on n8n-workflow, and npm 7+ installs peer
# deps by default — that pulls in isolated-vm, which needs python3/make/g++ to
# compile and fails in this image. n8n already provides n8n-workflow at runtime,
# so skipping the peer is correct, not a workaround.
#
# $NODES_DIR lives in the n8n-data volume, so this is a one-time cost rather
# than something paid on every start.
if [ -n "$N8N_EXTRA_NODES" ]; then
  mkdir -p "$NODES_DIR"
  for pkg in $N8N_EXTRA_NODES; do
    if [ -d "$NODES_DIR/node_modules/$pkg" ]; then
      echo "[setup] $pkg already installed."
    else
      echo "[setup] Installing $pkg (first start only, takes a minute)"
      # Never fatal: a node that will not install should not cost you the editor
      # you need in order to fix it.
      if (cd "$NODES_DIR" && npm install "$pkg" --omit=peer --omit=dev --no-audit --no-fund); then
        echo "[setup] Installed $pkg."
      else
        echo "[setup] WARNING: could not install $pkg; its nodes will show as unrecognised." >&2
      fi
    fi
  done
fi

# --- credentials ------------------------------------------------------------
# n8n refuses to activate a workflow whose nodes point at credentials that do
# not exist, and credentials are deliberately left out of an exported workflow
# because they hold secrets. These are recreated here from the environment, with
# the fixed ids the workflow refers to.
#
# An EMPTY key still produces a credential, and that is on purpose: existence is
# what activation checks, so the webhook registers and the pipeline runs even
# before you have every key. The node holding an empty key fails at request
# time, which both search nodes survive (onError: continueRegularOutput).
#
# The file is written to the container's own /tmp — never to /workflows, which
# is mounted read-only from the repo — with owner-only permissions, and deleted
# as soon as it is imported, so the plaintext keys do not outlive the import.
CRED_FILE=/tmp/n8n-credentials.json
umask 077
cat > "$CRED_FILE" <<JSON
[
  {
    "id": "gemini-api",
    "name": "Gemini API",
    "type": "googlePalmApi",
    "data": {
      "host": "https://generativelanguage.googleapis.com",
      "apiKey": "${GEMINI_API_KEY:-}"
    }
  },
  {
    "id": "brave-api",
    "name": "Brave Search API",
    "type": "braveSearchApi",
    "data": {
      "apiKey": "${BRAVE_API_KEY:-}",
      "baseUrl": "https://api.search.brave.com/res/v1"
    }
  },
  {
    "id": "tavily-api",
    "name": "Tavily API",
    "type": "httpHeaderAuth",
    "data": {
      "name": "Authorization",
      "value": "Bearer ${TAVILY_API_KEY:-}"
    }
  },
  {
    "id": "callback-token",
    "name": "Backend Callback Token",
    "type": "httpHeaderAuth",
    "data": {
      "name": "X-Callback-Token",
      "value": "${N8N_CALLBACK_TOKEN:-}"
    }
  }
]
JSON

echo "[setup] Importing credentials"
if n8n import:credentials --input="$CRED_FILE"; then
  echo "[setup] Credentials ready."
else
  echo "[setup] WARNING: credential import failed; the workflow will not activate." >&2
fi
rm -f "$CRED_FILE"

# --- workflow ---------------------------------------------------------------
if [ -f "$WORKFLOW" ]; then
  echo "[setup] Importing $WORKFLOW"
  # The workflow carries a fixed id, so this updates in place and a restart
  # cannot create duplicates. Never fatal: a bad or half-written file should
  # still leave a reachable n8n for someone to fix it in.
  if n8n import:workflow --input="$WORKFLOW"; then
    # import:workflow always deactivates (honouring the JSON's active field needs
    # queue mode), so activation is a second step. Until it runs, the production
    # webhook is unregistered and the backend gets
    # "The requested webhook POST competitive-analysis is not registered".
    echo "[setup] Activating $WORKFLOW_ID"
    if n8n publish:workflow --id="$WORKFLOW_ID"; then
      echo "[setup] Active. Webhook: POST /webhook/competitive-analysis"
    else
      echo "[setup] WARNING: activation failed; activate it by hand in the editor." >&2
    fi
  else
    echo "[setup] WARNING: import failed; starting n8n anyway so the UI is reachable." >&2
  fi
else
  echo "[setup] No workflow at $WORKFLOW, nothing to import." >&2
fi

exec n8n start

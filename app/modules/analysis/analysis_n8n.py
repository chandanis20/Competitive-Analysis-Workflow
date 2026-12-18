from __future__ import annotations

import json
import logging

import httpx

from app.config.config import get_settings

logger = logging.getLogger(__name__)


class N8nUnavailable(Exception):
    pass


def _priorities(analysis) -> list[str]:
    """The stored focus list, always as a list.

    The workflow reads this without checking its type, so NULL and a malformed
    value both have to arrive as [] rather than None.
    """
    raw = getattr(analysis, "analysis_priorities", None)
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return [str(p) for p in parsed] if isinstance(parsed, list) else []


def build_trigger_payload(analysis) -> dict:
    settings = get_settings()
    callback_url = f"{settings.PUBLIC_API_BASE_URL.rstrip('/')}/api/webhook/n8n-callback"
    return {
        "analysis_id": str(analysis.id),
        "company_name": analysis.company_name,
        "company_website": analysis.company_website,
        "competitor_1_name": analysis.competitor_1_name,
        "competitor_1_website": analysis.competitor_1_website,
        "competitor_2_name": analysis.competitor_2_name,
        "competitor_2_website": analysis.competitor_2_website,
        "analysis_priorities": _priorities(analysis),
        "callback_url": callback_url,
    }


def trigger_workflow(payload: dict) -> str | None:
    settings = get_settings()
    url = settings.N8N_WEBHOOK_URL
    timeout = settings.N8N_TIMEOUT_SECONDS

    try:
        resp = httpx.post(url, json=payload, timeout=timeout)
        resp.raise_for_status()
    except httpx.ConnectError as e:
        logger.error("n8n connect failed for analysis=%s", payload.get("analysis_id"))
        raise N8nUnavailable("Could not connect to n8n: connection refused") from e
    except httpx.TimeoutException as e:
        logger.error("n8n timeout for analysis=%s", payload.get("analysis_id"))
        raise N8nUnavailable(f"n8n did not respond within {timeout}s") from e
    except httpx.HTTPStatusError as e:
        logger.error("n8n returned %s for analysis=%s", e.response.status_code, payload.get("analysis_id"))
        raise N8nUnavailable(f"n8n returned HTTP {e.response.status_code}") from e
    except httpx.HTTPError as e:
        logger.error("n8n request failed for analysis=%s", payload.get("analysis_id"))
        raise N8nUnavailable("n8n request failed") from e

    if resp.headers.get("content-type", "").startswith("application/json") and resp.content:
        try:
            body = resp.json()
        except Exception:
            body = {}
    else:
        body = {}
    return body.get("executionId") or body.get("execution_id")

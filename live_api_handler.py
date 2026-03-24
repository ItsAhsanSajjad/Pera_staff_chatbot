"""
PERA AI — Live API Handler

Isolated handler for live API queries. Only hits approved,
read-only endpoints. Never pollutes normal RAG pipeline.

Phase 5 UX module.
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

import requests

from log_config import get_logger

log = get_logger("pera.live_api")

# ── Approved live endpoints (read-only GETs only) ────────────

LIVE_ENDPOINTS: Dict[str, Dict[str, Any]] = {
    "divisions": {
        "url": "https://pera360.punjab.gov.pk/backend/api/app-data/divisions",
        "display_name": "PERA Divisions",
        "description": "Division reference data",
    },
    "pera_strength": {
        "url": "https://pera360.punjab.gov.pk/backend/api/pera-strength",
        "display_name": "PERA Strength",
        "description": "Workforce strength by division",
    },
    "finance_overview": {
        "url": "https://pera360.punjab.gov.pk/backend/api/finance-overview",
        "display_name": "Finance Overview",
        "description": "Monthly expenditure data",
    },
}

TIMEOUT_SECONDS = 15
MAX_RESPONSE_SIZE = 1024 * 1024  # 1MB


def get_approved_endpoints() -> List[Dict[str, str]]:
    """Return the list of approved live endpoints (for frontend display)."""
    return [
        {"key": k, "display_name": v["display_name"], "description": v["description"]}
        for k, v in LIVE_ENDPOINTS.items()
    ]


def _match_endpoint(question: str) -> Optional[str]:
    """
    Basic keyword matching to determine which endpoint to query.
    Returns endpoint key or None.
    """
    q = question.lower()

    # Division keywords
    if any(w in q for w in ["division", "divisions", "district", "districts"]):
        return "divisions"

    # Strength keywords
    if any(w in q for w in [
        "strength", "workforce", "on duty", "absent", "manpower",
        "employees", "staff", "personnel", "kitni tadadd", "strength kya",
    ]):
        return "pera_strength"

    # Finance keywords
    if any(w in q for w in [
        "finance", "expenditure", "budget", "spending", "expense",
        "kharcha", "maali", "paisa",
    ]):
        return "finance_overview"

    return None


def query_live_api(question: str) -> Dict[str, Any]:
    """
    Execute a live API query for the given question.

    Returns:
        success: bool
        answer: str (formatted answer text)
        endpoint_key: str
        endpoint_name: str
        timestamp: str (ISO format)
        raw_data: Any (response payload)
        error: str (if failed)
    """
    result: Dict[str, Any] = {
        "success": False,
        "answer": "",
        "endpoint_key": "",
        "endpoint_name": "",
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "raw_data": None,
        "error": None,
    }

    # 1. Match endpoint
    endpoint_key = _match_endpoint(question)
    if not endpoint_key:
        result["error"] = (
            "No approved live API endpoint matches this question. "
            "Live mode currently supports: divisions, workforce strength, and finance data. "
            "Please try a different question or switch to Documents or Stored API mode."
        )
        return result

    endpoint = LIVE_ENDPOINTS[endpoint_key]
    result["endpoint_key"] = endpoint_key
    result["endpoint_name"] = endpoint["display_name"]

    # 2. Fetch (read-only GET only)
    try:
        log.info("Live API query: %s -> %s", endpoint_key, endpoint["url"])
        resp = requests.get(
            endpoint["url"],
            headers={"Accept": "application/json"},
            timeout=TIMEOUT_SECONDS,
        )
        resp.raise_for_status()

        if len(resp.content) > MAX_RESPONSE_SIZE:
            result["error"] = "Response too large for live processing."
            return result

        data = resp.json()
        result["raw_data"] = data
        result["timestamp"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    except requests.Timeout:
        result["error"] = f"Live API request timed out after {TIMEOUT_SECONDS}s."
        log.warning("Live API timeout: %s", endpoint["url"])
        return result
    except requests.RequestException as e:
        result["error"] = f"Live API request failed: {e}"
        log.error("Live API error: %s — %s", endpoint["url"], e)
        return result

    # 3. Format response
    try:
        result["answer"] = _format_live_response(endpoint_key, data)
        result["success"] = True
    except Exception as e:
        result["error"] = f"Failed to format live response: {e}"
        log.error("Live API format error: %s", e, exc_info=True)

    return result


def _format_live_response(key: str, data: Any) -> str:
    """Format raw API response into readable text."""

    if key == "divisions":
        items = data if isinstance(data, list) else data.get("data", data)
        if isinstance(items, list):
            lines = [f"**Live Data: PERA Divisions** ({len(items)} records)\n"]
            for item in items[:50]:
                name = item.get("name", "N/A")
                did = item.get("id", item.get("districtId", "N/A"))
                lines.append(f"- **{name}** (ID: {did})")
            if len(items) > 50:
                lines.append(f"\n*...and {len(items) - 50} more records*")
            return "\n".join(lines)
        return f"**Live Data: PERA Divisions**\n\n{str(data)[:2000]}"

    elif key == "pera_strength":
        series = data.get("series", data) if isinstance(data, dict) else data
        if isinstance(series, list):
            lines = ["**Live Data: PERA Workforce Strength**\n"]
            total_strength = 0
            total_on_duty = 0
            total_absent = 0
            for item in series[:50]:
                division = item.get("divisionName", item.get("name", "N/A"))
                total = item.get("total", 0)
                on_duty = item.get("onDuty", 0)
                absent = item.get("absent", 0)
                total_strength += total
                total_on_duty += on_duty
                total_absent += absent
                lines.append(
                    f"- **{division}**: Total {total:,}, "
                    f"On Duty {on_duty:,}, Absent {absent:,}"
                )
            lines.insert(1, f"**Overall**: Total {total_strength:,}, "
                         f"On Duty {total_on_duty:,}, Absent {total_absent:,}\n")
            return "\n".join(lines)
        return f"**Live Data: PERA Strength**\n\n{str(data)[:2000]}"

    elif key == "finance_overview":
        series = data.get("series", data) if isinstance(data, dict) else data
        if isinstance(series, list):
            lines = ["**Live Data: PERA Finance Overview**\n"]
            for item in series[:24]:
                month = item.get("month", "N/A")
                exp = item.get("expenditure", 0)
                lines.append(f"- **{month}**: {exp:,.0f}" if isinstance(exp, (int, float))
                             else f"- **{month}**: {exp}")
            return "\n".join(lines)
        return f"**Live Data: Finance Overview**\n\n{str(data)[:2000]}"

    return f"**Live Data**\n\n{str(data)[:2000]}"

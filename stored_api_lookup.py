"""
PERA AI — Stored API Direct Lookup

Provides direct data retrieval from the SQLite api_records table
for known reference/lookup queries (e.g., "list divisions") that
cannot rely on FAISS vector search (API data is not in the FAISS index).

This module is used by the answer pipeline when:
- source_mode is 'stored_api' or 'both'
- the query matches a known lookup pattern (e.g., division list)
"""
from __future__ import annotations

import json
import re
import sqlite3
import os
from typing import Any, Dict, List, Optional, Tuple

from log_config import get_logger

log = get_logger("pera.stored_api_lookup")

# Default path to API ingestion database
_DEFAULT_DB_PATH = os.path.join("data", "api_ingestion.db")


# ── Lookup Intent Detection ──────────────────────────────────
_DIVISION_KEYWORDS = re.compile(
    r"\b(?:division|divisions|list\s+(?:all\s+)?divisions?|"
    r"show\s+divisions?|available\s+divisions?|pera\s+divisions?|"
    r"what\s+divisions?|which\s+divisions?|"
    r"how\s+many\s+divisions?|division\s+names?|"
    r"punjab\s+divisions?)\b",
    re.IGNORECASE,
)


def detect_lookup_intent(question: str) -> Optional[str]:
    """
    Detect if a question is a known reference/lookup query.
    Returns the lookup type string or None.

    Currently supported:
    - "divisions" — list of PERA/Punjab divisions
    """
    q = (question or "").strip()
    if _DIVISION_KEYWORDS.search(q):
        return "divisions"
    return None


# ── Direct Data Retrieval ─────────────────────────────────────

def lookup_divisions(db_path: str = _DEFAULT_DB_PATH) -> Optional[Dict[str, Any]]:
    """
    Fetch all division records from the SQLite api_records table.

    Returns:
        {
            "success": True,
            "source_id": "app_data_divisions",
            "records": [ {"id": 21, "name": "Bahawalpur", ...}, ... ],
            "formatted_answer": "...",
            "formatted_context": "...",  # XML-style context for LLM
        }
        or None if no data found.
    """
    if not os.path.exists(db_path):
        log.warning("API database not found at %s", db_path)
        return None

    try:
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT record_id, raw_json, normalized_text "
            "FROM api_records WHERE source_id = 'app_data_divisions' "
            "AND is_active = 1 ORDER BY record_id"
        ).fetchall()
        conn.close()
    except Exception as e:
        log.error("Failed to query division records: %s", e)
        return None

    if not rows:
        return None

    records = []
    for row in rows:
        try:
            raw = json.loads(row["raw_json"])
            records.append(raw)
        except (json.JSONDecodeError, KeyError):
            continue

    if not records:
        return None

    # Build formatted answer (direct list)
    lines = [f"**PERA Divisions** ({len(records)} divisions)\n"]
    for rec in sorted(records, key=lambda r: r.get("name", "")):
        name = rec.get("name", "N/A")
        div_id = rec.get("id", "N/A")
        lines.append(f"- **{name}** (ID: {div_id})")

    formatted_answer = "\n".join(lines)

    # Build XML-style context for the LLM (if needed for answer_question)
    context_parts = []
    for rec in records:
        name = rec.get("name", "N/A")
        div_id = rec.get("id", "N/A")
        text = (
            f"[Source Type: API]\n"
            f"[API Name: PERA App Data Divisions]\n"
            f"Division Name: {name}\n"
            f"Division ID: {div_id}"
        )
        context_parts.append(
            f'<evidence doc="app_data_divisions" source_type="api" '
            f'record_id="{div_id}" record_type="division" '
            f'api_source="app_data_divisions" eid="div_{div_id}">\n'
            f'{text}\n'
            f'</evidence>'
        )

    formatted_context = "\n\n".join(context_parts)

    log.info("Division lookup: found %d records from stored API", len(records))

    return {
        "success": True,
        "source_id": "app_data_divisions",
        "records": records,
        "formatted_answer": formatted_answer,
        "formatted_context": formatted_context,
        "count": len(records),
    }


def build_lookup_retrieval(
    lookup_result: Dict[str, Any],
    lookup_type: str,
) -> Dict[str, Any]:
    """
    Build a retrieval dict (same shape as retriever.retrieve() output)
    from a lookup result, so it can be passed to answer_question().

    IMPORTANT: All records are combined into a SINGLE evidence chunk
    to avoid the answerer's MAX_HITS_PER_DOC truncation (default: 6).
    For list/catalog queries, we need ALL records in the LLM context.
    """
    records = lookup_result.get("records", [])
    source_id = lookup_result.get("source_id", "")

    if not records:
        return {
            "question": "",
            "has_evidence": False,
            "evidence": [],
        }

    # Build a single consolidated text block with ALL records
    sorted_records = sorted(records, key=lambda r: r.get("name", ""))
    lines = [
        f"[Source Type: API]",
        f"[API Name: PERA App Data Divisions]",
        f"[Total Records: {len(sorted_records)}]",
        f"",
        f"Complete list of PERA divisions:",
    ]
    for rec in sorted_records:
        name = rec.get("name", "N/A")
        div_id = rec.get("id", "N/A")
        lines.append(f"- Division: {name} (ID: {div_id})")

    consolidated_text = "\n".join(lines)
    record_ids = ",".join(str(r.get("id", "")) for r in sorted_records)

    single_hit = {
        "text": consolidated_text,
        "score": 0.95,
        "_blend": 0.95,
        "page_start": "?",
        "page_end": "?",
        "public_path": "",
        "doc_authority": 2,
        "search_text": "",
        "source_type": "api",
        "api_source_id": source_id,
        "record_id": record_ids,
        "record_type": "division_list",
        "evidence_id": f"divisions_all_{len(sorted_records)}",
    }

    return {
        "question": "",
        "has_evidence": True,
        "evidence": [{
            "doc_name": "PERA App Data Divisions",
            "max_score": 0.95,
            "hits": [single_hit],
        }],
    }


def merge_lookup_with_rag(
    lookup_retrieval: Dict[str, Any],
    rag_retrieval: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Merge a lookup-based retrieval with a FAISS-based RAG retrieval.
    Lookup evidence comes first (higher priority), followed by document hits.
    Used for 'both' mode.
    """
    merged_evidence = []

    # Lookup evidence first (API data)
    if lookup_retrieval.get("has_evidence"):
        merged_evidence.extend(lookup_retrieval.get("evidence", []))

    # Then document RAG evidence
    if rag_retrieval.get("has_evidence"):
        merged_evidence.extend(rag_retrieval.get("evidence", []))

    return {
        "question": rag_retrieval.get("question", ""),
        "has_evidence": bool(merged_evidence),
        "evidence": merged_evidence,
    }

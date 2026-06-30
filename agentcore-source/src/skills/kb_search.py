"""
Bedrock Knowledge Base hybrid search helper.

Each `search_*` skill tool calls into this module so the
KB-leg + DDB-leg + merge logic lives in one place. The fallback
contract (KB error → DDB-only) and the merge ordering (KB ranks first,
DDB-only ids appended at the tail) are documented in
docs/v2/04-kb-resource-search.md.

Important: this module assumes `KNOWLEDGE_BASE_ID` is set. Skills MUST
gate registration of `search_*` tools on `kb_enabled()` returning True
— otherwise calls here fail at runtime instead of failing closed at
agent-surface time.
"""

from __future__ import annotations

import logging
import os
from concurrent.futures import ThreadPoolExecutor, TimeoutError as _Timeout
from typing import Any, Callable, Iterable, Optional

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

logger = logging.getLogger(__name__)

_DEFAULT_TIMEOUT_S = 6  # KB Retrieve P95 ~ 200-400ms; 6s is the budget for retries


def kb_enabled() -> bool:
    """Cheap check skills can use to decide whether to register search_* tools."""
    return bool(os.getenv("KNOWLEDGE_BASE_ID"))


def _kb_client():
    return boto3.client(
        "bedrock-agent-runtime",
        config=Config(
            read_timeout=_DEFAULT_TIMEOUT_S,
            connect_timeout=2,
            retries={"max_attempts": 2, "mode": "standard"},
        ),
    )


def kb_retrieve_ids(
    resource_type: str,
    query: str,
    *,
    limit: int = 20,
    status: Optional[str] = None,
) -> list[str]:
    """
    Run a KB hybrid Retrieve and return resource ids ordered by KB relevance.

    `resource_type` and `status` are server-side filters via Bedrock's
    `vectorSearchConfiguration.filter`. The OSS index types these fields
    as `keyword` (declared in src/constructs/knowledge-base-construct.ts
    via AWS::OpenSearchServerless::CollectionIndex), so `equals` filters
    match the stored value verbatim — which is what scopes ranking to
    only the requested resource type before top-K is returned.

    Returns [] on any KB error so callers can fall back to the DDB leg.
    """
    kb_id = os.environ["KNOWLEDGE_BASE_ID"]
    clauses: list[dict[str, Any]] = [
        {"equals": {"key": "resource_type", "value": resource_type}}
    ]
    if status:
        clauses.append({"equals": {"key": "status", "value": status}})
    kb_filter = clauses[0] if len(clauses) == 1 else {"andAll": clauses}
    try:
        client = _kb_client()
        resp = client.retrieve(
            knowledgeBaseId=kb_id,
            retrievalQuery={"text": query},
            retrievalConfiguration={
                "vectorSearchConfiguration": {
                    "numberOfResults": limit,
                    "overrideSearchType": "HYBRID",
                    "filter": kb_filter,
                }
            },
        )
    except ClientError as e:
        logger.warning("KB retrieve failed (%s): %s", resource_type, e)
        return []
    except Exception as e:
        logger.warning("KB retrieve unexpected error (%s): %s", resource_type, e)
        return []

    ids: list[str] = []
    seen: set[str] = set()
    for hit in resp.get("retrievalResults") or []:
        meta = hit.get("metadata") or {}
        rid = meta.get("resource_id")
        if rid and rid not in seen:
            seen.add(rid)
            ids.append(rid)
            if len(ids) >= limit:
                break
    return ids


def merge_preserving_order(*lists: Iterable[str]) -> list[str]:
    """KB ordering wins; DDB-only ids appended at the tail."""
    seen: set[str] = set()
    out: list[str] = []
    for lst in lists:
        for x in lst:
            if x and x not in seen:
                seen.add(x)
                out.append(x)
    return out


def run_legs_in_parallel(
    kb_leg: Callable[[], list[str]],
    ddb_leg: Callable[[], list[str]],
    *,
    timeout_s: float = _DEFAULT_TIMEOUT_S,
) -> tuple[list[str], list[str]]:
    """
    Run KB + DDB legs concurrently; return ([], []) safe defaults on
    individual failure. Either leg failing must not nuke the other.
    """
    with ThreadPoolExecutor(max_workers=2) as pool:
        kb_fut = pool.submit(kb_leg)
        ddb_fut = pool.submit(ddb_leg)

        try:
            kb_ids = kb_fut.result(timeout=timeout_s)
        except (_Timeout, Exception) as e:
            logger.warning("KB leg failed/timed out: %s", e)
            kb_ids = []

        try:
            ddb_ids = ddb_fut.result(timeout=timeout_s)
        except (_Timeout, Exception) as e:
            logger.warning("DDB leg failed/timed out: %s", e)
            ddb_ids = []

    return kb_ids, ddb_ids

"""
DynamoDB store for segment EDA cache.

Sidecar to the segments table — persists the breakdowns + chart_args an
analytics_expert EDA pass produced so re-opening a segment shows its
profile instantly with no Athena fan-out. The frontend writes the
breakdowns / chart_args / member_count_at_eda / last_membership_change_at_eda
fields at end-of-turn via PUT /segments/{id}/eda; the agent only writes
the prose summary via set_summary (set_eda_summary tool).

Schema:
    segment_id                       S   PK — same id as the segments table
    generated_at                     S   ISO 8601 of the most recent successful regen
    last_membership_change_at_eda    S   snapshot of segments.last_membership_change at EDA time
                                         (server-side stale comparison key)
    breakdowns                       M   {dimension: [rows]} from analytics_expert
    chart_args                       L   ordered list of ChartArgs for buildVegaLiteSpec
    summary_text                     S?  prose summary the analytics expert produced
    member_count_at_eda              N   segment.member_count snapshot at EDA time
    version                          N   schema version — bump on breaking shape changes

Holds no business logic; the resolver computes is_stale, the FE owns
the bulk write, the agent only patches the summary. This module is the
DDB primitive.
"""

from __future__ import annotations

import os
from typing import Any, Optional

import boto3
import structlog
from botocore.exceptions import ClientError


logger = structlog.get_logger(__name__)


CACHE_SCHEMA_VERSION = 1


class SegmentEdaCacheStore:
    """Thin wrapper over the SegmentEdaCacheTable.

    Two operations cover the agent-side surface:
      - set_summary(segment_id, summary_text) — patch prose-only via the
        set_eda_summary tool.
      - delete(segment_id) — Clear-cache button + segment-delete fallout.

    The bulk row write (breakdowns, chart_args, …) is the frontend's
    PUT /segments/{id}/eda; staleness is computed server-side in the
    resolver.
    """

    def __init__(
        self,
        table_name: Optional[str] = None,
        region_name: Optional[str] = None,
        dynamodb_resource: Any = None,
    ) -> None:
        self.table_name = table_name or os.environ["SEGMENT_EDA_CACHE_TABLE_NAME"]
        self.region_name = region_name or os.getenv("AWS_REGION", "us-east-1")
        self._dynamodb = dynamodb_resource or boto3.resource(
            "dynamodb", region_name=self.region_name
        )
        self._table = self._dynamodb.Table(self.table_name)

    def get_status(self, segment_id: str, live_membership_change: Optional[str] = None) -> dict:
        """Lightweight status read — what the orchestrator needs to decide
        whether to offer view-vs-refresh after a get_segment.

        Avoids pulling the (potentially large) ``chart_args`` / ``breakdowns``
        rows by using a ProjectionExpression. ``is_stale`` is computed
        when the caller passes the segment row's current
        ``last_membership_change``.

        Returns ``{has_cache: bool}`` always; on a hit, also
        ``generated_at``, ``is_stale``, ``chart_count``, ``member_count_at_eda``,
        ``summary_text``.
        """
        try:
            resp = self._table.get_item(
                Key={"segment_id": segment_id},
                ProjectionExpression=(
                    "generated_at,last_membership_change_at_eda,"
                    "member_count_at_eda,summary_text,chart_args"
                ),
            )
            item = resp.get("Item")
            if not item:
                return {"has_cache": False}
            cached_change = item.get("last_membership_change_at_eda") or ""
            live = live_membership_change or ""
            is_stale = bool(not live or not cached_change or cached_change != live)
            chart_args = item.get("chart_args") or []
            member_count = item.get("member_count_at_eda")
            try:
                member_count = int(member_count) if member_count is not None else None
            except (TypeError, ValueError):
                member_count = None
            summary = item.get("summary_text")
            return {
                "has_cache": True,
                "generated_at": item.get("generated_at"),
                "is_stale": is_stale,
                "chart_count": len(chart_args) if isinstance(chart_args, list) else 0,
                "member_count_at_eda": member_count,
                "summary_text": summary if isinstance(summary, str) else None,
            }
        except ClientError as e:
            logger.warning(
                "segment_eda_cache.get_status_failed",
                segment_id=segment_id,
                error=str(e),
            )
            return {"has_cache": False}

    def get_status_batch(
        self,
        segment_ids_with_membership: list[tuple[str, str]],
    ) -> dict:
        """Batch variant of ``get_status`` for list_segments.

        Args:
            segment_ids_with_membership: list of ``(segment_id, live_membership_change)``.

        Returns:
            ``{segment_id: status_dict}`` covering every input id. Ids
            with no cache row map to ``{has_cache: False}``.

        Single ``BatchGetItem`` call (max 100 keys per AWS limit), so
        this is O(1) round-trip even for a full list_segments page. The
        cache store is best-effort: any error returns the all-misses
        default for every id.
        """
        result: dict = {sid: {"has_cache": False} for sid, _ in segment_ids_with_membership}
        if not segment_ids_with_membership:
            return result
        membership_lookup = {sid: change for sid, change in segment_ids_with_membership}
        # BatchGetItem caps at 100 keys per call.
        ids = list(membership_lookup.keys())
        try:
            for i in range(0, len(ids), 100):
                chunk = ids[i : i + 100]
                resp = self._dynamodb.batch_get_item(
                    RequestItems={
                        self.table_name: {
                            "Keys": [{"segment_id": sid} for sid in chunk],
                            "ProjectionExpression": (
                                "segment_id,generated_at,last_membership_change_at_eda,"
                                "member_count_at_eda,summary_text,chart_args"
                            ),
                        }
                    }
                )
                for item in resp.get("Responses", {}).get(self.table_name, []) or []:
                    sid = item.get("segment_id")
                    if not sid:
                        continue
                    cached_change = item.get("last_membership_change_at_eda") or ""
                    live = membership_lookup.get(sid) or ""
                    is_stale = bool(
                        not live or not cached_change or cached_change != live
                    )
                    chart_args = item.get("chart_args") or []
                    member_count = item.get("member_count_at_eda")
                    try:
                        member_count = int(member_count) if member_count is not None else None
                    except (TypeError, ValueError):
                        member_count = None
                    summary = item.get("summary_text")
                    result[sid] = {
                        "has_cache": True,
                        "generated_at": item.get("generated_at"),
                        "is_stale": is_stale,
                        "chart_count": len(chart_args) if isinstance(chart_args, list) else 0,
                        "member_count_at_eda": member_count,
                        "summary_text": summary if isinstance(summary, str) else None,
                    }
        except ClientError as e:
            logger.warning("segment_eda_cache.get_status_batch_failed", error=str(e))
        return result

    def set_summary(self, segment_id: str, summary_text: str) -> None:
        """Patch only the prose summary on the cache row.

        Uses UpdateExpression so the row is created (with just the
        summary) if missing, or patched in place if the FE already
        wrote it. No clobber of breakdowns / chart_args either way.
        The frontend's subsequent PUT preserves the summary when its
        own payload omits it.
        """
        try:
            self._table.update_item(
                Key={"segment_id": segment_id},
                UpdateExpression="SET summary_text = :s, version = if_not_exists(version, :v)",
                ExpressionAttributeValues={
                    ":s": summary_text,
                    ":v": CACHE_SCHEMA_VERSION,
                },
            )
            logger.info("segment_eda_cache.set_summary", segment_id=segment_id)
        except ClientError as e:
            logger.warning(
                "segment_eda_cache.set_summary_failed",
                segment_id=segment_id,
                error=str(e),
            )

    def delete(self, segment_id: str) -> None:
        try:
            self._table.delete_item(Key={"segment_id": segment_id})
            logger.info("segment_eda_cache.delete", segment_id=segment_id)
        except ClientError as e:
            logger.warning(
                "segment_eda_cache.delete_failed",
                segment_id=segment_id,
                error=str(e),
            )

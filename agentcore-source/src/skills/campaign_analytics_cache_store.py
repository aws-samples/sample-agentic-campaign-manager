"""
DynamoDB store for per-campaign analytics cache.

Sidecar to the campaigns table — persists the chart_args + breakdowns an
analytics_expert pass produced for a single campaign so re-opening the
campaign's Analytics tab shows its profile instantly with no Athena
fan-out. Mirrors ``segment_eda_cache_store`` row-for-row; the agent
writes only the prose summary via ``set_campaign_analytics_summary``,
the frontend writes the bulk row via PUT /campaigns/{id}/analytics.

Schema:
    campaign_id        S   PK — same id as the campaigns table
    generated_at       S   ISO 8601 of the most recent successful regen
    breakdowns         M   {dimension: [rows]} from analytics_expert
    chart_args         L   ordered list of ChartArgs for buildVegaLiteSpec
    summary_text       S?  prose summary the analytics expert produced
    version            N   schema version — bump on breaking shape changes

No staleness key — campaign engagement keeps accumulating but the user
controls regeneration explicitly via the Regenerate button. If they
want fresh data they click; otherwise the cached pass is fine.
"""

from __future__ import annotations

import os
from typing import Any, Optional

import boto3
import structlog
from botocore.exceptions import ClientError


logger = structlog.get_logger(__name__)


CACHE_SCHEMA_VERSION = 1


class CampaignAnalyticsCacheStore:
    """Thin wrapper over the CampaignAnalyticsCacheTable.

    Two operations cover the agent-side surface:
      - set_summary(campaign_id, summary_text) — patch prose-only via
        the set_campaign_analytics_summary tool.
      - delete(campaign_id) — Clear-cache button + campaign-delete fallout.

    The bulk row write (breakdowns, chart_args, …) is the frontend's
    PUT /campaigns/{id}/analytics.
    """

    def __init__(
        self,
        table_name: Optional[str] = None,
        region_name: Optional[str] = None,
        dynamodb_resource: Any = None,
    ) -> None:
        self.table_name = table_name or os.environ["CAMPAIGN_ANALYTICS_CACHE_TABLE_NAME"]
        self.region_name = region_name or os.getenv("AWS_REGION", "us-east-1")
        self._dynamodb = dynamodb_resource or boto3.resource(
            "dynamodb", region_name=self.region_name
        )
        self._table = self._dynamodb.Table(self.table_name)

    def get_status(self, campaign_id: str) -> dict:
        """Lightweight status read — what the orchestrator needs to
        decide view-vs-refresh after a get_campaign. Excludes the bulk
        chart_args / breakdowns rows via ProjectionExpression.

        Returns ``{has_cache: bool}`` always; on a hit, also
        ``generated_at``, ``chart_count``, ``summary_text``.

        Campaign cache has no membership-style staleness signal — the
        user decides whether the snapshot is fresh enough based on
        ``generated_at``.
        """
        try:
            resp = self._table.get_item(
                Key={"campaign_id": campaign_id},
                ProjectionExpression="generated_at,summary_text,chart_args",
            )
            item = resp.get("Item")
            if not item:
                return {"has_cache": False}
            chart_args = item.get("chart_args") or []
            summary = item.get("summary_text")
            return {
                "has_cache": True,
                "generated_at": item.get("generated_at"),
                "chart_count": len(chart_args) if isinstance(chart_args, list) else 0,
                "summary_text": summary if isinstance(summary, str) else None,
            }
        except ClientError as e:
            logger.warning(
                "campaign_analytics_cache.get_status_failed",
                campaign_id=campaign_id,
                error=str(e),
            )
            return {"has_cache": False}

    def get_status_batch(self, campaign_ids: list[str]) -> dict:
        """Batch variant of ``get_status`` for list_campaigns / search_campaigns.

        Single ``BatchGetItem`` per 100-id chunk. Best-effort: any error
        returns all-misses.
        """
        result: dict = {cid: {"has_cache": False} for cid in campaign_ids}
        if not campaign_ids:
            return result
        try:
            for i in range(0, len(campaign_ids), 100):
                chunk = campaign_ids[i : i + 100]
                resp = self._dynamodb.batch_get_item(
                    RequestItems={
                        self.table_name: {
                            "Keys": [{"campaign_id": cid} for cid in chunk],
                            "ProjectionExpression": (
                                "campaign_id,generated_at,summary_text,chart_args"
                            ),
                        }
                    }
                )
                for item in resp.get("Responses", {}).get(self.table_name, []) or []:
                    cid = item.get("campaign_id")
                    if not cid:
                        continue
                    chart_args = item.get("chart_args") or []
                    summary = item.get("summary_text")
                    result[cid] = {
                        "has_cache": True,
                        "generated_at": item.get("generated_at"),
                        "chart_count": len(chart_args) if isinstance(chart_args, list) else 0,
                        "summary_text": summary if isinstance(summary, str) else None,
                    }
        except ClientError as e:
            logger.warning("campaign_analytics_cache.get_status_batch_failed", error=str(e))
        return result

    def set_summary(self, campaign_id: str, summary_text: str) -> None:
        """Patch only the prose summary on the cache row."""
        try:
            self._table.update_item(
                Key={"campaign_id": campaign_id},
                UpdateExpression="SET summary_text = :s, version = if_not_exists(version, :v)",
                ExpressionAttributeValues={
                    ":s": summary_text,
                    ":v": CACHE_SCHEMA_VERSION,
                },
            )
            logger.info("campaign_analytics_cache.set_summary", campaign_id=campaign_id)
        except ClientError as e:
            logger.warning(
                "campaign_analytics_cache.set_summary_failed",
                campaign_id=campaign_id,
                error=str(e),
            )

    def delete(self, campaign_id: str) -> None:
        try:
            self._table.delete_item(Key={"campaign_id": campaign_id})
            logger.info("campaign_analytics_cache.delete", campaign_id=campaign_id)
        except ClientError as e:
            logger.warning(
                "campaign_analytics_cache.delete_failed",
                campaign_id=campaign_id,
                error=str(e),
            )

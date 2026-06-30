"""
DynamoDB store for customer-segment membership (step 10).

Membership only exists in S3 parquet today; this module mirrors it
into DynamoDB so the customer-detail panel and the agent's segment
picker can ask "which segments does customer X belong to?" without
re-reading every segment's parquet.

Schema (see [docs/v2/10-customer-segment-index.md](../../../docs/v2/10-customer-segment-index.md)):
    customer_id      S   PK
    segment_id       S   SK
    added_at         S   ISO 8601 — first time the row appeared
    segment_name     S   denormalized for the customer panel

GSI **segment-customers-index**: (segment_id, customer_id) — flips the
table for "every customer in segment Y" reads.

The skill layer holds all business logic; this module just exposes
the DynamoDB primitives the skill needs.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

import boto3
import structlog

logger = structlog.get_logger(__name__)


SEGMENT_GSI = "segment-customers-index"

# DDB BatchWriteItem hard limit — must match exactly.
BATCH_WRITE_CHUNK = 25


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class SegmentMembershipStore:
    """Thin wrapper over the CustomerSegmentMembershipTable.

    Five operations cover every mutation path:
      - replace_membership (snapshot-replace on segment create/refresh)
      - delete_membership_for_segment (segment delete)
      - delete_membership_for_customer (customer delete)
      - rename_segment (denormalized segment_name fan-out)
      - query_*_for_* reads
    """

    def __init__(
        self,
        table_name: Optional[str] = None,
        region_name: Optional[str] = None,
        dynamodb_resource: Any = None,
    ) -> None:
        self.table_name = table_name or os.environ["CUSTOMER_SEGMENT_MEMBERSHIP_TABLE_NAME"]
        self.region_name = region_name or os.getenv("AWS_REGION", "us-east-1")
        self._dynamodb = dynamodb_resource or boto3.resource(
            "dynamodb", region_name=self.region_name
        )
        self._table = self._dynamodb.Table(self.table_name)

    # ---------- Reads ----------

    def query_segments_for_customer(self, customer_id: str) -> List[Dict[str, Any]]:
        """Every membership row for one customer (PK Query — cheap)."""
        items: List[Dict[str, Any]] = []
        kwargs: Dict[str, Any] = {
            "KeyConditionExpression": "customer_id = :cid",
            "ExpressionAttributeValues": {":cid": customer_id},
        }
        while True:
            resp = self._table.query(**kwargs)
            items.extend(resp.get("Items") or [])
            last = resp.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        return items

    def query_customers_for_segment(self, segment_id: str) -> List[str]:
        """Every customer_id in a segment (GSI Query)."""
        ids: List[str] = []
        kwargs: Dict[str, Any] = {
            "IndexName": SEGMENT_GSI,
            "KeyConditionExpression": "segment_id = :sid",
            "ExpressionAttributeValues": {":sid": segment_id},
            "ProjectionExpression": "customer_id",
        }
        while True:
            resp = self._table.query(**kwargs)
            for item in resp.get("Items") or []:
                cid = item.get("customer_id")
                if cid:
                    ids.append(cid)
            last = resp.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        return ids

    # ---------- Writes ----------

    def replace_membership(
        self,
        *,
        segment_id: str,
        segment_name: str,
        customer_ids: Iterable[str],
    ) -> Dict[str, int]:
        """Snapshot-replace the membership for one segment.

        Deletes every existing (?, segment_id) row via the GSI, then
        BatchWrites the new rows. Snapshot-replace tolerates partial
        failure: a retry just produces the same final state.

        Returns counters: ``{"deleted": N, "written": M}``.
        """
        # 1) GSI Query for existing customer_ids in this segment
        old_customer_ids = self.query_customers_for_segment(segment_id)

        # 2) BatchDelete the old rows. PK is (customer_id, segment_id)
        #    — must hit the BASE table, not the GSI.
        deleted = self._batch_delete(
            keys=[{"customer_id": cid, "segment_id": segment_id} for cid in old_customer_ids],
        )

        # 3) BatchWrite the new rows.
        now = _now_iso()
        new_ids = list({cid for cid in customer_ids if cid})
        items = [
            {
                "customer_id": cid,
                "segment_id": segment_id,
                "segment_name": segment_name,
                "added_at": now,
            }
            for cid in new_ids
        ]
        written = self._batch_put(items)

        logger.info(
            "segment_membership.replace",
            segment_id=segment_id,
            deleted=deleted,
            written=written,
        )
        return {"deleted": deleted, "written": written}

    def apply_diff(
        self,
        *,
        segment_id: str,
        segment_name: str,
        adds: Iterable[str],
        removes: Iterable[str],
    ) -> Dict[str, int]:
        """Apply a membership diff. Returns ``{"added": N, "removed": M}``.

        Adds become PUTs; removes become DELETEs. The hourly refresh path
        uses this instead of ``replace_membership`` so a 100k-member segment
        with ~50 membership changes writes ~50 rows, not 200k.
        """
        add_ids = list({cid for cid in adds if cid})
        remove_ids = list({cid for cid in removes if cid})

        now = _now_iso()
        items = [
            {
                "customer_id": cid,
                "segment_id": segment_id,
                "segment_name": segment_name,
                "added_at": now,
            }
            for cid in add_ids
        ]
        added = self._batch_put(items)

        removed = self._batch_delete(
            keys=[{"customer_id": cid, "segment_id": segment_id} for cid in remove_ids],
        )

        logger.info(
            "segment_membership.apply_diff",
            segment_id=segment_id,
            added=added,
            removed=removed,
        )
        return {"added": added, "removed": removed}

    def delete_membership_for_segment(self, segment_id: str) -> int:
        """Drop every row referencing this segment_id."""
        old_customer_ids = self.query_customers_for_segment(segment_id)
        deleted = self._batch_delete(
            keys=[{"customer_id": cid, "segment_id": segment_id} for cid in old_customer_ids],
        )
        logger.info("segment_membership.delete_segment", segment_id=segment_id, deleted=deleted)
        return deleted

    def delete_membership_for_customer(self, customer_id: str) -> int:
        """Drop every row referencing this customer_id."""
        rows = self.query_segments_for_customer(customer_id)
        deleted = self._batch_delete(
            keys=[
                {"customer_id": customer_id, "segment_id": r["segment_id"]}
                for r in rows
                if r.get("segment_id")
            ],
        )
        logger.info("segment_membership.delete_customer", customer_id=customer_id, deleted=deleted)
        return deleted

    def rename_segment(self, segment_id: str, new_name: str) -> int:
        """Fan out a segment rename across every membership row.

        Denormalized `segment_name` is on the customer panel — when
        the segment renames, every row needs the new value or the
        panel shows stale text. Best-effort: failures here only
        affect display; the segments table is the source of truth.
        """
        old_customer_ids = self.query_customers_for_segment(segment_id)
        updated = 0
        for cid in old_customer_ids:
            try:
                self._table.update_item(
                    Key={"customer_id": cid, "segment_id": segment_id},
                    UpdateExpression="SET segment_name = :n",
                    ExpressionAttributeValues={":n": new_name},
                    ConditionExpression="attribute_exists(customer_id)",
                )
                updated += 1
            except Exception as e:
                logger.warning(
                    "segment_membership.rename.row_failed",
                    customer_id=cid,
                    segment_id=segment_id,
                    error=str(e),
                )
        logger.info(
            "segment_membership.rename",
            segment_id=segment_id,
            new_name=new_name,
            updated=updated,
        )
        return updated

    # ---------- BatchWriteItem helpers ----------

    def _batch_put(self, items: List[Dict[str, Any]]) -> int:
        """BatchWriteItem in 25-row chunks via the resource-level BatchWriter
        (handles unprocessed-item retries for us)."""
        written = 0
        with self._table.batch_writer() as bw:
            for item in items:
                bw.put_item(Item=item)
                written += 1
        return written

    def _batch_delete(self, *, keys: List[Dict[str, str]]) -> int:
        """BatchDelete via BatchWriter (chunks + unprocessed retries)."""
        deleted = 0
        if not keys:
            return 0
        with self._table.batch_writer() as bw:
            for key in keys:
                bw.delete_item(Key=key)
                deleted += 1
        return deleted

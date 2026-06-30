"""
DynamoDB store for email-template **identity** (step 3 of the v2 plan).

Decouples the user-facing template id (a ULID, stable across renames and
recreates) from the SES `TemplateName` primitive. The skill rewrite that
lands in the next commit calls into this module for every metadata
read/write; SES body operations stay in `email_template_skill` and
target whatever `ses_template_name` this row points at.

Schema (see docs/v2/03-template-metadata.md for the full spec):
    template_id        S   PK — ULID
    name               S   user-facing label
    name_lower         S   GSI partition key (case-insensitive uniqueness)
    description        S?  free text
    tags               SS? optional tag set
    category           S?
    ses_template_name  S   SES TemplateName this metadata points at
    subject            S?  cached for list views
    created_date       S   ISO 8601
    updated_date       S   ISO 8601
    status             S   active | deleted
    sync_status        S   synced | drift
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

import boto3
import structlog
from botocore.exceptions import ClientError
from ulid import ULID

logger = structlog.get_logger(__name__)


NAME_INDEX = "name-index"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class TemplateMetadataStore:
    """Thin wrapper over the EmailTemplateMetadataTable.

    Holds no business logic — the skill layer (commit 2) decides ordering
    against SES, error surfacing, and the dual-write drift bookkeeping.
    This class just exposes the DDB primitives the skill needs.
    """

    def __init__(
        self,
        table_name: Optional[str] = None,
        region_name: Optional[str] = None,
        dynamodb_resource: Any = None,
    ) -> None:
        self.table_name = table_name or os.environ["EMAIL_TEMPLATE_METADATA_TABLE_NAME"]
        self.region_name = region_name or os.getenv("AWS_REGION", "us-east-1")
        self._dynamodb = dynamodb_resource or boto3.resource(
            "dynamodb", region_name=self.region_name
        )
        self._table = self._dynamodb.Table(self.table_name)

    # ---------- ULID ----------

    @staticmethod
    def new_template_id() -> str:
        """Generate a fresh ULID for a new template row."""
        return str(ULID())

    # ---------- Reads ----------

    def get(self, template_id: str) -> Optional[Dict[str, Any]]:
        resp = self._table.get_item(Key={"template_id": template_id})
        return resp.get("Item")

    def get_by_ses_name(self, ses_template_name: str) -> Optional[Dict[str, Any]]:
        """Find the row whose `ses_template_name` matches.

        Used by the backfill + adopt-on-read paths to keep the
        one-row-per-SES-name invariant. Implemented as a Scan with a
        FilterExpression — we don't index on `ses_template_name` because
        the only reads that need it are the backfill (one-shot) and
        adopt-on-read (rare; only when SES has rows DDB doesn't), so a
        full GSI is dead weight.
        """
        resp = self._table.scan(
            FilterExpression="ses_template_name = :n",
            ExpressionAttributeValues={":n": ses_template_name},
        )
        items = resp.get("Items") or []
        if not items:
            return None
        if len(items) > 1:
            logger.warning(
                "template_metadata_store.duplicate_ses_name",
                ses_template_name=ses_template_name,
                count=len(items),
            )
        return items[0]

    def get_by_name_lower(self, name_lower: str) -> Optional[Dict[str, Any]]:
        """GSI lookup for the case-insensitive name uniqueness check.

        Tombstoned rows keep `name_lower` on the row (the GSI doesn't
        support a sparse "active-only" projection without a schema
        change), so we filter them out at query time. This frees the
        name as soon as the template is deleted, matching user
        expectations.

        GSIs are eventually consistent (see Risk 3 in the spec) — a
        rare race can let two simultaneous creates with the same name
        both pass. Acceptable for a single-tenant footprint.
        """
        resp = self._table.query(
            IndexName=NAME_INDEX,
            KeyConditionExpression="name_lower = :n",
            FilterExpression="#s <> :deleted",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":n": name_lower,
                ":deleted": "deleted",
            },
            Limit=1,
        )
        items = resp.get("Items") or []
        return items[0] if items else None

    def scan_active(
        self,
        *,
        name_contains: Optional[str] = None,
        category: Optional[str] = None,
        tag: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Return all rows with `status="active"`. Paginated under the hood.

        Optional filters narrow the result via DynamoDB FilterExpression:
        - name_contains: substring match (case-sensitive) against `name`
        - category: exact match against `category`
        - tag: membership check against the `tags` SS

        NOTE: FilterExpression is applied AFTER each Scan page reads —
        RCU is billed on the pre-filter rows, so this is NOT cheaper
        than scanning all and filtering client-side. The win is fewer
        rows shipped back to callers (and ultimately fewer tokens to
        the LLM). Don't assume this scales.
        """
        filters: List[str] = ["#s = :a"]
        names: Dict[str, str] = {"#s": "status"}
        values: Dict[str, Any] = {":a": "active"}

        if name_contains:
            filters.append("contains(#n, :name_contains)")
            names["#n"] = "name"
            values[":name_contains"] = name_contains
        if category:
            filters.append("category = :category")
            values[":category"] = category
        if tag:
            filters.append("contains(tags, :tag)")
            values[":tag"] = tag

        items: List[Dict[str, Any]] = []
        kwargs: Dict[str, Any] = {
            "FilterExpression": " AND ".join(filters),
            "ExpressionAttributeNames": names,
            "ExpressionAttributeValues": values,
        }
        while True:
            resp = self._table.scan(**kwargs)
            items.extend(resp.get("Items") or [])
            last = resp.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        return items

    # ---------- Writes ----------

    def put_new(
        self,
        *,
        template_id: str,
        name: str,
        ses_template_name: str,
        subject: Optional[str] = None,
        description: Optional[str] = None,
        category: Optional[str] = None,
        tags: Optional[Iterable[str]] = None,
        sync_status: str = "synced",
    ) -> Dict[str, Any]:
        """Write a fresh row.

        Uses a `template_id`-keyed `attribute_not_exists` condition so a
        retry never silently overwrites an unrelated row that happens to
        collide on the same ULID (vanishingly unlikely, but cheap to
        defend against).
        """
        now = _now_iso()
        item: Dict[str, Any] = {
            "template_id": template_id,
            "name": name,
            "name_lower": name.lower(),
            "ses_template_name": ses_template_name,
            "created_date": now,
            "updated_date": now,
            "status": "active",
            "sync_status": sync_status,
        }
        if subject is not None:
            item["subject"] = subject
        if description is not None:
            item["description"] = description
        if category is not None:
            item["category"] = category
        if tags:
            item["tags"] = set(tags)

        try:
            self._table.put_item(
                Item=item,
                ConditionExpression="attribute_not_exists(template_id)",
            )
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise TemplateAlreadyExists(
                    f"template_id collision: {template_id}"
                ) from e
            raise
        return item

    def update_metadata(
        self,
        template_id: str,
        *,
        name: Optional[str] = None,
        description: Optional[str] = None,
        category: Optional[str] = None,
        tags: Optional[Iterable[str]] = None,
    ) -> Dict[str, Any]:
        """Update metadata-only fields (no SES touch).

        `name` change updates both `name` and `name_lower` atomically.
        Caller is responsible for the case-insensitive uniqueness check
        before invoking this.
        """
        sets: List[str] = ["updated_date = :u"]
        values: Dict[str, Any] = {":u": _now_iso()}
        names: Dict[str, str] = {}

        if name is not None:
            sets.append("#n = :n")
            sets.append("name_lower = :nl")
            names["#n"] = "name"
            values[":n"] = name
            values[":nl"] = name.lower()
        if description is not None:
            sets.append("description = :d")
            values[":d"] = description
        if category is not None:
            sets.append("category = :c")
            values[":c"] = category
        if tags is not None:
            sets.append("tags = :t")
            values[":t"] = set(tags) if tags else None  # empty SS not allowed

        kwargs: Dict[str, Any] = {
            "Key": {"template_id": template_id},
            "UpdateExpression": "SET " + ", ".join(sets),
            "ExpressionAttributeValues": values,
            "ConditionExpression": "attribute_exists(template_id)",
            "ReturnValues": "ALL_NEW",
        }
        if names:
            kwargs["ExpressionAttributeNames"] = names

        resp = self._table.update_item(**kwargs)
        return resp.get("Attributes") or {}

    def update_subject_cache(
        self, template_id: str, subject: str
    ) -> Dict[str, Any]:
        """Refresh the cached subject after a body edit hits SES."""
        resp = self._table.update_item(
            Key={"template_id": template_id},
            UpdateExpression="SET subject = :s, updated_date = :u",
            ExpressionAttributeValues={":s": subject, ":u": _now_iso()},
            ConditionExpression="attribute_exists(template_id)",
            ReturnValues="ALL_NEW",
        )
        return resp.get("Attributes") or {}

    def mark_drift(self, template_id: str) -> None:
        """Flip `sync_status="drift"` after a SES-side dual-write failure."""
        self._table.update_item(
            Key={"template_id": template_id},
            UpdateExpression="SET sync_status = :d, updated_date = :u",
            ExpressionAttributeValues={":d": "drift", ":u": _now_iso()},
        )

    def mark_synced(self, template_id: str) -> None:
        """Clear drift after a successful retry."""
        self._table.update_item(
            Key={"template_id": template_id},
            UpdateExpression="SET sync_status = :s, updated_date = :u",
            ExpressionAttributeValues={":s": "synced", ":u": _now_iso()},
        )

    def tombstone(self, template_id: str) -> None:
        """Soft-delete: matches the segments pattern."""
        self._table.update_item(
            Key={"template_id": template_id},
            UpdateExpression="SET #s = :d, updated_date = :u",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":d": "deleted", ":u": _now_iso()},
        )

    # ---------- Adopt-on-read ----------

    def adopt_ses_template(
        self,
        *,
        ses_template_name: str,
        subject: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create a metadata row for a SES-direct template.

        Idempotent: if a row already references this `ses_template_name`,
        return it untouched. Otherwise mint a fresh ULID and write a
        synced row with the existing SES name as both `name` and
        `ses_template_name` (matching the backfill behavior).
        """
        existing = self.get_by_ses_name(ses_template_name)
        if existing is not None:
            return existing

        template_id = self.new_template_id()
        logger.info(
            "template_metadata_store.adopt_on_read",
            ses_template_name=ses_template_name,
            template_id=template_id,
        )
        return self.put_new(
            template_id=template_id,
            name=ses_template_name,
            ses_template_name=ses_template_name,
            subject=subject,
            sync_status="synced",
        )


class TemplateAlreadyExists(Exception):
    """Raised when `put_new` hits a `template_id` collision."""

"""
KB sync — DynamoDB Streams → S3 (.txt + .metadata.json) + SQS notify.

One Lambda subscribed to three streams (campaign / segment / template
metadata). For each record:

1. Pick the resource_type by table ARN.
2. Render the row to a flat .txt body (what Bedrock embeds + does BM25 on).
3. Write a sidecar .metadata.json with filterable attributes
   (`resource_type`, `status`, `owner`, plus `created_at` numeric for
   future use — kept out of the OSS index because CFN forbids `long`
   field types in `AWS::OpenSearchServerless::Index`, see
   knowledge-base-construct.ts).
4. Notify the debouncer queue so a single ingestion job collapses bursts.

REMOVE events tombstone the docs in S3 (delete .txt + sidecar). KB picks
that up on the next ingestion run.

Env vars:
    KB_RESOURCES_BUCKET   target bucket (KnowledgeBaseConstruct)
    KB_INGEST_QUEUE_URL   debouncer SQS queue
    CAMPAIGN_TABLE_NAME, SEGMENT_TABLE_NAME, EMAIL_TEMPLATE_METADATA_TABLE_NAME
        used to recognise stream sources by ARN suffix.
"""

from __future__ import annotations

import json
import logging
import os
from decimal import Decimal
from typing import Any

import re
import boto3
from boto3.dynamodb.types import TypeDeserializer

logger = logging.getLogger()
logger.setLevel(os.getenv("LOG_LEVEL", "INFO"))

s3 = boto3.client("s3")
sqs = boto3.client("sqs")
ses = boto3.client("sesv2")

# Option A: include the SES template body in what KB embeds for templates.
# Disable the env var to back out without code changes if SES read costs
# spike or the body becomes a recall liability.
INDEX_TEMPLATE_BODY = os.getenv("KB_INDEX_TEMPLATE_BODY", "true").lower() == "true"

# Body cap. Titan v2 truncates at 8192 tokens (~32KB chars), so 16KB of
# stripped text leaves room for the metadata header and is a hard cutoff
# for pathological templates. Bigger templates would chunk poorly anyway.
_BODY_CHAR_CAP = 16_000

# Tokens that signal "this stream event changed something body-relevant".
# When NONE of these differ between OldImage and NewImage we skip the
# SES round-trip and re-render from cached metadata only. Keeps a flurry
# of `tags` / `category` edits cheap.
_BODY_RELEVANT_FIELDS = ("name", "description", "subject", "ses_template_name")

BUCKET = os.environ["KB_RESOURCES_BUCKET"]
# Optional in non-Lambda contexts (e.g. backfill_kb_resources.py reuses
# this module's render + write helpers but never sends a pulse — it
# triggers ingestion directly).
QUEUE_URL = os.environ.get("KB_INGEST_QUEUE_URL", "")

# Table-name → resource_type. We look these up per-record because the
# stream event source ARN encodes the table name, not the logical type.
_TABLE_NAME_TO_TYPE = {
    os.environ.get("CAMPAIGN_TABLE_NAME", ""): "campaign",
    os.environ.get("SEGMENT_TABLE_NAME", ""): "segment",
    os.environ.get("EMAIL_TEMPLATE_METADATA_TABLE_NAME", ""): "template",
}

_DESERIALIZER = TypeDeserializer()


def _resource_type_from_event_source_arn(arn: str) -> str | None:
    # Stream ARN looks like:
    # arn:aws:dynamodb:us-east-1:123:table/EmailMarketingInfra-StorageCampaignTableXXX/stream/YYY
    # The table name is between "table/" and "/stream/".
    try:
        table_part = arn.split(":table/", 1)[1]
        table_name = table_part.split("/stream/", 1)[0]
    except (IndexError, ValueError):
        return None
    for known_name, rtype in _TABLE_NAME_TO_TYPE.items():
        if known_name and known_name == table_name:
            return rtype
    return None


def _deserialize(image: dict[str, Any] | None) -> dict[str, Any]:
    if not image:
        return {}
    return {k: _DESERIALIZER.deserialize(v) for k, v in image.items()}


def _to_jsonable(obj: Any) -> Any:
    """boto3 deserializer hands back Decimal / set — flatten for JSON."""
    if isinstance(obj, Decimal):
        return int(obj) if obj == obj.to_integral_value() else float(obj)
    if isinstance(obj, set):
        return sorted(obj)
    if isinstance(obj, dict):
        return {k: _to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_to_jsonable(v) for v in obj]
    return obj


def _id_for(row: dict[str, Any], resource_type: str) -> str | None:
    if resource_type == "campaign":
        return row.get("campaign_id")
    if resource_type == "segment":
        return row.get("segment_id")
    if resource_type == "template":
        return row.get("template_id")
    return None


# --- HTML → plain text for KB indexing -----------------------------
# Naive but sufficient for the SES-template corpus. We:
#   1. Drop <script>/<style> blocks entirely (their contents add noise).
#   2. Replace tags with single spaces.
#   3. Decode the handful of HTML entities that actually appear in
#      marketing copy.
#   4. Collapse runs of whitespace.
# We INTENTIONALLY keep `{{var_name}}` markers — they're semantic content
# (a search for "personalization" should hit a template whose only
# "AI-ish" content is `{{recommendation}}`). The Jinja braces survive
# tag-stripping unchanged because they aren't `<...>`.
_SCRIPT_STYLE_RE = re.compile(r"<(script|style)\b[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_ENTITY_RE = re.compile(r"&(nbsp|amp|lt|gt|quot|apos|#39|mdash|ndash|hellip|copy);")
_ENTITIES = {
    "nbsp": " ", "amp": "&", "lt": "<", "gt": ">", "quot": '"',
    "apos": "'", "#39": "'", "mdash": "—", "ndash": "–", "hellip": "…",
    "copy": "©",
}
_WS_RE = re.compile(r"\s+")


def _html_to_text(html: str) -> str:
    if not html:
        return ""
    no_blocks = _SCRIPT_STYLE_RE.sub(" ", html)
    no_tags = _TAG_RE.sub(" ", no_blocks)
    decoded = _ENTITY_RE.sub(lambda m: _ENTITIES.get(m.group(1), " "), no_tags)
    return _WS_RE.sub(" ", decoded).strip()


def _fetch_template_body(ses_template_name: str) -> str:
    """Fetch + strip the SES template body. '' on any failure (non-fatal)."""
    if not ses_template_name:
        return ""
    try:
        resp = ses.get_email_template(TemplateName=ses_template_name)
    except Exception as e:
        # NotFound, throttling, perms — all non-fatal. The doc still
        # gets indexed with metadata-only content.
        logger.warning("SES get_email_template(%s) failed: %s", ses_template_name, e)
        return ""

    content = resp.get("TemplateContent") or {}
    parts: list[str] = []
    text_part = (content.get("Text") or "").strip()
    if text_part:
        parts.append(text_part)
    html_part = content.get("Html") or ""
    if html_part:
        parts.append(_html_to_text(html_part))
    body = "\n".join(p for p in parts if p)
    return body[:_BODY_CHAR_CAP]


def _body_relevant_change(old: dict[str, Any], new: dict[str, Any]) -> bool:
    """Return True iff a body-relevant field differs (or this is an INSERT)."""
    if not old:
        return True  # INSERT — always render with body
    for f in _BODY_RELEVANT_FIELDS:
        if old.get(f) != new.get(f):
            return True
    return False


def _epoch_from_iso(iso_value: Any) -> int:
    """Best-effort created_date → epoch seconds. 0 if unparseable."""
    if not iso_value or not isinstance(iso_value, str):
        return 0
    try:
        from datetime import datetime
        # datetime.fromisoformat handles "...+00:00" but not "...Z" pre-3.11.
        cleaned = iso_value.replace("Z", "+00:00")
        return int(datetime.fromisoformat(cleaned).timestamp())
    except Exception:
        return 0


def _render_doc(
    row: dict[str, Any],
    resource_type: str,
    *,
    with_body: bool = True,
) -> tuple[str, dict[str, Any]]:
    """
    Render a DDB row into the .txt body that gets embedded + the metadata
    dict that drives the .metadata.json sidecar.

    The body is what BM25 + the embedding model see. We dump every
    user-visible field we know about per resource type — over-inclusion
    is cheap, missing-fields means the row is silently unsearchable.

    `with_body=False` skips the SES body fetch for templates. The handler
    sets this when a stream MODIFY event only touched non-body fields
    (tags, category, status), keeping SES read costs flat under bursty
    metadata edits. Backfill always passes True.
    """
    row = _to_jsonable(row)

    if resource_type == "campaign":
        parts = [
            f"Campaign: {row.get('name', '')}",
            f"Description: {row.get('description', '') or ''}",
            f"Status: {row.get('status', '')}",
            f"From: {row.get('from_email', '') or ''}",
            f"Template: {row.get('email_template_name', '') or ''}",
            f"Segment: {row.get('segment_id', '') or ''}",
        ]
        body = "\n".join(p for p in parts if p.strip())
        meta = {
            "status": row.get("status", ""),
            "owner": row.get("from_email", "") or "",
            "created_at_epoch": _epoch_from_iso(row.get("created_date")),
        }
        return body, meta

    if resource_type == "segment":
        # Segments have natural-language descriptions; the Athena SQL
        # itself is too verbose for embedding (and bad for keyword recall).
        parts = [
            f"Segment: {row.get('name', '')}",
            f"Description: {row.get('description', '') or ''}",
            f"Status: {row.get('status', '')}",
            f"Members: {row.get('member_count', 0)}",
        ]
        criteria = row.get("criteria") or row.get("query_description")
        if criteria:
            parts.append(f"Criteria: {criteria}")
        body = "\n".join(p for p in parts if p.strip())
        meta = {
            "status": row.get("status", ""),
            "owner": row.get("created_by", "") or "",
            "created_at_epoch": _epoch_from_iso(row.get("created_date")),
        }
        return body, meta

    if resource_type == "template":
        # Metadata header — same fields the v1 template-only index used.
        tags = row.get("tags") or []
        if isinstance(tags, set):
            tags = sorted(tags)
        parts = [
            f"Template: {row.get('name', '')}",
            f"Description: {row.get('description', '') or ''}",
            f"Subject: {row.get('subject', '') or ''}",
            f"Category: {row.get('category', '') or ''}",
            f"Tags: {', '.join(tags) if tags else ''}",
            f"Status: {row.get('status', '')}",
        ]
        body = "\n".join(p for p in parts if p.strip())
        # Option A: append the SES body (HTML→text) so KB embeds the
        # actual template content, not just metadata. Gated on
        # KB_INDEX_TEMPLATE_BODY for cost flip-back. Skipped when the
        # caller signals no body-relevant change happened.
        if with_body and INDEX_TEMPLATE_BODY:
            stripped = _fetch_template_body(row.get("ses_template_name") or "")
            if stripped:
                body = f"{body}\n\nBody:\n{stripped}"
        meta = {
            "status": row.get("status", ""),
            "owner": row.get("created_by", "") or "",
            "created_at_epoch": _epoch_from_iso(row.get("created_date") or row.get("updated_date")),
        }
        return body, meta

    # Unknown — should never hit, _resource_type_from_event_source_arn
    # would have returned None and the record skipped before we got here.
    return "", {"status": "", "owner": "", "created_at_epoch": 0}


def _write_doc(resource_type: str, resource_id: str, body: str, meta: dict[str, Any]) -> None:
    key_prefix = f"kb-resources/{resource_type}/{resource_id}.txt"
    s3.put_object(Bucket=BUCKET, Key=key_prefix, Body=body.encode("utf-8"),
                  ContentType="text/plain; charset=utf-8")

    # Bedrock KB metadata sidecar — the `metadataAttributes` shape is
    # exact (Bedrock parses by key). `includeForEmbedding=True` on
    # `resource_type` so the per-resource filter is also lexically
    # searchable in BM25.
    #
    # IMPORTANT: Bedrock rejects the WHOLE document if ANY metadata
    # attribute has an empty string value ("invalid metadata attributes"
    # ingestion failure). Build the dict by skipping empty STRING fields
    # rather than emitting "".
    attrs: dict[str, Any] = {
        "resource_type": {
            "value": {"type": "STRING", "stringValue": resource_type},
            "includeForEmbedding": True,
        },
        "resource_id": {
            "value": {"type": "STRING", "stringValue": resource_id},
            "includeForEmbedding": False,
        },
        "created_at": {
            "value": {"type": "NUMBER", "numberValue": int(meta.get("created_at_epoch", 0) or 0)},
            "includeForEmbedding": False,
        },
    }
    status_val = str(meta.get("status", "") or "").strip()
    if status_val:
        attrs["status"] = {
            "value": {"type": "STRING", "stringValue": status_val},
            "includeForEmbedding": False,
        }
    owner_val = str(meta.get("owner", "") or "").strip()
    if owner_val:
        attrs["owner"] = {
            "value": {"type": "STRING", "stringValue": owner_val},
            "includeForEmbedding": False,
        }
    sidecar = {"metadataAttributes": attrs}
    s3.put_object(
        Bucket=BUCKET,
        Key=f"{key_prefix}.metadata.json",
        Body=json.dumps(sidecar).encode("utf-8"),
        ContentType="application/json",
    )


def _delete_doc(resource_type: str, resource_id: str) -> None:
    base = f"kb-resources/{resource_type}/{resource_id}.txt"
    for key in (base, f"{base}.metadata.json"):
        try:
            s3.delete_object(Bucket=BUCKET, Key=key)
        except Exception as e:
            logger.warning("delete_object failed for %s: %s", key, e)


def _enqueue_ingestion_trigger() -> None:
    if not QUEUE_URL:
        return  # Backfill / unit-test path — handler invoked outside Lambda.
    try:
        sqs.send_message(QueueUrl=QUEUE_URL, MessageBody=json.dumps({"trigger": "ingest"}))
    except Exception as e:
        # Non-fatal — next change will re-trigger; KB just won't ingest
        # this batch until something else writes to the queue.
        logger.error("Failed to enqueue ingestion trigger: %s", e)


def lambda_handler(event: dict, _context) -> dict:
    records = event.get("Records", [])
    logger.info("Received %d stream record(s)", len(records))

    touched = 0
    failures: list[dict[str, str]] = []  # for partial-batch reporting

    for record in records:
        try:
            event_source_arn = record.get("eventSourceARN") or ""
            event_name = record.get("eventName")  # INSERT | MODIFY | REMOVE
            ddb = record.get("dynamodb", {}) or {}

            resource_type = _resource_type_from_event_source_arn(event_source_arn)
            if resource_type is None:
                logger.warning("Unknown stream ARN, skipping: %s", event_source_arn)
                continue

            keys = _deserialize(ddb.get("Keys"))
            if event_name == "REMOVE":
                old = _deserialize(ddb.get("OldImage"))
                resource_id = _id_for({**keys, **old}, resource_type)
                if not resource_id:
                    logger.warning("REMOVE record missing id, skipping")
                    continue
                _delete_doc(resource_type, resource_id)
                touched += 1
                continue

            new_image = _deserialize(ddb.get("NewImage"))
            resource_id = _id_for({**keys, **new_image}, resource_type)
            if not resource_id:
                logger.warning("INSERT/MODIFY record missing id, skipping")
                continue

            # Tombstone soft-deleted rows in S3 (status=deleted) so KB
            # stops returning them within the next ingestion cycle. The
            # row stays in DDB; the .txt and sidecar disappear.
            if str(new_image.get("status", "")).lower() == "deleted":
                _delete_doc(resource_type, resource_id)
                touched += 1
                continue

            # For templates, skip the SES body fetch when the MODIFY
            # event didn't touch a body-relevant field (subject, name,
            # description, ses_template_name). Always fetch on INSERT.
            old_image = _deserialize(ddb.get("OldImage"))
            with_body = (
                resource_type != "template"
                or _body_relevant_change(old_image, new_image)
            )
            body, meta = _render_doc(new_image, resource_type, with_body=with_body)
            if not body:
                logger.warning("Empty body for %s/%s, skipping", resource_type, resource_id)
                continue

            _write_doc(resource_type, resource_id, body, meta)
            touched += 1

        except Exception as e:
            seq = (record.get("dynamodb") or {}).get("SequenceNumber") or record.get("eventID")
            logger.exception("Record failed (seq=%s): %s", seq, e)
            if seq:
                failures.append({"itemIdentifier": seq})

    if touched > 0:
        _enqueue_ingestion_trigger()

    # Partial-batch failure reporting — see DynamoEventSource
    # `reportBatchItemFailures: true` in kb-sync-construct.ts.
    return {"batchItemFailures": failures}

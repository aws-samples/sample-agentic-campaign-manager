"""
One-shot backfill: scan campaign + segment + template DDB tables and
emit the same .txt + .metadata.json that the kb-sync stream Lambda
would have written. Then trigger one ingestion job.

Run locally:

    python -m agentcore-source.scripts.backfill_kb_resources \
        --campaign-table ... --segment-table ... --template-table ... \
        --bucket ... --kb-id ... --ds-id ...

Env-var fallback (defaults to what AgentCoreConstruct exports):
    CAMPAIGN_TABLE_NAME / SEGMENT_TABLE_NAME / EMAIL_TEMPLATE_METADATA_TABLE_NAME
    KB_RESOURCES_BUCKET / KNOWLEDGE_BASE_ID / KB_DATA_SOURCE_ID

The script does NOT touch DynamoDB — it only writes to S3 and starts a
Bedrock ingestion job. Safe to re-run; idempotent at the S3-key level.

Template bodies: when KB_INDEX_TEMPLATE_BODY is unset or "true", the
template renderer fetches each row's HTML via ses:GetEmailTemplate and
appends a stripped-text version to the embedded doc. The local AWS
identity running this script needs that permission. The kb-sync Lambda
gets it via the construct.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from typing import Iterable

import boto3

# Reuse the exact rendering logic from the stream handler so backfill
# and live updates produce identical S3 documents. lambda/kb-sync is not
# on PYTHONPATH by default; add it.
HERE = os.path.dirname(os.path.abspath(__file__))
LAMBDA_DIR = os.path.normpath(os.path.join(HERE, "..", "..", "lambda", "kb-sync"))
if LAMBDA_DIR not in sys.path:
    sys.path.insert(0, LAMBDA_DIR)

import handler as kb_sync  # noqa: E402  (import after sys.path tweak)

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
log = logging.getLogger("backfill_kb")


def _scan_table(table) -> Iterable[dict]:
    kwargs = {}
    while True:
        resp = table.scan(**kwargs)
        for item in resp.get("Items", []):
            yield item
        last = resp.get("LastEvaluatedKey")
        if not last:
            break
        kwargs["ExclusiveStartKey"] = last


def _backfill(table_name: str, resource_type: str, bucket: str) -> int:
    if not table_name:
        log.warning("Skipping %s: no table name provided", resource_type)
        return 0

    ddb = boto3.resource("dynamodb")
    table = ddb.Table(table_name)

    # Patch the stream handler's BUCKET so _write_doc targets the right bucket.
    kb_sync.BUCKET = bucket
    kb_sync.s3 = boto3.client("s3")

    written = 0
    for row in _scan_table(table):
        rid = kb_sync._id_for(row, resource_type)
        if not rid:
            log.warning("Row missing id for %s, skipping", resource_type)
            continue
        if str(row.get("status", "")).lower() == "deleted":
            continue
        body, meta = kb_sync._render_doc(row, resource_type)
        if not body:
            continue
        kb_sync._write_doc(resource_type, rid, body, meta)
        written += 1
    log.info("Backfilled %d %s row(s) → s3://%s/kb-resources/%s/",
             written, resource_type, bucket, resource_type)
    return written


def _start_ingestion(kb_id: str, ds_id: str) -> None:
    if not kb_id or not ds_id:
        log.warning("Skipping ingestion: missing KB or DS id")
        return
    bedrock = boto3.client("bedrock-agent")
    resp = bedrock.start_ingestion_job(
        knowledgeBaseId=kb_id,
        dataSourceId=ds_id,
        description="Backfill from backfill_kb_resources.py",
    )
    job_id = (resp.get("ingestionJob") or {}).get("ingestionJobId")
    log.info("Started ingestion job %s — wait ~30-90s for ACTIVE.", job_id)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--campaign-table", default=os.getenv("CAMPAIGN_TABLE_NAME", ""))
    p.add_argument("--segment-table", default=os.getenv("SEGMENT_TABLE_NAME", ""))
    p.add_argument("--template-table", default=os.getenv("EMAIL_TEMPLATE_METADATA_TABLE_NAME", ""))
    p.add_argument("--bucket", default=os.getenv("KB_RESOURCES_BUCKET", ""))
    p.add_argument("--kb-id", default=os.getenv("KNOWLEDGE_BASE_ID", ""))
    p.add_argument("--ds-id", default=os.getenv("KB_DATA_SOURCE_ID", ""))
    p.add_argument("--skip-ingestion", action="store_true",
                   help="Write S3 docs but don't fire StartIngestionJob.")
    p.add_argument("--only", choices=["campaign", "segment", "template"],
                   help="Backfill just one resource type (debug aid).")
    args = p.parse_args()

    if not args.bucket:
        p.error("Missing --bucket / KB_RESOURCES_BUCKET")

    targets = ["campaign", "segment", "template"]
    if args.only:
        targets = [args.only]

    table_for = {
        "campaign": args.campaign_table,
        "segment": args.segment_table,
        "template": args.template_table,
    }

    total = 0
    for rtype in targets:
        total += _backfill(table_for[rtype], rtype, args.bucket)

    log.info("Total docs written: %d", total)
    if not args.skip_ingestion and total > 0:
        _start_ingestion(args.kb_id, args.ds_id)

    return 0


if __name__ == "__main__":
    sys.exit(main())

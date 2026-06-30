"""
KB ingestion debouncer — collapses bursty stream traffic into one
StartIngestionJob per minute.

SQS event source is configured with batchSize=100 + maxBatchingWindow=60s,
so this fires at most once per minute even under heavy CRUD. We don't
care about the message bodies — every message is a "trigger" pulse from
kb-sync. We just need to know *something* changed.

If a job is already running, Bedrock returns ConflictException. We log
and swallow it — the next pulse (within 60s) will re-fire and the new
job will pick up everything written since the running one started.
"""

from __future__ import annotations

import logging
import os

import boto3
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(os.getenv("LOG_LEVEL", "INFO"))

bedrock_agent = boto3.client("bedrock-agent")

KB_ID = os.environ["KNOWLEDGE_BASE_ID"]
DS_ID = os.environ["KB_DATA_SOURCE_ID"]


def lambda_handler(event: dict, _context) -> dict:
    msg_count = len(event.get("Records") or [])
    logger.info("Debouncer fired (%d queued message(s))", msg_count)

    try:
        resp = bedrock_agent.start_ingestion_job(
            knowledgeBaseId=KB_ID,
            dataSourceId=DS_ID,
            description=f"Debounced batch ({msg_count} pulses)",
        )
        job_id = (resp.get("ingestionJob") or {}).get("ingestionJobId")
        logger.info("Started ingestion job %s", job_id)
    except ClientError as e:
        code = e.response.get("Error", {}).get("Code", "")
        if code in {"ConflictException", "ValidationException"}:
            # ConflictException: a job is already running. The next
            # pulse within ~60s will re-fire; the next job picks up
            # everything written since the running one started.
            logger.info("Ingestion job already running (%s) — next pulse re-fires.", code)
        else:
            # Anything else, let SQS retry the batch.
            raise

    return {}

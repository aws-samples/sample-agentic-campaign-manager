"""Per-segment refresh Lambda (step 13.5).

One invocation = one segment. Re-runs the segment's SQL via Athena,
diffs the resulting customer_id set against the GSI on
CustomerSegmentMembershipTable, and applies adds/removes via the
membership-store helpers ported inline (the agentcore skill module
isn't bundled into this Lambda asset).

Invoked two ways:
  - Asynchronously by the scheduler Lambda once per hour
  - Asynchronously by segments_resolver on POST /segments/{id}/refresh
Both paths send the same {"segment_id": "..."} payload.

On Athena failure the segment row gets refresh_error / refresh_error_at
written and the function returns {"status": "error"} — the next
successful refresh clears those fields.
"""

import logging
import os
import time
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Set

import boto3
from botocore.exceptions import ClientError


logger = logging.getLogger()
logger.setLevel(logging.INFO)


SEGMENT_TABLE_NAME = os.environ['SEGMENT_TABLE_NAME']
CUSTOMER_SEGMENT_MEMBERSHIP_TABLE_NAME = os.environ['CUSTOMER_SEGMENT_MEMBERSHIP_TABLE_NAME']
ATHENA_WORKGROUP_NAME = os.environ['ATHENA_WORKGROUP_NAME']
GLUE_DATABASE_NAME = os.environ['GLUE_DATABASE_NAME']
ATHENA_RESULTS_BUCKET_NAME = os.environ['ATHENA_RESULTS_BUCKET_NAME']

# Athena polling — same shape as the existing skill query loops.
ATHENA_MAX_WAIT_SECONDS = 120
ATHENA_POLL_INTERVAL_SECONDS = 3

# Membership table — keep in sync with
# agentcore-source/src/skills/segment_membership_store.py.
SEGMENT_CUSTOMERS_GSI = 'segment-customers-index'
BATCH_WRITE_CHUNK = 25


dynamodb = boto3.resource('dynamodb')
athena = boto3.client('athena')

segments_table = dynamodb.Table(SEGMENT_TABLE_NAME)
membership_table = dynamodb.Table(CUSTOMER_SEGMENT_MEMBERSHIP_TABLE_NAME)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Athena
# ---------------------------------------------------------------------------

class AthenaError(RuntimeError):
    """Surfaced to the segment row as refresh_error so the UI can warn."""


# Mirrors customer_segmentation_skill._validate_sql_query — defense in depth
# for the value persisted on the segment row.
_DANGEROUS_SQL_KEYWORDS = (
    'DROP', 'DELETE', 'UPDATE', 'INSERT', 'ALTER', 'CREATE', 'TRUNCATE',
)


def _assert_select_only(sql_query: str) -> None:
    upper = sql_query.upper()
    if not upper.strip().startswith('SELECT'):
        raise AthenaError("segment sql_query must start with SELECT")
    for kw in _DANGEROUS_SQL_KEYWORDS:
        if kw in upper:
            raise AthenaError("segment sql_query rejected: only SELECT allowed")
    if sql_query.count('(') != sql_query.count(')'):
        raise AthenaError("segment sql_query has mismatched parentheses")


def execute_select_customer_ids(sql_query: str) -> List[str]:
    """Run ``SELECT customer_id FROM (<sql>)`` and stream all rows back.

    No UNLOAD, no S3 round-trip — get_query_results paginates the result
    set in-memory. This is the fast path the plan describes for refresh.
    """
    _assert_select_only(sql_query)
    # Structural composition of validated SELECT-only SQL, not user-controlled text.
    wrapped = f"SELECT customer_id FROM ({sql_query}) AS segment_results"  # nosec B608
    resp = athena.start_query_execution(
        QueryString=wrapped,
        QueryExecutionContext={'Database': GLUE_DATABASE_NAME},
        ResultConfiguration={
            'OutputLocation': f"s3://{ATHENA_RESULTS_BUCKET_NAME}/query-results/",
        },
        WorkGroup=ATHENA_WORKGROUP_NAME,
    )
    qid = resp['QueryExecutionId']

    elapsed = 0
    while elapsed < ATHENA_MAX_WAIT_SECONDS:
        status = athena.get_query_execution(
            QueryExecutionId=qid,
        )['QueryExecution']['Status']
        state = status['State']
        if state == 'SUCCEEDED':
            break
        if state in ('FAILED', 'CANCELLED'):
            reason = status.get('StateChangeReason', state)
            raise AthenaError(f"Athena query {state}: {reason}")
        time.sleep(ATHENA_POLL_INTERVAL_SECONDS)
        elapsed += ATHENA_POLL_INTERVAL_SECONDS
    else:
        raise AthenaError(f"Athena query timeout after {ATHENA_MAX_WAIT_SECONDS}s")

    customer_ids: List[str] = []
    paginator = athena.get_paginator('get_query_results')
    first_page = True
    for page in paginator.paginate(QueryExecutionId=qid):
        rows = page.get('ResultSet', {}).get('Rows') or []
        # First row of the first page is the column-name header — skip it.
        if first_page:
            rows = rows[1:]
            first_page = False
        for row in rows:
            data = row.get('Data') or []
            if not data:
                continue
            cid = data[0].get('VarCharValue')
            if cid:
                customer_ids.append(cid)
    return customer_ids


# ---------------------------------------------------------------------------
# Membership reads + writes (ported from SegmentMembershipStore)
# ---------------------------------------------------------------------------

def query_segment_customer_ids(segment_id: str) -> List[str]:
    ids: List[str] = []
    kwargs: Dict[str, Any] = {
        'IndexName': SEGMENT_CUSTOMERS_GSI,
        'KeyConditionExpression': 'segment_id = :sid',
        'ExpressionAttributeValues': {':sid': segment_id},
        'ProjectionExpression': 'customer_id',
    }
    while True:
        resp = membership_table.query(**kwargs)
        for item in resp.get('Items') or []:
            cid = item.get('customer_id')
            if cid:
                ids.append(cid)
        last = resp.get('LastEvaluatedKey')
        if not last:
            break
        kwargs['ExclusiveStartKey'] = last
    return ids


def apply_diff(
    *,
    segment_id: str,
    segment_name: str,
    adds: Iterable[str],
    removes: Iterable[str],
) -> Dict[str, int]:
    """PUTs for adds, DELETEs for removes, both via batch_writer chunks."""
    add_ids = list({cid for cid in adds if cid})
    remove_ids = list({cid for cid in removes if cid})

    now = _now_iso()
    added = 0
    if add_ids:
        with membership_table.batch_writer() as bw:
            for cid in add_ids:
                bw.put_item(Item={
                    'customer_id': cid,
                    'segment_id': segment_id,
                    'segment_name': segment_name,
                    'added_at': now,
                })
                added += 1

    removed = 0
    if remove_ids:
        with membership_table.batch_writer() as bw:
            for cid in remove_ids:
                bw.delete_item(Key={'customer_id': cid, 'segment_id': segment_id})
                removed += 1

    return {'added': added, 'removed': removed}


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------

def handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    segment_id = event.get('segment_id')
    if not segment_id:
        return {'status': 'error', 'error': 'segment_id required'}

    seg_resp = segments_table.get_item(Key={'segment_id': segment_id})
    segment = seg_resp.get('Item')
    if not segment:
        return {'status': 'error', 'segment_id': segment_id, 'error': 'segment not found'}

    if segment.get('status') == 'deleted':
        return {'status': 'skipped', 'segment_id': segment_id, 'reason': 'deleted'}

    sql_query = segment.get('sql_query')
    if not sql_query:
        return {'status': 'error', 'segment_id': segment_id, 'error': 'no sql_query on segment'}

    segment_name = segment.get('name', '')

    try:
        new_ids: Set[str] = set(execute_select_customer_ids(sql_query))
    except AthenaError as e:
        logger.warning(f"Refresh failed for {segment_id}: {e}")
        try:
            segments_table.update_item(
                Key={'segment_id': segment_id},
                UpdateExpression="SET refresh_error = :e, refresh_error_at = :t",
                ExpressionAttributeValues={':e': str(e), ':t': _now_iso()},
            )
        except ClientError as ddb_err:
            logger.error(f"Failed to record refresh_error: {ddb_err}")
        return {'status': 'error', 'segment_id': segment_id, 'error': str(e)}

    old_ids: Set[str] = set(query_segment_customer_ids(segment_id))
    adds = new_ids - old_ids
    removes = old_ids - new_ids

    if adds or removes:
        apply_diff(
            segment_id=segment_id,
            segment_name=segment_name,
            adds=adds,
            removes=removes,
        )
        # Bump last_membership_change so the EDA staleness check sees
        # the diff. Also clear any prior refresh_error that this run
        # just succeeded past.
        segments_table.update_item(
            Key={'segment_id': segment_id},
            UpdateExpression=(
                "SET last_membership_change = :t, member_count = :c "
                "REMOVE refresh_error, refresh_error_at"
            ),
            ExpressionAttributeValues={
                ':t': _now_iso(),
                ':c': len(new_ids),
            },
        )
    else:
        # No diff — still clear any prior refresh_error so the banner
        # disappears once the SQL runs cleanly again.
        try:
            segments_table.update_item(
                Key={'segment_id': segment_id},
                UpdateExpression="REMOVE refresh_error, refresh_error_at",
                ConditionExpression="attribute_exists(refresh_error)",
            )
        except ClientError as e:
            if e.response.get('Error', {}).get('Code') != 'ConditionalCheckFailedException':
                raise

    added = len(adds)
    removed = len(removes)
    unchanged = len(new_ids & old_ids)
    logger.info(
        "refresh complete: segment_id=%s added=%d removed=%d unchanged=%d",
        segment_id, added, removed, unchanged,
    )
    return {
        'status': 'ok',
        'segment_id': segment_id,
        'added': added,
        'removed': removed,
        'unchanged': unchanged,
    }

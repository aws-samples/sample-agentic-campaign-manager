"""Hourly fan-out Lambda (step 13.5).

Triggered once per hour by an EventBridge rate(1 hour) rule. Scans the
segments table for ready, non-deleted segments and async-invokes the
segment-refresh Lambda once per segment.

Reserved concurrency on segment-refresh caps how many Athena queries
run at once; this Lambda only enqueues, it doesn't wait.
"""

import json
import logging
import os
from typing import Any, Dict, Iterator

import boto3


logger = logging.getLogger()
logger.setLevel(logging.INFO)


SEGMENT_TABLE_NAME = os.environ['SEGMENT_TABLE_NAME']
SEGMENT_REFRESH_FUNCTION_NAME = os.environ['SEGMENT_REFRESH_FUNCTION_NAME']


dynamodb = boto3.resource('dynamodb')
lambda_client = boto3.client('lambda')

segments_table = dynamodb.Table(SEGMENT_TABLE_NAME)


def scan_active_segments() -> Iterator[Dict[str, Any]]:
    """Yield every segment with status='ready' that isn't soft-deleted.

    Scan is fine here: this runs hourly, the table is small, and we need
    the full list anyway.
    """
    kwargs: Dict[str, Any] = {
        'FilterExpression': '#s = :ready',
        'ExpressionAttributeNames': {'#s': 'status'},
        'ExpressionAttributeValues': {':ready': 'ready'},
        'ProjectionExpression': 'segment_id',
    }
    while True:
        resp = segments_table.scan(**kwargs)
        for item in resp.get('Items') or []:
            sid = item.get('segment_id')
            if sid:
                yield item
        last = resp.get('LastEvaluatedKey')
        if not last:
            return
        kwargs['ExclusiveStartKey'] = last


def handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    enqueued = 0
    failed = 0
    for segment in scan_active_segments():
        segment_id = segment['segment_id']
        try:
            lambda_client.invoke(
                FunctionName=SEGMENT_REFRESH_FUNCTION_NAME,
                InvocationType='Event',
                Payload=json.dumps({'segment_id': segment_id}).encode(),
            )
            enqueued += 1
        except Exception as e:
            # One failed invoke shouldn't stop the rest. The next
            # hourly tick retries this segment naturally.
            logger.warning(f"Failed to enqueue refresh for {segment_id}: {e}")
            failed += 1
    logger.info(f"scheduler: enqueued={enqueued} failed={failed}")
    return {'enqueued': enqueued, 'failed': failed}

"""
Customer-Segments API Resolver

Handles GET /customers/{customer_id}/segments — returns every segment
the customer currently belongs to, joined with the segment's metadata
(member_count, status) so the frontend can render the customer-detail
"Segments" section without a second round trip.
"""
import json
import os
from decimal import Decimal
from typing import Any, Dict, List

import boto3

dynamodb = boto3.resource('dynamodb')
membership_table = dynamodb.Table(os.environ['CUSTOMER_SEGMENT_MEMBERSHIP_TABLE_NAME'])
segments_table = dynamodb.Table(os.environ['SEGMENT_TABLE_NAME'])


class DecimalEncoder(json.JSONEncoder):
    def default(self, obj):
        if isinstance(obj, Decimal):
            return int(obj) if obj % 1 == 0 else float(obj)
        return super().default(obj)


def _response(status: int, body: Any) -> Dict[str, Any]:
    return {
        'statusCode': status,
        'headers': {
            'Content-Type': 'application/json',
            'Access-Control-Allow-Origin': '*',
        },
        'body': json.dumps(body, cls=DecimalEncoder),
    }


def lambda_handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    """GET /customers/{id}/segments only — single route per Lambda."""
    print(f"Event: {json.dumps(event)}")

    if event.get('httpMethod') != 'GET':
        return _response(405, {'error': 'Method not allowed'})

    path_params = event.get('pathParameters') or {}
    customer_id = path_params.get('id')
    if not customer_id:
        return _response(400, {'error': 'customer_id path param required'})

    try:
        return get_customer_segments(customer_id)
    except Exception as e:
        print(f"Error: {e}")
        return _response(500, {'error': str(e)})


def get_customer_segments(customer_id: str) -> Dict[str, Any]:
    membership_rows: List[Dict[str, Any]] = []
    last_key = None
    while True:
        kwargs = {
            'KeyConditionExpression': 'customer_id = :cid',
            'ExpressionAttributeValues': {':cid': customer_id},
        }
        if last_key:
            kwargs['ExclusiveStartKey'] = last_key
        resp = membership_table.query(**kwargs)
        membership_rows.extend(resp.get('Items') or [])
        last_key = resp.get('LastEvaluatedKey')
        if not last_key:
            break

    if not membership_rows:
        return _response(200, {'segments': [], 'count': 0})

    segment_ids = sorted({row['segment_id'] for row in membership_rows})
    segment_meta_by_id = _batch_get_segments(segment_ids)

    out: List[Dict[str, Any]] = []
    for row in membership_rows:
        sid = row['segment_id']
        meta = segment_meta_by_id.get(sid) or {}
        # Drop drafts/deleted/failed — only `ready` segments are
        # meaningful on a customer-facing panel. The membership row
        # may lag a few seconds behind a status flip; this is the
        # join's job to filter.
        status = meta.get('status')
        if status and status != 'ready':
            continue
        out.append({
            'segment_id': sid,
            'segment_name': meta.get('name') or row.get('segment_name'),
            'description': meta.get('description'),
            'member_count': meta.get('member_count'),
            'status': status,
            'added_at': row.get('added_at'),
        })

    out.sort(key=lambda s: s.get('added_at') or '', reverse=True)
    return _response(200, {'segments': out, 'count': len(out)})


def _batch_get_segments(segment_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """BatchGetItem in 100-row chunks (DDB hard limit)."""
    out: Dict[str, Dict[str, Any]] = {}
    for i in range(0, len(segment_ids), 100):
        chunk = segment_ids[i:i + 100]
        resp = dynamodb.batch_get_item(
            RequestItems={
                segments_table.name: {
                    'Keys': [{'segment_id': sid} for sid in chunk],
                    'ProjectionExpression': '#sid, #n, description, member_count, #s',
                    'ExpressionAttributeNames': {
                        '#sid': 'segment_id',
                        '#n': 'name',
                        '#s': 'status',
                    },
                }
            }
        )
        for item in resp.get('Responses', {}).get(segments_table.name, []):
            out[item['segment_id']] = item
    return out

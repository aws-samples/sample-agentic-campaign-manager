"""
Segment API Resolver
Handles GET requests for segments from DynamoDB.

Step 11: also handles GET / PUT / DELETE /segments/{id}/eda — the
segment EDA cache. The frontend writes the cache after each EDA turn
(PUT) so the agent doesn't burn output tokens re-emitting breakdown
rows + chart_args at the end of a run; the cached chart values it
already streamed via render_chart are the source of truth. The agent
only sets the prose summary via a separate set_eda_summary tool.
"""
import json
import os
import boto3
from datetime import datetime, timezone
from typing import Any, Dict, Optional
from decimal import Decimal

dynamodb = boto3.resource('dynamodb')
segments_table = dynamodb.Table(os.environ['SEGMENT_TABLE_NAME'])

_eda_cache_table_name = os.environ.get('SEGMENT_EDA_CACHE_TABLE_NAME')
eda_cache_table = (
    dynamodb.Table(_eda_cache_table_name) if _eda_cache_table_name else None
)

# segment_refresh Lambda — wired by ResourcesRestConstruct so manual
# refresh from the SPA hits the same code path as the hourly scheduler.
_segment_refresh_function_name = os.environ.get('SEGMENT_REFRESH_FUNCTION_NAME')
lambda_client = boto3.client('lambda') if _segment_refresh_function_name else None


_CORS_HEADERS = {
    'Content-Type': 'application/json',
    'Access-Control-Allow-Origin': '*',
}


class DecimalEncoder(json.JSONEncoder):
    """Helper to convert Decimal to int/float for JSON serialization"""
    def default(self, obj):
        if isinstance(obj, Decimal):
            return int(obj) if obj % 1 == 0 else float(obj)
        return super(DecimalEncoder, self).default(obj)


def _response(status: int, body: Any) -> Dict[str, Any]:
    return {
        'statusCode': status,
        'headers': _CORS_HEADERS,
        'body': json.dumps(body, cls=DecimalEncoder),
    }


def lambda_handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    """
    Handle segment API requests.
    Routes:
    - GET /segments                  -> list_segments()
    - GET /segments/{id}             -> get_segment(id)
    - GET /segments/{id}/eda         -> get_segment_eda(id)
    - PUT /segments/{id}/eda         -> put_segment_eda(id, body)
    - DELETE /segments/{id}/eda      -> delete_segment_eda(id)
    - POST /segments/{id}/refresh    -> queue_segment_refresh(id)
    """
    http_method = event.get('httpMethod')
    path_params = event.get('pathParameters') or {}
    query_params = event.get('queryStringParameters') or {}
    resource_path = event.get('resource') or event.get('path') or ''
    segment_id = path_params.get('id')
    # Log only routing fields, not the full event (which carries the raw
    # request body, query-string values, and headers).
    print(f"segments_resolver: method={http_method} resource={resource_path} segment_id={segment_id} query_keys={sorted(query_params.keys())}")

    try:
        if resource_path.endswith('/eda'):
            if not segment_id:
                return _response(400, {'error': 'Missing segment id'})
            if http_method == 'GET':
                return get_segment_eda(segment_id)
            if http_method == 'PUT':
                return put_segment_eda(segment_id, event.get('body'))
            if http_method == 'DELETE':
                return delete_segment_eda(segment_id)
            return _response(405, {'error': 'Method not allowed'})

        if resource_path.endswith('/refresh'):
            if not segment_id:
                return _response(400, {'error': 'Missing segment id'})
            if http_method == 'POST':
                return queue_segment_refresh(segment_id)
            return _response(405, {'error': 'Method not allowed'})

        if http_method == 'GET':
            if segment_id:
                return get_segment(segment_id)
            return list_segments(query_params)

        return _response(405, {'error': 'Method not allowed'})
    except Exception as e:
        print(f"Error: {str(e)}")
        return _response(500, {'error': str(e)})


def list_segments(query_params: Dict[str, str]) -> Dict[str, Any]:
    """List segments with optional filtering"""
    limit = int(query_params.get('limit', '50'))
    status = query_params.get('status')

    scan_kwargs = {'Limit': limit}

    if status and status != 'all':
        scan_kwargs['FilterExpression'] = '#status = :status'
        scan_kwargs['ExpressionAttributeNames'] = {'#status': 'status'}
        scan_kwargs['ExpressionAttributeValues'] = {':status': status}

    response = segments_table.scan(**scan_kwargs)

    return _response(200, {
        'segments': response['Items'],
        'count': len(response['Items']),
    })


def get_segment(segment_id: str) -> Dict[str, Any]:
    """Get single segment by ID"""
    response = segments_table.get_item(Key={'segment_id': segment_id})

    if 'Item' not in response:
        return _response(404, {'error': 'Segment not found'})

    return _response(200, response['Item'])


def _get_segment_row(segment_id: str) -> Optional[Dict[str, Any]]:
    resp = segments_table.get_item(Key={'segment_id': segment_id})
    return resp.get('Item')


def get_segment_eda(segment_id: str) -> Dict[str, Any]:
    """Read the cache row for one segment, attaching a server-computed
    `is_stale` flag so the frontend doesn't have to issue a second
    request for the segment row."""
    if eda_cache_table is None:
        return _response(503, {'error': 'EDA cache table not configured'})

    cache_resp = eda_cache_table.get_item(Key={'segment_id': segment_id})
    cached = cache_resp.get('Item')
    if not cached:
        return _response(404, {'error': 'No cached EDA for this segment'})

    segment_row = _get_segment_row(segment_id)
    if not segment_row or segment_row.get('status') == 'deleted':
        return _response(404, {'error': 'Segment not found or deleted'})

    # Staleness: cache stamps last_membership_change_at_eda when it
    # writes; the segment row's last_membership_change is bumped on
    # every replace_membership / apply_diff. Mismatch (or cache row
    # predates the field) means the underlying membership has moved
    # since the EDA was generated.
    live_membership_change = segment_row.get('last_membership_change') or ''
    cached_membership_change = cached.get('last_membership_change_at_eda') or ''
    is_stale = bool(
        not live_membership_change
        or not cached_membership_change
        or cached_membership_change != live_membership_change
    )

    body = dict(cached)
    body['is_stale'] = is_stale
    return _response(200, body)


def delete_segment_eda(segment_id: str) -> Dict[str, Any]:
    """Drop the cache row for one segment."""
    if eda_cache_table is None:
        return _response(503, {'error': 'EDA cache table not configured'})

    eda_cache_table.delete_item(Key={'segment_id': segment_id})
    return _response(200, {'segment_id': segment_id, 'cleared': True})


def queue_segment_refresh(segment_id: str) -> Dict[str, Any]:
    """Async-invoke the segment_refresh Lambda. Same code path as hourly.

    The SPA's "Refresh now" button hits this. Returns 202 immediately —
    the actual refresh runs in the background and the segment row's
    last_membership_change updates when it completes.
    """
    if lambda_client is None or not _segment_refresh_function_name:
        return _response(503, {'error': 'Segment refresh function not configured'})

    # Validate the segment exists before queueing — saves a wasted
    # Lambda invocation and gives the user a clear 404 instead of a
    # silent no-op buried in CloudWatch.
    seg = segments_table.get_item(Key={'segment_id': segment_id}).get('Item')
    if not seg or seg.get('status') == 'deleted':
        return _response(404, {'error': 'Segment not found'})

    try:
        lambda_client.invoke(
            FunctionName=_segment_refresh_function_name,
            InvocationType='Event',
            Payload=json.dumps({'segment_id': segment_id}).encode(),
        )
    except Exception as e:
        return _response(502, {'error': f'Failed to queue refresh: {e}'})

    return _response(202, {'segment_id': segment_id, 'status': 'queued'})


CACHE_SCHEMA_VERSION = 1


def _to_ddb(value: Any) -> Any:
    """Walk a payload converting floats to Decimals.

    Mirrors the cast in agentcore-source/src/skills/segment_eda_cache_store.py
    — DynamoDB rejects native floats, and chart_args + breakdowns
    routinely contain percentages and averages with float values from
    the analytics expert's row reshaping in the browser.
    """
    if isinstance(value, float):
        return Decimal(repr(value))
    if isinstance(value, dict):
        return {k: _to_ddb(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_to_ddb(v) for v in value]
    return value


def put_segment_eda(segment_id: str, raw_body: Optional[str]) -> Dict[str, Any]:
    """Frontend-driven cache write — fired when an EDA turn finishes
    and the chart store has segment_eda entries for this segment.

    Body shape:
        {
            "breakdowns": {dim: [rows]},
            "chart_args": [ChartArgs, ...],
            "last_membership_change_at_eda": "<iso>" (optional —
                staleness key, pairs with segment.last_membership_change),
            "member_count_at_eda": <int> (optional),
            "summary_text": "<prose>" (optional — usually set by the
                agent's set_eda_summary tool instead)
        }

    Overwrite-on-success: every write replaces the whole row except
    that summary_text falls back to the prior row's value when the
    incoming payload omits it. That way the agent's set_eda_summary
    write (which lands a moment earlier on the same DDB row) doesn't
    get clobbered by the frontend's PUT at the end of the turn.
    """
    if eda_cache_table is None:
        return _response(503, {'error': 'EDA cache table not configured'})

    try:
        body = json.loads(raw_body) if raw_body else {}
    except json.JSONDecodeError:
        return _response(400, {'error': 'Invalid JSON body'})
    if not isinstance(body, dict):
        return _response(400, {'error': 'Body must be a JSON object'})

    breakdowns = body.get('breakdowns') or {}
    chart_args = body.get('chart_args') or []
    if not isinstance(breakdowns, dict) or not isinstance(chart_args, list):
        return _response(400, {'error': 'breakdowns must be object, chart_args must be list'})
    if not chart_args:
        return _response(400, {'error': 'chart_args is required'})

    last_membership_change_at_eda = body.get('last_membership_change_at_eda') or ''
    member_count_at_eda = body.get('member_count_at_eda')
    summary_text = body.get('summary_text')

    item: Dict[str, Any] = {
        'segment_id': segment_id,
        'generated_at': datetime.now(timezone.utc).isoformat(),
        'last_membership_change_at_eda': last_membership_change_at_eda,
        'breakdowns': _to_ddb(breakdowns),
        'chart_args': _to_ddb(chart_args),
        'version': CACHE_SCHEMA_VERSION,
    }
    if isinstance(member_count_at_eda, int):
        item['member_count_at_eda'] = member_count_at_eda

    if isinstance(summary_text, str) and summary_text:
        item['summary_text'] = summary_text
    else:
        # Preserve the agent's set_eda_summary write, which lands on
        # the same row a moment before this PUT.
        prior = eda_cache_table.get_item(Key={'segment_id': segment_id}).get('Item') or {}
        prior_summary = prior.get('summary_text')
        if isinstance(prior_summary, str) and prior_summary:
            item['summary_text'] = prior_summary

    eda_cache_table.put_item(Item=item)
    return _response(200, {
        'segment_id': segment_id,
        'cached_at': item['generated_at'],
        'chart_count': len(chart_args),
    })

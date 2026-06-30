"""
Campaign API Resolver
Handles GET requests for campaigns from DynamoDB.

Also handles GET / PUT / DELETE /campaigns/{id}/analytics — the
per-campaign analytics cache. Mirrors the segment EDA cache: the
frontend writes the cache after each campaign analytics turn (PUT) so
the agent doesn't burn output tokens re-emitting chart_args at the end
of a run; the agent only sets the prose summary via a separate
set_campaign_analytics_summary tool.
"""
import json
import os
import boto3
from datetime import datetime, timezone
from typing import Dict, Any, Optional
from decimal import Decimal

dynamodb = boto3.resource('dynamodb')
campaigns_table = dynamodb.Table(os.environ['CAMPAIGN_TABLE_NAME'])

_analytics_cache_table_name = os.environ.get('CAMPAIGN_ANALYTICS_CACHE_TABLE_NAME')
analytics_cache_table = (
    dynamodb.Table(_analytics_cache_table_name) if _analytics_cache_table_name else None
)


_CORS_HEADERS = {
    'Content-Type': 'application/json',
    'Access-Control-Allow-Origin': '*',
}


CACHE_SCHEMA_VERSION = 1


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
    Handle campaign API requests
    Routes:
    - GET /campaigns                    -> list_campaigns()
    - GET /campaigns/{id}               -> get_campaign(id)
    - GET /campaigns/{id}/analytics     -> get_campaign_analytics(id)
    - PUT /campaigns/{id}/analytics     -> put_campaign_analytics(id, body)
    - DELETE /campaigns/{id}/analytics  -> delete_campaign_analytics(id)
    """
    print(f"Event: {json.dumps(event)}")

    http_method = event['httpMethod']
    path_params = event.get('pathParameters') or {}
    query_params = event.get('queryStringParameters') or {}
    resource_path = event.get('resource') or event.get('path') or ''
    campaign_id = path_params.get('id')

    try:
        if resource_path.endswith('/analytics'):
            if not campaign_id:
                return _response(400, {'error': 'Missing campaign id'})
            if http_method == 'GET':
                return get_campaign_analytics(campaign_id)
            if http_method == 'PUT':
                return put_campaign_analytics(campaign_id, event.get('body'))
            if http_method == 'DELETE':
                return delete_campaign_analytics(campaign_id)
            return _response(405, {'error': 'Method not allowed'})

        if http_method == 'GET':
            if campaign_id:
                return get_campaign(campaign_id)
            return list_campaigns(query_params)

        return _response(405, {'error': 'Method not allowed'})
    except Exception as e:
        print(f"Error: {str(e)}")
        return _response(500, {'error': str(e)})


def list_campaigns(query_params: Dict[str, str]) -> Dict[str, Any]:
    """List campaigns with optional filtering"""
    limit = int(query_params.get('limit', '50'))
    status = query_params.get('status')

    scan_kwargs = {'Limit': limit}

    if status and status != 'all':
        scan_kwargs['FilterExpression'] = '#status = :status'
        scan_kwargs['ExpressionAttributeNames'] = {'#status': 'status'}
        scan_kwargs['ExpressionAttributeValues'] = {':status': status}

    response = campaigns_table.scan(**scan_kwargs)

    return _response(200, {
        'campaigns': response['Items'],
        'count': len(response['Items']),
    })


def get_campaign(campaign_id: str) -> Dict[str, Any]:
    """Get single campaign by ID"""
    response = campaigns_table.get_item(Key={'campaign_id': campaign_id})

    if 'Item' not in response:
        return _response(404, {'error': 'Campaign not found'})

    return _response(200, response['Item'])


def _to_ddb(value: Any) -> Any:
    """Walk a payload converting floats to Decimals.

    Mirrors the cast in segments_resolver — DynamoDB rejects native
    floats, and chart_args + breakdowns routinely contain percentages
    and averages with float values from the analytics expert's row
    reshaping in the browser.
    """
    if isinstance(value, float):
        return Decimal(repr(value))
    if isinstance(value, dict):
        return {k: _to_ddb(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_to_ddb(v) for v in value]
    return value


def get_campaign_analytics(campaign_id: str) -> Dict[str, Any]:
    """Read the cache row for one campaign. 404 when no cache yet — the
    frontend uses that to show the "Analyze campaign" CTA."""
    if analytics_cache_table is None:
        return _response(503, {'error': 'Analytics cache table not configured'})

    cache_resp = analytics_cache_table.get_item(Key={'campaign_id': campaign_id})
    cached = cache_resp.get('Item')
    if not cached:
        return _response(404, {'error': 'No cached analytics for this campaign'})

    return _response(200, dict(cached))


def delete_campaign_analytics(campaign_id: str) -> Dict[str, Any]:
    """Drop the cache row for one campaign."""
    if analytics_cache_table is None:
        return _response(503, {'error': 'Analytics cache table not configured'})

    analytics_cache_table.delete_item(Key={'campaign_id': campaign_id})
    return _response(200, {'campaign_id': campaign_id, 'cleared': True})


def put_campaign_analytics(campaign_id: str, raw_body: Optional[str]) -> Dict[str, Any]:
    """Frontend-driven cache write at end-of-turn.

    Body shape:
        {
            "breakdowns": {dim: [rows]},
            "chart_args": [ChartArgs, ...],
            "summary_text": "<prose>" (optional — usually set by the
                agent's set_campaign_analytics_summary tool instead)
        }

    Preserves the agent's prior summary_text on omit, same as
    segments_resolver does for the EDA cache.
    """
    if analytics_cache_table is None:
        return _response(503, {'error': 'Analytics cache table not configured'})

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

    summary_text = body.get('summary_text')

    item: Dict[str, Any] = {
        'campaign_id': campaign_id,
        'generated_at': datetime.now(timezone.utc).isoformat(),
        'breakdowns': _to_ddb(breakdowns),
        'chart_args': _to_ddb(chart_args),
        'version': CACHE_SCHEMA_VERSION,
    }

    if isinstance(summary_text, str) and summary_text:
        item['summary_text'] = summary_text
    else:
        prior = analytics_cache_table.get_item(Key={'campaign_id': campaign_id}).get('Item') or {}
        prior_summary = prior.get('summary_text')
        if isinstance(prior_summary, str) and prior_summary:
            item['summary_text'] = prior_summary

    analytics_cache_table.put_item(Item=item)
    return _response(200, {
        'campaign_id': campaign_id,
        'cached_at': item['generated_at'],
        'chart_count': len(chart_args),
    })

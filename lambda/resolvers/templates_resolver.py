"""
Template API Resolver — step 3 of v2.

Identity comes from `EmailTemplateMetadataTable` (DDB); body comes from
SES v2 (`sesv2.get_email_template`). Path ids are ULIDs (the
`template_id` PK), not SES TemplateNames.
"""

import json
import os
from decimal import Decimal
from typing import Any, Dict, List, Optional

import boto3
from boto3.dynamodb.conditions import Attr
from botocore.exceptions import ClientError


TABLE_NAME = os.environ['EMAIL_TEMPLATE_METADATA_TABLE_NAME']

dynamodb = boto3.resource('dynamodb')
table = dynamodb.Table(TABLE_NAME)
ses_client = boto3.client('sesv2')


CORS_HEADERS = {
    'Content-Type': 'application/json',
    'Access-Control-Allow-Origin': '*',
}


class DecimalEncoder(json.JSONEncoder):
    def default(self, obj):
        if isinstance(obj, Decimal):
            return int(obj) if obj % 1 == 0 else float(obj)
        if isinstance(obj, set):
            return sorted(obj)
        return super().default(obj)


def _response(status: int, body: Any) -> Dict[str, Any]:
    return {
        'statusCode': status,
        'headers': CORS_HEADERS,
        'body': json.dumps(body, cls=DecimalEncoder),
    }


def lambda_handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    """
    Routes:
    - GET /templates              -> list_templates()
    - GET /templates/{id}         -> get_template(id)
    - GET /templates/{id}/preview -> get_template(id)
    """
    http_method = event.get('httpMethod')
    path_params = event.get('pathParameters') or {}
    path = event.get('path', '')
    # Log only routing fields, not the full event.
    print(f"templates_resolver: method={http_method} path={path} path_keys={sorted(path_params.keys())}")

    if http_method != 'GET':
        return _response(405, {'error': 'Method not allowed'})

    try:
        template_id = path_params.get('id')
        if template_id:
            # /templates/{id} and /templates/{id}/preview return the same
            # shape; the iframe-side preview renderer reads `html_content`.
            return get_template(template_id)
        return list_templates()
    except Exception as e:
        print(f"Error: {e}")
        return _response(500, {'error': str(e)})


def list_templates() -> Dict[str, Any]:
    """Scan EmailTemplateMetadataTable for active rows."""
    items: List[Dict[str, Any]] = []
    kwargs: Dict[str, Any] = {
        'FilterExpression': Attr('status').eq('active'),
    }
    while True:
        resp = table.scan(**kwargs)
        items.extend(resp.get('Items') or [])
        last = resp.get('LastEvaluatedKey')
        if not last:
            break
        kwargs['ExclusiveStartKey'] = last

    templates = [_to_list_view(row) for row in items]
    templates.sort(key=lambda t: t.get('updated_at') or '', reverse=True)

    return _response(200, {'templates': templates, 'count': len(templates)})


def get_template(template_id: str) -> Dict[str, Any]:
    """DDB GetItem + SES v2 GetEmailTemplate for the body."""
    resp = table.get_item(Key={'template_id': template_id})
    row = resp.get('Item')
    if row is None or row.get('status') == 'deleted':
        return _response(404, {'error': 'Template not found'})

    ses_template_name = row.get('ses_template_name') or template_id
    body = _fetch_ses_body(ses_template_name)

    return _response(200, {
        'template_id': row['template_id'],
        'name': row.get('name'),
        'description': row.get('description'),
        'category': row.get('category'),
        'tags': sorted(row['tags']) if isinstance(row.get('tags'), set) else row.get('tags'),
        'subject': body.get('Subject', row.get('subject', '')),
        'html_content': body.get('Html', ''),
        'text_content': body.get('Text', ''),
        'sync_status': row.get('sync_status'),
        'created_at': row.get('created_date'),
        'updated_at': row.get('updated_date'),
        'created_date': row.get('created_date'),
        'updated_date': row.get('updated_date'),
    })


def _fetch_ses_body(ses_template_name: str) -> Dict[str, str]:
    try:
        resp = ses_client.get_email_template(TemplateName=ses_template_name)
        return resp.get('TemplateContent') or {}
    except ClientError as e:
        if e.response['Error']['Code'] == 'NotFoundException':
            return {}
        raise


def _to_list_view(row: Dict[str, Any]) -> Dict[str, Any]:
    tags: Optional[List[str]] = None
    raw_tags = row.get('tags')
    if isinstance(raw_tags, set):
        tags = sorted(raw_tags)
    elif isinstance(raw_tags, list):
        tags = raw_tags
    return {
        'template_id': row['template_id'],
        'name': row.get('name'),
        'subject': row.get('subject'),
        'description': row.get('description'),
        'category': row.get('category'),
        'tags': tags,
        'sync_status': row.get('sync_status'),
        'created_at': row.get('created_date'),
        'updated_at': row.get('updated_date'),
        'created_date': row.get('created_date'),
        'updated_date': row.get('updated_date'),
    }

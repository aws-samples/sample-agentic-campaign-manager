"""
SES Identities API Resolver

GET /identities → returns the verified-sender list the campaign form
populates its sender picker from. Returns BOTH explicit verified email
addresses AND verified domains (under which any address is valid).

Frontend uses this to render a dropdown with verified emails plus a
"Custom address @verified-domain.com" entry per domain.
"""

import json
import os
from typing import Any, Dict, List

import boto3

ses_client = boto3.client('ses')

CORS_HEADERS = {
    'Content-Type': 'application/json',
    'Access-Control-Allow-Origin': '*',
}


def lambda_handler(event: Dict[str, Any], _context: Any) -> Dict[str, Any]:
    # Log only the HTTP method, not the full event (which can carry
    # request headers and authorizer claims).
    print(f"identities_resolver: method={event.get('httpMethod')}")
    if event.get('httpMethod') != 'GET':
        return {
            'statusCode': 405,
            'headers': CORS_HEADERS,
            'body': json.dumps({'error': 'Method not allowed'}),
        }
    try:
        return list_identities()
    except Exception as exc:
        print(f"Error listing identities: {exc}")
        return {
            'statusCode': 500,
            'headers': CORS_HEADERS,
            'body': json.dumps({'error': f'Failed to list identities: {exc}'}),
        }


def list_identities() -> Dict[str, Any]:
    """List verified SES identities, split into emails and domains.

    Pulls all identities, filters to those whose VerificationStatus is
    `Success`, and classifies by presence of '@' in the identity name.
    """
    emails: List[str] = []
    domains: List[str] = []

    paginator = ses_client.get_paginator('list_identities')
    all_identities: List[str] = []
    for page in paginator.paginate():
        all_identities.extend(page.get('Identities', []))

    if not all_identities:
        return _ok({'emails': [], 'domains': []})

    # SES caps GetIdentityVerificationAttributes at 100 ids per call; chunk.
    attrs: Dict[str, Dict[str, Any]] = {}
    for i in range(0, len(all_identities), 100):
        chunk = all_identities[i:i + 100]
        resp = ses_client.get_identity_verification_attributes(Identities=chunk)
        attrs.update(resp.get('VerificationAttributes', {}))

    for identity, attr in attrs.items():
        if attr.get('VerificationStatus') != 'Success':
            continue
        if '@' in identity:
            emails.append(identity)
        else:
            domains.append(identity)

    emails.sort()
    domains.sort()
    return _ok({'emails': emails, 'domains': domains})


def _ok(body: Dict[str, Any]) -> Dict[str, Any]:
    return {
        'statusCode': 200,
        'headers': CORS_HEADERS,
        'body': json.dumps(body),
    }

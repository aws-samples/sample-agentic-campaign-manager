"""
Customer API Resolver
Reads customer data from Iceberg (source of truth) via Athena.

Routes:
- GET /customers              -> list_customers(query_params)
- GET /customers/{id}         -> get_customer(id)

Why Athena (not DynamoDB): the customer DynamoDB cache is populated by
the iceberg-to-dynamodb-sync Lambda which runs on S3 events with a
~5-10s lag. After the agent creates/updates a customer the DynamoDB
copy is briefly stale, so reading the list straight from Iceberg
matches what the agent's `find_customers` skill returns and what the
user expects to see post-mutation.

Demo-scale dataset (~MBs); per-page query latency is 1-3s warm.
"""
import json
import os
import time
import boto3
from typing import Any, Dict, List, Optional

athena_client = boto3.client('athena')

GLUE_DATABASE = os.environ['GLUE_DATABASE_NAME']
ATHENA_WORKGROUP = os.environ['ATHENA_WORKGROUP_NAME']
ATHENA_RESULTS_BUCKET = os.environ['ATHENA_RESULTS_BUCKET_NAME']
ATHENA_OUTPUT_LOCATION = f"s3://{ATHENA_RESULTS_BUCKET}/api-query-results/"

CUSTOMERS_TABLE = f'"{GLUE_DATABASE}".customers'

CORS_HEADERS = {
    'Content-Type': 'application/json',
    'Access-Control-Allow-Origin': '*',
}

# Columns the SELECT returns, in stable order. Keep in sync with the
# CREATE TABLE in customer-data/init_iceberg_table.py.
COLUMNS = [
    'customer_id', 'email', 'first_name', 'last_name', 'gender', 'city',
    'age', 'plan', 'last_active_date', 'total_spent', 'registration_date',
    'updated_at',
]

# Allow-list filterable fields so a typo'd query string can't inject SQL.
FILTERABLE_STRING_FIELDS = {'plan', 'city', 'gender'}


def lambda_handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    http_method = event.get('httpMethod')
    path_params = event.get('pathParameters') or {}
    query_params = event.get('queryStringParameters') or {}
    # Log only routing fields, not the full event (which carries the raw
    # query-string values, headers, and request context).
    print(f"customers_resolver: method={http_method} path_keys={sorted(path_params.keys())} query_keys={sorted(query_params.keys())}")

    try:
        if http_method != 'GET':
            return _response(405, {'error': 'Method not allowed'})
        if path_params.get('id'):
            return get_customer(path_params['id'])
        return list_customers(query_params)
    except Exception as e:
        print(f"Error: {e}")
        return _response(500, {'error': str(e)})


def list_customers(query_params: Dict[str, str]) -> Dict[str, Any]:
    """Browse customers ordered by registration_date desc, with pagination."""
    limit = _bounded_int(query_params.get('limit'), default=20, lo=1, hi=100)
    offset = _bounded_int(query_params.get('offset'), default=0, lo=0, hi=10_000)
    search = (query_params.get('search') or '').strip()

    where_parts: List[str] = []
    params: List[str] = []

    for field in FILTERABLE_STRING_FIELDS:
        raw = query_params.get(field)
        if raw:
            where_parts.append(f"{field} = ?")
            params.append(raw)

    if search:
        # Case-insensitive substring search across email + name.
        # LIKE is fine for demo-scale Iceberg; FTS would be the upgrade.
        like_param = f"%{search.lower()}%"
        where_parts.append(
            "(lower(email) LIKE ? OR lower(first_name) LIKE ? OR lower(last_name) LIKE ?)"
        )
        params.extend([like_param, like_param, like_param])

    where_clause = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""

    select_cols = ", ".join(COLUMNS)
    # Athena (Trino) wants OFFSET BEFORE LIMIT, not LIMIT/OFFSET like
    # MySQL/Postgres. The reverse order parses but fails with
    # "mismatched input 'OFFSET'" at execution time.
    # OFFSET/LIMIT inline (already int-bounded by _bounded_int); Athena
    # rejects ? placeholders for these clauses.
    query = f"""
SELECT {select_cols}
FROM {CUSTOMERS_TABLE}
{where_clause}
ORDER BY registration_date DESC, customer_id ASC
OFFSET {offset}
LIMIT {limit}
""".strip()

    rows = _run_athena_query(query, params=params)
    customers = [_row_to_dict(row) for row in rows]

    # Cheap "has more" signal: if we filled the page exactly, assume
    # another page may exist. Saves a COUNT(*) round-trip.
    has_more = len(customers) == limit

    return _response(200, {
        'customers': customers,
        'count': len(customers),
        'limit': limit,
        'offset': offset,
        'has_more': has_more,
    })


def get_customer(id_or_email: str) -> Dict[str, Any]:
    """Get a single customer by customer_id, or by email if the id contains '@'.

    The agent's open_resource(type='customer', id=...) sometimes passes
    an email since that's the user-recognizable identifier (e.g. when
    the user said "show me alice@example.com's profile"). Falling back
    to email lookup keeps the agent's tool call honest without forcing
    it to translate first.
    """
    select_cols = ", ".join(COLUMNS)
    if '@' in id_or_email:
        where_clause = "email = ?"
    else:
        where_clause = "customer_id = ?"
    query = f"""
SELECT {select_cols}
FROM {CUSTOMERS_TABLE}
WHERE {where_clause}
LIMIT 1
""".strip()

    rows = _run_athena_query(query, params=[id_or_email])
    if not rows:
        return _response(404, {'error': 'Customer not found'})
    return _response(200, _row_to_dict(rows[0]))


# ──────── helpers ────────

def _run_athena_query(
    query: str,
    *,
    params: Optional[List[str]] = None,
    max_wait: int = 30,
) -> List[List[Optional[str]]]:
    """Run an Athena query synchronously, return data rows (no header).

    Pass ``params`` alongside ``?`` placeholders in ``query`` to bind via
    Athena's prepared-statement API instead of f-string interpolation.
    """
    print(f"Athena query: {query}")
    start_kwargs: Dict[str, Any] = {
        'QueryString': query,
        'QueryExecutionContext': {'Database': GLUE_DATABASE},
        'ResultConfiguration': {'OutputLocation': ATHENA_OUTPUT_LOCATION},
        'WorkGroup': ATHENA_WORKGROUP,
    }
    if params:
        start_kwargs['ExecutionParameters'] = [str(p) for p in params]
    start = athena_client.start_query_execution(**start_kwargs)
    qid = start['QueryExecutionId']

    elapsed = 0
    while elapsed < max_wait:
        status_resp = athena_client.get_query_execution(QueryExecutionId=qid)
        state = status_resp['QueryExecution']['Status']['State']
        if state == 'SUCCEEDED':
            break
        if state in ('FAILED', 'CANCELLED'):
            reason = status_resp['QueryExecution']['Status'].get(
                'StateChangeReason', 'unknown'
            )
            raise RuntimeError(f"Athena query {state}: {reason}")
        time.sleep(1)
        elapsed += 1
    else:
        raise TimeoutError(f"Athena query timed out after {max_wait}s")

    # Page through results in case the page is larger than 1000 rows.
    rows: List[List[Optional[str]]] = []
    next_token: Optional[str] = None
    saw_header = False
    while True:
        kwargs: Dict[str, Any] = {'QueryExecutionId': qid, 'MaxResults': 1000}
        if next_token:
            kwargs['NextToken'] = next_token
        results = athena_client.get_query_results(**kwargs)
        for row in results['ResultSet']['Rows']:
            cells = [cell.get('VarCharValue') for cell in row.get('Data', [])]
            if not saw_header:
                # First row of the very first page is the header
                saw_header = True
                continue
            rows.append(cells)
        next_token = results.get('NextToken')
        if not next_token:
            break
    return rows


def _row_to_dict(row: List[Optional[str]]) -> Dict[str, Any]:
    """Map a positional Athena row onto COLUMNS, casting numeric fields."""
    out: Dict[str, Any] = {}
    for i, col in enumerate(COLUMNS):
        val = row[i] if i < len(row) else None
        if val is None:
            out[col] = None
            continue
        if col == 'age':
            try:
                out[col] = int(val)
            except (TypeError, ValueError):
                out[col] = None
        elif col == 'total_spent':
            try:
                out[col] = float(val)
            except (TypeError, ValueError):
                out[col] = None
        else:
            out[col] = val
    return out


def _bounded_int(raw: Optional[str], *, default: int, lo: int, hi: int) -> int:
    if raw is None:
        return default
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _response(status: int, body: Dict[str, Any]) -> Dict[str, Any]:
    return {
        'statusCode': status,
        'headers': CORS_HEADERS,
        'body': json.dumps(body),
    }

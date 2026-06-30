"""
Lambda function to create Athena views for campaign analytics.
Executes named queries to create campaign_analytics and campaign_summary views.
"""

import json
import boto3
import urllib3
import os
import time
import logging
from typing import Dict, Any

logger = logging.getLogger()
logger.setLevel(logging.INFO)

# cfnresponse module for Python 3.12 compatibility
SUCCESS = "SUCCESS"
FAILED = "FAILED"

def send(event, context, responseStatus, responseData, physicalResourceId=None, noEcho=False, reason=None):
    """Send response to CloudFormation."""
    responseUrl = event['ResponseURL']
    
    responseBody = {
        'Status' : responseStatus,
        'Reason' : reason or "See the details in CloudWatch Log Stream: {}".format(context.log_stream_name),
        'PhysicalResourceId' : physicalResourceId or context.log_stream_name,
        'StackId' : event['StackId'],
        'RequestId' : event['RequestId'],
        'LogicalResourceId' : event['LogicalResourceId'],
        'NoEcho' : noEcho,
        'Data' : responseData
    }
    
    json_responseBody = json.dumps(responseBody)
    
    headers = {
        'content-type' : '',
        'content-length' : str(len(json_responseBody))
    }
    
    try:
        http = urllib3.PoolManager()
        response = http.request('PUT', responseUrl, headers=headers, body=json_responseBody)
        logger.info("Status code: {}".format(response.status))
    except Exception as e:
        logger.error("send(..) failed executing http.request(..): {}".format(e))

athena_client = boto3.client('athena')

def handler(event: Dict[str, Any], context: Any) -> None:
    """
    CloudFormation custom resource handler to create Athena views.
    
    Args:
        event: CloudFormation custom resource event
        context: Lambda context
    """
    try:
        logger.info(f"Received event: {event['RequestType']}")
        
        request_type = event.get('RequestType')
        
        # Only create views on Create and Update
        if request_type in ['Create', 'Update']:
            # Get environment variables
            database_name = os.environ['DATABASE_NAME']
            output_location = os.environ['OUTPUT_LOCATION']

            # Ordered: campaign_analytics first (campaign_summary +
            # daily_summary read from it), then the leaf views. Each
            # entry is (env-var, label) — env-var holds the named-query
            # id, label is for logs + the response payload.
            view_creation_steps = [
                ('ANALYTICS_VIEW_QUERY_ID', 'campaign_analytics'),
                ('SUMMARY_VIEW_QUERY_ID', 'campaign_summary'),
                ('DAILY_SUMMARY_VIEW_QUERY_ID', 'daily_summary'),
                ('BOUNCE_ANALYSIS_VIEW_QUERY_ID', 'bounce_analysis'),
            ]

            logger.info(f"Creating views in database: {database_name}")

            response_data: Dict[str, Any] = {}
            for env_var, view_label in view_creation_steps:
                query_id = os.environ.get(env_var)
                if not query_id:
                    # Older deploys may not have the new view env vars
                    # set yet; skip gracefully so the custom resource
                    # still succeeds for the views we do have.
                    logger.warning(f"{env_var} not set — skipping {view_label} view")
                    continue
                logger.info(f"Creating {view_label} view...")
                execution_id = execute_named_query(query_id, database_name, output_location)
                logger.info(f"{view_label} view query execution ID: {execution_id}")
                wait_for_query_completion(execution_id)
                logger.info(f"{view_label} view created successfully")
                response_data[f"{view_label}_execution_id"] = execution_id

            # Send success response to CloudFormation
            send(event, context, SUCCESS, response_data)
            
        elif request_type == 'Delete':
            # Views will be deleted when the database is deleted
            logger.info("Delete request - views will be cleaned up with database")
            send(event, context, SUCCESS, {})
        
        else:
            # Unknown request type
            logger.info(f"Unknown request type: {request_type}")
            send(event, context, SUCCESS, {})
            
    except Exception as e:
        logger.error(f"Error: {str(e)}", exc_info=True)
        send(
            event,
            context,
            FAILED,
            {'Error': str(e)}
        )


def execute_named_query(query_id: str, database: str, output_location: str) -> str:
    """
    Execute a named query in Athena.
    
    Args:
        query_id: Named query ID
        database: Database name
        output_location: S3 location for query results
        
    Returns:
        Query execution ID
    """
    # Get the named query
    response = athena_client.get_named_query(NamedQueryId=query_id)
    query_string = response['NamedQuery']['QueryString']
    
    logger.info(f"Executing query: {query_string[:200]}...")
    
    # Execute the query
    response = athena_client.start_query_execution(
        QueryString=query_string,
        QueryExecutionContext={'Database': database},
        ResultConfiguration={'OutputLocation': output_location},
        WorkGroup=os.environ['ATHENA_WORKGROUP']
    )
    
    return response['QueryExecutionId']


def wait_for_query_completion(execution_id: str, max_wait_seconds: int = 60) -> None:
    """
    Wait for an Athena query to complete.
    
    Args:
        execution_id: Query execution ID
        max_wait_seconds: Maximum time to wait
        
    Raises:
        Exception: If query fails or times out
    """
    start_time = time.time()
    
    while True:
        response = athena_client.get_query_execution(QueryExecutionId=execution_id)
        status = response['QueryExecution']['Status']['State']
        
        if status == 'SUCCEEDED':
            return
        elif status in ['FAILED', 'CANCELLED']:
            reason = response['QueryExecution']['Status'].get('StateChangeReason', 'Unknown')
            raise Exception(f"Query {status.lower()}: {reason}")
        
        # Check timeout
        if time.time() - start_time > max_wait_seconds:
            raise Exception(f"Query timed out after {max_wait_seconds} seconds")
        
        time.sleep(2)

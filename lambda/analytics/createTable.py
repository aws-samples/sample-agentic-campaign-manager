"""
Lambda function to create Athena table via Custom Resource.
Triggered during CloudFormation stack deployment to execute a named query.
"""
import boto3
import json
import urllib3
import os
import time
import logging

logger = logging.getLogger()
logger.setLevel(logging.INFO)

# cfnresponse module for Python 3.12 compatibility
SUCCESS = "SUCCESS"
FAILED = "FAILED"

def send(event, context, responseStatus, responseData, physicalResourceId=None, noEcho=False, reason=None):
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

logger = logging.getLogger()
logger.setLevel(logging.INFO)

athena = boto3.client('athena')


def handler(event, context):
    """
    Custom Resource handler to create Athena table from a named query.
    
    Args:
        event: CloudFormation custom resource event
        context: Lambda context object
    """
    try:
        logger.info(f"Received event: {event['RequestType']}")
        
        if event['RequestType'] == 'Create' or event['RequestType'] == 'Update':
            query_id = os.environ['NAMED_QUERY_ID']
            database = os.environ['DATABASE_NAME']
            output_location = os.environ['OUTPUT_LOCATION']
            
            logger.info(f"Creating table in database: {database}")
            
            # Get the named query
            response = athena.get_named_query(NamedQueryId=query_id)
            query_string = response['NamedQuery']['QueryString']
            
            logger.info(f"Executing query: {query_string[:100]}...")
            
            # Execute the query
            execution = athena.start_query_execution(
                QueryString=query_string,
                QueryExecutionContext={'Database': database},
                ResultConfiguration={'OutputLocation': output_location},
                WorkGroup=os.environ['ATHENA_WORKGROUP']
            )
            
            execution_id = execution['QueryExecutionId']
            logger.info(f"Query execution started: {execution_id}")
            
            # Wait for query to complete before returning SUCCESS
            max_wait_seconds = 120
            start_time = time.time()
            
            while True:
                response = athena.get_query_execution(QueryExecutionId=execution_id)
                status = response['QueryExecution']['Status']['State']
                
                if status == 'SUCCEEDED':
                    logger.info(f"Query completed successfully: {execution_id}")
                    break
                elif status in ['FAILED', 'CANCELLED']:
                    reason = response['QueryExecution']['Status'].get('StateChangeReason', 'Unknown')
                    raise Exception(f"Query {status.lower()}: {reason}")
                
                if time.time() - start_time > max_wait_seconds:
                    raise Exception(f"Query timed out after {max_wait_seconds} seconds")
                
                time.sleep(5)
            
            send(
                event,
                context,
                SUCCESS,
                {'QueryExecutionId': execution_id}
            )
        else:
            # Delete operation - nothing to do
            logger.info("Delete operation - no action needed")
            send(event, context, SUCCESS, {})
            
    except Exception as e:
        logger.error(f"Error: {str(e)}", exc_info=True)
        send(
            event,
            context,
            FAILED,
            {'Error': str(e)}
        )

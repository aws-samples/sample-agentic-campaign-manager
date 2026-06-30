"""
Iceberg to DynamoDB Sync Lambda

Triggered by S3 events when Iceberg table metadata changes.
Syncs customer data from Iceberg (source of truth) to DynamoDB (executor cache).

Near real-time processing for agent CRUD operations (typical lag: a few
seconds, bounded by S3 event delivery + Athena query time).

PII / Compliance note: this handler reads customer personal data (email,
names, city, etc.) from Iceberg and writes it to DynamoDB. Both stores are
encrypted at rest, in the same AWS account, and access is gated by IAM. Do
not log row contents — only counts and the customer_id where unavoidable
for debugging. When deploying to production with EU customer data, ensure
GDPR compliance (consent, right to erasure, data portability, retention).
See AWS GDPR center: https://aws.amazon.com/compliance/gdpr-center/
"""

import json
import boto3
import os
from datetime import datetime
from decimal import Decimal

# Initialize clients
athena_client = boto3.client('athena')
dynamodb = boto3.resource('dynamodb')

# Environment variables
CUSTOMER_TABLE_NAME = os.environ['CUSTOMER_TABLE_NAME']
GLUE_DATABASE = os.environ['GLUE_DATABASE_NAME']
ATHENA_WORKGROUP = os.environ['ATHENA_WORKGROUP_NAME']
ATHENA_RESULTS_BUCKET = os.environ['ATHENA_RESULTS_BUCKET_NAME']

customer_table = dynamodb.Table(CUSTOMER_TABLE_NAME)

def lambda_handler(event, context):
    """
    Handle S3 events from Iceberg metadata changes.
    
    Strategy: Query Iceberg for recently updated customers and sync to DynamoDB.
    """
    print(f"Received event: {json.dumps(event)}")
    
    try:
        # S3 event indicates Iceberg table was modified.
        # Query for recently updated customers (last 5 minutes).
        # GLUE_DATABASE comes from a CFN-supplied env var; Athena rejects
        # ? placeholders for identifiers.
        query = f"""
        SELECT
            customer_id, email, first_name, last_name, gender, city, age, plan,
            last_active_date, total_spent, registration_date, updated_at
        FROM "{GLUE_DATABASE}".customers
        WHERE updated_at >= current_timestamp - INTERVAL '5' MINUTE
        """  # nosec B608
        
        # Execute Athena query
        response = athena_client.start_query_execution(
            QueryString=query,
            QueryExecutionContext={'Database': GLUE_DATABASE},
            ResultConfiguration={
                'OutputLocation': f's3://{ATHENA_RESULTS_BUCKET}/sync-results/'
            },
            WorkGroup=ATHENA_WORKGROUP
        )
        
        query_execution_id = response['QueryExecutionId']
        print(f"Started Athena query: {query_execution_id}")
        
        # Wait for query completion
        import time
        max_wait = 60  # 60 seconds
        wait_time = 0
        
        while wait_time < max_wait:
            status_response = athena_client.get_query_execution(
                QueryExecutionId=query_execution_id
            )
            status = status_response['QueryExecution']['Status']['State']
            
            if status == 'SUCCEEDED':
                break
            elif status in ['FAILED', 'CANCELLED']:
                error = status_response['QueryExecution']['Status'].get('StateChangeReason', 'Unknown')
                print(f"Query failed: {error}")
                return {
                    'statusCode': 500,
                    'body': json.dumps({'error': f'Query failed: {error}'})
                }
            
            time.sleep(2)
            wait_time += 2
        
        if wait_time >= max_wait:
            print(f"Query timed out after {max_wait} seconds")
            return {
                'statusCode': 500,
                'body': json.dumps({'error': 'Query timeout'})
            }
        
        # Get query results
        results_response = athena_client.get_query_results(
            QueryExecutionId=query_execution_id,
            MaxResults=1000
        )
        
        # Parse results and sync to DynamoDB
        rows = results_response['ResultSet']['Rows']
        
        if len(rows) <= 1:  # Only header row
            print("No updated customers found")
            return {
                'statusCode': 200,
                'body': json.dumps({'message': 'No updates to sync'})
            }
        
        # Skip header row
        column_names = [col['VarCharValue'] for col in rows[0]['Data']]
        
        synced_count = 0
        failed_count = 0
        
        for row in rows[1:]:
            try:
                # Parse row data
                customer_data = {}
                for i, col_name in enumerate(column_names):
                    if i < len(row['Data']):
                        value = row['Data'][i].get('VarCharValue')
                        customer_data[col_name] = value
                
                # Convert types for DynamoDB
                item = {
                    'customer_id': customer_data['customer_id'],
                    'email': customer_data['email'],
                    'first_name': customer_data['first_name'],
                    'last_name': customer_data['last_name'],
                    'gender': customer_data['gender'],
                    'city': customer_data['city'],
                    'age': int(customer_data['age']),
                    'plan': customer_data['plan'],
                    'last_active_date': customer_data['last_active_date'],
                    'total_spent': Decimal(str(customer_data['total_spent'])),
                    'registration_date': customer_data['registration_date'],
                    'updated_at': customer_data['updated_at']
                }
                
                # Upsert to DynamoDB
                customer_table.put_item(Item=item)
                synced_count += 1
                
            except Exception as e:
                print(f"Failed to sync customer: {e}")
                failed_count += 1
        
        print(f"Sync complete: {synced_count} synced, {failed_count} failed")
        
        return {
            'statusCode': 200,
            'body': json.dumps({
                'message': 'Sync completed',
                'synced_count': synced_count,
                'failed_count': failed_count
            })
        }
        
    except Exception as e:
        print(f"Lambda error: {e}")
        import traceback
        traceback.print_exc()
        
        return {
            'statusCode': 500,
            'body': json.dumps({'error': str(e)})
        }

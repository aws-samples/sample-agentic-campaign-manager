#!/usr/bin/env python3
"""
Customer Data Synchronization Lambda Handler

Handles DynamoDB Streams events to keep S3 data in sync with real-time updates.
This ensures Athena queries for segmentation use current customer data.

Uses only boto3 and PyArrow (available in Lambda runtime) - no pandas/numpy dependencies.
"""

import json
import boto3
import io
from datetime import datetime, date
from typing import Dict, List, Any, Optional
from decimal import Decimal

# Simple logging
import logging
logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

class CustomerSyncHandler:
    """Handles synchronization between DynamoDB and S3 for customer data."""
    
    def __init__(self):
        self.s3_client = boto3.client('s3')
        self.dynamodb = boto3.resource('dynamodb')
        
        # Get configuration from environment
        import os
        self.customer_data_bucket = os.environ.get('CUSTOMER_DATA_BUCKET')
        self.customer_table_name = os.environ.get('CUSTOMER_TABLE_NAME')
        
    def lambda_handler(self, event: Dict[str, Any], context: Any) -> Dict[str, Any]:
        """
        Lambda handler for DynamoDB Streams events.
        
        Processes INSERT, MODIFY, REMOVE events and updates S3 accordingly.
        """
        try:
            logger.info(f"Processing {len(event.get('Records', []))} DynamoDB stream records")
            
            processed_count = 0
            failed_count = 0
            
            # Process each stream record
            for record in event.get('Records', []):
                try:
                    self._process_stream_record(record)
                    processed_count += 1
                except Exception as e:
                    logger.error(f"Failed to process record: {e}")
                    failed_count += 1
            
            # Trigger S3 data refresh if we have significant changes
            if processed_count > 0:
                self._trigger_s3_refresh()
            
            return {
                'statusCode': 200,
                'body': json.dumps({
                    'processed': processed_count,
                    'failed': failed_count,
                    'message': 'Customer data sync completed'
                })
            }
            
        except Exception as e:
            logger.error(f"Stream processing failed: {e}")
            return {
                'statusCode': 500,
                'body': json.dumps({'error': str(e)})
            }
    
    def _process_stream_record(self, record: Dict[str, Any]) -> None:
        """Process individual DynamoDB stream record."""
        event_name = record.get('eventName')
        
        if event_name in ['INSERT', 'MODIFY']:
            # Customer added or updated
            new_image = record.get('dynamodb', {}).get('NewImage', {})
            if new_image:
                customer_data = self._dynamodb_image_to_dict(new_image)
                logger.info(f"Customer {event_name}: {customer_data.get('customer_id')}")
                
        elif event_name == 'REMOVE':
            # Customer deleted
            old_image = record.get('dynamodb', {}).get('OldImage', {})
            if old_image:
                customer_data = self._dynamodb_image_to_dict(old_image)
                logger.info(f"Customer REMOVED: {customer_data.get('customer_id')}")
    
    def _dynamodb_image_to_dict(self, image: Dict[str, Any]) -> Dict[str, Any]:
        """Convert DynamoDB image format to regular dict."""
        result = {}
        for key, value in image.items():
            if 'S' in value:
                result[key] = value['S']
            elif 'N' in value:
                # Handle both int and float
                num_val = value['N']
                if '.' in num_val:
                    result[key] = float(num_val)
                else:
                    result[key] = int(num_val)
            elif 'BOOL' in value:
                result[key] = value['BOOL']
            elif 'NULL' in value:
                result[key] = None
        return result
    
    def _trigger_s3_refresh(self) -> None:
        """
        Trigger S3 data refresh by exporting current DynamoDB data.
        
        Simple approach: full table scan and S3 export on every change.
        """
        try:
            logger.info("Starting S3 data refresh...")
            
            # Get all current customer data from DynamoDB
            table = self.dynamodb.Table(self.customer_table_name)
            
            customers = []
            response = table.scan()
            customers.extend(response['Items'])
            
            # Handle pagination
            while 'LastEvaluatedKey' in response:
                response = table.scan(ExclusiveStartKey=response['LastEvaluatedKey'])
                customers.extend(response['Items'])
            
            if not customers:
                logger.warning("No customers found in DynamoDB")
                return
            
            # Convert to Parquet using PyArrow
            parquet_data = self._create_parquet_from_customers(customers)
            
            # Export to S3 with timestamp (for backup)
            timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
            backup_s3_key = f"customers/backups/customers_{timestamp}.parquet"
            
            self.s3_client.put_object(
                Bucket=self.customer_data_bucket,
                Key=backup_s3_key,
                Body=parquet_data,
                ContentType='application/octet-stream',
                Metadata={
                    'export_timestamp': timestamp,
                    'customer_count': str(len(customers)),
                    'source': 'dynamodb_stream_sync_backup'
                }
            )
            
            # Update the main customers.parquet file (where Athena expects it)
            main_s3_key = f"customers/customers.parquet"
            self.s3_client.put_object(
                Bucket=self.customer_data_bucket,
                Key=main_s3_key,
                Body=parquet_data,
                ContentType='application/octet-stream',
                Metadata={
                    'export_timestamp': timestamp,
                    'customer_count': str(len(customers)),
                    'source': 'dynamodb_stream_sync'
                }
            )
            
            logger.info(f"S3 refresh completed: {len(customers)} customers exported")
            
            # Optional: Refresh Athena table metadata if using partitions
            # self._refresh_athena_table_metadata()
            
        except Exception as e:
            logger.error(f"S3 refresh failed: {e}")
    
    def _refresh_athena_table_metadata(self) -> None:
        """
        Refresh Athena table metadata to pick up new partitions or files.
        Only needed if using partitioned tables.
        """
        try:
            athena_client = boto3.client('athena')
            glue_database = os.environ.get('GLUE_DATABASE_NAME')
            athena_results_bucket = os.environ.get('ATHENA_RESULTS_BUCKET')
            
            if not glue_database or not athena_results_bucket:
                logger.warning("Athena configuration missing, skipping table refresh")
                return
            
            # Run MSCK REPAIR TABLE to refresh partitions (if using partitions)
            repair_query = f"MSCK REPAIR TABLE {glue_database}.customers"
            
            response = athena_client.start_query_execution(
                QueryString=repair_query,
                QueryExecutionContext={'Database': glue_database},
                ResultConfiguration={
                    'OutputLocation': f's3://{athena_results_bucket}/query-results/'
                }
            )
            
            logger.info(f"Athena table refresh started: {response['QueryExecutionId']}")
            
        except Exception as e:
            logger.error(f"Athena table refresh failed: {e}")
    
    def _create_parquet_from_customers(self, customers: List[Dict[str, Any]]) -> bytes:
        """
        Create Parquet data from customer records using PyArrow.
        
        PyArrow is available in Lambda Python runtime.
        """
        try:
            import pyarrow as pa
            import pyarrow.parquet as pq
            
            # Prepare data with proper types for Athena schema
            prepared_data = []
            
            for customer in customers:
                # Convert DynamoDB Decimal to float
                prepared_customer = {}
                for key, value in customer.items():
                    if isinstance(value, Decimal):
                        prepared_customer[key] = float(value)
                    elif key in ['last_active_date', 'registration_date'] and isinstance(value, str):
                        # Convert date strings to date objects
                        try:
                            if value:
                                prepared_customer[key] = datetime.fromisoformat(value.replace('Z', '+00:00')).date()
                            else:
                                prepared_customer[key] = None
                        except:
                            prepared_customer[key] = None
                    else:
                        prepared_customer[key] = value
                
                prepared_data.append(prepared_customer)
            
            # Define schema matching Glue table
            schema = pa.schema([
                ('customer_id', pa.string()),
                ('email', pa.string()),
                ('gender', pa.string()),
                ('city', pa.string()),
                ('age', pa.int32()),
                ('plan', pa.string()),
                ('last_active_date', pa.date32()),
                ('total_spent', pa.float64()),
                ('registration_date', pa.date32())
            ])
            
            # Extract columns in schema order
            columns_data = {}
            for field in schema:
                field_name = field.name
                column_data = []
                
                for customer in prepared_data:
                    value = customer.get(field_name)
                    
                    # Handle type conversions
                    if field_name == 'age' and value is not None:
                        column_data.append(int(value))
                    elif field_name == 'total_spent' and value is not None:
                        column_data.append(float(value))
                    elif field_name in ['last_active_date', 'registration_date']:
                        column_data.append(value)  # Already converted to date above
                    else:
                        column_data.append(value)
                
                columns_data[field_name] = column_data
            
            # Create PyArrow table
            table = pa.table(columns_data, schema=schema)
            
            # Convert to Parquet bytes
            buffer = io.BytesIO()
            pq.write_table(table, buffer, compression='snappy')
            
            return buffer.getvalue()
            
        except ImportError:
            logger.error("PyArrow not available, falling back to JSON export")
            return self._create_json_fallback(customers)
        except Exception as e:
            logger.error(f"Parquet creation failed: {e}, falling back to JSON")
            return self._create_json_fallback(customers)
    
    def _create_json_fallback(self, customers: List[Dict[str, Any]]) -> bytes:
        """
        Fallback to JSON export if Parquet creation fails.
        
        Note: This won't work with Athena, but provides data backup.
        """
        # Convert Decimal objects to float for JSON serialization
        json_customers = []
        for customer in customers:
            json_customer = {}
            for key, value in customer.items():
                if isinstance(value, Decimal):
                    json_customer[key] = float(value)
                else:
                    json_customer[key] = value
            json_customers.append(json_customer)
        
        return json.dumps(json_customers, indent=2, default=str).encode('utf-8')


# Lambda entry point
def lambda_handler(event, context):
    """Lambda entry point for DynamoDB Streams."""
    handler = CustomerSyncHandler()
    return handler.lambda_handler(event, context)
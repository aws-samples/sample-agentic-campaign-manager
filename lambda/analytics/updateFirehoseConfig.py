"""
Lambda function to enable Firehose data format conversion after Glue table creation.

This function is triggered after the Glue table is successfully created to enable
Parquet conversion in the Kinesis Data Firehose delivery stream.
"""

import json
import logging
import os
import boto3
from typing import Dict, Any

# Configure logging
logger = logging.getLogger()
logger.setLevel(logging.INFO)

# Initialize AWS clients
firehose_client = boto3.client('firehose')
glue_client = boto3.client('glue')

def handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    """
    Update Firehose delivery stream to enable data format conversion.
    
    Args:
        event: CloudFormation custom resource event
        context: Lambda context
        
    Returns:
        Response for CloudFormation
    """
    # CloudFormation custom-resource trigger; log only the request type.
    logger.info(f"Received CFN event: RequestType={event.get('RequestType')}")
    
    # Get environment variables
    delivery_stream_name = os.environ['DELIVERY_STREAM_NAME']
    database_name = os.environ['DATABASE_NAME']
    table_name = os.environ['TABLE_NAME']
    firehose_role_arn = os.environ['FIREHOSE_ROLE_ARN']
    target_region = os.environ['TARGET_REGION']
    
    request_type = event.get('RequestType', 'Create')
    
    try:
        if request_type in ['Create', 'Update']:
            # Verify Glue table exists
            logger.info(f"Verifying Glue table exists: {database_name}.{table_name}")
            try:
                glue_client.get_table(
                    DatabaseName=database_name,
                    Name=table_name
                )
                logger.info("Glue table verified successfully")
            except glue_client.exceptions.EntityNotFoundException:
                logger.error(f"Glue table {database_name}.{table_name} not found")
                return send_response(event, context, 'FAILED', 
                                   f"Glue table {database_name}.{table_name} not found")
            
            # Get current delivery stream configuration
            logger.info(f"Getting current Firehose configuration: {delivery_stream_name}")
            response = firehose_client.describe_delivery_stream(
                DeliveryStreamName=delivery_stream_name
            )
            
            delivery_stream = response['DeliveryStreamDescription']
            current_config = delivery_stream['Destinations'][0]['ExtendedS3DestinationDescription']
            
            # Update configuration to enable data format conversion
            logger.info("Updating Firehose configuration to enable data format conversion")
            
            updated_config = {
                'RoleARN': current_config['RoleARN'],
                'BucketARN': current_config['BucketARN'],
                'Prefix': current_config.get('Prefix', 'events/'),
                'ErrorOutputPrefix': current_config.get('ErrorOutputPrefix', 'errors/'),
                'BufferingHints': current_config['BufferingHints'],
                'CompressionFormat': current_config['CompressionFormat'],
                'ProcessingConfiguration': current_config.get('ProcessingConfiguration', {'Enabled': False}),
                'CloudWatchLoggingOptions': current_config.get('CloudWatchLoggingOptions', {'Enabled': False}),
                'S3BackupMode': current_config.get('S3BackupMode', 'Disabled'),
                'DataFormatConversionConfiguration': {
                    'Enabled': True,
                    'SchemaConfiguration': {
                        'DatabaseName': database_name,
                        'TableName': table_name,
                        'Region': target_region,
                        'RoleARN': firehose_role_arn,
                    },
                    'InputFormatConfiguration': {
                        'Deserializer': {
                            'OpenXJsonSerDe': {}
                        }
                    },
                    'OutputFormatConfiguration': {
                        'Serializer': {
                            'ParquetSerDe': {
                                'Compression': 'SNAPPY'
                            }
                        }
                    }
                }
            }
            
            # Include S3 backup configuration if it exists
            if 'S3BackupDescription' in current_config:
                backup_config = current_config['S3BackupDescription']
                updated_config['S3BackupUpdate'] = {
                    'RoleARN': backup_config['RoleARN'],
                    'BucketARN': backup_config['BucketARN'],
                    'Prefix': backup_config.get('Prefix', 'backup/failed-records/'),
                    'BufferingHints': backup_config['BufferingHints'],
                    'CompressionFormat': backup_config['CompressionFormat'],
                    'CloudWatchLoggingOptions': backup_config.get('CloudWatchLoggingOptions', {'Enabled': False})
                }
            
            # Update the delivery stream
            firehose_client.update_destination(
                DeliveryStreamName=delivery_stream_name,
                CurrentDeliveryStreamVersionId=delivery_stream['VersionId'],
                DestinationId=delivery_stream['Destinations'][0]['DestinationId'],
                ExtendedS3DestinationUpdate=updated_config
            )
            
            logger.info("Firehose configuration updated successfully")
            return send_response(event, context, 'SUCCESS', 
                               'Data format conversion enabled successfully')
            
        elif request_type == 'Delete':
            # No cleanup needed for delete
            logger.info("Delete request - no action needed")
            return send_response(event, context, 'SUCCESS', 'Delete completed')
            
    except Exception as e:
        logger.error(f"Error updating Firehose configuration: {str(e)}")
        return send_response(event, context, 'FAILED', str(e))

def send_response(event: Dict[str, Any], context: Any, status: str, reason: str) -> Dict[str, Any]:
    """Send response to CloudFormation."""
    import urllib3
    
    response_body = {
        'Status': status,
        'Reason': reason,
        'PhysicalResourceId': f"firehose-config-updater-{context.log_stream_name}",
        'StackId': event['StackId'],
        'RequestId': event['RequestId'],
        'LogicalResourceId': event['LogicalResourceId'],
    }
    
    logger.info(f"Sending response: {json.dumps(response_body)}")
    
    try:
        http = urllib3.PoolManager()
        response = http.request(
            'PUT',
            event['ResponseURL'],
            body=json.dumps(response_body).encode('utf-8'),
            headers={'Content-Type': 'application/json'}
        )
        logger.info(f"Response sent successfully: {response.status}")
    except Exception as e:
        logger.error(f"Failed to send response: {str(e)}")
    
    return response_body
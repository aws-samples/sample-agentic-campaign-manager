"""
Lambda function to automatically add Athena partitions when new data arrives in S3.
Triggered by S3 events when Firehose writes Parquet files.

Enhanced with comprehensive error handling, retry logic, and monitoring.
"""
import json
import boto3
import logging
import os
import time
from urllib.parse import unquote_plus
from botocore.exceptions import ClientError
from typing import Dict, List, Optional

# Configure logging
logger = logging.getLogger()
logger.setLevel(logging.INFO)

# Initialize AWS clients
athena = boto3.client('athena')
cloudwatch = boto3.client('cloudwatch')

# Configuration
MAX_RETRIES = int(os.environ.get('MAX_PARTITION_RETRIES', '3'))
RETRY_DELAY_SECONDS = int(os.environ.get('RETRY_DELAY_SECONDS', '5'))
QUERY_TIMEOUT_SECONDS = int(os.environ.get('PARTITION_QUERY_TIMEOUT', '300'))  # 5 minutes


def handler(event, context):
    """
    Process S3 events and create Athena partitions for new data with enhanced error handling.
    
    Args:
        event: S3 event notification
        context: Lambda context object
    """
    processed_count = 0
    failed_count = 0
    
    try:
        logger.info(f"Processing {len(event['Records'])} S3 records")
        
        for record in event['Records']:
            try:
                # URL decode the key (S3 sends URL-encoded keys)
                key = unquote_plus(record['s3']['object']['key'])
                bucket_name = record['s3']['bucket']['name']
                
                logger.info(f"Processing S3 object: {key}")
                
                # Validate and process the S3 object
                partition_result = process_s3_object(key, bucket_name)
                
                if partition_result['success']:
                    processed_count += 1
                    logger.info(f"Successfully processed partition for: {key}")
                else:
                    failed_count += 1
                    logger.error(f"Failed to process partition for {key}: {partition_result['error']}")
                    
                    # Send failure metrics to CloudWatch
                    send_partition_failure_metric(key, partition_result['error'])
                    
            except Exception as record_error:
                failed_count += 1
                logger.error(f"Error processing record: {str(record_error)}", exc_info=True)
                send_partition_failure_metric(key if 'key' in locals() else 'unknown', str(record_error))
        
        # Send success metrics to CloudWatch
        send_partition_success_metrics(processed_count, failed_count)
        
        logger.info(f"Partition processing complete - Success: {processed_count}, Failed: {failed_count}")
        
        # Return summary for monitoring
        return {
            'statusCode': 200,
            'body': json.dumps({
                'processed': processed_count,
                'failed': failed_count,
                'total': len(event['Records'])
            })
        }
        
    except Exception as error:
        logger.error(f"Critical error in partition handler: {str(error)}", exc_info=True)
        
        # Send critical failure metric
        send_critical_failure_metric(str(error))
        
        # Don't raise - we want Lambda to succeed even if some partitions fail
        return {
            'statusCode': 500,
            'body': json.dumps({
                'error': str(error),
                'processed': processed_count,
                'failed': failed_count
            })
        }


def process_s3_object(key: str, bucket_name: str) -> Dict[str, any]:
    """
    Process a single S3 object and create the corresponding Athena partition.
    Supports both legacy format (events/YYYY/MM/DD/HH/) and new Hive format (events/year=YYYY/month=MM/day=DD/hour=HH/).
    
    Args:
        key: S3 object key
        bucket_name: S3 bucket name
        
    Returns:
        Dictionary with success status and error details if applicable
    """
    try:
        # Key format: events/year=YYYY/month=MM/day=DD/hour=HH/file.parquet (new)
        # OR: events/YYYY/MM/DD/HH/file.parquet (legacy)
        if not key.startswith('events/') or not key.endswith('.parquet'):
            logger.info(f"Skipping non-parquet file: {key}")
            return {'success': True, 'reason': 'skipped_non_parquet'}
        
        parts = key.split('/')
        
        # Validate minimum structure
        if len(parts) < 6:
            logger.warning(f"Skipping file with incorrect structure: {key}")
            return {'success': True, 'reason': 'skipped_invalid_structure'}
        
        # Parse partition values with enhanced validation (supports both formats)
        partition_info = parse_partition_info(parts, key)
        if not partition_info['success']:
            return partition_info
        
        # Create partition with retry logic
        partition_result = create_partition_with_retry(
            partition_info['partition_timestamp'],
            partition_info['partition_location'],
            key
        )
        
        return partition_result
        
    except Exception as e:
        logger.error(f"Error processing S3 object {key}: {str(e)}", exc_info=True)
        return {
            'success': False,
            'error': f"Processing error: {str(e)}",
            'error_type': 'PROCESSING_ERROR'
        }


def parse_partition_info(parts: List[str], key: str) -> Dict[str, any]:
    """
    Parse partition information from S3 key parts with enhanced validation.
    Supports both Hive-style partitions (year=YYYY) and legacy format (YYYY).
    
    Args:
        parts: Split S3 key parts
        key: Original S3 key for error reporting
        
    Returns:
        Dictionary with partition information or error details
    """
    try:
        # Detect format: Hive-style (year=YYYY) vs legacy (YYYY)
        year_part = parts[1]
        month_part = parts[2]
        day_part = parts[3]
        hour_part = parts[4]
        
        if '=' in year_part:
            # New Hive-style format: events/year=YYYY/month=MM/day=DD/hour=HH/file.parquet
            logger.info(f"Processing Hive-style partition format: {key}")
            
            # Validate format: key=value
            if not all('=' in part for part in [year_part, month_part, day_part, hour_part]):
                return {
                    'success': False,
                    'error': f"Invalid Hive partition format in key: {key}",
                    'error_type': 'INVALID_FORMAT'
                }
            
            try:
                year = year_part.split('=')[1]
                month = month_part.split('=')[1]
                day = day_part.split('=')[1]
                hour = hour_part.split('=')[1]
            except (IndexError, ValueError) as e:
                return {
                    'success': False,
                    'error': f"Could not parse Hive partition values from key {key}: {e}",
                    'error_type': 'PARSE_ERROR'
                }
            
            # Construct partition location using Hive format
            s3_bucket = f's3://{os.environ.get("S3_BUCKET_NAME", "unknown-bucket")}'
            partition_location = f"{s3_bucket}/events/{year_part}/{month_part}/{day_part}/{hour_part}/"
            
        else:
            # Legacy format: events/YYYY/MM/DD/HH/file.parquet
            logger.info(f"Processing legacy partition format: {key}")
            
            try:
                year = year_part
                month = month_part
                day = day_part
                hour = hour_part
            except (IndexError, ValueError) as e:
                return {
                    'success': False,
                    'error': f"Could not parse legacy partition values from key {key}: {e}",
                    'error_type': 'PARSE_ERROR'
                }
            
            # Construct partition location using legacy format
            s3_bucket = f's3://{os.environ.get("S3_BUCKET_NAME", "unknown-bucket")}'
            partition_location = f"{s3_bucket}/events/{year}/{month}/{day}/{hour}/"
        
        # Validate date/time values
        validation_result = validate_partition_values(year, month, day, hour)
        if not validation_result['valid']:
            return {
                'success': False,
                'error': validation_result['error'],
                'error_type': 'VALIDATION_ERROR'
            }
        
        # Construct partition timestamp (same for both formats)
        partition_timestamp = f"{year}-{month.zfill(2)}-{day.zfill(2)} {hour.zfill(2)}:00:00"
        
        return {
            'success': True,
            'partition_timestamp': partition_timestamp,
            'partition_location': partition_location,
            'year': year,
            'month': month,
            'day': day,
            'hour': hour,
            'format': 'hive' if '=' in year_part else 'legacy'
        }
        
    except Exception as e:
        return {
            'success': False,
            'error': f"Partition parsing error: {str(e)}",
            'error_type': 'PARSING_ERROR'
        }


def validate_partition_values(year: str, month: str, day: str, hour: str) -> Dict[str, any]:
    """
    Validate partition date/time values.
    
    Args:
        year, month, day, hour: Partition values to validate
        
    Returns:
        Dictionary with validation result
    """
    try:
        # Validate year (reasonable range)
        year_int = int(year)
        if year_int < 2020 or year_int > 2030:
            return {
                'valid': False,
                'error': f"Invalid year: {year} (must be between 2020-2030)"
            }
        
        # Validate month
        month_int = int(month)
        if month_int < 1 or month_int > 12:
            return {
                'valid': False,
                'error': f"Invalid month: {month} (must be 1-12)"
            }
        
        # Validate day
        day_int = int(day)
        if day_int < 1 or day_int > 31:
            return {
                'valid': False,
                'error': f"Invalid day: {day} (must be 1-31)"
            }
        
        # Validate hour
        hour_int = int(hour)
        if hour_int < 0 or hour_int > 23:
            return {
                'valid': False,
                'error': f"Invalid hour: {hour} (must be 0-23)"
            }
        
        return {'valid': True}
        
    except ValueError as e:
        return {
            'valid': False,
            'error': f"Non-numeric partition value: {str(e)}"
        }


def create_partition_with_retry(partition_timestamp: str, partition_location: str, key: str) -> Dict[str, any]:
    """
    Create Athena partition with retry logic and enhanced error handling.
    Uses the new partition column format (year, month, day, hour) instead of ingest_timestamp.
    
    Args:
        partition_timestamp: Partition timestamp value (used to extract year/month/day/hour)
        partition_location: S3 location for the partition
        key: Original S3 key for error reporting
        
    Returns:
        Dictionary with operation result
    """
    # Extract partition values from timestamp
    try:
        from datetime import datetime
        dt = datetime.strptime(partition_timestamp, "%Y-%m-%d %H:%M:%S")
        year = str(dt.year)
        month = f"{dt.month:02d}"
        day = f"{dt.day:02d}"
        hour = f"{dt.hour:02d}"
    except ValueError as e:
        return {
            'success': False,
            'error': f"Invalid timestamp format {partition_timestamp}: {e}",
            'error_type': 'TIMESTAMP_ERROR'
        }
    
    query = f"""
    ALTER TABLE {os.environ['TABLE_NAME']} 
    ADD IF NOT EXISTS PARTITION (year='{year}', month='{month}', day='{day}', hour='{hour}') 
    LOCATION '{partition_location}'
    """
    
    for attempt in range(MAX_RETRIES + 1):
        try:
            logger.info(f"Creating partition (attempt {attempt + 1}/{MAX_RETRIES + 1}): {year}-{month}-{day} {hour}:00")
            logger.info(f"Location: {partition_location}")
            
            # Start query execution
            response = athena.start_query_execution(
                QueryString=query,
                QueryExecutionContext={'Database': os.environ['DATABASE_NAME']},
                ResultConfiguration={'OutputLocation': os.environ['OUTPUT_LOCATION']},
                WorkGroup=os.environ.get('ATHENA_WORKGROUP', 'primary')
            )
            
            query_execution_id = response['QueryExecutionId']
            logger.info(f"Partition query started: {query_execution_id}")
            
            # Wait for query completion with timeout
            query_result = wait_for_query_completion(query_execution_id, f"{year}-{month}-{day} {hour}:00")
            
            if query_result['success']:
                logger.info(f"Successfully created partition: {year}-{month}-{day} {hour}:00")
                return {
                    'success': True,
                    'query_execution_id': query_execution_id,
                    'partition_timestamp': partition_timestamp,
                    'partition_values': {'year': year, 'month': month, 'day': day, 'hour': hour}
                }
            else:
                # Check if this is a retryable error
                if query_result.get('retryable', False) and attempt < MAX_RETRIES:
                    logger.warning(f"Retryable error on attempt {attempt + 1}: {query_result['error']}")
                    time.sleep(RETRY_DELAY_SECONDS * (attempt + 1))  # Exponential backoff
                    continue
                else:
                    # Non-retryable error or max retries exceeded
                    logger.error(f"Partition creation failed after {attempt + 1} attempts: {query_result['error']}")
                    return {
                        'success': False,
                        'error': query_result['error'],
                        'error_type': query_result.get('error_type', 'QUERY_ERROR'),
                        'attempts': attempt + 1,
                        'query_execution_id': query_execution_id
                    }
                    
        except ClientError as e:
            error_code = e.response['Error']['Code']
            error_message = e.response['Error']['Message']
            
            logger.error(f"AWS error on attempt {attempt + 1} [{error_code}]: {error_message}")
            
            # Determine if error is retryable
            retryable_errors = [
                'ThrottlingException',
                'InternalServerException',
                'ServiceUnavailableException',
                'TooManyRequestsException'
            ]
            
            if error_code in retryable_errors and attempt < MAX_RETRIES:
                logger.warning(f"Retrying after AWS error: {error_code}")
                time.sleep(RETRY_DELAY_SECONDS * (attempt + 1))
                continue
            else:
                return {
                    'success': False,
                    'error': f"AWS error [{error_code}]: {error_message}",
                    'error_type': 'AWS_ERROR',
                    'error_code': error_code,
                    'attempts': attempt + 1
                }
                
        except Exception as e:
            logger.error(f"Unexpected error on attempt {attempt + 1}: {str(e)}", exc_info=True)
            
            if attempt < MAX_RETRIES:
                logger.warning(f"Retrying after unexpected error: {str(e)}")
                time.sleep(RETRY_DELAY_SECONDS * (attempt + 1))
                continue
            else:
                return {
                    'success': False,
                    'error': f"Unexpected error: {str(e)}",
                    'error_type': 'UNEXPECTED_ERROR',
                    'attempts': attempt + 1
                }
    
    # Should not reach here, but just in case
    return {
        'success': False,
        'error': "Max retries exceeded",
        'error_type': 'MAX_RETRIES_EXCEEDED',
        'attempts': MAX_RETRIES + 1
    }


def wait_for_query_completion(query_execution_id: str, partition_timestamp: str) -> Dict[str, any]:
    """
    Wait for Athena query completion with timeout handling.
    
    Args:
        query_execution_id: Athena query execution ID
        partition_timestamp: Partition timestamp for logging
        
    Returns:
        Dictionary with query result
    """
    start_time = time.time()
    check_interval = 2  # Start with 2 seconds
    max_interval = 10   # Max 10 seconds between checks
    
    while True:
        try:
            response = athena.get_query_execution(QueryExecutionId=query_execution_id)
            query_execution = response['QueryExecution']
            status = query_execution['Status']['State']
            
            if status == 'SUCCEEDED':
                execution_time = time.time() - start_time
                logger.info(f"Partition query succeeded in {execution_time:.1f}s: {partition_timestamp}")
                return {'success': True}
                
            elif status in ['FAILED', 'CANCELLED']:
                error_reason = query_execution['Status'].get('StateChangeReason', 'Unknown error')
                athena_error = query_execution['Status'].get('AthenaError', {})
                
                # Determine if error is retryable
                retryable_keywords = [
                    'throttling', 'timeout', 'internal error', 'service unavailable',
                    'too many requests', 'capacity exceeded'
                ]
                
                retryable = any(keyword in error_reason.lower() for keyword in retryable_keywords)
                
                return {
                    'success': False,
                    'error': f"Query {status.lower()}: {error_reason}",
                    'error_type': 'ATHENA_QUERY_ERROR',
                    'retryable': retryable,
                    'athena_error': athena_error
                }
            
            # Check timeout
            elapsed_time = time.time() - start_time
            if elapsed_time > QUERY_TIMEOUT_SECONDS:
                logger.warning(f"Query timeout after {elapsed_time:.1f}s, cancelling: {query_execution_id}")
                
                try:
                    athena.stop_query_execution(QueryExecutionId=query_execution_id)
                except Exception as cancel_error:
                    logger.error(f"Failed to cancel timed out query: {cancel_error}")
                
                return {
                    'success': False,
                    'error': f"Query timed out after {QUERY_TIMEOUT_SECONDS} seconds",
                    'error_type': 'TIMEOUT_ERROR',
                    'retryable': True  # Timeouts are generally retryable
                }
            
            # Progressive backoff
            time.sleep(check_interval)
            check_interval = min(check_interval * 1.2, max_interval)
            
        except Exception as e:
            logger.error(f"Error checking query status: {str(e)}")
            return {
                'success': False,
                'error': f"Status check error: {str(e)}",
                'error_type': 'STATUS_CHECK_ERROR',
                'retryable': True
            }


def send_partition_success_metrics(processed_count: int, failed_count: int) -> None:
    """Send success metrics to CloudWatch."""
    try:
        cloudwatch.put_metric_data(
            Namespace='SES/Analytics/PartitionManager',
            MetricData=[
                {
                    'MetricName': 'PartitionsProcessed',
                    'Value': processed_count,
                    'Unit': 'Count'
                },
                {
                    'MetricName': 'PartitionsFailed',
                    'Value': failed_count,
                    'Unit': 'Count'
                },
                {
                    'MetricName': 'PartitionSuccessRate',
                    'Value': (processed_count / max(processed_count + failed_count, 1)) * 100,
                    'Unit': 'Percent'
                }
            ]
        )
        logger.info(f"Sent success metrics - Processed: {processed_count}, Failed: {failed_count}")
    except Exception as e:
        logger.error(f"Failed to send success metrics: {str(e)}")


def send_partition_failure_metric(key: str, error: str) -> None:
    """Send failure metric to CloudWatch."""
    try:
        cloudwatch.put_metric_data(
            Namespace='SES/Analytics/PartitionManager',
            MetricData=[
                {
                    'MetricName': 'PartitionFailures',
                    'Value': 1,
                    'Unit': 'Count',
                    'Dimensions': [
                        {
                            'Name': 'ErrorType',
                            'Value': error[:50]  # Truncate for dimension limits
                        }
                    ]
                }
            ]
        )
    except Exception as e:
        logger.error(f"Failed to send failure metric: {str(e)}")


def send_critical_failure_metric(error: str) -> None:
    """Send critical failure metric to CloudWatch."""
    try:
        cloudwatch.put_metric_data(
            Namespace='SES/Analytics/PartitionManager',
            MetricData=[
                {
                    'MetricName': 'CriticalFailures',
                    'Value': 1,
                    'Unit': 'Count',
                    'Dimensions': [
                        {
                            'Name': 'ErrorType',
                            'Value': 'CRITICAL_HANDLER_ERROR'
                        }
                    ]
                }
            ]
        )
    except Exception as e:
        logger.error(f"Failed to send critical failure metric: {str(e)}")

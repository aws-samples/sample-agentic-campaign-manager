#!/usr/bin/env python3
"""
Initialize Iceberg Table via Athena

Creates the Iceberg customers table using Athena (required for proper Iceberg initialization).
Must be run before loading demo data.

Usage:
    python customer-data/init_iceberg_table.py
"""

import boto3
import time
import sys

def get_stack_outputs():
    """Get stack outputs from CloudFormation."""
    try:
        cf_client = boto3.client('cloudformation')
        response = cf_client.describe_stacks(StackName='EmailMarketingInfra')
        
        outputs = {}
        for output in response['Stacks'][0]['Outputs']:
            outputs[output['OutputKey']] = output['OutputValue']
        
        return outputs
    except Exception as e:
        print(f"❌ Failed to get stack outputs: {e}")
        sys.exit(1)

def wait_for_query(athena_client, query_execution_id, timeout=60):
    """Wait for Athena query to complete."""
    start_time = time.time()
    
    while time.time() - start_time < timeout:
        response = athena_client.get_query_execution(QueryExecutionId=query_execution_id)
        status = response['QueryExecution']['Status']['State']
        
        if status == 'SUCCEEDED':
            return True, None
        elif status in ['FAILED', 'CANCELLED']:
            reason = response['QueryExecution']['Status'].get('StateChangeReason', 'Unknown')
            return False, reason
        
        time.sleep(2)
    
    return False, "Timeout"

def main():
    print("🚀 Initializing Iceberg table via Athena...")
    
    # Get stack outputs
    outputs = get_stack_outputs()
    database_name = outputs.get('GlueDatabaseName', 'customer_analytics_dev')
    workgroup = outputs.get('AthenaWorkgroupName', 'customer-segmentation-dev')
    customer_data_bucket = outputs.get('CustomerDataBucketName')
    
    if not customer_data_bucket:
        print("❌ Could not find CustomerDataBucketName in stack outputs")
        sys.exit(1)
    
    print(f"📋 Using:")
    print(f"  Database: {database_name}")
    print(f"  Workgroup: {workgroup}")
    print(f"  Bucket: {customer_data_bucket}")
    
    athena_client = boto3.client('athena')
    
    # Drop table if exists
    print("\n🗑️  Dropping existing table (if any)...")
    drop_query = f'DROP TABLE IF EXISTS `{database_name}`.customers'
    
    response = athena_client.start_query_execution(
        QueryString=drop_query,
        WorkGroup=workgroup
    )
    
    success, error = wait_for_query(athena_client, response['QueryExecutionId'])
    if success:
        print("✅ Old table dropped")
    else:
        print(f"⚠️  Drop failed (may not exist): {error}")
    
    # Create Iceberg table using proper Athena syntax
    print("\n📊 Creating Iceberg table with Athena...")
    
    create_query = f"""
    CREATE TABLE `{database_name}`.customers (
        customer_id string,
        email string,
        first_name string,
        last_name string,
        gender string,
        city string,
        age int,
        plan string,
        last_active_date date,
        total_spent decimal(10,2),
        registration_date date,
        updated_at timestamp
    )
    LOCATION 's3://{customer_data_bucket}/iceberg/customers/'
    TBLPROPERTIES (
        'table_type' = 'ICEBERG',
        'format' = 'parquet',
        'write_compression' = 'snappy'
    )
    """
    
    response = athena_client.start_query_execution(
        QueryString=create_query,
        WorkGroup=workgroup
    )
    
    success, error = wait_for_query(athena_client, response['QueryExecutionId'])
    
    if success:
        print("✅ Iceberg table created successfully!")
        print(f"\n📍 Table location: s3://{customer_data_bucket}/iceberg/customers/")
        print("\n✨ Ready to load demo data with: python customer-data/load_demo_data_iceberg.py")
        return 0
    else:
        print(f"❌ Failed to create table: {error}")
        return 1

if __name__ == '__main__':
    sys.exit(main())

#!/usr/bin/env python3
"""
Load Demo Data into Iceberg Table

Initializes the Iceberg customers table with demo data during CDK deployment.
This replaces the old Parquet-based approach with Iceberg for full CRUD support.

Usage:
    python customer-data/load_demo_data_iceberg.py
"""

import boto3
import pandas as pd
import sys
import os
import time
from datetime import datetime
from decimal import Decimal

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
        return None

def wait_for_query_completion(athena_client, query_execution_id, timeout=300):
    """Wait for Athena query to complete."""
    start_time = time.time()
    
    while time.time() - start_time < timeout:
        response = athena_client.get_query_execution(QueryExecutionId=query_execution_id)
        status = response['QueryExecution']['Status']['State']
        
        if status == 'SUCCEEDED':
            return True, None
        elif status in ['FAILED', 'CANCELLED']:
            reason = response['QueryExecution']['Status'].get('StateChangeReason', 'Unknown error')
            return False, reason
        
        time.sleep(2)
    
    return False, f"Query timed out after {timeout} seconds"

def load_demo_data_to_iceberg(csv_file, database_name, athena_workgroup, athena_results_bucket):
    """Load demo data from CSV into Iceberg table using Athena INSERT."""
    try:
        print(f"📊 Loading demo data from {csv_file}")
        
        # Initialize Athena client early for idempotency cleanup
        athena_client = boto3.client('athena')
        
        # DELETE FROM existing rows to ensure idempotency — safe to run multiple times
        print("🧹 Clearing existing Iceberg rows (DELETE FROM) for idempotent reload...")
        delete_query = f'DELETE FROM "{database_name}".customers'
        try:
            response = athena_client.start_query_execution(
                QueryString=delete_query,
                QueryExecutionContext={'Database': database_name},
                ResultConfiguration={
                    'OutputLocation': f's3://{athena_results_bucket}/query-results/'
                },
                WorkGroup=athena_workgroup,
            )
            success, error = wait_for_query_completion(athena_client, response['QueryExecutionId'])
            if success:
                print("✅ Existing rows cleared successfully")
            else:
                # Table might be empty or not exist yet — not fatal
                print(f"⚠️  DELETE FROM returned: {error} (continuing — table may be empty)")
        except Exception as e:
            # If the table doesn't exist yet, DELETE FROM will fail — that's fine
            print(f"⚠️  Could not clear table (may not exist yet): {e}")
        
        # Read CSV
        df = pd.read_csv(csv_file)
        print(f"✅ Loaded {len(df)} customers from CSV")
        
        # Clean data for Athena compatibility
        df['last_active_date'] = pd.to_datetime(df['last_active_date']).dt.date
        df['registration_date'] = pd.to_datetime(df['registration_date']).dt.date
        df['age'] = df['age'].astype('int32')
        df['total_spent'] = df['total_spent'].astype('float64')
        
        # Add updated_at timestamp in SQL format (YYYY-MM-DD HH:MM:SS)
        df['updated_at'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        
        print(f"✅ Data cleaned and prepared")
        
        # Batch insert using literal VALUES — Athena's ExecutionParameters
        # doesn't reliably handle CAST(? AS DATE) for Iceberg tables, so we
        # construct the SQL with properly escaped literals instead.
        batch_size = 25
        total_batches = (len(df) + batch_size - 1) // batch_size

        print(f"📤 Inserting data in {total_batches} batches...")

        for i in range(0, len(df), batch_size):
            batch = df.iloc[i:i+batch_size]

            rows_sql = []
            for _, row in batch.iterrows():
                # Escape single quotes in string values
                def esc(val):
                    return str(val).replace("'", "''")

                row_sql = (
                    f"('{esc(row['customer_id'])}', '{esc(row['email'])}', "
                    f"'{esc(row['first_name'])}', '{esc(row['last_name'])}', "
                    f"'{esc(row['gender'])}', '{esc(row['city'])}', "
                    f"{int(row['age'])}, '{esc(row['plan'])}', "
                    f"DATE '{row['last_active_date']}', "
                    f"DECIMAL '{row['total_spent']:.2f}', "
                    f"DATE '{row['registration_date']}', "
                    f"TIMESTAMP '{row['updated_at']}')"
                )
                rows_sql.append(row_sql)

            values_clause = ', '.join(rows_sql)
            insert_query = (
                f'INSERT INTO "{database_name}".customers '
                '(customer_id, email, first_name, last_name, gender, city, age, plan, '
                'last_active_date, total_spent, registration_date, updated_at) '
                f'VALUES {values_clause}'
            )

            # Execute INSERT
            response = athena_client.start_query_execution(
                QueryString=insert_query,
                QueryExecutionContext={'Database': database_name},
                ResultConfiguration={
                    'OutputLocation': f's3://{athena_results_bucket}/query-results/'
                },
                WorkGroup=athena_workgroup,
            )
            
            query_execution_id = response['QueryExecutionId']
            
            # Wait for completion
            success, error = wait_for_query_completion(athena_client, query_execution_id)
            
            if not success:
                print(f"❌ Batch {i//batch_size + 1}/{total_batches} failed: {error}")
                return False
            
            print(f"  ✅ Batch {i//batch_size + 1}/{total_batches} inserted ({len(batch)} rows)")
        
        print(f"✅ Successfully loaded {len(df)} customers into Iceberg table")
        return True
        
    except Exception as e:
        print(f"❌ Failed to load demo data: {e}")
        import traceback
        traceback.print_exc()
        return False

def sync_to_dynamodb(csv_file, customer_table_name):
    """Sync demo data to DynamoDB for executor cache."""
    try:
        print(f"📤 Syncing demo data to DynamoDB: {customer_table_name}")
        
        df = pd.read_csv(csv_file)
        
        dynamodb = boto3.resource('dynamodb')
        table = dynamodb.Table(customer_table_name)
        
        # Batch write to DynamoDB
        batch_size = 25
        uploaded_count = 0
        
        for i in range(0, len(df), batch_size):
            batch = df.iloc[i:i+batch_size]
            
            with table.batch_writer() as batch_writer:
                for _, customer in batch.iterrows():
                    item = {
                        'customer_id': customer['customer_id'],
                        'email': customer['email'],
                        'first_name': customer['first_name'],
                        'last_name': customer['last_name'],
                        'gender': customer['gender'],
                        'city': customer['city'],
                        'age': int(customer['age']),
                        'plan': customer['plan'],
                        'last_active_date': str(customer['last_active_date']),
                        'total_spent': Decimal(str(customer['total_spent'])),
                        'registration_date': str(customer['registration_date']),
                        'updated_at': datetime.utcnow().isoformat()
                    }
                    
                    batch_writer.put_item(Item=item)
                    uploaded_count += 1
            
            print(f"  Synced batch {i//batch_size + 1}: {uploaded_count}/{len(df)} customers")
        
        print(f"✅ Successfully synced {uploaded_count} customers to DynamoDB")
        return True
        
    except Exception as e:
        print(f"❌ Failed to sync to DynamoDB: {e}")
        import traceback
        traceback.print_exc()
        return False

def main():
    """Main function to load demo data."""
    print("🚀 Starting Iceberg demo data initialization...")
    
    # Check if CSV file exists
    csv_file = 'customer-data/sample_customers.csv'
    if not os.path.exists(csv_file):
        print(f"❌ Customer data file not found: {csv_file}")
        print("Please run 'python customer-data/seed_customer_data.py' first to generate the data.")
        sys.exit(1)
    
    # Get stack outputs
    outputs = get_stack_outputs()
    if not outputs:
        print("❌ Failed to get CloudFormation stack outputs")
        sys.exit(1)
    
    # Extract required resource names
    customer_table_name = outputs.get('CustomerTableName')
    athena_results_bucket = outputs.get('AthenaResultsBucketName')
    glue_database = outputs.get('GlueDatabaseName')
    athena_workgroup = outputs.get('AthenaWorkgroupName')
    
    if not all([customer_table_name, athena_results_bucket, glue_database, athena_workgroup]):
        print("❌ Missing required stack outputs:")
        print(f"  CustomerTableName: {customer_table_name}")
        print(f"  AthenaResultsBucketName: {athena_results_bucket}")
        print(f"  GlueDatabaseName: {glue_database}")
        print(f"  AthenaWorkgroupName: {athena_workgroup}")
        sys.exit(1)
    
    print(f"📋 Using resources:")
    print(f"  DynamoDB Table: {customer_table_name}")
    print(f"  Athena Results Bucket: {athena_results_bucket}")
    print(f"  Glue Database: {glue_database}")
    print(f"  Athena Workgroup: {athena_workgroup}")
    
    # Load data into Iceberg table
    iceberg_success = load_demo_data_to_iceberg(
        csv_file, glue_database, athena_workgroup, athena_results_bucket
    )
    
    # Sync to DynamoDB for executor cache
    dynamodb_success = sync_to_dynamodb(csv_file, customer_table_name)
    
    # Summary
    print("\n" + "="*60)
    print("DEMO DATA INITIALIZATION SUMMARY")
    print("="*60)
    print(f"Iceberg Table: {'✅ Success' if iceberg_success else '❌ Failed'}")
    print(f"DynamoDB Sync: {'✅ Success' if dynamodb_success else '❌ Failed'}")
    
    if all([iceberg_success, dynamodb_success]):
        print("\n🎉 Demo data initialization completed successfully!")
        print("You can now test customer segmentation and CRUD operations.")
    else:
        print("\n⚠️ Some operations failed. Please check the errors above.")
        sys.exit(1)

if __name__ == "__main__":
    main()

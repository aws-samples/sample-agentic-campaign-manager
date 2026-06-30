"""
Iceberg Table Maintenance Lambda

Runs daily maintenance operations on Iceberg tables:
- OPTIMIZE: Compacts small files for better query performance
- VACUUM: Removes old snapshots and orphaned files

Triggered by EventBridge daily schedule.
"""

import json
import boto3
import os
import time

# Initialize Athena client
athena_client = boto3.client('athena')

# Environment variables
GLUE_DATABASE = os.environ['GLUE_DATABASE_NAME']
ATHENA_WORKGROUP = os.environ['ATHENA_WORKGROUP_NAME']
ATHENA_RESULTS_BUCKET = os.environ['ATHENA_RESULTS_BUCKET_NAME']

def wait_for_query(query_execution_id, timeout=600):
    """Wait for Athena query to complete."""
    start_time = time.time()
    
    while time.time() - start_time < timeout:
        response = athena_client.get_query_execution(
            QueryExecutionId=query_execution_id
        )
        status = response['QueryExecution']['Status']['State']
        
        if status == 'SUCCEEDED':
            return True, None
        elif status in ['FAILED', 'CANCELLED']:
            reason = response['QueryExecution']['Status'].get('StateChangeReason', 'Unknown')
            return False, reason
        
        time.sleep(5)
    
    return False, f"Query timed out after {timeout} seconds"

def run_optimize():
    """Run OPTIMIZE to compact small files."""
    try:
        print("🔧 Running OPTIMIZE on customers table...")
        
        optimize_query = f"""
        OPTIMIZE "{GLUE_DATABASE}".customers
        REWRITE DATA USING BIN_PACK
        """
        
        response = athena_client.start_query_execution(
            QueryString=optimize_query,
            QueryExecutionContext={'Database': GLUE_DATABASE},
            ResultConfiguration={
                'OutputLocation': f's3://{ATHENA_RESULTS_BUCKET}/maintenance-results/'
            },
            WorkGroup=ATHENA_WORKGROUP
        )
        
        query_execution_id = response['QueryExecutionId']
        print(f"Started OPTIMIZE query: {query_execution_id}")
        
        success, error = wait_for_query(query_execution_id, timeout=600)
        
        if success:
            print("✅ OPTIMIZE completed successfully")
            return True
        else:
            print(f"❌ OPTIMIZE failed: {error}")
            return False
            
    except Exception as e:
        print(f"❌ OPTIMIZE error: {e}")
        import traceback
        traceback.print_exc()
        return False

def run_vacuum():
    """Run VACUUM to remove old snapshots and orphaned files."""
    try:
        print("🧹 Running VACUUM on customers table...")
        
        # Expire snapshots older than 7 days
        vacuum_query = f"""
        VACUUM "{GLUE_DATABASE}".customers
        """
        
        response = athena_client.start_query_execution(
            QueryString=vacuum_query,
            QueryExecutionContext={'Database': GLUE_DATABASE},
            ResultConfiguration={
                'OutputLocation': f's3://{ATHENA_RESULTS_BUCKET}/maintenance-results/'
            },
            WorkGroup=ATHENA_WORKGROUP
        )
        
        query_execution_id = response['QueryExecutionId']
        print(f"Started VACUUM query: {query_execution_id}")
        
        success, error = wait_for_query(query_execution_id, timeout=600)
        
        if success:
            print("✅ VACUUM completed successfully")
            return True
        else:
            print(f"❌ VACUUM failed: {error}")
            return False
            
    except Exception as e:
        print(f"❌ VACUUM error: {e}")
        import traceback
        traceback.print_exc()
        return False

def lambda_handler(event, context):
    """
    Main handler for Iceberg maintenance operations.
    
    Runs OPTIMIZE followed by VACUUM.
    """
    print("🚀 Starting Iceberg table maintenance...")
    # Don't log the full event; it's just a scheduled trigger here, but the
    # event can carry source identifiers and request context.
    print(f"Trigger source: {event.get('source', 'unknown')}")
    
    results = {
        'optimize': False,
        'vacuum': False,
        'timestamp': time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())
    }
    
    # Run OPTIMIZE
    results['optimize'] = run_optimize()
    
    # Run VACUUM (only if OPTIMIZE succeeded)
    if results['optimize']:
        results['vacuum'] = run_vacuum()
    else:
        print("⚠️ Skipping VACUUM because OPTIMIZE failed")
    
    # Summary
    print("\n" + "="*60)
    print("MAINTENANCE SUMMARY")
    print("="*60)
    print(f"OPTIMIZE: {'✅ Success' if results['optimize'] else '❌ Failed'}")
    print(f"VACUUM: {'✅ Success' if results['vacuum'] else '❌ Failed'}")
    print("="*60)
    
    success = results['optimize'] and results['vacuum']
    
    return {
        'statusCode': 200 if success else 500,
        'body': json.dumps({
            'message': 'Maintenance completed' if success else 'Maintenance failed',
            'results': results
        })
    }

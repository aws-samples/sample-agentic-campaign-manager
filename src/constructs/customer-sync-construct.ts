import * as cdk from 'aws-cdk-lib';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as lambdaEventSources from 'aws-cdk-lib/aws-lambda-event-sources';
import { Construct } from 'constructs';
import { BaseConstructProps } from './types';

/**
 * Customer Data Synchronization Construct
 * 
 * Creates Lambda function that processes DynamoDB Streams events
 * to keep S3 data synchronized with real-time customer updates.
 * 
 * Features:
 * - DynamoDB Streams event processing
 * - Real-time S3 Parquet export
 * - PyArrow-based data conversion (no pandas dependency)
 * - Proper Athena schema compatibility
 */

export interface CustomerSyncConstructProps extends BaseConstructProps {
  customerTable: dynamodb.Table;
  customerDataBucket: s3.Bucket;
}

export class CustomerSyncConstruct extends Construct {
  public readonly syncLambda: lambda.Function;

  constructor(scope: Construct, id: string, props: CustomerSyncConstructProps) {
    super(scope, id);

    // Create the customer sync Lambda function first
    this.syncLambda = this.createCustomerSyncLambda(props);

    // Grant necessary permissions before adding event source
    this.grantPermissions(props);

    // Add DynamoDB Stream as event source last to avoid circular dependency
    this.addDynamoDBStreamEventSource(props.customerTable);
  }

  private createCustomerSyncLambda(props: CustomerSyncConstructProps): lambda.Function {
    return new lambda.Function(this, 'CustomerSyncLambda', {
      runtime: lambda.Runtime.PYTHON_3_11,
      handler: 'handler.lambda_handler',
      code: lambda.Code.fromAsset('lambda/customer-sync'),
      timeout: cdk.Duration.minutes(5),
      memorySize: 512,
      environment: {
        CUSTOMER_TABLE_NAME: props.customerTable.tableName,
        CUSTOMER_DATA_BUCKET: props.customerDataBucket.bucketName,
      },
      description: 'Synchronizes customer data from DynamoDB to S3 for Athena queries',
      retryAttempts: 2,
      reservedConcurrentExecutions: 10, // Limit concurrency to avoid overwhelming S3
    });
  }

  private addDynamoDBStreamEventSource(customerTable: dynamodb.Table): void {
    // Add DynamoDB Stream as event source
    const eventSource = new lambdaEventSources.DynamoEventSource(customerTable, {
      startingPosition: lambda.StartingPosition.LATEST,
      batchSize: 10, // Process up to 10 records at once
      maxBatchingWindow: cdk.Duration.seconds(5), // Wait up to 5 seconds to batch
      retryAttempts: 3,
      reportBatchItemFailures: true, // Enable partial batch failure reporting
      parallelizationFactor: 2, // Process up to 2 batches in parallel per shard
    });

    this.syncLambda.addEventSource(eventSource);
  }

  private grantPermissions(props: CustomerSyncConstructProps): void {
    // Grant DynamoDB read permissions (for full table scan during refresh)
    props.customerTable.grantReadData(this.syncLambda);

    // Grant S3 write permissions
    props.customerDataBucket.grantWrite(this.syncLambda);

    // Grant additional S3 permissions for metadata operations
    this.syncLambda.addToRolePolicy(
      new iam.PolicyStatement({
        effect: iam.Effect.ALLOW,
        actions: [
          's3:PutObjectMetadata',
          's3:PutObjectTagging',
        ],
        resources: [
          `${props.customerDataBucket.bucketArn}/*`,
        ],
      })
    );
  }
}
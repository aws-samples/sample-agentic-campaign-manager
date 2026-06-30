import * as cdk from 'aws-cdk-lib';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as events from 'aws-cdk-lib/aws-events';
import * as targets from 'aws-cdk-lib/aws-events-targets';
import * as s3n from 'aws-cdk-lib/aws-s3-notifications';
import { Construct } from 'constructs';
import { BaseConstructProps } from './types';

/**
 * Iceberg Sync Construct
 * 
 * Manages bi-directional sync between Iceberg (source of truth) and DynamoDB (executor cache).
 * 
 * Features:
 * - Real-time Iceberg → DynamoDB sync via S3 events
 * - Daily maintenance (OPTIMIZE + VACUUM) via EventBridge
 * - Athena engine v3 for Iceberg DML support
 */

export interface IcebergSyncConstructProps extends BaseConstructProps {
  customerTable: dynamodb.Table;
  customerDataBucket: s3.Bucket;
  athenaResultsBucket: s3.Bucket;
  glueDatabaseName: string;
  athenaWorkgroupName: string;
}

export class IcebergSyncConstruct extends Construct {
  public readonly syncLambda: lambda.Function;
  public readonly maintenanceLambda: lambda.Function;

  constructor(scope: Construct, id: string, props: IcebergSyncConstructProps) {
    super(scope, id);

    // Create sync Lambda (Iceberg → DynamoDB)
    this.syncLambda = this.createSyncLambda(props);

    // Create maintenance Lambda (OPTIMIZE + VACUUM)
    this.maintenanceLambda = this.createMaintenanceLambda(props);

    // Grant permissions
    this.grantSyncPermissions(props);
    this.grantMaintenancePermissions(props);

    // Set up S3 event trigger for real-time sync
    this.setupS3EventTrigger(props);

    // Set up daily maintenance schedule
    this.setupMaintenanceSchedule(props);
  }

  private createSyncLambda(props: IcebergSyncConstructProps): lambda.Function {
    return new lambda.Function(this, 'IcebergSyncLambda', {
      runtime: lambda.Runtime.PYTHON_3_11,
      handler: 'handler.lambda_handler',
      code: lambda.Code.fromAsset('lambda/iceberg-to-dynamodb-sync'),
      timeout: cdk.Duration.minutes(5),
      memorySize: 512,
      environment: {
        CUSTOMER_TABLE_NAME: props.customerTable.tableName,
        GLUE_DATABASE_NAME: props.glueDatabaseName,
        ATHENA_WORKGROUP_NAME: props.athenaWorkgroupName,
        ATHENA_RESULTS_BUCKET_NAME: props.athenaResultsBucket.bucketName,
      },
      description: 'Real-time sync from Iceberg to DynamoDB when customer data changes',
      retryAttempts: 2,
    });
  }

  private createMaintenanceLambda(props: IcebergSyncConstructProps): lambda.Function {
    return new lambda.Function(this, 'IcebergMaintenanceLambda', {
      runtime: lambda.Runtime.PYTHON_3_11,
      handler: 'handler.lambda_handler',
      code: lambda.Code.fromAsset('lambda/iceberg-maintenance'),
      timeout: cdk.Duration.minutes(15), // OPTIMIZE can take time
      memorySize: 256,
      environment: {
        GLUE_DATABASE_NAME: props.glueDatabaseName,
        ATHENA_WORKGROUP_NAME: props.athenaWorkgroupName,
        ATHENA_RESULTS_BUCKET_NAME: props.athenaResultsBucket.bucketName,
      },
      description: 'Daily Iceberg table maintenance (OPTIMIZE + VACUUM)',
      retryAttempts: 1,
    });
  }

  private grantSyncPermissions(props: IcebergSyncConstructProps): void {
    // Grant DynamoDB write permissions
    props.customerTable.grantWriteData(this.syncLambda);

    // Grant Athena permissions for querying Iceberg
    this.syncLambda.addToRolePolicy(
      new iam.PolicyStatement({
        effect: iam.Effect.ALLOW,
        actions: [
          'athena:StartQueryExecution',
          'athena:GetQueryExecution',
          'athena:GetQueryResults',
          'athena:StopQueryExecution',
        ],
        resources: [
          `arn:aws:athena:${props.region}:${cdk.Stack.of(this).account}:workgroup/${props.athenaWorkgroupName}`,
        ],
      })
    );

    // Grant Glue permissions for Iceberg metadata
    this.syncLambda.addToRolePolicy(
      new iam.PolicyStatement({
        effect: iam.Effect.ALLOW,
        actions: [
          'glue:GetDatabase',
          'glue:GetTable',
          'glue:GetPartitions',
        ],
        resources: [
          `arn:aws:glue:${props.region}:${cdk.Stack.of(this).account}:catalog`,
          `arn:aws:glue:${props.region}:${cdk.Stack.of(this).account}:database/${props.glueDatabaseName}`,
          `arn:aws:glue:${props.region}:${cdk.Stack.of(this).account}:table/${props.glueDatabaseName}/*`,
        ],
      })
    );

    // Grant S3 permissions for Iceberg data and Athena results
    props.customerDataBucket.grantRead(this.syncLambda);
    props.athenaResultsBucket.grantReadWrite(this.syncLambda);
  }

  private grantMaintenancePermissions(props: IcebergSyncConstructProps): void {
    // Grant Athena permissions for OPTIMIZE and VACUUM
    this.maintenanceLambda.addToRolePolicy(
      new iam.PolicyStatement({
        effect: iam.Effect.ALLOW,
        actions: [
          'athena:StartQueryExecution',
          'athena:GetQueryExecution',
          'athena:StopQueryExecution',
        ],
        resources: [
          `arn:aws:athena:${props.region}:${cdk.Stack.of(this).account}:workgroup/${props.athenaWorkgroupName}`,
        ],
      })
    );

    // Grant Glue permissions for Iceberg metadata
    this.maintenanceLambda.addToRolePolicy(
      new iam.PolicyStatement({
        effect: iam.Effect.ALLOW,
        actions: [
          'glue:GetDatabase',
          'glue:GetTable',
          'glue:UpdateTable',
          'glue:GetPartitions',
        ],
        resources: [
          `arn:aws:glue:${props.region}:${cdk.Stack.of(this).account}:catalog`,
          `arn:aws:glue:${props.region}:${cdk.Stack.of(this).account}:database/${props.glueDatabaseName}`,
          `arn:aws:glue:${props.region}:${cdk.Stack.of(this).account}:table/${props.glueDatabaseName}/*`,
        ],
      })
    );

    // Grant S3 permissions for Iceberg data and Athena results
    props.customerDataBucket.grantReadWrite(this.maintenanceLambda);
    props.athenaResultsBucket.grantReadWrite(this.maintenanceLambda);
  }

  private setupS3EventTrigger(props: IcebergSyncConstructProps): void {
    // Trigger sync Lambda when Iceberg metadata changes
    // Iceberg writes metadata to: s3://bucket/iceberg/customers/metadata/*.json
    props.customerDataBucket.addEventNotification(
      s3.EventType.OBJECT_CREATED,
      new s3n.LambdaDestination(this.syncLambda),
      {
        prefix: 'iceberg/customers/metadata/',
        suffix: '.json',
      }
    );

    // Also trigger on snapshot files (more reliable for change detection)
    props.customerDataBucket.addEventNotification(
      s3.EventType.OBJECT_CREATED,
      new s3n.LambdaDestination(this.syncLambda),
      {
        prefix: 'iceberg/customers/metadata/snap-',
        suffix: '.avro',
      }
    );
  }

  private setupMaintenanceSchedule(props: IcebergSyncConstructProps): void {
    // Run maintenance daily at 2 AM UTC
    const maintenanceRule = new events.Rule(this, 'IcebergMaintenanceSchedule', {
      schedule: events.Schedule.cron({
        hour: '2',
        minute: '0',
      }),
      description: 'Daily Iceberg table maintenance (OPTIMIZE + VACUUM)',
    });

    maintenanceRule.addTarget(new targets.LambdaFunction(this.maintenanceLambda));
  }
}

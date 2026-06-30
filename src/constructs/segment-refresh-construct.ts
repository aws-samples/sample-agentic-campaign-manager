import * as cdk from 'aws-cdk-lib';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as events from 'aws-cdk-lib/aws-events';
import * as eventsTargets from 'aws-cdk-lib/aws-events-targets';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as s3 from 'aws-cdk-lib/aws-s3';
import { Construct } from 'constructs';

export interface SegmentRefreshConstructProps {
  stage: string;
  region: string;
  segmentTable: dynamodb.Table;
  customerSegmentMembershipTable: dynamodb.Table;
  athenaResultsBucket: s3.IBucket;
  customerDataBucket: s3.IBucket;
  glueDatabaseName: string;
  athenaWorkgroupName: string;
}

/**
 * Hourly segment refresh (step 13.5).
 *
 * Two Lambdas + an EventBridge rule:
 *   - segment_refresh: per-segment, re-runs the segment SQL via Athena
 *     and applies the diff against CustomerSegmentMembershipTable.
 *     Reserved concurrency caps how many Athena queries run at once.
 *   - segment_refresh_scheduler: scans active segments hourly and
 *     async-invokes segment_refresh once per segment.
 *
 * The manual "Refresh now" button on the SPA invokes segment_refresh
 * directly via the resources REST API — same code path, no separate
 * Lambda.
 */
export class SegmentRefreshConstruct extends Construct {
  public readonly segmentRefreshFunction: lambda.Function;
  public readonly segmentRefreshSchedulerFunction: lambda.Function;

  constructor(scope: Construct, id: string, props: SegmentRefreshConstructProps) {
    super(scope, id);

    this.segmentRefreshFunction = new lambda.Function(this, 'SegmentRefreshFunction', {
      functionName: `segment-refresh-${props.stage}`,
      runtime: lambda.Runtime.PYTHON_3_11,
      handler: 'handler.handler',
      code: lambda.Code.fromAsset('lambda/segment-refresh'),
      // Athena polling can take ~2 min on slow queries.
      timeout: cdk.Duration.minutes(3),
      memorySize: 512,
      // Cap parallel Athena queries — 1000 segments × 5s each is fine,
      // but 1000 in flight at once would exhaust the workgroup quota.
      reservedConcurrentExecutions: 20,
      logRetention: logs.RetentionDays.ONE_WEEK,
      environment: {
        SEGMENT_TABLE_NAME: props.segmentTable.tableName,
        CUSTOMER_SEGMENT_MEMBERSHIP_TABLE_NAME: props.customerSegmentMembershipTable.tableName,
        GLUE_DATABASE_NAME: props.glueDatabaseName,
        ATHENA_WORKGROUP_NAME: props.athenaWorkgroupName,
        ATHENA_RESULTS_BUCKET_NAME: props.athenaResultsBucket.bucketName,
      },
    });

    // DynamoDB — segments table read+update (status, last_membership_change,
    // member_count, refresh_error). Membership table read+write via base
    // table and the segment-customers-index GSI for the diff.
    props.segmentTable.grantReadWriteData(this.segmentRefreshFunction);
    props.customerSegmentMembershipTable.grantReadWriteData(this.segmentRefreshFunction);

    // Athena + Glue — same shape as customers_resolver. Athena actions
    // scoped to the workgroup ARN; Glue scoped to catalog + database +
    // tables under that database.
    const stack = cdk.Stack.of(this);
    this.segmentRefreshFunction.addToRolePolicy(new iam.PolicyStatement({
      actions: [
        'athena:StartQueryExecution',
        'athena:GetQueryExecution',
        'athena:GetQueryResults',
        'athena:GetWorkGroup',
      ],
      resources: [
        `arn:aws:athena:${stack.region}:${stack.account}:workgroup/${props.athenaWorkgroupName}`,
      ],
    }));
    this.segmentRefreshFunction.addToRolePolicy(new iam.PolicyStatement({
      actions: [
        'glue:GetDatabase',
        'glue:GetTable',
        'glue:GetPartitions',
      ],
      resources: [
        `arn:aws:glue:${stack.region}:${stack.account}:catalog`,
        `arn:aws:glue:${stack.region}:${stack.account}:database/${props.glueDatabaseName}`,
        `arn:aws:glue:${stack.region}:${stack.account}:table/${props.glueDatabaseName}/*`,
      ],
    }));
    // Athena writes per-query results to this bucket and reads them back.
    props.athenaResultsBucket.grantReadWrite(this.segmentRefreshFunction);
    // Iceberg data + metadata live in customer-data; Athena scans it.
    props.customerDataBucket.grantRead(this.segmentRefreshFunction);

    this.segmentRefreshSchedulerFunction = new lambda.Function(this, 'SegmentRefreshSchedulerFunction', {
      functionName: `segment-refresh-scheduler-${props.stage}`,
      runtime: lambda.Runtime.PYTHON_3_11,
      handler: 'handler.handler',
      code: lambda.Code.fromAsset('lambda/segment-refresh-scheduler'),
      // The scheduler only enqueues; it doesn't wait for refreshes.
      // 1000 segments × ~5ms per invoke is < 10s but give it headroom.
      timeout: cdk.Duration.minutes(2),
      memorySize: 256,
      logRetention: logs.RetentionDays.ONE_WEEK,
      environment: {
        SEGMENT_TABLE_NAME: props.segmentTable.tableName,
        SEGMENT_REFRESH_FUNCTION_NAME: this.segmentRefreshFunction.functionName,
      },
    });

    props.segmentTable.grantReadData(this.segmentRefreshSchedulerFunction);
    this.segmentRefreshFunction.grantInvoke(this.segmentRefreshSchedulerFunction);

    new events.Rule(this, 'SegmentRefreshSchedule', {
      ruleName: `segment-refresh-${props.stage}`,
      description: 'Hourly segment membership refresh',
      schedule: events.Schedule.rate(cdk.Duration.hours(1)),
      targets: [new eventsTargets.LambdaFunction(this.segmentRefreshSchedulerFunction)],
    });
  }
}

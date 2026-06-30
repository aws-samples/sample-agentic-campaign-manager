import * as cdk from 'aws-cdk-lib';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as lambdaEventSources from 'aws-cdk-lib/aws-lambda-event-sources';
import * as sqs from 'aws-cdk-lib/aws-sqs';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import { Construct } from 'constructs';
import { BaseConstructProps, KnowledgeBaseResources, StorageResources } from './types';

/**
 * KB sync pipeline.
 *
 *   DDB stream(s) ─▶ kb-sync Lambda ─▶ S3 (.txt + .metadata.json)
 *                          │
 *                          ▼
 *                       SQS pulse
 *                          │
 *           60s debounce window
 *                          ▼
 *                  kb-ingest-debouncer ─▶ Bedrock StartIngestionJob
 *
 * Why a debouncer at all: StartIngestionJob takes 30–90s and only one
 * job can run per data source at once. Bursty CRUD without a debouncer
 * either errors out (ConflictException) or causes job thrash. With a
 * 60s SQS batching window we collapse 100 changes into 1 ingestion job.
 *
 * See docs/v2/04-kb-resource-search.md for the full design.
 */
export interface KbSyncConstructProps extends BaseConstructProps {
  storageResources: StorageResources;
  knowledgeBase: KnowledgeBaseResources;
}

export class KbSyncConstruct extends Construct {
  public readonly syncLambda: lambda.Function;
  public readonly debouncerLambda: lambda.Function;
  public readonly ingestQueue: sqs.Queue;

  constructor(scope: Construct, id: string, props: KbSyncConstructProps) {
    super(scope, id);

    // 1. SQS queue. visibilityTimeout > debouncer Lambda timeout, with
    //    a long-poll receive (handled by the event source).
    const dlq = new sqs.Queue(this, 'IngestDLQ', {
      retentionPeriod: cdk.Duration.days(14),
    });
    this.ingestQueue = new sqs.Queue(this, 'IngestQueue', {
      visibilityTimeout: cdk.Duration.minutes(2),
      retentionPeriod: cdk.Duration.hours(4),
      deadLetterQueue: { queue: dlq, maxReceiveCount: 5 },
    });

    // 2. kb-sync Lambda — DDB streams in, S3 + SQS out.
    this.syncLambda = new lambda.Function(this, 'KbSyncLambda', {
      runtime: lambda.Runtime.PYTHON_3_11,
      handler: 'handler.lambda_handler',
      code: lambda.Code.fromAsset('lambda/kb-sync'),
      timeout: cdk.Duration.seconds(60),
      memorySize: 256,
      environment: {
        KB_RESOURCES_BUCKET: props.knowledgeBase.resourcesBucket.bucketName,
        KB_INGEST_QUEUE_URL: this.ingestQueue.queueUrl,
        CAMPAIGN_TABLE_NAME: props.storageResources.campaignTable.tableName,
        SEGMENT_TABLE_NAME: props.storageResources.segmentTable.tableName,
        EMAIL_TEMPLATE_METADATA_TABLE_NAME:
          props.storageResources.emailTemplateMetadataTable.tableName,
        // Option A: include the stripped SES body in the embedded text
        // for templates so KB hits content like "Smart AI" inside HTML,
        // not just metadata fields. Set to "false" to roll back without
        // a code change if SES read costs spike.
        KB_INDEX_TEMPLATE_BODY: 'true',
      },
      description: 'Renders DDB rows to S3 docs for Bedrock KB hybrid search',
      retryAttempts: 2,
    });

    props.knowledgeBase.resourcesBucket.grantWrite(this.syncLambda);
    props.knowledgeBase.resourcesBucket.grantDelete(this.syncLambda);
    this.ingestQueue.grantSendMessages(this.syncLambda);

    // SES read for the template body fetch. Scope: GetEmailTemplate
    // only — Lambda never writes SES.
    this.syncLambda.addToRolePolicy(new iam.PolicyStatement({
      sid: 'ReadSesTemplates',
      actions: ['ses:GetEmailTemplate'],
      resources: ['*'],
    }));

    // Three stream sources — campaign, segment, template metadata.
    // We attach to whichever streams exist; the storage construct
    // enables them on all three.
    this._wireStream(this.syncLambda, props.storageResources.campaignTable);
    this._wireStream(this.syncLambda, props.storageResources.segmentTable);
    this._wireStream(this.syncLambda, props.storageResources.emailTemplateMetadataTable);

    // 3. kb-ingest-debouncer Lambda — SQS in, StartIngestionJob out.
    //    BatchSize=100 + MaximumBatchingWindow=60s = at most 1 fire/min.
    this.debouncerLambda = new lambda.Function(this, 'KbIngestDebouncerLambda', {
      runtime: lambda.Runtime.PYTHON_3_11,
      handler: 'handler.lambda_handler',
      code: lambda.Code.fromAsset('lambda/kb-ingest-debouncer'),
      timeout: cdk.Duration.seconds(30),
      memorySize: 128,
      environment: {
        KNOWLEDGE_BASE_ID: props.knowledgeBase.knowledgeBaseId,
        KB_DATA_SOURCE_ID: props.knowledgeBase.dataSourceId,
      },
      description: 'Debounces KB ingestion job triggers (60s window)',
      // No retries — the queue itself is the retry path. A failed
      // debouncer will leave messages on the queue and the next batch
      // will re-fire.
      retryAttempts: 0,
    });

    this.debouncerLambda.addEventSource(new lambdaEventSources.SqsEventSource(this.ingestQueue, {
      batchSize: 100,
      maxBatchingWindow: cdk.Duration.seconds(60),
      reportBatchItemFailures: false,
    }));

    this.debouncerLambda.addToRolePolicy(new iam.PolicyStatement({
      sid: 'StartIngestionJob',
      actions: ['bedrock:StartIngestionJob', 'bedrock:GetIngestionJob', 'bedrock:ListIngestionJobs'],
      resources: [
        `arn:aws:bedrock:${props.region}:${cdk.Stack.of(this).account}:knowledge-base/${props.knowledgeBase.knowledgeBaseId}`,
      ],
    }));
  }

  private _wireStream(fn: lambda.Function, table: dynamodb.Table) {
    fn.addEventSource(new lambdaEventSources.DynamoEventSource(table, {
      startingPosition: lambda.StartingPosition.LATEST,
      batchSize: 25,
      maxBatchingWindow: cdk.Duration.seconds(5),
      retryAttempts: 3,
      reportBatchItemFailures: true,
      // One stream parallelism factor of 1 is fine — KB ingestion is the
      // bottleneck downstream, not S3 writes.
      parallelizationFactor: 1,
    }));
  }
}

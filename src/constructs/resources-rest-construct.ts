import * as cdk from 'aws-cdk-lib';
import * as apigateway from 'aws-cdk-lib/aws-apigateway';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as s3 from 'aws-cdk-lib/aws-s3';
import { Construct } from 'constructs';

export interface ResourcesRestConstructProps {
  stage: string;
  region: string;
  campaignTable: dynamodb.Table;
  segmentTable: dynamodb.Table;
  assetTable: dynamodb.Table;
  emailTemplateMetadataTable: dynamodb.Table;
  customerSegmentMembershipTable: dynamodb.Table;
  segmentEdaCacheTable: dynamodb.Table;
  campaignAnalyticsCacheTable: dynamodb.Table;
  /** Per-segment refresh Lambda. The segments resolver async-invokes
   *  this on POST /segments/{id}/refresh so the SPA's "Refresh now"
   *  button hits the same code path as the hourly scheduler. */
  segmentRefreshFunction: lambda.IFunction;
  /** Athena/Iceberg config for the customer resolver, which reads
   *  customers from Iceberg (source of truth) instead of the lagging
   *  DynamoDB cache. */
  glueDatabaseName: string;
  athenaWorkgroupName: string;
  athenaResultsBucket: s3.IBucket;
  /** Iceberg data + metadata bucket (Athena reads it on every query). */
  customerDataBucket: s3.IBucket;
}

/**
 * REST API + 3 resolver Lambdas (campaigns, segments, templates) backing the
 * frontend's side-panel resource lists. Lifted out of WebSocketStack into
 * the main stack as part of step 2 (the WebSocket stack is being deleted).
 *
 * API key auth is preserved verbatim from V1: AGUI chat traffic is
 * Cognito-authenticated through AgentCore, but the resource-list endpoints
 * keep the legacy x-api-key gate until step 6 rewires them through tools.
 */
export class ResourcesRestConstruct extends Construct {
  public readonly restApi: apigateway.RestApi;
  public readonly apiKey: apigateway.IApiKey;

  constructor(scope: Construct, id: string, props: ResourcesRestConstructProps) {
    super(scope, id);

    const { stage } = props;

    // cloudWatchRole: true ensures CDK creates an IAM role for API Gateway
    // CloudWatch Logs and sets it at the account level via CfnAccount.
    // On fresh AWS accounts this is required before API Gateway can write logs.
    // The auto-created role uses the AmazonAPIGatewayPushToCloudWatchLogs
    // managed policy with Retain deletion policy, making it idempotent on
    // accounts where the role already exists.
    this.restApi = new apigateway.RestApi(this, 'Api', {
      restApiName: `email-marketing-resources-${stage}`,
      description: 'REST API for frontend resource lists (campaigns, segments, templates)',
      cloudWatchRole: true,
      defaultCorsPreflightOptions: {
        allowOrigins: apigateway.Cors.ALL_ORIGINS,
        allowMethods: apigateway.Cors.ALL_METHODS,
        allowHeaders: ['Content-Type', 'Authorization', 'X-Api-Key'],
      },
      deployOptions: {
        stageName: stage,
        loggingLevel: apigateway.MethodLoggingLevel.INFO,
        dataTraceEnabled: true,
      },
    });

    this.apiKey = this.restApi.addApiKey('FrontendApiKey', {
      apiKeyName: `email-marketing-frontend-${stage}`,
      description: 'API Key for frontend resource access',
    });

    const usagePlan = this.restApi.addUsagePlan('FrontendUsagePlan', {
      name: `email-marketing-frontend-${stage}`,
      apiStages: [{ api: this.restApi, stage: this.restApi.deploymentStage }],
      throttle: { rateLimit: 100, burstLimit: 200 },
      quota: { limit: 10000, period: apigateway.Period.DAY },
    });
    usagePlan.addApiKey(this.apiKey);

    // Campaigns — same handler also serves /campaigns/{id}/analytics
    // (GET cache, PUT writes it at end-of-turn, DELETE clears it).
    // Mirrors the segment EDA cache pattern.
    const campaignsResolver = new lambda.Function(this, 'CampaignsResolver', {
      runtime: lambda.Runtime.PYTHON_3_11,
      handler: 'campaigns_resolver.lambda_handler',
      code: lambda.Code.fromAsset('lambda/resolvers'),
      timeout: cdk.Duration.seconds(30),
      environment: {
        CAMPAIGN_TABLE_NAME: props.campaignTable.tableName,
        CAMPAIGN_ANALYTICS_CACHE_TABLE_NAME: props.campaignAnalyticsCacheTable.tableName,
      },
      logRetention: logs.RetentionDays.ONE_WEEK,
    });
    props.campaignTable.grantReadData(campaignsResolver);
    props.campaignAnalyticsCacheTable.grantReadWriteData(campaignsResolver);

    const campaigns = this.restApi.root.addResource('campaigns');
    campaigns.addMethod('GET', new apigateway.LambdaIntegration(campaignsResolver), { apiKeyRequired: true });
    const campaign = campaigns.addResource('{id}');
    campaign.addMethod('GET', new apigateway.LambdaIntegration(campaignsResolver), { apiKeyRequired: true });
    const campaignAnalytics = campaign.addResource('analytics');
    campaignAnalytics.addMethod('GET', new apigateway.LambdaIntegration(campaignsResolver), { apiKeyRequired: true });
    campaignAnalytics.addMethod('PUT', new apigateway.LambdaIntegration(campaignsResolver), { apiKeyRequired: true });
    campaignAnalytics.addMethod('DELETE', new apigateway.LambdaIntegration(campaignsResolver), { apiKeyRequired: true });

    // Segments — same handler also serves /segments/{id}/eda (GET cache,
    // DELETE clears it). Step 11 sidecar table.
    const segmentsResolver = new lambda.Function(this, 'SegmentsResolver', {
      runtime: lambda.Runtime.PYTHON_3_11,
      handler: 'segments_resolver.lambda_handler',
      code: lambda.Code.fromAsset('lambda/resolvers'),
      timeout: cdk.Duration.seconds(30),
      environment: {
        SEGMENT_TABLE_NAME: props.segmentTable.tableName,
        SEGMENT_EDA_CACHE_TABLE_NAME: props.segmentEdaCacheTable.tableName,
        SEGMENT_REFRESH_FUNCTION_NAME: props.segmentRefreshFunction.functionName,
      },
      logRetention: logs.RetentionDays.ONE_WEEK,
    });
    props.segmentTable.grantReadData(segmentsResolver);
    props.segmentEdaCacheTable.grantReadWriteData(segmentsResolver);
    props.segmentRefreshFunction.grantInvoke(segmentsResolver);

    const segments = this.restApi.root.addResource('segments');
    segments.addMethod('GET', new apigateway.LambdaIntegration(segmentsResolver), { apiKeyRequired: true });
    const segment = segments.addResource('{id}');
    segment.addMethod('GET', new apigateway.LambdaIntegration(segmentsResolver), { apiKeyRequired: true });
    const segmentEda = segment.addResource('eda');
    segmentEda.addMethod('GET', new apigateway.LambdaIntegration(segmentsResolver), { apiKeyRequired: true });
    segmentEda.addMethod('PUT', new apigateway.LambdaIntegration(segmentsResolver), { apiKeyRequired: true });
    segmentEda.addMethod('DELETE', new apigateway.LambdaIntegration(segmentsResolver), { apiKeyRequired: true });
    const segmentRefresh = segment.addResource('refresh');
    segmentRefresh.addMethod('POST', new apigateway.LambdaIntegration(segmentsResolver), { apiKeyRequired: true });

    // Templates — DDB metadata + SES v2 body (step 3).
    const templatesResolver = new lambda.Function(this, 'TemplatesResolver', {
      runtime: lambda.Runtime.PYTHON_3_11,
      handler: 'templates_resolver.lambda_handler',
      code: lambda.Code.fromAsset('lambda/resolvers'),
      timeout: cdk.Duration.seconds(30),
      environment: {
        EMAIL_TEMPLATE_METADATA_TABLE_NAME: props.emailTemplateMetadataTable.tableName,
      },
      logRetention: logs.RetentionDays.ONE_WEEK,
    });
    props.emailTemplateMetadataTable.grantReadData(templatesResolver);
    templatesResolver.addToRolePolicy(new iam.PolicyStatement({
      actions: ['ses:GetEmailTemplate'],
      resources: ['*'],
    }));

    const templates = this.restApi.root.addResource('templates');
    templates.addMethod('GET', new apigateway.LambdaIntegration(templatesResolver), { apiKeyRequired: true });
    const template = templates.addResource('{id}');
    template.addMethod('GET', new apigateway.LambdaIntegration(templatesResolver), { apiKeyRequired: true });
    const templatePreview = template.addResource('preview');
    templatePreview.addMethod('GET', new apigateway.LambdaIntegration(templatesResolver), { apiKeyRequired: true });

    // Identities (verified SES senders) — used by the campaign form's sender
    // picker so users select instead of typing email addresses from memory.
    const identitiesResolver = new lambda.Function(this, 'IdentitiesResolver', {
      runtime: lambda.Runtime.PYTHON_3_11,
      handler: 'identities_resolver.lambda_handler',
      code: lambda.Code.fromAsset('lambda/resolvers'),
      timeout: cdk.Duration.seconds(30),
      logRetention: logs.RetentionDays.ONE_WEEK,
    });
    identitiesResolver.addToRolePolicy(new iam.PolicyStatement({
      actions: ['ses:ListIdentities', 'ses:GetIdentityVerificationAttributes'],
      resources: ['*'],
    }));
    const identities = this.restApi.root.addResource('identities');
    identities.addMethod('GET', new apigateway.LambdaIntegration(identitiesResolver), { apiKeyRequired: true });

    // Customers — Athena over Iceberg (source of truth). Reads pass through
    // Athena rather than DynamoDB so newly-created customers from the agent
    // appear in the list without waiting for the iceberg-to-dynamodb sync.
    const customersResolver = new lambda.Function(this, 'CustomersResolver', {
      runtime: lambda.Runtime.PYTHON_3_11,
      handler: 'customers_resolver.lambda_handler',
      code: lambda.Code.fromAsset('lambda/resolvers'),
      timeout: cdk.Duration.seconds(30),
      environment: {
        GLUE_DATABASE_NAME: props.glueDatabaseName,
        ATHENA_WORKGROUP_NAME: props.athenaWorkgroupName,
        ATHENA_RESULTS_BUCKET_NAME: props.athenaResultsBucket.bucketName,
      },
      logRetention: logs.RetentionDays.ONE_WEEK,
    });
    const stack = cdk.Stack.of(this);
    customersResolver.addToRolePolicy(new iam.PolicyStatement({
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
    customersResolver.addToRolePolicy(new iam.PolicyStatement({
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
    // Athena writes per-query results into this bucket and reads them back.
    props.athenaResultsBucket.grantReadWrite(customersResolver);
    // Iceberg data + metadata live in the customer-data bucket. Athena
    // (running under the Lambda's role) reads it on every query.
    props.customerDataBucket.grantRead(customersResolver);

    const customers = this.restApi.root.addResource('customers');
    customers.addMethod('GET', new apigateway.LambdaIntegration(customersResolver), { apiKeyRequired: true });
    const customer = customers.addResource('{id}');
    customer.addMethod('GET', new apigateway.LambdaIntegration(customersResolver), { apiKeyRequired: true });

    // Customer-segments — joins CustomerSegmentMembershipTable with the
    // segments table on each load. Separate from customersResolver
    // (which is Athena/Iceberg) to keep that handler's dependencies and
    // IAM minimal.
    const customerSegmentsResolver = new lambda.Function(this, 'CustomerSegmentsResolver', {
      runtime: lambda.Runtime.PYTHON_3_11,
      handler: 'customer_segments_resolver.lambda_handler',
      code: lambda.Code.fromAsset('lambda/resolvers'),
      timeout: cdk.Duration.seconds(30),
      environment: {
        CUSTOMER_SEGMENT_MEMBERSHIP_TABLE_NAME: props.customerSegmentMembershipTable.tableName,
        SEGMENT_TABLE_NAME: props.segmentTable.tableName,
      },
      logRetention: logs.RetentionDays.ONE_WEEK,
    });
    props.customerSegmentMembershipTable.grantReadData(customerSegmentsResolver);
    props.segmentTable.grantReadData(customerSegmentsResolver);

    const customerSegments = customer.addResource('segments');
    customerSegments.addMethod('GET', new apigateway.LambdaIntegration(customerSegmentsResolver), { apiKeyRequired: true });

    const stackName = cdk.Stack.of(this).stackName;
    new cdk.CfnOutput(this, 'ResourcesRestApiUrl', {
      value: this.restApi.url,
      description: 'REST API URL for frontend resource lists',
      exportName: `${stackName}-ResourcesRestApiUrl`,
    });
    new cdk.CfnOutput(this, 'ResourcesRestApiKeyId', {
      value: this.apiKey.keyId,
      description: 'API Key ID (fetch value via aws apigateway get-api-key --include-value)',
      exportName: `${stackName}-ResourcesRestApiKeyId`,
    });
  }
}

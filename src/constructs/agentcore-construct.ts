import * as cdk from 'aws-cdk-lib';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as agentcore from '@aws-cdk/aws-bedrock-agentcore-alpha';
import { Platform } from 'aws-cdk-lib/aws-ecr-assets';
import { Construct } from 'constructs';
import { AgentCoreConstructProps, AgentCoreResources } from './types';

/**
 * AgentCoreConstruct deploys the Bedrock AgentCore Runtime via the alpha L2.
 * The Docker image is built from agentcore-source/ as a CDK asset (LINUX_ARM64),
 * pushed to the bootstrap ECR repository, and referenced by the Runtime resource.
 */
export class AgentCoreConstruct extends Construct implements AgentCoreResources {
  public readonly agentCoreRole: iam.Role;
  public readonly runtime: agentcore.Runtime;
  public readonly runtimeArn: string;
  public readonly runtimeInvocationUrl: string;

  constructor(scope: Construct, id: string, props: AgentCoreConstructProps) {
    super(scope, id);

    this.agentCoreRole = this.createAgentCoreRole(props);

    const artifact = agentcore.AgentRuntimeArtifact.fromAsset('./agentcore-source', {
      platform: Platform.LINUX_ARM64,
    });

    const safeStage = props.stage.replace(/-/g, '_');

    this.runtime = new agentcore.Runtime(this, 'AgentRuntime', {
      runtimeName: `EmailMarketingRuntime_${safeStage}`,
      description: 'AgentCore Runtime for AI Email Marketing System',
      executionRole: this.agentCoreRole,
      agentRuntimeArtifact: artifact,
      protocolConfiguration: agentcore.ProtocolType.AGUI,
      // Browser-direct: validate Cognito-issued access tokens at the runtime
      // boundary before any container traffic. No Lambda proxy.
      authorizerConfiguration: agentcore.RuntimeAuthorizerConfiguration.usingCognito(
        props.authResources.userPool,
        [props.authResources.spaClient],
      ),
      environmentVariables: this.buildEnvironmentVariables(props),
    });

    this.runtimeArn = this.runtime.agentRuntimeArn;
    const stackName = cdk.Stack.of(this).stackName;
    const account = cdk.Stack.of(this).account;
    // Browser POSTs here; HttpAgent in the frontend wraps it with a Bearer
    // header from oidc-client-ts. Verified format (matches AWSPricingAgent
    // working setup): plain runtimeId + accountId, NOT URL-encoded full ARN.
    this.runtimeInvocationUrl =
      `https://bedrock-agentcore.${props.region}.amazonaws.com` +
      `/runtimes/${this.runtime.agentRuntimeId}/invocations` +
      `?qualifier=DEFAULT&accountId=${account}`;

    new cdk.CfnOutput(this, 'AgentRuntimeUrl', {
      value: this.runtimeInvocationUrl,
      description: 'AgentCore Runtime invocations URL (browser-direct, JWT-authed)',
      exportName: `${stackName}-AgentRuntimeUrl`,
    });

    new cdk.CfnOutput(this, 'AgentCoreRuntimeArn', {
      value: this.runtime.agentRuntimeArn,
      description: 'AgentCore Runtime ARN',
      exportName: `${cdk.Stack.of(this).stackName}-AgentCoreRuntimeArn`,
    });

    new cdk.CfnOutput(this, 'AgentCoreRuntimeName', {
      value: this.runtime.agentRuntimeName,
      description: 'AgentCore Runtime name',
      exportName: `${cdk.Stack.of(this).stackName}-AgentCoreRuntimeName`,
    });
  }

  private createAgentCoreRole(props: AgentCoreConstructProps): iam.Role {
    const role = new iam.Role(this, 'AgentCoreRole', {
      assumedBy: new iam.ServicePrincipal('bedrock-agentcore.amazonaws.com'),
      description: 'IAM role for Amazon Bedrock AgentCore Runtime',
    });

    const region = cdk.Stack.of(this).region;
    const account = cdk.Stack.of(this).account;

    // Scope DynamoDB to the tables the agent actually reads/writes.
    // Each tableArn covers the table; `${tableArn}/*` covers GSIs/streams.
    const storage = props.storageResources;
    const dynamoTables = [
      storage.campaignTable,
      storage.segmentTable,
      storage.assetTable,
      storage.customerTable,
      storage.emailDeliveryTable,
      storage.emailTemplateMetadataTable,
      storage.customerSegmentMembershipTable,
      storage.segmentEdaCacheTable,
      storage.campaignAnalyticsCacheTable,
    ];
    const dynamoResources: string[] = [];
    for (const t of dynamoTables) {
      dynamoResources.push(t.tableArn, `${t.tableArn}/*`);
    }
    role.addToPolicy(new iam.PolicyStatement({
      actions: [
        'dynamodb:GetItem',
        'dynamodb:PutItem',
        'dynamodb:UpdateItem',
        'dynamodb:DeleteItem',
        'dynamodb:Query',
        'dynamodb:Scan',
        'dynamodb:BatchGetItem',
        'dynamodb:BatchWriteItem',
        'dynamodb:DescribeTable',
      ],
      resources: dynamoResources,
    }));

    // ListTables has no resource scope at the API level.
    role.addToPolicy(new iam.PolicyStatement({
      actions: ['dynamodb:ListTables'],
      resources: ['*'],
    }));

    // Scope S3 to the customer-data, segmentation Athena results, and
    // analytics Athena results buckets. KB resources bucket is added
    // when KB is enabled.
    const s3Buckets = [
      props.segmentationResources.customerDataBucket,
      props.segmentationResources.athenaResultsBucket,
      props.analyticsResources.athenaResultsBucket,
      props.analyticsResources.rawDataBucket,
    ];
    if (props.knowledgeBaseResources) {
      s3Buckets.push(props.knowledgeBaseResources.resourcesBucket);
    }
    const s3Resources: string[] = [];
    for (const b of s3Buckets) {
      s3Resources.push(b.bucketArn, `${b.bucketArn}/*`);
    }
    role.addToPolicy(new iam.PolicyStatement({
      actions: [
        's3:GetObject',
        's3:PutObject',
        's3:DeleteObject',
        's3:ListBucket',
        's3:GetObjectVersion',
        's3:GetBucketLocation',
        's3:ListBucketMultipartUploads',
        's3:ListMultipartUploadParts',
        's3:AbortMultipartUpload',
      ],
      resources: s3Resources,
    }));

    // EventBridge: scoped to the account's own rule namespace. The agent
    // creates rules with several dynamic prefixes (campaign-*,
    // recurring-*, segment-refresh-*, and others as features are added),
    // and enumerating every prefix here breaks scheduling whenever a new
    // one is introduced. Scoped to rule/* in this account only.
    role.addToPolicy(new iam.PolicyStatement({
      actions: [
        'events:PutRule',
        'events:DeleteRule',
        'events:PutTargets',
        'events:RemoveTargets',
        'events:DescribeRule',
        'events:ListTargetsByRule',
      ],
      resources: [
        `arn:aws:events:${region}:${account}:rule/*`,
      ],
    }));

    role.addToPolicy(new iam.PolicyStatement({
      actions: ['events:ListRules'],
      resources: ['*'],
    }));

    // SES — explicit action list instead of `ses:*`. The agent uses the
    // SESv2 API for templates + identities, plus v1 send/identity for
    // legacy paths. List/describe actions don't accept resource scoping
    // (they're account-scoped on the AWS side), so resources stays `*`.
    // Note: SES IAM action names are shared across v1 and v2 SDKs — the
    // SDK version determines wire format, not the IAM action.
    role.addToPolicy(new iam.PolicyStatement({
      actions: [
        // Send (v1 + v2)
        'ses:SendEmail',
        'ses:SendRawEmail',
        'ses:SendTemplatedEmail',
        'ses:SendBulkTemplatedEmail',
        'ses:SendBulkEmail',
        // Email templates — SESv2 (used by email_template_skill)
        'ses:CreateEmailTemplate',
        'ses:DeleteEmailTemplate',
        'ses:GetEmailTemplate',
        'ses:ListEmailTemplates',
        'ses:UpdateEmailTemplate',
        // Email templates — v1 (legacy path; harmless to keep)
        'ses:CreateTemplate',
        'ses:DeleteTemplate',
        'ses:GetTemplate',
        'ses:ListTemplates',
        'ses:UpdateTemplate',
        // Identities — SESv2 (used by campaign_management/validation)
        'ses:GetEmailIdentity',
        'ses:ListEmailIdentities',
        // Identities — v1 (used by identities_resolver Lambda; covered
        // separately by the resolver's own role, but agent may also
        // need these for legacy paths)
        'ses:GetIdentityVerificationAttributes',
        'ses:ListIdentities',
        // Configuration sets / event destinations / suppression list
        'ses:GetConfigurationSet',
        'ses:GetConfigurationSetEventDestinations',
        'ses:DescribeConfigurationSet',
        'ses:ListConfigurationSets',
        'ses:GetSuppressedDestination',
        'ses:ListSuppressedDestinations',
        'ses:PutSuppressedDestination',
        // Account-level reads
        'ses:GetSendStatistics',
        'ses:GetSendQuota',
        'ses:GetAccountSendingEnabled',
        'ses:GetAccount',
      ],
      resources: ['*'],
    }));

    // Athena — list/describe actions can't be resource-scoped, so split
    // into a workgroup-scoped statement for execution actions and a
    // `*`-scoped statement for the list/describe-only actions.
    const analyticsWorkgroupArn =
      `arn:aws:athena:${region}:${account}:workgroup/${props.analyticsResources.workGroup.name!}`;
    const segmentationWorkgroupArn =
      `arn:aws:athena:${region}:${account}:workgroup/${props.segmentationResources.athenaWorkGroup.name!}`;
    role.addToPolicy(new iam.PolicyStatement({
      actions: [
        'athena:StartQueryExecution',
        'athena:GetQueryExecution',
        'athena:GetQueryResults',
        'athena:StopQueryExecution',
        'athena:ListQueryExecutions',
        'athena:GetWorkGroup',
      ],
      resources: [analyticsWorkgroupArn, segmentationWorkgroupArn],
    }));
    role.addToPolicy(new iam.PolicyStatement({
      actions: [
        // Catalog/workgroup discovery — no resource scoping available.
        'athena:ListWorkGroups',
        'athena:GetDataCatalog',
        'athena:ListDataCatalogs',
      ],
      resources: ['*'],
    }));

    role.addToPolicy(new iam.PolicyStatement({
      actions: [
        'glue:GetDatabase',
        'glue:GetDatabases',
        'glue:GetTable',
        'glue:GetTables',
        'glue:GetPartitions',
        'glue:GetPartition',
        'glue:CreateDatabase',
        'glue:CreateTable',
        'glue:UpdateTable',
        'glue:BatchCreatePartition',
        'glue:BatchDeletePartition',
      ],
      resources: ['*'],
    }));

    // Bedrock — InvokeModel against any foundation model the agent picks
    // (Sonnet/Haiku/Titan-embed dynamically), Retrieve against the KB,
    // ApplyGuardrail against any guardrail. Resource scoping would
    // require enumerating every model + KB + guardrail ARN and would
    // break whenever a new skill adds a model. Keep `*`; trust IAM
    // assume-role boundary + Bedrock's per-model access controls.
    role.addToPolicy(new iam.PolicyStatement({
      actions: [
        'bedrock:InvokeModel',
        'bedrock:InvokeModelWithResponseStream',
        // For KB hybrid search via search_* skill tools. No-op when KB
        // disabled (skills don't register search_* without KB env vars).
        'bedrock:Retrieve',
        'bedrock:RetrieveAndGenerate',
        // Model-attached guardrail: Strands' BedrockModel calls Converse
        // with `guardrailConfig`, which the service handles inline.
        // ApplyGuardrail is here for future skill-side OUTPUT checks
        // (e.g. pre-send email body validation) — harmless to include
        // now and avoids a second IAM round-trip later.
        'bedrock:ApplyGuardrail',
      ],
      resources: ['*'],
    }));

    // CloudWatch Logs — AgentCore Runtime creates its own log groups
    // dynamically per session/agent, so the log-group ARN isn't known
    // at deploy time. PutLogEvents requires the matching ARN, which
    // ends up at `*` in practice for agent runtimes.
    role.addToPolicy(new iam.PolicyStatement({
      actions: [
        'logs:CreateLogGroup',
        'logs:CreateLogStream',
        'logs:PutLogEvents',
        'logs:DescribeLogGroups',
        'logs:DescribeLogStreams',
      ],
      resources: ['*'],
    }));

    role.addToPolicy(new iam.PolicyStatement({
      actions: [
        'xray:PutTraceSegments',
        'xray:PutTelemetryRecords',
        'xray:GetSamplingRules',
        'xray:GetSamplingTargets',
        'xray:GetSamplingStatisticSummaries',
      ],
      resources: ['*'],
    }));

    role.addToPolicy(new iam.PolicyStatement({
      actions: [
        'lambda:InvokeFunction',
        'lambda:InvokeAsync',
        'lambda:GetFunction',
      ],
      resources: [
        `arn:aws:lambda:${cdk.Stack.of(this).region}:${cdk.Stack.of(this).account}:function:campaign-executor-*`,
      ],
    }));

    // Firehose — scoped to the analytics delivery stream owned by this
    // stack. The agent emits SES analytics events here.
    role.addToPolicy(new iam.PolicyStatement({
      actions: [
        'firehose:PutRecord',
        'firehose:PutRecordBatch',
        'firehose:DescribeDeliveryStream',
      ],
      resources: [
        `arn:aws:firehose:${region}:${account}:deliverystream/${props.analyticsResources.deliveryStream.deliveryStreamName!}`,
      ],
    }));

    return role;
  }

  private buildEnvironmentVariables(props: AgentCoreConstructProps): { [key: string]: string } {
    const kb = props.knowledgeBaseResources;
    const env: { [key: string]: string } = {
      ENVIRONMENT: props.stage,
      STAGE: props.stage,
      LOG_LEVEL: 'INFO',
      AWS_REGION: props.region,

      CAMPAIGN_TABLE_NAME: props.storageResources.campaignTable.tableName,
      SEGMENT_TABLE_NAME: props.storageResources.segmentTable.tableName,
      ASSET_TABLE_NAME: props.storageResources.assetTable.tableName,
      CUSTOMER_TABLE_NAME: props.storageResources.customerTable.tableName,
      EMAIL_DELIVERY_TABLE_NAME: props.storageResources.emailDeliveryTable.tableName,
      EMAIL_TEMPLATE_METADATA_TABLE_NAME: props.storageResources.emailTemplateMetadataTable.tableName,
      CUSTOMER_SEGMENT_MEMBERSHIP_TABLE_NAME: props.storageResources.customerSegmentMembershipTable.tableName,
      SEGMENT_EDA_CACHE_TABLE_NAME: props.storageResources.segmentEdaCacheTable.tableName,
      CAMPAIGN_ANALYTICS_CACHE_TABLE_NAME: props.storageResources.campaignAnalyticsCacheTable.tableName,

      CUSTOMER_DATA_BUCKET_NAME: props.segmentationResources.customerDataBucket.bucketName,
      ATHENA_RESULTS_BUCKET_NAME: props.segmentationResources.athenaResultsBucket.bucketName,
      GLUE_DATABASE_NAME: props.segmentationResources.glueDatabase.ref,
      ATHENA_WORKGROUP_NAME: props.segmentationResources.athenaWorkGroup.ref,

      SesGlueDatabaseName: props.analyticsResources.glueDatabase.ref,
      SesAthenaWorkGroupName: props.analyticsResources.workGroup.ref,
      SesAthenaResultsBucketName: props.analyticsResources.athenaResultsBucket.bucketName,
      SesFirehoseDeliveryStreamName: props.analyticsResources.deliveryStream.ref,

      CAMPAIGN_EXECUTOR_FUNCTION_ARN: `arn:aws:lambda:${props.region}:${cdk.Stack.of(this).account}:function:campaign-executor-${props.stage}`,
      CAMPAIGN_EXECUTOR_FUNCTION_NAME: `campaign-executor-${props.stage}`,
      // AGENT_MODEL is intentionally NOT set here — agents/config.py owns
      // the model id (DEFAULT_MODEL). Setting it in two places risks drift
      // on a model swap. Set the env var only if you need to override the
      // baked-in default for a specific deploy.
    };

    // Only set when KB is enabled — skills sniff for these to decide
    // whether to register the `search_*` tools at all.
    if (kb) {
      env.KNOWLEDGE_BASE_ID = kb.knowledgeBaseId;
      env.KB_DATA_SOURCE_ID = kb.dataSourceId;
      env.KB_RESOURCES_BUCKET = kb.resourcesBucket.bucketName;
    }

    // Optional — only set when GuardrailsConstruct is wired. The Python
    // model factory checks for these and falls back to an unguarded
    // BedrockModel when absent (keeps local/dev deploys working).
    const gr = props.guardrailsResources;
    if (gr) {
      env.GUARDRAIL_ID = gr.guardrailId;
      env.GUARDRAIL_VERSION = gr.guardrailVersion;
    }

    return env;
  }
}

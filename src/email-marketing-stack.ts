import * as cdk from 'aws-cdk-lib';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as ses from 'aws-cdk-lib/aws-ses';
import * as glue from 'aws-cdk-lib/aws-glue';
import * as athena from 'aws-cdk-lib/aws-athena';
import * as firehose from 'aws-cdk-lib/aws-kinesisfirehose';
import { Construct } from 'constructs';
import {
  StorageConstruct,
  AnalyticsConstruct,
  SegmentationConstruct,
  AuthConstruct,
  AgentCoreConstruct,
  CampaignExecutorConstruct,
  CustomerSyncConstruct,
  IcebergSyncConstruct,
  ResourcesRestConstruct,
  SegmentRefreshConstruct,
  KnowledgeBaseConstruct,
  KbSyncConstruct,
  GuardrailsConstruct,
  WafConstruct,
  EdgeApiConstruct,
  SpaHostingConstruct
} from './constructs';
import * as fs from 'fs';
import * as path from 'path';

export interface EmailMarketingStackProps extends cdk.StackProps {
  stage: string;
}

export class EmailMarketingStack extends cdk.Stack {
  // Maintain all existing public properties for backward compatibility
  public campaignTable: dynamodb.Table;
  public segmentTable: dynamodb.Table;
  public assetTable: dynamodb.Table;
  public customerTable: dynamodb.Table;

  // Enhanced tables for multi-skill architecture
  public emailDeliveryTable: dynamodb.Table;
  public emailTemplateMetadataTable: dynamodb.Table;
  public customerSegmentMembershipTable: dynamodb.Table;

  // SES analytics pipeline resources
  public rawDataBucket: s3.Bucket;
  public athenaResultsBucket: s3.Bucket;
  public glueDatabase: glue.CfnDatabase;
  public workGroup: athena.CfnWorkGroup;
  public deliveryStream: firehose.CfnDeliveryStream;
  public sesEventDestination: ses.CfnConfigurationSetEventDestination;

  public agentCoreRole: iam.Role;

  // Campaign execution resources
  public campaignExecutorFunction: lambda.Function;
  public executorRole: iam.Role;

  // Modular constructs
  private readonly storageConstruct: StorageConstruct;
  private readonly analyticsConstruct: AnalyticsConstruct;
  private readonly segmentationConstruct: SegmentationConstruct;
  private readonly customerSyncConstruct: CustomerSyncConstruct;
  private readonly icebergSyncConstruct: IcebergSyncConstruct;
  private readonly authConstruct: AuthConstruct;
  private readonly agentCoreConstruct: AgentCoreConstruct;
  private readonly campaignExecutorConstruct: CampaignExecutorConstruct;
  private readonly resourcesRestConstruct: ResourcesRestConstruct;
  private readonly segmentRefreshConstruct: SegmentRefreshConstruct;
  // Optional — gated by `enableKnowledgeBase` CDK context. Absent on
  // dev/lower-cost deploys; see docs/v2/04-kb-resource-search.md.
  private readonly knowledgeBaseConstruct?: KnowledgeBaseConstruct;
  private readonly kbSyncConstruct?: KbSyncConstruct;
  private readonly guardrailsConstruct: GuardrailsConstruct;
  private readonly wafConstruct: WafConstruct;
  private readonly edgeApiConstruct: EdgeApiConstruct;
  private readonly spaHostingConstruct: SpaHostingConstruct;

  private readonly stage: string;

  constructor(scope: Construct, id: string, props: EmailMarketingStackProps) {
    super(scope, id, props);

    this.stage = props.stage;

    // Instantiate constructs in correct dependency order
    // 1. Storage construct (no dependencies)
    this.storageConstruct = new StorageConstruct(this, 'Storage', {
      stage: this.stage,
      region: this.region
    });

    // 2. Analytics construct (no dependencies)
    this.analyticsConstruct = new AnalyticsConstruct(this, 'Analytics', {
      stage: this.stage,
      region: this.region,
      sesConfigurationSetName: this.getSesConfigurationSetName()
    });

    // 3. Segmentation construct (depends on storage)
    this.segmentationConstruct = new SegmentationConstruct(this, 'Segmentation', {
      stage: this.stage,
      region: this.region,
      customerTable: this.storageConstruct.customerTable
    });

    // 4. Customer Sync construct (depends on storage and segmentation)
    this.customerSyncConstruct = new CustomerSyncConstruct(this, 'CustomerSync', {
      stage: this.stage,
      region: this.region,
      customerTable: this.storageConstruct.customerTable,
      customerDataBucket: this.segmentationConstruct.customerDataBucket
    });

    // 4b. Iceberg Sync construct (NEW - bi-directional sync for Iceberg)
    this.icebergSyncConstruct = new IcebergSyncConstruct(this, 'IcebergSync', {
      stage: this.stage,
      region: this.region,
      customerTable: this.storageConstruct.customerTable,
      customerDataBucket: this.segmentationConstruct.customerDataBucket,
      athenaResultsBucket: this.segmentationConstruct.athenaResultsBucket,
      glueDatabaseName: this.segmentationConstruct.glueDatabase.ref,
      athenaWorkgroupName: this.segmentationConstruct.athenaWorkGroup.ref
    });

    // 4c. SPA hosting (S3 + CloudFront with OAC). Lives before Auth so
    // the prod URL can flow into the Cognito SPA client's callbackUrls
    // — without that the user can't sign in from the production app.
    // The bucket is empty until `make deploy-frontend` syncs the Vite
    // build; CloudFront serves index.html for any unknown path so the
    // client-side router owns deep links.
    this.spaHostingConstruct = new SpaHostingConstruct(this, 'SpaHosting', {
      stage: this.stage,
      region: this.region,
    });

    // 5a. Auth construct (Cognito User Pool + Hosted UI + PKCE SPA client).
    // AgentCore consumes the issuer URL via customJwtAuthorizer (wired in
    // the next commit); the SPA client id flows to the frontend via
    // setup-env.sh.
    //
    // callbackUrls / logoutUrls include localhost (dev workflow) AND the
    // SPA's CloudFront domain (prod). Cognito requires every redirect
    // URL to be pre-registered; missing the prod URL here surfaces as
    // "redirect_mismatch" in the Hosted UI.
    this.authConstruct = new AuthConstruct(this, 'Auth', {
      stage: this.stage,
      region: this.region,
      callbackUrls: [
        'http://localhost:5173/callback',
        `${this.spaHostingConstruct.spaUrl}/callback`,
      ],
      logoutUrls: [
        'http://localhost:5173',
        this.spaHostingConstruct.spaUrl,
      ],
    });

    // 5a-bis. Knowledge Base (optional). Gated on the `enableKnowledgeBase`
    // CDK context flag — `cdk deploy -c enableKnowledgeBase=true`. When
    // absent, no OSS / KB / S3-sync infra is provisioned and the agent
    // surface omits `search_*` tools (skills detect missing env vars).
    // Default OFF: OSS vector floor is ~$350/mo idle.
    const enableKnowledgeBase = this.node.tryGetContext('enableKnowledgeBase') === true
      || this.node.tryGetContext('enableKnowledgeBase') === 'true';
    if (enableKnowledgeBase) {
      this.knowledgeBaseConstruct = new KnowledgeBaseConstruct(this, 'KnowledgeBase', {
        stage: this.stage,
        region: this.region,
      });

      // KB sync pipeline (DDB streams → S3 → SQS → StartIngestionJob).
      // Only meaningful when KB itself exists, so it's gated on the
      // same flag.
      this.kbSyncConstruct = new KbSyncConstruct(this, 'KbSync', {
        stage: this.stage,
        region: this.region,
        storageResources: this.storageConstruct,
        knowledgeBase: this.knowledgeBaseConstruct,
      });
    }

    // 5a-ter. Bedrock Guardrails. Model-attached on every BedrockModel
    // — the runtime reads GUARDRAIL_ID + GUARDRAIL_VERSION from env and
    // the Python factory wires them into Strands' BedrockModel. Scope
    // (per docs/v2/08-guardrails.md): content filters HIGH on hate /
    // sexual / insults / violence / misconduct + prompt-attack HIGH on
    // input. NO PII filters — agents legitimately operate on customer
    // contact data; PII redaction would break the core flows.
    this.guardrailsConstruct = new GuardrailsConstruct(this, 'Guardrails', {
      stage: this.stage,
      region: this.region,
    });

    // 5b. AgentCore construct (depends on all other constructs).
    // authResources is required: customJwtAuthorizer is wired against the
    // Cognito User Pool issuer so the runtime rejects unauthenticated
    // requests at the boundary, before any container traffic.
    this.agentCoreConstruct = new AgentCoreConstruct(this, 'AgentCore', {
      stage: this.stage,
      region: this.region,
      storageResources: this.storageConstruct,
      analyticsResources: this.analyticsConstruct,
      segmentationResources: this.segmentationConstruct,
      authResources: this.authConstruct,
      knowledgeBaseResources: this.knowledgeBaseConstruct,
      guardrailsResources: this.guardrailsConstruct,
    });

    // 5b-bis. WAF (CLOUDFRONT-scoped). Sits in front of the API edge
    // distribution. Managed common rule set + known-bad-inputs + IP
    // reputation + 2000 req/5min per-IP rate limit. See
    // docs/v2/09-waf-and-prod-hardening.md.
    this.wafConstruct = new WafConstruct(this, 'Waf', {
      stage: this.stage,
      region: this.region,
    });

    // 5b-ter. CloudFront in front of AgentCore. Strips Host so the
    // origin's hostname reaches AgentCore (validated server-side),
    // forwards Authorization + session-id, never caches (SSE). 120s
    // origin response timeout — the CloudFront ceiling without a
    // service-quota request; covers most agent turns. CORS allows the
    // SPA's CloudFront domain plus localhost.
    this.edgeApiConstruct = new EdgeApiConstruct(this, 'EdgeApi', {
      stage: this.stage,
      region: this.region,
      agentcoreRegion: this.region,
      spaOrigins: [
        'http://localhost:5173',
        this.spaHostingConstruct.spaUrl,
      ],
      wafResources: this.wafConstruct,
    });

    // 5c. REST API for side-panel resource lists (campaigns/segments/
    // templates). Lifted out of the deleted WebSocket stack; gated by
    // x-api-key like V1. Step 6 will rewire these reads through AGUI
    // tools so we can drop the API key entirely.
    //
    // Segment refresh runs first because ResourcesRestConstruct needs a
    // ref to the per-segment refresh Lambda (manual "Refresh now" button
    // hits the same code path as the hourly scheduler).
    this.segmentRefreshConstruct = new SegmentRefreshConstruct(this, 'SegmentRefresh', {
      stage: this.stage,
      region: this.region,
      segmentTable: this.storageConstruct.segmentTable,
      customerSegmentMembershipTable: this.storageConstruct.customerSegmentMembershipTable,
      athenaResultsBucket: this.segmentationConstruct.athenaResultsBucket,
      customerDataBucket: this.segmentationConstruct.customerDataBucket,
      glueDatabaseName: this.segmentationConstruct.glueDatabase.ref,
      athenaWorkgroupName: this.segmentationConstruct.athenaWorkGroup.ref,
    });

    this.resourcesRestConstruct = new ResourcesRestConstruct(this, 'ResourcesRest', {
      stage: this.stage,
      region: this.region,
      campaignTable: this.storageConstruct.campaignTable,
      segmentTable: this.storageConstruct.segmentTable,
      assetTable: this.storageConstruct.assetTable,
      emailTemplateMetadataTable: this.storageConstruct.emailTemplateMetadataTable,
      customerSegmentMembershipTable: this.storageConstruct.customerSegmentMembershipTable,
      segmentEdaCacheTable: this.storageConstruct.segmentEdaCacheTable,
      campaignAnalyticsCacheTable: this.storageConstruct.campaignAnalyticsCacheTable,
      segmentRefreshFunction: this.segmentRefreshConstruct.segmentRefreshFunction,
      // Customers list reads from Iceberg via Athena.
      glueDatabaseName: this.segmentationConstruct.glueDatabase.ref,
      athenaWorkgroupName: this.segmentationConstruct.athenaWorkGroup.ref,
      athenaResultsBucket: this.segmentationConstruct.athenaResultsBucket,
      customerDataBucket: this.segmentationConstruct.customerDataBucket
    });

    // 6. Campaign Executor construct (depends on all other constructs)
    this.campaignExecutorConstruct = new CampaignExecutorConstruct(this, 'CampaignExecutor', {
      stage: this.stage,
      region: this.region,
      campaignTable: this.storageConstruct.campaignTable,
      segmentTable: this.storageConstruct.segmentTable,
      customerTable: this.storageConstruct.customerTable,
      customerSegmentMembershipTable: this.storageConstruct.customerSegmentMembershipTable,
      emailDeliveryTable: this.storageConstruct.emailDeliveryTable,
      emailTemplateMetadataTable: this.storageConstruct.emailTemplateMetadataTable
    });

    // Expose resources through public properties for backward compatibility
    this.exposeConstructResources();

    // Create CloudFormation outputs
    this.createOutputs();
  }

  /**
   * Get SES configuration set name from cdk_config.json
   */
  private getSesConfigurationSetName(): string {
    try {
      const configPath = path.join(__dirname, '..', 'cdk_config.json');
      if (fs.existsSync(configPath)) {
        const config = JSON.parse(fs.readFileSync(configPath, 'utf8'));
        if (config.sesConfigurationSetName) {
          return config.sesConfigurationSetName;
        }
      }
    } catch (error) {
      console.warn('Could not load cdk_config.json, using default configuration set name');
    }
    return `email-marketing-${this.stage}`;
  }

  /**
   * Expose construct resources through public properties for backward compatibility
   */
  private exposeConstructResources(): void {
    // Storage resources
    this.campaignTable = this.storageConstruct.campaignTable;
    this.segmentTable = this.storageConstruct.segmentTable;
    this.assetTable = this.storageConstruct.assetTable;
    this.customerTable = this.storageConstruct.customerTable;
    this.emailDeliveryTable = this.storageConstruct.emailDeliveryTable;
    this.emailTemplateMetadataTable = this.storageConstruct.emailTemplateMetadataTable;
    this.customerSegmentMembershipTable = this.storageConstruct.customerSegmentMembershipTable;

    // Analytics resources
    this.rawDataBucket = this.analyticsConstruct.rawDataBucket;
    this.athenaResultsBucket = this.analyticsConstruct.athenaResultsBucket;
    this.glueDatabase = this.analyticsConstruct.glueDatabase;
    this.workGroup = this.analyticsConstruct.workGroup;
    this.deliveryStream = this.analyticsConstruct.deliveryStream;
    this.sesEventDestination = this.analyticsConstruct.sesEventDestination;

    // AgentCore resources
    this.agentCoreRole = this.agentCoreConstruct.agentCoreRole;

    // Campaign Executor resources
    this.campaignExecutorFunction = this.campaignExecutorConstruct.campaignExecutorFunction;
    this.executorRole = this.campaignExecutorConstruct.executorRole;
  }

  private createOutputs(): void {
    // DynamoDB table outputs
    new cdk.CfnOutput(this, 'CampaignTableName', {
      value: this.campaignTable.tableName,
      description: 'DynamoDB table name for campaigns',
      exportName: `${this.stackName}-CampaignTableName`,
    });

    new cdk.CfnOutput(this, 'SegmentTableName', {
      value: this.segmentTable.tableName,
      description: 'DynamoDB table name for segments',
      exportName: `${this.stackName}-SegmentTableName`,
    });

    new cdk.CfnOutput(this, 'AssetTableName', {
      value: this.assetTable.tableName,
      description: 'DynamoDB table name for assets',
      exportName: `${this.stackName}-AssetTableName`,
    });

    new cdk.CfnOutput(this, 'CustomerTableName', {
      value: this.customerTable.tableName,
      description: 'DynamoDB table name for customers',
      exportName: `${this.stackName}-CustomerTableName`,
    });

    new cdk.CfnOutput(this, 'EmailDeliveryTableName', {
      value: this.emailDeliveryTable.tableName,
      description: 'DynamoDB table name for email delivery tracking',
      exportName: `${this.stackName}-EmailDeliveryTableName`,
    });

    new cdk.CfnOutput(this, 'CustomerSegmentMembershipTableName', {
      value: this.customerSegmentMembershipTable.tableName,
      description: 'DynamoDB table name for customer-segment membership',
      exportName: `${this.stackName}-CustomerSegmentMembershipTableName`,
    });

    new cdk.CfnOutput(this, 'EmailTemplateMetadataTableName', {
      value: this.emailTemplateMetadataTable.tableName,
      description: 'DynamoDB table name for email template metadata (identity decoupled from SES)',
      exportName: `${this.stackName}-EmailTemplateMetadataTableName`,
    });

    // SES Analytics Pipeline outputs
    new cdk.CfnOutput(this, 'SesRawDataBucketName', {
      value: this.rawDataBucket.bucketName,
      description: 'S3 bucket name for raw SES events',
      exportName: `${this.stackName}-SesRawDataBucketName`,
    });

    new cdk.CfnOutput(this, 'SesAthenaResultsBucketName', {
      value: this.athenaResultsBucket.bucketName,
      description: 'S3 bucket name for SES analytics Athena query results',
      exportName: `${this.stackName}-SesAthenaResultsBucketName`,
    });

    new cdk.CfnOutput(this, 'SesGlueDatabaseName', {
      value: this.glueDatabase.ref,
      description: 'Glue database name for SES analytics',
      exportName: `${this.stackName}-SesGlueDatabaseName`,
    });

    new cdk.CfnOutput(this, 'SesAthenaWorkGroupName', {
      value: this.workGroup.ref,
      description: 'Athena workgroup name for SES analytics queries',
      exportName: `${this.stackName}-SesAthenaWorkGroupName`,
    });

    new cdk.CfnOutput(this, 'SesFirehoseDeliveryStreamName', {
      value: this.deliveryStream.ref,
      description: 'Kinesis Firehose delivery stream name for SES events',
      exportName: `${this.stackName}-SesFirehoseDeliveryStreamName`,
    });

    new cdk.CfnOutput(this, 'SesFirehoseDeliveryStreamArn', {
      value: this.deliveryStream.attrArn,
      description: 'Kinesis Firehose delivery stream ARN for SES events',
      exportName: `${this.stackName}-SesFirehoseDeliveryStreamArn`,
    });

    // IAM role output
    new cdk.CfnOutput(this, 'AgentCoreRoleArn', {
      value: this.agentCoreRole.roleArn,
      description: 'IAM role ARN for AgentCore Runtime',
      exportName: `${this.stackName}-AgentCoreRoleArn`,
    });

    // Segmentation construct outputs
    new cdk.CfnOutput(this, 'CustomerDataBucketName', {
      value: this.segmentationConstruct.customerDataBucket.bucketName,
      description: 'S3 bucket name for customer data storage',
      exportName: `${this.stackName}-CustomerDataBucketName`,
    });

    new cdk.CfnOutput(this, 'AthenaResultsBucketName', {
      value: this.segmentationConstruct.athenaResultsBucket.bucketName,
      description: 'S3 bucket name for Athena query results',
      exportName: `${this.stackName}-AthenaResultsBucketName`,
    });

    new cdk.CfnOutput(this, 'GlueDatabaseName', {
      value: this.segmentationConstruct.glueDatabase.ref,
      description: 'Glue database name for customer analytics',
      exportName: `${this.stackName}-GlueDatabaseName`,
    });

    new cdk.CfnOutput(this, 'AthenaWorkgroupName', {
      value: this.segmentationConstruct.athenaWorkGroup.ref,
      description: 'Athena workgroup name for segmentation queries',
      exportName: `${this.stackName}-AthenaWorkgroupName`,
    });

    // Campaign Executor outputs (kept for reference, but not exported)
    new cdk.CfnOutput(this, 'CampaignExecutorFunctionName', {
      value: this.campaignExecutorFunction.functionName,
      description: 'Lambda function name for campaign execution',
    });

    // SES Configuration Set name (from config file)
    new cdk.CfnOutput(this, 'SESConfigurationSetName', {
      value: this.getSesConfigurationSetName(),
      description: 'SES Configuration Set name for email sending (from cdk_config.json)',
      exportName: `${this.stackName}-SESConfigurationSetName`,
    });
  }
}

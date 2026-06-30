import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as glue from 'aws-cdk-lib/aws-glue';
import * as athena from 'aws-cdk-lib/aws-athena';
import * as firehose from 'aws-cdk-lib/aws-kinesisfirehose';
import * as ses from 'aws-cdk-lib/aws-ses';
import * as cognito from 'aws-cdk-lib/aws-cognito';
import * as bedrock from 'aws-cdk-lib/aws-bedrock';
import * as oss from 'aws-cdk-lib/aws-opensearchserverless';

/**
 * Base props interface for all constructs
 */
export interface BaseConstructProps {
  stage: string;
  region: string;
}

/**
 * Storage resources exported by StorageConstruct
 */
export interface StorageResources {
  campaignTable: dynamodb.Table;
  segmentTable: dynamodb.Table;
  assetTable: dynamodb.Table;
  customerTable: dynamodb.Table;
  emailDeliveryTable: dynamodb.Table;
  emailTemplateMetadataTable: dynamodb.Table;
  customerSegmentMembershipTable: dynamodb.Table;
  segmentEdaCacheTable: dynamodb.Table;
  campaignAnalyticsCacheTable: dynamodb.Table;
}

/**
 * Analytics resources exported by AnalyticsConstruct
 */
export interface AnalyticsResources {
  rawDataBucket: s3.Bucket;
  athenaResultsBucket: s3.Bucket;
  glueDatabase: glue.CfnDatabase;
  workGroup: athena.CfnWorkGroup;
  deliveryStream: firehose.CfnDeliveryStream;
  sesEventDestination: ses.CfnConfigurationSetEventDestination;
}

/**
 * Segmentation resources exported by SegmentationConstruct
 */
export interface SegmentationResources {
  customerDataBucket: s3.Bucket;
  athenaResultsBucket: s3.Bucket;
  glueDatabase: glue.CfnDatabase;
  customerTable: glue.CfnTable;
  athenaWorkGroup: athena.CfnWorkGroup;
}

/**
 * AgentCore resources exported by AgentCoreConstruct
 */
export interface AgentCoreResources {
  agentCoreRole: iam.Role;
  runtimeArn: string;
  runtimeInvocationUrl: string;
}

/**
 * Props for StorageConstruct
 */
export interface StorageConstructProps extends BaseConstructProps {}

/**
 * Props for AnalyticsConstruct
 */
export interface AnalyticsConstructProps extends BaseConstructProps {
  sesConfigurationSetName: string;
}

/**
 * Props for SegmentationConstruct
 */
export interface SegmentationConstructProps extends BaseConstructProps {
  customerTable: dynamodb.Table;
}

/**
 * Auth resources exported by AuthConstruct
 */
export interface AuthResources {
  userPool: cognito.UserPool;
  userPoolDomain: cognito.UserPoolDomain;
  spaClient: cognito.UserPoolClient;
  cognitoDomainUrl: string;
  issuerUrl: string;
  discoveryUrl: string;
}

/**
 * Props for AuthConstruct
 */
export interface AuthConstructProps extends BaseConstructProps {
  callbackUrls: string[];
  logoutUrls: string[];
}

/**
 * Props for AgentCoreConstruct
 */
export interface AgentCoreConstructProps extends BaseConstructProps {
  storageResources: StorageResources;
  analyticsResources: AnalyticsResources;
  segmentationResources: SegmentationResources;
  authResources: AuthResources;
  // Optional — only present when `enableKnowledgeBase=true`. When absent,
  // skills detect missing KNOWLEDGE_BASE_ID and omit `search_*` tools.
  knowledgeBaseResources?: KnowledgeBaseResources;
  // Bedrock Guardrail attached to every agent BedrockModel. Optional so
  // local/dev deploys can opt out; when absent the runtime env omits
  // GUARDRAIL_ID and the Python factory falls back to an unguarded model.
  guardrailsResources?: GuardrailsResources;
}

/**
 * Bedrock Guardrails resources. Attached to every BedrockModel via the
 * model-attached path; the runtime reads GUARDRAIL_ID + GUARDRAIL_VERSION
 * from env. See docs/v2/08-guardrails.md.
 */
export interface GuardrailsResources {
  guardrail: bedrock.CfnGuardrail;
  guardrailId: string;
  guardrailVersion: string;
}

/**
 * WAF resources used by edge CloudFront distributions. Single ACL
 * shared across distributions (currently just the API edge — SPA bucket
 * is served public-static via OAC and doesn't need WAF). See
 * docs/v2/09-waf-and-prod-hardening.md.
 */
export interface WafResources {
  webAclArn: string;
}

/**
 * Knowledge Base resources exported by KnowledgeBaseConstruct.
 *
 * Only present when the `enableKnowledgeBase` CDK context flag is true —
 * see [docs/v2/04-kb-resource-search.md] for the gating contract. Skills
 * detect missing KNOWLEDGE_BASE_ID env vars and omit `search_*` tools
 * entirely; consumers should treat this interface as optional.
 */
export interface KnowledgeBaseResources {
  knowledgeBase: bedrock.CfnKnowledgeBase;
  dataSource: bedrock.CfnDataSource;
  collection: oss.CfnCollection;
  resourcesBucket: s3.Bucket;
  knowledgeBaseId: string;
  dataSourceId: string;
}

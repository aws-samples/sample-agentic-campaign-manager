import * as cdk from 'aws-cdk-lib';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import { Construct } from 'constructs';
import { StorageConstructProps, StorageResources } from './types';

/**
 * StorageConstruct manages all DynamoDB tables for the email marketing system
 * 
 * This construct creates and configures:
 * - Campaign Table (updated schema without user_id dependency)
 * - Segment Table (new schema for batch processing)
 * - Asset Table
 * - Customer Table
 * - Email Delivery Table
 */
export class StorageConstruct extends Construct implements StorageResources {
  public readonly campaignTable: dynamodb.Table;
  public readonly segmentTable: dynamodb.Table;
  public readonly assetTable: dynamodb.Table;
  public readonly customerTable: dynamodb.Table;
  public readonly emailDeliveryTable: dynamodb.Table;
  public readonly emailTemplateMetadataTable: dynamodb.Table;
  public readonly customerSegmentMembershipTable: dynamodb.Table;
  public readonly segmentEdaCacheTable: dynamodb.Table;
  public readonly campaignAnalyticsCacheTable: dynamodb.Table;

  constructor(scope: Construct, id: string, props: StorageConstructProps) {
    super(scope, id);

    // Create all DynamoDB tables
    this.campaignTable = this.createCampaignTable(props.stage);
    // PHASE 2: Restore segment table with new GSI structure
    this.segmentTable = this.createSegmentTable(props.stage);
    this.assetTable = this.createAssetTable(props.stage);
    this.customerTable = this.createCustomerTable(props.stage);
    this.emailDeliveryTable = this.createEmailDeliveryTable(props.stage);
    this.emailTemplateMetadataTable = this.createEmailTemplateMetadataTable(props.stage);
    this.customerSegmentMembershipTable = this.createCustomerSegmentMembershipTable(props.stage);
    this.segmentEdaCacheTable = this.createSegmentEdaCacheTable(props.stage);
    this.campaignAnalyticsCacheTable = this.createCampaignAnalyticsCacheTable(props.stage);
  }

  private createCampaignTable(stage: string): dynamodb.Table {
    const table = new dynamodb.Table(this, 'CampaignTable', {
      partitionKey: {
        name: 'campaign_id',
        type: dynamodb.AttributeType.STRING
      },
      billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      removalPolicy: stage === 'prod' ? cdk.RemovalPolicy.RETAIN : cdk.RemovalPolicy.DESTROY,
      stream: dynamodb.StreamViewType.NEW_AND_OLD_IMAGES,
      timeToLiveAttribute: 'ttl',
      encryption: dynamodb.TableEncryption.AWS_MANAGED,
    });

    // GSI for efficient querying by status and creation date
    table.addGlobalSecondaryIndex({
      indexName: 'status-created-index',
      partitionKey: {
        name: 'status',
        type: dynamodb.AttributeType.STRING
      },
      sortKey: {
        name: 'created_date',
        type: dynamodb.AttributeType.STRING
      }
    });

    // GSI for campaign name searches
    table.addGlobalSecondaryIndex({
      indexName: 'name-index',
      partitionKey: {
        name: 'name',
        type: dynamodb.AttributeType.STRING
      }
    });

    return table;
  }

  private createSegmentTable(stage: string): dynamodb.Table {
    const table = new dynamodb.Table(this, 'SegmentTable', {
      partitionKey: {
        name: 'segment_id',
        type: dynamodb.AttributeType.STRING
      },
      billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      removalPolicy: stage === 'prod' ? cdk.RemovalPolicy.RETAIN : cdk.RemovalPolicy.DESTROY,
      // KB sync Lambda subscribes to this stream — see kb-sync/handler.py.
      stream: dynamodb.StreamViewType.NEW_AND_OLD_IMAGES,
      timeToLiveAttribute: 'ttl',
      encryption: dynamodb.TableEncryption.AWS_MANAGED,
    });

    // GSI 1: Query segments by status and name (most common pattern)
    // Enables: "Show me all active segments", "Find segment by name within status"
    table.addGlobalSecondaryIndex({
      indexName: 'status-name-index',
      partitionKey: {
        name: 'status',
        type: dynamodb.AttributeType.STRING
      },
      sortKey: {
        name: 'name',
        type: dynamodb.AttributeType.STRING
      }
    });

    // GSI 2: Query segments by creation date (for chronological listing)
    // Enables: "Show me recent segments", "List all segments by creation time"
    table.addGlobalSecondaryIndex({
      indexName: 'created-date-index',
      partitionKey: {
        name: 'created_date_partition',  // We'll use a constant value like "SEGMENTS"
        type: dynamodb.AttributeType.STRING
      },
      sortKey: {
        name: 'created_date',
        type: dynamodb.AttributeType.STRING
      }
    });

    return table;
  }

  private createAssetTable(stage: string): dynamodb.Table {
    const table = new dynamodb.Table(this, 'AssetTable', {
      partitionKey: {
        name: 'asset_id',
        type: dynamodb.AttributeType.STRING
      },
      sortKey: {
        name: 'upload_timestamp',
        type: dynamodb.AttributeType.STRING
      },
      billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      removalPolicy: stage === 'prod' ? cdk.RemovalPolicy.RETAIN : cdk.RemovalPolicy.DESTROY,
      timeToLiveAttribute: 'ttl',
      encryption: dynamodb.TableEncryption.AWS_MANAGED,
    });

    table.addGlobalSecondaryIndex({
      indexName: 'campaign-asset-type-index',
      partitionKey: {
        name: 'campaign_id',
        type: dynamodb.AttributeType.STRING
      },
      sortKey: {
        name: 'asset_type',
        type: dynamodb.AttributeType.STRING
      }
    });

    table.addGlobalSecondaryIndex({
      indexName: 'user-upload-index',
      partitionKey: {
        name: 'user_id',
        type: dynamodb.AttributeType.STRING
      },
      sortKey: {
        name: 'upload_timestamp',
        type: dynamodb.AttributeType.STRING
      }
    });

    return table;
  }

  private createCustomerTable(stage: string): dynamodb.Table {
    const table = new dynamodb.Table(this, 'CustomerTable', {
      partitionKey: {
        name: 'customer_id',
        type: dynamodb.AttributeType.STRING
      },
      billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      removalPolicy: stage === 'prod' ? cdk.RemovalPolicy.RETAIN : cdk.RemovalPolicy.DESTROY,
      stream: dynamodb.StreamViewType.NEW_AND_OLD_IMAGES,
      timeToLiveAttribute: 'ttl',
      encryption: dynamodb.TableEncryption.AWS_MANAGED,
    });

    // Add GSIs for efficient querying
    table.addGlobalSecondaryIndex({
      indexName: 'email-index',
      partitionKey: { name: 'email', type: dynamodb.AttributeType.STRING }
    });

    table.addGlobalSecondaryIndex({
      indexName: 'subscription-status-index',
      partitionKey: { name: 'subscription_status', type: dynamodb.AttributeType.STRING },
      sortKey: { name: 'registration_date', type: dynamodb.AttributeType.STRING }
    });

    table.addGlobalSecondaryIndex({
      indexName: 'location-index',
      partitionKey: { name: 'country', type: dynamodb.AttributeType.STRING },
      sortKey: { name: 'state', type: dynamodb.AttributeType.STRING }
    });

    table.addGlobalSecondaryIndex({
      indexName: 'spending-index',
      partitionKey: { name: 'subscription_status', type: dynamodb.AttributeType.STRING },
      sortKey: { name: 'total_spent', type: dynamodb.AttributeType.NUMBER }
    });

    return table;
  }

  private createEmailDeliveryTable(stage: string): dynamodb.Table {
    const table = new dynamodb.Table(this, 'EmailDeliveryTable', {
      partitionKey: {
        name: 'campaign_id',
        type: dynamodb.AttributeType.STRING
      },
      sortKey: {
        name: 'delivery_timestamp',
        type: dynamodb.AttributeType.STRING
      },
      billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      removalPolicy: stage === 'prod' ? cdk.RemovalPolicy.RETAIN : cdk.RemovalPolicy.DESTROY,
      stream: dynamodb.StreamViewType.NEW_AND_OLD_IMAGES,
      encryption: dynamodb.TableEncryption.AWS_MANAGED,
    });

    table.addGlobalSecondaryIndex({
      indexName: 'delivery-status-index',
      partitionKey: {
        name: 'delivery_status',
        type: dynamodb.AttributeType.STRING
      },
      sortKey: {
        name: 'delivery_timestamp',
        type: dynamodb.AttributeType.STRING
      }
    });

    table.addGlobalSecondaryIndex({
      indexName: 'recipient-campaign-index',
      partitionKey: {
        name: 'recipient_email',
        type: dynamodb.AttributeType.STRING
      },
      sortKey: {
        name: 'campaign_id',
        type: dynamodb.AttributeType.STRING
      }
    });

    return table;
  }

  private createEmailTemplateMetadataTable(stage: string): dynamodb.Table {
    const table = new dynamodb.Table(this, 'EmailTemplateMetadataTable', {
      partitionKey: {
        name: 'template_id',
        type: dynamodb.AttributeType.STRING
      },
      billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      removalPolicy: stage === 'prod' ? cdk.RemovalPolicy.RETAIN : cdk.RemovalPolicy.DESTROY,
      // KB sync Lambda subscribes to this stream — body never enters KB,
      // only the DDB metadata row (name/desc/tags/category/cached subject).
      stream: dynamodb.StreamViewType.NEW_AND_OLD_IMAGES,
      encryption: dynamodb.TableEncryption.AWS_MANAGED,
    });

    // SES is case-insensitive on template names but DDB GSIs aren't —
    // partition the name-uniqueness lookup on the lowercased copy.
    table.addGlobalSecondaryIndex({
      indexName: 'name-index',
      partitionKey: {
        name: 'name_lower',
        type: dynamodb.AttributeType.STRING
      }
    });

    return table;
  }

  private createCustomerSegmentMembershipTable(stage: string): dynamodb.Table {
    // (customer_id, segment_id) composite key — one row per pair.
    // Base table partitioned by customer for the dominant access
    // pattern (customer-detail panel + agent picker).
    // GSI flips it for "every customer in segment Y" reads.
    const table = new dynamodb.Table(this, 'CustomerSegmentMembershipTable', {
      partitionKey: {
        name: 'customer_id',
        type: dynamodb.AttributeType.STRING,
      },
      sortKey: {
        name: 'segment_id',
        type: dynamodb.AttributeType.STRING,
      },
      billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      removalPolicy: stage === 'prod' ? cdk.RemovalPolicy.RETAIN : cdk.RemovalPolicy.DESTROY,
      encryption: dynamodb.TableEncryption.AWS_MANAGED,
    });

    table.addGlobalSecondaryIndex({
      indexName: 'segment-customers-index',
      partitionKey: {
        name: 'segment_id',
        type: dynamodb.AttributeType.STRING,
      },
      sortKey: {
        name: 'customer_id',
        type: dynamodb.AttributeType.STRING,
      },
    });

    return table;
  }

  private createSegmentEdaCacheTable(stage: string): dynamodb.Table {
    // Sidecar to the segments table — caches the breakdowns + chart_args
    // an analytics_expert EDA pass produced so re-opening a segment shows
    // its profile instantly (no Athena fan-out on cache hit). One row per
    // segment, keyed identically to the segments table. See
    // docs/v2/11-segment-eda-cache.md for the schema rationale.
    return new dynamodb.Table(this, 'SegmentEdaCacheTable', {
      partitionKey: {
        name: 'segment_id',
        type: dynamodb.AttributeType.STRING,
      },
      billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      removalPolicy: stage === 'prod' ? cdk.RemovalPolicy.RETAIN : cdk.RemovalPolicy.DESTROY,
      encryption: dynamodb.TableEncryption.AWS_MANAGED,
    });
  }

  private createCampaignAnalyticsCacheTable(stage: string): dynamodb.Table {
    // Sidecar to the campaigns table — same shape as SegmentEdaCacheTable
    // but keyed on campaign_id. The campaign detail's Analytics tab reads
    // this on open and writes it at end-of-turn after a campaign_analytics
    // run.
    return new dynamodb.Table(this, 'CampaignAnalyticsCacheTable', {
      partitionKey: {
        name: 'campaign_id',
        type: dynamodb.AttributeType.STRING,
      },
      billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      removalPolicy: stage === 'prod' ? cdk.RemovalPolicy.RETAIN : cdk.RemovalPolicy.DESTROY,
      encryption: dynamodb.TableEncryption.AWS_MANAGED,
    });
  }
}
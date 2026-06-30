import * as cdk from 'aws-cdk-lib';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as glue from 'aws-cdk-lib/aws-glue';
import * as athena from 'aws-cdk-lib/aws-athena';
import { Construct } from 'constructs';
import { SegmentationConstructProps, SegmentationResources } from './types';

/**
 * SegmentationConstruct implements batch segmentation infrastructure using AWS analytics services
 * 
 * This construct creates and configures:
 * - Customer Data Bucket (S3) for storing customer datasets
 * - Athena Results Bucket (S3) for query results
 * - Glue Database for data catalog
 * - Glue Customer Table with proper schema
 * - Athena WorkGroup for segmentation queries
 */
export class SegmentationConstruct extends Construct implements SegmentationResources {
  public readonly customerDataBucket: s3.Bucket;
  public readonly athenaResultsBucket: s3.Bucket;
  public readonly glueDatabase: glue.CfnDatabase;
  public readonly customerTable: glue.CfnTable;
  public readonly athenaWorkGroup: athena.CfnWorkGroup;

  constructor(scope: Construct, id: string, props: SegmentationConstructProps) {
    super(scope, id);

    // Create S3 buckets for customer data and Athena results
    this.customerDataBucket = this.createCustomerDataBucket(props.stage);
    this.athenaResultsBucket = this.createAthenaResultsBucket(props.stage);

    // Create Glue database
    this.glueDatabase = this.createGlueDatabase(props.stage);

    // NOTE: We do NOT create the Iceberg table in CDK
    // The table MUST be created via Athena using init_iceberg_table.py
    // to ensure proper Iceberg metadata initialization
    // Create a placeholder to satisfy TypeScript interface
    this.customerTable = {} as glue.CfnTable;

    // Create Athena workgroup for segmentation queries
    this.athenaWorkGroup = this.createAthenaWorkGroup(props.stage);
  }

  private createCustomerDataBucket(stage: string): s3.Bucket {
    return new s3.Bucket(this, 'CustomerDataBucket', {
      versioned: false,
      encryption: s3.BucketEncryption.S3_MANAGED,
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      removalPolicy: stage === 'prod' ? cdk.RemovalPolicy.RETAIN : cdk.RemovalPolicy.DESTROY,
      autoDeleteObjects: stage !== 'prod',
      lifecycleRules: [
        {
          id: 'customer-data-lifecycle',
          transitions: [{
            storageClass: s3.StorageClass.INFREQUENT_ACCESS,
            transitionAfter: cdk.Duration.days(90)
          }]
        },
        {
          // Step 13.4 killed segment parquet writes; this rule expires
          // historical files written before the cutover so we don't pay
          // to store data that nothing reads. Iceberg data is at
          // iceberg/customers/ — the prefix scope keeps it untouched.
          id: 'segment-parquet-cleanup',
          prefix: 'segments/',
          expiration: cdk.Duration.days(7),
        },
      ]
    });
  }

  private createAthenaResultsBucket(stage: string): s3.Bucket {
    return new s3.Bucket(this, 'AthenaResultsBucket', {
      versioned: false,
      encryption: s3.BucketEncryption.S3_MANAGED,
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      removalPolicy: stage === 'prod' ? cdk.RemovalPolicy.RETAIN : cdk.RemovalPolicy.DESTROY,
      autoDeleteObjects: stage !== 'prod',
      lifecycleRules: [{
        id: 'athena-results-cleanup',
        expiration: cdk.Duration.days(30)
      }]
    });
  }

  private createGlueDatabase(stage: string): glue.CfnDatabase {
    return new glue.CfnDatabase(this, 'CustomerDatabase', {
      catalogId: cdk.Stack.of(this).account,
      databaseInput: {
        name: `customer_analytics_${stage}`,
        description: 'Database for customer analytics and segmentation'
      }
    });
  }

  private createCustomerGlueTable(): glue.CfnTable {
    return new glue.CfnTable(this, 'CustomerGlueTable', {
      catalogId: cdk.Stack.of(this).account,
      databaseName: this.glueDatabase.ref,
      tableInput: {
        name: 'customers',
        description: 'Customer data table (Iceberg format) for segmentation queries with full CRUD support',
        tableType: 'EXTERNAL_TABLE',
        parameters: {
          // Iceberg table parameters for Athena engine v3
          'table_type': 'ICEBERG',
          'format': 'parquet',
          'write.format.default': 'parquet',
          'write.metadata.compression-codec': 'gzip',
          'write.parquet.compression-codec': 'snappy',
          // Optimize for small updates
          'write.target-file-size-bytes': '134217728', // 128MB
          'write.metadata.delete-after-commit.enabled': 'true',
          'write.metadata.previous-versions-max': '10'
        },
        storageDescriptor: {
          columns: [
            { name: 'customer_id', type: 'string', comment: 'Unique customer identifier (primary key)' },
            { name: 'email', type: 'string', comment: 'Customer email address' },
            { name: 'first_name', type: 'string', comment: 'Customer first name' },
            { name: 'last_name', type: 'string', comment: 'Customer last name' },
            { name: 'gender', type: 'string', comment: 'Customer gender (M, F, Other)' },
            { name: 'city', type: 'string', comment: 'Customer city/location' },
            { name: 'age', type: 'int', comment: 'Customer age in years' },
            { name: 'plan', type: 'string', comment: 'Subscription plan (Free, Basic, Premium, Enterprise)' },
            { name: 'last_active_date', type: 'date', comment: 'Date of last customer activity' },
            { name: 'total_spent', type: 'decimal(10,2)', comment: 'Total amount spent by customer' },
            { name: 'registration_date', type: 'date', comment: 'Account creation date' },
            { name: 'updated_at', type: 'timestamp', comment: 'Last update timestamp for sync tracking' }
          ],
          location: `s3://${this.customerDataBucket.bucketName}/iceberg/customers/`,
          // Iceberg-specific SerDe for Athena
          inputFormat: 'org.apache.iceberg.mr.hive.HiveIcebergInputFormat',
          outputFormat: 'org.apache.iceberg.mr.hive.HiveIcebergOutputFormat',
          serdeInfo: {
            serializationLibrary: 'org.apache.iceberg.mr.hive.HiveIcebergSerDe',
            parameters: {
              'serialization.format': '1'
            }
          }
        }
      }
    });
  }

  private createAthenaWorkGroup(stage: string): athena.CfnWorkGroup {
    return new athena.CfnWorkGroup(this, 'SegmentationWorkGroup', {
      name: `customer-segmentation-${stage}`,
      description: 'Athena workgroup for customer segmentation queries (Engine v3 for Iceberg support)',
      state: 'ENABLED',
      workGroupConfiguration: {
        resultConfiguration: {
          outputLocation: `s3://${this.athenaResultsBucket.bucketName}/query-results/`
        },
        enforceWorkGroupConfiguration: true,
        bytesScannedCutoffPerQuery: 1000000000, // 1GB limit
        // CRITICAL: Use Athena engine v3 for Iceberg DML support
        engineVersion: {
          selectedEngineVersion: 'Athena engine version 3'
        }
      }
    });
  }
}
import * as cdk from 'aws-cdk-lib';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as bedrock from 'aws-cdk-lib/aws-bedrock';
import * as oss from 'aws-cdk-lib/aws-opensearchserverless';
import { Construct } from 'constructs';
import { BaseConstructProps, KnowledgeBaseResources } from './types';

/**
 * Provisions an Amazon Bedrock Knowledge Base backed by an OpenSearch
 * Serverless VECTORSEARCH collection. Hybrid (BM25 + kNN) is enabled at
 * query time on the KB Retrieve call; this construct just creates the
 * vector + text + filterable metadata fields the retriever needs.
 *
 * Gated by the `enableKnowledgeBase` CDK context flag — see
 * docs/v2/04-kb-resource-search.md for the full design. When disabled,
 * the construct is not instantiated (no OSS, no KB, no resources bucket).
 *
 * Index field contract (matches Bedrock KB defaults + the v1 metadata
 * filters from step 4):
 *   - bedrock-knowledge-base-default-vector  knn_vector(1024, cosine)
 *   - AMAZON_BEDROCK_TEXT_CHUNK              text  (BM25)
 *   - AMAZON_BEDROCK_METADATA                text  (raw metadata blob)
 *   - resource_type, status, owner           text + .keyword subfield
 *                                            (server-side filter targets
 *                                             the .keyword subfield)
 *
 * The index uses `AWS::OpenSearchServerless::CollectionIndex`, which
 * takes a raw OpenSearch mapping JSON and supports the full set of
 * field types. Bedrock KB's server-side `equals` filter targets
 * `<field>.keyword` (mirroring the dual mapping it auto-creates for
 * fields it manages itself, e.g. `resource_id`). A field declared as
 * pure `keyword` won't have a `.keyword` subfield and the filter
 * silently returns 0 hits — so we mirror Bedrock's pattern with
 * `text + fields.keyword` for everything we want to filter on.
 *
 * `created_at` is still NOT mapped here. Numeric/date fields aren't
 * needed for the current `resource_type` + `status` filter set, and we
 * keep the schema lean to stay under CollectionIndex's 2480-char
 * IndexSchema cap. Revisit if we ever need true numeric date filters.
 *
 * The OSS index schema is pinned at create time — adding a new filter
 * dimension later requires recreating the index (which on swap from
 * the older CfnIndex resource is a destroy-then-create on the index
 * inside the existing collection — re-ingestion is required).
 */
export interface KnowledgeBaseConstructProps extends BaseConstructProps {}

export class KnowledgeBaseConstruct extends Construct implements KnowledgeBaseResources {
  public readonly resourcesBucket: s3.Bucket;
  public readonly collection: oss.CfnCollection;
  public readonly knowledgeBase: bedrock.CfnKnowledgeBase;
  public readonly dataSource: bedrock.CfnDataSource;
  public readonly knowledgeBaseId: string;
  public readonly dataSourceId: string;
  public readonly knowledgeBaseRole: iam.Role;

  // OSS collection name length cap is 28 chars; "ses-kb-{stage}" fits.
  private readonly collectionName: string;
  private readonly indexName = 'ses-resources-index';

  constructor(scope: Construct, id: string, props: KnowledgeBaseConstructProps) {
    super(scope, id);

    const stack = cdk.Stack.of(this);
    this.collectionName = `ses-kb-${props.stage}`.toLowerCase();

    // 1. S3 bucket for KB-rendered .txt + sidecar .metadata.json.
    //    Stream-driven sync Lambda (added in a follow-up) writes here;
    //    KB ingestion job reads from here under the kb-resources/ prefix.
    //    SSE-S3 is sufficient for non-regulated workloads — no PII/PCI
    //    is stored here, only rendered campaign/asset/segment metadata.
    //    Switch to KMS via `encryption: BucketEncryption.KMS` + a CMK
    //    if compliance later mandates per-key auditing.
    this.resourcesBucket = new s3.Bucket(this, 'ResourcesBucket', {
      versioned: false,
      encryption: s3.BucketEncryption.S3_MANAGED,
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      removalPolicy: props.stage === 'prod' ? cdk.RemovalPolicy.RETAIN : cdk.RemovalPolicy.DESTROY,
      autoDeleteObjects: props.stage !== 'prod',
    });

    // 2. KB service role — embedding model invoke, S3 read on the
    //    resources bucket, and aoss:APIAccessAll on the collection.
    //    Data-plane access is granted separately via the OSS data
    //    access policy below.
    this.knowledgeBaseRole = new iam.Role(this, 'KnowledgeBaseRole', {
      assumedBy: new iam.ServicePrincipal('bedrock.amazonaws.com'),
      description: 'Bedrock Knowledge Base service role for SES resources KB',
    });

    this.knowledgeBaseRole.addToPolicy(new iam.PolicyStatement({
      sid: 'InvokeTitanV2',
      actions: ['bedrock:InvokeModel'],
      resources: [
        `arn:aws:bedrock:${props.region}::foundation-model/amazon.titan-embed-text-v2:0`,
      ],
    }));

    this.knowledgeBaseRole.addToPolicy(new iam.PolicyStatement({
      sid: 'ReadResourcesBucket',
      actions: ['s3:GetObject', 's3:ListBucket'],
      resources: [
        this.resourcesBucket.bucketArn,
        `${this.resourcesBucket.bucketArn}/*`,
      ],
    }));

    // aoss:APIAccessAll on collection/* is the AWS-recommended pattern
    // for Bedrock KB service roles — the actual data-plane access
    // (read/write/index ops) is gated by the OSS data access policy
    // below, scoped to this specific collection by name. Narrowing the
    // IAM resource further breaks the KB ingestion job.
    this.knowledgeBaseRole.addToPolicy(new iam.PolicyStatement({
      sid: 'OssApiAccess',
      actions: ['aoss:APIAccessAll'],
      resources: [
        `arn:aws:aoss:${props.region}:${stack.account}:collection/*`,
      ],
    }));

    // 3. OSS encryption policy — required before the collection can be
    //    created. AWS-owned key is sufficient for dev; swap to a CMK
    //    via kmsKeyArn if compliance demands it.
    const encryptionPolicy = new oss.CfnSecurityPolicy(this, 'OssEncryptionPolicy', {
      name: `${this.collectionName}-enc`,
      type: 'encryption',
      policy: JSON.stringify({
        Rules: [{
          ResourceType: 'collection',
          Resource: [`collection/${this.collectionName}`],
        }],
        AWSOwnedKey: true,
      }),
    });

    // 4. OSS network policy — public dataplane + dashboard. Lock down
    //    to a VPC endpoint later if the KB ever moves behind a VPC.
    const networkPolicy = new oss.CfnSecurityPolicy(this, 'OssNetworkPolicy', {
      name: `${this.collectionName}-net`,
      type: 'network',
      policy: JSON.stringify([{
        Rules: [
          { ResourceType: 'collection', Resource: [`collection/${this.collectionName}`] },
          { ResourceType: 'dashboard',  Resource: [`collection/${this.collectionName}`] },
        ],
        AllowFromPublic: true,
      }]),
    });

    // 5. The collection itself. VECTORSEARCH gives us BM25 + kNN in
    //    the same index, which is what the hybrid retriever needs.
    this.collection = new oss.CfnCollection(this, 'OssCollection', {
      name: this.collectionName,
      type: 'VECTORSEARCH',
      description: 'SES resources hybrid search (campaigns / segments / templates)',
    });
    this.collection.addDependency(encryptionPolicy);
    this.collection.addDependency(networkPolicy);

    // 6. OSS data-access policy. The KB service role needs full data
    //    access to ingest + query; the CFN deploy role needs it too so
    //    AWS::OpenSearchServerless::Index can create the index in this
    //    same template. Account root covers the deployer regardless of
    //    which CDK bootstrap qualifier is in play.
    const dataAccessPolicy = new oss.CfnAccessPolicy(this, 'OssDataAccessPolicy', {
      name: `${this.collectionName}-data`,
      type: 'data',
      policy: JSON.stringify([{
        Rules: [
          {
            ResourceType: 'collection',
            Resource: [`collection/${this.collectionName}`],
            Permission: [
              'aoss:CreateCollectionItems',
              'aoss:DeleteCollectionItems',
              'aoss:UpdateCollectionItems',
              'aoss:DescribeCollectionItems',
            ],
          },
          {
            ResourceType: 'index',
            Resource: [`index/${this.collectionName}/*`],
            Permission: [
              'aoss:CreateIndex',
              'aoss:DeleteIndex',
              'aoss:UpdateIndex',
              'aoss:DescribeIndex',
              'aoss:ReadDocument',
              'aoss:WriteDocument',
            ],
          },
        ],
        Principal: [
          this.knowledgeBaseRole.roleArn,
          `arn:aws:iam::${stack.account}:root`,
        ],
      }]),
    });

    // 7. Index. CollectionIndex hits the OSS data plane during deploy, so
    //    it needs the collection AND the data-access policy in place first.
    //    `IndexSchema` is the raw OpenSearch mapping JSON — required to
    //    declare filterable fields with the `text + .keyword` dual mapping
    //    (the older CfnIndex resource only accepts text/knn_vector, which
    //    breaks Bedrock KB's server-side `equals` filter — see the
    //    `filterableString` block below for why). `index.knn: true`
    //    enables kNN at the index level so the knn_vector field's
    //    method/parameters are accepted.
    //
    // Migration note: when swapping from the legacy CfnIndex (which used
    // the same logical CDK id `OssVectorIndex` and the same `indexName`),
    // CloudFormation refuses to change a resource's CFN type in place.
    // Set CDK context `-c kbIndexPhase=drop` for a one-time deploy to
    // delete the old index, then run a normal deploy to create the new
    // CollectionIndex. Between the two, the DDB fallback leg in
    // `kb_search.py` keeps `search_*` working.
    const indexPhase = this.node.tryGetContext('kbIndexPhase');
    let index: oss.CfnCollectionIndex | undefined;
    if (indexPhase !== 'drop') {
      // Metadata fields use the `text + .keyword` dual mapping pattern
      // that Bedrock auto-creates for fields it manages itself (e.g.
      // `resource_id`, `x-amz-bedrock-kb-source-uri`). Bedrock's
      // server-side `equals` filter targets `<field>.keyword` — declaring
      // a field as pure `keyword` here makes the filter look for a
      // `.keyword` subfield that doesn't exist and silently return 0.
      const filterableString = {
        type: 'text',
        fields: { keyword: { type: 'keyword', ignore_above: 256 } },
      };
      const indexSchema = JSON.stringify({
        settings: { index: { knn: true } },
        mappings: {
          properties: {
            'bedrock-knowledge-base-default-vector': {
              type: 'knn_vector',
              dimension: 1024,
              method: {
                engine: 'faiss',
                name: 'hnsw',
                space_type: 'cosinesimil',
                parameters: { ef_construction: 512, m: 16 },
              },
            },
            'AMAZON_BEDROCK_TEXT_CHUNK': { type: 'text' },
            'AMAZON_BEDROCK_METADATA':   { type: 'text', index: false },
            'resource_type': filterableString,
            'status':        filterableString,
            'owner':         filterableString,
          },
        },
      });

      index = new oss.CfnCollectionIndex(this, 'OssVectorIndex', {
        id: this.collection.attrId,
        indexName: this.indexName,
        indexSchema,
      });
      index.addDependency(this.collection);
      index.addDependency(dataAccessPolicy);
    }

    // 7b. Wait custom resource — OSS reports CREATE_COMPLETE to CFN before
    //     its data plane is fully consistent. Bedrock KB creation validates
    //     the index immediately and fails with 403/404 if the data plane
    //     isn't ready. This Lambda-backed custom resource sleeps for 60s to
    //     allow propagation. On subsequent deploys (updates/deletes) it's a
    //     no-op — just sleeps briefly and succeeds.
    const ossWaitLambda = new lambda.Function(this, 'OssWaitFunction', {
      runtime: lambda.Runtime.PYTHON_3_12,
      handler: 'index.handler',
      code: lambda.Code.fromInline(`
import time
import json
import urllib.request

def handler(event, context):
    """Sleep 60s to allow OSS data-plane propagation, then signal SUCCESS."""
    response_url = event.get('ResponseURL', '')
    request_type = event.get('RequestType', 'Create')
    # Sleep on all request types (Create/Update/Delete) — it's harmless
    # and keeps behavior consistent.
    time.sleep(60)
    response_body = json.dumps({
        'Status': 'SUCCESS',
        'Reason': f'OSS wait completed ({request_type})',
        'PhysicalResourceId': event.get('LogicalResourceId', 'OssWaitResource'),
        'StackId': event.get('StackId', ''),
        'RequestId': event.get('RequestId', ''),
        'LogicalResourceId': event.get('LogicalResourceId', ''),
        'Data': {}
    })
    req = urllib.request.Request(
        response_url,
        data=response_body.encode('utf-8'),
        headers={'Content-Type': ''},
        method='PUT'
    )
    urllib.request.urlopen(req)
    return {'statusCode': 200}
`),
      timeout: cdk.Duration.minutes(2),
      description: 'Waits 60s for OSS data-plane propagation before KB creation',
      logRetention: logs.RetentionDays.ONE_DAY,
    });

    const ossWaitResource = new cdk.CustomResource(this, 'OssWaitDelay', {
      serviceToken: ossWaitLambda.functionArn,
    });

    // The wait resource depends on the index (or collection if index is skipped)
    if (index) {
      ossWaitResource.node.addDependency(index);
    } else {
      ossWaitResource.node.addDependency(this.collection);
    }

    // 8. The Knowledge Base. References the OSS collection by ARN and
    //    the field names from the index above.
    this.knowledgeBase = new bedrock.CfnKnowledgeBase(this, 'KnowledgeBase', {
      name: `ses-resources-kb-${props.stage}`,
      description: 'Hybrid search over campaigns, segments, and templates',
      roleArn: this.knowledgeBaseRole.roleArn,
      knowledgeBaseConfiguration: {
        type: 'VECTOR',
        vectorKnowledgeBaseConfiguration: {
          embeddingModelArn: `arn:aws:bedrock:${props.region}::foundation-model/amazon.titan-embed-text-v2:0`,
        },
      },
      storageConfiguration: {
        type: 'OPENSEARCH_SERVERLESS',
        opensearchServerlessConfiguration: {
          collectionArn: this.collection.attrArn,
          vectorIndexName: this.indexName,
          fieldMapping: {
            vectorField: 'bedrock-knowledge-base-default-vector',
            textField: 'AMAZON_BEDROCK_TEXT_CHUNK',
            metadataField: 'AMAZON_BEDROCK_METADATA',
          },
        },
      },
    });
    if (index) {
      this.knowledgeBase.addDependency(index);
    }
    // KB must also wait for OSS data-plane propagation
    this.knowledgeBase.node.addDependency(ossWaitResource);

    // 9. Data source — S3 with chunkingStrategy NONE because each
    //    .txt is already one logical document (rendered from a single
    //    DDB row by the sync Lambda). Logical id `ResourcesDataSourceV2`
    //    is a one-time rename from `ResourcesDataSource` to force CFN
    //    to recreate the DS after the CfnIndex → CfnCollectionIndex
    //    swap — Bedrock's per-DS ingestion tracking otherwise carries
    //    stale record ids from the old index and ingestion fails with
    //    "Record … was not found". Renaming a second time would be
    //    safe, but unnecessary.
    this.dataSource = new bedrock.CfnDataSource(this, 'ResourcesDataSourceV3', {
      name: `ses-resources-ds-${props.stage}-v3`,
      knowledgeBaseId: this.knowledgeBase.attrKnowledgeBaseId,
      dataSourceConfiguration: {
        type: 'S3',
        s3Configuration: {
          bucketArn: this.resourcesBucket.bucketArn,
          inclusionPrefixes: ['kb-resources/'],
        },
      },
      vectorIngestionConfiguration: {
        chunkingConfiguration: {
          chunkingStrategy: 'NONE',
        },
      },
    });

    this.knowledgeBaseId = this.knowledgeBase.attrKnowledgeBaseId;
    this.dataSourceId = this.dataSource.attrDataSourceId;

    new cdk.CfnOutput(this, 'KnowledgeBaseId', {
      value: this.knowledgeBaseId,
      description: 'Bedrock Knowledge Base ID for SES resources',
      exportName: `${stack.stackName}-KnowledgeBaseId`,
    });

    new cdk.CfnOutput(this, 'KbDataSourceId', {
      value: this.dataSourceId,
      description: 'Bedrock KB data source ID (S3-backed)',
      exportName: `${stack.stackName}-KbDataSourceId`,
    });

    new cdk.CfnOutput(this, 'KbResourcesBucketName', {
      value: this.resourcesBucket.bucketName,
      description: 'S3 bucket for KB-rendered resource docs',
      exportName: `${stack.stackName}-KbResourcesBucketName`,
    });
  }
}

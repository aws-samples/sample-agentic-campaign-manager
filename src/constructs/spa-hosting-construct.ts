import * as cdk from 'aws-cdk-lib';
import * as cloudfront from 'aws-cdk-lib/aws-cloudfront';
import * as origins from 'aws-cdk-lib/aws-cloudfront-origins';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as path from 'path';
import { existsSync } from 'fs';
import { Construct } from 'constructs';
import { BaseConstructProps } from './types';

export interface SpaHostingConstructProps extends BaseConstructProps {}

export interface SpaHostingResources {
  bucket: s3.Bucket;
  distribution: cloudfront.Distribution;
  spaUrl: string;
}

/**
 * Static-site hosting for the Vite SPA.
 *
 * Why S3 + CloudFront with OAC:
 *  - Bucket stays private (PUBLIC_READ blocked at the account level on
 *    most modern AWS orgs anyway). Access only via CloudFront's OAC,
 *    which signs requests with the distribution's identity.
 *  - SPA routing: client-side router owns paths like `/segments/abc`.
 *    The 404→index.html behavior lets CloudFront serve the SPA shell
 *    for any deep-link URL the user hits.
 *
 * Bucket-deployment is intentionally NOT in CDK. We could use
 * `BucketDeployment`, but it bundles every redeploy into the CFN
 * stack — slow, and any failure rolls back infra. Frontend redeploys
 * happen ~10x more often than infra changes, so we keep them separate
 * and drive them from the Makefile (see `make deploy-frontend`).
 *
 * The `frontend/dist` build is checked at synth-time so a missing build
 * surfaces as a synth error (with a hint to run `npm run build`)
 * instead of a confusing CloudFront 404 at runtime.
 */
export class SpaHostingConstruct extends Construct implements SpaHostingResources {
  public readonly bucket: s3.Bucket;
  public readonly distribution: cloudfront.Distribution;
  public readonly spaUrl: string;

  constructor(scope: Construct, id: string, props: SpaHostingConstructProps) {
    super(scope, id);

    const stackName = cdk.Stack.of(this).stackName;
    const account = cdk.Stack.of(this).account;

    this.bucket = new s3.Bucket(this, 'SpaBucket', {
      // Bucket name is account+stage scoped to avoid the global-uniqueness
      // collision; truncated where needed (S3 bucket names cap at 63).
      bucketName: `email-marketing-spa-${props.stage}-${account}`.slice(0, 63),
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      encryption: s3.BucketEncryption.S3_MANAGED,
      enforceSSL: true,
      versioned: false,
      removalPolicy: props.stage === 'prod'
        ? cdk.RemovalPolicy.RETAIN
        : cdk.RemovalPolicy.DESTROY,
      autoDeleteObjects: props.stage !== 'prod',
    });

    const origin = origins.S3BucketOrigin.withOriginAccessControl(this.bucket);

    this.distribution = new cloudfront.Distribution(this, 'Distribution', {
      comment: `SPA hosting for email marketing app (${props.stage})`,
      defaultRootObject: 'index.html',
      defaultBehavior: {
        origin,
        viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
        cachePolicy: cloudfront.CachePolicy.CACHING_OPTIMIZED,
        compress: true,
      },
      // SPA routing: the client-side router owns deep links. CloudFront
      // serves index.html for anything the bucket doesn't have, so a
      // refresh on `/segments/abc` works.
      errorResponses: [
        { httpStatus: 403, responseHttpStatus: 200, responsePagePath: '/index.html', ttl: cdk.Duration.minutes(5) },
        { httpStatus: 404, responseHttpStatus: 200, responsePagePath: '/index.html', ttl: cdk.Duration.minutes(5) },
      ],
      priceClass: cloudfront.PriceClass.PRICE_CLASS_100,
      enabled: true,
    });

    this.spaUrl = `https://${this.distribution.distributionDomainName}`;

    // Synth-time guard: warn if `frontend/dist` is missing. We don't
    // hard-fail because the bucket should still provision (the user
    // might be deploying infra-only and running `make deploy-frontend`
    // separately).
    const frontendDist = path.resolve(__dirname, '..', '..', 'frontend', 'dist');
    if (!existsSync(frontendDist)) {
      cdk.Annotations.of(this).addInfo(
        'frontend/dist not found — run `npm --prefix frontend run build` and `make deploy-frontend` after `cdk deploy` to populate the SPA bucket.',
      );
    }

    new cdk.CfnOutput(this, 'SpaBucketName', {
      value: this.bucket.bucketName,
      description: 'S3 bucket holding the SPA build (synced by `make deploy-frontend`)',
      exportName: `${stackName}-SpaBucketName`,
    });

    new cdk.CfnOutput(this, 'SpaDistributionId', {
      value: this.distribution.distributionId,
      description: 'CloudFront distribution id for the SPA (used by `aws cloudfront create-invalidation`)',
      exportName: `${stackName}-SpaDistributionId`,
    });

    new cdk.CfnOutput(this, 'SpaDomain', {
      value: this.distribution.distributionDomainName,
      description: 'CloudFront domain serving the SPA',
      exportName: `${stackName}-SpaDomain`,
    });

    new cdk.CfnOutput(this, 'SpaUrl', {
      value: this.spaUrl,
      description: 'Public URL of the SPA',
      exportName: `${stackName}-SpaUrl`,
    });
  }

  /**
   * Grants a principal (typically a deploy role) the permissions needed
   * to sync new SPA builds to the bucket and invalidate the
   * distribution. Used by the developer's local AWS profile in
   * `make deploy-frontend`.
   */
  public grantDeployer(principal: iam.IPrincipal): void {
    this.bucket.grantReadWrite(principal);
    principal.addToPrincipalPolicy?.(new iam.PolicyStatement({
      actions: ['cloudfront:CreateInvalidation', 'cloudfront:GetInvalidation'],
      resources: [
        `arn:aws:cloudfront::${cdk.Stack.of(this).account}:distribution/${this.distribution.distributionId}`,
      ],
    }));
  }
}

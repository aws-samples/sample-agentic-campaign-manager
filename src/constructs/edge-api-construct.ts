import * as cdk from 'aws-cdk-lib';
import * as cloudfront from 'aws-cdk-lib/aws-cloudfront';
import * as origins from 'aws-cdk-lib/aws-cloudfront-origins';
import { Construct } from 'constructs';
import { BaseConstructProps, WafResources } from './types';

export interface EdgeApiConstructProps extends BaseConstructProps {
  /** AWS region the AgentCore Runtime endpoint lives in. */
  agentcoreRegion: string;
  /** SPA origin(s) that browsers will hit this edge from. Used for CORS
   *  Access-Control-Allow-Origin. Localhost dev origins are added too
   *  so `npm run dev` keeps working. */
  spaOrigins: string[];
  /** WAF WebACL ARN attached to the distribution (CLOUDFRONT-scoped). */
  wafResources: WafResources;
}

export interface EdgeApiResources {
  distribution: cloudfront.Distribution;
  edgeApiUrl: string;
}

/**
 * CloudFront distribution sitting in front of the AgentCore Runtime API.
 *
 * Why CloudFront and not API Gateway: AgentCore native streaming caps at
 * 15 minutes (long HITL forms in step 6). API Gateway HTTP APIs cap
 * integration timeout at 30s, REST APIs at 5min — both would clip our
 * tail. CloudFront's origin response timeout is configurable to 120s
 * without a quota request, 180s+ with one (TODO below).
 *
 * Why no caching: SSE streams must reach the client byte-by-byte. Any
 * cache layer corrupts the stream. CACHING_DISABLED + ALL_VIEWER_EXCEPT
 * _HOST_HEADER forwards Authorization + session-id headers and lets
 * CloudFront rewrite Host to the AgentCore origin (AgentCore validates
 * Host against its own hostname).
 */
export class EdgeApiConstruct extends Construct implements EdgeApiResources {
  public readonly distribution: cloudfront.Distribution;
  public readonly edgeApiUrl: string;
  public readonly responseHeadersPolicy: cloudfront.ResponseHeadersPolicy;

  constructor(scope: Construct, id: string, props: EdgeApiConstructProps) {
    super(scope, id);

    const stackName = cdk.Stack.of(this).stackName;
    const agentcoreHostname = `bedrock-agentcore.${props.agentcoreRegion}.amazonaws.com`;

    // Response-headers policy mirroring CORS for the SPA. The browser
    // sees CloudFront's response, not AgentCore's, so the Allow-Origin
    // header must come from this policy. originOverride=true wins over
    // anything AgentCore tries to set.
    this.responseHeadersPolicy = new cloudfront.ResponseHeadersPolicy(this, 'CorsForSpa', {
      responseHeadersPolicyName: `email-marketing-edge-cors-${props.stage}`,
      corsBehavior: {
        accessControlAllowCredentials: false,
        accessControlAllowHeaders: [
          'Authorization',
          'Content-Type',
          'X-Amzn-Bedrock-AgentCore-Runtime-Session-Id',
        ],
        accessControlAllowMethods: ['GET', 'POST', 'OPTIONS'],
        accessControlAllowOrigins: props.spaOrigins,
        accessControlExposeHeaders: [],
        accessControlMaxAge: cdk.Duration.hours(1),
        originOverride: true,
      },
    });

    this.distribution = new cloudfront.Distribution(this, 'Distribution', {
      comment: `Edge for AgentCore API (${props.stage})`,
      defaultBehavior: {
        origin: new origins.HttpOrigin(agentcoreHostname, {
          protocolPolicy: cloudfront.OriginProtocolPolicy.HTTPS_ONLY,
          // 120s — CloudFront's hard cap without a service-quota
          // request. Covers typical analytics turns (30-90s) and most
          // segment-EDA cold-cache runs (~120s on the slow tail).
          // TODO: file a quota request to raise the
          // "Origin response timeout" service quota to 180s; once
          // approved, bump this and `keepaliveTimeout` to 180.
          readTimeout: cdk.Duration.seconds(120),
          keepaliveTimeout: cdk.Duration.seconds(60),
        }),
        allowedMethods: cloudfront.AllowedMethods.ALLOW_ALL,
        // SSE: never cache. AG-UI's stream is per-session and uncacheable.
        cachePolicy: cloudfront.CachePolicy.CACHING_DISABLED,
        // Forward everything EXCEPT Host. AgentCore validates Host
        // against its own hostname and 403s if the SPA's Host leaks
        // through.
        originRequestPolicy: cloudfront.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER,
        viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.HTTPS_ONLY,
        responseHeadersPolicy: this.responseHeadersPolicy,
      },
      webAclId: props.wafResources.webAclArn,
      // PRICE_CLASS_100 covers North America + Europe — cheapest tier
      // that's still global enough for a single-developer dev/prod use
      // case. Bump to PRICE_CLASS_ALL if you ever need APAC POPs.
      priceClass: cloudfront.PriceClass.PRICE_CLASS_100,
      enabled: true,
    });

    this.edgeApiUrl = `https://${this.distribution.distributionDomainName}`;

    new cdk.CfnOutput(this, 'EdgeApiDomain', {
      value: this.distribution.distributionDomainName,
      description: 'CloudFront domain in front of AgentCore (used by the SPA as VITE_AGENT_RUNTIME_URL host)',
      exportName: `${stackName}-EdgeApiDomain`,
    });

    new cdk.CfnOutput(this, 'EdgeApiUrl', {
      value: this.edgeApiUrl,
      description: 'CloudFront base URL in front of AgentCore (no trailing slash)',
      exportName: `${stackName}-EdgeApiUrl`,
    });

    new cdk.CfnOutput(this, 'EdgeApiDistributionId', {
      value: this.distribution.distributionId,
      description: 'CloudFront distribution id (for `aws cloudfront create-invalidation` after redeploys)',
      exportName: `${stackName}-EdgeApiDistributionId`,
    });
  }
}

import * as cdk from 'aws-cdk-lib';
import * as wafv2 from 'aws-cdk-lib/aws-wafv2';
import { Construct } from 'constructs';
import { BaseConstructProps } from './types';

export interface WafConstructProps extends BaseConstructProps {}

export interface WafResources {
  webAclArn: string;
}

/**
 * CLOUDFRONT-scoped WebACL attached to the API edge distribution.
 *
 * Layers:
 *  1. AWS managed common rule set — XSS, SQLi, common bad signatures.
 *  2. AWS managed known-bad-inputs — payloads from active exploit chains.
 *  3. AWS managed Amazon IP reputation list — botnets and known scanners.
 *  4. Per-IP rate limit (2000 req / 5 min) — burst protection that doesn't
 *     break legitimate users (a chatty session sends maybe 20-50 req/min).
 *
 * Scope MUST be CLOUDFRONT for CloudFront distributions, and the WebACL
 * MUST live in us-east-1 — the stack already deploys there
 * (`src/app.ts` pins `CDK_DEFAULT_REGION || 'us-east-1'`), so this lives
 * in the main stack, not a sibling stack.
 */
export class WafConstruct extends Construct implements WafResources {
  public readonly webAcl: wafv2.CfnWebACL;
  public readonly webAclArn: string;

  constructor(scope: Construct, id: string, props: WafConstructProps) {
    super(scope, id);

    const metricBase = `EmailMarketing${props.stage[0].toUpperCase()}${props.stage.slice(1)}`;

    const managedRule = (
      vendorName: string,
      name: string,
      priority: number,
      excludedRules: string[] = [],
    ): wafv2.CfnWebACL.RuleProperty => ({
      name: `${name}Rule`,
      priority,
      // override managed rules to count for the first deploy if you want
      // a shadow run; flip to {} once you've reviewed false positives.
      overrideAction: { none: {} },
      statement: {
        managedRuleGroupStatement: {
          vendorName,
          name,
          // Sub-rules to disable. Agent chat payloads carry the full
          // message history + agent state, which routinely exceeds the
          // 8 KB body cap that SizeRestrictions_BODY enforces. Dropping
          // it leaves the rest of the common rule set (XSS, SQLi,
          // generic bad signatures) intact. CloudFront's own 1 MB body
          // cap remains as a backstop.
          ruleActionOverrides: excludedRules.map((ruleName) => ({
            name: ruleName,
            actionToUse: { count: {} },
          })),
        },
      },
      visibilityConfig: {
        sampledRequestsEnabled: true,
        cloudWatchMetricsEnabled: true,
        metricName: `${metricBase}-${name}`,
      },
    });

    const rateLimitRule: wafv2.CfnWebACL.RuleProperty = {
      name: 'PerIPRateLimit',
      priority: 100,
      action: { block: {} },
      statement: {
        rateBasedStatement: {
          // 2000 req / 5 min ≈ 6.6 req/sec. A chatty SSE session uses one
          // long-lived connection, so this only kicks in on programmatic
          // abuse / scrapers, not real users.
          limit: 2000,
          aggregateKeyType: 'IP',
        },
      },
      visibilityConfig: {
        sampledRequestsEnabled: true,
        cloudWatchMetricsEnabled: true,
        metricName: `${metricBase}-PerIPRateLimit`,
      },
    };

    this.webAcl = new wafv2.CfnWebACL(this, 'WebAcl', {
      name: `email-marketing-edge-${props.stage}`,
      description: 'Edge WAF for the AgentCore API CloudFront distribution.',
      scope: 'CLOUDFRONT',
      defaultAction: { allow: {} },
      visibilityConfig: {
        sampledRequestsEnabled: true,
        cloudWatchMetricsEnabled: true,
        metricName: `${metricBase}-EdgeWebAcl`,
      },
      rules: [
        managedRule('AWS', 'AWSManagedRulesCommonRuleSet', 1, [
          // Big chat payloads (history + state) routinely exceed 8 KB.
          'SizeRestrictions_BODY',
        ]),
        managedRule('AWS', 'AWSManagedRulesKnownBadInputsRuleSet', 2),
        managedRule('AWS', 'AWSManagedRulesAmazonIpReputationList', 3),
        rateLimitRule,
      ],
    });

    this.webAclArn = this.webAcl.attrArn;

    new cdk.CfnOutput(this, 'WebAclArn', {
      value: this.webAclArn,
      description: 'WAF WebACL ARN attached to the edge CloudFront distribution',
      exportName: `${cdk.Stack.of(this).stackName}-WebAclArn`,
    });
  }
}

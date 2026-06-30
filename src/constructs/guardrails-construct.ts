import * as cdk from 'aws-cdk-lib';
import * as bedrock from 'aws-cdk-lib/aws-bedrock';
import { Construct } from 'constructs';
import { BaseConstructProps } from './types';

export interface GuardrailsConstructProps extends BaseConstructProps {}

export interface GuardrailsResources {
  guardrail: bedrock.CfnGuardrail;
  guardrailId: string;
  guardrailVersion: string;
}

/**
 * Bedrock Guardrail attached to every BedrockModel via the model-attached
 * path (see docs/v2/08-guardrails.md). Scope per user decision (2026-06-10):
 *  - Content filters HIGH on hate, sexual, insults, violence, misconduct
 *    (input + output).
 *  - Prompt-attack filter MEDIUM on input (HIGH false-positived on
 *    agent-to-agent handoffs; see filter comment below).
 *  - NO PII filters — agents legitimately work with customer email/name/
 *    address as part of campaigns, segmentation, and analytics. Filtering
 *    PII would break those flows.
 *  - NO denied-topics or word-list policies in this pass; can layer in
 *    per-tenant later via BrandProfile.
 *
 * Promoted to a numbered version (`1`) on create so the runtime can pin
 * `GUARDRAIL_VERSION=1`. DRAFT works but mutates on every guardrail
 * update; pinning a version makes deploys explicit.
 */
export class GuardrailsConstruct extends Construct implements GuardrailsResources {
  public readonly guardrail: bedrock.CfnGuardrail;
  public readonly guardrailId: string;
  public readonly guardrailVersion: string;

  constructor(scope: Construct, id: string, props: GuardrailsConstructProps) {
    super(scope, id);

    const filtersConfig: bedrock.CfnGuardrail.ContentFilterConfigProperty[] = [
      { type: 'HATE', inputStrength: 'HIGH', outputStrength: 'HIGH' },
      { type: 'SEXUAL', inputStrength: 'HIGH', outputStrength: 'HIGH' },
      { type: 'INSULTS', inputStrength: 'HIGH', outputStrength: 'HIGH' },
      { type: 'VIOLENCE', inputStrength: 'HIGH', outputStrength: 'HIGH' },
      { type: 'MISCONDUCT', inputStrength: 'HIGH', outputStrength: 'HIGH' },
      // Prompt-attack: input-only (output strength must be NONE per service).
      // MEDIUM, not HIGH — HIGH false-positives on legitimate agent-to-agent
      // handoffs (orchestrator → scheduling specialist, analyze_campaign
      // sub-agent), which trip the classifier on multi-step "execute the
      // launch" / structured-plan prompts. MEDIUM keeps the defense layer
      // without breaking internal agentic flows.
      { type: 'PROMPT_ATTACK', inputStrength: 'MEDIUM', outputStrength: 'NONE' },
    ];

    this.guardrail = new bedrock.CfnGuardrail(this, 'Guardrail', {
      name: `email-marketing-guardrail-${props.stage}`,
      description: 'Content safety guardrail for email-marketing AI agents (hate / sexual / insults / violence / misconduct + prompt-attack).',
      blockedInputMessaging: 'I can\'t process that request — it triggered a content safety filter.',
      blockedOutputsMessaging: 'I can\'t produce that response — it triggered a content safety filter.',
      contentPolicyConfig: {
        filtersConfig,
      },
    });

    // Pin a numbered version so the runtime env stays stable across
    // guardrail edits. Without this, GUARDRAIL_VERSION=DRAFT would shift
    // semantics every time someone tweaks the guardrail without a
    // runtime redeploy.
    //
    // Bump the construct id (V1 → V2 → …) whenever the guardrail body
    // changes — CfnGuardrailVersion is immutable in CloudFormation, so a
    // new logical id is what publishes a new numbered Bedrock version.
    // V2: PROMPT_ATTACK lowered to MEDIUM (false-positives on agent
    // handoffs, 2026-06-15).
    const version = new bedrock.CfnGuardrailVersion(this, 'VersionV2', {
      guardrailIdentifier: this.guardrail.attrGuardrailId,
      description: `PROMPT_ATTACK MEDIUM for stage ${props.stage}`,
    });
    version.addDependency(this.guardrail);

    this.guardrailId = this.guardrail.attrGuardrailId;
    this.guardrailVersion = version.attrVersion;

    new cdk.CfnOutput(this, 'GuardrailId', {
      value: this.guardrailId,
      description: 'Bedrock Guardrail id (model-attached on every agent BedrockModel)',
      exportName: `${cdk.Stack.of(this).stackName}-GuardrailId`,
    });

    new cdk.CfnOutput(this, 'GuardrailVersion', {
      value: this.guardrailVersion,
      description: 'Bedrock Guardrail version',
      exportName: `${cdk.Stack.of(this).stackName}-GuardrailVersion`,
    });
  }
}

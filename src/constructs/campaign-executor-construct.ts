import * as cdk from 'aws-cdk-lib';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import { Construct } from 'constructs';
import * as fs from 'fs';
import * as path from 'path';

export interface CampaignExecutorConstructProps {
  stage: string;
  region: string;
  campaignTable: dynamodb.Table;
  segmentTable: dynamodb.Table;
  customerTable: dynamodb.Table;
  customerSegmentMembershipTable: dynamodb.Table;
  emailDeliveryTable: dynamodb.Table;
  emailTemplateMetadataTable: dynamodb.Table;
}

export interface CampaignExecutorResources {
  readonly campaignExecutorFunction: lambda.Function;
  readonly executorRole: iam.Role;
}

/**
 * CampaignExecutorConstruct creates the Lambda function for executing email campaigns
 * 
 * This construct creates:
 * - Campaign Executor Lambda function with comprehensive permissions
 * - IAM role with least-privilege access to required AWS services
 * - Environment variables for all required resources
 * - EventBridge and direct invocation permissions
 */
export class CampaignExecutorConstruct extends Construct implements CampaignExecutorResources {
  public readonly campaignExecutorFunction: lambda.Function;
  public readonly executorRole: iam.Role;

  constructor(scope: Construct, id: string, props: CampaignExecutorConstructProps) {
    super(scope, id);

    // Resolve the SES configuration set up front so the role policy and
    // the Lambda env see the same value.
    const sesConfigurationSetName = this.resolveSesConfigurationSetName(props.stage);

    // Create IAM role for campaign executor
    this.executorRole = this.createExecutorRole(props, sesConfigurationSetName);

    // Create the campaign executor Lambda function
    this.campaignExecutorFunction = this.createCampaignExecutorFunction(props, sesConfigurationSetName);
  }

  private resolveSesConfigurationSetName(stage: string): string {
    let name = `email-marketing-${stage}`;
    try {
      const configPath = path.join(__dirname, '../../cdk_config.json');
      const configContent = fs.readFileSync(configPath, 'utf8');
      const config = JSON.parse(configContent);
      if (config.sesConfigurationSetName) {
        name = config.sesConfigurationSetName;
      }
    } catch (error) {
      console.warn(`Warning: Could not read SES configuration from cdk_config.json, using default: ${name}`);
    }
    return name;
  }

  private createExecutorRole(
    props: CampaignExecutorConstructProps,
    sesConfigurationSetName: string,
  ): iam.Role {
    const role = new iam.Role(this, 'CampaignExecutorRole', {
      assumedBy: new iam.ServicePrincipal('lambda.amazonaws.com'),
      description: 'IAM role for Campaign Executor Lambda function',
      managedPolicies: [
        iam.ManagedPolicy.fromAwsManagedPolicyName('service-role/AWSLambdaBasicExecutionRole'),
      ],
    });

    // DynamoDB permissions for all campaign-related tables
    role.addToPolicy(new iam.PolicyStatement({
      effect: iam.Effect.ALLOW,
      actions: [
        'dynamodb:GetItem',
        'dynamodb:PutItem',
        'dynamodb:UpdateItem',
        'dynamodb:Query',
        'dynamodb:Scan'
      ],
      resources: [
        props.campaignTable.tableArn,
        props.segmentTable.tableArn,
        props.customerTable.tableArn,
        props.customerSegmentMembershipTable.tableArn,
        props.emailDeliveryTable.tableArn,
        props.emailTemplateMetadataTable.tableArn,
        `${props.campaignTable.tableArn}/index/*`,
        `${props.segmentTable.tableArn}/index/*`,
        `${props.customerTable.tableArn}/index/*`,
        `${props.customerSegmentMembershipTable.tableArn}/index/*`,
        `${props.emailDeliveryTable.tableArn}/index/*`,
        `${props.emailTemplateMetadataTable.tableArn}/index/*`
      ]
    }));

    const account = cdk.Stack.of(this).account;
    const configSetArn = `arn:aws:ses:${props.region}:${account}:configuration-set/${sesConfigurationSetName}`;
    const identityArnAll = `arn:aws:ses:${props.region}:${account}:identity/*`;

    // Configuration-set actions scope to the actual config set ARN.
    role.addToPolicy(new iam.PolicyStatement({
      effect: iam.Effect.ALLOW,
      actions: [
        'ses:GetConfigurationSet',
        'ses:PutConfigurationSetEventDestination',
      ],
      resources: [configSetArn],
    }));

    // SES v1 send + template actions: AWS API design requires resource '*'
    // for these — they don't carry a scopeable ARN. Keep wildcard with
    // explicit reason rather than expanding it silently.
    role.addToPolicy(new iam.PolicyStatement({
      effect: iam.Effect.ALLOW,
      actions: [
        'ses:SendEmail',
        'ses:SendBulkTemplatedEmail',
        'ses:SendTemplatedEmail',
        'ses:GetEmailTemplate',
        'ses:ListEmailTemplates',
      ],
      resources: ['*'], // SES v1 send/template APIs require '*' per AWS API design
    }));

    // SESv2 send actions scope to verified identities + the campaign
    // configuration set. Template read actions stay wildcard (no ARN).
    role.addToPolicy(new iam.PolicyStatement({
      effect: iam.Effect.ALLOW,
      actions: [
        'sesv2:SendEmail',
        'sesv2:SendBulkEmail',
      ],
      resources: [identityArnAll, configSetArn],
    }));

    role.addToPolicy(new iam.PolicyStatement({
      effect: iam.Effect.ALLOW,
      actions: [
        'sesv2:GetEmailTemplate',
        'sesv2:ListEmailTemplates',
      ],
      resources: ['*'], // SESv2 template read APIs require '*' per AWS API design
    }));

    // EventBridge permissions for rule cleanup
    role.addToPolicy(new iam.PolicyStatement({
      effect: iam.Effect.ALLOW,
      actions: [
        'events:DeleteRule',
        'events:RemoveTargets',
        'events:DescribeRule',
        'events:ListTargetsByRule'
      ],
      resources: [
        `arn:aws:events:${props.region}:${cdk.Stack.of(this).account}:rule/campaign-*`,
        `arn:aws:events:${props.region}:${cdk.Stack.of(this).account}:rule/recurring-*`
      ]
    }));

    // CloudWatch Logs permissions for detailed logging
    role.addToPolicy(new iam.PolicyStatement({
      effect: iam.Effect.ALLOW,
      actions: [
        'logs:CreateLogGroup',
        'logs:CreateLogStream',
        'logs:PutLogEvents',
        'logs:DescribeLogGroups',
        'logs:DescribeLogStreams'
      ],
      resources: [
        `arn:aws:logs:${props.region}:${cdk.Stack.of(this).account}:log-group:/aws/lambda/campaign-executor-*`
      ]
    }));

    return role;
  }

  private createCampaignExecutorFunction(
    props: CampaignExecutorConstructProps,
    sesConfigurationSetName: string,
  ): lambda.Function {
    const functionName = `campaign-executor-${props.stage}`;

    const campaignExecutorFunction = new lambda.Function(this, 'CampaignExecutorFunction', {
      functionName,
      runtime: lambda.Runtime.PYTHON_3_11,
      handler: 'handler.lambda_handler',
      code: lambda.Code.fromAsset('lambda/campaign-executor'),
      timeout: cdk.Duration.minutes(15), // Allow time for large campaigns
      memorySize: 1024, // Sufficient memory for batch processing
      role: this.executorRole,
      description: 'Executes email marketing campaigns with comprehensive SES tagging',
      environment: {
        // Environment configuration
        ENVIRONMENT: props.stage,

        // DynamoDB table names
        CAMPAIGN_TABLE_NAME: props.campaignTable.tableName,
        SEGMENT_TABLE_NAME: props.segmentTable.tableName,
        CUSTOMER_TABLE_NAME: props.customerTable.tableName,
        CUSTOMER_SEGMENT_MEMBERSHIP_TABLE_NAME: props.customerSegmentMembershipTable.tableName,
        EMAIL_DELIVERY_TABLE_NAME: props.emailDeliveryTable.tableName,
        EMAIL_TEMPLATE_METADATA_TABLE_NAME: props.emailTemplateMetadataTable.tableName,

        // SES configuration - read from config file
        SES_CONFIGURATION_SET: sesConfigurationSetName,
        DEFAULT_FROM_EMAIL: `noreply@email-marketing-${props.stage}.example.com`,

        // Performance tuning
        BATCH_SIZE: '50',
        MAX_SEND_RATE: '14'
      },
      reservedConcurrentExecutions: 10, // Limit concurrent executions to manage SES rate limits
    });

    // Add tags for resource management
    cdk.Tags.of(campaignExecutorFunction).add('Component', 'CampaignExecution');
    cdk.Tags.of(campaignExecutorFunction).add('Environment', props.stage);
    cdk.Tags.of(campaignExecutorFunction).add('Purpose', 'EmailCampaignExecution');

    // Grant EventBridge permission to invoke this Lambda
    campaignExecutorFunction.addPermission('AllowEventBridgeInvocation', {
      principal: new iam.ServicePrincipal('events.amazonaws.com'),
      sourceArn: `arn:aws:events:${props.region}:${cdk.Stack.of(this).account}:rule/campaign-*`
    });

    // Grant EventBridge permission for recurring campaigns
    campaignExecutorFunction.addPermission('AllowEventBridgeRecurringInvocation', {
      principal: new iam.ServicePrincipal('events.amazonaws.com'),
      sourceArn: `arn:aws:events:${props.region}:${cdk.Stack.of(this).account}:rule/recurring-*`
    });

    // Grant permission for direct Lambda invocation (immediate campaigns)
    campaignExecutorFunction.addPermission('AllowDirectInvocation', {
      principal: new iam.ServicePrincipal('lambda.amazonaws.com'),
      action: 'lambda:InvokeFunction'
    });

    return campaignExecutorFunction;
  }
}
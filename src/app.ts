#!/usr/bin/env node
import 'source-map-support/register';
import * as cdk from 'aws-cdk-lib';
import { EmailMarketingStack } from './email-marketing-stack';

const app = new cdk.App();

const env = {
  account: process.env.CDK_DEFAULT_ACCOUNT,
  region: process.env.CDK_DEFAULT_REGION || 'us-east-1',
};

new EmailMarketingStack(app, 'EmailMarketingInfra', {
  env,
  stage: 'dev',
  description: 'AI-Powered Email Marketing System (dev sandbox)',
});

cdk.Tags.of(app).add('Project', 'AI-Email-Marketing-System');
cdk.Tags.of(app).add('ManagedBy', 'CDK');
cdk.Tags.of(app).add('Framework', 'Strands-AgentCore');

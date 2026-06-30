#!/bin/bash

# Setup Frontend Environment Variables from CDK Outputs
# Reads outputs from EmailMarketingInfra and writes frontend/.env.local for Vite.

set -e

STACK_NAME="EmailMarketingInfra"
ENV_FILE="$(dirname "$0")/.env.local"

echo "🔧 Setting up frontend environment from $STACK_NAME outputs..."

if ! command -v aws &> /dev/null; then
  echo "❌ AWS CLI not found. Install: https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html"
  exit 1
fi
if ! command -v jq &> /dev/null; then
  echo "❌ jq not found. macOS: brew install jq | Linux: sudo apt-get install jq"
  exit 1
fi
if ! aws sts get-caller-identity &> /dev/null; then
  echo "❌ AWS credentials not configured. Run 'aws configure' first."
  exit 1
fi

if ! aws cloudformation describe-stacks --stack-name "$STACK_NAME" &> /dev/null; then
  echo "❌ Stack '$STACK_NAME' not found. Run 'cdk deploy' first."
  exit 1
fi

OUTPUTS=$(aws cloudformation describe-stacks --stack-name "$STACK_NAME" --query 'Stacks[0].Outputs' --output json)

read_export() {
  echo "$OUTPUTS" | jq -r ".[] | select(.ExportName==\"$1\") | .OutputValue"
}

USER_POOL_ID=$(read_export "$STACK_NAME-UserPoolId")
USER_POOL_CLIENT_ID=$(read_export "$STACK_NAME-UserPoolClientId")
COGNITO_DOMAIN=$(read_export "$STACK_NAME-UserPoolDomain")
AGENT_RUNTIME_URL=$(read_export "$STACK_NAME-AgentRuntimeUrl")
EDGE_API_DOMAIN=$(read_export "$STACK_NAME-EdgeApiDomain")
SPA_URL=$(read_export "$STACK_NAME-SpaUrl")
AWS_REGION=$(echo "$AGENT_RUNTIME_URL" | sed -n 's|.*bedrock-agentcore\.\([^.]*\)\.amazonaws\.com.*|\1|p')
[ -z "$AWS_REGION" ] && AWS_REGION="us-east-1"

# Default the SPA-facing URL to the WAF/CloudFront edge if the stack
# exports it; falls back to the AgentCore-direct URL for older stack
# states. The path (`/runtimes/<id>/invocations?qualifier=...`) is
# identical between the two — we just swap the host.
if [ -n "$EDGE_API_DOMAIN" ] && [ "$EDGE_API_DOMAIN" != "null" ]; then
  AGENT_API_URL=$(echo "$AGENT_RUNTIME_URL" | sed -E "s|https://bedrock-agentcore\.[^/]+|https://${EDGE_API_DOMAIN}|")
else
  AGENT_API_URL=$AGENT_RUNTIME_URL
fi

missing=()
[ -z "$USER_POOL_ID" ] && missing+=("UserPoolId")
[ -z "$USER_POOL_CLIENT_ID" ] && missing+=("UserPoolClientId")
[ -z "$COGNITO_DOMAIN" ] && missing+=("UserPoolDomain")
[ -z "$AGENT_RUNTIME_URL" ] && missing+=("AgentRuntimeUrl")
if [ ${#missing[@]} -ne 0 ]; then
  echo "❌ Missing stack outputs: ${missing[*]}"
  echo "   Ensure $STACK_NAME has been redeployed after the v2 step 2 changes."
  exit 1
fi

# REST API for side-panel lists (campaigns/segments/templates). Looked up
# by ExportName so the auto-generated CDK logical id suffix doesn't break
# discovery.
REST_API_URL=$(read_export "$STACK_NAME-ResourcesRestApiUrl")
REST_API_KEY=""
REST_API_KEY_ID=$(read_export "$STACK_NAME-ResourcesRestApiKeyId")
if [ -n "$REST_API_KEY_ID" ] && [ "$REST_API_KEY_ID" != "null" ]; then
  REST_API_KEY=$(aws apigateway get-api-key --api-key "$REST_API_KEY_ID" --include-value --query 'value' --output text 2>/dev/null || echo "")
fi

cat > "$ENV_FILE" <<EOF
# Auto-generated from CDK stack: $STACK_NAME
VITE_USER_POOL_ID=$USER_POOL_ID
VITE_USER_POOL_CLIENT_ID=$USER_POOL_CLIENT_ID
VITE_COGNITO_DOMAIN=$COGNITO_DOMAIN
# AGENT_RUNTIME_URL points at the WAF/CloudFront edge when EdgeApi is
# deployed, otherwise straight at AgentCore. The path is identical so
# the FE doesn't change.
VITE_AGENT_RUNTIME_URL=$AGENT_API_URL
VITE_AWS_REGION=$AWS_REGION

# REST API (side-panel resource lists). Populated once step 2's REST
# construct lands; empty otherwise.
VITE_API_BASE_URL=${REST_API_URL:-""}
VITE_REST_API_KEY=${REST_API_KEY:-""}
EOF

echo ""
echo "✅ Wrote $ENV_FILE"
echo "   UserPoolId        $USER_POOL_ID"
echo "   UserPoolClientId  $USER_POOL_CLIENT_ID"
echo "   CognitoDomain     $COGNITO_DOMAIN"
echo "   AgentRuntimeUrl   $AGENT_API_URL"
if [ "$AGENT_API_URL" != "$AGENT_RUNTIME_URL" ]; then
  echo "     ↳ via edge      (origin: $AGENT_RUNTIME_URL)"
fi
echo "   AwsRegion         $AWS_REGION"
echo "   SpaUrl            ${SPA_URL:-[NOT SET]}"
echo "   RestApiUrl        ${REST_API_URL:-[NOT SET]}"
echo ""
echo "🚀 Next: npm install && npm run dev"
echo "         (or: make deploy-frontend  # publish dist/ to the S3+CloudFront SPA host)"

.PHONY: help deploy seed-data seed-user upload-data backfill-templates backfill-kb setup-frontend run-frontend build-frontend deploy-frontend clean

help:
	@grep -E '^[a-zA-Z_-]+:.*?##' $(MAKEFILE_LIST) | awk -F':.*?##' '{printf "  %-20s %s\n", $$1, $$2}'

deploy: ## Deploy CDK stack with KB-search resources enabled
	npx cdk deploy EmailMarketingInfra --require-approval never -c enableKnowledgeBase=true

seed-data: ## Generate sample customer CSV
	python3 customer-data/seed_customer_data.py

seed-user: ## Create dev Cognito user. Usage: EMAIL=you@example.com PASSWORD='Pass12!@#' make seed-user
	@EMAIL="$$EMAIL" PASSWORD="$$PASSWORD" bash -c '\
	  if [ -z "$$EMAIL" ] || [ -z "$$PASSWORD" ]; then \
	    echo "Usage: EMAIL=you@example.com PASSWORD='\''Pass12!@#'\'' make seed-user"; exit 1; \
	  fi; \
	  USER_POOL_ID=$$(aws cloudformation describe-stacks --stack-name EmailMarketingInfra \
	    --query "Stacks[0].Outputs[?ExportName=='\''EmailMarketingInfra-UserPoolId'\''].OutputValue" --output text); \
	  if [ -z "$$USER_POOL_ID" ]; then echo "UserPoolId not in stack outputs - has EmailMarketingInfra been deployed?"; exit 1; fi; \
	  aws cognito-idp admin-create-user --user-pool-id "$$USER_POOL_ID" --username "$$EMAIL" \
	    --user-attributes Name=email,Value="$$EMAIL" Name=email_verified,Value=true \
	    --message-action SUPPRESS >/dev/null 2>&1 || echo "(user $$EMAIL already exists, resetting password)"; \
	  aws cognito-idp admin-set-user-password --user-pool-id "$$USER_POOL_ID" --username "$$EMAIL" \
	    --password "$$PASSWORD" --permanent; \
	  echo "Cognito user ready: $$EMAIL in pool $$USER_POOL_ID"'

upload-data: ## Load sample data into Iceberg + DynamoDB
	@if [ ! -f "customer-data/sample_customers.csv" ]; then echo "Run 'make seed-data' first"; exit 1; fi
	python3 customer-data/init_iceberg_table.py
	python3 customer-data/load_demo_data_iceberg.py

backfill-templates: ## Backfill EmailTemplateMetadataTable from existing SES templates (idempotent)
	python3 agentcore-source/scripts/backfill_template_metadata.py

backfill-kb: ## Backfill Bedrock KB from existing DDB rows (run after enabling KB on a non-empty stack)
	@STACK=EmailMarketingInfra; \
	get_export() { aws cloudformation describe-stacks --stack-name $$STACK \
	  --query "Stacks[0].Outputs[?ExportName=='$$STACK-$$1'].OutputValue" --output text; }; \
	CAMPAIGN_TABLE_NAME=$$(get_export CampaignTableName); \
	SEGMENT_TABLE_NAME=$$(get_export SegmentTableName); \
	EMAIL_TEMPLATE_METADATA_TABLE_NAME=$$(get_export EmailTemplateMetadataTableName); \
	KB_RESOURCES_BUCKET=$$(get_export KbResourcesBucketName); \
	KNOWLEDGE_BASE_ID=$$(get_export KnowledgeBaseId); \
	KB_DATA_SOURCE_ID=$$(get_export KbDataSourceId); \
	if [ -z "$$KB_RESOURCES_BUCKET" ] || [ -z "$$KNOWLEDGE_BASE_ID" ] || [ -z "$$KB_DATA_SOURCE_ID" ]; then \
	  echo "❌ KB exports missing — deploy with enableKnowledgeBase=true first"; exit 1; \
	fi; \
	CAMPAIGN_TABLE_NAME="$$CAMPAIGN_TABLE_NAME" SEGMENT_TABLE_NAME="$$SEGMENT_TABLE_NAME" \
	EMAIL_TEMPLATE_METADATA_TABLE_NAME="$$EMAIL_TEMPLATE_METADATA_TABLE_NAME" \
	KB_RESOURCES_BUCKET="$$KB_RESOURCES_BUCKET" KNOWLEDGE_BASE_ID="$$KNOWLEDGE_BASE_ID" \
	KB_DATA_SOURCE_ID="$$KB_DATA_SOURCE_ID" \
	python3 agentcore-source/scripts/backfill_kb_resources.py

setup-frontend: ## Configure frontend .env from CDK outputs + npm install
	cd frontend && ./setup-env.sh && npm install

run-frontend: ## Start frontend dev server (http://localhost:5173)
	cd frontend && npm run dev

build-frontend: ## Build the SPA (frontend/dist) using stack outputs
	cd frontend && ./setup-env.sh && npm install && npm run build

deploy-frontend: build-frontend ## Build SPA + sync to S3 + invalidate CloudFront
	@STACK_NAME=EmailMarketingInfra; \
	BUCKET=$$(aws cloudformation describe-stacks --stack-name $$STACK_NAME \
	  --query "Stacks[0].Outputs[?ExportName=='$${STACK_NAME}-SpaBucketName'].OutputValue" --output text); \
	DIST_ID=$$(aws cloudformation describe-stacks --stack-name $$STACK_NAME \
	  --query "Stacks[0].Outputs[?ExportName=='$${STACK_NAME}-SpaDistributionId'].OutputValue" --output text); \
	SPA_URL=$$(aws cloudformation describe-stacks --stack-name $$STACK_NAME \
	  --query "Stacks[0].Outputs[?ExportName=='$${STACK_NAME}-SpaUrl'].OutputValue" --output text); \
	if [ -z "$$BUCKET" ] || [ -z "$$DIST_ID" ]; then \
	  echo "❌ SpaBucketName / SpaDistributionId not in stack outputs. Has the SPA hosting infra been deployed?"; exit 1; \
	fi; \
	echo "📦 Syncing frontend/dist → s3://$$BUCKET"; \
	aws s3 sync frontend/dist s3://$$BUCKET --delete; \
	echo "🌀 Invalidating CloudFront $$DIST_ID"; \
	aws cloudfront create-invalidation --distribution-id $$DIST_ID --paths '/*' >/dev/null; \
	echo "✅ Deployed: $$SPA_URL"

clean: ## Remove build artifacts
	rm -rf cdk.out __pycache__ .pytest_cache
	find . -name '__pycache__' -type d -prune -exec rm -rf {} +

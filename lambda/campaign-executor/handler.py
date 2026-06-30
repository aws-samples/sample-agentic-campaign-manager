"""
Campaign Execution Lambda Function.

This Lambda function executes email marketing campaigns by:
1. Loading campaign configuration from DynamoDB
2. Loading the recipient list from CustomerSegmentMembershipTable
3. Loading email template from SES
4. Sending emails in batches with comprehensive tagging
5. Tracking delivery status and updating campaign progress

Triggered by:
- EventBridge scheduled rules (future campaigns)
- Direct invocation (immediate campaigns)
- Recurring campaign schedules
"""

import json
import boto3
import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Dict, List, Any, Optional
from botocore.exceptions import ClientError
from decimal import Decimal


# Custom JSON encoder for Decimal types
class DecimalEncoder(json.JSONEncoder):
    """JSON encoder that handles Decimal types."""
    def default(self, obj):
        if isinstance(obj, Decimal):
            return float(obj)
        return super(DecimalEncoder, self).default(obj)

# Configure logging
logger = logging.getLogger()
logger.setLevel(logging.INFO)

# Initialize AWS clients
dynamodb = boto3.resource('dynamodb')
sesv2_client = boto3.client('sesv2')
events_client = boto3.client('events')

# Environment variables
ENVIRONMENT = os.getenv('ENVIRONMENT', 'dev')
CAMPAIGN_TABLE_NAME = os.getenv('CAMPAIGN_TABLE_NAME', f'email-marketing-campaigns-{ENVIRONMENT}')
SEGMENT_TABLE_NAME = os.getenv('SEGMENT_TABLE_NAME', f'email-marketing-segments-{ENVIRONMENT}')
CUSTOMER_TABLE_NAME = os.getenv('CUSTOMER_TABLE_NAME', f'email-marketing-customers-{ENVIRONMENT}')
EMAIL_DELIVERY_TABLE_NAME = os.getenv('EMAIL_DELIVERY_TABLE_NAME', f'email-marketing-email-delivery-{ENVIRONMENT}')
EMAIL_TEMPLATE_METADATA_TABLE_NAME = os.getenv('EMAIL_TEMPLATE_METADATA_TABLE_NAME')
CUSTOMER_SEGMENT_MEMBERSHIP_TABLE_NAME = os.environ['CUSTOMER_SEGMENT_MEMBERSHIP_TABLE_NAME']

# GSI on the membership table — keep in sync with
# agentcore-source/src/skills/segment_membership_store.py
SEGMENT_CUSTOMERS_GSI = 'segment-customers-index'

# Initialize DynamoDB tables
campaign_table = dynamodb.Table(CAMPAIGN_TABLE_NAME)
segment_table = dynamodb.Table(SEGMENT_TABLE_NAME)
customer_table = dynamodb.Table(CUSTOMER_TABLE_NAME)
email_delivery_table = dynamodb.Table(EMAIL_DELIVERY_TABLE_NAME)
membership_table = dynamodb.Table(CUSTOMER_SEGMENT_MEMBERSHIP_TABLE_NAME)
email_template_metadata_table = (
    dynamodb.Table(EMAIL_TEMPLATE_METADATA_TABLE_NAME)
    if EMAIL_TEMPLATE_METADATA_TABLE_NAME else None
)

# Email sending configuration
BATCH_SIZE = 50  # SES bulk email limit
MAX_SEND_RATE = 14  # SES sending rate limit (emails per second)
DEFAULT_FROM_EMAIL = os.getenv('DEFAULT_FROM_EMAIL', 'noreply@example.com')
DEFAULT_CONFIGURATION_SET = os.getenv('SES_CONFIGURATION_SET', f'email-marketing-{ENVIRONMENT}')


def lambda_handler(event, context):
    """
    Main Lambda handler for campaign execution.
    
    Event structure:
    {
        "campaign_id": "camp123",
        "action": "execute_campaign",
        "execution_type": "scheduled|direct|recurring",
        "scheduled_time": "2025-01-15T10:00:00Z",
        "rule_name": "campaign-123-rule" (optional)
    }
    """
    try:
        # Extract event parameters first so we can log only routing fields,
        # not the full event (which carries user-controlled scheduled_time
        # and may carry other request context).
        campaign_id = event.get('campaign_id')
        action = event.get('action', 'execute_campaign')
        execution_type = event.get('execution_type', 'direct')
        rule_name = event.get('rule_name')
        logger.info(
            "Campaign execution started: campaign_id=%s action=%s execution_type=%s rule_name=%s",
            campaign_id, action, execution_type, rule_name,
        )
        
        if not campaign_id:
            raise ValueError("campaign_id is required")
        
        # Generate unique execution ID for tracking
        execution_id = f"exec_{uuid.uuid4().hex[:12]}"
        
        logger.info(f"Executing campaign {campaign_id} (execution_id: {execution_id}, type: {execution_type})")
        
        # Execute the campaign
        result = execute_campaign(
            campaign_id=campaign_id,
            execution_id=execution_id,
            execution_type=execution_type,
            rule_name=rule_name
        )
        
        # Clean up EventBridge rule if it's a one-time scheduled campaign
        if rule_name and execution_type == 'scheduled' and not event.get('is_recurring', False):
            cleanup_eventbridge_rule(rule_name)
        
        logger.info(f"Campaign execution completed: {execution_id}")
        
        return {
            'statusCode': 200,
            'body': json.dumps({
                'success': True,
                'execution_id': execution_id,
                'campaign_id': campaign_id,
                'execution_type': execution_type,
                'result': result
            }, cls=DecimalEncoder)
        }
        
    except Exception as e:
        logger.error(f"Campaign execution failed: {str(e)}", exc_info=True)
        
        # Update campaign status to failed if we have campaign_id
        if 'campaign_id' in event:
            try:
                update_campaign_status(
                    campaign_id=event['campaign_id'],
                    status='failed',
                    execution_result={'error': str(e), 'timestamp': datetime.now(timezone.utc).isoformat()}
                )
            except Exception as update_error:
                logger.error(f"Failed to update campaign status: {update_error}")
        
        return {
            'statusCode': 500,
            'body': json.dumps({
                'success': False,
                'error': str(e),
                'campaign_id': event.get('campaign_id'),
                'execution_type': event.get('execution_type', 'unknown')
            }, cls=DecimalEncoder)
        }


def execute_campaign(campaign_id: str, execution_id: str, execution_type: str, rule_name: Optional[str] = None) -> Dict[str, Any]:
    """
    Execute a complete email marketing campaign.
    
    Args:
        campaign_id: Campaign identifier
        execution_id: Unique execution identifier
        execution_type: Type of execution (scheduled, direct, recurring)
        rule_name: EventBridge rule name (if applicable)
        
    Returns:
        Execution result with statistics and status
    """
    start_time = datetime.now(timezone.utc)
    
    try:
        # 1. Load campaign configuration
        logger.info(f"Loading campaign configuration: {campaign_id}")
        campaign = load_campaign_configuration(campaign_id)
        
        # 2. Validate campaign is ready for execution
        validation_result = validate_campaign_ready(campaign)
        if not validation_result['valid']:
            raise ValueError(f"Campaign not ready: {validation_result['reason']}")
        
        # 3. Update campaign status to running
        update_campaign_status(campaign_id, 'running', {
            'execution_id': execution_id,
            'execution_type': execution_type,
            'start_time': start_time.isoformat(),
            'rule_name': rule_name
        })
        
        # 4. Load segment customer data
        logger.info(f"Loading segment data: {campaign.get('segment_id')}")
        segment_customers = load_segment_customers(campaign['segment_id'])
        
        if not segment_customers:
            raise ValueError(f"No customers found in segment {campaign['segment_id']}")
        
        # 5. Load email template
        logger.info(f"Loading email template: {campaign.get('email_template_name')}")
        template_info = load_email_template(campaign['email_template_name'])
        
        # 6. Execute campaign in batches
        logger.info(f"Executing campaign for {len(segment_customers)} customers")
        execution_result = execute_campaign_batches(
            campaign=campaign,
            customers=segment_customers,
            template_info=template_info,
            execution_id=execution_id
        )
        
        # 7. Calculate final statistics
        end_time = datetime.now(timezone.utc)
        execution_duration = (end_time - start_time).total_seconds()
        
        final_result = {
            'execution_id': execution_id,
            'campaign_id': campaign_id,
            'execution_type': execution_type,
            'start_time': start_time.isoformat(),
            'end_time': end_time.isoformat(),
            'duration_seconds': Decimal(str(execution_duration)),
            'total_customers': len(segment_customers),
            'emails_sent': execution_result['sent'],
            'emails_failed': execution_result['failed'],
            'success_rate': Decimal(str((execution_result['sent'] / len(segment_customers)) * 100)) if segment_customers else Decimal('0'),
            'batches_processed': execution_result['batches_processed'],
            'errors': execution_result['errors']
        }
        
        # 8. Update final campaign status
        final_status = 'completed' if execution_result['sent'] > 0 else 'failed'
        update_campaign_status(campaign_id, final_status, final_result)
        
        logger.info(f"Campaign execution completed: {json.dumps(final_result, default=str)}")
        
        return final_result
        
    except Exception as e:
        logger.error(f"Campaign execution failed: {str(e)}")
        
        # Update campaign status to failed
        error_result = {
            'execution_id': execution_id,
            'error': str(e),
            'timestamp': datetime.now(timezone.utc).isoformat()
        }
        update_campaign_status(campaign_id, 'failed', error_result)
        
        raise


def load_campaign_configuration(campaign_id: str) -> Dict[str, Any]:
    """Load campaign configuration from DynamoDB."""
    try:
        response = campaign_table.get_item(Key={'campaign_id': campaign_id})
        
        if 'Item' not in response:
            raise ValueError(f"Campaign {campaign_id} not found")
        
        campaign = response['Item']
        logger.info(f"Loaded campaign: {campaign.get('name', 'Unnamed')}")
        
        return campaign
        
    except ClientError as e:
        logger.error(f"Failed to load campaign {campaign_id}: {e}")
        raise


def validate_campaign_ready(campaign: Dict[str, Any]) -> Dict[str, Any]:
    """Validate that campaign is ready for execution."""
    campaign_id = campaign.get('campaign_id')
    
    # Check required fields
    required_fields = ['segment_id', 'email_template_name']
    for field in required_fields:
        if not campaign.get(field):
            return {
                'valid': False,
                'reason': f"Missing required field: {field}"
            }
    
    # Check campaign status - allow 'failed' campaigns to be re-executed
    status = campaign.get('status', 'draft')
    invalid_statuses = ['completed', 'deleted']
    if status in invalid_statuses:
        return {
            'valid': False,
            'reason': f"Campaign status is {status}, cannot execute"
        }
    
    # Check if segment is ready
    segment_id = campaign['segment_id']
    try:
        segment_response = segment_table.get_item(Key={'segment_id': segment_id})
        if 'Item' not in segment_response:
            return {
                'valid': False,
                'reason': f"Segment {segment_id} not found"
            }
        
        segment = segment_response['Item']
        segment_status = segment.get('status', 'unknown')
        segment_name = segment.get('name', 'Unnamed')
        
        if segment_status != 'ready':
            # Provide detailed status-specific error messages
            if segment_status == 'processing':
                reason = f"Segment '{segment_name}' ({segment_id}) is still processing. Wait for Athena query to complete."
            elif segment_status == 'failed':
                reason = f"Segment '{segment_name}' ({segment_id}) processing failed. Check segment configuration and regenerate."
            elif segment_status == 'draft':
                reason = f"Segment '{segment_name}' ({segment_id}) is in draft status. Execute the segment query first."
            else:
                reason = f"Segment '{segment_name}' ({segment_id}) status is '{segment_status}', not 'ready'"
                
            return {
                'valid': False,
                'reason': reason
            }
            
    except ClientError as e:
        return {
            'valid': False,
            'reason': f"Failed to validate segment: {str(e)}"
        }
    
    return {'valid': True}


def query_segment_customer_ids(segment_id: str) -> List[str]:
    """Read every customer_id in a segment from CustomerSegmentMembershipTable.

    Mirrors SegmentMembershipStore.query_customers_for_segment in the
    agentcore skill module — kept inline to avoid bundling that module
    into the Lambda asset.
    """
    ids: List[str] = []
    kwargs: Dict[str, Any] = {
        'IndexName': SEGMENT_CUSTOMERS_GSI,
        'KeyConditionExpression': 'segment_id = :sid',
        'ExpressionAttributeValues': {':sid': segment_id},
        'ProjectionExpression': 'customer_id',
    }
    while True:
        resp = membership_table.query(**kwargs)
        for item in resp.get('Items') or []:
            cid = item.get('customer_id')
            if cid:
                ids.append(cid)
        last = resp.get('LastEvaluatedKey')
        if not last:
            break
        kwargs['ExclusiveStartKey'] = last
    return ids


def load_segment_customers(segment_id: str) -> List[Dict[str, Any]]:
    """Load segment recipients: membership DDB → BatchGetItem on CustomerTable.

    Membership reflects the last refresh; the executor never triggers a
    synchronous re-evaluation. CustomerTable lookups still happen at send
    time so personalization uses the latest attributes.
    """
    customer_ids = query_segment_customer_ids(segment_id)
    logger.info(f"Found {len(customer_ids)} customer IDs in segment {segment_id}")

    customers: List[Dict[str, Any]] = []
    for customer_id in customer_ids:
        try:
            customer_response = customer_table.get_item(Key={'customer_id': customer_id})
            if 'Item' in customer_response:
                customer = customer_response['Item']
                if customer.get('email'):
                    customers.append(customer)
                else:
                    logger.warning(f"Customer {customer_id} missing email address")
            else:
                logger.warning(f"Customer {customer_id} not found in DynamoDB")
        except Exception as e:
            logger.warning(f"Failed to load customer {customer_id}: {e}")

    logger.info(f"Loaded {len(customers)} customers with LATEST data from DynamoDB")
    return customers


def resolve_ses_template_name(value: str) -> str:
    """Resolve a campaign's template reference to the SES TemplateName.

    Campaigns store the template ULID (`template_id`) in
    `email_template_name`; SES is keyed by `ses_template_name` on the
    metadata row. Falls back to the name-index GSI for pre-step-3
    campaigns that stored the template's user-facing name, then to the
    raw value for everything else.
    """
    if email_template_metadata_table is None:
        return value
    try:
        # Primary: PK lookup — value is a ULID for new campaigns.
        resp = email_template_metadata_table.get_item(Key={'template_id': value})
        item = resp.get('Item')
        if item and item.get('status') != 'deleted':
            ses_name = item.get('ses_template_name') or value
            if ses_name != value:
                logger.info(f"Resolved template_id {value} -> ses_template_name {ses_name}")
            return ses_name

        # Fallback: name GSI — pre-step-3 campaigns stored the
        # template's user-facing name. The GSI is `name-index` keyed
        # on the lowercased name (see storage-construct.ts).
        gsi_resp = email_template_metadata_table.query(
            IndexName='name-index',
            KeyConditionExpression='name_lower = :n',
            ExpressionAttributeValues={':n': value.lower()},
            Limit=1,
        )
        items = gsi_resp.get('Items') or []
        if items and items[0].get('status') != 'deleted':
            ses_name = items[0].get('ses_template_name') or value
            logger.info(
                f"Resolved legacy template name {value!r} -> "
                f"ses_template_name {ses_name} (via name-index)"
            )
            return ses_name
    except Exception as e:
        logger.warning(f"DDB lookup failed for template ref {value!r}; falling back to raw value: {e}")
    return value


def load_email_template(template_ref: str) -> Dict[str, Any]:
    """Load email template information from SES.

    `template_ref` is the value stored on the campaign — a ULID for new
    campaigns, a raw SES name for legacy ones. We resolve to the
    metadata row's `ses_template_name` before calling SES.
    """
    ses_template_name = resolve_ses_template_name(template_ref)
    try:
        # Get template from SES
        response = sesv2_client.get_email_template(TemplateName=ses_template_name)

        template_content = response['TemplateContent']

        template_info = {
            'template_name': ses_template_name,
            'template_ref': template_ref,
            'subject': template_content.get('Subject', ''),
            'html_part': template_content.get('Html', ''),
            'text_part': template_content.get('Text', ''),
            'created_timestamp': response.get('CreatedTimestamp'),
            'last_updated_timestamp': response.get('LastUpdatedTimestamp')
        }

        logger.info(f"Loaded email template: {ses_template_name}")

        return template_info

    except ClientError as e:
        if e.response['Error']['Code'] == 'NotFoundException':
            raise ValueError(f"Email template {ses_template_name} not found in SES")
        else:
            logger.error(f"Failed to load email template {ses_template_name}: {e}")
            raise


def execute_campaign_batches(
    campaign: Dict[str, Any],
    customers: List[Dict[str, Any]],
    template_info: Dict[str, Any],
    execution_id: str
) -> Dict[str, Any]:
    """Execute campaign by sending emails in batches with comprehensive tagging."""
    
    campaign_id = campaign['campaign_id']
    segment_id = campaign['segment_id']
    template_name = template_info['template_name']
    
    # Execution statistics
    stats = {
        'sent': 0,
        'failed': 0,
        'batches_processed': 0,
        'errors': []
    }
    
    # Process customers in batches
    for i in range(0, len(customers), BATCH_SIZE):
        batch_customers = customers[i:i + BATCH_SIZE]
        batch_number = (i // BATCH_SIZE) + 1
        
        logger.info(f"Processing batch {batch_number}: {len(batch_customers)} customers")
        
        try:
            # Prepare batch for SES
            destinations = []
            
            for customer in batch_customers:
                customer_id = customer.get('customer_id', 'unknown')
                email = customer.get('email')
                
                if not email:
                    logger.warning(f"Skipping customer {customer_id}: no email address")
                    stats['failed'] += 1
                    continue
                
                # Prepare template data for personalization
                template_data = prepare_template_data(customer, campaign)
                
                # Create destination with comprehensive tagging
                destination = {
                    'Destination': {
                        'ToAddresses': [email]
                    },
                    'ReplacementTemplateData': json.dumps(template_data),
                    'ReplacementTags': create_email_tags(
                        campaign_id=campaign_id,
                        campaign_name=campaign.get('name', 'Unnamed Campaign'),
                        segment_id=segment_id,
                        customer_id=customer_id,
                        execution_id=execution_id,
                        batch_number=batch_number
                    )
                }
                
                destinations.append(destination)
            
            if not destinations:
                logger.warning(f"Batch {batch_number}: No valid destinations")
                continue
            
            # Send batch via SES
            batch_result = send_email_batch(
                destinations=destinations,
                template_name=template_name,
                campaign=campaign,
                execution_id=execution_id,
                batch_number=batch_number
            )
            
            # Update statistics
            stats['sent'] += batch_result['sent']
            stats['failed'] += batch_result['failed']
            stats['batches_processed'] += 1
            
            if batch_result['errors']:
                stats['errors'].extend(batch_result['errors'])
            
            # Log batch completion
            logger.info(f"Batch {batch_number} completed: {batch_result['sent']} sent, {batch_result['failed']} failed")
            
        except Exception as e:
            logger.error(f"Batch {batch_number} failed: {str(e)}")
            stats['failed'] += len(batch_customers)
            stats['errors'].append(f"Batch {batch_number}: {str(e)}")
    
    return stats


def sanitize_ses_tag_value(value: str) -> str:
    """
    Sanitize SES tag values to ensure compliance with SES requirements.
    
    SES EmailTags only allow alphanumeric ASCII characters, '_', '-', '.', '@'.
    This function removes or replaces any invalid characters.
    
    Args:
        value: The tag value to sanitize
        
    Returns:
        Sanitized tag value safe for SES
    """
    if not value:
        return value
    
    # Replace common problematic characters
    sanitized = value.replace(':', '-').replace('+', '-').replace(' ', '-')
    
    # Keep only allowed characters: alphanumeric, underscore, hyphen, dot, at-sign
    allowed_chars = []
    for char in sanitized:
        if char.isalnum() or char in '_-.@':
            allowed_chars.append(char)
        else:
            allowed_chars.append('-')  # Replace invalid chars with hyphen
    
    return ''.join(allowed_chars)


def create_email_tags(
    campaign_id: str,
    campaign_name: str,
    segment_id: str,
    customer_id: str,
    execution_id: str,
    batch_number: int
) -> List[Dict[str, str]]:
    """
    Create comprehensive SES EmailTags for analytics and tracking.
    
    These tags enable detailed performance analysis by providing metadata
    about the campaign, segment, customer, and execution context.
    
    CRITICAL: Includes both campaign_id and campaign_name as required by
    the SES analytics pipeline for proper campaign metadata integration.
    
    All IDs are preserved exactly as they appear in DynamoDB.
    Only timestamps are formatted to comply with SES tag requirements.
    """
    
    # Create SES-compliant timestamp (no colons, plus signs, or other invalid characters)
    current_time = datetime.now(timezone.utc)
    sanitized_timestamp = current_time.strftime('%Y-%m-%d_%H-%M-%S')  # Use underscores and hyphens only
    
    tags = [
        # Core campaign identification - preserve exact IDs from DynamoDB
        # CRITICAL: Both campaign_id and campaign_name are required for analytics pipeline
        {'Name': 'campaign_id', 'Value': sanitize_ses_tag_value(campaign_id)},
        {'Name': 'campaign_name', 'Value': sanitize_ses_tag_value(campaign_name)},
        {'Name': 'segment_id', 'Value': sanitize_ses_tag_value(segment_id)},
        {'Name': 'customer_id', 'Value': sanitize_ses_tag_value(customer_id)},
        
        # Execution tracking
        {'Name': 'execution_id', 'Value': sanitize_ses_tag_value(execution_id)},
        {'Name': 'batch_number', 'Value': str(batch_number)},
        {'Name': 'send_timestamp', 'Value': sanitized_timestamp},
        
        # System metadata
        {'Name': 'environment', 'Value': sanitize_ses_tag_value(ENVIRONMENT)},
        {'Name': 'lambda_function', 'Value': 'campaign-executor'},
        {'Name': 'email_system', 'Value': 'ai-email-marketing'},
        
        # Analytics categories
        {'Name': 'email_type', 'Value': 'campaign'},
        {'Name': 'automation_level', 'Value': 'automated'},
        {'Name': 'personalization', 'Value': 'enabled'},
        
        # Additional time-based tags for analytics
        {'Name': 'send_date', 'Value': current_time.strftime('%Y-%m-%d')},
        {'Name': 'send_hour', 'Value': current_time.strftime('%H')},
        {'Name': 'send_day_of_week', 'Value': current_time.strftime('%A')}
    ]
    
    return tags


def prepare_template_data(customer: Dict[str, Any], campaign: Dict[str, Any]) -> Dict[str, str]:
    """Prepare personalized template data for the customer."""
    
    # Extract customer information with defaults
    customer_data = {
        'customer_id': customer.get('customer_id', 'unknown'),
        'email': customer.get('email', ''),
        'first_name': customer.get('first_name', 'Valued Customer'),
        'last_name': customer.get('last_name', ''),
        'full_name': f"{customer.get('first_name', 'Valued')} {customer.get('last_name', 'Customer')}".strip(),
        'city': customer.get('city', ''),
        'plan': customer.get('plan', 'Standard'),
        'total_spent': str(customer.get('total_spent', '0')),
        'registration_date': customer.get('registration_date', ''),
        'last_active_date': customer.get('last_active_date', '')
    }
    
    # Add campaign information
    campaign_data = {
        'campaign_name': campaign.get('name', 'Email Campaign'),
        'campaign_description': campaign.get('description', ''),
        'unsubscribe_url': f"https://example.com/unsubscribe?customer_id={customer_data['customer_id']}&campaign_id={campaign['campaign_id']}",
        'preferences_url': f"https://example.com/preferences?customer_id={customer_data['customer_id']}"
    }
    
    # Combine all template data
    template_data = {**customer_data, **campaign_data}
    
    return template_data


def send_email_batch(
    destinations: List[Dict[str, Any]],
    template_name: str,
    campaign: Dict[str, Any],
    execution_id: str,
    batch_number: int
) -> Dict[str, Any]:
    """Send a batch of emails via SES with comprehensive EmailTags."""
    
    batch_stats = {
        'sent': 0,
        'failed': 0,
        'errors': []
    }
    
    try:
        # Prepare SES templated email request
        from_email = campaign.get('from_email', DEFAULT_FROM_EMAIL)
        
        # Send individual templated emails with EmailTags
        for destination in destinations:
            customer_email = destination['Destination']['ToAddresses'][0]
            template_data = destination['ReplacementTemplateData']
            email_tags = destination['ReplacementTags']
            
            # Extract customer_id from template data for tracking
            template_data_dict = json.loads(template_data)
            customer_id = template_data_dict.get('customer_id', 'unknown')
            
            try:
                # Send templated email with EmailTags
                response = sesv2_client.send_email(
                    FromEmailAddress=from_email,
                    Destination={
                        'ToAddresses': [customer_email]
                    },
                    Content={
                        'Template': {
                            'TemplateName': template_name,
                            'TemplateData': template_data
                        }
                    },
                    EmailTags=email_tags,  # SES EmailTags for analytics
                    ConfigurationSetName=DEFAULT_CONFIGURATION_SET
                )
                
                message_id = response.get('MessageId')
                
                # Record successful delivery
                record_email_delivery(
                    campaign_id=campaign['campaign_id'],
                    customer_id=customer_id,
                    email=customer_email,
                    message_id=message_id,
                    execution_id=execution_id,
                    batch_number=batch_number,
                    status='sent'
                )
                
                batch_stats['sent'] += 1
                
            except ClientError as e:
                error_code = e.response['Error']['Code']
                error_message = e.response['Error']['Message']
                
                logger.error(f"SES send failed for {customer_email}: {error_code} - {error_message}")
                
                # Record failed delivery
                record_email_delivery(
                    campaign_id=campaign['campaign_id'],
                    customer_id=customer_id,
                    email=customer_email,
                    message_id=None,
                    execution_id=execution_id,
                    batch_number=batch_number,
                    status='failed',
                    error=f"{error_code}: {error_message}"
                )
                
                batch_stats['failed'] += 1
                batch_stats['errors'].append(f"{customer_email}: {error_code} - {error_message}")
        
        logger.info(f"Batch {batch_number} completed: {batch_stats['sent']} sent, {batch_stats['failed']} failed")
        
    except Exception as e:
        logger.error(f"Unexpected error sending batch: {str(e)}")
        batch_stats['failed'] = len(destinations)
        batch_stats['errors'].append(f"Unexpected error: {str(e)}")
    
    return batch_stats


def create_default_email_tags(campaign: Dict[str, Any], execution_id: str, batch_number: int) -> List[Dict[str, str]]:
    """Create default email tags applied to all emails in the batch."""
    
    current_time = datetime.now(timezone.utc)
    
    return [
        {'Name': 'campaign_id', 'Value': sanitize_ses_tag_value(campaign['campaign_id'])},
        {'Name': 'campaign_name', 'Value': sanitize_ses_tag_value(campaign.get('name', 'Unnamed Campaign'))},
        {'Name': 'execution_id', 'Value': sanitize_ses_tag_value(execution_id)},
        {'Name': 'batch_number', 'Value': str(batch_number)},
        {'Name': 'environment', 'Value': sanitize_ses_tag_value(ENVIRONMENT)},
        {'Name': 'send_date', 'Value': current_time.strftime('%Y-%m-%d')},
        {'Name': 'send_hour', 'Value': current_time.strftime('%H')},
        {'Name': 'automation', 'Value': 'lambda_executor'}
    ]


def record_email_delivery(
    campaign_id: str,
    customer_id: str,
    email: str,
    message_id: Optional[str],
    execution_id: str,
    batch_number: int,
    status: str,
    error: Optional[str] = None
) -> None:
    """Record email delivery attempt in DynamoDB for tracking and analytics."""
    
    try:
        delivery_timestamp = datetime.now(timezone.utc).isoformat()
        
        delivery_record = {
            'campaign_id': campaign_id,
            'delivery_timestamp': delivery_timestamp,
            'customer_id': customer_id,
            'recipient_email': email,
            'message_id': message_id,
            'execution_id': execution_id,
            'batch_number': batch_number,
            'delivery_status': status,
            'created_at': delivery_timestamp
        }
        
        if error:
            delivery_record['error_message'] = error
        
        # Store in email delivery table
        email_delivery_table.put_item(Item=delivery_record)
        
    except Exception as e:
        logger.error(f"Failed to record email delivery: {str(e)}")
        # Don't raise - this is tracking only, shouldn't fail the campaign


def update_campaign_status(campaign_id: str, status: str, execution_result: Dict[str, Any]) -> None:
    """Update campaign status and execution results in DynamoDB."""

    try:
        update_expression = "SET #status = :status, updated_date = :updated_date, execution_result = :result"
        expression_values = {
            ':status': status,
            ':updated_date': datetime.now(timezone.utc).isoformat(),
            ':result': execution_result
        }

        # Add execution date for completed campaigns
        if status == 'completed':
            update_expression += ", execution_date = :exec_date"
            expression_values[':exec_date'] = datetime.now(timezone.utc).isoformat()

        campaign_table.update_item(
            Key={'campaign_id': campaign_id},
            UpdateExpression=update_expression,
            ExpressionAttributeNames={'#status': 'status'},
            ExpressionAttributeValues=expression_values
        )

        logger.info(f"Updated campaign {campaign_id} status to {status}")

        # Mirror the terminal status onto the nested `scheduling` map.
        # The scheduling skill writes scheduling.status='executing' when
        # it kicks off the Lambda; without this the FE detail panel
        # keeps showing "Scheduling Status: executing" forever after the
        # campaign finishes.
        # Done as a separate UpdateItem with a guard so the main status
        # write is never blocked: nested SET on a path whose parent
        # doesn't exist throws ValidationException, which we'd rather
        # log than crash on.
        terminal_scheduling_status = {
            'completed': 'completed',
            'failed': 'failed',
        }.get(status)
        if terminal_scheduling_status:
            try:
                campaign_table.update_item(
                    Key={'campaign_id': campaign_id},
                    UpdateExpression="SET #scheduling.#sched_status = :sched_status",
                    ConditionExpression="attribute_exists(#scheduling)",
                    ExpressionAttributeNames={
                        '#scheduling': 'scheduling',
                        '#sched_status': 'status',
                    },
                    ExpressionAttributeValues={
                        ':sched_status': terminal_scheduling_status,
                    },
                )
            except ClientError as e:
                # ConditionalCheckFailedException = no `scheduling` map
                # on the row (legacy campaign). Anything else is logged
                # but not raised — the primary status update succeeded.
                code = e.response.get('Error', {}).get('Code')
                if code != 'ConditionalCheckFailedException':
                    logger.warning(
                        f"Could not update scheduling.status for {campaign_id}: {code} - {e}"
                    )

    except Exception as e:
        logger.error(f"Failed to update campaign status: {str(e)}")
        raise


def cleanup_eventbridge_rule(rule_name: str) -> None:
    """Clean up EventBridge rule after one-time campaign execution."""
    
    try:
        # Remove targets first
        events_client.remove_targets(
            Rule=rule_name,
            Ids=['1']
        )
        
        # Delete the rule
        events_client.delete_rule(Name=rule_name)
        
        logger.info(f"Cleaned up EventBridge rule: {rule_name}")
        
    except ClientError as e:
        if e.response['Error']['Code'] != 'ResourceNotFoundException':
            logger.warning(f"Failed to cleanup EventBridge rule {rule_name}: {e}")
    except Exception as e:
        logger.warning(f"Unexpected error cleaning up rule {rule_name}: {e}")
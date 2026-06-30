"""
Campaign Management Skill for Multi-Skill Email Marketing Architecture.

Specialized skill for managing email marketing campaigns including creation,
lifecycle management, and DynamoDB integration for campaign storage.

Updated to use new campaign schema without user_id dependency.
"""

import structlog
from typing import Dict, List, Any, Optional
from datetime import datetime, timedelta
import boto3
import json
import uuid
from botocore.exceptions import ClientError
from dataclasses import dataclass, field
from enum import Enum
from decimal import Decimal

# Import Strands SDK for tool decoration
try:
    from strands import tool
    STRANDS_AVAILABLE = True
except ImportError:
    # Fallback decorator for development
    def tool(func):
        return func
    STRANDS_AVAILABLE = False

from .base_skill import BaseSkill
from .campaign_analytics_cache_store import CampaignAnalyticsCacheStore
from .template_metadata_store import TemplateMetadataStore
from .ui_response_helper import NavAction, campaign_ui
from . import kb_search

logger = structlog.get_logger(__name__)


class CampaignStatus(Enum):
    """Campaign status enumeration."""
    DRAFT = 'draft'
    ACTIVE = 'active'
    PAUSED = 'paused'
    COMPLETED = 'completed'
    DELETED = 'deleted'


@dataclass
class Campaign:
    """Campaign data model for the new schema."""
    campaign_id: str
    name: str
    description: Optional[str] = None
    email_template_name: Optional[str] = None
    segment_id: Optional[str] = None
    from_email: Optional[str] = None
    scheduling: Optional[Dict] = None
    status: str = CampaignStatus.DRAFT.value
    created_date: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    updated_date: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    execution_date: Optional[str] = None
    # State-based confirmation fields
    requires_confirmation: bool = True
    confirmation_status: str = 'pending'  # pending|confirmed|rejected
    confirmed_at: Optional[str] = None
    confirmed_by: Optional[str] = None
    
    def to_dynamodb_item(self) -> Dict[str, Any]:
        """Convert to DynamoDB item format."""
        item = {
            'campaign_id': self.campaign_id,
            'name': self.name,
            'status': self.status,
            'created_date': self.created_date,
            'updated_date': self.updated_date,
            # State-based confirmation fields
            'requires_confirmation': self.requires_confirmation,
            'confirmation_status': self.confirmation_status
        }
        
        # Add optional fields if they exist
        if self.description:
            item['description'] = self.description
        if self.email_template_name:
            item['email_template_name'] = self.email_template_name
        if self.segment_id:
            item['segment_id'] = self.segment_id
        if self.from_email:
            item['from_email'] = self.from_email
        if self.scheduling:
            item['scheduling'] = self.scheduling
        if self.execution_date:
            item['execution_date'] = self.execution_date
        if self.confirmed_at:
            item['confirmed_at'] = self.confirmed_at
        if self.confirmed_by:
            item['confirmed_by'] = self.confirmed_by
            
        return item
    
    @classmethod
    def from_dynamodb_item(cls, item: Dict[str, Any]) -> 'Campaign':
        """Create from DynamoDB item."""
        return cls(
            campaign_id=item['campaign_id'],
            name=item['name'],
            description=item.get('description'),
            email_template_name=item.get('email_template_name'),
            segment_id=item.get('segment_id'),
            from_email=item.get('from_email'),
            scheduling=item.get('scheduling'),
            status=item.get('status', CampaignStatus.DRAFT.value),
            created_date=item.get('created_date', datetime.utcnow().isoformat()),
            updated_date=item.get('updated_date', datetime.utcnow().isoformat()),
            execution_date=item.get('execution_date'),
            # State-based confirmation fields (with defaults for backward compatibility)
            requires_confirmation=item.get('requires_confirmation', True),
            confirmation_status=item.get('confirmation_status', 'pending'),
            confirmed_at=item.get('confirmed_at'),
            confirmed_by=item.get('confirmed_by')
        )


class CampaignManagementSkill(BaseSkill):
    """
    Specialized skill for managing email marketing campaigns.
    
    Provides comprehensive campaign management including creation, lifecycle
    tracking, and DynamoDB integration for persistent storage.
    """
    
    def __init__(self):
        super().__init__(
            skill_name="CampaignManagementSkill",
            description="Email marketing campaign creation, management, and lifecycle tracking"
        )
        
        # Get table name from registry
        self.campaigns_table_name = self.get_table_name('campaign')
        
        # Initialize AWS clients immediately (synchronous) - like EmailTemplateSkill
        try:
            dynamodb_client = self.get_aws_client('dynamodb')
            self.logger.info("DynamoDB client initialized successfully in __init__")
            
            # Create DynamoDB resource from client
            self.dynamodb = boto3.resource('dynamodb', region_name=self.aws_region)
            
            # Initialize campaigns table
            self.campaigns_table = self.dynamodb.Table(self.campaigns_table_name)
            self.logger.info(f"Campaigns table initialized: {self.campaigns_table_name}")
        except Exception as e:
            self.logger.error(f"Failed to initialize DynamoDB client in __init__: {e}")
            self.dynamodb = None
            self.campaigns_table = None
        
        # Lazy: only built when a campaign references a template (kept off
        # the hot path so a missing EMAIL_TEMPLATE_METADATA_TABLE_NAME
        # doesn't kill all campaign ops).
        self._template_metadata_store: Optional[TemplateMetadataStore] = None

        # Analytics cache sidecar — read-only here; the orchestrator
        # owns the prose-summary write via set_campaign_analytics_summary,
        # the FE owns the bulk row write. Best-effort init: a missing
        # CAMPAIGN_ANALYTICS_CACHE_TABLE_NAME shouldn't sink the skill.
        self.analytics_cache_store: Optional[CampaignAnalyticsCacheStore] = None
        if self.dynamodb is not None:
            try:
                self.analytics_cache_store = CampaignAnalyticsCacheStore(
                    region_name=self.aws_region,
                    dynamodb_resource=self.dynamodb,
                )
                self.logger.info("Campaign analytics cache store initialized")
            except Exception as e:
                self.logger.warning(
                    f"Failed to initialize CampaignAnalyticsCacheStore (continuing without): {e}"
                )

        self.logger.info(f"CampaignManagementSkill initialized with table: {self.campaigns_table_name}")
    
    async def initialize_skill(self) -> None:
        """Initialize skill-specific resources and configurations."""
        try:
            self.logger.info("Initializing CampaignManagementSkill...")
            
            # Ensure DynamoDB resources are available (try again if they failed in __init__)
            if self.campaigns_table is None:
                self.logger.info("Retrying DynamoDB initialization...")
                try:
                    dynamodb_client = self.get_aws_client('dynamodb')
                    self.logger.info("✅ DynamoDB client initialized successfully")
                    
                    # Create DynamoDB resource from client
                    self.dynamodb = boto3.resource('dynamodb', region_name=self.aws_region)
                    
                    # Initialize campaigns table
                    self.campaigns_table = self.dynamodb.Table(self.campaigns_table_name)
                    self.logger.info(f"✅ Connected to campaigns table: {self.campaigns_table_name}")
                except Exception as e:
                    self.logger.error(f"❌ Failed to initialize DynamoDB resources: {e}")
                    self.campaigns_table = None
                    # Don't raise the exception - let the skill work in degraded mode
                    self.logger.warning("⚠️ CampaignManagementSkill will operate in degraded mode without DynamoDB")
            
            # Test table access if available
            if self.campaigns_table:
                try:
                    # Test table access by loading table metadata
                    self.campaigns_table.load()
                    
                    # Verify table is active
                    table_status = self.campaigns_table.table_status
                    if table_status != 'ACTIVE':
                        self.logger.warning(f"⚠️ Campaigns table status is {table_status}, not ACTIVE")
                    else:
                        self.logger.info(f"✅ Campaigns table is ACTIVE")
                except Exception as e:
                    self.logger.error(f"❌ Failed to test table access: {e}")
                    self.campaigns_table = None
            
            self.logger.info("CampaignManagementSkill initialization complete")
            
        except Exception as e:
            self.logger.error(f"❌ Failed to initialize CampaignManagementSkill: {e}")
            # Don't raise - allow skill to be created but mark as degraded
            self.campaigns_table = None
    
    def get_tool_list(self) -> List[str]:
        """Get list of available tools for this skill."""
        tools = [
            'create_campaign',
            'list_campaigns',
            'get_campaign_details',
            'update_campaign',
            'delete_campaign',
            'list_ses_identities',
            'validate_sender_identity',
            'validate_campaign_readiness'
        ]
        # KB-gated: search_* only registers when the runtime has a KB
        # attached (env var KNOWLEDGE_BASE_ID set by AgentCoreConstruct).
        if kb_search.kb_enabled():
            tools.append('search_campaigns')
        return tools
    
    # ==================== SES IDENTITY VALIDATION ====================
    
    async def list_ses_identities(self) -> dict:
        """
        List all verified SES identities (email addresses and domains).
        
        Returns:
            Dictionary containing verified identities with their verification status
        """
        start_time = datetime.now()
        
        try:
            self.logger.info("Listing SES verified identities")
            
            # Get SES client
            ses_client = self.get_aws_client('sesv2')
            
            # List all identities
            response = ses_client.list_email_identities()
            identities = response.get('EmailIdentities', [])
            
            # Get detailed information for each identity
            identity_details = []
            
            for identity_info in identities:
                identity_name = identity_info.get('IdentityName', '')
                identity_type = identity_info.get('IdentityType', 'EMAIL_ADDRESS')
                
                try:
                    # Get detailed identity information
                    detail_response = ses_client.get_email_identity(EmailIdentity=identity_name)
                    
                    identity_detail = {
                        'identity': identity_name,
                        'type': identity_type,
                        'verified': detail_response.get('VerifiedForSendingStatus', False),
                        'dkim_enabled': detail_response.get('DkimAttributes', {}).get('Status') == 'SUCCESS',
                        'feedback_forwarding_enabled': detail_response.get('FeedbackForwardingStatus', False),
                        'policies': detail_response.get('Policies', {}),
                        'tags': detail_response.get('Tags', [])
                    }
                    
                    # For domain identities, list possible email addresses
                    if identity_type == 'DOMAIN':
                        identity_detail['example_addresses'] = [
                            f"noreply@{identity_name}",
                            f"marketing@{identity_name}",
                            f"campaigns@{identity_name}",
                            f"info@{identity_name}"
                        ]
                    
                    identity_details.append(identity_detail)
                    
                except Exception as e:
                    self.logger.warning(f"Failed to get details for identity {identity_name}: {e}")
                    # Add basic info even if details fail
                    identity_details.append({
                        'identity': identity_name,
                        'type': identity_type,
                        'verified': False,
                        'error': str(e)
                    })
            
            # Separate verified and unverified identities
            verified_identities = [i for i in identity_details if i.get('verified', False)]
            unverified_identities = [i for i in identity_details if not i.get('verified', False)]
            
            # Create helpful summary
            verified_domains = [i['identity'] for i in verified_identities if i.get('type') == 'DOMAIN']
            verified_emails = [i['identity'] for i in verified_identities if i.get('type') == 'EMAIL_ADDRESS']
            
            summary_message = f"📊 SES Identity Summary:\n"
            summary_message += f"✅ {len(verified_identities)} verified identities ({len(verified_domains)} domains, {len(verified_emails)} email addresses)\n"
            summary_message += f"⏳ {len(unverified_identities)} unverified identities\n\n"
            
            if verified_domains:
                summary_message += f"🌐 Verified Domains (allow any email under these domains):\n"
                for domain in verified_domains:
                    summary_message += f"  • {domain} (e.g., marketing@{domain}, noreply@{domain})\n"
                summary_message += "\n"
            
            if verified_emails:
                summary_message += f"📧 Verified Email Addresses:\n"
                for email in verified_emails:
                    summary_message += f"  • {email}\n"
                summary_message += "\n"
            
            if not verified_identities:
                summary_message += "⚠️  No verified identities found. You need to verify at least one email address or domain in AWS SES Console before creating campaigns.\n"
            
            execution_time = Decimal(str(int((datetime.now() - start_time).total_seconds() * 1000)))
            
            return self.create_response(
                success=True,
                data={
                    'total_identities': len(identity_details),
                    'verified_count': len(verified_identities),
                    'unverified_count': len(unverified_identities),
                    'verified_identities': verified_identities,
                    'unverified_identities': unverified_identities,
                    'all_identities': identity_details,
                    'verified_domains': verified_domains,
                    'verified_emails': verified_emails
                },
                message=summary_message,
                tool_name='list_ses_identities',
                execution_time_ms=execution_time,
                next_actions=[
                    "Select verified identity for campaign",
                    "Verify additional identities if needed",
                    "Configure DKIM for better deliverability"
                ],
                ui_components={
                    'identity_selector': {
                        'verified_identities': verified_identities,
                        'selection_required': True,
                        'field_name': 'from_email'
                    }
                }
            )
            
        except Exception as e:
            return self.handle_error(e, 'list_ses_identities', "list SES verified identities")
    
    async def validate_sender_identity(self, sender_email: str) -> dict:
        """
        Validate that a sender email address is verified in SES.
        
        Args:
            sender_email: Email address to validate
            
        Returns:
            Validation result with identity details
        """
        start_time = datetime.now()
        
        try:
            self.logger.info(f"Validating sender identity: {sender_email}")
            
            if not sender_email or '@' not in sender_email:
                return self.create_response(
                    success=False,
                    data={'error': 'Invalid email format'},
                    message=f"Invalid email address format: {sender_email}",
                    tool_name='validate_sender_identity'
                )
            
            # Extract domain from email
            email_domain = sender_email.split('@')[1]
            
            # Get SES client
            ses_client = self.get_aws_client('sesv2')
            
            # Check if exact email is verified
            email_verified = False
            domain_verified = False
            identity_details = {}
            
            try:
                # Check exact email identity
                self.logger.info(f"🔍 Checking if specific email '{sender_email}' is verified in SES...")
                email_response = ses_client.get_email_identity(EmailIdentity=sender_email)
                email_verified = email_response.get('VerifiedForSendingStatus', False)
                self.logger.info(f"📧 Email '{sender_email}' verification status: {email_verified}")
                if email_verified:
                    identity_details = {
                        'identity': sender_email,
                        'type': 'EMAIL_ADDRESS',
                        'verified': True,
                        'dkim_enabled': email_response.get('DkimAttributes', {}).get('Status') == 'SUCCESS'
                    }
            except ClientError as e:
                if e.response['Error']['Code'] == 'NotFoundException':
                    self.logger.info(f"📧 Email '{sender_email}' not found as specific identity (expected for domain-verified emails)")
                else:
                    self.logger.warning(f"❌ Error checking email identity {sender_email}: {e}")
            
            # If email not verified, check if domain is verified
            if not email_verified:
                self.logger.info(f"🌐 Email not specifically verified, checking if domain '{email_domain}' is verified...")
                try:
                    domain_response = ses_client.get_email_identity(EmailIdentity=email_domain)
                    domain_verified = domain_response.get('VerifiedForSendingStatus', False)
                    self.logger.info(f"🌐 Domain '{email_domain}' verification status: {domain_verified}")
                    if domain_verified:
                        self.logger.info(f"✅ Domain '{email_domain}' is verified! Email '{sender_email}' is allowed.")
                        identity_details = {
                            'identity': email_domain,
                            'type': 'DOMAIN',
                            'verified': True,
                            'dkim_enabled': domain_response.get('DkimAttributes', {}).get('Status') == 'SUCCESS',
                            'allows_email': sender_email
                        }
                    else:
                        self.logger.warning(f"❌ Domain '{email_domain}' is not verified in SES")
                except ClientError as e:
                    if e.response['Error']['Code'] == 'NotFoundException':
                        self.logger.warning(f"❌ Domain '{email_domain}' not found in SES identities")
                    else:
                        self.logger.warning(f"❌ Error checking domain identity {email_domain}: {e}")
                        # Log the full error for debugging
                        self.logger.warning(f"Full error details: {e.response}")
            else:
                self.logger.info(f"✅ Email '{sender_email}' is specifically verified in SES")
            
            # Determine overall validation result
            is_valid = email_verified or domain_verified
            validation_method = 'email_identity' if email_verified else 'domain_identity' if domain_verified else 'none'
            
            self.logger.info(f"🎯 Final validation result for '{sender_email}':")
            self.logger.info(f"   - Email verified: {email_verified}")
            self.logger.info(f"   - Domain verified: {domain_verified}")
            self.logger.info(f"   - Overall valid: {is_valid}")
            self.logger.info(f"   - Validation method: {validation_method}")
            
            execution_time = Decimal(str(int((datetime.now() - start_time).total_seconds() * 1000)))
            
            if is_valid:
                validation_details = f"✅ Email validation successful!\n\n"
                if email_verified:
                    validation_details += f"📧 Specific email address '{sender_email}' is verified in SES"
                elif domain_verified:
                    validation_details += f"🌐 Domain '{email_domain}' is verified in SES, which allows sending from '{sender_email}'"
                
                return self.create_response(
                    success=True,
                    data={
                        'sender_email': sender_email,
                        'is_valid': True,
                        'validation_method': validation_method,
                        'identity_details': identity_details,
                        'email_verified': email_verified,
                        'domain_verified': domain_verified,
                        'email_domain': email_domain
                    },
                    message=validation_details,
                    tool_name='validate_sender_identity',
                    execution_time_ms=execution_time
                )
            else:
                return self.create_response(
                    success=False,
                    data={
                        'sender_email': sender_email,
                        'is_valid': False,
                        'validation_method': 'none',
                        'email_verified': False,
                        'domain_verified': False,
                        'error': 'Neither email address nor domain is verified in SES',
                        'email_domain': email_domain,
                        'verification_options': [
                            f"Verify the specific email address '{sender_email}' in SES",
                            f"Verify the entire domain '{email_domain}' in SES (allows any email under this domain)",
                            "Use a different email address from an already verified domain"
                        ]
                    },
                    message=f"❌ Sender email '{sender_email}' cannot be used because neither the specific email address nor the domain '{email_domain}' is verified in Amazon SES.\n\n🔧 To fix this, you can:\n1. Verify the domain '{email_domain}' in SES (recommended - allows any email under this domain)\n2. Verify the specific email '{sender_email}' in SES\n3. Use an email address from an already verified domain\n\n💡 Domain verification is preferred as it allows you to use any email address under that domain (e.g., marketing@{email_domain}, noreply@{email_domain}, etc.)",
                    tool_name='validate_sender_identity',
                    execution_time_ms=execution_time,
                    next_actions=[
                        f"Verify domain '{email_domain}' in AWS SES Console",
                        f"Or verify specific email '{sender_email}' in AWS SES Console", 
                        "Use list_ses_identities to see currently verified identities",
                        "Choose a different verified sender identity"
                    ]
                )
                
        except Exception as e:
            return self.handle_error(e, 'validate_sender_identity', f"validate sender identity {sender_email}")

    async def validate_campaign_readiness(self, campaign_id: str, schedule_time: str = None) -> dict:
        """
        Comprehensive validation of campaign readiness for execution.
        
        This method delegates to the dedicated CampaignValidationSkill for comprehensive
        validation while keeping the interface available through the campaign management agent.
        
        Args:
            campaign_id: Campaign ID to validate
            schedule_time: Optional schedule time for future scheduling validation
            
        Returns:
            Comprehensive validation result with detailed feedback
        """
        try:
            self.logger.info(f"🔍 Delegating comprehensive campaign validation to validation skill: {campaign_id}")
            
            # Use the dedicated campaign validation skill
            from .campaign_validation_skill import CampaignValidationSkill
            validation_skill = CampaignValidationSkill()
            await validation_skill.initialize_skill()
            
            # Delegate to the validation skill
            return await validation_skill.validate_campaign_for_execution(campaign_id, schedule_time)
            
        except Exception as e:
            return self.handle_error(e, 'validate_campaign_readiness', f"validate campaign readiness for '{campaign_id}'")

    async def resolve_segment_id(self, segment_id: str) -> dict:
        """
        Resolve segment name to segment ID if needed.
        
        If segment_id looks like a name (doesn't start with 'seg'), try to resolve it
        to the actual segment ID using the customer segmentation skill.
        
        Args:
            segment_id: Segment ID or name to resolve
            
        Returns:
            Dictionary with resolved segment_id or error information
        """
        try:
            if not segment_id:
                return {'success': True, 'segment_id': segment_id}
            
            # If it already starts with 'seg', it's likely already an ID
            if segment_id.startswith('seg'):
                return {'success': True, 'segment_id': segment_id}
            
            # This might be a segment name instead of ID - try to resolve it
            self.logger.info(f"🔍 Attempting to resolve segment name '{segment_id}' to segment ID...")
            
            try:
                from .customer_segmentation_skill import CustomerSegmentationSkill
                segmentation_skill = CustomerSegmentationSkill()
                await segmentation_skill.initialize_skill()
                
                # Try to find segment by name
                result = await segmentation_skill.find_segment_by_name(segment_id)
                
                if result.get('success') and result.get('data', {}).get('segment_id'):
                    resolved_segment_id = result['data']['segment_id']
                    self.logger.info(f"✅ Resolved segment name '{segment_id}' → '{resolved_segment_id}'")
                    return {'success': True, 'segment_id': resolved_segment_id, 'was_resolved': True}
                else:
                    self.logger.warning(f"❌ Could not resolve segment name '{segment_id}' to a valid segment ID")
                    return {
                        'success': False, 
                        'segment_id': segment_id, 
                        'error': f"Could not resolve segment name '{segment_id}' to a valid segment ID"
                    }
                    
            except Exception as e:
                self.logger.error(f"❌ Error resolving segment name '{segment_id}': {e}")
                return {
                    'success': False, 
                    'segment_id': segment_id, 
                    'error': f"Error resolving segment name: {str(e)}"
                }
                
        except Exception as e:
            return self.handle_error(e, 'resolve_segment_id', f"resolve segment ID for '{segment_id}'")

    # ==================== HELPER METHODS ====================
    
    async def _validate_segment_id(self, segment_id: str, operation: str = 'campaign operation') -> dict:
        """
        Validate segment ID format, existence, and readiness.
        
        Args:
            segment_id: Segment ID to validate
            operation: Operation name for error messages (e.g., 'create_campaign', 'update_campaign')
            
        Returns:
            Validation result with success status and error details if validation fails
        """
        if not segment_id:
            return {'success': True}  # No segment ID provided is valid (optional field)
        
        # Format validation
        if not segment_id.startswith('seg'):
            self.logger.error(f"❌ INVALID SEGMENT ID: '{segment_id}' appears to be a segment name, not ID")
            return {
                'success': False,
                'error_response': self.create_response(
                    success=False,
                    data={
                        'error': 'Invalid segment ID format',
                        'provided_value': segment_id,
                        'expected_format': 'segxxxxxxxxxx'
                    },
                    message=f"Invalid segment ID '{segment_id}'. Segment IDs must start with 'seg' prefix. This appears to be a segment name instead of an ID.",
                    tool_name=operation,
                    next_actions=[
                        "Use find_segment_by_name to get the correct segment ID",
                        "Verify segment exists and is ready",
                        "Check segment naming conventions"
                    ]
                )
            }
        
        # Existence and status validation
        self.logger.info(f"Validating segment existence: {segment_id}")
        try:
            segments_table_name = self.get_table_name('segment')
            segments_table = self.dynamodb.Table(segments_table_name)
            if not segments_table:
                self.logger.warning("Segments table not available - skipping segment validation")
                return {'success': True}  # Skip validation if table not available
            
            segment_response = segments_table.get_item(Key={'segment_id': segment_id})
            if 'Item' not in segment_response:
                return {
                    'success': False,
                    'error_response': self.create_response(
                        success=False,
                        data={
                            'error': 'Segment not found',
                            'segment_id': segment_id
                        },
                        message=f"Segment '{segment_id}' does not exist in the database. Please create the segment first or use an existing segment ID.",
                        tool_name=operation,
                        next_actions=[
                            "Create the segment first using customer segmentation tools",
                            "Use list_segments to see available segments",
                            "Verify the segment ID is correct"
                        ]
                    )
                }
            
            segment_item = segment_response['Item']
            segment_status = segment_item.get('status', 'unknown')
            segment_name = segment_item.get('name', 'Unnamed')
            # Segment row field is `member_count` (see
            # customer_segmentation_skill.Segment.to_dynamodb_item) —
            # `customer_count` was a stale alias that always returned 0.
            customer_count = segment_item.get('member_count', 0)
            
            if segment_status != 'ready':
                # Provide detailed status-specific error messages
                if segment_status == 'processing':
                    status_message = f"Segment '{segment_name}' ({segment_id}) is still processing. The Athena query is running and customer data is not yet available. This usually takes 1-3 minutes."
                    next_actions = [
                        "Wait 1-3 minutes for Athena query to complete",
                        "Check segment status using customer segmentation tools",
                        "Use a different ready segment"
                    ]
                elif segment_status == 'failed':
                    status_message = f"Segment '{segment_name}' ({segment_id}) processing failed. The Athena query encountered an error. Check the segment configuration and regenerate."
                    next_actions = [
                        "Check segment query syntax and configuration",
                        "Regenerate the segment with corrected settings",
                        "Use a different ready segment"
                    ]
                elif segment_status == 'draft':
                    status_message = f"Segment '{segment_name}' ({segment_id}) is in draft status. Execute the segment query to generate customer data before using in campaigns."
                    next_actions = [
                        "Execute the segment query to generate customer data",
                        "Wait for processing to complete",
                        "Use a different ready segment"
                    ]
                else:
                    status_message = f"Segment '{segment_name}' ({segment_id}) has status '{segment_status}' but needs 'ready' status for campaign use."
                    next_actions = [
                        "Check segment status using customer segmentation tools",
                        "Wait for segment processing if in progress",
                        "Use a different ready segment"
                    ]
                
                return {
                    'success': False,
                    'error_response': self.create_response(
                        success=False,
                        data={
                            'error': 'Segment not ready',
                            'segment_id': segment_id,
                            'segment_name': segment_name,
                            'current_status': segment_status,
                            'required_status': 'ready'
                        },
                        message=status_message,
                        tool_name=operation,
                        next_actions=next_actions
                    )
                }
            
            self.logger.info(f"✅ Segment '{segment_name}' ({segment_id}) is ready with {customer_count} customers")
            return {'success': True}
            
        except Exception as e:
            self.logger.error(f"Error validating segment {segment_id}: {e}")
            return {
                'success': False,
                'error_response': self.create_response(
                    success=False,
                    data={
                        'error': 'Segment validation failed',
                        'segment_id': segment_id,
                        'details': str(e)
                    },
                    message=f"Could not validate segment '{segment_id}': {str(e)}",
                    tool_name=operation
                )
            }

    async def _validate_and_handle_segment(self, segment_id: str, operation: str) -> dict:
        """
        Consolidated segment validation with error handling.
        Returns error response directly if validation fails, None if successful.
        
        Args:
            segment_id: Segment ID to validate
            operation: Operation name for error messages
            
        Returns:
            Error response dict if validation fails, None if successful
        """
        if not segment_id:
            return None  # No validation needed for empty segment_id
            
        validation_result = await self._validate_segment_id(segment_id, operation)
        if not validation_result['success']:
            return validation_result['error_response']
        return None

    # ==================== TEMPLATE RESOLUTION ====================

    def _get_template_metadata_store(self) -> Optional[TemplateMetadataStore]:
        """Lazy accessor — built on first use, cached."""
        if self._template_metadata_store is None:
            try:
                self._template_metadata_store = TemplateMetadataStore(
                    table_name=self.get_table_name('email_template_metadata'),
                    region_name=self.aws_region,
                )
            except Exception as e:
                self.logger.warning(
                    f"Could not init TemplateMetadataStore (template_id "
                    f"resolution will fall back to raw SES name): {e}"
                )
                return None
        return self._template_metadata_store

    def _resolve_email_template_for_validation(
        self, value: str
    ) -> Dict[str, Any]:
        """Resolve a campaign's `email_template_name` field to the SES name.

        After step 3 the field can hold either a ULID (new campaigns) or
        a raw SES name (legacy campaigns from before the migration). We
        try DDB first; if that misses, fall back to using the value
        verbatim so legacy campaigns keep working.

        Returns ``{"ses_template_name": str, "template_id": Optional[str],
        "name": Optional[str]}`` so the caller can surface the
        human-readable label.
        """
        store = self._get_template_metadata_store()
        if store is not None:
            try:
                row = store.get(value)
                if row is None:
                    # Pre-step-3 campaigns stored the template's
                    # user-facing name in this field rather than the
                    # ULID. Try the name GSI before falling through
                    # so those campaigns can still update / validate.
                    row = store.get_by_name_lower(value.lower())
                if row is not None and row.get('status') != 'deleted':
                    return {
                        'ses_template_name': row['ses_template_name'],
                        'template_id': row['template_id'],
                        'name': row.get('name'),
                    }
            except Exception as e:
                self.logger.warning(f"DDB lookup failed for template_id {value!r}: {e}")
        # Legacy SES-name fallback.
        return {'ses_template_name': value, 'template_id': None, 'name': None}

    # ==================== CAMPAIGN MANAGEMENT TOOLS ====================
    
    async def create_campaign(
        self,
        name: str,
        description: Optional[str] = None,
        email_template_name: Optional[str] = None,
        segment_id: Optional[str] = None,
        from_email: Optional[str] = None,
        scheduling: Optional[Dict] = None
    ) -> dict:
        """
        Create new email marketing campaign with DynamoDB storage.
        
        Args:
            name: Campaign name (mandatory)
            description: Campaign description (optional)
            email_template_name: SES template name (optional)
            segment_id: Customer segment ID (optional) - MUST be actual segment ID, not name
            from_email: Sender email address (REQUIRED) - must be verified in SES
            scheduling: Scheduling configuration (optional)
            
        Returns:
            Campaign creation result with campaign ID and metadata
        """
        start_time = datetime.now()
        
        try:
            self.logger.info(f"Creating campaign: {name}")
            
            if not self.campaigns_table:
                return self.create_response(
                    success=False,
                    data={'error': 'DynamoDB table not available', 'table_name': self.campaigns_table_name},
                    message=f"The DynamoDB table that stores campaign information ({self.campaigns_table_name}) is not available. This could be due to AWS credentials issues or the table not being deployed yet.",
                    tool_name='create_campaign'
                )
            
            # Validate required fields
            if not name or not name.strip():
                return self.create_response(
                    success=False,
                    data={'error': 'Campaign name is required'},
                    message="Campaign name cannot be empty",
                    tool_name='create_campaign'
                )
            
            # CRITICAL: Validate sender email is required and verified in SES
            if not from_email or not from_email.strip():
                return self.create_response(
                    success=False,
                    data={'error': 'Sender email address is required'},
                    message="Sender email address (from_email) is required for all campaigns. This must be a verified identity in SES.",
                    tool_name='create_campaign',
                    next_actions=[
                        "Use list_ses_identities to see available verified identities",
                        "Verify a new email address or domain in SES console",
                        "Provide a verified sender email address"
                    ]
                )
            
            # Validate sender identity in SES
            self.logger.info(f"Validating sender identity: {from_email}")
            validation_result = await self.validate_sender_identity(from_email)
            
            if not validation_result.get('success', False):
                return self.create_response(
                    success=False,
                    data={
                        'error': 'Invalid sender identity',
                        'from_email': from_email,
                        'validation_details': validation_result.get('data', {})
                    },
                    message=f"Sender email {from_email} is not verified in SES. {validation_result.get('message', '')}",
                    tool_name='create_campaign',
                    next_actions=[
                        "Use list_ses_identities to see available verified identities",
                        f"Verify {from_email} in SES console",
                        "Choose a different verified sender identity"
                    ]
                )
            
            # CRITICAL VALIDATION: Validate segment ID if provided
            segment_error = await self._validate_and_handle_segment(segment_id, 'create_campaign')
            if segment_error:
                return segment_error
            
            # Generate unique campaign ID (no underscore for SES compatibility)
            campaign_id = f"camp{uuid.uuid4().hex[:12]}"
            
            # Create campaign object
            campaign = Campaign(
                campaign_id=campaign_id,
                name=name.strip(),
                description=description.strip() if description else None,
                email_template_name=email_template_name,
                segment_id=segment_id,
                from_email=from_email.strip(),
                scheduling=scheduling or {},
                status=CampaignStatus.DRAFT.value
            )
            
            # Store in DynamoDB
            try:
                self.campaigns_table.put_item(
                    Item=campaign.to_dynamodb_item(),
                    ConditionExpression='attribute_not_exists(campaign_id)'
                )
                self.logger.info(f"Campaign stored in DynamoDB: {campaign_id}")
                if segment_id:
                    self.logger.info(f"✅ Campaign linked to segment ID: {segment_id}")
            except ClientError as e:
                if e.response['Error']['Code'] == 'ConditionalCheckFailedException':
                    return self.create_response(
                        success=False,
                        data={'error': 'Campaign ID already exists'},
                        message=f"Campaign with ID {campaign_id} already exists. Please try again.",
                        tool_name='create_campaign'
                    )
                else:
                    raise e
            
            execution_time = Decimal(str(int((datetime.now() - start_time).total_seconds() * 1000)))
            
            return self.create_response(
                success=True,
                data={
                    'campaign_id': campaign_id,
                    'name': name,
                    'description': description,
                    'email_template_name': email_template_name,
                    'segment_id': segment_id,
                    'from_email': from_email,
                    'scheduling': scheduling,
                    'status': CampaignStatus.DRAFT.value,
                    'created_date': campaign.created_date,
                    'updated_date': campaign.updated_date
                },
                message=f"Campaign '{name}' created successfully with ID: {campaign_id}" + 
                        (f" and linked to segment {segment_id}" if segment_id else ""),
                tool_name='create_campaign',
                execution_time_ms=execution_time,
                next_actions=[
                    "Configure campaign template",
                    "Select target audience segment",
                    "Schedule campaign send time",
                    "Review campaign settings"
                ],
                ui_field=campaign_ui(NavAction.CREATED, campaign_id)
            )

        except Exception as e:
            return self.handle_error(e, 'create_campaign', f"create campaign '{name}'")
    
    async def list_campaigns(
        self, 
        status_filter: Optional[str] = None,
        limit: int = 50,
        sort_order: str = 'desc'
    ) -> dict:
        """
        List campaigns from DynamoDB with filtering and sorting.
        
        Args:
            status_filter: Filter by campaign status (optional)
            limit: Maximum number of campaigns to return
            sort_order: Sort order ('desc' for newest first, 'asc' for oldest first)
            
        Returns:
            List of campaigns with metadata and status information
        """
        start_time = datetime.now()
        
        try:
            self.logger.info(f"Listing campaigns with status filter: {status_filter}")
            
            if not self.campaigns_table:
                return self.create_response(
                    success=False,
                    data={'error': 'DynamoDB table not available', 'table_name': self.campaigns_table_name},
                    message=f"The DynamoDB table that stores campaign information ({self.campaigns_table_name}) is not available. This could be due to AWS credentials issues or the table not being deployed yet.",
                    tool_name='list_campaigns'
                )
            
            try:
                # Use GSI for status filtering if provided
                if status_filter:
                    # Validate status
                    valid_statuses = [status.value for status in CampaignStatus]
                    if status_filter not in valid_statuses:
                        return self.create_response(
                            success=False,
                            data={'error': 'Invalid status filter', 'valid_statuses': valid_statuses},
                            message=f"Status must be one of: {', '.join(valid_statuses)}",
                            tool_name='list_campaigns'
                        )

                    # Query using status-created-index GSI
                    response = self.campaigns_table.query(
                        IndexName='status-created-index',
                        KeyConditionExpression='#status = :status',
                        ExpressionAttributeNames={'#status': 'status'},
                        ExpressionAttributeValues={':status': status_filter},
                        ScanIndexForward=(sort_order == 'asc'),
                        Limit=limit
                    )
                    campaigns = response.get('Items', [])
                else:
                    # No status filter — paginate the full scan so the
                    # post-fetch sort sees every campaign before slicing
                    # to `limit`. Without pagination, `Limit=limit`
                    # could chop off a newer item that DynamoDB's
                    # internal scan order happens to place after the
                    # first page, and sort-then-trim in Python wouldn't
                    # rescue it because it was never fetched.
                    campaigns = []
                    scan_kwargs: Dict[str, Any] = {}
                    while True:
                        response = self.campaigns_table.scan(**scan_kwargs)
                        campaigns.extend(response.get('Items', []))
                        last_key = response.get('LastEvaluatedKey')
                        if not last_key:
                            break
                        scan_kwargs['ExclusiveStartKey'] = last_key

                    campaigns.sort(
                        key=lambda x: x.get('created_date', ''),
                        reverse=(sort_order == 'desc')
                    )
                    campaigns = campaigns[:limit]
                
                # Format campaigns for response
                formatted_campaigns = []
                for campaign_item in campaigns:
                    campaign = Campaign.from_dynamodb_item(campaign_item)
                    formatted_campaign = {
                        'campaign_id': campaign.campaign_id,
                        'name': campaign.name,
                        'description': campaign.description,
                        'email_template_name': campaign.email_template_name,
                        'segment_id': campaign.segment_id,
                        'from_email': campaign.from_email,
                        'scheduling': campaign.scheduling,
                        'status': campaign.status,
                        'created_date': campaign.created_date,
                        'updated_date': campaign.updated_date,
                        'execution_date': campaign.execution_date
                    }
                    formatted_campaigns.append(formatted_campaign)

                # Attach analytics cache sidecar so the orchestrator can
                # decide view-vs-refresh on the list path. Single
                # BatchGetItem against the cache table.
                if self.analytics_cache_store is not None and formatted_campaigns:
                    try:
                        cache_map = self.analytics_cache_store.get_status_batch(
                            [c['campaign_id'] for c in formatted_campaigns]
                        )
                        for c in formatted_campaigns:
                            c['analytics_cache'] = cache_map.get(
                                c['campaign_id'], {'has_cache': False}
                            )
                    except Exception as e:
                        self.logger.warning(f"analytics_cache batch lookup failed: {e}")
                        for c in formatted_campaigns:
                            c.setdefault('analytics_cache', {'has_cache': False})
                else:
                    for c in formatted_campaigns:
                        c.setdefault('analytics_cache', {'has_cache': False})

                execution_time = Decimal(str(int((datetime.now() - start_time).total_seconds() * 1000)))
                
                return self.create_response(
                    success=True,
                    data={
                        'campaigns': formatted_campaigns,
                        'total_count': len(formatted_campaigns),
                        'status_filter': status_filter,
                        'campaigns_by_status': self._group_campaigns_by_status(formatted_campaigns)
                    },
                    message=f"Found {len(formatted_campaigns)} campaigns" + (f" with status '{status_filter}'" if status_filter else ""),
                    tool_name='list_campaigns',
                    execution_time_ms=execution_time,
                    next_actions=[
                        "View campaign details",
                        "Create new campaign",
                        "Edit existing campaign",
                        "Launch ready campaigns"
                    ],
                    ui_components={
                        'campaigns_table': {
                            'columns': ['Name', 'Status', 'Created', 'Description'],
                            'data': formatted_campaigns
                        },
                        'status_summary': self._group_campaigns_by_status(formatted_campaigns)
                    }
                )
                
            except Exception as e:
                self.logger.error(f"Failed to query campaigns table: {e}")
                raise e
                
        except Exception as e:
            return self.handle_error(e, 'list_campaigns', f"list campaigns")
    
    async def get_campaign_details(self, campaign_id: str) -> dict:
        """
        Get detailed campaign information from DynamoDB.
        
        Args:
            campaign_id: Campaign ID to retrieve
            
        Returns:
            Detailed campaign information including configuration and metrics
        """
        start_time = datetime.now()
        
        try:
            self.logger.info(f"Getting campaign details: {campaign_id}")
            
            if not self.campaigns_table:
                return self.create_response(
                    success=False,
                    data={'error': 'DynamoDB table not available', 'table_name': self.campaigns_table_name},
                    message=f"The DynamoDB table that stores campaign information ({self.campaigns_table_name}) is not available. This could be due to AWS credentials issues or the table not being deployed yet.",
                    tool_name='get_campaign_details'
                )
            
            # Get campaign from DynamoDB
            try:
                response = self.campaigns_table.get_item(
                    Key={'campaign_id': campaign_id}
                )
                
                if 'Item' not in response:
                    return self.create_response(
                        success=False,
                        data={'error': 'Campaign not found'},
                        message=f"Campaign with ID '{campaign_id}' does not exist",
                        tool_name='get_campaign_details',
                        next_actions=["Check campaign ID", "List available campaigns"]
                    )
                
                campaign_item = response['Item']
                campaign = Campaign.from_dynamodb_item(campaign_item)

                # Calculate campaign age
                created_at = datetime.fromisoformat(campaign.created_date.replace('Z', '+00:00'))
                campaign_age_days = (datetime.now() - created_at.replace(tzinfo=None)).days

                # Analytics-cache sidecar — lets the orchestrator
                # decide view-vs-refresh on "show analytics" intents
                # without an extra round-trip.
                analytics_cache: Dict[str, Any] = {"has_cache": False}
                if self.analytics_cache_store is not None:
                    try:
                        analytics_cache = self.analytics_cache_store.get_status(campaign_id)
                    except Exception as e:
                        self.logger.warning(f"analytics_cache_status lookup failed: {e}")

                execution_time = Decimal(str(int((datetime.now() - start_time).total_seconds() * 1000)))

                return self.create_response(
                    success=True,
                    data={
                        'campaign_id': campaign.campaign_id,
                        'name': campaign.name,
                        'description': campaign.description,
                        'email_template_name': campaign.email_template_name,
                        'segment_id': campaign.segment_id,
                        'from_email': campaign.from_email,
                        'scheduling': campaign.scheduling,
                        'status': campaign.status,
                        'created_date': campaign.created_date,
                        'updated_date': campaign.updated_date,
                        'execution_date': campaign.execution_date,
                        'campaign_age_days': campaign_age_days,
                        'analytics_cache': analytics_cache,
                    },
                    message=f"Retrieved details for campaign '{campaign.name}'",
                    tool_name='get_campaign_details',
                    execution_time_ms=execution_time,
                    next_actions=[
                        "Edit campaign configuration",
                        "Update campaign status",
                        "View campaign metrics",
                        "Launch campaign"
                    ],
                    ui_field=campaign_ui(NavAction.VIEWED, campaign.campaign_id)
                )
                
            except Exception as e:
                self.logger.error(f"Failed to get campaign from DynamoDB: {e}")
                raise e
                
        except Exception as e:
            return self.handle_error(e, 'get_campaign_details', f"get details for campaign '{campaign_id}'")
    
    async def update_campaign(self, campaign_id: str, updates: dict) -> dict:
        """
        Update existing campaign with new information.
        Automatically updates the updated_date timestamp.
        
        Validates critical fields (from_email, segment_id, email_template_name) with same checks as creation.
        
        Args:
            campaign_id: Campaign ID to update
            updates: Dictionary of fields to update
            
        Returns:
            Update result with modified campaign data
        """
        start_time = datetime.now()
        
        try:
            self.logger.info(f"Updating campaign: {campaign_id}")
            
            if not self.campaigns_table:
                return self.create_response(
                    success=False,
                    data={'error': 'DynamoDB table not available', 'table_name': self.campaigns_table_name},
                    message=f"The DynamoDB table that stores campaign information ({self.campaigns_table_name}) is not available. This could be due to AWS credentials issues or the table not being deployed yet.",
                    tool_name='update_campaign'
                )
            
            # Validate updates - NOW INCLUDING from_email
            allowed_fields = [
                'name', 'description', 'email_template_name', 'segment_id', 
                'from_email', 'scheduling', 'status', 'execution_date'
            ]
            invalid_fields = [field for field in updates.keys() if field not in allowed_fields]
            
            if invalid_fields:
                return self.create_response(
                    success=False,
                    data={'error': 'Invalid update fields', 'invalid_fields': invalid_fields},
                    message=f"Invalid fields: {', '.join(invalid_fields)}. Allowed: {', '.join(allowed_fields)}",
                    tool_name='update_campaign'
                )
            
            # Validate status if being updated
            if 'status' in updates:
                valid_statuses = [status.value for status in CampaignStatus]
                if updates['status'] not in valid_statuses:
                    return self.create_response(
                        success=False,
                        data={'error': 'Invalid status', 'valid_statuses': valid_statuses},
                        message=f"Status must be one of: {', '.join(valid_statuses)}",
                        tool_name='update_campaign'
                    )
            
            # CRITICAL VALIDATION: Validate from_email if being updated (same checks as creation)
            if 'from_email' in updates:
                from_email = updates['from_email']
                
                if not from_email or not from_email.strip():
                    return self.create_response(
                        success=False,
                        data={'error': 'Sender email address cannot be empty'},
                        message="Sender email address (from_email) cannot be empty. This must be a verified identity in SES.",
                        tool_name='update_campaign',
                        next_actions=[
                            "Use list_ses_identities to see available verified identities",
                            "Provide a verified sender email address"
                        ]
                    )
                
                # Validate sender identity in SES (same as creation)
                self.logger.info(f"Validating sender identity for update: {from_email}")
                validation_result = await self.validate_sender_identity(from_email)
                
                if not validation_result.get('success', False):
                    return self.create_response(
                        success=False,
                        data={
                            'error': 'Invalid sender identity',
                            'from_email': from_email,
                            'validation_details': validation_result.get('data', {})
                        },
                        message=f"Sender email {from_email} is not verified in SES. {validation_result.get('message', '')}",
                        tool_name='update_campaign',
                        next_actions=[
                            "Use list_ses_identities to see available verified identities",
                            f"Verify {from_email} in SES console",
                            "Choose a different verified sender identity"
                        ]
                    )
                
                self.logger.info(f"✅ Sender identity validated for update: {from_email}")
            
            # CRITICAL VALIDATION: Validate segment_id if being updated
            if 'segment_id' in updates:
                segment_error = await self._validate_and_handle_segment(updates['segment_id'], 'update_campaign')
                if segment_error:
                    return segment_error
            
            # VALIDATION: Validate email_template_name if being updated.
            # After step 3 the field can hold either a ULID (new
            # campaigns) or a raw SES name (legacy campaigns from before
            # the migration); _resolve_email_template_for_validation
            # handles both shapes.
            if 'email_template_name' in updates:
                raw_value = updates['email_template_name']

                if raw_value:  # Only validate if not None/empty (allow removal)
                    self.logger.info(f"Validating email template for update: {raw_value}")
                    resolved = self._resolve_email_template_for_validation(raw_value)
                    ses_template_name = resolved['ses_template_name']

                    try:
                        ses_client = self.get_aws_client('sesv2')
                        try:
                            ses_client.get_email_template(TemplateName=ses_template_name)
                            self.logger.info(f"✅ Email template validated for update: {ses_template_name}")
                        except ClientError as e:
                            if e.response['Error']['Code'] == 'NotFoundException':
                                return self.create_response(
                                    success=False,
                                    data={
                                        'error': 'Email template not found',
                                        'email_template_name': raw_value,
                                        'resolved_ses_template_name': ses_template_name,
                                        'template_id': resolved['template_id'],
                                    },
                                    message=(
                                        f"Email template '{resolved['name'] or raw_value}' does not exist in SES. "
                                        f"Please create the template first or use an existing template id."
                                    ),
                                    tool_name='update_campaign',
                                    next_actions=[
                                        "Create the email template via email_template_expert",
                                        "Use list_email_templates to see available templates",
                                        "Verify the template id is correct",
                                    ],
                                )
                            else:
                                raise e
                    except Exception as e:
                        self.logger.error(f"Failed to validate email template: {e}")
                        return self.create_response(
                            success=False,
                            data={
                                'error': 'Email template validation failed',
                                'email_template_name': raw_value,
                                'details': str(e),
                            },
                            message=f"Could not validate email template '{raw_value}': {str(e)}",
                            tool_name='update_campaign',
                        )
            
            # Build update expression - always update updated_date
            update_expression = "SET updated_date = :updated_date"
            expression_values = {':updated_date': datetime.utcnow().isoformat()}
            expression_attribute_names = {}
            
            # Reserved keywords that need to be escaped
            reserved_keywords = {'status', 'name', 'description', 'date', 'timestamp'}
            
            for field, value in updates.items():
                if value is not None:
                    # Check if field is a reserved keyword
                    if field in reserved_keywords:
                        # Use expression attribute name for reserved keywords
                        attr_name = f"#{field}"
                        expression_attribute_names[attr_name] = field
                        update_expression += f", {attr_name} = :{field}"
                    else:
                        update_expression += f", {field} = :{field}"
                    expression_values[f':{field}'] = value
                else:
                    # Remove field if value is None
                    if field in reserved_keywords:
                        attr_name = f"#{field}"
                        expression_attribute_names[attr_name] = field
                        update_expression += f" REMOVE {attr_name}"
                    else:
                        update_expression += f" REMOVE {field}"
            
            # Update campaign in DynamoDB
            try:
                update_params = {
                    'Key': {'campaign_id': campaign_id},
                    'UpdateExpression': update_expression,
                    'ExpressionAttributeValues': expression_values,
                    'ReturnValues': 'ALL_NEW',
                    'ConditionExpression': 'attribute_exists(campaign_id)'
                }
                
                # Only add ExpressionAttributeNames if we have reserved keywords
                if expression_attribute_names:
                    update_params['ExpressionAttributeNames'] = expression_attribute_names
                
                response = self.campaigns_table.update_item(**update_params)
                
                updated_campaign_item = response['Attributes']
                updated_campaign = Campaign.from_dynamodb_item(updated_campaign_item)
                
                execution_time = Decimal(str(int((datetime.now() - start_time).total_seconds() * 1000)))
                
                return self.create_response(
                    success=True,
                    data={
                        'campaign_id': campaign_id,
                        'updated_fields': list(updates.keys()),
                        'campaign': {
                            'name': updated_campaign.name,
                            'description': updated_campaign.description,
                            'email_template_name': updated_campaign.email_template_name,
                            'segment_id': updated_campaign.segment_id,
                            'from_email': updated_campaign.from_email,
                            'scheduling': updated_campaign.scheduling,
                            'status': updated_campaign.status,
                            'updated_date': updated_campaign.updated_date
                        }
                    },
                    message=f"Campaign '{campaign_id}' updated successfully. Modified: {', '.join(updates.keys())}",
                    tool_name='update_campaign',
                    execution_time_ms=execution_time,
                    next_actions=[
                        "View updated campaign details",
                        "Continue campaign configuration",
                        "Launch campaign if ready"
                    ],
                    # Layer-3 intent: a status=deleted update means "user
                    # intends to remove this campaign" — even though the
                    # CALLER is update_campaign, the FE behavior we want
                    # is the deletion behavior (close detail, refresh
                    # list). Pick the action from the data, not the
                    # function name.
                    ui_field=campaign_ui(
                        NavAction.DELETED
                        if updates.get('status') == CampaignStatus.DELETED.value
                        else NavAction.UPDATED,
                        campaign_id,
                    )
                )

            except ClientError as e:
                if e.response['Error']['Code'] == 'ConditionalCheckFailedException':
                    return self.create_response(
                        success=False,
                        data={'error': 'Campaign not found'},
                        message=f"Campaign with ID '{campaign_id}' does not exist",
                        tool_name='update_campaign'
                    )
                else:
                    raise e
                    
        except Exception as e:
            return self.handle_error(e, 'update_campaign', f"update campaign '{campaign_id}'")
    
    async def delete_campaign(self, campaign_id: str) -> dict:
        """
        Delete campaign from DynamoDB (soft delete by updating status to 'deleted').
        
        Args:
            campaign_id: Campaign ID to delete
            
        Returns:
            Deletion result with safety checks
        """
        start_time = datetime.now()
        
        try:
            self.logger.info(f"Deleting campaign: {campaign_id}")
            
            if not self.campaigns_table:
                return self.create_response(
                    success=False,
                    data={'error': 'DynamoDB table not available', 'table_name': self.campaigns_table_name},
                    message=f"The DynamoDB table that stores campaign information ({self.campaigns_table_name}) is not available. This could be due to AWS credentials issues or the table not being deployed yet.",
                    tool_name='delete_campaign'
                )
            
            # Soft delete by updating status to 'deleted'
            try:
                response = self.campaigns_table.update_item(
                    Key={'campaign_id': campaign_id},
                    UpdateExpression="SET #status = :status, updated_date = :updated_date",
                    ExpressionAttributeNames={'#status': 'status'},
                    ExpressionAttributeValues={
                        ':status': CampaignStatus.DELETED.value,
                        ':updated_date': datetime.utcnow().isoformat(),
                        ':deleted_status': CampaignStatus.DELETED.value
                    },
                    ReturnValues='ALL_NEW',
                    ConditionExpression='attribute_exists(campaign_id) AND #status <> :deleted_status'
                )
                
                execution_time = Decimal(str(int((datetime.now() - start_time).total_seconds() * 1000)))
                
                return self.create_response(
                    success=True,
                    data={
                        'campaign_id': campaign_id,
                        'status': CampaignStatus.DELETED.value,
                        'updated_date': response['Attributes'].get('updated_date'),
                        'segment_id': response['Attributes'].get('segment_id'),
                        'email_template_name': response['Attributes'].get('email_template_name'),
                        'from_email': response['Attributes'].get('from_email')
                    },
                    message=f"Campaign '{campaign_id}' deleted successfully (soft delete)" + 
                           (f". This campaign was using segment '{response['Attributes'].get('segment_id')}'" if response['Attributes'].get('segment_id') else "") +
                           (f" and email template '{response['Attributes'].get('email_template_name')}'" if response['Attributes'].get('email_template_name') else "") +
                           ".",
                    tool_name='delete_campaign',
                    execution_time_ms=execution_time,
                    next_actions=[
                        "List remaining campaigns",
                        "Create new campaign",
                        "View campaign analytics" if response['Attributes'].get('segment_id') or response['Attributes'].get('email_template_name') else "Check system status"
                    ],
                    ui_field=campaign_ui(NavAction.DELETED, campaign_id)
                )
                
            except ClientError as e:
                if e.response['Error']['Code'] == 'ConditionalCheckFailedException':
                    return self.create_response(
                        success=False,
                        data={'error': 'Campaign not found or already deleted'},
                        message=f"Campaign with ID '{campaign_id}' does not exist or is already deleted",
                        tool_name='delete_campaign'
                    )
                else:
                    raise e
                    
        except Exception as e:
            return self.handle_error(e, 'delete_campaign', f"delete campaign '{campaign_id}'")
    

    
    # ==================== HYBRID SEARCH (KB + DDB) ====================

    async def search_campaigns(
        self,
        query: str,
        status: Optional[str] = None,
        limit: int = 20,
    ) -> dict:
        """
        Free-text / semantic search over campaigns.

        Use this for natural-language queries like "campaigns about loyalty
        points" or "welcome series for new signups". For exact-id lookups
        use ``get_campaign_details``; for status-only filtering or
        chronological listing use ``list_campaigns``.

        The KB leg has up to ~90s ingest lag for new rows, so we run a
        DDB substring sweep in parallel and append any DDB-only ids at
        the tail. KB ranking wins for items both legs found.
        """
        start_time = datetime.now()
        try:
            if not self.campaigns_table:
                return self.create_response(
                    success=False,
                    data={'error': 'DynamoDB table not available'},
                    message="Campaigns table not available — cannot search.",
                    tool_name='search_campaigns',
                )
            query = (query or '').strip()
            if not query:
                return self.create_response(
                    success=False,
                    data={'error': 'Empty query'},
                    message="search_campaigns requires a non-empty query string.",
                    tool_name='search_campaigns',
                )

            def _kb_leg() -> List[str]:
                return kb_search.kb_retrieve_ids('campaign', query, limit=limit, status=status)

            def _ddb_leg() -> List[str]:
                # Cheap recent-slice substring sweep — picks up rows KB
                # hasn't ingested yet. Bounded by limit*2 so it stays
                # small. We re-sort + filter client-side because the
                # status-created-index GSI doesn't support contains().
                kwargs: Dict[str, Any] = {}
                if status:
                    kwargs.update({
                        'IndexName': 'status-created-index',
                        'KeyConditionExpression': '#status = :status',
                        'ExpressionAttributeNames': {'#status': 'status'},
                        'ExpressionAttributeValues': {':status': status},
                        'ScanIndexForward': False,
                        'Limit': limit * 4,
                    })
                    items = self.campaigns_table.query(**kwargs).get('Items', [])
                else:
                    # No status — small full scan capped at 2*limit pages.
                    items = []
                    scan_kwargs: Dict[str, Any] = {'Limit': 100}
                    pages = 0
                    while pages < 4:
                        r = self.campaigns_table.scan(**scan_kwargs)
                        items.extend(r.get('Items', []))
                        last = r.get('LastEvaluatedKey')
                        if not last:
                            break
                        scan_kwargs['ExclusiveStartKey'] = last
                        pages += 1
                q_lower = query.lower()
                hits = []
                for it in items:
                    name = (it.get('name') or '').lower()
                    desc = (it.get('description') or '').lower()
                    if q_lower in name or q_lower in desc:
                        hits.append(it)
                hits.sort(key=lambda x: x.get('created_date', ''), reverse=True)
                return [h['campaign_id'] for h in hits[: limit * 2] if h.get('campaign_id')]

            kb_ids, ddb_ids = kb_search.run_legs_in_parallel(_kb_leg, _ddb_leg)
            merged = kb_search.merge_preserving_order(kb_ids, ddb_ids)[:limit]

            # BatchGetItem for full rows. boto3 limits BGI to 100 keys.
            campaigns: List[Dict[str, Any]] = []
            if merged:
                # Filter out tombstoned ids that DDB might have already removed.
                resp = self.dynamodb.batch_get_item(
                    RequestItems={
                        self.campaigns_table_name: {
                            'Keys': [{'campaign_id': cid} for cid in merged[:100]],
                        }
                    }
                )
                rows_by_id = {
                    r['campaign_id']: r
                    for r in resp.get('Responses', {}).get(self.campaigns_table_name, [])
                }
                # Preserve merged order (KB ranks).
                for cid in merged:
                    row = rows_by_id.get(cid)
                    if not row:
                        continue
                    if str(row.get('status', '')).lower() == 'deleted':
                        # KB ingestion lag may surface deleted rows briefly.
                        continue
                    c = Campaign.from_dynamodb_item(row)
                    campaigns.append({
                        'campaign_id': c.campaign_id,
                        'name': c.name,
                        'description': c.description,
                        'status': c.status,
                        'from_email': c.from_email,
                        'segment_id': c.segment_id,
                        'email_template_name': c.email_template_name,
                        'created_date': c.created_date,
                        'updated_date': c.updated_date,
                    })

            # Attach analytics cache sidecar for the search-result rows
            # so the orchestrator can decide view-vs-refresh.
            if self.analytics_cache_store is not None and campaigns:
                try:
                    cache_map = self.analytics_cache_store.get_status_batch(
                        [c['campaign_id'] for c in campaigns]
                    )
                    for c in campaigns:
                        c['analytics_cache'] = cache_map.get(
                            c['campaign_id'], {'has_cache': False}
                        )
                except Exception as e:
                    self.logger.warning(f"analytics_cache batch lookup (search) failed: {e}")
                    for c in campaigns:
                        c.setdefault('analytics_cache', {'has_cache': False})
            else:
                for c in campaigns:
                    c.setdefault('analytics_cache', {'has_cache': False})

            execution_time = Decimal(str(int((datetime.now() - start_time).total_seconds() * 1000)))
            return self.create_response(
                success=True,
                data={
                    'campaigns': campaigns,
                    'total_count': len(campaigns),
                    'query': query,
                    'kb_hit_count': len(kb_ids),
                    'ddb_only_count': len([i for i in ddb_ids if i not in kb_ids]),
                },
                message=(
                    f"Found {len(campaigns)} campaign(s) matching '{query}'"
                    + (f" with status '{status}'" if status else '')
                ),
                tool_name='search_campaigns',
                execution_time_ms=execution_time,
                next_actions=[
                    "Open a specific campaign for details",
                    "Refine the search query",
                ],
                ui_components={
                    'campaigns_table': {
                        'columns': ['Name', 'Status', 'Created', 'Description'],
                        'data': campaigns,
                    },
                },
                ui_field=campaign_ui(NavAction.LISTED),
            )
        except Exception as e:
            return self.handle_error(e, 'search_campaigns', f"search campaigns for '{query}'")

    # ==================== HELPER METHODS ====================

    def _group_campaigns_by_status(self, campaigns: List[Dict[str, Any]]) -> Dict[str, int]:
        """Group campaigns by status for summary statistics."""
        status_counts = {}
        for campaign in campaigns:
            status = campaign.get('status', 'unknown')
            status_counts[status] = status_counts.get(status, 0) + 1
        return status_counts
"""
Campaign Validation Skill for AI-powered Email Marketing System.

Comprehensive validation skill to ensure campaigns are ready for execution.
Used by scheduling agent before scheduling and available as a tool for ad-hoc validation.
"""

import structlog
from typing import Dict, List, Any, Optional
from datetime import datetime
import boto3
import re
from botocore.exceptions import ClientError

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
from .template_metadata_store import TemplateMetadataStore
from ..utils.template_helpers import get_available_template_fields

logger = structlog.get_logger(__name__)


class CampaignValidationResult:
    """Result of campaign validation with detailed feedback."""
    
    def __init__(self):
        self.is_valid = True
        self.errors = []
        self.warnings = []
        self.checks_performed = []
        self.campaign_data = {}
        self.validation_details = {}
    
    def add_error(self, check_name: str, message: str, details: Dict = None):
        """Add a validation error."""
        self.is_valid = False
        self.errors.append({
            'check': check_name,
            'message': message,
            'details': details or {}
        })
    
    def add_warning(self, check_name: str, message: str, details: Dict = None):
        """Add a validation warning."""
        self.warnings.append({
            'check': check_name,
            'message': message,
            'details': details or {}
        })
    
    def add_success(self, check_name: str, message: str, details: Dict = None):
        """Add a successful validation check."""
        self.checks_performed.append({
            'check': check_name,
            'status': 'passed',
            'message': message,
            'details': details or {}
        })
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for response."""
        return {
            'is_valid': self.is_valid,
            'errors': self.errors,
            'warnings': self.warnings,
            'checks_performed': self.checks_performed,
            'campaign_data': self.campaign_data,
            'validation_details': self.validation_details,
            'summary': {
                'total_checks': len(self.checks_performed),
                'errors_count': len(self.errors),
                'warnings_count': len(self.warnings),
                'passed_checks': len([c for c in self.checks_performed if c['status'] == 'passed'])
            }
        }


class CampaignValidationSkill(BaseSkill):
    """Comprehensive campaign validation skill."""
    
    def __init__(self):
        super().__init__(
            skill_name="CampaignValidationSkill",
            description="Comprehensive campaign validation for execution readiness"
        )
        
        # Initialize AWS clients immediately (synchronous)
        try:
            self.ses_client = self.get_aws_client('sesv2')
            self.logger.info("SES v2 client initialized successfully in __init__")
        except Exception as e:
            self.logger.error(f"Failed to initialize SES v2 client in __init__: {e}")
            self.ses_client = None
        
        # Initialize DynamoDB resource
        try:
            self.dynamodb = boto3.resource('dynamodb', region_name=self.aws_region)
            self.logger.info("DynamoDB resource initialized successfully in __init__")
        except Exception as e:
            self.logger.error(f"Failed to initialize DynamoDB resource in __init__: {e}")
            self.dynamodb = None

        # Lazy — same pattern as CampaignManagementSkill. Built on first
        # template lookup so a missing EMAIL_TEMPLATE_METADATA_TABLE_NAME
        # doesn't kill the rest of validation.
        self._template_metadata_store: Optional[TemplateMetadataStore] = None

        self.logger.info("CampaignValidationSkill initialized")

    def _get_template_metadata_store(self) -> Optional[TemplateMetadataStore]:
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

    def _resolve_email_template(self, value: str) -> Dict[str, Any]:
        """Resolve a campaign's `email_template_name` field to the SES name.

        Campaigns now store the template ULID; SES is keyed by
        `ses_template_name` (also the ULID for new templates, but we
        defer to the metadata row so legacy/backfilled rows keep working).
        Falls back to using the value verbatim if the row is missing.
        """
        store = self._get_template_metadata_store()
        if store is not None:
            try:
                row = store.get(value)
                if row is None:
                    # Pre-step-3 campaigns stored the user-facing name
                    # in `email_template_name` rather than the ULID.
                    # Fall back to the name GSI before giving up so
                    # those campaigns keep launching after the migration.
                    row = store.get_by_name_lower(value.lower())
                if row is not None and row.get('status') != 'deleted':
                    return {
                        'ses_template_name': row['ses_template_name'],
                        'template_id': row['template_id'],
                        'name': row.get('name'),
                    }
            except Exception as e:
                self.logger.warning(f"DDB lookup failed for template_id {value!r}: {e}")
        return {'ses_template_name': value, 'template_id': None, 'name': None}
    
    async def initialize_skill(self) -> None:
        """Initialize skill-specific resources and configurations."""
        try:
            # Ensure clients are available (try again if they failed in __init__)
            if self.ses_client is None:
                self.logger.info("Retrying SES v2 client initialization...")
                self.ses_client = self.get_aws_client('sesv2')
            
            if self.dynamodb is None:
                self.logger.info("Retrying DynamoDB resource initialization...")
                self.dynamodb = boto3.resource('dynamodb', region_name=self.aws_region)
            
            self.logger.info("CampaignValidationSkill initialized successfully")
            
        except Exception as e:
            self.logger.error(f"Failed to initialize CampaignValidationSkill: {e}")
            raise
    
    def get_tool_list(self) -> List[str]:
        """Get list of available tools for this skill."""
        return [
            'validate_campaign_for_execution'
        ]
    
    # ==================== CAMPAIGN VALIDATION TOOLS ====================
    
    async def validate_campaign_for_execution(
        self, 
        campaign_id: str, 
        schedule_time: Optional[str] = None
    ) -> dict:
        """
        Comprehensive validation of campaign readiness for execution.
        
        Validates all requirements including:
        - Campaign exists and has a name
        - Sender email/domain is verified in SES
        - Email template exists in SES
        - Segment exists and is ready
        - Schedule time is in future (if provided)
        - Campaign status allows execution
        
        Args:
            campaign_id: Campaign ID to validate
            schedule_time: Optional schedule time for future scheduling validation
            
        Returns:
            Comprehensive validation result with detailed feedback
        """
        start_time = datetime.now()
        result = CampaignValidationResult()
        
        try:
            self.logger.info(f"🔍 Starting comprehensive validation for campaign: {campaign_id}")
            
            # 1. Validate campaign exists and has required basic fields
            campaign = await self._validate_campaign_exists(campaign_id, result)
            if not campaign:
                return self._format_validation_response(result, start_time)
            
            result.campaign_data = campaign
            
            # 2. Validate campaign has a name
            await self._validate_campaign_name(campaign, result)
            
            # 3. Validate sender email/domain exists in SES
            await self._validate_sender_identity(campaign, result)
            
            # 4. Validate email template exists in SES
            await self._validate_email_template(campaign, result)
            
            # 5. Validate segment exists and is ready
            await self._validate_segment_readiness(campaign, result)
            
            # 6. Validate schedule time if provided
            if schedule_time:
                await self._validate_schedule_time(schedule_time, result)
            
            # 7. Validate campaign status allows execution
            await self._validate_campaign_status(campaign, result)
            
            # Generate summary
            if result.is_valid:
                self.logger.info(f"✅ Campaign {campaign_id} passed all validation checks")
                result.validation_details['summary_message'] = f"Campaign '{campaign.get('name', campaign_id)}' is ready for execution"
            else:
                self.logger.warning(f"❌ Campaign {campaign_id} failed validation with {len(result.errors)} errors")
                result.validation_details['summary_message'] = f"Campaign '{campaign.get('name', campaign_id)}' has {len(result.errors)} validation errors"
            
            return self._format_validation_response(result, start_time)
            
        except Exception as e:
            self.logger.error(f"❌ Validation failed with exception: {e}")
            result.add_error('validation_exception', f"Validation failed: {str(e)}", {'exception_type': type(e).__name__})
            return self._format_validation_response(result, start_time)
    
    def _format_validation_response(self, result: CampaignValidationResult, start_time: datetime) -> dict:
        """Format validation result into standardized response."""
        execution_time = int((datetime.now() - start_time).total_seconds() * 1000)
        
        if result.is_valid:
            return self.create_response(
                success=True,
                data=result.to_dict(),
                message=f"✅ Campaign '{result.campaign_data.get('name', 'Unknown')}' passed all validation checks and is ready for execution!\n\n" +
                       f"📊 Validation Summary:\n" +
                       f"• {result.to_dict()['summary']['passed_checks']} checks passed\n" +
                       f"• {result.to_dict()['summary']['warnings_count']} warnings\n" +
                       f"• Campaign: {result.campaign_data.get('name', 'Unnamed')}\n" +
                       f"• Sender: {result.campaign_data.get('from_email', 'Not set')}\n" +
                       f"• Template: {result.campaign_data.get('email_template_name', 'Not set')}\n" +
                       f"• Segment: {result.campaign_data.get('segment_id', 'Not set')}",
                tool_name='validate_campaign_for_execution',
                execution_time_ms=execution_time,
                confidence_score=1.0,
                next_actions=[
                    "Schedule campaign for delivery",
                    "Execute campaign immediately",
                    "Review campaign configuration"
                ]
            )
        else:
            # Format validation errors for user
            error_messages = []
            for error in result.errors:
                error_messages.append(f"❌ {error['check']}: {error['message']}")
            
            warning_messages = []
            for warning in result.warnings:
                warning_messages.append(f"⚠️ {warning['check']}: {warning['message']}")
            
            message_parts = [
                f"❌ Campaign '{result.campaign_data.get('name', 'Unknown')}' has validation issues:",
                "",
                "🚫 ERRORS (must fix):"
            ]
            message_parts.extend([f"  {msg}" for msg in error_messages])
            
            if warning_messages:
                message_parts.extend([
                    "",
                    "⚠️ WARNINGS (recommended to fix):"
                ])
                message_parts.extend([f"  {msg}" for msg in warning_messages])
            
            return self.create_response(
                success=False,
                data=result.to_dict(),
                message="\n".join(message_parts),
                tool_name='validate_campaign_for_execution',
                execution_time_ms=execution_time,
                confidence_score=0.8,
                next_actions=[
                    "Fix validation errors listed above",
                    "Update campaign configuration",
                    "Verify SES identities and templates",
                    "Check segment status"
                ]
            )
    
    # ==================== VALIDATION HELPER METHODS ====================
    
    async def _validate_campaign_exists(self, campaign_id: str, result: CampaignValidationResult) -> Optional[Dict]:
        """Validate campaign exists in DynamoDB."""
        try:
            campaigns_table_name = self.get_table_name('campaign')
            campaigns_table = self.dynamodb.Table(campaigns_table_name)
            
            response = campaigns_table.get_item(Key={'campaign_id': campaign_id})
            
            if 'Item' not in response:
                result.add_error(
                    'campaign_existence',
                    f"Campaign '{campaign_id}' does not exist in database",
                    {'campaign_id': campaign_id, 'table_name': campaigns_table_name}
                )
                return None
            
            campaign = response['Item']
            result.add_success(
                'campaign_existence',
                f"Campaign '{campaign_id}' found in database",
                {'campaign_id': campaign_id, 'name': campaign.get('name', 'Unnamed')}
            )
            
            return campaign
            
        except Exception as e:
            result.add_error(
                'campaign_existence',
                f"Failed to check campaign existence: {str(e)}",
                {'campaign_id': campaign_id, 'error': str(e)}
            )
            return None
    
    async def _validate_campaign_name(self, campaign: Dict, result: CampaignValidationResult):
        """Validate campaign has a name."""
        campaign_name = campaign.get('name', '').strip()
        
        if not campaign_name:
            result.add_error(
                'campaign_name',
                "Campaign must have a name",
                {'current_name': campaign.get('name')}
            )
        else:
            result.add_success(
                'campaign_name',
                f"Campaign has valid name: '{campaign_name}'",
                {'name': campaign_name}
            )
    
    async def _validate_sender_identity(self, campaign: Dict, result: CampaignValidationResult):
        """Validate sender email/domain is verified in SES."""
        from_email = campaign.get('from_email', '').strip()
        
        if not from_email:
            result.add_error(
                'sender_identity',
                "Campaign must have a sender email address (from_email)",
                {'current_from_email': campaign.get('from_email')}
            )
            return
        
        if '@' not in from_email:
            result.add_error(
                'sender_identity',
                f"Invalid email format: '{from_email}'",
                {'from_email': from_email}
            )
            return
        
        try:
            # Extract domain from email
            email_domain = from_email.split('@')[1]
            
            # Check if exact email is verified
            email_verified = False
            domain_verified = False
            
            try:
                email_response = self.ses_client.get_email_identity(EmailIdentity=from_email)
                email_verified = email_response.get('VerifiedForSendingStatus', False)
            except ClientError as e:
                if e.response['Error']['Code'] != 'NotFoundException':
                    self.logger.warning(f"Error checking email identity: {e}")
            
            # If email not verified, check domain
            if not email_verified:
                try:
                    domain_response = self.ses_client.get_email_identity(EmailIdentity=email_domain)
                    domain_verified = domain_response.get('VerifiedForSendingStatus', False)
                except ClientError as e:
                    if e.response['Error']['Code'] != 'NotFoundException':
                        self.logger.warning(f"Error checking domain identity: {e}")
            
            if email_verified:
                result.add_success(
                    'sender_identity',
                    f"Sender email '{from_email}' is verified in SES",
                    {'from_email': from_email, 'verification_type': 'email_identity'}
                )
            elif domain_verified:
                result.add_success(
                    'sender_identity',
                    f"Sender domain '{email_domain}' is verified in SES (allows '{from_email}')",
                    {'from_email': from_email, 'domain': email_domain, 'verification_type': 'domain_identity'}
                )
            else:
                result.add_error(
                    'sender_identity',
                    f"Sender email '{from_email}' is not verified in SES",
                    {'from_email': from_email, 'domain': email_domain}
                )
                
        except Exception as e:
            result.add_error(
                'sender_identity',
                f"Failed to validate sender identity: {str(e)}",
                {'from_email': from_email, 'error': str(e)}
            )
    
    async def _validate_email_template(self, campaign: Dict, result: CampaignValidationResult):
        """Validate email template exists in SES and variables match customer schema."""
        raw_value = campaign.get('email_template_name', '').strip()

        if not raw_value:
            result.add_error(
                'email_template',
                "Campaign must have an email template (email_template_name)",
                {'current_template_name': campaign.get('email_template_name')}
            )
            return

        # Campaigns store the template ULID (the user-facing label is in
        # the metadata row). SES is keyed by `ses_template_name`, so we
        # resolve through DDB before calling SES — otherwise a campaign
        # created with template_id="01J..." would have us asking SES for
        # a template named "01J..." which only exists if it happens to
        # match the SES name verbatim.
        resolved = self._resolve_email_template(raw_value)
        ses_template_name = resolved['ses_template_name']
        template_label = resolved['name'] or raw_value

        try:
            # Check if template exists in SES
            template_response = self.ses_client.get_email_template(TemplateName=ses_template_name)
            
            # Validate template has required content
            template_content = template_response.get('TemplateContent', {})
            subject = template_content.get('Subject', '').strip()
            html_content = template_content.get('Html', '').strip()
            
            template_details = {
                'template_label': template_label,
                'template_id': resolved['template_id'],
                'ses_template_name': ses_template_name,
            }

            if not subject:
                result.add_warning(
                    'email_template',
                    f"Email template '{template_label}' has no subject line",
                    {**template_details, 'has_subject': False}
                )

            if not html_content:
                result.add_warning(
                    'email_template',
                    f"Email template '{template_label}' has no HTML content",
                    {**template_details, 'has_html': False}
                )

            # Extract and validate template variables against customer schema
            template_variables = self._extract_template_variables(subject + html_content)

            if template_variables:
                # Get available customer data fields (what the executor lambda provides)
                available_fields = get_available_template_fields()

                # Check for mismatched variables (case-sensitive)
                invalid_variables = []
                case_mismatch_variables = []

                for var in template_variables:
                    if var not in available_fields:
                        # Check if it's a case mismatch
                        var_lower = var.lower()
                        matching_field = next((f for f in available_fields if f.lower() == var_lower), None)

                        if matching_field:
                            case_mismatch_variables.append({
                                'template_variable': var,
                                'correct_field': matching_field
                            })
                        else:
                            invalid_variables.append(var)

                # Report case mismatch errors (these will cause personalization to fail)
                if case_mismatch_variables:
                    mismatch_details = [f"{{{{{var['template_variable']}}}}} should be {{{{{var['correct_field']}}}}}"
                                       for var in case_mismatch_variables]
                    result.add_error(
                        'template_variables',
                        f"Template '{template_label}' has case-sensitive variable mismatches. " +
                        f"Template variables must exactly match customer field names (case-sensitive). " +
                        f"Mismatches: {', '.join(mismatch_details)}",
                        {
                            **template_details,
                            'case_mismatches': case_mismatch_variables,
                            'available_fields': available_fields
                        }
                    )

                # Report completely invalid variables as warnings
                if invalid_variables:
                    result.add_warning(
                        'template_variables',
                        f"Template '{template_label}' uses variables not available in customer data: {', '.join(invalid_variables)}. " +
                        f"These will be replaced with empty strings during personalization.",
                        {
                            **template_details,
                            'invalid_variables': invalid_variables,
                            'available_fields': available_fields
                        }
                    )

                # If all variables are valid, report success
                if not case_mismatch_variables and not invalid_variables:
                    result.add_success(
                        'template_variables',
                        f"All {len(template_variables)} template variables match customer schema",
                        {
                            **template_details,
                            'variables': template_variables,
                            'all_valid': True
                        }
                    )

            # Only add overall success if no variable errors were found
            if not any(e['check'] == 'template_variables' for e in result.errors):
                result.add_success(
                    'email_template',
                    f"Email template '{template_label}' exists in SES and is valid",
                    {
                        **template_details,
                        'has_subject': bool(subject),
                        'has_html': bool(html_content),
                        'variable_count': len(template_variables) if template_variables else 0
                    }
                )

        except ClientError as e:
            error_code = e.response['Error']['Code']
            if error_code in ('TemplateDoesNotExistException', 'NotFoundException'):
                result.add_error(
                    'email_template',
                    f"Email template '{template_label}' does not exist in SES",
                    {
                        'template_label': template_label,
                        'template_id': resolved['template_id'],
                        'ses_template_name': ses_template_name,
                    }
                )
            else:
                result.add_error(
                    'email_template',
                    f"Failed to validate email template: {str(e)}",
                    {
                        'template_label': template_label,
                        'ses_template_name': ses_template_name,
                        'error': str(e),
                    }
                )
        except Exception as e:
            result.add_error(
                'email_template',
                f"Failed to validate email template: {str(e)}",
                {
                    'template_label': template_label,
                    'ses_template_name': ses_template_name,
                    'error': str(e),
                }
            )
    
    async def _validate_segment_readiness(self, campaign: Dict, result: CampaignValidationResult):
        """Validate segment exists and is ready."""
        segment_id = campaign.get('segment_id', '').strip()
        
        if not segment_id:
            result.add_error(
                'segment_readiness',
                "Campaign must have a target segment (segment_id)",
                {'current_segment_id': campaign.get('segment_id')}
            )
            return
        
        # Validate segment ID format
        if not segment_id.startswith('seg'):
            result.add_error(
                'segment_readiness',
                f"Invalid segment ID format: '{segment_id}'. Must start with 'seg' prefix.",
                {'segment_id': segment_id, 'expected_format': 'segxxxxxxxxxx'}
            )
            return
        
        try:
            # Check if segment exists
            segments_table_name = self.get_table_name('segment')
            segments_table = self.dynamodb.Table(segments_table_name)
            
            segment_response = segments_table.get_item(Key={'segment_id': segment_id})
            
            if 'Item' not in segment_response:
                result.add_error(
                    'segment_readiness',
                    f"Segment '{segment_id}' does not exist in database",
                    {'segment_id': segment_id}
                )
                return
            
            segment = segment_response['Item']
            segment_status = segment.get('status', 'unknown')
            segment_name = segment.get('name', 'Unnamed')
            
            if segment_status != 'ready':
                # Provide detailed status-specific error messages
                status_messages = {
                    'processing': f"Segment '{segment_name}' ({segment_id}) is still processing. The segment query is running in Athena and results are not yet available. Please wait for processing to complete.",
                    'failed': f"Segment '{segment_name}' ({segment_id}) processing failed. Check the segment configuration and query syntax, then regenerate the segment.",
                    'draft': f"Segment '{segment_name}' ({segment_id}) is in draft status. Execute the segment query to generate customer data before using in campaigns.",
                    'unknown': f"Segment '{segment_name}' ({segment_id}) has unknown status. This may indicate a system issue or corrupted segment data."
                }
                
                detailed_message = status_messages.get(
                    segment_status, 
                    f"Segment '{segment_name}' ({segment_id}) is not ready (status: {segment_status}). Only segments with 'ready' status can be used in campaigns."
                )
                
                result.add_error(
                    'segment_readiness',
                    detailed_message,
                    {
                        'segment_id': segment_id, 
                        'current_status': segment_status,
                        'segment_name': segment_name,
                        'required_status': 'ready'
                    }
                )
            else:
                # Field is `member_count` on the segment row (see
                # customer_segmentation_skill.Segment.to_dynamodb_item).
                customer_count = segment.get('member_count', 0)
                result.add_success(
                    'segment_readiness',
                    f"Segment '{segment_name}' ({segment_id}) is ready with {customer_count} customers",
                    {'segment_id': segment_id, 'customer_count': customer_count}
                )
                
        except Exception as e:
            result.add_error(
                'segment_readiness',
                f"Failed to validate segment: {str(e)}",
                {'segment_id': segment_id, 'error': str(e)}
            )
    
    async def _validate_schedule_time(self, schedule_time: str, result: CampaignValidationResult):
        """Validate schedule time is in the future."""
        try:
            scheduled_datetime = datetime.fromisoformat(schedule_time.replace('Z', '+00:00'))
            current_time = datetime.now()
            
            if scheduled_datetime <= current_time:
                result.add_error(
                    'schedule_time',
                    f"Schedule time must be in the future. Provided: {schedule_time}",
                    {'schedule_time': schedule_time}
                )
            else:
                time_until_execution = scheduled_datetime - current_time
                result.add_success(
                    'schedule_time',
                    f"Schedule time is valid: {schedule_time}",
                    {'schedule_time': schedule_time, 'time_until_execution': str(time_until_execution)}
                )
                
        except ValueError as e:
            result.add_error(
                'schedule_time',
                f"Invalid datetime format: {schedule_time}. Use ISO format (YYYY-MM-DDTHH:MM:SS)",
                {'schedule_time': schedule_time, 'error': str(e)}
            )
    
    async def _validate_campaign_status(self, campaign: Dict, result: CampaignValidationResult):
        """Validate campaign status allows execution."""
        status = campaign.get('status', 'draft')
        # Allow 'failed' campaigns to be re-executed, but not 'completed' or 'deleted'
        invalid_statuses = ['completed', 'deleted']
        
        if status in invalid_statuses:
            result.add_error(
                'campaign_status',
                f"Campaign status '{status}' does not allow execution. Only draft, active, paused, or failed campaigns can be executed.",
                {'current_status': status}
            )
        else:
            result.add_success(
                'campaign_status',
                f"Campaign status '{status}' allows execution",
                {'status': status}
            )
    
    def _extract_template_variables(self, content: str) -> List[str]:
        """
        Extract personalization variables from template content.
        
        Looks for {{variable}} pattern used by SES templates.
        
        Args:
            content: Template content (HTML + subject)
            
        Returns:
            List of unique variable names found in template
        """
        # Look for {{variable}} pattern
        variables = re.findall(r'\{\{(\w+)\}\}', content)
        return list(set(variables))

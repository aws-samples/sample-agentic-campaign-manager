"""
Campaign Scheduling Skill for Multi-Skill Email Marketing Architecture.

Specialized skill for campaign scheduling and automation via EventBridge
including timing optimization, recurring schedules, and execution coordination.
"""

import structlog
import os
from typing import Dict, List, Any, Optional
from datetime import datetime, timedelta
import boto3
import json
import uuid
from botocore.exceptions import ClientError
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

logger = structlog.get_logger(__name__)


class CampaignSchedulingSkill(BaseSkill):
    """
    Specialized skill for campaign scheduling and automation via EventBridge.
    
    Provides comprehensive scheduling capabilities including timing optimization,
    recurring campaigns, and EventBridge rule management.
    """
    
    def __init__(self):
        super().__init__(
            skill_name="CampaignSchedulingSkill",
            description="Campaign scheduling, timing optimization, and EventBridge management"
        )
        
        # Initialize AWS clients
        self.eventbridge_client = None
        self.dynamodb = None
        
        # Configuration
        self.lambda_arn = None  # Will be set during initialization
        # NOTE: We use the default EventBridge event bus for scheduled rules
        # Custom event buses don't support scheduled expressions (cron/rate)
        
        self.logger.info("CampaignSchedulingSkill initialized - using default EventBridge bus")
    
    async def initialize_skill(self) -> None:
        """Initialize skill-specific resources and configurations."""
        try:
            # Initialize AWS clients
            self.eventbridge_client = self.get_aws_client('events')
            self.dynamodb = boto3.resource('dynamodb', region_name=self.aws_region)
            
            # Get actual Lambda ARN from environment or CloudFormation
            self.lambda_arn = self._get_campaign_executor_lambda_arn()
            
            self.logger.info("CampaignSchedulingSkill initialized successfully")
            
        except Exception as e:
            self.logger.error(f"Failed to initialize CampaignSchedulingSkill: {e}")
            raise
    
    def get_tool_list(self) -> List[str]:
        """Get list of available tools for this skill."""
        return [
            'diagnose_system',
            'schedule_campaign_delivery',
            'execute_campaign_now',
            'confirm_campaign_action',
            'reschedule_campaign',
            'cancel_scheduled_campaign',
            'list_scheduled_campaigns',
            'create_recurring_schedule'
        ]
    
    # ==================== DIAGNOSTIC TOOLS ====================
    
    async def diagnose_system(self) -> dict:
        """
        Diagnose campaign scheduling system connectivity and configuration.
        
        This diagnostic tool checks:
        - AWS client connectivity (DynamoDB, EventBridge, Lambda)
        - Environment variables configuration
        - Table access and permissions
        - Lambda function availability
        - EventBridge permissions
        
        Returns:
            Comprehensive system diagnostic information
        """
        start_time = datetime.now()
        
        try:
            self.logger.info("🔍 Running campaign scheduling system diagnostics...")
            
            diagnostics = {
                'skill_info': {
                    'skill_name': self.skill_name,
                    'version': '1.0.0',
                    'description': 'Campaign scheduling and EventBridge automation',
                    'timestamp': start_time.isoformat()
                },
                'environment_variables': {},
                'aws_clients': {},
                'table_access': {},
                'lambda_function': {},
                'eventbridge_access': {},
                'infrastructure': {}
            }
            
            # Check environment variables
            env_vars_to_check = [
                'CAMPAIGN_TABLE_NAME',
                'CAMPAIGN_EXECUTOR_FUNCTION_NAME',
                'AWS_REGION'
            ]
            
            for var in env_vars_to_check:
                value = os.getenv(var, 'NOT SET')
                diagnostics['environment_variables'][var] = {
                    'value': value,
                    'status': 'OK' if value != 'NOT SET' else 'MISSING'
                }
            
            # Check AWS clients
            aws_clients = ['dynamodb', 'events', 'lambda']
            for client_name in aws_clients:
                try:
                    if client_name == 'dynamodb':
                        client = self.dynamodb_client if hasattr(self, 'dynamodb_client') else None
                    elif client_name == 'events':
                        client = self.eventbridge_client
                    elif client_name == 'lambda':
                        client = self.get_aws_client('lambda')
                    
                    if client:
                        diagnostics['aws_clients'][client_name] = {
                            'status': 'INITIALIZED',
                            'client_type': str(type(client))
                        }
                        
                        # Test connectivity
                        if client_name == 'dynamodb':
                            try:
                                response = client.list_tables(Limit=1)
                                diagnostics['aws_clients'][client_name]['connectivity_test'] = 'PASS'
                                diagnostics['aws_clients'][client_name]['tables_found'] = len(response.get('TableNames', []))
                            except Exception as e:
                                diagnostics['aws_clients'][client_name]['connectivity_test'] = f'FAIL: {str(e)}'
                        
                        elif client_name == 'events':
                            try:
                                response = client.list_event_buses(Limit=1)
                                diagnostics['aws_clients'][client_name]['connectivity_test'] = 'PASS'
                                diagnostics['aws_clients'][client_name]['event_buses_found'] = len(response.get('EventBuses', []))
                            except Exception as e:
                                diagnostics['aws_clients'][client_name]['connectivity_test'] = f'FAIL: {str(e)}'
                        
                        elif client_name == 'lambda':
                            try:
                                response = client.list_functions(MaxItems=1)
                                diagnostics['aws_clients'][client_name]['connectivity_test'] = 'PASS'
                                diagnostics['aws_clients'][client_name]['functions_found'] = len(response.get('Functions', []))
                            except Exception as e:
                                diagnostics['aws_clients'][client_name]['connectivity_test'] = f'FAIL: {str(e)}'
                    else:
                        diagnostics['aws_clients'][client_name] = {
                            'status': 'NOT_INITIALIZED',
                            'connectivity_test': 'SKIP'
                        }
                except Exception as e:
                    diagnostics['aws_clients'][client_name] = {
                        'status': 'ERROR',
                        'error': str(e)
                    }
            
            # Check campaign table access
            campaigns_table_name = self.get_table_name('campaign')
            if campaigns_table_name:
                try:
                    campaigns_table = self.dynamodb.Table(campaigns_table_name)
                    campaigns_table.load()
                    diagnostics['table_access']['campaigns_table'] = {
                        'status': 'ACCESSIBLE',
                        'table_name': campaigns_table_name,
                        'table_arn': getattr(campaigns_table, 'table_arn', 'Unknown')
                    }
                    
                    # Test scan operation
                    try:
                        response = campaigns_table.scan(Limit=1)
                        diagnostics['table_access']['campaigns_table']['scan_test'] = 'PASS'
                        diagnostics['table_access']['campaigns_table']['items_scanned'] = response.get('Count', 0)
                    except Exception as scan_error:
                        diagnostics['table_access']['campaigns_table']['scan_test'] = f'FAIL: {str(scan_error)}'
                        
                except Exception as e:
                    diagnostics['table_access']['campaigns_table'] = {
                        'status': 'ERROR',
                        'table_name': campaigns_table_name,
                        'error': str(e)
                    }
            else:
                diagnostics['table_access']['campaigns_table'] = {
                    'status': 'NOT_CONFIGURED',
                    'table_name': 'Not set'
                }
            
            # Check Lambda function access
            if hasattr(self, 'lambda_arn') and self.lambda_arn:
                try:
                    lambda_client = self.get_aws_client('lambda')
                    function_name = self.lambda_arn.split(':')[-1]
                    
                    response = lambda_client.get_function(FunctionName=function_name)
                    diagnostics['lambda_function'] = {
                        'status': 'ACCESSIBLE',
                        'function_name': function_name,
                        'function_arn': self.lambda_arn,
                        'runtime': response.get('Configuration', {}).get('Runtime', 'Unknown'),
                        'state': response.get('Configuration', {}).get('State', 'Unknown'),
                        'last_modified': response.get('Configuration', {}).get('LastModified', 'Unknown')
                    }
                    
                    # Test invoke permissions (dry run)
                    try:
                        lambda_client.invoke(
                            FunctionName=function_name,
                            InvocationType='DryRun',
                            Payload=json.dumps({'test': 'diagnostic'})
                        )
                        diagnostics['lambda_function']['invoke_test'] = 'PASS'
                    except Exception as invoke_error:
                        diagnostics['lambda_function']['invoke_test'] = f'FAIL: {str(invoke_error)}'
                        
                except Exception as e:
                    diagnostics['lambda_function'] = {
                        'status': 'ERROR',
                        'function_arn': self.lambda_arn,
                        'error': str(e)
                    }
            else:
                diagnostics['lambda_function'] = {
                    'status': 'NOT_CONFIGURED',
                    'function_arn': getattr(self, 'lambda_arn', 'Not set')
                }
            
            # Check EventBridge access
            # Check EventBridge access (default event bus)
            try:
                events_client = self.get_aws_client('events')
                
                # Test rule listing on default event bus
                rules_response = events_client.list_rules(Limit=1)
                diagnostics['eventbridge_access'] = {
                    'status': 'ACCESSIBLE',
                    'event_bus': 'default',
                    'rules_test': 'PASS',
                    'rules_found': len(rules_response.get('Rules', []))
                }
            except Exception as e:
                diagnostics['eventbridge_access'] = {
                    'status': 'ERROR',
                    'event_bus': 'default',
                    'error': str(e)
                }
            
            # Check infrastructure configuration
            diagnostics['infrastructure'] = {
                'campaigns_table_name': campaigns_table_name or 'Not set',
                'event_bus': 'default (AWS managed)',
                'lambda_arn': getattr(self, 'lambda_arn', 'Not set'),
                'aws_region': self.aws_region
            }
            
            # Determine overall system health
            issues = []
            
            # Check for critical issues
            for var, info in diagnostics['environment_variables'].items():
                if info['status'] == 'MISSING':
                    issues.append(f"Missing environment variable: {var}")
            
            for client, info in diagnostics['aws_clients'].items():
                if info.get('connectivity_test', '').startswith('FAIL'):
                    issues.append(f"AWS {client} client connectivity failed")
            
            if diagnostics['table_access']['campaigns_table']['status'] not in ['ACCESSIBLE']:
                issues.append("Campaign table not accessible")
            
            if diagnostics['lambda_function']['status'] not in ['ACCESSIBLE']:
                issues.append("Campaign executor Lambda not accessible")
            
            if diagnostics['eventbridge_access']['status'] not in ['ACCESSIBLE']:
                issues.append("EventBridge not accessible")
            
            system_health = 'HEALTHY' if len(issues) == 0 else 'DEGRADED' if len(issues) <= 2 else 'CRITICAL'
            
            execution_time = Decimal(str(int((datetime.now() - start_time).total_seconds() * 1000)))
            
            return self.create_response(
                success=True,
                data={
                    'system_health': system_health,
                    'issues_found': issues,
                    'diagnostics': diagnostics
                },
                message=f"Scheduling system diagnostics complete. Health: {system_health}. Issues: {len(issues)}",
                tool_name='diagnose_system',
                execution_time_ms=execution_time,
                confidence_score=1.0,
                next_actions=[
                    "Review diagnostic details",
                    "Check AWS permissions if issues found",
                    "Verify environment variables",
                    "Test campaign scheduling functionality"
                ],
                ui_components={
                    'diagnostics_summary': {
                        'system_health': system_health,
                        'issues': issues,
                        'clients_status': {k: v.get('status', 'UNKNOWN') for k, v in diagnostics['aws_clients'].items()},
                        'table_status': diagnostics['table_access'].get('campaigns_table', {}).get('status', 'UNKNOWN'),
                        'lambda_status': diagnostics['lambda_function'].get('status', 'UNKNOWN'),
                        'eventbridge_status': diagnostics['eventbridge_access'].get('status', 'UNKNOWN')
                    }
                }
            )
            
        except Exception as e:
            return self.handle_error(e, 'diagnose_system', "run scheduling system diagnostics")
    
    def _get_campaign_executor_lambda_arn(self) -> str:
        """Get the actual Lambda ARN for campaign execution."""
        # Try to get from environment variable first (preferred method)
        lambda_arn = os.getenv('CAMPAIGN_EXECUTOR_FUNCTION_ARN')
        if lambda_arn:
            self.logger.info(f"Using Lambda ARN from environment: {lambda_arn}")
            return lambda_arn
        
        # Fallback: Try to get function name and construct ARN
        function_name = os.getenv('CAMPAIGN_EXECUTOR_FUNCTION_NAME')
        if function_name:
            # Construct ARN from function name
            region = os.getenv('AWS_REGION', 'us-east-1')
            # Get account ID from STS
            try:
                sts_client = boto3.client('sts', region_name=region)
                account_id = sts_client.get_caller_identity()['Account']
                lambda_arn = f"arn:aws:lambda:{region}:{account_id}:function:{function_name}"
                self.logger.info(f"Constructed Lambda ARN from function name: {lambda_arn}")
                return lambda_arn
            except Exception as e:
                self.logger.error(f"Failed to construct Lambda ARN: {e}")
                return None
        
        self.logger.error("No Lambda ARN or function name found in environment variables")
        return None
    
    async def _prepare_confirmation_data(
        self,
        campaign_id: str,
        campaign: dict,
        validation_result: dict,
        action_type: str,
        schedule_time: str = None
    ) -> dict:
        """
        Prepare comprehensive confirmation data for frontend display.
        
        Args:
            campaign_id: Campaign identifier
            campaign: Campaign data from DynamoDB
            validation_result: Validation result from CampaignValidationSkill
            action_type: 'execute_now' or 'schedule'
            schedule_time: Schedule time if action_type is 'schedule'
            
        Returns:
            Confirmation data structure for frontend
        """
        try:
            # Fetch template HTML for preview
            template_html = await self._fetch_template_html(campaign.get('template_name', ''))
            
            # Get segment details for recipient count
            segment_info = await self._fetch_segment_info(campaign.get('segment_id', ''))
            
            # Prepare confirmation data structure
            confirmation_data = {
                'confirmation_required': True,
                'campaign_id': campaign_id,
                'action_type': action_type,
                'schedule_time': schedule_time,
                'campaign_details': {
                    'name': campaign.get('name', 'Unnamed Campaign'),
                    'sender_email': campaign.get('sender_email', 'Unknown'),
                    'template_name': campaign.get('template_name', 'Unknown'),
                    'segment_id': campaign.get('segment_id', 'Unknown'),
                    'segment_name': segment_info.get('name', campaign.get('segment_id', 'Unknown')),
                    'estimated_recipients': segment_info.get('customer_count', 'Unknown'),
                    'status': campaign.get('status', 'Unknown')
                },
                'validation': {
                    'is_valid': validation_result['data']['is_valid'],
                    'summary': validation_result['data']['summary'],
                    'errors': validation_result['data'].get('errors', []),
                    'warnings': validation_result['data'].get('warnings', []),
                    'checks_performed': validation_result['data'].get('checks_performed', [])
                },
                'html_preview': template_html,
                'action_details': {
                    'description': 'Execute immediately' if action_type == 'execute_now' else f'Schedule for {schedule_time}',
                    'recipients': f"Approximately {segment_info.get('customer_count', 'Unknown')} recipients",
                    'sender': campaign.get('sender_email', 'Unknown'),
                    'template': campaign.get('template_name', 'Unknown')
                }
            }
            
            return confirmation_data
            
        except Exception as e:
            self.logger.error(f"Error preparing confirmation data: {e}")
            # Return minimal confirmation data on error
            return {
                'confirmation_required': True,
                'campaign_id': campaign_id,
                'action_type': action_type,
                'schedule_time': schedule_time,
                'campaign_details': {
                    'name': campaign.get('name', 'Unnamed Campaign'),
                    'sender_email': campaign.get('sender_email', 'Unknown'),
                    'template_name': campaign.get('template_name', 'Unknown'),
                    'segment_id': campaign.get('segment_id', 'Unknown'),
                    'segment_name': campaign.get('segment_id', 'Unknown'),
                    'estimated_recipients': 'Unknown',
                    'status': campaign.get('status', 'Unknown')
                },
                'validation': validation_result.get('data', {}),
                'html_preview': '<p>Preview not available</p>',
                'action_details': {
                    'description': 'Execute immediately' if action_type == 'execute_now' else f'Schedule for {schedule_time}',
                    'recipients': 'Unknown',
                    'sender': campaign.get('sender_email', 'Unknown'),
                    'template': campaign.get('template_name', 'Unknown')
                },
                'error': str(e)
            }
    
    async def _fetch_template_html(self, template_name: str) -> str:
        """
        Fetch HTML content from SES template for preview.
        
        Args:
            template_name: Name of the SES template
            
        Returns:
            HTML content of the template
        """
        try:
            if not template_name:
                return '<p>No template specified</p>'
            
            ses_client = self.get_aws_client('sesv2')
            response = ses_client.get_email_template(TemplateName=template_name)
            
            template_content = response.get('TemplateContent', {})
            html_content = template_content.get('Html', '')
            
            if not html_content:
                return f'<p>Template "{template_name}" has no HTML content</p>'
            
            return html_content
            
        except ClientError as e:
            error_code = e.response['Error']['Code']
            if error_code == 'NotFoundException':
                return f'<p>Template "{template_name}" not found</p>'
            else:
                self.logger.error(f"Error fetching template HTML: {e}")
                return f'<p>Error loading template: {error_code}</p>'
        except Exception as e:
            self.logger.error(f"Error fetching template HTML: {e}")
            return f'<p>Error loading template preview</p>'
    
    async def _fetch_segment_info(self, segment_id: str) -> dict:
        """
        Fetch segment information including customer count.
        
        Args:
            segment_id: Segment identifier
            
        Returns:
            Segment information dictionary
        """
        try:
            if not segment_id:
                return {'name': 'Unknown', 'customer_count': 'Unknown'}
            
            segments_table_name = self.get_table_name('segment')
            segments_table = self.dynamodb.Table(segments_table_name)
            
            response = segments_table.get_item(Key={'segment_id': segment_id})
            
            if 'Item' not in response:
                return {'name': segment_id, 'customer_count': 'Unknown'}
            
            segment = response['Item']
            # Segments are written with `member_count` (see
            # customer_segmentation_skill.Segment.to_dynamodb_item).
            # The confirmation dialog used to read `customer_count`,
            # which doesn't exist on the row, so it always fell back
            # to 'Unknown' / 0.
            return {
                'name': segment.get('name', segment_id),
                'customer_count': segment.get('member_count', 'Unknown'),
                'description': segment.get('description', '')
            }
            
        except Exception as e:
            self.logger.error(f"Error fetching segment info: {e}")
            return {'name': segment_id, 'customer_count': 'Unknown'}
        
        # Try alternative environment variable name
        function_name = os.getenv('CAMPAIGN_EXECUTOR_FUNCTION_NAME')
        if function_name:
            try:
                account_id = boto3.client('sts').get_caller_identity()['Account']
                constructed_arn = f"arn:aws:lambda:{self.aws_region}:{account_id}:function:{function_name}"
                self.logger.info(f"Constructed Lambda ARN from function name: {constructed_arn}")
                return constructed_arn
            except Exception as e:
                self.logger.warning(f"Failed to construct ARN from function name {function_name}: {e}")
        
        # Fallback: construct ARN from environment and region
        try:
            account_id = boto3.client('sts').get_caller_identity()['Account']
            function_name = f"campaign-executor-{self.environment}"
            constructed_arn = f"arn:aws:lambda:{self.aws_region}:{account_id}:function:{function_name}"
            self.logger.warning(f"Using fallback Lambda ARN construction: {constructed_arn}")
            return constructed_arn
        except Exception as e:
            self.logger.error(f"Failed to get account ID for Lambda ARN construction: {e}")
            # Final fallback with placeholder account ID
            fallback_arn = f"arn:aws:lambda:{self.aws_region}:123456789012:function:campaign-executor-{self.environment}"
            self.logger.error(f"Using final fallback Lambda ARN (may not work): {fallback_arn}")
            return fallback_arn
    
    # ==================== CAMPAIGN SCHEDULING TOOLS ====================
    async def schedule_campaign_delivery(
        self,
        campaign_id: str,
        schedule_time: str,
        timezone: str = 'UTC'
    ) -> dict:
        """
        Schedule campaign for future delivery using EventBridge.
        Uses state-based confirmation - checks campaign.requires_confirmation flag.
        
        Args:
            campaign_id: Campaign identifier to schedule
            schedule_time: ISO format datetime string (e.g., '2025-01-15T10:00:00')
            timezone: Timezone for scheduling (default: UTC)
            
        Returns:
            If requires_confirmation=True and not confirmed: Returns confirmation data and asks user to confirm via chat reply
            If confirmed or no confirmation required: Schedules campaign and returns EventBridge details
        """
        start_time = datetime.now()
        
        try:
            self.logger.info(f"📅 Scheduling campaign delivery: {campaign_id} at {schedule_time}")
            
            # Get campaign table
            campaigns_table_name = self.get_table_name('campaign')
            campaigns_table = self.dynamodb.Table(campaigns_table_name)
            
            # Load campaign to check confirmation flag
            try:
                campaign_response = campaigns_table.get_item(Key={'campaign_id': campaign_id})
                if 'Item' not in campaign_response:
                    return self.create_response(
                        success=False,
                        data={'error': 'Campaign not found'},
                        message=f"Campaign {campaign_id} does not exist",
                        tool_name='schedule_campaign_delivery'
                    )
                campaign = campaign_response['Item']
            except Exception as e:
                return self.create_response(
                    success=False,
                    data={'error': 'Failed to load campaign'},
                    message=f"Failed to load campaign {campaign_id}: {str(e)}",
                    tool_name='schedule_campaign_delivery'
                )
            
            # STATE-BASED ENFORCEMENT: Check confirmation flag
            requires_confirmation = campaign.get('requires_confirmation', True)
            confirmation_status = campaign.get('confirmation_status', 'pending')
            
            self.logger.info(f"🔒 Confirmation check: requires={requires_confirmation}, status={confirmation_status}")
            
            if requires_confirmation and confirmation_status != 'confirmed':
                self.logger.info(f"⏸️  Campaign requires confirmation - returning confirmation data")
                
                # Run validation
                from .campaign_validation_skill import CampaignValidationSkill
                validation_skill = CampaignValidationSkill()
                await validation_skill.initialize_skill()
                
                validation_result = await validation_skill.validate_campaign_for_execution(
                    campaign_id=campaign_id,
                    schedule_time=schedule_time
                )
                
                if not validation_result['success'] or not validation_result['data']['is_valid']:
                    validation_data = validation_result['data']
                    error_messages = []
                    for error in validation_data.get('errors', []):
                        error_messages.append(f"❌ {error['check']}: {error['message']}")
                    
                    return self.create_response(
                        success=False,
                        data={
                            'error': 'Campaign validation failed',
                            'validation_result': validation_data,
                            'errors_summary': error_messages
                        },
                        message=f"❌ Campaign '{campaign_id}' failed validation:\n\n" + 
                               "\n".join(error_messages),
                        tool_name='schedule_campaign_delivery'
                    )
                
                # Prepare and return confirmation data
                confirmation_data = await self._prepare_confirmation_data(
                    campaign_id=campaign_id,
                    campaign=campaign,
                    validation_result=validation_result,
                    action_type='schedule',
                    schedule_time=schedule_time
                )
                
                # Add special marker for frontend parsing (backup mechanism)
                confirmation_marker = f"{{{{CONFIRMATION_REQUIRED|campaign_id:{campaign_id}|action:schedule}}}}"
                
                return self.create_response(
                    success=True,
                    data=confirmation_data,
                    message=f"{confirmation_marker}\n\n" +
                           f"⏸️  STOP - User confirmation required for campaign '{campaign.get('name', campaign_id)}'.\n\n" +
                           f"✅ Campaign validated successfully. Here are the details:\n" +
                           f"• Summary: Campaign details and recipients\n" +
                           f"• Preview: Email template preview\n" +
                           f"• Validation: All validation checks passed\n\n" +
                           f"Please reply 'confirm' to proceed with scheduling or 'reject' to cancel.\n\n" +
                           f"⚠️  DO NOT proceed with scheduling. DO NOT call any confirmation tools.\n" +
                           f"⚠️  WAIT for the user to reply with confirm or reject.\n" +
                           f"⚠️  Return this response to the orchestrator immediately and STOP.",
                    tool_name='schedule_campaign_delivery'
                )
            
            # Confirmation check passed - proceed with scheduling
            self.logger.info(f"✅ Confirmation check passed - proceeding with scheduling")
            
            # Parse schedule time for EventBridge cron expression
            try:
                scheduled_datetime = datetime.fromisoformat(schedule_time.replace('Z', '+00:00'))
            except ValueError:
                return self.create_response(
                    success=False,
                    data={'error': 'Invalid datetime format'},
                    message=f"Invalid datetime format: {schedule_time}. Use ISO format (YYYY-MM-DDTHH:MM:SS)",
                    tool_name='schedule_campaign_delivery'
                )
            
            # Create EventBridge rule name
            rule_name = f"campaign-{campaign_id}-{uuid.uuid4().hex[:8]}"
            
            # Convert to cron expression for EventBridge
            cron_expression = self._datetime_to_cron(scheduled_datetime, timezone)
            
            # Create EventBridge rule
            try:
                rule_response = self.eventbridge_client.put_rule(
                    Name=rule_name,
                    ScheduleExpression=cron_expression,
                    Description=f"Scheduled delivery for campaign {campaign_id}",
                    State='ENABLED'
                )
                
                rule_arn = rule_response['RuleArn']
                
                # Add Lambda target to the rule
                target_response = self.eventbridge_client.put_targets(
                    Rule=rule_name,
                    Targets=[
                        {
                            'Id': '1',
                            'Arn': self.lambda_arn,
                            'Input': json.dumps({
                                'campaign_id': campaign_id,
                                'action': 'execute_campaign',
                                'execution_type': 'scheduled',
                                'scheduled_time': schedule_time,
                                'timezone': timezone,
                                'rule_name': rule_name
                            })
                        }
                    ]
                )
                
                # Update campaign table with scheduling information
                scheduling_info = {
                    'type': 'once',
                    'datetime': schedule_time,
                    'timezone': timezone,
                    'eventbridge_rule_name': rule_name,
                    'eventbridge_rule_arn': rule_arn,
                    'status': 'scheduled',
                    'created_at': datetime.now().isoformat()
                }
                
                # Update campaign with scheduling info and status
                campaigns_table.update_item(
                    Key={'campaign_id': campaign_id},
                    UpdateExpression="SET scheduling = :scheduling, #status = :status, updated_date = :updated_date",
                    ExpressionAttributeNames={'#status': 'status'},
                    ExpressionAttributeValues={
                        ':scheduling': scheduling_info,
                        ':status': 'scheduled',
                        ':updated_date': datetime.now().isoformat()
                    }
                )
                
                execution_time = Decimal(str(int((datetime.now() - start_time).total_seconds() * 1000)))
                
                return self.create_response(
                    success=True,
                    data={
                        'campaign_id': campaign_id,
                        'campaign_name': campaign.get('name', 'Unnamed Campaign'),
                        'rule_name': rule_name,
                        'rule_arn': rule_arn,
                        'scheduled_time': schedule_time,
                        'timezone': timezone,
                        'cron_expression': cron_expression,
                        'lambda_target': self.lambda_arn,
                        'estimated_execution': scheduled_datetime.isoformat(),
                        'campaign_status': 'scheduled'
                    },
                    message=f"Campaign '{campaign.get('name', campaign_id)}' scheduled for {schedule_time} ({timezone})",
                    tool_name='schedule_campaign_delivery',
                    execution_time_ms=execution_time,
                    confidence_score=0.95,
                    next_actions=[
                        "Monitor scheduled campaign status",
                        "Set up campaign monitoring alerts",
                        "Prepare campaign assets",
                        "Verify segment and template readiness"
                    ],
                    ui_components={
                        'schedule_confirmation': {
                            'campaign_id': campaign_id,
                            'campaign_name': campaign.get('name', 'Unnamed Campaign'),
                            'scheduled_time': schedule_time,
                            'rule_name': rule_name,
                            'status': 'scheduled'
                        }
                    }
                )
                
            except ClientError as e:
                error_code = e.response['Error']['Code']
                if error_code == 'ResourceAlreadyExistsException':
                    return self.create_response(
                        success=False,
                        data={'error': 'Rule already exists'},
                        message=f"EventBridge rule {rule_name} already exists",
                        tool_name='schedule_campaign_delivery'
                    )
                else:
                    raise e
                    
        except Exception as e:
            return self.handle_error(e, 'schedule_campaign_delivery', f"schedule campaign {campaign_id}")
    
    async def execute_campaign_now(self, campaign_id: str) -> dict:
        """
        Execute campaign immediately by invoking the campaign executor Lambda.
        Uses state-based confirmation - checks campaign.requires_confirmation flag.
        
        Args:
            campaign_id: Campaign identifier to execute immediately
            
        Returns:
            If requires_confirmation=True and not confirmed: Returns confirmation data and asks user to confirm via chat reply
            If confirmed or no confirmation required: Executes campaign and returns execution details
        """
        start_time = datetime.now()
        
        try:
            self.logger.info(f"🚀 Executing campaign immediately: {campaign_id}")
            
            # Verify campaign exists and get campaign table
            campaigns_table_name = self.get_table_name('campaign')
            campaigns_table = self.dynamodb.Table(campaigns_table_name)
            
            try:
                campaign_response = campaigns_table.get_item(Key={'campaign_id': campaign_id})
                if 'Item' not in campaign_response:
                    return self.create_response(
                        success=False,
                        data={'error': 'Campaign not found'},
                        message=f"Campaign {campaign_id} does not exist",
                        tool_name='execute_campaign_now'
                    )
                
                campaign = campaign_response['Item']
            except Exception as e:
                return self.create_response(
                    success=False,
                    data={'error': 'Failed to load campaign'},
                    message=f"Failed to load campaign {campaign_id}: {str(e)}",
                    tool_name='execute_campaign_now'
                )
            
            # STATE-BASED ENFORCEMENT: Check confirmation flag
            requires_confirmation = campaign.get('requires_confirmation', True)
            confirmation_status = campaign.get('confirmation_status', 'pending')
            
            self.logger.info(f"🔒 Confirmation check: requires={requires_confirmation}, status={confirmation_status}")
            
            if requires_confirmation and confirmation_status != 'confirmed':
                self.logger.info(f"⏸️  Campaign requires confirmation - returning confirmation data")
                
                # Run validation
                from .campaign_validation_skill import CampaignValidationSkill
                validation_skill = CampaignValidationSkill()
                await validation_skill.initialize_skill()
                
                validation_result = await validation_skill.validate_campaign_for_execution(
                    campaign_id=campaign_id,
                    schedule_time=None
                )
                
                if not validation_result['success'] or not validation_result['data']['is_valid']:
                    validation_data = validation_result['data']
                    error_messages = []
                    for error in validation_data.get('errors', []):
                        error_messages.append(f"❌ {error['check']}: {error['message']}")
                    
                    return self.create_response(
                        success=False,
                        data={
                            'error': 'Campaign validation failed',
                            'validation_result': validation_data,
                            'errors_summary': error_messages
                        },
                        message=f"❌ Campaign '{campaign_id}' failed validation:\n\n" + 
                               "\n".join(error_messages),
                        tool_name='execute_campaign_now'
                    )
                
                # Prepare and return confirmation data
                confirmation_data = await self._prepare_confirmation_data(
                    campaign_id=campaign_id,
                    campaign=campaign,
                    validation_result=validation_result,
                    action_type='execute_now'
                )
                
                # Add special marker for frontend parsing (backup mechanism)
                confirmation_marker = f"{{{{CONFIRMATION_REQUIRED|campaign_id:{campaign_id}|action:execute_now}}}}"
                
                return self.create_response(
                    success=True,
                    data=confirmation_data,
                    message=f"{confirmation_marker}\n\n" +
                           f"⏸️  STOP - User confirmation required for campaign '{campaign.get('name', campaign_id)}'.\n\n" +
                           f"✅ Campaign validated successfully. Here are the details:\n" +
                           f"• Summary: Campaign details and recipients\n" +
                           f"• Preview: Email template preview\n" +
                           f"• Validation: All validation checks passed\n\n" +
                           f"Please reply 'confirm' to proceed with execution or 'reject' to cancel.\n\n" +
                           f"⚠️  DO NOT proceed with execution. DO NOT call any confirmation tools.\n" +
                           f"⚠️  WAIT for the user to reply with confirm or reject.\n" +
                           f"⚠️  Return this response to the orchestrator immediately and STOP.",
                    tool_name='execute_campaign_now'
                )
            
            # Confirmation check passed - proceed with execution
            self.logger.info(f"✅ Confirmation check passed - proceeding with execution")
            
            # Check if campaign is ready for execution
            # Allow 'failed' campaigns to be re-executed, but not 'completed' or 'deleted'
            if campaign.get('status') in ['completed', 'deleted']:
                return self.create_response(
                    success=False,
                    data={'error': 'Campaign not ready'},
                    message=f"Campaign {campaign_id} status is '{campaign.get('status')}' and cannot be executed. Only draft, active, paused, or failed campaigns can be executed.",
                    tool_name='execute_campaign_now',
                    next_actions=[
                        "Create a new campaign instead",
                        "Check campaign status",
                        "Use a different campaign"
                    ]
                )
            
            # Update campaign with immediate execution scheduling info (but don't change status)
            scheduling_info = {
                'type': 'now',
                'datetime': datetime.now().isoformat(),
                'timezone': 'UTC',
                'status': 'executing',
                'created_at': datetime.now().isoformat()
            }
            
            # Update campaign scheduling info only (status will be managed by campaign executor Lambda)
            campaigns_table.update_item(
                Key={'campaign_id': campaign_id},
                UpdateExpression="SET scheduling = :scheduling, updated_date = :updated_date",
                ExpressionAttributeValues={
                    ':scheduling': scheduling_info,
                    ':updated_date': datetime.now().isoformat()
                }
            )
            
            # Invoke campaign executor Lambda directly
            lambda_client = self.get_aws_client('lambda')
            
            payload = {
                'campaign_id': campaign_id,
                'action': 'execute_campaign',
                'execution_type': 'direct',
                'scheduled_time': datetime.now().isoformat(),
                'timezone': 'UTC'
            }
            
            try:
                # Validate Lambda ARN before invocation
                if not self.lambda_arn or self.lambda_arn.startswith('arn:aws:lambda:') == False:
                    return self.create_response(
                        success=False,
                        data={
                            'error': 'Invalid Lambda ARN configuration',
                            'lambda_arn': self.lambda_arn,
                            'environment_variables': {
                                'CAMPAIGN_EXECUTOR_FUNCTION_ARN': os.getenv('CAMPAIGN_EXECUTOR_FUNCTION_ARN', 'NOT SET'),
                                'CAMPAIGN_EXECUTOR_FUNCTION_NAME': os.getenv('CAMPAIGN_EXECUTOR_FUNCTION_NAME', 'NOT SET')
                            }
                        },
                        message=f"Campaign executor Lambda ARN is not properly configured: {self.lambda_arn}. Please set CAMPAIGN_EXECUTOR_FUNCTION_ARN or CAMPAIGN_EXECUTOR_FUNCTION_NAME environment variable.",
                        tool_name='execute_campaign_now',
                        next_actions=[
                            "Set CAMPAIGN_EXECUTOR_FUNCTION_ARN environment variable",
                            "Or set CAMPAIGN_EXECUTOR_FUNCTION_NAME environment variable",
                            "Check Lambda function deployment",
                            "Verify AWS permissions"
                        ]
                    )
                
                # Extract function name from ARN
                function_name = self.lambda_arn.split(':')[-1]
                self.logger.info(f"Invoking Lambda function: {function_name} (ARN: {self.lambda_arn})")
                
                # Invoke Lambda asynchronously
                lambda_response = lambda_client.invoke(
                    FunctionName=function_name,
                    InvocationType='Event',  # Asynchronous invocation
                    Payload=json.dumps(payload)
                )
                
                execution_time = Decimal(str(int((datetime.now() - start_time).total_seconds() * 1000)))
                
                return self.create_response(
                    success=True,
                    data={
                        'campaign_id': campaign_id,
                        'campaign_name': campaign.get('name', 'Unnamed Campaign'),
                        'execution_type': 'immediate',
                        'lambda_invocation_id': lambda_response.get('ResponseMetadata', {}).get('RequestId'),
                        'status_code': lambda_response.get('StatusCode'),
                        'execution_started': datetime.now().isoformat(),
                        'scheduling_updated': True,
                        'lambda_function_name': function_name,
                        'note': 'Campaign execution initiated - status will be updated by campaign executor Lambda'
                    },
                    message=f"Campaign '{campaign.get('name', campaign_id)}' execution started immediately via Lambda function '{function_name}'",
                    tool_name='execute_campaign_now',
                    execution_time_ms=execution_time,
                    confidence_score=0.95,
                    next_actions=[
                        "Monitor campaign execution progress",
                        "Check email delivery status",
                        "Review campaign analytics",
                        "Verify segment and template processing"
                    ],
                    ui_components={
                        'execution_status': {
                            'campaign_id': campaign_id,
                            'campaign_name': campaign.get('name', 'Unnamed Campaign'),
                            'execution_type': 'immediate',
                            'scheduling_updated': True,
                            'started_at': datetime.now().isoformat(),
                            'lambda_function': function_name,
                            'note': 'Execution initiated - status managed by campaign executor'
                        }
                    }
                )
                
            except ClientError as e:
                # Lambda invocation failed - provide detailed error information
                error_code = e.response.get('Error', {}).get('Code', 'Unknown')
                error_message = e.response.get('Error', {}).get('Message', str(e))
                
                self.logger.error(f"Failed to invoke campaign executor Lambda: {error_code} - {error_message}")
                
                return self.create_response(
                    success=False,
                    data={
                        'error': 'Lambda invocation failed',
                        'error_code': error_code,
                        'error_message': error_message,
                        'lambda_arn': self.lambda_arn,
                        'function_name': self.lambda_arn.split(':')[-1] if self.lambda_arn else 'Unknown'
                    },
                    message=f"Failed to execute campaign {campaign_id}: {error_code} - {error_message}. Check Lambda function deployment and permissions.",
                    tool_name='execute_campaign_now',
                    next_actions=[
                        "Check Lambda function exists and is deployed",
                        "Verify IAM permissions for Lambda invocation",
                        "Check Lambda function configuration",
                        "Review CloudWatch logs for Lambda errors"
                    ]
                )
                
        except Exception as e:
            return self.handle_error(e, 'execute_campaign_now', f"execute campaign {campaign_id} immediately")
    async def reschedule_campaign(self, campaign_id: str, new_schedule_time: str) -> dict:
        """
        Update scheduled delivery time for campaign.
        
        Args:
            campaign_id: Campaign identifier to reschedule
            new_schedule_time: New ISO format datetime string
            
        Returns:
            Rescheduling result with updated rule information
        """
        start_time = datetime.now()
        
        try:
            self.logger.info(f"Rescheduling campaign: {campaign_id} to {new_schedule_time}")
            
            # Parse new schedule time
            try:
                new_datetime = datetime.fromisoformat(new_schedule_time.replace('Z', '+00:00'))
            except ValueError:
                return self.create_response(
                    success=False,
                    data={'error': 'Invalid datetime format'},
                    message=f"Invalid datetime format: {new_schedule_time}",
                    tool_name='reschedule_campaign'
                )
            
            # Check if new time is in the future
            if new_datetime <= datetime.now():
                return self.create_response(
                    success=False,
                    data={'error': 'New schedule time must be in the future'},
                    message=f"New schedule time {new_schedule_time} must be in the future",
                    tool_name='reschedule_campaign'
                )
            
            # Find existing rule for campaign (mock - in real implementation, query DynamoDB)
            existing_rules = await self._find_campaign_rules(campaign_id)
            
            if not existing_rules:
                return self.create_response(
                    success=False,
                    data={'error': 'No scheduled campaign found'},
                    message=f"No scheduled campaign found for {campaign_id}",
                    tool_name='reschedule_campaign',
                    next_actions=["Schedule the campaign first", "Check campaign ID"]
                )
            
            rule_name = existing_rules[0]['rule_name']
            
            # Update EventBridge rule with new schedule
            new_cron = self._datetime_to_cron(new_datetime, 'UTC')
            
            try:
                self.eventbridge_client.put_rule(
                    Name=rule_name,
                    ScheduleExpression=new_cron,
                    Description=f"Rescheduled delivery for campaign {campaign_id}",
                    State='ENABLED'
                )
                
                execution_time = Decimal(str(int((datetime.now() - start_time).total_seconds() * 1000)))
                
                return self.create_response(
                    success=True,
                    data={
                        'campaign_id': campaign_id,
                        'rule_name': rule_name,
                        'old_schedule_time': existing_rules[0].get('scheduled_time'),
                        'new_schedule_time': new_schedule_time,
                        'new_cron_expression': new_cron
                    },
                    message=f"Campaign {campaign_id} rescheduled to {new_schedule_time}",
                    tool_name='reschedule_campaign',
                    execution_time_ms=execution_time,
                    confidence_score=0.9,
                    next_actions=[
                        "Confirm new schedule time",
                        "Update campaign notifications",
                        "Monitor rescheduled campaign"
                    ]
                )
                
            except ClientError as e:
                if e.response['Error']['Code'] == 'ResourceNotFoundException':
                    return self.create_response(
                        success=False,
                        data={'error': 'EventBridge rule not found'},
                        message=f"EventBridge rule {rule_name} not found",
                        tool_name='reschedule_campaign'
                    )
                else:
                    raise e
                    
        except Exception as e:
            return self.handle_error(e, 'reschedule_campaign', f"reschedule campaign {campaign_id}")
    async def cancel_scheduled_campaign(self, campaign_id: str) -> dict:
        """
        Cancel scheduled campaign delivery.
        
        Args:
            campaign_id: Campaign identifier to cancel
            
        Returns:
            Cancellation result with cleanup confirmation
        """
        start_time = datetime.now()
        
        try:
            self.logger.info(f"Canceling scheduled campaign: {campaign_id}")
            
            # Find existing rules for campaign
            existing_rules = await self._find_campaign_rules(campaign_id)
            
            if not existing_rules:
                return self.create_response(
                    success=False,
                    data={'error': 'No scheduled campaign found'},
                    message=f"No scheduled campaign found for {campaign_id}",
                    tool_name='cancel_scheduled_campaign'
                )
            
            canceled_rules = []
            
            for rule_info in existing_rules:
                rule_name = rule_info['rule_name']
                
                try:
                    # Remove targets first
                    self.eventbridge_client.remove_targets(
                        Rule=rule_name,
                        Ids=['1']
                    )
                    
                    # Delete the rule
                    self.eventbridge_client.delete_rule(
                        Name=rule_name
                    )
                    
                    canceled_rules.append(rule_name)
                    self.logger.info(f"Canceled EventBridge rule: {rule_name}")
                    
                except ClientError as e:
                    if e.response['Error']['Code'] != 'ResourceNotFoundException':
                        self.logger.error(f"Failed to cancel rule {rule_name}: {e}")
            
            execution_time = Decimal(str(int((datetime.now() - start_time).total_seconds() * 1000)))
            
            return self.create_response(
                success=len(canceled_rules) > 0,
                data={
                    'campaign_id': campaign_id,
                    'canceled_rules': canceled_rules,
                    'rules_found': len(existing_rules),
                    'rules_canceled': len(canceled_rules)
                },
                message=f"Campaign {campaign_id} scheduling canceled. Removed {len(canceled_rules)} EventBridge rules.",
                tool_name='cancel_scheduled_campaign',
                execution_time_ms=execution_time,
                confidence_score=1.0,
                next_actions=[
                    "Confirm cancellation",
                    "Reschedule if needed",
                    "Update campaign status"
                ]
            )
            
        except Exception as e:
            return self.handle_error(e, 'cancel_scheduled_campaign', f"cancel scheduled campaign {campaign_id}")
    async def list_scheduled_campaigns(self) -> dict:
        """
        List all campaigns scheduled for future delivery.
        
        Returns:
            List of scheduled campaigns with rule details and timing
        """
        start_time = datetime.now()
        
        try:
            self.logger.info("Listing scheduled campaigns")
            
            # Get EventBridge rules (filtered by naming pattern)
            try:
                response = self.eventbridge_client.list_rules(
                    NamePrefix='campaign-'
                )
                
                rules = response.get('Rules', [])
            except Exception as e:
                self.logger.error(f"Failed to list EventBridge rules: {e}")
                rules = []
            
            scheduled_campaigns = []
            
            for rule in rules:
                rule_name = rule['Name']
                
                # Extract campaign ID from rule name
                if rule_name.startswith('campaign-'):
                    try:
                        campaign_id = rule_name.split('-')[1]
                        
                        # Get rule targets to extract campaign details
                        targets_response = self.eventbridge_client.list_targets_by_rule(
                            Rule=rule_name
                        )
                        
                        targets = targets_response.get('Targets', [])
                        campaign_details = {}
                        
                        if targets and targets[0].get('Input'):
                            try:
                                campaign_details = json.loads(targets[0]['Input'])
                            except json.JSONDecodeError:
                                pass
                        
                        # Parse schedule expression
                        schedule_info = self._parse_cron_expression(rule.get('ScheduleExpression', ''))
                        
                        scheduled_campaign = {
                            'campaign_id': campaign_id,
                            'rule_name': rule_name,
                            'rule_arn': rule['Arn'],
                            'state': rule['State'],
                            'description': rule.get('Description', ''),
                            'schedule_expression': rule.get('ScheduleExpression', ''),
                            'next_execution': schedule_info.get('next_execution'),
                            'timezone': campaign_details.get('timezone', 'UTC'),
                            'scheduled_time': campaign_details.get('scheduled_time'),
                            'created_at': campaign_details.get('created_at')
                        }
                        
                        scheduled_campaigns.append(scheduled_campaign)
                        
                    except Exception as e:
                        self.logger.warning(f"Failed to process rule {rule_name}: {e}")
            
            # Sort by next execution time
            scheduled_campaigns.sort(key=lambda x: x.get('next_execution', ''))
            
            execution_time = Decimal(str(int((datetime.now() - start_time).total_seconds() * 1000)))
            
            return self.create_response(
                success=True,
                data={
                    'scheduled_campaigns': scheduled_campaigns,
                    'total_count': len(scheduled_campaigns),
                    'active_rules': len([c for c in scheduled_campaigns if c['state'] == 'ENABLED']),
                    'disabled_rules': len([c for c in scheduled_campaigns if c['state'] == 'DISABLED'])
                },
                message=f"Found {len(scheduled_campaigns)} scheduled campaigns",
                tool_name='list_scheduled_campaigns',
                execution_time_ms=execution_time,
                confidence_score=1.0,
                next_actions=[
                    "Review upcoming campaigns",
                    "Modify schedules if needed",
                    "Monitor campaign readiness"
                ],
                ui_components={
                    'campaigns_calendar': {
                        'campaigns': scheduled_campaigns,
                        'view_type': 'timeline'
                    }
                }
            )
            
        except Exception as e:
            return self.handle_error(e, 'list_scheduled_campaigns', "list scheduled campaigns")
    
    async def create_recurring_schedule(
        self,
        campaign_template_id: str,
        cron_expression: str
    ) -> dict:
        """
        Set up recurring campaign delivery schedule.
        
        Args:
            campaign_template_id: Template for recurring campaigns
            cron_expression: Cron expression for recurrence (e.g., '0 10 * * MON')
            
        Returns:
            Recurring schedule setup result with rule details
        """
        start_time = datetime.now()
        
        try:
            self.logger.info(f"Creating recurring schedule for template {campaign_template_id}")
            
            # Validate cron expression
            if not self._validate_cron_expression(cron_expression):
                return self.create_response(
                    success=False,
                    data={'error': 'Invalid cron expression'},
                    message=f"Invalid cron expression: {cron_expression}",
                    tool_name='create_recurring_schedule',
                    next_actions=["Use valid cron format", "Check cron expression syntax"]
                )
            
            # Create recurring rule name
            rule_name = f"recurring-{campaign_template_id}-{uuid.uuid4().hex[:8]}"
            
            # Create EventBridge rule for recurring schedule
            try:
                rule_response = self.eventbridge_client.put_rule(
                    Name=rule_name,
                    ScheduleExpression=f"cron({cron_expression})",
                    Description=f"Recurring schedule for campaign template {campaign_template_id}",
                    State='ENABLED'
                )
                
                rule_arn = rule_response['RuleArn']
                
                # Add Lambda target for recurring execution
                self.eventbridge_client.put_targets(
                    Rule=rule_name,
                    Targets=[
                        {
                            'Id': '1',
                            'Arn': self.lambda_arn,
                            'Input': json.dumps({
                                'campaign_template_id': campaign_template_id,
                                'action': 'execute_recurring_campaign',
                                'cron_expression': cron_expression,
                                'rule_name': rule_name,
                                'is_recurring': True
                            })
                        }
                    ]
                )
                
                # Calculate next execution times
                next_executions = self._calculate_next_executions(cron_expression, 5)
                
                execution_time = Decimal(str(int((datetime.now() - start_time).total_seconds() * 1000)))
                
                return self.create_response(
                    success=True,
                    data={
                        'campaign_template_id': campaign_template_id,
                        'rule_name': rule_name,
                        'rule_arn': rule_arn,
                        'cron_expression': cron_expression,
                        'schedule_description': self._describe_cron_schedule(cron_expression),
                        'next_executions': next_executions,
                        'recurring_enabled': True
                    },
                    message=f"Recurring schedule created for template {campaign_template_id}",
                    tool_name='create_recurring_schedule',
                    execution_time_ms=execution_time,
                    confidence_score=0.95,
                    next_actions=[
                        "Monitor recurring executions",
                        "Set up campaign template",
                        "Configure execution notifications"
                    ],
                    ui_components={
                        'recurring_schedule': {
                            'template_id': campaign_template_id,
                            'schedule': self._describe_cron_schedule(cron_expression),
                            'next_runs': next_executions
                        }
                    }
                )
                
            except ClientError as e:
                if e.response['Error']['Code'] == 'ResourceAlreadyExistsException':
                    return self.create_response(
                        success=False,
                        data={'error': 'Recurring schedule already exists'},
                        message=f"Recurring schedule rule {rule_name} already exists",
                        tool_name='create_recurring_schedule'
                    )
                else:
                    raise e
                    
        except Exception as e:
            return self.handle_error(e, 'create_recurring_schedule', f"create recurring schedule for {campaign_template_id}")
    
    # ==================== HELPER METHODS ====================
    
    def _datetime_to_cron(self, dt: datetime, timezone: str) -> str:
        """Convert datetime to EventBridge cron expression."""
        # EventBridge cron format: cron(minute hour day month day-of-week year)
        return f"cron({dt.minute} {dt.hour} {dt.day} {dt.month} ? {dt.year})"
    
    def _validate_cron_expression(self, cron_expr: str) -> bool:
        """Validate cron expression format."""
        # Basic validation - in real implementation, use more comprehensive validation
        parts = cron_expr.split()
        return len(parts) == 6  # minute hour day month day-of-week year
    
    def _describe_cron_schedule(self, cron_expr: str) -> str:
        """Convert cron expression to human-readable description."""
        # Simplified description - in real implementation, use cron-descriptor library
        parts = cron_expr.split()
        if len(parts) != 6:
            return "Invalid cron expression"
        
        minute, hour, day, month, dow, year = parts
        
        if minute == "0" and hour == "10" and day == "*" and month == "*" and dow == "MON":
            return "Every Monday at 10:00 AM"
        elif minute == "0" and hour == "9" and day == "1" and month == "*":
            return "First day of every month at 9:00 AM"
        else:
            return f"Custom schedule: {cron_expr}"
    
    def _calculate_next_executions(self, cron_expr: str, count: int) -> List[str]:
        """Calculate next execution times for cron expression."""
        # Mock implementation - in real implementation, use croniter library
        next_times = []
        base_time = datetime.now()
        
        for i in range(count):
            # Simple mock - add days for demonstration
            next_time = base_time + timedelta(days=i+1)
            next_times.append(next_time.isoformat())
        
        return next_times
    
    def _parse_cron_expression(self, schedule_expr: str) -> Dict[str, Any]:
        """Parse EventBridge schedule expression."""
        if not schedule_expr.startswith('cron('):
            return {'next_execution': None}
        
        # Mock parsing - in real implementation, parse actual cron
        return {
            'next_execution': (datetime.now() + timedelta(hours=1)).isoformat(),
            'description': 'Next execution in 1 hour'
        }
    
    async def _find_campaign_rules(self, campaign_id: str) -> List[Dict[str, Any]]:
        """Find EventBridge rules for a campaign."""
        # Mock implementation - in real implementation, query DynamoDB or EventBridge
        return [
            {
                'rule_name': f'campaign-{campaign_id}-12345678',
                'scheduled_time': '2025-01-15T10:00:00Z',
                'status': 'scheduled'
            }
        ]

    
    @tool
    async def confirm_campaign_action(
        self,
        campaign_id: str,
        action_type: str,
        confirmed: bool,
        confirmed_by: str = None,
        schedule_time: str = None,
        timezone: str = 'UTC'
    ) -> dict:
        """
        Handle user confirmation/rejection from chat reply.
        Updates DynamoDB confirmation flags and executes if confirmed.
        
        STATE-BASED ENFORCEMENT: This method updates the campaign's confirmation_status
        flag in DynamoDB, which is checked by execute_campaign_now() and schedule_campaign_delivery().
        
        Args:
            campaign_id: Campaign identifier
            action_type: Type of action - 'execute_now' or 'schedule'
            confirmed: True if user replied confirm, False if user replied reject
            confirmed_by: Optional user identifier for audit trail
            schedule_time: Required if action_type='schedule' - ISO format datetime
            timezone: Timezone for scheduling (default: UTC)
            
        Returns:
            If confirmed=True: Updates flag and executes/schedules campaign
            If confirmed=False: Updates flag to 'rejected' and returns cancellation message
        """
        start_time = datetime.now()
        
        try:
            self.logger.info(f"🔒 Processing confirmation: campaign={campaign_id}, action={action_type}, confirmed={confirmed}")
            
            # Get campaign table
            campaigns_table_name = self.get_table_name('campaign')
            campaigns_table = self.dynamodb.Table(campaigns_table_name)
            
            # Load campaign to verify it exists
            try:
                campaign_response = campaigns_table.get_item(Key={'campaign_id': campaign_id})
                if 'Item' not in campaign_response:
                    return self.create_response(
                        success=False,
                        data={'error': 'Campaign not found'},
                        message=f"Campaign {campaign_id} does not exist",
                        tool_name='confirm_campaign_action'
                    )
                campaign = campaign_response['Item']
            except Exception as e:
                return self.create_response(
                    success=False,
                    data={'error': 'Failed to load campaign'},
                    message=f"Failed to load campaign {campaign_id}: {str(e)}",
                    tool_name='confirm_campaign_action'
                )
            
            if not confirmed:
                # User rejected - update flag to prevent execution
                self.logger.info(f"❌ User rejected {action_type} for campaign {campaign_id}")
                
                campaigns_table.update_item(
                    Key={'campaign_id': campaign_id},
                    UpdateExpression="SET confirmation_status = :status, rejected_at = :timestamp, updated_date = :updated",
                    ExpressionAttributeValues={
                        ':status': 'rejected',
                        ':timestamp': datetime.now().isoformat(),
                        ':updated': datetime.now().isoformat()
                    }
                )
                
                return self.create_response(
                    success=True,
                    data={
                        'action': 'cancelled',
                        'campaign_id': campaign_id,
                        'campaign_name': campaign.get('name', 'Unnamed Campaign'),
                        'action_type': action_type,
                        'confirmation_status': 'rejected'
                    },
                    message=f"❌ Campaign '{campaign.get('name', campaign_id)}' execution cancelled by user.",
                    tool_name='confirm_campaign_action'
                )
            
            # User confirmed - update flag to allow execution
            self.logger.info(f"✅ User confirmed {action_type} for campaign {campaign_id}")
            
            update_expression = "SET confirmation_status = :status, confirmed_at = :timestamp, updated_date = :updated"
            expression_values = {
                ':status': 'confirmed',
                ':timestamp': datetime.now().isoformat(),
                ':updated': datetime.now().isoformat()
            }
            
            if confirmed_by:
                update_expression += ", confirmed_by = :confirmed_by"
                expression_values[':confirmed_by'] = confirmed_by
            
            campaigns_table.update_item(
                Key={'campaign_id': campaign_id},
                UpdateExpression=update_expression,
                ExpressionAttributeValues=expression_values
            )
            
            self.logger.info(f"🔓 Updated confirmation flag to 'confirmed' for campaign {campaign_id}")
            
            # Now execute the action - flag check will pass
            if action_type == 'execute_now':
                return await self.execute_campaign_now(campaign_id)
                
            elif action_type == 'schedule':
                if not schedule_time:
                    return self.create_response(
                        success=False,
                        data={'error': 'Missing schedule_time'},
                        message="Schedule time is required for scheduling action",
                        tool_name='confirm_campaign_action'
                    )
                
                return await self.schedule_campaign_delivery(
                    campaign_id=campaign_id,
                    schedule_time=schedule_time,
                    timezone=timezone
                )
            
            else:
                return self.create_response(
                    success=False,
                    data={'error': 'Invalid action_type'},
                    message=f"Invalid action_type: {action_type}. Must be 'execute_now' or 'schedule'",
                    tool_name='confirm_campaign_action'
                )
                
        except Exception as e:
            return self.handle_error(e, 'confirm_campaign_action', f"process confirmation for campaign {campaign_id}")

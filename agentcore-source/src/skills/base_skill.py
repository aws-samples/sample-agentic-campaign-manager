"""
Base Skill Class for Email Marketing Multi-Skill Architecture.

Provides common functionality and interfaces for all specialized skills
in the AgentCore Runtime email marketing system.
"""

import structlog
from typing import Dict, List, Any, Optional
from datetime import datetime
from abc import ABC, abstractmethod
import boto3
import os
from botocore.exceptions import ClientError, NoCredentialsError, BotoCoreError

logger = structlog.get_logger(__name__)


class TableNameRegistry:
    """Centralized table name management with environment variable loading."""
    
    TABLE_NAME_MAPPING = {
        'campaign': 'CAMPAIGN_TABLE_NAME',
        'segment': 'SEGMENT_TABLE_NAME',
        'asset': 'ASSET_TABLE_NAME',
        'customer': 'CUSTOMER_TABLE_NAME',
        'email_delivery': 'EMAIL_DELIVERY_TABLE_NAME',
        'email_template_metadata': 'EMAIL_TEMPLATE_METADATA_TABLE_NAME',
        'customer_segment_membership': 'CUSTOMER_SEGMENT_MEMBERSHIP_TABLE_NAME',
    }
    
    def __init__(self):
        self.logger = structlog.get_logger("table_registry")
    
    def get_table_name(self, table_type: str) -> str:
        """Get table name from environment variables."""
        if table_type not in self.TABLE_NAME_MAPPING:
            available_types = list(self.TABLE_NAME_MAPPING.keys())
            self.logger.error(f"Unsupported table type '{table_type}'. Available: {available_types}")
            raise ValueError(f"Unsupported table type '{table_type}'. Available: {available_types}")
        
        env_var = self.TABLE_NAME_MAPPING[table_type]
        table_name = os.getenv(env_var)
        
        self.logger.info(f"Looking for environment variable '{env_var}' for table type '{table_type}'")
        
        if not table_name:
            # Log all environment variables for debugging
            all_env_vars = {k: v for k, v in os.environ.items() if 'TABLE' in k}
            self.logger.error(f"Environment variable {env_var} not set for table type '{table_type}'")
            self.logger.error(f"Available TABLE environment variables: {all_env_vars}")
            raise ValueError(f"Environment variable {env_var} not set for table type '{table_type}'")
        
        self.logger.info(f"✅ Found table name: {table_name}")
        return table_name


class SkillResponse:
    """
    Standardized response format for all skill tools.
    
    Provides consistent structure for tool responses across all skills
    with enhanced metadata for Streamlit UI integration.
    """
    
    def __init__(
        self,
        success: bool,
        data: Dict[str, Any],
        message: str,
        skill_name: str,
        tool_name: str,
        execution_time_ms: Optional[int] = None,
        confidence_score: Optional[float] = None,
        next_actions: Optional[List[str]] = None,
        ui_components: Optional[Dict[str, Any]] = None,
        ui_field: Optional[Dict[str, Any]] = None
    ):
        self.success = success
        self.data = data
        self.message = message
        self.skill_name = skill_name
        self.tool_name = tool_name
        self.execution_time_ms = execution_time_ms or 0
        self.confidence_score = confidence_score or 1.0
        self.next_actions = next_actions or []
        self.ui_components = ui_components or {}
        self.ui_field = ui_field or {}
        self.timestamp = datetime.now().isoformat()
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert response to dictionary format with enhanced tool metadata."""
        return {
            'success': self.success,
            'data': self.data,
            'message': self.message,
            'metadata': {
                'skill_name': self.skill_name,
                'tool_name': self.tool_name,
                'specific_tool': self.tool_name,  # NEW: For better tracking
                'execution_time_ms': self.execution_time_ms,
                'confidence_score': self.confidence_score,
                'timestamp': self.timestamp,
                'next_suggested_actions': self.next_actions,
                'tool_metadata': {
                    'category': self._get_tool_category(),
                    'icon': self._get_tool_icon(),
                    'description': self._get_tool_description()
                }
            },
            'ui_components': self.ui_components,
            'ui_field': self.ui_field
        }
    
    def _get_tool_category(self) -> str:
        """Get category for the tool based on its name."""
        if 'create' in self.tool_name.lower():
            return 'creation'
        elif 'list' in self.tool_name.lower() or 'get' in self.tool_name.lower():
            return 'listing'
        elif 'edit' in self.tool_name.lower() or 'update' in self.tool_name.lower():
            return 'modification'
        elif 'delete' in self.tool_name.lower() or 'remove' in self.tool_name.lower():
            return 'deletion'
        elif 'preview' in self.tool_name.lower() or 'view' in self.tool_name.lower():
            return 'preview'
        elif 'validate' in self.tool_name.lower() or 'check' in self.tool_name.lower():
            return 'validation'
        elif 'generate' in self.tool_name.lower() or 'ai' in self.tool_name.lower():
            return 'generation'
        elif 'analyze' in self.tool_name.lower() or 'report' in self.tool_name.lower():
            return 'analysis'
        else:
            return 'general'
    
    def _get_tool_icon(self) -> str:
        """Get icon for the tool based on its name and category."""
        tool_lower = self.tool_name.lower()
        
        # Specific tool icons
        if 'create' in tool_lower:
            return '➕'
        elif 'list' in tool_lower:
            return '📋'
        elif 'edit' in tool_lower or 'update' in tool_lower:
            return '✏️'
        elif 'delete' in tool_lower or 'remove' in tool_lower:
            return '🗑️'
        elif 'preview' in tool_lower or 'view' in tool_lower:
            return '👁️'
        elif 'validate' in tool_lower or 'check' in tool_lower:
            return '✅'
        elif 'generate' in tool_lower or 'ai' in tool_lower:
            return '🤖'
        elif 'analyze' in tool_lower or 'report' in tool_lower:
            return '📊'
        elif 'send' in tool_lower or 'deliver' in tool_lower:
            return '📤'
        elif 'segment' in tool_lower:
            return '🎯'
        elif 'campaign' in tool_lower:
            return '📋'
        elif 'template' in tool_lower:
            return '📧'
        else:
            return '🔧'
    
    def _get_tool_description(self) -> str:
        """Get description for the tool based on its name."""
        return f"{self.skill_name} - {self.tool_name.replace('_', ' ').title()}"


class BaseSkill(ABC):
    """
    Abstract base class for all email marketing skills.
    
    Provides common functionality including AWS client initialization,
    error handling, logging, standardized response formatting, and
    enhanced table access management.
    """
    
    def __init__(self, skill_name: str, description: str):
        self.skill_name = skill_name
        self.description = description
        self.logger = structlog.get_logger(f"skill.{skill_name.lower()}")
        
        # AWS configuration
        self.aws_region = os.getenv('AWS_REGION', 'us-east-1')
        self.environment = os.getenv('ENVIRONMENT', 'dev')
        
        # Initialize table name registry
        self.table_registry = TableNameRegistry()
        
        # Initialize AWS clients (will be overridden by subclasses)
        self._aws_clients = {}
        
        self.logger.info(f"Initializing {skill_name} skill")
    
    def get_table_name(self, table_type: str) -> str:
        """Get table name from registry."""
        try:
            table_name = self.table_registry.get_table_name(table_type)
            self.logger.info(f"✅ Retrieved table name for '{table_type}': {table_name}")
            return table_name
        except Exception as e:
            self.logger.error(f"❌ Failed to get table name for '{table_type}': {e}")
            # Log all environment variables for debugging
            import os
            env_vars = {k: v for k, v in os.environ.items() if 'TABLE' in k}
            self.logger.error(f"Available TABLE environment variables: {env_vars}")
            raise
    
    def get_aws_client(self, service_name: str) -> Any:
        """
        Get or create AWS client for specified service.
        
        Args:
            service_name: AWS service name (e.g., 'ses', 's3', 'dynamodb')
            
        Returns:
            Boto3 client for the service
        """
        if service_name not in self._aws_clients:
            try:
                import boto3
                from botocore.config import Config
                from botocore.credentials import InstanceMetadataProvider, InstanceMetadataFetcher
                from botocore.utils import InstanceMetadataRegionFetcher
                
                # Create config with retry and timeout settings
                config = Config(
                    region_name=self.aws_region,
                    retries={'max_attempts': 3, 'mode': 'adaptive'},
                    read_timeout=30,
                    connect_timeout=10
                )
                
                self.logger.info(f"Creating {service_name} client for {self.skill_name}")
                
                # In AgentCore Runtime, we should use the default credential chain
                # which includes IAM roles for tasks/containers
                try:
                    # Create client using default credential chain
                    self._aws_clients[service_name] = boto3.client(
                        service_name,
                        config=config
                    )
                    
                    self.logger.info(f"✅ Created {service_name} client using default credential chain")
                    
                    # Test the client with a simple operation to verify credentials work
                    if service_name == 'dynamodb':
                        # Test DynamoDB client
                        try:
                            response = self._aws_clients[service_name].list_tables(Limit=1)
                            self.logger.info(f"✅ DynamoDB client test successful - found {len(response.get('TableNames', []))} tables")
                        except Exception as test_error:
                            self.logger.error(f"❌ DynamoDB client test failed: {test_error}")
                            # Log more details about the error
                            if hasattr(test_error, 'response'):
                                error_code = test_error.response.get('Error', {}).get('Code', 'Unknown')
                                error_message = test_error.response.get('Error', {}).get('Message', str(test_error))
                                self.logger.error(f"AWS Error Code: {error_code}, Message: {error_message}")
                            raise
                    elif service_name in ['ses', 'sesv2']:
                        # Test SES client (both v1 and v2)
                        try:
                            if service_name == 'sesv2':
                                # SES v2 uses get_account() instead of get_send_quota()
                                self._aws_clients[service_name].get_account()
                            else:
                                # SES v1 uses get_send_quota()
                                self._aws_clients[service_name].get_send_quota()
                            self.logger.info(f"✅ {service_name.upper()} client test successful")
                        except Exception as test_error:
                            self.logger.error(f"❌ {service_name.upper()} client test failed: {test_error}")
                            if hasattr(test_error, 'response'):
                                error_code = test_error.response.get('Error', {}).get('Code', 'Unknown')
                                error_message = test_error.response.get('Error', {}).get('Message', str(test_error))
                                self.logger.error(f"AWS Error Code: {error_code}, Message: {error_message}")
                            raise
                    
                except Exception as client_error:
                    self.logger.error(f"❌ Failed to create or test {service_name} client: {client_error}")
                    
                    # Log credential debugging information
                    try:
                        session = boto3.Session()
                        credentials = session.get_credentials()
                        if credentials:
                            self.logger.info(f"Credentials available: access_key={credentials.access_key[:10]}..., method={credentials.method}")
                        else:
                            self.logger.error("No credentials found in session")
                    except Exception as cred_error:
                        self.logger.error(f"Failed to check credentials: {cred_error}")
                    
                    # Log environment variables that might affect credentials
                    cred_env_vars = ['AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY', 'AWS_SESSION_TOKEN', 
                                   'AWS_ROLE_ARN', 'AWS_WEB_IDENTITY_TOKEN_FILE', 'AWS_PROFILE',
                                   'AWS_CONTAINER_CREDENTIALS_RELATIVE_URI', 'AWS_CONTAINER_CREDENTIALS_FULL_URI']
                    for var in cred_env_vars:
                        value = os.getenv(var, 'NOT SET')
                        if 'SECRET' in var or 'TOKEN' in var:
                            self.logger.info(f"  {var} = {'[SET]' if value != 'NOT SET' else '[NOT SET]'}")
                        else:
                            self.logger.info(f"  {var} = {value}")
                    
                    raise client_error
                
            except Exception as e:
                self.logger.error(f"❌ Failed to initialize {service_name} client: {e}")
                # Set client to None and raise the error
                self._aws_clients[service_name] = None
                raise
        
        return self._aws_clients[service_name]
    
    def create_response(
        self,
        success: bool,
        data: Dict[str, Any],
        message: str,
        tool_name: str,
        execution_time_ms: Optional[int] = None,
        confidence_score: Optional[float] = None,
        next_actions: Optional[List[str]] = None,
        ui_components: Optional[Dict[str, Any]] = None,
        ui_field: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """
        Create standardized skill response.
        
        Args:
            success: Whether the operation succeeded
            data: Core tool result data
            message: Human-readable message
            tool_name: Name of the tool that was executed
            execution_time_ms: Optional execution time
            confidence_score: Optional confidence score (0.0-1.0)
            next_actions: Optional list of suggested next actions
            ui_components: Optional UI component data for Streamlit (deprecated, use ui_field)
            ui_field: Simplified UI field with resource type and ID only
            
        Returns:
            Standardized response dictionary
        """
        response = SkillResponse(
            success=success,
            data=data,
            message=message,
            skill_name=self.skill_name,
            tool_name=tool_name,
            execution_time_ms=execution_time_ms,
            confidence_score=confidence_score,
            next_actions=next_actions,
            ui_components=ui_components,
            ui_field=ui_field
        )
        
        return response.to_dict()
    
    def handle_error(
        self,
        error: Exception,
        tool_name: str,
        operation_description: str,
        context: Optional[Dict[str, Any]] = None,
        resource_type: Optional[str] = None,
        resource_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Handle errors consistently across all skills.

        ``resource_type`` + ``resource_id`` (when supplied) emit a
        ``ui_field`` with action ``listed`` or ``deleted`` so the FE
        still refreshes the relevant tab on a failed mutation. Without
        them, error paths leave the UI stale even though the row state
        may have changed before the error fired.
        """
        error_message = f"Failed to {operation_description}: {str(error)}"
        self.logger.error(f"{self.skill_name}.{tool_name} error: {error_message}")

        ui_field = None
        if resource_type:
            try:
                # Lazy import to avoid circular deps in skills that don't
                # need ui_field translation.
                from .ui_response_helper import NavAction, make_ui_field
                # An error path always at least wants a tab-switch +
                # refresh — pick `deleted` (which carries refresh=True
                # at the FE) so the list re-fetches after the failure.
                ui_field = make_ui_field(
                    resource_type, NavAction.DELETED, resource_id
                ) if resource_id else make_ui_field(
                    resource_type, NavAction.LISTED
                )
            except Exception:
                ui_field = None

        return self.create_response(
            success=False,
            data={'error': str(error), 'error_type': type(error).__name__},
            message=error_message,
            tool_name=tool_name,
            confidence_score=0.0,
            ui_field=ui_field,
        )
    
    @abstractmethod
    def get_tool_list(self) -> List[str]:
        """
        Get list of available tools for this skill.
        
        Returns:
            List of tool names available in this skill
        """
        pass
    
    @abstractmethod
    async def initialize_skill(self) -> None:
        """
        Initialize skill-specific resources and configurations.
        
        This method should be implemented by each skill to set up
        any required AWS resources, validate configurations, etc.
        """
        pass
    
    def get_skill_info(self) -> Dict[str, Any]:
        """Get information about this skill."""
        return {
            'name': self.skill_name,
            'description': self.description,
            'tools_available': self.get_tool_list(),
            'tool_count': len(self.get_tool_list()),
            'aws_region': self.aws_region,
            'environment': self.environment,
            'initialized': True
        }
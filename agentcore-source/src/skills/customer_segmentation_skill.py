"""
Customer Segmentation Skill for Multi-Skill Email Marketing Architecture.

Specialized skill for batch customer segmentation using AWS analytics services:
- S3 for customer data storage
- Athena + Glue for SQL-based segmentation queries  
- DynamoDB for segment metadata and status tracking
- Batch processing workflow with status lifecycle (DRAFT → RUNNING → READY → FAILED)
"""

import structlog
from typing import Dict, List, Any, Optional
from datetime import datetime, timedelta
import boto3
import json
import uuid
import re
import os
import asyncio
from botocore.exceptions import ClientError
from dataclasses import dataclass, field
from enum import Enum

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
from . import kb_search
from .segment_eda_cache_store import SegmentEdaCacheStore
from .segment_membership_store import SegmentMembershipStore
from .ui_response_helper import NavAction, customer_ui, segment_ui

logger = structlog.get_logger(__name__)


def _normalize_gender(value: Any) -> str:
    """Coerce any caller-supplied gender into the canonical 'M' / 'F' / 'Other'.

    The seed script writes the short form, but agents (and humans) often
    pass 'Male' / 'Female' / 'male' verbatim. Normalizing at the single
    write boundary keeps the column from drifting into mixed encodings.
    """
    v = str(value or '').strip().lower()
    if v in ('m', 'male'):
        return 'M'
    if v in ('f', 'female'):
        return 'F'
    return 'Other'


class SegmentStatus(Enum):
    """Segment status enumeration for batch processing lifecycle."""
    DRAFT = 'draft'
    RUNNING = 'running'
    READY = 'ready'
    FAILED = 'failed'
    DELETED = 'deleted'


@dataclass
class Segment:
    """Segment data model for batch segmentation architecture."""
    segment_id: str
    name: str
    description: Optional[str] = None
    sql_query: Optional[str] = None
    status: str = SegmentStatus.DRAFT.value
    created_date: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    updated_date: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    last_refresh_date: Optional[str] = None  # Track when segment was last refreshed
    member_count: int = 0
    athena_query_execution_id: Optional[str] = None
    metadata: Dict = field(default_factory=dict)

    def to_dynamodb_item(self) -> Dict[str, Any]:
        """Convert to DynamoDB item format."""
        item = {
            'segment_id': self.segment_id,  # Partition key
            'name': self.name,
            'status': self.status,
            'created_date': self.created_date,
            'created_date_partition': 'SEGMENTS',  # Constant for GSI partitioning
            'updated_date': self.updated_date,
            'member_count': self.member_count,
            'metadata': self.metadata or {}
        }

        # Add optional fields if they exist
        if self.description:
            item['description'] = self.description
        if self.sql_query:
            item['sql_query'] = self.sql_query
        if self.athena_query_execution_id:
            item['athena_query_execution_id'] = self.athena_query_execution_id
        if self.last_refresh_date:
            item['last_refresh_date'] = self.last_refresh_date

        return item

    @classmethod
    def from_dynamodb_item(cls, item: Dict[str, Any]) -> 'Segment':
        """Create from DynamoDB item."""
        return cls(
            segment_id=item['segment_id'],
            name=item['name'],
            description=item.get('description'),
            sql_query=item.get('sql_query'),
            status=item.get('status', SegmentStatus.DRAFT.value),
            created_date=item.get('created_date', datetime.utcnow().isoformat()),
            updated_date=item.get('updated_date', datetime.utcnow().isoformat()),
            last_refresh_date=item.get('last_refresh_date'),
            member_count=item.get('member_count', 0),
            athena_query_execution_id=item.get('athena_query_execution_id'),
            metadata=item.get('metadata', {})
        )


class CustomerSegmentationSkill(BaseSkill):
    """
    Specialized skill for batch customer segmentation using AWS analytics services.
    
    Provides comprehensive segmentation capabilities using:
    - S3 for customer data storage
    - Athena + Glue for SQL-based segmentation queries
    - DynamoDB for segment metadata and status tracking
    - Batch processing workflow with status lifecycle
    """
    
    def __init__(self):
        super().__init__(
            skill_name="CustomerSegmentationSkill",
            description="Batch customer segmentation with AWS analytics services (S3, Athena, Glue, DynamoDB)"
        )
        
        # Get table name from registry - only segments table needed for metadata
        self.segments_table_name = self.get_table_name('segment')
        
        # Configuration from environment variables (segmentation infrastructure)
        self.customer_data_bucket = os.getenv('CUSTOMER_DATA_BUCKET_NAME', f'email-marketing-customer-data-{self.environment}')
        self.athena_results_bucket = os.getenv('ATHENA_RESULTS_BUCKET_NAME', f'email-marketing-athena-results-{self.environment}')
        self.athena_database = os.getenv('GLUE_DATABASE_NAME', f'customer_analytics_{self.environment}')
        self.athena_workgroup = os.getenv('ATHENA_WORKGROUP_NAME', f'customer-segmentation-{self.environment}')
        self.athena_output_location = f"s3://{self.athena_results_bucket}/query-results/"
        
        # Fully qualified table name for queries (handles database names with hyphens)
        self.customers_table_qualified = f'"{self.athena_database}".customers'
        
        # Initialize AWS clients immediately (synchronous) - like EmailTemplateSkill and CampaignManagementSkill
        try:
            dynamodb_client = self.get_aws_client('dynamodb')
            self.logger.info("DynamoDB client initialized successfully in __init__")
            
            # Create DynamoDB resource from client
            self.dynamodb = boto3.resource('dynamodb', region_name=self.aws_region)
            
            # Initialize segments table
            self.segments_table = self.dynamodb.Table(self.segments_table_name)
            self.logger.info(f"Segments table initialized: {self.segments_table_name}")

            # Membership store is the source of truth for the recipient
            # list (step 13.2). Powers the customer panel's "in segments:
            # …" via the GSI flip, the agent picker, and the campaign
            # executor's BatchGetItem at send time.
            try:
                self.membership_store = SegmentMembershipStore(
                    region_name=self.aws_region,
                    dynamodb_resource=self.dynamodb,
                )
                self.logger.info("Segment membership store initialized")
            except Exception as e:
                self.logger.warning(
                    f"Failed to initialize SegmentMembershipStore (continuing without): {e}"
                )
                self.membership_store = None

            # EDA cache sidecar (step 11). Best-effort: if init fails the
            # skill stays usable, just without the delete-on-segment-delete
            # cleanup hook. The cache write path lives in the orchestrator
            # tool, not here.
            try:
                self.eda_cache_store = SegmentEdaCacheStore(
                    region_name=self.aws_region,
                    dynamodb_resource=self.dynamodb,
                )
                self.logger.info("Segment EDA cache store initialized")
            except Exception as e:
                self.logger.warning(
                    f"Failed to initialize SegmentEdaCacheStore (continuing without): {e}"
                )
                self.eda_cache_store = None
        except Exception as e:
            self.logger.error(f"Failed to initialize DynamoDB client in __init__: {e}")
            self.dynamodb = None
            self.segments_table = None
            self.membership_store = None
            self.eda_cache_store = None
        
        # Initialize Athena client
        try:
            self.athena_client = self.get_aws_client('athena')
            self.logger.info("Athena client initialized successfully in __init__")
        except Exception as e:
            self.logger.error(f"Failed to initialize Athena client in __init__: {e}")
            self.athena_client = None
        
        # Initialize Glue client for schema discovery
        try:
            self.glue_client = self.get_aws_client('glue')
            self.logger.info("Glue client initialized successfully in __init__")
        except Exception as e:
            self.logger.error(f"Failed to initialize Glue client in __init__: {e}")
            self.glue_client = None
        
        # Track initialization status for debugging
        self._initialized = False
        
        self.logger.info(f"CustomerSegmentationSkill initialized with:")
        self.logger.info(f"  - Segments table: {self.segments_table_name}")
        self.logger.info(f"  - Customer data bucket: {self.customer_data_bucket}")
        self.logger.info(f"  - Athena results bucket: {self.athena_results_bucket}")
        self.logger.info(f"  - Athena database: {self.athena_database}")
        self.logger.info(f"  - Athena workgroup: {self.athena_workgroup}")
        self.logger.info(f"  - Athena output location: {self.athena_output_location}")
    
    async def initialize_skill(self) -> None:
        """Initialize skill-specific resources and configurations."""
        try:
            self.logger.info("🚀 Starting CustomerSegmentationSkill initialization...")
            
            # Log environment variables for debugging
            env_vars_to_check = [
                'SEGMENT_TABLE_NAME', 'CUSTOMER_DATA_BUCKET_NAME', 'ATHENA_RESULTS_BUCKET_NAME',
                'GLUE_DATABASE_NAME', 'ATHENA_WORKGROUP_NAME', 'AWS_REGION', 'ENVIRONMENT'
            ]
            self.logger.info("📋 Environment variables check:")
            for var in env_vars_to_check:
                value = os.getenv(var, 'NOT SET')
                self.logger.info(f"  {var} = {value}")
            
            # Ensure DynamoDB resources are available (try again if they failed in __init__)
            if self.segments_table is None:
                self.logger.info("🔄 Retrying DynamoDB initialization...")
                try:
                    dynamodb_client = self.get_aws_client('dynamodb')
                    self.logger.info("✅ DynamoDB client initialized successfully")
                    
                    # Create DynamoDB resource from client
                    self.dynamodb = boto3.resource('dynamodb', region_name=self.aws_region)
                    self.logger.info(f"✅ DynamoDB resource created for region: {self.aws_region}")
                    
                    # Initialize segments table
                    self.segments_table = self.dynamodb.Table(self.segments_table_name)
                    self.logger.info(f"✅ Connected to segments table: {self.segments_table_name}")
                except Exception as e:
                    self.logger.error(f"❌ Failed to initialize DynamoDB resources: {e}")
                    import traceback
                    self.logger.error(f"❌ DynamoDB initialization traceback: {traceback.format_exc()}")
                    self.segments_table = None
                    # Don't raise the exception - let the skill work in degraded mode
                    self.logger.warning("⚠️ CustomerSegmentationSkill will operate in degraded mode without DynamoDB")
            else:
                self.logger.info("✅ DynamoDB already initialized from __init__")
            
            # Ensure Athena client is available (try again if it failed in __init__)
            if self.athena_client is None:
                self.logger.info("🔄 Retrying Athena client initialization...")
                try:
                    self.athena_client = self.get_aws_client('athena')
                    self.logger.info("✅ Athena client initialized successfully")
                    
                    # Test Athena client
                    try:
                        workgroups = self.athena_client.list_work_groups(MaxResults=1)
                        self.logger.info(f"✅ Athena client test successful - found {len(workgroups.get('WorkGroups', []))} workgroups")
                    except Exception as test_error:
                        self.logger.error(f"❌ Athena client test failed: {test_error}")
                        
                except Exception as e:
                    self.logger.error(f"❌ Failed to initialize Athena client: {e}")
                    import traceback
                    self.logger.error(f"❌ Athena initialization traceback: {traceback.format_exc()}")
                    self.athena_client = None
                    self.logger.warning("⚠️ CustomerSegmentationSkill will operate without real Athena queries")
            else:
                self.logger.info("✅ Athena client already initialized from __init__")
            
            # Ensure Glue client is available (try again if it failed in __init__)
            if self.glue_client is None:
                self.logger.info("🔄 Retrying Glue client initialization...")
                try:
                    self.glue_client = self.get_aws_client('glue')
                    self.logger.info("✅ Glue client initialized successfully")
                    
                    # Test Glue client
                    try:
                        databases = self.glue_client.get_databases(MaxResults=1)
                        self.logger.info(f"✅ Glue client test successful - found {len(databases.get('DatabaseList', []))} databases")
                    except Exception as test_error:
                        self.logger.error(f"❌ Glue client test failed: {test_error}")
                        
                except Exception as e:
                    self.logger.error(f"❌ Failed to initialize Glue client: {e}")
                    import traceback
                    self.logger.error(f"❌ Glue initialization traceback: {traceback.format_exc()}")
                    self.glue_client = None
                    self.logger.warning("⚠️ CustomerSegmentationSkill will operate without Glue schema discovery")
            else:
                self.logger.info("✅ Glue client already initialized from __init__")
            
            # Test table access if available
            if self.segments_table:
                self.logger.info("🔍 Testing DynamoDB table access...")
                try:
                    # Test table access by loading table metadata
                    self.segments_table.load()
                    
                    # Verify table is active
                    table_status = self.segments_table.table_status
                    if table_status != 'ACTIVE':
                        self.logger.warning(f"⚠️ Segments table status is {table_status}, not ACTIVE")
                    else:
                        self.logger.info(f"✅ Segments table is ACTIVE")
                        
                    # Test a simple operation
                    try:
                        # Try to scan with limit 1 to test permissions
                        response = self.segments_table.scan(Limit=1)
                        self.logger.info(f"✅ Table scan test successful - found {response.get('Count', 0)} items")
                    except Exception as scan_error:
                        self.logger.error(f"❌ Table scan test failed: {scan_error}")
                        
                except Exception as e:
                    self.logger.error(f"❌ Failed to test table access: {e}")
                    import traceback
                    self.logger.error(f"❌ Table access test traceback: {traceback.format_exc()}")
                    self.segments_table = None
            else:
                self.logger.warning("⚠️ No segments table available for testing")
            
            # Log final initialization status
            initialization_status = {
                'segments_table': self.segments_table is not None,
                'athena_client': self.athena_client is not None,
                'glue_client': self.glue_client is not None,
                'segments_table_name': self.segments_table_name,
                'customer_data_bucket': self.customer_data_bucket,
                'athena_results_bucket': self.athena_results_bucket,
                'athena_database': self.athena_database,
                'athena_workgroup': self.athena_workgroup
            }
            
            self.logger.info(f"🎯 CustomerSegmentationSkill initialization complete:")
            for key, value in initialization_status.items():
                status_icon = "✅" if value else "❌"
                self.logger.info(f"  {status_icon} {key}: {value}")
            
            # Mark as initialized
            self._initialized = True
            
        except Exception as e:
            self.logger.error(f"❌ Failed to initialize CustomerSegmentationSkill: {e}")
            import traceback
            self.logger.error(f"❌ Full initialization traceback: {traceback.format_exc()}")
            # Don't raise - allow skill to be created but mark as degraded
            self.segments_table = None
            self.athena_client = None
            self.glue_client = None
            self._initialized = False
    
    def get_tool_list(self) -> List[str]:
        """Get list of available tools for this skill."""
        tools = [
            'diagnose_system',
            'get_customer_schema',
            # Customer CRUD operations (Iceberg)
            'find_customers',
            'create_customer',
            'update_customer',
            'delete_customer',
            # Segment operations (batch processing)
            'create_segment',
            'preview_segment',
            'list_segments',
            'find_segment_by_name',
            'get_segment_details',
            'run_segment_query',
            'refresh_segment',  # NEW: Refresh segment to capture new customers
            'get_segment_status',
            'update_segment',
            'delete_segment',
            'find_segments_for_customer',
            'segment_membership_overlap',
        ]
        # KB-gated: search_segments only registers when a KB is wired
        # in via env var KNOWLEDGE_BASE_ID (set by AgentCoreConstruct
        # when `enableKnowledgeBase=true`).
        if kb_search.kb_enabled():
            tools.append('search_segments')
        return tools
    
    # ==================== DIAGNOSTIC TOOLS ====================
    
    async def diagnose_system(self) -> dict:
        """
        Diagnose customer segmentation system connectivity and configuration.
        
        Returns:
            Comprehensive system diagnostic information
        """
        start_time = datetime.now()
        
        try:
            self.logger.info("🔍 Running customer segmentation system diagnostics...")
            
            diagnostics = {
                'skill_info': {
                    'skill_name': self.skill_name,
                    'initialized': getattr(self, '_initialized', False),
                    'aws_region': self.aws_region,
                    'environment': self.environment
                },
                'environment_variables': {},
                'aws_clients': {},
                'table_access': {},
                'infrastructure': {},
                'permissions_test': {}
            }
            
            # Check environment variables
            env_vars_to_check = [
                'SEGMENT_TABLE_NAME', 'CUSTOMER_DATA_BUCKET_NAME', 'ATHENA_RESULTS_BUCKET_NAME',
                'GLUE_DATABASE_NAME', 'ATHENA_WORKGROUP_NAME', 'AWS_REGION', 'ENVIRONMENT'
            ]
            
            for var in env_vars_to_check:
                value = os.getenv(var, 'NOT SET')
                diagnostics['environment_variables'][var] = {
                    'value': value,
                    'status': 'OK' if value != 'NOT SET' else 'MISSING'
                }
            
            # Check AWS clients
            clients_to_check = ['dynamodb', 'athena', 'glue']
            for client_name in clients_to_check:
                try:
                    client = getattr(self, f'{client_name}_client', None)
                    if client:
                        diagnostics['aws_clients'][client_name] = {
                            'status': 'INITIALIZED',
                            'client_type': str(type(client))
                        }
                        
                        # Test client connectivity
                        if client_name == 'dynamodb':
                            try:
                                response = client.list_tables(Limit=1)
                                diagnostics['aws_clients'][client_name]['connectivity_test'] = 'PASS'
                                diagnostics['aws_clients'][client_name]['tables_found'] = len(response.get('TableNames', []))
                            except Exception as e:
                                diagnostics['aws_clients'][client_name]['connectivity_test'] = f'FAIL: {str(e)}'
                        
                        elif client_name == 'athena':
                            try:
                                response = client.list_work_groups(MaxResults=1)
                                diagnostics['aws_clients'][client_name]['connectivity_test'] = 'PASS'
                                diagnostics['aws_clients'][client_name]['workgroups_found'] = len(response.get('WorkGroups', []))
                            except Exception as e:
                                diagnostics['aws_clients'][client_name]['connectivity_test'] = f'FAIL: {str(e)}'
                        
                        elif client_name == 'glue':
                            try:
                                response = client.get_databases(MaxResults=1)
                                diagnostics['aws_clients'][client_name]['connectivity_test'] = 'PASS'
                                diagnostics['aws_clients'][client_name]['databases_found'] = len(response.get('DatabaseList', []))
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
            
            # Check table access
            if self.segments_table:
                try:
                    self.segments_table.load()
                    diagnostics['table_access']['segments_table'] = {
                        'status': 'ACCESSIBLE',
                        'table_name': self.segments_table_name,
                        'table_status': self.segments_table.table_status,
                        'item_count': self.segments_table.item_count
                    }
                    
                    # Test scan operation
                    try:
                        response = self.segments_table.scan(Limit=1)
                        diagnostics['table_access']['segments_table']['scan_test'] = 'PASS'
                        diagnostics['table_access']['segments_table']['items_scanned'] = response.get('Count', 0)
                    except Exception as scan_error:
                        diagnostics['table_access']['segments_table']['scan_test'] = f'FAIL: {str(scan_error)}'
                        
                except Exception as e:
                    diagnostics['table_access']['segments_table'] = {
                        'status': 'ERROR',
                        'table_name': self.segments_table_name,
                        'error': str(e)
                    }
            else:
                diagnostics['table_access']['segments_table'] = {
                    'status': 'NOT_AVAILABLE',
                    'table_name': self.segments_table_name
                }
            
            # Check infrastructure configuration
            diagnostics['infrastructure'] = {
                'customer_data_bucket': self.customer_data_bucket,
                'athena_results_bucket': self.athena_results_bucket,
                'athena_database': self.athena_database,
                'athena_workgroup': self.athena_workgroup,
                'athena_output_location': self.athena_output_location
            }
            
            # Overall system health
            issues = []
            if not getattr(self, '_initialized', False):
                issues.append("Skill not properly initialized")
            if not self.segments_table:
                issues.append("Segments table not accessible")
            if not self.athena_client:
                issues.append("Athena client not available")
            if not self.glue_client:
                issues.append("Glue client not available")
            
            system_health = 'HEALTHY' if not issues else 'DEGRADED' if len(issues) < 3 else 'CRITICAL'
            
            execution_time = int((datetime.now() - start_time).total_seconds() * 1000)
            
            return self.create_response(
                success=True,
                data={
                    'system_health': system_health,
                    'issues_found': issues,
                    'diagnostics': diagnostics
                },
                message=f"System diagnostics complete. Health: {system_health}. Issues: {len(issues)}",
                tool_name='diagnose_system',
                execution_time_ms=execution_time,
                confidence_score=1.0,
                next_actions=[
                    "Review diagnostic details",
                    "Check AWS permissions",
                    "Verify environment variables",
                    "Test individual components"
                ],
                ui_components={
                    'diagnostics_summary': {
                        'system_health': system_health,
                        'issues': issues,
                        'clients_status': {k: v.get('status', 'UNKNOWN') for k, v in diagnostics['aws_clients'].items()},
                        'table_status': diagnostics['table_access'].get('segments_table', {}).get('status', 'UNKNOWN')
                    }
                }
            )
            
        except Exception as e:
            return self.handle_error(e, 'diagnose_system', "run system diagnostics")

    # ==================== SCHEMA DISCOVERY TOOLS ====================
    
    @tool
    async def get_customer_schema(self) -> dict:
        """
        Get customer table schema from Glue catalog for accurate SQL generation.
        
        Returns:
            Table schema with column names, types, and descriptions
        """
        start_time = datetime.now()
        
        try:
            self.logger.info("Getting customer table schema from Glue catalog")
            
            if not hasattr(self, 'glue_client') or not self.glue_client:
                # Fallback to hardcoded schema if Glue client not available
                self.logger.warning("Glue client not available, using hardcoded schema")
                schema_info = [
                    {'column_name': 'customer_id', 'data_type': 'string', 'description': 'Unique customer identifier'},
                    {'column_name': 'email', 'data_type': 'string', 'description': 'Customer email address'},
                    {'column_name': 'first_name', 'data_type': 'string', 'description': 'Customer first name'},
                    {'column_name': 'last_name', 'data_type': 'string', 'description': 'Customer last name'},
                    {'column_name': 'gender', 'data_type': 'string', 'description': 'Customer gender (M, F, Other)'},
                    {'column_name': 'city', 'data_type': 'string', 'description': 'Customer location/city'},
                    {'column_name': 'age', 'data_type': 'int', 'description': 'Customer age in years'},
                    {'column_name': 'plan', 'data_type': 'string', 'description': 'Subscription plan (Free, Basic, Premium, Enterprise)'},
                    {'column_name': 'last_active_date', 'data_type': 'date', 'description': 'Date of last customer activity (YYYY-MM-DD)'},
                    {'column_name': 'total_spent', 'data_type': 'decimal(10,2)', 'description': 'Total amount spent by customer in dollars'},
                    {'column_name': 'registration_date', 'data_type': 'date', 'description': 'Account creation date (YYYY-MM-DD)'}
                ]
                
                execution_time = int((datetime.now() - start_time).total_seconds() * 1000)
                
                return self.create_response(
                    success=True,
                    data={
                        'table_name': 'customers',
                        'database': self.athena_database,
                        'columns': schema_info,
                        'total_columns': len(schema_info),
                        'source': 'hardcoded_fallback'
                    },
                    message=f"Retrieved schema for customers table with {len(schema_info)} columns (using fallback schema)",
                    tool_name='get_customer_schema',
                    execution_time_ms=execution_time,
                    confidence_score=0.8,
                    ui_components={
                        'schema_table': {
                            'columns': ['Column', 'Type', 'Description'],
                            'data': schema_info
                        }
                    }
                )
            
            # Query Glue catalog for table schema
            try:
                response = self.glue_client.get_table(
                    DatabaseName=self.athena_database,
                    Name='customers'
                )
                
                table = response['Table']
                columns = table['StorageDescriptor']['Columns']
                
                # Parse schema results
                schema_info = []
                for column in columns:
                    schema_info.append({
                        'column_name': column['Name'],
                        'data_type': column['Type'],
                        'description': column.get('Comment', self._get_column_description(column['Name']))
                    })
                
                execution_time = int((datetime.now() - start_time).total_seconds() * 1000)
                
                return self.create_response(
                    success=True,
                    data={
                        'table_name': 'customers',
                        'database': self.athena_database,
                        'columns': schema_info,
                        'total_columns': len(schema_info),
                        'source': 'glue_catalog'
                    },
                    message=f"Retrieved schema for customers table with {len(schema_info)} columns from Glue catalog",
                    tool_name='get_customer_schema',
                    execution_time_ms=execution_time,
                    confidence_score=1.0,
                    ui_components={
                        'schema_table': {
                            'columns': ['Column', 'Type', 'Description'],
                            'data': schema_info
                        }
                    }
                )
                
            except Exception as e:
                self.logger.error(f"Failed to query Glue catalog: {e}")
                return self.create_response(
                    success=False,
                    data={'error': str(e)},
                    message=f"Failed to retrieve table schema from Glue catalog: {str(e)}",
                    tool_name='get_customer_schema'
                )
                
        except Exception as e:
            return self.handle_error(e, 'get_customer_schema', "retrieve customer table schema")
    
    def _get_column_description(self, column_name: str) -> str:
        """Get human-readable description for column names."""
        descriptions = {
            'customer_id': 'Unique customer identifier',
            'email': 'Customer email address',
            'first_name': 'Customer first name',
            'last_name': 'Customer last name',
            'gender': 'Customer gender (M, F, Other)',
            'city': 'Customer location/city',
            'age': 'Customer age in years',
            'plan': 'Subscription plan (Free, Basic, Premium, Enterprise)',
            'last_active_date': 'Date of last customer activity (YYYY-MM-DD)',
            'total_spent': 'Total amount spent by customer in dollars',
            'registration_date': 'Account creation date (YYYY-MM-DD)'
        }
        return descriptions.get(column_name, f'Customer {column_name}')

    # ==================== CUSTOMER CRUD OPERATIONS (ICEBERG) ====================
    
    @tool
    async def find_customers(
        self,
        email: Optional[str] = None,
        first_name: Optional[str] = None,
        last_name: Optional[str] = None,
        plan: Optional[str] = None,
        city: Optional[str] = None,
        age: Optional[int] = None,
        age_min: Optional[int] = None,
        age_max: Optional[int] = None,
        total_spent_min: Optional[float] = None,
        total_spent_max: Optional[float] = None,
        sort_by: Optional[str] = None,
        sort_order: str = 'desc',
        limit: int = 100
    ) -> dict:
        """
        Find customers by email, name, plan, or city using Athena queries.

        All filters are optional. With no filters, returns the first
        ``limit`` customers from the table — useful for "show top 10
        youngest" style browses where the agent only wants a sort + limit.

        Args:
            email: Customer email address (exact match)
            first_name: Customer first name (exact match)
            last_name: Customer last name (exact match)
            plan: Subscription plan (Free, Basic, Premium, Enterprise)
            city: Customer city/location
            sort_by: Column to sort by. One of: age, total_spent,
                last_active_date, registration_date, updated_at,
                first_name, last_name, email, city. None means no
                explicit sort (Athena returns rows in whatever order
                it picks).
            sort_order: 'asc' or 'desc' (default: 'desc'). Ignored
                when sort_by is None.
            limit: Maximum number of results (default: 100)

        Returns:
            List of matching customers with all attributes (already
            sorted by ``sort_by`` when provided).
        """
        start_time = datetime.now()

        try:
            # Don't log filter values — email/first_name/last_name/city are
            # user-provided PII. Log only which filters were applied + the
            # non-PII sort/limit knobs.
            applied_filters = sorted(
                k for k, v in {
                    'email': email, 'first_name': first_name,
                    'last_name': last_name, 'plan': plan, 'city': city,
                    'age': age, 'age_min': age_min, 'age_max': age_max,
                    'total_spent_min': total_spent_min,
                    'total_spent_max': total_spent_max,
                }.items() if v is not None
            )
            self.logger.info(
                "Finding customers: filters=%s sort_by=%s sort_order=%s limit=%s",
                applied_filters, sort_by, sort_order, limit,
            )

            # Build WHERE clause from provided filters (all optional).
            # Bind values via Athena ExecutionParameters (?) — never
            # interpolate user input into the SQL string.
            where_conditions: List[str] = []
            params: List[str] = []
            if email:
                where_conditions.append("email = ?")
                params.append(email)
            if first_name:
                where_conditions.append("first_name = ?")
                params.append(first_name)
            if last_name:
                where_conditions.append("last_name = ?")
                params.append(last_name)
            if plan:
                where_conditions.append("plan = ?")
                params.append(plan)
            if city:
                where_conditions.append("city = ?")
                params.append(city)
            if age is not None:
                where_conditions.append("age = CAST(? AS INTEGER)")
                params.append(str(int(age)))
            if age_min is not None:
                where_conditions.append("age >= CAST(? AS INTEGER)")
                params.append(str(int(age_min)))
            if age_max is not None:
                where_conditions.append("age <= CAST(? AS INTEGER)")
                params.append(str(int(age_max)))
            if total_spent_min is not None:
                where_conditions.append("total_spent >= CAST(? AS DOUBLE)")
                params.append(str(float(total_spent_min)))
            if total_spent_max is not None:
                where_conditions.append("total_spent <= CAST(? AS DOUBLE)")
                params.append(str(float(total_spent_max)))

            where_clause = (
                f"WHERE {' AND '.join(where_conditions)}"
                if where_conditions else ""
            )

            # Validate sort inputs against an allow-list to keep this
            # safe to interpolate into SQL. Anything else is dropped.
            allowed_sort_columns = {
                'age', 'total_spent', 'last_active_date',
                'registration_date', 'updated_at', 'first_name',
                'last_name', 'email', 'city',
            }
            order_clause = ""
            applied_sort_by: Optional[str] = None
            applied_sort_order: Optional[str] = None
            if sort_by and sort_by in allowed_sort_columns:
                direction = 'ASC' if (sort_order or '').lower() == 'asc' else 'DESC'
                order_clause = f"ORDER BY {sort_by} {direction}"
                applied_sort_by = sort_by
                applied_sort_order = direction.lower()
            elif sort_by:
                self.logger.warning(
                    f"Ignoring unsupported sort_by={sort_by!r} (not in allow-list)"
                )

            safe_limit = max(1, min(int(limit or 100), 1000))

            find_query = f"""
SELECT
    customer_id, email, first_name, last_name, gender, city, age, plan,
    last_active_date, total_spent, registration_date, updated_at
FROM {self.customers_table_qualified}
{where_clause}
{order_clause}
LIMIT {safe_limit}
"""

            self.logger.info("Executing find_customers query")

            # Execute query
            results = await self._execute_athena_query(find_query, params=params)

            # Format results.
            # Athena returns every column as a string; FE typeof checks
            # render `0.00` if `total_spent` arrives as `'1234.56'`. Cast
            # numeric columns at the boundary so the agent ships the
            # same shape as the REST resolver (lambda/resolvers/customers_resolver.py).
            customers = []
            columns = ['customer_id', 'email', 'first_name', 'last_name', 'gender', 'city', 'age', 'plan',
                      'last_active_date', 'total_spent', 'registration_date', 'updated_at']
            int_cols = {'age'}
            float_cols = {'total_spent'}

            def _coerce(col: str, val: Any) -> Any:
                if val is None or val == '':
                    return None if col in int_cols or col in float_cols else val
                if col in int_cols:
                    try:
                        return int(val)
                    except (TypeError, ValueError):
                        return None
                if col in float_cols:
                    try:
                        return float(val)
                    except (TypeError, ValueError):
                        return None
                return val

            for row in results:
                if len(row) == len(columns):
                    customer = {col: _coerce(col, val) for col, val in zip(columns, row)}
                    customers.append(customer)

            execution_time = int((datetime.now() - start_time).total_seconds() * 1000)

            # When the search resolves to exactly one customer, focus
            # that profile on the dashboard. The customer_results state
            # takeover already handles the list view; this lifts the
            # detail open so the user doesn't have to click. Multi-row
            # results emit `listed` so the FE just switches the tab.
            if len(customers) == 1 and customers[0].get('customer_id'):
                customers_ui_field = customer_ui(
                    NavAction.RETRIEVED, customers[0]['customer_id']
                )
            else:
                customers_ui_field = customer_ui(NavAction.LISTED)

            return self.create_response(
                success=True,
                data={
                    'customers': customers,
                    'count': len(customers),
                    'search_criteria': {
                        'email': email,
                        'first_name': first_name,
                        'last_name': last_name,
                        'plan': plan,
                        'city': city,
                        'age': age,
                        'age_min': age_min,
                        'age_max': age_max,
                        'total_spent_min': total_spent_min,
                        'total_spent_max': total_spent_max,
                        'sort_by': applied_sort_by,
                        'sort_order': applied_sort_order,
                        'limit': safe_limit,
                    }
                },
                message=f"Found {len(customers)} customer(s) matching search criteria",
                tool_name='find_customers',
                execution_time_ms=execution_time,
                confidence_score=1.0,
                next_actions=[
                    "View customer details",
                    "Update customer information",
                    "Create segment with these customers",
                    "Refine search criteria"
                ],
                ui_components={
                    'customers_table': {
                        'columns': ['Email', 'Name', 'Plan', 'City', 'Total Spent'],
                        'data': customers
                    }
                },
                ui_field=customers_ui_field,
            )

        except Exception as e:
            return self.handle_error(e, 'find_customers', "search for customers")
    
    @tool
    async def create_customer(
        self,
        email: str,
        first_name: str,
        last_name: str,
        gender: str = 'Other',
        city: str = 'Unknown',
        age: int = 30,
        plan: str = 'Free',
        total_spent: float = 0.0
    ) -> dict:
        """
        Create a new customer in the Iceberg table using Athena INSERT.
        
        Changes are automatically synced to DynamoDB within 5-10 seconds.
        
        Args:
            email: Customer email address (required, must be unique)
            first_name: Customer first name (required)
            last_name: Customer last name (required)
            gender: Customer gender — pass 'M', 'F', or 'Other'. Long forms
                ('Male'/'Female') are accepted but normalized to short form.
            city: Customer city/location - default: Unknown
            age: Customer age in years - default: 30
            plan: Subscription plan (Free, Basic, Premium, Enterprise) - default: Free
            total_spent: Total amount spent - default: 0.0
            
        Returns:
            Created customer with generated customer_id
        """
        start_time = datetime.now()
        
        try:
            self.logger.info("Creating customer (email redacted)")
            
            # Validate required fields
            if not email or not email.strip():
                return self.create_response(
                    success=False,
                    data={'error': 'Email is required'},
                    message="Customer email cannot be empty",
                    tool_name='create_customer'
                )
            
            if not first_name or not first_name.strip():
                return self.create_response(
                    success=False,
                    data={'error': 'First name is required'},
                    message="Customer first name cannot be empty",
                    tool_name='create_customer'
                )
            
            if not last_name or not last_name.strip():
                return self.create_response(
                    success=False,
                    data={'error': 'Last name is required'},
                    message="Customer last name cannot be empty",
                    tool_name='create_customer'
                )
            
            gender = _normalize_gender(gender)

            # Generate unique customer_id
            customer_id = f"cust{uuid.uuid4().hex[:12]}"
            
            # Build INSERT query — bind values via Athena ExecutionParameters.
            # CAST(? AS INTEGER/DOUBLE) is required for non-string columns
            # because ExecutionParameters carries every value as a string.
            insert_query = f"""
INSERT INTO {self.customers_table_qualified}
(customer_id, email, first_name, last_name, gender, city, age, plan,
 last_active_date, total_spent, registration_date, updated_at)
VALUES (
    ?,
    ?,
    ?,
    ?,
    ?,
    ?,
    CAST(? AS INTEGER),
    ?,
    CURRENT_DATE,
    CAST(? AS DOUBLE),
    CURRENT_DATE,
    CURRENT_TIMESTAMP
)
"""
            insert_params = [
                customer_id,
                email.strip(),
                first_name.strip(),
                last_name.strip(),
                gender,
                city,
                str(int(age)),
                plan,
                str(float(total_spent)),
            ]

            self.logger.info("Executing INSERT query for customer_id=%s", customer_id)

            # Execute INSERT using Athena
            if not hasattr(self, 'athena_client') or not self.athena_client:
                raise Exception("Athena client not available")

            response = self.athena_client.start_query_execution(
                QueryString=insert_query,
                QueryExecutionContext={
                    'Database': self.athena_database
                },
                ResultConfiguration={
                    'OutputLocation': self.athena_output_location
                },
                WorkGroup=self.athena_workgroup,
                ExecutionParameters=insert_params,
            )
            
            query_execution_id = response['QueryExecutionId']
            
            # Wait for INSERT to complete
            max_wait_time = 30
            wait_interval = 2
            elapsed_time = 0
            
            while elapsed_time < max_wait_time:
                status_response = self.athena_client.get_query_execution(
                    QueryExecutionId=query_execution_id
                )
                
                status = status_response['QueryExecution']['Status']['State']
                
                if status == 'SUCCEEDED':
                    execution_time = int((datetime.now() - start_time).total_seconds() * 1000)
                    
                    return self.create_response(
                        success=True,
                        data={
                            'customer_id': customer_id,
                            'email': email.strip(),
                            'first_name': first_name.strip(),
                            'last_name': last_name.strip(),
                            'gender': gender,
                            'city': city,
                            'age': age,
                            'plan': plan,
                            'total_spent': total_spent,
                            'query_execution_id': query_execution_id
                        },
                        message=f"Customer '{first_name} {last_name}' created successfully with ID {customer_id}. Changes will sync to DynamoDB within 5-10 seconds.",
                        tool_name='create_customer',
                        execution_time_ms=execution_time,
                        confidence_score=1.0,
                        next_actions=[
                            "View customer details",
                            "Update customer information",
                            "Create segment including this customer",
                            "Add more customers"
                        ]
                    )
                    
                elif status in ['FAILED', 'CANCELLED']:
                    error_reason = status_response['QueryExecution']['Status'].get('StateChangeReason', 'Unknown error')
                    
                    # Check for duplicate email
                    if 'duplicate' in error_reason.lower() or 'unique' in error_reason.lower():
                        error_reason = f"Customer with email '{email}' already exists"
                    
                    return self.create_response(
                        success=False,
                        data={'error': error_reason},
                        message=f"Failed to create customer: {error_reason}",
                        tool_name='create_customer'
                    )
                
                await asyncio.sleep(wait_interval)
                elapsed_time += wait_interval
            
            return self.create_response(
                success=False,
                data={'error': 'Query timeout'},
                message=f"Customer creation timed out after {max_wait_time} seconds",
                tool_name='create_customer'
            )
            
        except Exception as e:
            return self.handle_error(e, 'create_customer', f"create customer '{email}'")
    
    @tool
    async def update_customer(
        self,
        email: Optional[str] = None,
        updates: Optional[dict] = None,
        customer_id: Optional[str] = None,
    ) -> dict:
        """
        Update customer information by customer_id (preferred) or email.
        Updates may include `email` itself; the change is checked for
        uniqueness against the rest of the table before applying.

        Changes sync to DynamoDB within 5-10 seconds.

        Args:
            customer_id: Customer ID to look up (preferred, lets you change the email).
            email: Customer email to look up if customer_id is not provided.
            updates: Dictionary of fields to update (email, first_name, last_name,
                gender, city, age, plan, total_spent, last_active_date).

        Returns:
            Update result with the values that were applied.
        """
        start_time = datetime.now()
        updates = updates or {}
        lookup_label = customer_id or email or '?'

        try:
            self.logger.info("Updating customer (identifier redacted)")

            # Need at least one identifier
            if not (customer_id and customer_id.strip()) and not (email and email.strip()):
                return self.create_response(
                    success=False,
                    data={'error': 'customer_id or email required'},
                    message="Provide customer_id (preferred) or email to identify the customer to update",
                    tool_name='update_customer'
                )

            # Validate updates
            allowed_fields = ['email', 'first_name', 'last_name', 'gender', 'city', 'age', 'plan', 'total_spent', 'last_active_date']
            invalid_fields = [field for field in updates.keys() if field not in allowed_fields]

            if invalid_fields:
                return self.create_response(
                    success=False,
                    data={'error': 'Invalid update fields', 'invalid_fields': invalid_fields},
                    message=f"Invalid fields: {', '.join(invalid_fields)}. Allowed: {', '.join(allowed_fields)}",
                    tool_name='update_customer'
                )

            if not updates:
                return self.create_response(
                    success=False,
                    data={'error': 'No updates provided'},
                    message="Please provide at least one field to update",
                    tool_name='update_customer'
                )

            if 'gender' in updates:
                updates['gender'] = _normalize_gender(updates['gender'])

            # If the caller wants to change the email, pre-check uniqueness.
            # Iceberg has no unique constraints, so this is best-effort and
            # has a TOCTOU window — fine for demo scale, would need a
            # transactional check for prod.
            new_email = (updates.get('email') or '').strip() if isinstance(updates.get('email'), str) else None
            if new_email:
                dup_params: List[str] = [new_email]
                if customer_id and customer_id.strip():
                    exclude_clause = "customer_id != ?"
                    dup_params.append(customer_id.strip())
                elif email:
                    exclude_clause = "email != ?"
                    dup_params.append(email.strip())
                else:
                    exclude_clause = "1=1"
                dup_query = (
                    f"SELECT customer_id FROM {self.customers_table_qualified} "
                    f"WHERE email = ? AND {exclude_clause} LIMIT 1"
                )
                dup_rows = await self._execute_athena_query(dup_query, params=dup_params)
                if dup_rows:
                    return self.create_response(
                        success=False,
                        data={'error': 'Email already in use', 'email': new_email},
                        message=f"Cannot update email to '{new_email}' — another customer already uses it.",
                        tool_name='update_customer'
                    )

            # Allow-list of update fields and how to bind each value type.
            # Everything else is rejected by the allowed_fields check above —
            # so the column name is safe to interpolate; values bind via ?.
            int_fields = {'age'}
            float_fields = {'total_spent'}

            # Build SET clause with parameter placeholders
            set_clauses: List[str] = []
            update_params: List[str] = []
            for field, value in updates.items():
                if field in int_fields:
                    set_clauses.append(f"{field} = CAST(? AS INTEGER)")
                    update_params.append(str(int(value)))
                elif field in float_fields:
                    set_clauses.append(f"{field} = CAST(? AS DOUBLE)")
                    update_params.append(str(float(value)))
                else:
                    set_clauses.append(f"{field} = ?")
                    update_params.append(str(value))

            # Always update updated_at timestamp
            set_clauses.append("updated_at = CURRENT_TIMESTAMP")

            set_clause = ", ".join(set_clauses)

            # Prefer customer_id when provided — survives email changes and
            # avoids the WHERE-clause race when email itself is being mutated.
            if customer_id and customer_id.strip():
                where_clause = "customer_id = ?"
                update_params.append(customer_id.strip())
            else:
                where_clause = "email = ?"
                update_params.append(email.strip())

            # Build UPDATE query
            update_query = f"""
UPDATE {self.customers_table_qualified}
SET {set_clause}
WHERE {where_clause}
"""

            self.logger.info("Executing UPDATE query for customer (identifier redacted)")

            # Execute UPDATE using Athena
            if not hasattr(self, 'athena_client') or not self.athena_client:
                raise Exception("Athena client not available")

            response = self.athena_client.start_query_execution(
                QueryString=update_query,
                QueryExecutionContext={
                    'Database': self.athena_database
                },
                ResultConfiguration={
                    'OutputLocation': self.athena_output_location
                },
                WorkGroup=self.athena_workgroup,
                ExecutionParameters=update_params,
            )
            
            query_execution_id = response['QueryExecutionId']
            
            # Wait for UPDATE to complete
            max_wait_time = 30
            wait_interval = 2
            elapsed_time = 0
            
            while elapsed_time < max_wait_time:
                status_response = self.athena_client.get_query_execution(
                    QueryExecutionId=query_execution_id
                )
                
                status = status_response['QueryExecution']['Status']['State']
                
                if status == 'SUCCEEDED':
                    # Get rows affected (if available)
                    statistics = status_response['QueryExecution']['Statistics']
                    data_scanned = statistics.get('DataScannedInBytes', 0)

                    execution_time = int((datetime.now() - start_time).total_seconds() * 1000)

                    return self.create_response(
                        success=True,
                        data={
                            'customer_id': customer_id.strip() if customer_id else None,
                            'email': (new_email or (email.strip() if email else None)),
                            'updated_fields': list(updates.keys()),
                            'query_execution_id': query_execution_id,
                            'data_scanned_bytes': data_scanned
                        },
                        message=f"Customer '{lookup_label}' updated successfully. Modified: {', '.join(updates.keys())}. Changes will sync to DynamoDB within 5-10 seconds.",
                        tool_name='update_customer',
                        execution_time_ms=execution_time,
                        confidence_score=1.0,
                        next_actions=[
                            "View updated customer details",
                            "Make additional updates",
                            "Create segment with updated criteria"
                        ],
                        ui_field=customer_ui(
                            NavAction.UPDATED,
                            customer_id.strip() if customer_id else None,
                        ) if customer_id else customer_ui(NavAction.LISTED),
                    )
                    
                elif status in ['FAILED', 'CANCELLED']:
                    error_reason = status_response['QueryExecution']['Status'].get('StateChangeReason', 'Unknown error')
                    
                    return self.create_response(
                        success=False,
                        data={'error': error_reason},
                        message=f"Failed to update customer: {error_reason}",
                        tool_name='update_customer'
                    )
                
                await asyncio.sleep(wait_interval)
                elapsed_time += wait_interval
            
            return self.create_response(
                success=False,
                data={'error': 'Query timeout'},
                message=f"Customer update timed out after {max_wait_time} seconds",
                tool_name='update_customer'
            )
            
        except Exception as e:
            return self.handle_error(e, 'update_customer', f"update customer '{lookup_label}'")

    @tool
    async def delete_customer(
        self,
        email: str,
        confirm: bool = False
    ) -> dict:
        """
        Delete customer by email using Athena DELETE.
        
        Search by email (no customer_id needed!). Changes sync to DynamoDB within 5-10 seconds.
        
        IMPORTANT: This is a permanent deletion. Use confirm=True to proceed.
        
        Args:
            email: Customer email to search for (required)
            confirm: Must be True to confirm deletion (safety check)
            
        Returns:
            Deletion result
        """
        start_time = datetime.now()
        
        try:
            self.logger.info("Deleting customer (email redacted)")
            
            # Validate email
            if not email or not email.strip():
                return self.create_response(
                    success=False,
                    data={'error': 'Email is required'},
                    message="Customer email is required for deletion",
                    tool_name='delete_customer'
                )
            
            # Safety check - require confirmation
            if not confirm:
                return self.create_response(
                    success=False,
                    data={'error': 'Confirmation required', 'email': email},
                    message=f"⚠️ Deletion requires confirmation. Set confirm=True to permanently delete customer '{email}'",
                    tool_name='delete_customer',
                    next_actions=[
                        "Confirm deletion with confirm=True",
                        "Cancel deletion",
                        "View customer details first"
                    ]
                )
            
            # Resolve customer_id BEFORE the DELETE so we can drop the
            # customer's segment-membership rows. Best-effort — failure
            # to look it up shouldn't block the delete itself.
            customer_id_for_membership = None
            try:
                customer_id_for_membership = await self._lookup_customer_id_by_email(email.strip())
            except Exception as lookup_error:
                self.logger.warning(
                    f"customer_id lookup for membership cleanup failed (continuing): {lookup_error}"
                )

            # Build DELETE query — bind email via ExecutionParameters
            delete_query = f"""
DELETE FROM {self.customers_table_qualified}
WHERE email = ?
"""

            self.logger.info("Executing DELETE query for customer (email redacted)")

            # Execute DELETE using Athena
            if not hasattr(self, 'athena_client') or not self.athena_client:
                raise Exception("Athena client not available")

            response = self.athena_client.start_query_execution(
                QueryString=delete_query,
                QueryExecutionContext={
                    'Database': self.athena_database
                },
                ResultConfiguration={
                    'OutputLocation': self.athena_output_location
                },
                WorkGroup=self.athena_workgroup,
                ExecutionParameters=[email.strip()],
            )
            
            query_execution_id = response['QueryExecutionId']
            
            # Wait for DELETE to complete
            max_wait_time = 30
            wait_interval = 2
            elapsed_time = 0
            
            while elapsed_time < max_wait_time:
                status_response = self.athena_client.get_query_execution(
                    QueryExecutionId=query_execution_id
                )
                
                status = status_response['QueryExecution']['Status']['State']
                
                if status == 'SUCCEEDED':
                    # Drop this customer's membership rows so the segment
                    # picker / customer panel stop showing the deleted
                    # customer in segments. Best-effort.
                    if customer_id_for_membership and self.membership_store:
                        try:
                            self.membership_store.delete_membership_for_customer(
                                customer_id_for_membership,
                            )
                        except Exception as e:
                            self.logger.warning(
                                f"membership cleanup failed for deleted customer "
                                f"{customer_id_for_membership}: {e}"
                            )

                    execution_time = int((datetime.now() - start_time).total_seconds() * 1000)

                    return self.create_response(
                        success=True,
                        data={
                            'email': email.strip(),
                            'query_execution_id': query_execution_id
                        },
                        message=f"Customer '{email}' deleted successfully. Changes will sync to DynamoDB within 5-10 seconds.",
                        tool_name='delete_customer',
                        execution_time_ms=execution_time,
                        confidence_score=1.0,
                        next_actions=[
                            "Verify deletion",
                            "List remaining customers",
                            "Create new customer if needed"
                        ],
                        ui_field=customer_ui(NavAction.LISTED),
                    )
                    
                elif status in ['FAILED', 'CANCELLED']:
                    error_reason = status_response['QueryExecution']['Status'].get('StateChangeReason', 'Unknown error')
                    
                    return self.create_response(
                        success=False,
                        data={'error': error_reason},
                        message=f"Failed to delete customer: {error_reason}",
                        tool_name='delete_customer'
                    )
                
                await asyncio.sleep(wait_interval)
                elapsed_time += wait_interval
            
            return self.create_response(
                success=False,
                data={'error': 'Query timeout'},
                message=f"Customer deletion timed out after {max_wait_time} seconds",
                tool_name='delete_customer'
            )
            
        except Exception as e:
            return self.handle_error(e, 'delete_customer', f"delete customer '{email}'")

    # ==================== BATCH SEGMENTATION TOOLS ====================
    
    @tool
    async def create_segment(
        self,
        name: str,
        description: str,
        sql_query: str,
        auto_execute: bool = True,
        confirmed: bool = False
    ) -> dict:
        """Create a customer segment via a preview-then-commit handshake.

        Two-phase to avoid silently writing membership rows the user
        didn't actually want:

          Phase 1 (confirmed=False, default): validate SQL, run a single
          Athena query that returns up to 25 sample rows plus the total
          match count via COUNT(*) OVER (). Return
          confirmation_required=True with the preview payload — no DDB
          write yet. The orchestrator then renders confirm_segment_create.

          Phase 2 (confirmed=True): writes the DRAFT row, runs the full
          SELECT customer_id, populates membership, and flips to READY
          (when auto_execute=True). This is the existing creation flow.

        Args:
            name: Segment name (must be unique)
            description: Human-readable description of segment criteria
            sql_query: SQL query to define the segment (must return customer_id)
            auto_execute: If True (default) and confirmed=True, run the
                full query immediately and write membership.
            confirmed: User clicked Confirm in the preview dialog.

        Returns:
            confirmation_required=True payload (phase 1) OR the standard
            create_segment result with segment_id + status (phase 2).
        """
        start_time = datetime.now()

        try:
            self.logger.info(f"Creating segment: {name} (confirmed={confirmed})")

            if not self.segments_table:
                return self.create_response(
                    success=False,
                    data={'error': 'Segments table not available'},
                    message="Segment storage is not available. Please check DynamoDB configuration.",
                    tool_name='create_segment'
                )

            # Validate inputs (apply on both phases — the orchestrator
            # may pass the same name/sql back on confirm and a defensive
            # re-check is cheap).
            if not name or not name.strip():
                return self.create_response(
                    success=False,
                    data={'error': 'Segment name is required'},
                    message="Segment name cannot be empty",
                    tool_name='create_segment'
                )

            if not sql_query or not sql_query.strip():
                return self.create_response(
                    success=False,
                    data={'error': 'SQL query is required'},
                    message="SQL query cannot be empty",
                    tool_name='create_segment'
                )

            # Validate SQL query
            validation_result = await self._validate_sql_query(sql_query)
            if not validation_result['valid']:
                return self.create_response(
                    success=False,
                    data={'validation_errors': validation_result['errors']},
                    message=f"SQL query validation failed: {validation_result['message']}",
                    tool_name='create_segment',
                    next_actions=["Fix SQL syntax", "Ask for help with query"]
                )

            # ---- Phase 1: preview-then-confirm ----
            if not confirmed:
                try:
                    preview = await self._execute_segment_preview_with_count(
                        sql_query, limit=5
                    )
                except Exception as preview_err:
                    self.logger.error(f"Segment preview failed: {preview_err}")
                    return self.create_response(
                        success=False,
                        data={'error': str(preview_err)},
                        message=(
                            f"Failed to preview segment '{name}': "
                            f"{preview_err}. Check the SQL query and try again."
                        ),
                        tool_name='create_segment',
                        next_actions=["Fix SQL syntax", "Try a simpler query"],
                    )

                return self.create_response(
                    success=True,
                    data={
                        'confirmation_required': True,
                        'name': name.strip(),
                        'description': (description or '').strip(),
                        'sql_query': sql_query.strip(),
                        'auto_execute': auto_execute,
                        'preview_count': preview['count'],
                        'preview_customers': preview['rows'],
                    },
                    message=(
                        f"Preview ready for segment '{name}': "
                        f"{preview['count']} customers match. "
                        f"Awaiting user confirmation before save."
                    ),
                    tool_name='create_segment',
                    next_actions=["Render confirm_segment_create dialog"],
                )

            # ---- Phase 2: commit ----
            # Generate segment ID (no underscore for SES compatibility)
            segment_id = f"seg{uuid.uuid4().hex[:12]}"

            # Create segment object in DRAFT status
            segment = Segment(
                segment_id=segment_id,
                name=name.strip(),
                description=description.strip() if description else None,
                sql_query=sql_query.strip(),
                status=SegmentStatus.DRAFT.value,
                metadata={}
            )
            
            # Store in DynamoDB
            try:
                self.segments_table.put_item(
                    Item=segment.to_dynamodb_item(),
                    ConditionExpression='attribute_not_exists(segment_id)'
                )
                self.logger.info(f"Segment stored in DynamoDB: {segment_id}")
            except ClientError as e:
                if e.response['Error']['Code'] == 'ConditionalCheckFailedException':
                    return self.create_response(
                        success=False,
                        data={'error': 'Segment ID already exists'},
                        message=f"Segment with ID {segment_id} already exists. Please try again.",
                        tool_name='create_segment'
                    )
                else:
                    raise e
            
            execution_time = int((datetime.now() - start_time).total_seconds() * 1000)
            
            # Auto-execute segment query if requested
            if auto_execute:
                self.logger.info(f"Auto-executing segment query for: {segment_id}")
                
                try:
                    # Execute the segment query immediately
                    execution_result = await self.run_segment_query(segment_id)
                    
                    if execution_result.get('success'):
                        # Query executed successfully - return READY status with member count.
                        # The user already saw a preview + count via confirm_segment_create
                        # before this code path runs, so no post-commit sample fetch.
                        execution_data = execution_result.get('data', {})
                        total_time = int((datetime.now() - start_time).total_seconds() * 1000)

                        return self.create_response(
                            success=True,
                            data={
                                'segment_id': segment_id,
                                'name': name,
                                'description': description,
                                'sql_query': sql_query,
                                'status': SegmentStatus.READY.value,
                                'member_count': execution_data.get('member_count', 0),
                                'athena_query_execution_id': execution_data.get('athena_query_execution_id'),
                                'created_date': segment.created_date,
                                'execution_time_seconds': execution_data.get('execution_time_seconds', 0),
                            },
                            message=f"Segment '{name}' created and executed successfully. Found {execution_data.get('member_count', 0)} customers.",
                            tool_name='create_segment',
                            execution_time_ms=total_time,
                            confidence_score=1.0,
                            next_actions=[
                                "View segment results",
                                "Use segment in campaign",
                                "Download segment data",
                                "Create another segment"
                            ],
                            ui_field=segment_ui(NavAction.CREATED, segment_id)
                        )
                    else:
                        # Query execution failed - return DRAFT status with error info
                        self.logger.warning(f"Auto-execution failed for segment {segment_id}: {execution_result.get('message')}")
                        
                        return self.create_response(
                            success=True,
                            data={
                                'segment_id': segment_id,
                                'name': name,
                                'description': description,
                                'sql_query': sql_query,
                                'status': SegmentStatus.DRAFT.value,
                                'member_count': 0,
                                'created_date': segment.created_date,
                                'execution_error': execution_result.get('message', 'Unknown error')
                            },
                            message=f"Segment '{name}' created but auto-execution failed: {execution_result.get('message', 'Unknown error')}. You can retry with run_segment_query.",
                            tool_name='create_segment',
                            execution_time_ms=execution_time,
                            confidence_score=0.7,
                            next_actions=[
                                "Retry segment execution with run_segment_query",
                                "Check SQL query syntax",
                                "View segment details",
                                "Edit segment configuration"
                            ],
                            ui_field=segment_ui(NavAction.CREATED, segment_id)
                        )
                        
                except Exception as e:
                    # Exception during auto-execution - return DRAFT status
                    self.logger.error(f"Exception during auto-execution for segment {segment_id}: {e}")
                    
                    return self.create_response(
                        success=True,
                        data={
                            'segment_id': segment_id,
                            'name': name,
                            'description': description,
                            'sql_query': sql_query,
                            'status': SegmentStatus.DRAFT.value,
                            'member_count': 0,
                            'created_date': segment.created_date,
                            'execution_error': str(e)
                        },
                        message=f"Segment '{name}' created but auto-execution encountered an error: {str(e)}. Use run_segment_query to execute manually.",
                        tool_name='create_segment',
                        execution_time_ms=execution_time,
                        confidence_score=0.7,
                        next_actions=[
                            "Retry segment execution with run_segment_query",
                            "Check system diagnostics",
                            "View segment details"
                        ],
                        ui_field=segment_ui(NavAction.CREATED, segment_id)
                    )
            
            # Return DRAFT segment (auto_execute=False or fallback)
            return self.create_response(
                success=True,
                data={
                    'segment_id': segment_id,
                    'name': name,
                    'description': description,
                    'sql_query': sql_query,
                    'status': SegmentStatus.DRAFT.value,
                    'created_date': segment.created_date,
                },
                message=f"Segment '{name}' created successfully in DRAFT status. Use run_segment_query to execute.",
                tool_name='create_segment',
                execution_time_ms=execution_time,
                confidence_score=0.9,
                next_actions=[
                    "Run segment query to get results",
                    "Preview segment with sample data",
                    "Edit segment criteria",
                    "Use segment in campaign"
                ],
                ui_field=segment_ui(NavAction.CREATED, segment_id)
            )
            
        except Exception as e:
            return self.handle_error(e, 'create_segment', f"create segment '{name}'")
    
    @tool
    async def preview_segment(self, segment_id: str) -> dict:
        """
        Preview segment with 5 sample customers before full execution.
        
        NOTE: With auto-execute enabled by default in create_segment(), 
        this method is primarily useful for advanced workflows:
        - Validating DRAFT segments before manual execution
        - Re-previewing existing segments
        - Manual workflows with auto_execute=False
        
        For most use cases, create_segment() with auto_execute=True 
        provides immediate results without needing preview.
        
        Args:
            segment_id: Segment ID to preview
            
        Returns:
            Preview results with sample customers and estimated count
        """
        start_time = datetime.now()
        
        try:
            self.logger.info(f"Previewing segment: {segment_id}")
            
            if not self.segments_table:
                return self.create_response(
                    success=False,
                    data={'error': 'Segments table not available'},
                    message="Segment storage is not available. Please check DynamoDB configuration.",
                    tool_name='preview_segment'
                )
            
            # Get segment from DynamoDB
            try:
                response = self.segments_table.get_item(
                    Key={'segment_id': segment_id}
                )
                
                if 'Item' not in response:
                    return self.create_response(
                        success=False,
                        data={'error': 'Segment not found'},
                        message=f"Segment with ID '{segment_id}' does not exist",
                        tool_name='preview_segment'
                    )
                
                segment_item = response['Item']
                segment = Segment.from_dynamodb_item(segment_item)
                
                # Execute preview query (5 records)
                preview_data = await self._execute_query_preview(segment.sql_query, limit=5)
                
                # Get estimated total count
                estimated_count = await self._execute_count_query(segment.sql_query)
                
                execution_time = int((datetime.now() - start_time).total_seconds() * 1000)
                
                return self.create_response(
                    success=True,
                    data={
                        'segment_id': segment_id,
                        'segment_name': segment.name,
                        'sql_query': segment.sql_query,
                        'preview_customers': preview_data,
                        'estimated_total_count': estimated_count,
                        'preview_count': len(preview_data)
                    },
                    message=f"Preview for '{segment.name}': {len(preview_data)} sample customers shown, estimated total: {estimated_count}",
                    tool_name='preview_segment',
                    execution_time_ms=execution_time,
                    confidence_score=0.9,
                    next_actions=[
                        "Execute full segment if preview looks good",
                        "Modify segment criteria if needed",
                        "Cancel if not the right audience"
                    ],
                    ui_components={
                        'segment_preview': {
                            'segment_name': segment.name,
                            'sample_customers': preview_data,
                            'estimated_count': estimated_count,
                            'sql_query': segment.sql_query
                        }
                    }
                )
                
            except Exception as e:
                self.logger.error(f"Failed to preview segment: {e}")
                return self.create_response(
                    success=False,
                    data={'error': str(e)},
                    message=f"Failed to preview segment: {str(e)}",
                    tool_name='preview_segment',
                    next_actions=["Check SQL query syntax", "Verify data source", "Try again"]
                )
                
        except Exception as e:
            return self.handle_error(e, 'preview_segment', f"preview segment '{segment_id}'")
    @tool
    async def list_segments(
        self,
        status_filter: Optional[str] = None,
        sort_order: str = 'desc',
        limit: int = 50,
        name_contains: Optional[str] = None,
        description_contains: Optional[str] = None,
        min_members: Optional[int] = None,
        max_age_days: Optional[int] = None,
    ) -> dict:
        """
        List customer segments with filtering and status information.

        Args:
            status_filter: Filter by segment status (draft, running, ready, failed, deleted)
            sort_order: Sort order for results ('asc' or 'desc', default: 'desc')
            limit: Maximum number of segments to return (default: 50)
            name_contains: Substring match against the segment name (case-sensitive)
            description_contains: Substring match against the description
            min_members: Drop segments whose member_count is below this
            max_age_days: Drop segments older than N days (by created_date)

        Returns:
            List of segments with metadata and status information
        """
        start_time = datetime.now()

        try:
            self.logger.info(
                "Listing segments with filters",
            )

            if not self.segments_table:
                return self.create_response(
                    success=False,
                    data={'error': 'Segments table not available'},
                    message="Segment storage is not available. Please check DynamoDB configuration.",
                    tool_name='list_segments'
                )

            try:
                # NOTE: DynamoDB FilterExpression evaluates server-side AFTER
                # the GSI Query reads rows — RCU is billed on the pre-filter
                # set, so this is NOT cheaper than listing all + filtering
                # client-side. The win is fewer tokens back to the LLM, not
                # cheaper reads. Don't assume this scales.
                extra_filters: List[str] = []
                extra_names: Dict[str, str] = {}
                extra_values: Dict[str, Any] = {}

                if name_contains:
                    extra_filters.append('contains(#name_attr, :name_contains)')
                    extra_names['#name_attr'] = 'name'
                    extra_values[':name_contains'] = name_contains
                if description_contains:
                    extra_filters.append('contains(description, :desc_contains)')
                    extra_values[':desc_contains'] = description_contains
                if min_members is not None:
                    extra_filters.append('member_count >= :min_members')
                    extra_values[':min_members'] = min_members
                if max_age_days is not None:
                    cutoff_iso = (datetime.utcnow() - timedelta(days=max_age_days)).isoformat()
                    extra_filters.append('created_date >= :cutoff')
                    extra_values[':cutoff'] = cutoff_iso

                # Use GSI for status filtering if provided
                if status_filter:
                    # Validate status
                    valid_statuses = [status.value for status in SegmentStatus]
                    if status_filter not in valid_statuses:
                        return self.create_response(
                            success=False,
                            data={'error': 'Invalid status filter', 'valid_statuses': valid_statuses},
                            message=f"Status must be one of: {', '.join(valid_statuses)}",
                            tool_name='list_segments'
                        )

                    # Query using status-name-index GSI for efficient status filtering
                    query_kwargs: Dict[str, Any] = {
                        'IndexName': 'status-name-index',
                        'KeyConditionExpression': '#status = :status',
                        'ExpressionAttributeNames': {'#status': 'status'},
                        'ExpressionAttributeValues': {':status': status_filter},
                        'ScanIndexForward': (sort_order == 'asc'),
                        'Limit': limit,
                    }
                    if extra_filters:
                        query_kwargs['FilterExpression'] = ' AND '.join(extra_filters)
                        query_kwargs['ExpressionAttributeNames'].update(extra_names)
                        query_kwargs['ExpressionAttributeValues'].update(extra_values)
                    response = self.segments_table.query(**query_kwargs)
                else:
                    # Query using created-date-index GSI for chronological listing (no scan needed!)
                    filter_parts = ['#status <> :deleted_status'] + extra_filters
                    expr_names = {'#status': 'status', **extra_names}
                    expr_values = {
                        ':partition': 'SEGMENTS',
                        ':deleted_status': SegmentStatus.DELETED.value,
                        **extra_values,
                    }
                    response = self.segments_table.query(
                        IndexName='created-date-index',
                        KeyConditionExpression='created_date_partition = :partition',
                        ScanIndexForward=(sort_order == 'asc'),
                        Limit=limit,
                        FilterExpression=' AND '.join(filter_parts),
                        ExpressionAttributeNames=expr_names,
                        ExpressionAttributeValues=expr_values,
                    )
                
                segments = response.get('Items', [])
                
                # Sort by created_date if not using GSI
                if not status_filter:
                    segments.sort(key=lambda x: x.get('created_date', ''), reverse=True)
                
                # Format segments for response
                formatted_segments = []
                # Pair (segment_id, last_membership_change) for the cache
                # batch lookup. The raw DDB item carries the live
                # membership marker; the dataclass projection drops it.
                ids_with_membership: list[tuple[str, str]] = []
                for segment_item in segments:
                    segment = Segment.from_dynamodb_item(segment_item)

                    # Calculate segment age
                    created_at = datetime.fromisoformat(segment.created_date.replace('Z', '+00:00'))
                    segment_age_days = (datetime.now() - created_at.replace(tzinfo=None)).days

                    formatted_segment = {
                        'segment_id': segment.segment_id,
                        'name': segment.name,
                        'description': segment.description,
                        'status': segment.status,
                        'member_count': segment.member_count,
                        'created_date': segment.created_date,
                        'updated_date': segment.updated_date,
                        'segment_age_days': segment_age_days
                    }
                    formatted_segments.append(formatted_segment)
                    ids_with_membership.append(
                        (segment.segment_id, segment_item.get('last_membership_change') or '')
                    )

                # Attach EDA cache sidecar in one BatchGetItem so the
                # orchestrator can decide view-vs-refresh without a
                # follow-up tool call. Best-effort: cache miss / store
                # absent → has_cache=False per row.
                if getattr(self, 'eda_cache_store', None) and ids_with_membership:
                    try:
                        cache_map = self.eda_cache_store.get_status_batch(ids_with_membership)
                        for fseg in formatted_segments:
                            fseg['eda_cache'] = cache_map.get(
                                fseg['segment_id'], {'has_cache': False}
                            )
                    except Exception as e:
                        self.logger.warning(f"eda_cache batch lookup failed: {e}")
                        for fseg in formatted_segments:
                            fseg.setdefault('eda_cache', {'has_cache': False})
                else:
                    for fseg in formatted_segments:
                        fseg.setdefault('eda_cache', {'has_cache': False})

                # Calculate summary statistics
                total_customers = sum(seg.get('member_count', 0) for seg in formatted_segments)
                segments_by_status = self._group_segments_by_status(formatted_segments)
                
                execution_time = int((datetime.now() - start_time).total_seconds() * 1000)
                
                return self.create_response(
                    success=True,
                    data={
                        'segments': formatted_segments,
                        'total_count': len(formatted_segments),
                        'total_customers': total_customers,
                        'status_filter': status_filter,
                        'segments_by_status': segments_by_status
                    },
                    message=f"Found {len(formatted_segments)} segments" + (f" with status '{status_filter}'" if status_filter else "") + f" covering {total_customers} total customers",
                    tool_name='list_segments',
                    execution_time_ms=execution_time,
                    confidence_score=1.0,
                    next_actions=[
                        "View segment details",
                        "Run segment query",
                        "Create new segment",
                        "Use segment in campaign"
                    ],
                    ui_components={
                        'segments_table': {
                            'columns': ['Name', 'Status', 'Members', 'Created', 'Description'],
                            'data': formatted_segments
                        },
                        'segments_summary': {
                            'total_segments': len(formatted_segments),
                            'total_customers': total_customers,
                            'by_status': segments_by_status
                        }
                    }
                )
                
            except Exception as e:
                self.logger.error(f"Failed to query segments table: {e}")
                raise e
                
        except Exception as e:
            return self.handle_error(e, 'list_segments', f"list segments")
    
    @tool
    async def find_segment_by_name(self, segment_name: str, status_filter: Optional[str] = None) -> dict:
        """
        Find segment by name using efficient GSI query.
        
        Args:
            segment_name: Exact segment name to search for
            status_filter: Optional status filter (draft, running, ready, failed)
            
        Returns:
            Segment details if found, or error if not found
        """
        start_time = datetime.now()
        
        try:
            self.logger.info(f"Finding segment by name: {segment_name}")
            
            if not self.segments_table:
                return self.create_response(
                    success=False,
                    data={'error': 'Segments table not available'},
                    message="Segment storage is not available. Please check DynamoDB configuration.",
                    tool_name='find_segment_by_name'
                )
            
            try:
                if status_filter:
                    # Query using status-name-index GSI with both status and name
                    response = self.segments_table.query(
                        IndexName='status-name-index',
                        KeyConditionExpression='#status = :status AND #name = :name',
                        ExpressionAttributeNames={'#status': 'status', '#name': 'name'},
                        ExpressionAttributeValues={':status': status_filter, ':name': segment_name},
                        Limit=1
                    )
                else:
                    # Query all statuses for this name - we'll need to check multiple status values
                    # This is less efficient but still better than a scan
                    all_segments = []
                    for status in [SegmentStatus.DRAFT.value, SegmentStatus.RUNNING.value, 
                                 SegmentStatus.READY.value, SegmentStatus.FAILED.value]:
                        response = self.segments_table.query(
                            IndexName='status-name-index',
                            KeyConditionExpression='#status = :status AND #name = :name',
                            ExpressionAttributeNames={'#status': 'status', '#name': 'name'},
                            ExpressionAttributeValues={':status': status, ':name': segment_name},
                            Limit=1
                        )
                        if response.get('Items'):
                            all_segments.extend(response['Items'])
                    
                    # Create a response-like structure
                    response = {'Items': all_segments}
                
                segments = response.get('Items', [])
                
                if not segments:
                    return self.create_response(
                        success=False,
                        data={'error': 'Segment not found'},
                        message=f"No segment found with name '{segment_name}'" + (f" and status '{status_filter}'" if status_filter else ""),
                        tool_name='find_segment_by_name',
                        next_actions=["Check segment name spelling", "List all segments", "Create new segment"]
                    )
                
                # Return the first (and should be only) match
                segment_item = segments[0]
                segment = Segment.from_dynamodb_item(segment_item)

                # Calculate segment age
                created_at = datetime.fromisoformat(segment.created_date.replace('Z', '+00:00'))
                segment_age_days = (datetime.now() - created_at.replace(tzinfo=None)).days

                # EDA cache sidecar — single GetItem so the orchestrator
                # can decide view-vs-refresh on this lookup path too.
                eda_cache = {'has_cache': False}
                if getattr(self, 'eda_cache_store', None):
                    try:
                        live_change = segment_item.get('last_membership_change') or ''
                        eda_cache = self.eda_cache_store.get_status(
                            segment.segment_id, live_membership_change=live_change
                        )
                    except Exception as e:
                        self.logger.warning(f"eda_cache lookup (find_by_name) failed: {e}")

                execution_time = int((datetime.now() - start_time).total_seconds() * 1000)

                return self.create_response(
                    success=True,
                    data={
                        'segment_id': segment.segment_id,
                        'name': segment.name,
                        'description': segment.description,
                        'sql_query': segment.sql_query,
                        'status': segment.status,
                        'member_count': segment.member_count,
                        'created_date': segment.created_date,
                        'updated_date': segment.updated_date,
                        'athena_query_execution_id': segment.athena_query_execution_id,
                        'metadata': segment.metadata,
                        'segment_age_days': segment_age_days,
                        'eda_cache': eda_cache,
                    },
                    message=f"Found segment '{segment.name}' with status '{segment.status}'",
                    tool_name='find_segment_by_name',
                    execution_time_ms=execution_time,
                    confidence_score=1.0,
                    next_actions=[
                        "View segment details",
                        "Run segment query" if segment.status == SegmentStatus.DRAFT.value else "View segment results",
                        "Use segment in campaign",
                        "Edit segment configuration"
                    ],
                    ui_components={
                        'segment_summary': {
                            'segment_id': segment.segment_id,
                            'name': segment.name,
                            'status': segment.status,
                            'member_count': segment.member_count,
                            'description': segment.description
                        }
                    }
                )
                
            except Exception as e:
                self.logger.error(f"Failed to query segments by name: {e}")
                raise e
                
        except Exception as e:
            return self.handle_error(e, 'find_segment_by_name', f"find segment by name '{segment_name}'")

    # ==================== HYBRID SEARCH (KB + DDB) ====================

    async def search_segments(
        self,
        query: str,
        status: Optional[str] = None,
        limit: int = 20,
    ) -> dict:
        """
        Free-text / semantic search over segments.

        Use for natural-language queries like "VIP customers in Europe"
        or "anyone who bought coffee twice last quarter". For exact-name
        lookups use ``find_segment_by_name``; for status-only filtering
        use ``list_segments``.

        Runs KB hybrid retrieve and a DDB substring sweep in parallel —
        merge keeps KB ranks first, with DDB-only ids appended at the
        tail for KB ingestion lag (≤ ~90s).
        """
        start_time = datetime.now()
        try:
            if not self.segments_table:
                return self.create_response(
                    success=False,
                    data={'error': 'Segments table not available'},
                    message="Segments table not available — cannot search.",
                    tool_name='search_segments',
                )
            query = (query or '').strip()
            if not query:
                return self.create_response(
                    success=False,
                    data={'error': 'Empty query'},
                    message="search_segments requires a non-empty query string.",
                    tool_name='search_segments',
                )

            def _kb_leg() -> List[str]:
                return kb_search.kb_retrieve_ids('segment', query, limit=limit, status=status)

            def _ddb_leg() -> List[str]:
                # status-name-index covers the status path; otherwise
                # use created-date-index (keeps us off scans).
                if status:
                    resp = self.segments_table.query(
                        IndexName='status-name-index',
                        KeyConditionExpression='#status = :status',
                        ExpressionAttributeNames={'#status': 'status'},
                        ExpressionAttributeValues={':status': status},
                        ScanIndexForward=False,
                        Limit=limit * 4,
                    )
                else:
                    resp = self.segments_table.query(
                        IndexName='created-date-index',
                        KeyConditionExpression='created_date_partition = :p',
                        ExpressionAttributeValues={':p': 'SEGMENTS'},
                        ScanIndexForward=False,
                        Limit=limit * 4,
                    )
                items = resp.get('Items', [])
                q = query.lower()
                hits = [
                    it for it in items
                    if q in (it.get('name') or '').lower()
                    or q in (it.get('description') or '').lower()
                ]
                return [h['segment_id'] for h in hits[: limit * 2] if h.get('segment_id')]

            kb_ids, ddb_ids = kb_search.run_legs_in_parallel(_kb_leg, _ddb_leg)
            merged = kb_search.merge_preserving_order(kb_ids, ddb_ids)[:limit]

            segments: List[Dict[str, Any]] = []
            ids_with_membership: List[tuple] = []
            if merged:
                resp = self.dynamodb.batch_get_item(
                    RequestItems={
                        self.segments_table.name: {
                            'Keys': [{'segment_id': sid} for sid in merged[:100]],
                        }
                    }
                )
                rows_by_id = {
                    r['segment_id']: r
                    for r in resp.get('Responses', {}).get(self.segments_table.name, [])
                }
                for sid in merged:
                    row = rows_by_id.get(sid)
                    if not row:
                        continue
                    if str(row.get('status', '')).lower() == 'deleted':
                        continue
                    segments.append({
                        'segment_id': row.get('segment_id'),
                        'name': row.get('name'),
                        'description': row.get('description'),
                        'status': row.get('status'),
                        'member_count': int(row.get('member_count') or 0),
                        'created_date': row.get('created_date'),
                        'updated_date': row.get('updated_date'),
                    })
                    ids_with_membership.append(
                        (row.get('segment_id'), row.get('last_membership_change') or '')
                    )

            # Attach EDA cache sidecar — single BatchGetItem.
            if getattr(self, 'eda_cache_store', None) and ids_with_membership:
                try:
                    cache_map = self.eda_cache_store.get_status_batch(ids_with_membership)
                    for s in segments:
                        s['eda_cache'] = cache_map.get(
                            s['segment_id'], {'has_cache': False}
                        )
                except Exception as e:
                    self.logger.warning(f"eda_cache batch lookup (search) failed: {e}")
                    for s in segments:
                        s.setdefault('eda_cache', {'has_cache': False})
            else:
                for s in segments:
                    s.setdefault('eda_cache', {'has_cache': False})

            execution_time = Decimal(str(int((datetime.now() - start_time).total_seconds() * 1000)))
            return self.create_response(
                success=True,
                data={
                    'segments': segments,
                    'total_count': len(segments),
                    'query': query,
                    'kb_hit_count': len(kb_ids),
                    'ddb_only_count': len([i for i in ddb_ids if i not in kb_ids]),
                },
                message=(
                    f"Found {len(segments)} segment(s) matching '{query}'"
                    + (f" with status '{status}'" if status else '')
                ),
                tool_name='search_segments',
                execution_time_ms=execution_time,
                next_actions=[
                    "Open a specific segment for details",
                    "Refine the search query",
                ],
                ui_components={
                    'segments_table': {
                        'columns': ['Name', 'Status', 'Members', 'Created'],
                        'data': segments,
                    },
                },
                ui_field=segment_ui(NavAction.LISTED),
            )
        except Exception as e:
            return self.handle_error(e, 'search_segments', f"search segments for '{query}'")

    @tool
    async def run_segment_query(self, segment_id: str, allow_ready: bool = False) -> dict:
        """
        Execute segment query using Athena batch processing workflow.
        
        This starts the batch segmentation process:
        DRAFT → RUNNING → READY (with results in S3) or FAILED
        
        Args:
            segment_id: Segment ID to execute
            allow_ready: If True, allows re-running READY segments (for refresh)
            
        Returns:
            Query execution result with status and Athena query execution ID
        """
        start_time = datetime.now()
        
        try:
            self.logger.info(f"Running segment query: {segment_id}")
            
            if not self.segments_table:
                return self.create_response(
                    success=False,
                    data={'error': 'Segments table not available'},
                    message="Segment storage is not available. Please check DynamoDB configuration.",
                    tool_name='run_segment_query'
                )
            
            # Get segment from DynamoDB
            try:
                response = self.segments_table.get_item(
                    Key={'segment_id': segment_id}
                )
                
                if 'Item' not in response:
                    return self.create_response(
                        success=False,
                        data={'error': 'Segment not found'},
                        message=f"Segment with ID '{segment_id}' does not exist",
                        tool_name='run_segment_query'
                    )
                
                segment_item = response['Item']
                segment = Segment.from_dynamodb_item(segment_item)
                
                # Check if segment is in valid state for execution
                valid_statuses = [SegmentStatus.DRAFT.value, SegmentStatus.FAILED.value]
                if allow_ready:
                    valid_statuses.append(SegmentStatus.READY.value)
                
                if segment.status not in valid_statuses:
                    return self.create_response(
                        success=False,
                        data={'error': 'Invalid segment status', 'current_status': segment.status},
                        message=f"Segment is in '{segment.status}' status. Can only run segments in 'draft' or 'failed' status.",
                        tool_name='run_segment_query',
                        next_actions=["Check segment status", "Wait for current execution to complete"]
                    )
                
                # Update segment status to RUNNING
                self.segments_table.update_item(
                    Key={'segment_id': segment_id},
                    UpdateExpression="SET #status = :status, updated_date = :updated_date, athena_query_execution_id = :execution_id",
                    ExpressionAttributeNames={'#status': 'status'},
                    ExpressionAttributeValues={
                        ':status': SegmentStatus.RUNNING.value,
                        ':updated_date': datetime.utcnow().isoformat(),
                        ':execution_id': None  # Will be updated when Athena query starts
                    }
                )
                
                # Execute Athena query
                try:
                    query_result = await self._execute_segment_athena_query(segment.sql_query, segment_id)
                    
                    if query_result['success']:
                        # Membership DDB is the recipient-list source of
                        # truth — the SELECT we just ran returns the ids
                        # directly into _sync_membership_after_run below.
                        self.segments_table.update_item(
                            Key={'segment_id': segment_id},
                            UpdateExpression=(
                                "SET #status = :status, updated_date = :updated_date, "
                                "athena_query_execution_id = :execution_id, "
                                "member_count = :count"
                            ),
                            ExpressionAttributeNames={'#status': 'status'},
                            ExpressionAttributeValues={
                                ':status': SegmentStatus.READY.value,
                                ':updated_date': datetime.utcnow().isoformat(),
                                ':execution_id': query_result['query_execution_id'],
                                ':count': query_result['member_count'],
                            },
                        )

                        # Replace membership rows with the fresh id list. The
                        # SELECT we just ran already returned them — no
                        # parquet middleman, no S3 round-trip.
                        self._sync_membership_after_run(
                            segment_id=segment_id,
                            segment_name=segment.name,
                            customer_ids=query_result['customer_ids'],
                        )

                        execution_time = int((datetime.now() - start_time).total_seconds() * 1000)

                        return self.create_response(
                            success=True,
                            data={
                                'segment_id': segment_id,
                                'segment_name': segment.name,
                                'status': SegmentStatus.READY.value,
                                'member_count': query_result['member_count'],
                                'athena_query_execution_id': query_result['query_execution_id'],
                                'execution_time_seconds': query_result['execution_time_seconds']
                            },
                            message=f"Segment '{segment.name}' executed successfully. Found {query_result['member_count']} customers.",
                            tool_name='run_segment_query',
                            execution_time_ms=execution_time,
                            next_actions=[
                                "Use segment in campaign",
                                "Analyze segment composition",
                            ],
                            ui_components={
                                'segment_results': {
                                    'segment_id': segment_id,
                                    'name': segment.name,
                                    'status': SegmentStatus.READY.value,
                                    'member_count': query_result['member_count'],
                                    'execution_time': query_result['execution_time_seconds'],
                                }
                            }
                        )
                    else:
                        # Update segment status to FAILED
                        self.segments_table.update_item(
                            Key={'segment_id': segment_id},
                            UpdateExpression="SET #status = :status, updated_date = :updated_date, metadata.#error = :error",
                            ExpressionAttributeNames={'#status': 'status', '#error': 'error'},
                            ExpressionAttributeValues={
                                ':status': SegmentStatus.FAILED.value,
                                ':updated_date': datetime.utcnow().isoformat(),
                                ':error': query_result['error']
                            }
                        )
                        
                        return self.create_response(
                            success=False,
                            data={'error': query_result['error'], 'segment_status': SegmentStatus.FAILED.value},
                            message=f"Segment query failed: {query_result['error']}",
                            tool_name='run_segment_query',
                            next_actions=["Check SQL query syntax", "Review segment criteria", "Try again"]
                        )
                        
                except Exception as athena_error:
                    # Update segment status to FAILED
                    self.segments_table.update_item(
                        Key={'segment_id': segment_id},
                        UpdateExpression="SET #status = :status, updated_date = :updated_date, metadata.#error = :error",
                        ExpressionAttributeNames={'#status': 'status', '#error': 'error'},
                        ExpressionAttributeValues={
                            ':status': SegmentStatus.FAILED.value,
                            ':updated_date': datetime.utcnow().isoformat(),
                            ':error': str(athena_error)
                        }
                    )
                    raise athena_error
                
            except Exception as e:
                self.logger.error(f"Failed to get segment from DynamoDB: {e}")
                raise e
                
        except Exception as e:
            return self.handle_error(e, 'run_segment_query', f"run query for segment '{segment_id}'")
    
    @tool
    async def refresh_segment(self, segment_id: str) -> dict:
        """
        Refresh segment by re-running the query to capture new customers.
        
        This is useful when:
        - New customers have been added that match segment criteria
        - Customer attributes have changed
        - Segment was created a while ago and needs fresh data
        - About to launch a campaign and want latest matching customers
        
        Args:
            segment_id: Segment ID to refresh
            
        Returns:
            Refresh result with old vs new customer counts
        """
        start_time = datetime.now()
        
        try:
            self.logger.info(f"Refreshing segment: {segment_id}")
            
            if not self.segments_table:
                return self.create_response(
                    success=False,
                    data={'error': 'Segments table not available'},
                    message="Segment storage is not available. Please check DynamoDB configuration.",
                    tool_name='refresh_segment'
                )
            
            # Get current segment state
            try:
                response = self.segments_table.get_item(
                    Key={'segment_id': segment_id}
                )
                
                if 'Item' not in response:
                    return self.create_response(
                        success=False,
                        data={'error': 'Segment not found'},
                        message=f"Segment with ID '{segment_id}' does not exist",
                        tool_name='refresh_segment'
                    )
                
                segment_item = response['Item']
                segment = Segment.from_dynamodb_item(segment_item)
                
                # Check if segment can be refreshed
                if segment.status == SegmentStatus.RUNNING.value:
                    return self.create_response(
                        success=False,
                        data={'error': 'Segment is currently running', 'current_status': segment.status},
                        message=f"Cannot refresh segment '{segment.name}' - it's currently running. Wait for it to complete first.",
                        tool_name='refresh_segment',
                        next_actions=["Check segment status", "Wait for execution to complete"]
                    )
                
                if segment.status == SegmentStatus.DRAFT.value:
                    return self.create_response(
                        success=False,
                        data={'error': 'Segment has never been executed', 'current_status': segment.status},
                        message=f"Cannot refresh segment '{segment.name}' - it's in draft status. Run the segment query first.",
                        tool_name='refresh_segment',
                        next_actions=["Run segment query first"]
                    )
                
                # Store old count for comparison
                old_count = segment.member_count or 0
                old_status = segment.status
                
                # Calculate segment age for context
                segment_age_info = ""
                if segment.updated_date:
                    try:
                        from dateutil import parser
                        updated_dt = parser.parse(segment.updated_date)
                        age_hours = (datetime.now(timezone.utc) - updated_dt.replace(tzinfo=timezone.utc)).total_seconds() / 3600
                        if age_hours < 1:
                            segment_age_info = f" (last updated {int(age_hours * 60)} minutes ago)"
                        elif age_hours < 24:
                            segment_age_info = f" (last updated {int(age_hours)} hours ago)"
                        else:
                            segment_age_info = f" (last updated {int(age_hours / 24)} days ago)"
                    except:
                        pass
                
                self.logger.info(
                    "Refreshing segment_id=%s - current count: %d%s",
                    segment_id, old_count, segment_age_info,
                )

                # Re-run the segment query with allow_ready=True
                refresh_result = await self.run_segment_query(segment_id, allow_ready=True)
                
                if not refresh_result.get('success'):
                    return self.create_response(
                        success=False,
                        data={
                            'error': refresh_result.get('message', 'Refresh failed'),
                            'old_count': old_count,
                            'old_status': old_status
                        },
                        message=f"Failed to refresh segment '{segment.name}': {refresh_result.get('message', 'Unknown error')}",
                        tool_name='refresh_segment',
                        next_actions=["Check segment query", "Review error details", "Try again"]
                    )
                
                # Update last_refresh_date in DynamoDB
                refresh_timestamp = datetime.utcnow().isoformat()
                try:
                    self.segments_table.update_item(
                        Key={'segment_id': segment_id},
                        UpdateExpression="SET last_refresh_date = :refresh_date",
                        ExpressionAttributeValues={
                            ':refresh_date': refresh_timestamp
                        }
                    )
                except Exception as update_error:
                    self.logger.warning(f"Failed to update last_refresh_date: {update_error}")
                
                # Get new count from refresh result
                new_count = refresh_result.get('data', {}).get('member_count', 0)
                count_change = new_count - old_count
                
                # Build informative message
                if count_change > 0:
                    change_msg = f"+{count_change} new customers"
                    change_emoji = "📈"
                elif count_change < 0:
                    change_msg = f"{count_change} fewer customers"
                    change_emoji = "📉"
                else:
                    change_msg = "no change"
                    change_emoji = "➡️"
                
                execution_time = int((datetime.now() - start_time).total_seconds() * 1000)
                
                return self.create_response(
                    success=True,
                    data={
                        'segment_id': segment_id,
                        'segment_name': segment.name,
                        'old_count': old_count,
                        'new_count': new_count,
                        'count_change': count_change,
                        'status': SegmentStatus.READY.value,
                        'athena_query_execution_id': refresh_result.get('data', {}).get('athena_query_execution_id'),
                        'last_refresh_date': refresh_timestamp,
                        'segment_age_info': segment_age_info.strip()
                    },
                    message=f"{change_emoji} Segment '{segment.name}' refreshed successfully{segment_age_info}: {old_count} → {new_count} customers ({change_msg})",
                    tool_name='refresh_segment',
                    execution_time_ms=execution_time,
                    next_actions=[
                        "Use refreshed segment in campaign",
                        "Preview segment results",
                        "Analyze customer changes"
                    ],
                    ui_components={
                        'refresh_results': {
                            'segment_id': segment_id,
                            'name': segment.name,
                            'old_count': old_count,
                            'new_count': new_count,
                            'change': count_change,
                            'change_percentage': round((count_change / old_count * 100) if old_count > 0 else 0, 1),
                            'status': SegmentStatus.READY.value,
                            'last_refresh_date': refresh_timestamp
                        }
                    },
                    ui_field=segment_ui(NavAction.UPDATED, segment_id),
                )
                
            except Exception as e:
                self.logger.error(f"Failed to refresh segment: {e}")
                raise e
                
        except Exception as e:
            return self.handle_error(e, 'refresh_segment', f"refresh segment '{segment_id}'")
    
    @tool
    async def get_segment_details(self, segment_id: str) -> dict:
        """
        Get detailed segment information including status and results.
        
        Args:
            segment_id: Segment ID to retrieve
            
        Returns:
            Detailed segment information including configuration and execution results
        """
        start_time = datetime.now()
        
        try:
            self.logger.info(f"Getting segment details: {segment_id}")
            
            if not self.segments_table:
                return self.create_response(
                    success=False,
                    data={'error': 'Segments table not available'},
                    message="Segment storage is not available. Please check DynamoDB configuration.",
                    tool_name='get_segment_details'
                )
            
            # Get segment from DynamoDB
            try:
                response = self.segments_table.get_item(
                    Key={'segment_id': segment_id}
                )
                
                if 'Item' not in response:
                    return self.create_response(
                        success=False,
                        data={'error': 'Segment not found'},
                        message=f"Segment with ID '{segment_id}' does not exist",
                        tool_name='get_segment_details',
                        next_actions=["Check segment ID", "List available segments"]
                    )
                
                segment_item = response['Item']
                segment = Segment.from_dynamodb_item(segment_item)

                # Calculate segment age
                created_at = datetime.fromisoformat(segment.created_date.replace('Z', '+00:00'))
                segment_age_days = (datetime.now() - created_at.replace(tzinfo=None)).days

                # EDA-cache sidecar — lets the orchestrator decide
                # view-vs-refresh on "show analytics" intents without
                # an extra round-trip. Pull last_membership_change off
                # the segment row so the cache store can compute
                # is_stale server-side.
                eda_cache = {"has_cache": False}
                if getattr(self, "eda_cache_store", None):
                    try:
                        live_change = segment_item.get("last_membership_change") or ""
                        eda_cache = self.eda_cache_store.get_status(
                            segment_id, live_membership_change=live_change
                        )
                    except Exception as e:
                        self.logger.warning(f"eda_cache_status lookup failed: {e}")

                execution_time = int((datetime.now() - start_time).total_seconds() * 1000)

                return self.create_response(
                    success=True,
                    data={
                        'segment_id': segment.segment_id,
                        'name': segment.name,
                        'description': segment.description,
                        'sql_query': segment.sql_query,
                        'status': segment.status,
                        'member_count': segment.member_count,
                        'created_date': segment.created_date,
                        'updated_date': segment.updated_date,
                        'athena_query_execution_id': segment.athena_query_execution_id,
                        'metadata': segment.metadata,
                        'segment_age_days': segment_age_days,
                        'eda_cache': eda_cache,
                    },
                    message=f"Retrieved details for segment '{segment.name}' (Status: {segment.status})",
                    tool_name='get_segment_details',
                    execution_time_ms=execution_time,
                    confidence_score=1.0,
                    next_actions=[
                        "Run segment query" if segment.status == SegmentStatus.DRAFT.value else "View segment results",
                        "Edit segment configuration",
                        "Use segment in campaign",
                        "Download segment data" if segment.status == SegmentStatus.READY.value else "Check segment status"
                    ],
                    ui_field=segment_ui(NavAction.RETRIEVED, segment_id)
                )
                
            except Exception as e:
                self.logger.error(f"Failed to get segment from DynamoDB: {e}")
                raise e
                
        except Exception as e:
            return self.handle_error(e, 'get_segment_details', f"get details for segment '{segment_id}'")
    @tool
    async def get_segment_status(self, segment_id: str) -> dict:
        """
        Get current status of segment execution.
        
        Args:
            segment_id: Segment ID to check status for
            
        Returns:
            Current segment status and execution information
        """
        start_time = datetime.now()
        
        try:
            self.logger.info(f"Getting segment status: {segment_id}")
            
            if not self.segments_table:
                return self.create_response(
                    success=False,
                    data={'error': 'Segments table not available'},
                    message="Segment storage is not available. Please check DynamoDB configuration.",
                    tool_name='get_segment_status'
                )
            
            # Get segment from DynamoDB
            try:
                response = self.segments_table.get_item(
                    Key={'segment_id': segment_id}
                )
                
                if 'Item' not in response:
                    return self.create_response(
                        success=False,
                        data={'error': 'Segment not found'},
                        message=f"Segment with ID '{segment_id}' does not exist",
                        tool_name='get_segment_status'
                    )
                
                segment_item = response['Item']
                segment = Segment.from_dynamodb_item(segment_item)
                
                # If segment is RUNNING, check Athena query status
                if segment.status == SegmentStatus.RUNNING.value and segment.athena_query_execution_id:
                    try:
                        athena_status = await self._check_athena_query_status(segment.athena_query_execution_id)
                        if athena_status['status'] in ['SUCCEEDED', 'FAILED', 'CANCELLED']:
                            # Update segment status based on Athena result
                            if athena_status['status'] == 'SUCCEEDED':
                                # Update to READY with results
                                self.segments_table.update_item(
                                    Key={'segment_id': segment_id},
                                    UpdateExpression="SET #status = :status, updated_date = :updated_date, member_count = :count",
                                    ExpressionAttributeNames={'#status': 'status'},
                                    ExpressionAttributeValues={
                                        ':status': SegmentStatus.READY.value,
                                        ':updated_date': datetime.utcnow().isoformat(),
                                        ':count': athena_status.get('row_count', 0),
                                    }
                                )
                                segment.status = SegmentStatus.READY.value
                                segment.member_count = athena_status.get('row_count', 0)
                            else:
                                # Update to FAILED
                                self.segments_table.update_item(
                                    Key={'segment_id': segment_id},
                                    UpdateExpression="SET #status = :status, updated_date = :updated_date, metadata.#error = :error",
                                    ExpressionAttributeNames={'#status': 'status', '#error': 'error'},
                                    ExpressionAttributeValues={
                                        ':status': SegmentStatus.FAILED.value,
                                        ':updated_date': datetime.utcnow().isoformat(),
                                        ':error': athena_status.get('error', 'Query failed')
                                    }
                                )
                                segment.status = SegmentStatus.FAILED.value
                    except Exception as e:
                        self.logger.warning(f"Failed to check Athena status: {e}")
                
                execution_time = int((datetime.now() - start_time).total_seconds() * 1000)
                
                return self.create_response(
                    success=True,
                    data={
                        'segment_id': segment_id,
                        'segment_name': segment.name,
                        'status': segment.status,
                        'member_count': segment.member_count,
                        'athena_query_execution_id': segment.athena_query_execution_id,
                        'updated_date': segment.updated_date
                    },
                    message=f"Segment '{segment.name}' is in '{segment.status}' status" + (f" with {segment.member_count} members" if segment.member_count > 0 else ""),
                    tool_name='get_segment_status',
                    execution_time_ms=execution_time,
                    confidence_score=1.0,
                    next_actions=[
                        "Run segment query" if segment.status == SegmentStatus.DRAFT.value else "View segment results",
                        "Use segment in campaign" if segment.status == SegmentStatus.READY.value else "Wait for completion",
                        "Check execution logs" if segment.status == SegmentStatus.FAILED.value else "Download results"
                    ]
                )
                
            except Exception as e:
                self.logger.error(f"Failed to get segment from DynamoDB: {e}")
                raise e
                
        except Exception as e:
            return self.handle_error(e, 'get_segment_status', f"get status for segment '{segment_id}'")
    
    async def _validate_sql_query(self, sql_query: str) -> Dict[str, Any]:
        """Validate SQL query for security and basic syntax."""
        validation_result = {
            'valid': True,
            'errors': [],
            'message': 'Query is valid'
        }
        
        # Security checks - only allow SELECT
        dangerous_keywords = ['DROP', 'DELETE', 'UPDATE', 'INSERT', 'ALTER', 'CREATE', 'TRUNCATE']
        query_upper = sql_query.upper()
        
        for keyword in dangerous_keywords:
            if keyword in query_upper:
                validation_result['valid'] = False
                validation_result['errors'].append(f"Only SELECT queries allowed")
                break
        
        # Must start with SELECT
        if not query_upper.strip().startswith('SELECT'):
            validation_result['valid'] = False
            validation_result['errors'].append("Query must start with SELECT")
        
        # Basic syntax check
        if sql_query.count('(') != sql_query.count(')'):
            validation_result['valid'] = False
            validation_result['errors'].append("Mismatched parentheses")
        
        if validation_result['errors']:
            validation_result['message'] = '; '.join(validation_result['errors'])
        
        return validation_result
    
    def _fix_sql_query(self, sql_query: str) -> str:
        """
        Fix SQL query to use fully qualified table names.
        Replaces 'FROM customers' with 'FROM "database".customers' to handle database names with hyphens.
        """
        import re
        
        # Replace unqualified 'customers' table references with fully qualified name
        # Patterns to match: FROM customers, JOIN customers, INTO customers
        patterns = [
            (r'\bFROM\s+customers\b', f'FROM {self.customers_table_qualified}'),
            (r'\bJOIN\s+customers\b', f'JOIN {self.customers_table_qualified}'),
            (r'\bINTO\s+customers\b', f'INTO {self.customers_table_qualified}'),
        ]
        
        fixed_query = sql_query
        for pattern, replacement in patterns:
            fixed_query = re.sub(pattern, replacement, fixed_query, flags=re.IGNORECASE)
        
        return fixed_query
    
    async def _execute_count_query(self, sql_query: str) -> int:
        """Execute count query to get customer count using Athena."""
        try:
            # Fix SQL query to use fully qualified table names
            sql_query = self._fix_sql_query(sql_query)
            
            # Convert SELECT query to COUNT query
            # sql_query has passed _validate_sql_query (SELECT-only allowlist).
            # The wrap is structural composition, not user input interpolation.
            count_query = f"SELECT COUNT(*) FROM ({sql_query}) AS subquery"  # nosec B608
            
            # Execute query using Athena
            result = await self._execute_athena_query(count_query)
            
            if result and len(result) > 0 and len(result[0]) > 0:
                return int(result[0][0])  # First row, first column should be the count
            else:
                self.logger.error("No count result returned from Athena query")
                raise Exception("Failed to get customer count from query")
                
        except Exception as e:
            self.logger.error(f"Failed to execute count query via Athena: {e}")
            raise e
    
    async def _execute_athena_query(
        self,
        sql_query: str,
        params: Optional[List[str]] = None,
    ) -> List[List[str]]:
        """Execute SQL query using AWS Athena.

        Pass ``params`` alongside ``?`` placeholders in ``sql_query`` to
        bind values via Athena's prepared-statement API instead of
        f-string interpolation. Non-string params (ints/floats) must be
        wrapped in CAST(? AS INTEGER)/CAST(? AS DOUBLE) in the query —
        ExecutionParameters carries values as strings on the wire.
        """
        try:
            if not hasattr(self, 'athena_client') or not self.athena_client:
                self.logger.warning("Athena client not available, falling back to simulation")
                return []

            # Fix SQL query to use fully qualified table names
            sql_query = self._fix_sql_query(sql_query)

            # Start query execution
            start_kwargs: Dict[str, Any] = {
                'QueryString': sql_query,
                'QueryExecutionContext': {'Database': self.athena_database},
                'ResultConfiguration': {'OutputLocation': self.athena_output_location},
                'WorkGroup': self.athena_workgroup,
            }
            if params:
                start_kwargs['ExecutionParameters'] = [str(p) for p in params]
            response = self.athena_client.start_query_execution(**start_kwargs)
            
            query_execution_id = response['QueryExecutionId']
            
            # Wait for query to complete (with timeout)
            max_wait_time = 30  # 30 seconds
            wait_interval = 2   # 2 seconds
            elapsed_time = 0
            
            while elapsed_time < max_wait_time:
                status_response = self.athena_client.get_query_execution(
                    QueryExecutionId=query_execution_id
                )
                
                status = status_response['QueryExecution']['Status']['State']
                
                if status == 'SUCCEEDED':
                    # Get query results
                    results_response = self.athena_client.get_query_results(
                        QueryExecutionId=query_execution_id
                    )
                    
                    # Extract data rows (skip header)
                    rows = []
                    result_set = results_response.get('ResultSet', {})
                    for row_data in result_set.get('Rows', [])[1:]:  # Skip header row
                        row = []
                        for col_data in row_data.get('Data', []):
                            row.append(col_data.get('VarCharValue', ''))
                        rows.append(row)
                    
                    return rows
                    
                elif status in ['FAILED', 'CANCELLED']:
                    error_reason = status_response['QueryExecution']['Status'].get('StateChangeReason', 'Unknown error')
                    raise Exception(f"Athena query {status.lower()}: {error_reason}")
                
                # Wait before checking again
                await asyncio.sleep(wait_interval)
                elapsed_time += wait_interval
            
            raise Exception(f"Athena query timed out after {max_wait_time} seconds")
            
        except Exception as e:
            self.logger.error(f"Failed to execute Athena query: {e}")
            raise e
    
    async def _execute_segment_preview_with_count(
        self, sql_query: str, limit: int = 25
    ) -> Dict[str, Any]:
        """Single-scan preview: ``{count, rows}`` for the confirm dialog.

        ``COUNT(*) OVER ()`` returns the total match count alongside
        each sample row, so we get both with one Athena query (and one
        Iceberg scan) instead of running a separate COUNT. The user's
        segment SQL only returns customer_id; we JOIN to customers to
        hydrate the columns the FE table needs.
        """
        try:
            user_query = self._fix_sql_query(sql_query)
            safe_limit = max(1, min(int(limit or 25), 1000))
            # user_query is the agent-built segment SQL, already validated
            # by _validate_sql_query (SELECT-only). The wrap is structural
            # composition — no user input is interpolated here.
            preview_query = f"""
SELECT
    c.customer_id, c.email, c.first_name, c.last_name, c.gender, c.city,
    c.age, c.plan, c.last_active_date, c.total_spent, c.registration_date,
    c.updated_at,
    COUNT(*) OVER () AS total_count
FROM ({user_query}) AS segment_results
JOIN {self.customers_table_qualified} AS c
  ON segment_results.customer_id = c.customer_id
LIMIT {safe_limit}
"""  # nosec B608
            results = await self._execute_athena_query(preview_query)
            columns = [
                'customer_id', 'email', 'first_name', 'last_name', 'gender',
                'city', 'age', 'plan', 'last_active_date', 'total_spent',
                'registration_date', 'updated_at',
            ]
            rows: List[Dict[str, Any]] = []
            count = 0
            for row in results:
                # 13 cols expected: 12 customer attrs + total_count
                if len(row) != len(columns) + 1:
                    continue
                rows.append(dict(zip(columns, row[:-1])))
                # COUNT(*) OVER () is the same value on every row; last
                # one wins, which is fine.
                try:
                    count = int(row[-1])
                except (ValueError, TypeError):
                    pass

            # Empty segment: COUNT(*) OVER () with zero matches returns
            # zero rows, so `count` stays 0 and `rows` stays []. That's
            # the correct preview shape for the FE.
            return {'count': count, 'rows': rows}
        except Exception as e:
            self.logger.error(f"Segment preview query failed: {e}")
            raise

    async def _execute_query_preview(self, sql_query: str, limit: int = 5) -> List[Dict[str, Any]]:
        """Execute query with LIMIT to get preview results."""
        try:
            # Fix SQL query to use fully qualified table names
            sql_query = self._fix_sql_query(sql_query)

            # Clamp the limit before composing — sql_query is the validated
            # SELECT-only segment SQL, not user-controlled text.
            safe_limit = max(1, min(int(limit or 5), 1000))
            preview_query = f"{sql_query} LIMIT {safe_limit}"  # nosec B608
            
            # Execute query using Athena
            results = await self._execute_athena_query(preview_query)
            
            if results:
                # Get column names from the query
                columns = self._extract_column_names_from_query(sql_query)
                
                # Convert to list of dictionaries
                preview_data = []
                for row in results:
                    if len(row) == len(columns):
                        preview_data.append(dict(zip(columns, row)))
                
                return preview_data
            else:
                return []
                
        except Exception as e:
            self.logger.error(f"Failed to execute preview query: {e}")
            raise e
    
    def _extract_column_names_from_query(self, sql_query: str) -> List[str]:
        """Extract column names from SELECT query."""
        # Default customer table columns (must match CSV schema)
        default_columns = ['customer_id', 'email', 'first_name', 'last_name', 'gender', 'city', 'age', 'plan', 'last_active_date', 'total_spent', 'registration_date']
        
        try:
            query_upper = sql_query.upper()
            select_start = query_upper.find('SELECT') + 6
            from_start = query_upper.find('FROM')
            
            if select_start > 5 and from_start > select_start:
                select_clause = sql_query[select_start:from_start].strip()
                
                if select_clause == '*':
                    return default_columns
                else:
                    # Parse column names (simplified)
                    columns = [col.strip().split(' AS ')[-1].split('.')[-1] for col in select_clause.split(',')]
                    return [col.strip() for col in columns if col.strip()]
        except Exception as e:
            self.logger.warning(f"Failed to extract column names: {e}")
        
        return default_columns
    
    @tool
    async def update_segment(self, segment_id: str, updates: dict) -> dict:
        """
        Update existing segment configuration.
        
        Args:
            segment_id: Segment ID to update
            updates: Dictionary of fields to update (name, description, sql_query)
            
        Returns:
            Update result with modified segment data
        """
        start_time = datetime.now()
        
        try:
            self.logger.info(f"Updating segment: {segment_id}")
            
            if not self.segments_table:
                return self.create_response(
                    success=False,
                    data={'error': 'Segments table not available'},
                    message="Segment storage is not available. Please check DynamoDB configuration.",
                    tool_name='update_segment'
                )
            
            # Validate updates
            allowed_fields = ['name', 'description', 'sql_query']
            invalid_fields = [field for field in updates.keys() if field not in allowed_fields]
            
            if invalid_fields:
                return self.create_response(
                    success=False,
                    data={'error': 'Invalid update fields', 'invalid_fields': invalid_fields},
                    message=f"Invalid fields: {', '.join(invalid_fields)}. Allowed: {', '.join(allowed_fields)}",
                    tool_name='update_segment'
                )
            
            # Validate SQL query if being updated
            if 'sql_query' in updates:
                validation_result = await self._validate_sql_query(updates['sql_query'])
                if not validation_result['valid']:
                    return self.create_response(
                        success=False,
                        data={'validation_errors': validation_result['errors']},
                        message=f"SQL query validation failed: {validation_result['message']}",
                        tool_name='update_segment'
                    )
            
            # Build update expression - always update updated_date
            update_expression = "SET updated_date = :updated_date"
            expression_values = {':updated_date': datetime.utcnow().isoformat()}
            
            for field, value in updates.items():
                if value is not None:
                    update_expression += f", {field} = :{field}"
                    expression_values[f':{field}'] = value
                else:
                    # Remove field if value is None
                    update_expression += f" REMOVE {field}"
            
            # If SQL query is updated, reset status to DRAFT and clear results
            if 'sql_query' in updates:
                update_expression += ", #status = :draft_status REMOVE athena_query_execution_id, member_count"
                expression_values[':draft_status'] = SegmentStatus.DRAFT.value
            
            # Update segment in DynamoDB
            try:
                response = self.segments_table.update_item(
                    Key={'segment_id': segment_id},
                    UpdateExpression=update_expression,
                    ExpressionAttributeNames={'#status': 'status'} if 'sql_query' in updates else {},
                    ExpressionAttributeValues=expression_values,
                    ReturnValues='ALL_NEW',
                    ConditionExpression='attribute_exists(segment_id)'
                )
                
                updated_segment_item = response['Attributes']
                updated_segment = Segment.from_dynamodb_item(updated_segment_item)

                # Rename: fan out the new name to every membership row
                # so the customer panel stops showing the old name.
                # Skipped if SQL also changed (status reset to DRAFT and
                # the next run will rewrite memberships from scratch).
                if (
                    'name' in updates
                    and 'sql_query' not in updates
                    and self.membership_store
                ):
                    try:
                        self.membership_store.rename_segment(
                            segment_id=segment_id,
                            new_name=updates['name'],
                        )
                    except Exception as e:
                        self.logger.warning(
                            f"membership rename failed for segment {segment_id}: {e}"
                        )

                execution_time = int((datetime.now() - start_time).total_seconds() * 1000)
                
                return self.create_response(
                    success=True,
                    data={
                        'segment_id': segment_id,
                        'updated_fields': list(updates.keys()),
                        'segment': {
                            'name': updated_segment.name,
                            'description': updated_segment.description,
                            'sql_query': updated_segment.sql_query,
                            'status': updated_segment.status,
                            'updated_date': updated_segment.updated_date
                        }
                    },
                    message=f"Segment '{segment_id}' updated successfully. Modified: {', '.join(updates.keys())}" + (" Status reset to DRAFT due to query change." if 'sql_query' in updates else ""),
                    tool_name='update_segment',
                    execution_time_ms=execution_time,
                    confidence_score=0.95,
                    next_actions=[
                        "Run segment query" if 'sql_query' in updates else "View updated segment details",
                        "Continue segment configuration",
                        "Use segment in campaign" if updated_segment.status == SegmentStatus.READY.value else "Execute segment query"
                    ],
                    ui_field=segment_ui(NavAction.UPDATED, segment_id)
                )
                
            except ClientError as e:
                if e.response['Error']['Code'] == 'ConditionalCheckFailedException':
                    return self.create_response(
                        success=False,
                        data={'error': 'Segment not found'},
                        message=f"Segment with ID '{segment_id}' does not exist",
                        tool_name='update_segment'
                    )
                else:
                    raise e
                    
        except Exception as e:
            return self.handle_error(e, 'update_segment', f"update segment '{segment_id}'")
    
    @tool
    async def delete_segment(self, segment_id: str) -> dict:
        """
        Delete segment (soft delete by updating status to 'deleted').
        
        Args:
            segment_id: Segment ID to delete
            
        Returns:
            Deletion result with safety checks
        """
        start_time = datetime.now()
        
        try:
            self.logger.info(f"Deleting segment: {segment_id}")
            
            if not self.segments_table:
                return self.create_response(
                    success=False,
                    data={'error': 'Segments table not available'},
                    message="Segment storage is not available. Please check DynamoDB configuration.",
                    tool_name='delete_segment'
                )
            
            # Soft delete by updating status to 'deleted'
            try:
                response = self.segments_table.update_item(
                    Key={'segment_id': segment_id},
                    UpdateExpression="SET #status = :status, updated_date = :updated_date",
                    ExpressionAttributeNames={'#status': 'status'},
                    ExpressionAttributeValues={
                        ':status': SegmentStatus.DELETED.value,
                        ':updated_date': datetime.utcnow().isoformat(),
                        ':deleted_status': SegmentStatus.DELETED.value
                    },
                    ReturnValues='ALL_NEW',
                    ConditionExpression='attribute_exists(segment_id) AND #status <> :deleted_status'
                )

                # Drop membership rows so the customer panel stops showing
                # this segment. Best-effort; the resolver also filters
                # rows whose segment is `deleted`.
                if self.membership_store:
                    try:
                        self.membership_store.delete_membership_for_segment(segment_id)
                    except Exception as e:
                        self.logger.warning(
                            f"membership cleanup failed for deleted segment {segment_id}: {e}"
                        )

                # Drop the EDA cache row too — the segment is gone, and the
                # cache resolver's 404-on-deleted-segment falls out of this
                # delete (and from the resolver's status filter).
                if getattr(self, "eda_cache_store", None):
                    try:
                        self.eda_cache_store.delete(segment_id)
                    except Exception as e:
                        self.logger.warning(
                            f"EDA cache cleanup failed for deleted segment {segment_id}: {e}"
                        )

                execution_time = int((datetime.now() - start_time).total_seconds() * 1000)
                
                return self.create_response(
                    success=True,
                    data={
                        'segment_id': segment_id,
                        'status': SegmentStatus.DELETED.value,
                        'updated_date': response['Attributes'].get('updated_date')
                    },
                    message=f"Segment '{segment_id}' deleted successfully (soft delete)",
                    tool_name='delete_segment',
                    execution_time_ms=execution_time,
                    confidence_score=1.0,
                    next_actions=[
                        "List remaining segments",
                        "Create new segment",
                        "Restore segment if needed"
                    ],
                    ui_field=segment_ui(NavAction.DELETED, segment_id)
                )
                
            except ClientError as e:
                if e.response['Error']['Code'] == 'ConditionalCheckFailedException':
                    return self.create_response(
                        success=False,
                        data={'error': 'Segment not found or already deleted'},
                        message=f"Segment with ID '{segment_id}' does not exist or is already deleted",
                        tool_name='delete_segment'
                    )
                else:
                    raise e
                    
        except Exception as e:
            return self.handle_error(e, 'delete_segment', f"delete segment '{segment_id}'")
    
    # ==================== BATCH PROCESSING HELPER METHODS ====================
    
    async def _execute_segment_athena_query(self, sql_query: str, segment_id: str) -> Dict[str, Any]:
        """Execute the segment query and return its customer_ids.

        Wraps the user's SQL in ``SELECT customer_id FROM (<sql>)`` and
        streams the rows back via paginated get_query_results — no
        UNLOAD, no parquet, no S3 round-trip on the membership path.
        Membership rows live in CustomerSegmentMembershipTable
        (step 13.2). The hourly refresh Lambda runs the same shape of
        query off-band (step 13.5).

        Returns:
            ``{'success': True, 'customer_ids': [...], 'member_count': N,
               'query_execution_id': str, 'execution_time_seconds': float,
               'data_scanned_bytes': int}`` on success, or
            ``{'success': False, 'error': str, ...}`` on failure.
        """
        try:
            if not hasattr(self, 'athena_client') or not self.athena_client:
                raise Exception("Athena client not available")

            # sql_query is the agent-built segment SQL, validated as
            # SELECT-only by _validate_sql_query. Structural wrap, not
            # user-input interpolation.
            select_query = f"SELECT customer_id FROM ({sql_query}) AS segment_results"  # nosec B608

            self.logger.info(f"Executing segment SELECT for {segment_id}")
            self.logger.debug(f"User query: {sql_query}")

            response = self.athena_client.start_query_execution(
                QueryString=select_query,
                QueryExecutionContext={'Database': self.athena_database},
                ResultConfiguration={
                    'OutputLocation': f"{self.athena_output_location}query-results/"
                },
                WorkGroup=self.athena_workgroup,
            )

            query_execution_id = response['QueryExecutionId']
            self.logger.info(f"Started Athena query: {query_execution_id}")

            max_wait_time = 120
            wait_interval = 3
            elapsed_time = 0

            while elapsed_time < max_wait_time:
                status_response = self.athena_client.get_query_execution(
                    QueryExecutionId=query_execution_id
                )
                status = status_response['QueryExecution']['Status']['State']

                if status == 'SUCCEEDED':
                    statistics = status_response['QueryExecution'].get('Statistics', {})
                    execution_time_seconds = statistics.get('EngineExecutionTimeInMillis', 0) / 1000
                    data_scanned_bytes = statistics.get('DataScannedInBytes', 0)

                    customer_ids: List[str] = []
                    paginator = self.athena_client.get_paginator('get_query_results')
                    first_page = True
                    for page in paginator.paginate(QueryExecutionId=query_execution_id):
                        rows = page.get('ResultSet', {}).get('Rows') or []
                        # First row of the first page is the column-name header.
                        if first_page:
                            rows = rows[1:]
                            first_page = False
                        for row in rows:
                            data = row.get('Data') or []
                            if not data:
                                continue
                            cid = data[0].get('VarCharValue')
                            if cid:
                                customer_ids.append(cid)

                    self.logger.info(
                        f"Segment {segment_id} returned {len(customer_ids)} customer_ids"
                    )

                    return {
                        'success': True,
                        'query_execution_id': query_execution_id,
                        'customer_ids': customer_ids,
                        'member_count': len(customer_ids),
                        'execution_time_seconds': execution_time_seconds,
                        'data_scanned_bytes': data_scanned_bytes,
                    }

                if status in ['FAILED', 'CANCELLED']:
                    error_reason = status_response['QueryExecution']['Status'].get(
                        'StateChangeReason', 'Unknown error'
                    )
                    if 'customer_id' in error_reason.lower() or 'column' in error_reason.lower():
                        error_reason += " (Hint: Your query must return a 'customer_id' column)"
                    return {
                        'success': False,
                        'error': f"Athena query {status.lower()}: {error_reason}",
                        'query_execution_id': query_execution_id,
                    }

                await asyncio.sleep(wait_interval)
                elapsed_time += wait_interval

            return {
                'success': False,
                'error': f"Athena query timed out after {max_wait_time} seconds",
                'query_execution_id': query_execution_id,
            }

        except Exception as e:
            self.logger.error(f"Failed to execute segment Athena query: {e}")
            return {
                'success': False,
                'error': str(e),
                'query_execution_id': None,
            }
    
    async def _check_athena_query_status(self, query_execution_id: str) -> Dict[str, Any]:
        """Check the status of an Athena query execution."""
        try:
            if not hasattr(self, 'athena_client') or not self.athena_client:
                return {'status': 'UNKNOWN', 'error': 'Athena client not available'}
            
            response = self.athena_client.get_query_execution(
                QueryExecutionId=query_execution_id
            )
            
            status = response['QueryExecution']['Status']['State']
            
            if status == 'SUCCEEDED':
                # Try to get row count
                try:
                    results_response = self.athena_client.get_query_results(
                        QueryExecutionId=query_execution_id
                    )
                    row_count = len(results_response.get('ResultSet', {}).get('Rows', [])) - 1  # Subtract header
                except Exception:
                    row_count = 0

                return {
                    'status': status,
                    'row_count': row_count,
                }
            elif status in ['FAILED', 'CANCELLED']:
                error_reason = response['QueryExecution']['Status'].get('StateChangeReason', 'Unknown error')
                return {
                    'status': status,
                    'error': error_reason
                }
            else:
                return {'status': status}
                
        except Exception as e:
            self.logger.error(f"Failed to check Athena query status: {e}")
            return {'status': 'UNKNOWN', 'error': str(e)}
    
    def _group_segments_by_status(self, segments: List[Dict[str, Any]]) -> Dict[str, int]:
        """Group segments by status for summary statistics."""
        status_counts = {}
        for segment in segments:
            status = segment.get('status', 'unknown')
            status_counts[status] = status_counts.get(status, 0) + 1
        return status_counts

    # ==================== MEMBERSHIP HELPERS ====================

    def _sync_membership_after_run(
        self, *, segment_id: str, segment_name: str, customer_ids: List[str]
    ) -> None:
        """Snapshot-replace membership rows from a fresh segment query.

        Called after ``run_segment_query`` succeeds — covers create
        (auto_execute), refresh, and update-then-rerun. The hourly
        refresh Lambda (step 13.5) takes a different path: it diffs
        instead of replacing, since most refreshes touch <1% of rows.

        Membership DDB is now authoritative for the recipient list
        (parquet was deleted in step 13.4), so a failure here means
        the segment row is READY but the membership table is empty.
        We log loudly; a manual or hourly refresh re-seeds it.

        Also bumps ``last_membership_change`` so the EDA staleness
        check picks up the new generation.
        """
        if not self.membership_store:
            self.logger.warning(
                "membership store unavailable; skipping membership sync"
            )
            return
        try:
            self.membership_store.replace_membership(
                segment_id=segment_id,
                segment_name=segment_name,
                customer_ids=customer_ids,
            )
            now = datetime.utcnow().isoformat()
            self.segments_table.update_item(
                Key={'segment_id': segment_id},
                UpdateExpression=(
                    "SET last_membership_change = :t, member_count = :c"
                ),
                ExpressionAttributeValues={
                    ':t': now,
                    ':c': len(customer_ids),
                },
            )
        except Exception as e:
            self.logger.error(
                f"membership sync failed for segment {segment_id} — "
                f"segment is READY but recipient list may be empty; "
                f"hourly refresh will retry: {e}"
            )

    async def _lookup_customer_id_by_email(self, email: str) -> Optional[str]:
        """Resolve customer_id from email via Athena (Iceberg).

        Used by delete_customer to find the membership rows to drop.
        Returns None if the customer can't be found — the caller
        should treat that as "no membership rows to clean up".
        """
        if not self.athena_client:
            return None
        sql = (
            f"SELECT customer_id FROM {self.customers_table_qualified} "
            f"WHERE email = ? LIMIT 1"
        )
        resp = self.athena_client.start_query_execution(
            QueryString=sql,
            QueryExecutionContext={'Database': self.athena_database},
            ResultConfiguration={'OutputLocation': self.athena_output_location},
            WorkGroup=self.athena_workgroup,
            ExecutionParameters=[email],
        )
        qid = resp['QueryExecutionId']
        for _ in range(15):  # ~30s cap
            status = self.athena_client.get_query_execution(
                QueryExecutionId=qid,
            )['QueryExecution']['Status']['State']
            if status == 'SUCCEEDED':
                rows = self.athena_client.get_query_results(
                    QueryExecutionId=qid,
                ).get('ResultSet', {}).get('Rows', [])
                if len(rows) > 1:
                    cell = rows[1]['Data'][0].get('VarCharValue')
                    return cell or None
                return None
            if status in ('FAILED', 'CANCELLED'):
                return None
            await asyncio.sleep(2)
        return None

    @tool
    async def find_segments_for_customer(self, customer_id: str) -> dict:
        """Return every READY segment a customer currently belongs to.

        One DDB Query against the membership table, joined against the
        segments table for status / member_count. Drafts and deleted
        segments are filtered out — the join's job is to surface only
        what's actually live.
        """
        start_time = datetime.now()
        try:
            if not self.membership_store:
                return self.create_response(
                    success=False,
                    data={'error': 'Membership store not available'},
                    message="Customer-segment membership index is not configured.",
                    tool_name='find_segments_for_customer',
                )

            rows = self.membership_store.query_segments_for_customer(customer_id)
            if not rows:
                execution_time = int((datetime.now() - start_time).total_seconds() * 1000)
                return self.create_response(
                    success=True,
                    data={'customer_id': customer_id, 'segments': [], 'count': 0},
                    message=f"Customer '{customer_id}' is not a member of any segment.",
                    tool_name='find_segments_for_customer',
                    execution_time_ms=execution_time,
                )

            segment_ids = sorted({r['segment_id'] for r in rows if r.get('segment_id')})
            meta_by_id: Dict[str, Dict[str, Any]] = {}
            for i in range(0, len(segment_ids), 100):
                chunk = segment_ids[i:i + 100]
                resp = self.dynamodb.batch_get_item(
                    RequestItems={
                        self.segments_table_name: {
                            'Keys': [{'segment_id': sid} for sid in chunk],
                            'ProjectionExpression': '#sid, #n, description, member_count, #s',
                            'ExpressionAttributeNames': {
                                '#sid': 'segment_id',
                                '#n': 'name',
                                '#s': 'status',
                            },
                        }
                    }
                )
                for item in resp.get('Responses', {}).get(self.segments_table_name, []):
                    meta_by_id[item['segment_id']] = item

            out: List[Dict[str, Any]] = []
            for r in rows:
                sid = r.get('segment_id')
                if not sid:
                    continue
                meta = meta_by_id.get(sid) or {}
                status = meta.get('status')
                if status and status != SegmentStatus.READY.value:
                    continue
                out.append({
                    'segment_id': sid,
                    'segment_name': meta.get('name') or r.get('segment_name'),
                    'description': meta.get('description'),
                    'member_count': meta.get('member_count'),
                    'status': status,
                    'added_at': r.get('added_at'),
                })
            out.sort(key=lambda s: s.get('added_at') or '', reverse=True)

            execution_time = int((datetime.now() - start_time).total_seconds() * 1000)
            return self.create_response(
                success=True,
                data={'customer_id': customer_id, 'segments': out, 'count': len(out)},
                message=f"Customer '{customer_id}' is a member of {len(out)} segment(s).",
                tool_name='find_segments_for_customer',
                execution_time_ms=execution_time,
            )
        except Exception as e:
            return self.handle_error(
                e, 'find_segments_for_customer',
                f"find segments for customer '{customer_id}'",
            )

    async def segment_membership_overlap(
        self, segment_ids: List[str]
    ) -> dict:
        """Return pairwise + total intersection counts for ≤6 segments.

        For each segment_id, GSI Query the membership table for the
        customer_id set, then intersect in Python. Caps at 6 segments
        to keep the work bounded — the analytics agent can chunk
        bigger requests.
        """
        start_time = datetime.now()
        try:
            if not self.membership_store:
                return self.create_response(
                    success=False,
                    data={'error': 'Membership store not available'},
                    message="Customer-segment membership index is not configured.",
                    tool_name='segment_membership_overlap',
                )
            unique_ids = list(dict.fromkeys(segment_ids or []))
            if not unique_ids:
                return self.create_response(
                    success=False,
                    data={'error': 'No segment_ids provided'},
                    message="Pass at least one segment_id.",
                    tool_name='segment_membership_overlap',
                )
            if len(unique_ids) > 6:
                return self.create_response(
                    success=False,
                    data={'error': 'Too many segments', 'limit': 6},
                    message="segment_membership_overlap accepts at most 6 segment_ids.",
                    tool_name='segment_membership_overlap',
                )

            sets: Dict[str, set] = {}
            for sid in unique_ids:
                sets[sid] = set(
                    self.membership_store.query_customers_for_segment(sid)
                )

            sizes = {sid: len(s) for sid, s in sets.items()}
            pairwise: List[Dict[str, Any]] = []
            for i in range(len(unique_ids)):
                for j in range(i + 1, len(unique_ids)):
                    a, b = unique_ids[i], unique_ids[j]
                    inter = len(sets[a] & sets[b])
                    union = len(sets[a] | sets[b])
                    pairwise.append({
                        'a': a,
                        'b': b,
                        'intersection': inter,
                        'union': union,
                        'jaccard': (inter / union) if union else 0.0,
                    })

            total_intersection = (
                len(set.intersection(*sets.values())) if len(sets) > 1 else sizes.get(unique_ids[0], 0)
            )
            total_union = len(set.union(*sets.values())) if sets else 0

            execution_time = int((datetime.now() - start_time).total_seconds() * 1000)
            return self.create_response(
                success=True,
                data={
                    'segment_sizes': sizes,
                    'pairwise': pairwise,
                    'total_intersection': total_intersection,
                    'total_union': total_union,
                },
                message=(
                    f"Overlap across {len(unique_ids)} segment(s): "
                    f"{total_intersection} customers in all, {total_union} in union."
                ),
                tool_name='segment_membership_overlap',
                execution_time_ms=execution_time,
            )
        except Exception as e:
            return self.handle_error(
                e, 'segment_membership_overlap',
                f"compute overlap across {segment_ids}",
            )
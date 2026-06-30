"""
Analytics Skill for SES Analytics Pipeline Integration.

Simple skill that uses LLM to convert natural language to SQL queries for Athena.
"""

import structlog
from typing import Dict, List, Any, Optional
from datetime import datetime, timedelta
import boto3
import json
import os
import asyncio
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

logger = structlog.get_logger(__name__)


# Read-only Athena prefixes the agent is allowed to run. WITH lets
# CTE-shaped analytics queries (cohort, percentile) through; the others
# stay the conservative SELECT-only set.
_ALLOWED_SQL_PREFIXES = ("SELECT", "WITH")


def _validate_read_only_sql(sql_query: str) -> Optional[str]:
    """Return an error string when the query isn't safe to run, else None.

    Two checks:
    1. First SQL token (after stripping leading whitespace + comments)
       must be SELECT or WITH — keeps writes / DDL out.
    2. No unquoted semicolons — blocks statement stacking like
       ``SELECT 1; DROP TABLE x``.
    """
    body = _strip_sql_prologue(sql_query)
    upper = body.upper()
    if not any(upper.startswith(p) for p in _ALLOWED_SQL_PREFIXES):
        return f"Only {' / '.join(_ALLOWED_SQL_PREFIXES)} queries are permitted."
    if _has_unquoted_semicolon(sql_query):
        return "Multiple SQL statements are not allowed (unquoted ';' detected)."
    return None


def _strip_sql_prologue(sql: str) -> str:
    """Strip leading whitespace + line/block comments before the first token."""
    s = sql.lstrip()
    while True:
        if s.startswith("--"):
            nl = s.find("\n")
            s = "" if nl == -1 else s[nl + 1:].lstrip()
        elif s.startswith("/*"):
            end = s.find("*/")
            s = "" if end == -1 else s[end + 2:].lstrip()
        else:
            return s


def _has_unquoted_semicolon(sql: str) -> bool:
    """True iff the query contains a `;` outside string literals.

    Trailing whitespace + a single trailing `;` are tolerated — many
    callers paste queries with one terminator. Any `;` that isn't the
    last non-whitespace character is rejected.
    """
    in_single = False
    in_double = False
    last_idx = len(sql.rstrip().rstrip(';'))
    for i, ch in enumerate(sql):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == ';' and not in_single and not in_double and i < last_idx:
            return True
    return False


class AnalyticsSkill(BaseSkill):
    """
    Simple skill for converting natural language to SQL queries for SES analytics.
    Uses LLM to generate SQL based on actual schema from sample events.
    """
    
    def __init__(self):
        super().__init__(
            skill_name="AnalyticsSkill",
            description="Natural language to SQL conversion for SES analytics using LLM"
        )
        
        # Configuration from environment variables
        self.analytics_database = os.getenv('SesGlueDatabaseName', 'ses_analytics_db_dev')
        self.athena_workgroup = os.getenv('SesAthenaWorkGroupName', 'ses-analytics-wg-dev')
        self.athena_results_bucket = os.getenv('SesAthenaResultsBucketName', '')
        self.athena_output_location = f"s3://{self.athena_results_bucket}/query-results/"
        
        # Query safety configuration
        self.max_scan_bytes = int(os.getenv('MAX_ATHENA_SCAN_BYTES', '1073741824'))  # 1GB default
        self.query_timeout_seconds = int(os.getenv('ATHENA_QUERY_TIMEOUT', '300'))  # 5 minutes default
        
        # Initialize AWS clients
        try:
            self.athena_client = self.get_aws_client('athena')
            self.logger.info("Athena client initialized successfully")
        except Exception as e:
            self.logger.error(f"Failed to initialize Athena client: {e}")
            self.athena_client = None
        
        # Cache for schema information
        self._schema_cache = None
        self._sample_events_cache = None
        # Discovered enum values + partition formats — populated on init.
        # These pin the actual stored representations (e.g. eventtype
        # 'Delivery' vs 'delivery', year '2026' string vs 2026 int) so
        # the LLM doesn't have to guess and re-try.
        self._enum_values_cache: Dict[str, List[str]] = {}
        self._partition_examples_cache: List[Dict[str, Any]] = []
        
        self.logger.info(f"AnalyticsSkill initialized with:")
        self.logger.info(f"  - Analytics database: {self.analytics_database}")
        self.logger.info(f"  - Athena workgroup: {self.athena_workgroup}")
        self.logger.info(f"  - Results bucket: {self.athena_results_bucket}")
    
    async def initialize_skill(self) -> None:
        """Initialize skill-specific resources and configurations."""
        try:
            self.logger.info("🚀 Starting AnalyticsSkill initialization...")
            
            # Ensure Athena client is available
            if self.athena_client is None:
                try:
                    self.athena_client = self.get_aws_client('athena')
                    self.logger.info("✅ Athena client initialized successfully")
                except Exception as e:
                    self.logger.error(f"❌ Failed to initialize Athena client: {e}")
                    self.athena_client = None
            
            # Load schema and sample events
            await self._load_schema_and_samples()
            
            self.logger.info("🎯 AnalyticsSkill initialization complete")
            
        except Exception as e:
            self.logger.error(f"❌ Failed to initialize AnalyticsSkill: {e}")
    
    def get_tool_list(self) -> List[str]:
        """Get list of available tools for this skill."""
        return [
            'get_schema_info',          # Get schema information for SQL generation
            'execute_sql_query'         # Execute a pre-generated SQL query
        ]
    
    # ==================== MAIN TOOLS ====================
    
    @tool
    async def execute_sql_query(self, sql_query: str) -> dict:
        """
        Execute a pre-generated SQL query against the SES analytics database.
        
        Args:
            sql_query: Valid SQL query to execute
            
        Returns:
            Query execution results
        """
        start_time = datetime.now()
        
        try:
            # Don't log SQL preview — natural-language-to-SQL output may
            # carry user filter values / customer names. Log only metadata.
            sql_op = sql_query.strip().split()[0].upper() if sql_query.strip() else "EMPTY"
            self.logger.info(
                "Executing SQL query: op=%s length=%d",
                sql_op, len(sql_query),
            )
            
            if not self.athena_client:
                return self.create_response(
                    success=False,
                    data={
                        'error': 'Athena client unavailable',
                        'sql_query': sql_query,
                        'troubleshooting': 'The AWS Athena client could not be initialized. Check AWS credentials and permissions.'
                    },
                    message="Athena client not available for query execution",
                    tool_name='execute_sql_query'
                )
            
            # Read-only prefix allowlist + statement-stacking guard.
            # Widened from SELECT-only so the agent can issue CTE
            # (`WITH ... SELECT ...`) queries — common for cohort + percentile
            # math against the campaign_analytics view.
            validation_error = _validate_read_only_sql(sql_query)
            if validation_error is not None:
                return self.create_response(
                    success=False,
                    data={
                        'error': 'Invalid SQL query',
                        'sql_query': sql_query,
                        'troubleshooting': validation_error,
                    },
                    message=validation_error,
                    tool_name='execute_sql_query'
                )
            
            # Execute the query
            execution_result = await self._execute_athena_query(sql_query)
            
            execution_time = int((datetime.now() - start_time).total_seconds() * 1000)
            
            if execution_result['success']:
                return self.create_response(
                    success=True,
                    data={
                        'sql_query': sql_query,
                        'query_results': execution_result['results'],
                        'execution_time_ms': execution_result['execution_time_ms'],
                        'result_count': execution_result['result_count'],
                        'query_execution_id': execution_result['query_execution_id']
                    },
                    message=f"Successfully executed query and returned {execution_result['result_count']} results",
                    tool_name='execute_sql_query',
                    execution_time_ms=execution_time,
                )
            else:
                return self.create_response(
                    success=False,
                    data={
                        'sql_query': sql_query,
                        'execution_error': execution_result['error'],
                        'query_execution_id': execution_result.get('query_execution_id'),
                        'troubleshooting': 'Query execution failed. This could be due to: 1) No data in the specified time range, 2) Athena permissions issues, 3) Invalid SQL syntax, or 4) Infrastructure problems.'
                    },
                    message=f"Query execution failed: {execution_result['error']}",
                    tool_name='execute_sql_query'
                )
                
        except Exception as e:
            return self.handle_error(e, 'execute_sql_query', f"execute SQL query")
    
    @tool
    async def get_schema_info(self) -> dict:
        """
        Get schema information and sample events for the SES analytics table.
        
        Returns:
            Schema information with sample events
        """
        start_time = datetime.now()
        
        try:
            self.logger.info("Getting schema information")
            
            result = await self._get_schema_info()
            
            execution_time = int((datetime.now() - start_time).total_seconds() * 1000)
            
            if result['success']:
                return self.create_response(
                    success=True,
                    data=result['data'],
                    message="Retrieved schema information successfully",
                    tool_name='get_schema_info',
                    execution_time_ms=execution_time,
                )
            else:
                return self.create_response(
                    success=False,
                    data={'error': result['error']},
                    message=f"Failed to get schema info: {result['error']}",
                    tool_name='get_schema_info'
                )
                
        except Exception as e:
            return self.handle_error(e, 'get_schema_info', "get schema information")
    
    # ==================== INTERNAL METHODS ====================
    
    async def _load_schema_and_samples(self) -> None:
        """Load sample events + low-cardinality enums + partition formats.

        Pins the actual stored representations (string-vs-int partitions,
        case of `eventtype`, etc.) into the cache so the schema response
        can show real values instead of forcing the LLM to guess.
        """
        if not self.athena_client:
            return
        try:
            # Identifier interpolation from internal config (CFN-derived
            # database name + hardcoded table); Athena does not accept ?
            # placeholders for identifiers.
            sample_query = (  # nosec B608
                f'SELECT * FROM "{self.analytics_database}"."ses_events_raw" LIMIT 5'
            )
            result = await self._execute_athena_query(sample_query)
            if result.get('success') and result.get('results'):
                self._sample_events_cache = result['results']
                self.logger.info(
                    f"Loaded {len(result['results'])} sample events for schema analysis"
                )
        except Exception as e:
            self.logger.warning(f"Failed to load sample events: {e}")

        # Discover distinct values for low-cardinality enum-like columns
        # so the LLM uses the real casing/spelling. Each query is bounded
        # by LIMIT so cost stays trivial.
        enum_targets = [
            ('ses_events_raw', 'eventtype'),
            ('bounce_analysis', 'bounce_type'),
            ('bounce_analysis', 'bounce_subtype'),
        ]
        for table, column in enum_targets:
            try:
                # Identifiers come from the hardcoded enum_targets tuple
                # above and CFN-derived database name; Athena rejects ?
                # placeholders for identifiers.
                q = (  # nosec B608
                    f'SELECT DISTINCT {column} AS v '
                    f'FROM "{self.analytics_database}"."{table}" '
                    f'WHERE {column} IS NOT NULL LIMIT 50'
                )
                r = await self._execute_athena_query(q)
                if r.get('success') and r.get('results'):
                    values = [
                        row.get('v') for row in r['results']
                        if row.get('v') not in (None, '')
                    ]
                    if values:
                        self._enum_values_cache[f'{table}.{column}'] = values
            except Exception as e:
                self.logger.warning(
                    f"Enum discovery failed for {table}.{column}: {e}"
                )

        # Discover the ACTUAL partition value formatting (string vs int,
        # zero-padded vs not) — this is the single biggest source of
        # guess-and-retry SQL today.
        try:
            # Hardcoded table + columns; database name from CFN.
            q = (  # nosec B608
                f'SELECT DISTINCT year, month, day '
                f'FROM "{self.analytics_database}"."ses_events_raw" '
                f'ORDER BY year DESC, month DESC, day DESC LIMIT 5'
            )
            r = await self._execute_athena_query(q)
            if r.get('success') and r.get('results'):
                self._partition_examples_cache = r['results']
        except Exception as e:
            self.logger.warning(f"Partition discovery failed: {e}")
    
    def _attach_examples(
        self,
        table: str,
        columns: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Annotate each column with up to 3 real example values.

        Pulled from `_sample_events_cache` (raw events) and from
        `_enum_values_cache` (discovered DISTINCTs). The LLM sees the
        actual representation — no guessing 'delivery' vs 'Delivery'.
        """
        # Build a pool of sample rows per table. Only ses_events_raw has
        # stored samples; for the views we rely on enum discovery alone.
        sample_rows = self._sample_events_cache or [] if table == 'ses_events_raw' else []
        annotated: List[Dict[str, Any]] = []
        for col in columns:
            name = col.get('column_name', '')
            seen: List[Any] = []
            # Prefer discovered enum values if we have them.
            enum_key = f'{table}.{name}'
            if enum_key in self._enum_values_cache:
                seen = list(self._enum_values_cache[enum_key])[:5]
            # Otherwise fall back to sample rows.
            if not seen and sample_rows:
                for row in sample_rows:
                    val = row.get(name)
                    if val not in (None, '') and val not in seen:
                        seen.append(val)
                    if len(seen) >= 3:
                        break
            new_col = dict(col)
            if seen:
                new_col['example_values'] = seen
            annotated.append(new_col)
        return annotated

    async def _get_schema_info(self) -> dict:
        """Get comprehensive schema information."""
        try:
            if self._schema_cache:
                return {'success': True, 'data': self._schema_cache}
            
            # SES events schema based on the analytics pipeline structure (static, reliable)
            schema_columns = [
                {'column_name': 'eventtype', 'data_type': 'string', 'description': 'Type of SES event (send, delivery, bounce, complaint, open, click)'},
                {'column_name': 'mail.timestamp', 'data_type': 'string', 'description': 'ISO 8601 timestamp of the event'},
                {'column_name': 'mail.messageId', 'data_type': 'string', 'description': 'Unique message identifier'},
                {'column_name': 'mail.tags.campaign_id[1]', 'data_type': 'string', 'description': 'Campaign ID from SES tags'},
                {'column_name': 'mail.tags.campaign_name[1]', 'data_type': 'string', 'description': 'Campaign name from SES tags'},
                {'column_name': 'mail.destination[1]', 'data_type': 'string', 'description': 'Recipient email address'},
                {'column_name': 'bounce.bounceType', 'data_type': 'string', 'description': 'Type of bounce (Permanent, Transient)'},
                {'column_name': 'bounce.bounceSubType', 'data_type': 'string', 'description': 'Bounce subtype (e.g., General, NoEmail, Suppressed)'},
                {'column_name': 'complaint.complaintFeedbackType', 'data_type': 'string', 'description': 'Type of complaint feedback'},
                {'column_name': 'open.userAgent', 'data_type': 'string', 'description': 'User agent string for open events'},
                {'column_name': 'click.link', 'data_type': 'string', 'description': 'Clicked link URL'},
                {'column_name': 'click.userAgent', 'data_type': 'string', 'description': 'User agent string for click events'}
            ]
            
            # Campaign analytics view columns (pre-aggregated by campaign_id and date)
            campaign_analytics_columns = [
                {'column_name': 'campaign_id', 'data_type': 'string', 'description': 'Unique campaign identifier'},
                {'column_name': 'campaign_name', 'data_type': 'string', 'description': 'Human-readable campaign name'},
                {'column_name': 'date', 'data_type': 'date', 'description': 'Date of the metrics'},
                {'column_name': 'emails_sent', 'data_type': 'bigint', 'description': 'Number of emails sent'},
                {'column_name': 'emails_delivered', 'data_type': 'bigint', 'description': 'Number of emails delivered'},
                {'column_name': 'emails_opened', 'data_type': 'bigint', 'description': 'Number of emails opened'},
                {'column_name': 'emails_clicked', 'data_type': 'bigint', 'description': 'Number of emails clicked'},
                {'column_name': 'hard_bounces', 'data_type': 'bigint', 'description': 'Number of hard bounces'},
                {'column_name': 'soft_bounces', 'data_type': 'bigint', 'description': 'Number of soft bounces'},
                {'column_name': 'total_bounces', 'data_type': 'bigint', 'description': 'Total bounces (hard + soft)'},
                {'column_name': 'complaints', 'data_type': 'bigint', 'description': 'Number of complaints'},
                {'column_name': 'rejects', 'data_type': 'bigint', 'description': 'Number of rejects'},
                {'column_name': 'unique_recipients', 'data_type': 'bigint', 'description': 'Number of unique recipients'},
                {'column_name': 'delivery_rate', 'data_type': 'double', 'description': 'Delivery rate percentage'},
                {'column_name': 'open_rate', 'data_type': 'double', 'description': 'Open rate percentage'},
                {'column_name': 'click_rate', 'data_type': 'double', 'description': 'Click rate percentage'},
                {'column_name': 'bounce_rate', 'data_type': 'double', 'description': 'Bounce rate percentage'},
                {'column_name': 'complaint_rate', 'data_type': 'double', 'description': 'Complaint rate percentage'},
                {'column_name': 'last_activity', 'data_type': 'timestamp', 'description': 'Timestamp of last activity'}
            ]
            
            # Campaign summary view columns (all-time aggregates by campaign_id)
            campaign_summary_columns = [
                {'column_name': 'campaign_id', 'data_type': 'string', 'description': 'Unique campaign identifier'},
                {'column_name': 'campaign_name', 'data_type': 'string', 'description': 'Human-readable campaign name'},
                {'column_name': 'first_send_date', 'data_type': 'date', 'description': 'First send date'},
                {'column_name': 'last_send_date', 'data_type': 'date', 'description': 'Last send date'},
                {'column_name': 'days_active', 'data_type': 'bigint', 'description': 'Number of days campaign was active'},
                {'column_name': 'total_sent', 'data_type': 'bigint', 'description': 'Total emails sent'},
                {'column_name': 'total_delivered', 'data_type': 'bigint', 'description': 'Total emails delivered'},
                {'column_name': 'total_opened', 'data_type': 'bigint', 'description': 'Total emails opened'},
                {'column_name': 'total_clicked', 'data_type': 'bigint', 'description': 'Total emails clicked'},
                {'column_name': 'total_hard_bounces', 'data_type': 'bigint', 'description': 'Total hard bounces'},
                {'column_name': 'total_soft_bounces', 'data_type': 'bigint', 'description': 'Total soft bounces'},
                {'column_name': 'total_bounces', 'data_type': 'bigint', 'description': 'Total bounces'},
                {'column_name': 'total_complaints', 'data_type': 'bigint', 'description': 'Total complaints'},
                {'column_name': 'total_rejects', 'data_type': 'bigint', 'description': 'Total rejects'},
                {'column_name': 'total_unique_recipients', 'data_type': 'bigint', 'description': 'Total unique recipients'},
                {'column_name': 'overall_delivery_rate', 'data_type': 'double', 'description': 'Overall delivery rate percentage'},
                {'column_name': 'overall_open_rate', 'data_type': 'double', 'description': 'Overall open rate percentage'},
                {'column_name': 'overall_click_rate', 'data_type': 'double', 'description': 'Overall click rate percentage'},
                {'column_name': 'overall_bounce_rate', 'data_type': 'double', 'description': 'Overall bounce rate percentage'},
                {'column_name': 'overall_complaint_rate', 'data_type': 'double', 'description': 'Overall complaint rate percentage'},
                {'column_name': 'last_activity', 'data_type': 'timestamp', 'description': 'Timestamp of last activity'}
            ]
            
            # daily_summary: rolled up across all campaigns, one row
            # per date. Backs "daily volume" / "bounce-rate trend" /
            # any platform-wide-over-time question.
            daily_summary_columns = [
                {'column_name': 'date', 'data_type': 'date', 'description': 'Calendar date'},
                {'column_name': 'emails_sent', 'data_type': 'bigint', 'description': 'Emails sent that day across all campaigns'},
                {'column_name': 'emails_delivered', 'data_type': 'bigint', 'description': 'Emails delivered that day'},
                {'column_name': 'emails_opened', 'data_type': 'bigint', 'description': 'Emails opened that day'},
                {'column_name': 'emails_clicked', 'data_type': 'bigint', 'description': 'Emails clicked that day'},
                {'column_name': 'hard_bounces', 'data_type': 'bigint', 'description': 'Permanent bounces that day'},
                {'column_name': 'soft_bounces', 'data_type': 'bigint', 'description': 'Transient bounces that day'},
                {'column_name': 'total_bounces', 'data_type': 'bigint', 'description': 'Total bounces that day'},
                {'column_name': 'complaints', 'data_type': 'bigint', 'description': 'Complaint events that day'},
                {'column_name': 'rejects', 'data_type': 'bigint', 'description': 'Rejected sends that day'},
                {'column_name': 'unique_recipients', 'data_type': 'bigint', 'description': 'Distinct recipient addresses that day'},
                {'column_name': 'delivery_rate', 'data_type': 'double', 'description': 'Delivery rate percentage'},
                {'column_name': 'open_rate', 'data_type': 'double', 'description': 'Open rate percentage'},
                {'column_name': 'click_rate', 'data_type': 'double', 'description': 'Click rate percentage'},
                {'column_name': 'bounce_rate', 'data_type': 'double', 'description': 'Bounce rate percentage'},
            ]

            # bounce_analysis: bounce composition by type + subtype
            # + recipient domain. Drives bounce pies, hard-vs-soft
            # trends, and "top bouncing domains" lists.
            bounce_analysis_columns = [
                {'column_name': 'date', 'data_type': 'date', 'description': 'Calendar date the bounce occurred'},
                {'column_name': 'bounce_type', 'data_type': 'string', 'description': "'Permanent' (hard) / 'Transient' (soft) / 'Undetermined'"},
                {'column_name': 'bounce_subtype', 'data_type': 'string', 'description': 'SES bounce subtype (General, NoEmail, Suppressed, MailboxFull, etc.)'},
                {'column_name': 'recipient_domain', 'data_type': 'string', 'description': 'Lowercased domain of the bounced recipient address'},
                {'column_name': 'bounce_count', 'data_type': 'bigint', 'description': 'Distinct bounced messages with this (date, type, subtype, domain) combination'},
            ]

            schema_info = {
                'database': self.analytics_database,
                'tables': {
                    'ses_events_raw': {
                        'full_name': f'"{self.analytics_database}"."ses_events_raw"',
                        'description': 'Raw SES email events (use for detailed event-level queries)',
                        'columns': self._attach_examples('ses_events_raw', schema_columns),
                        'partition_columns': ['year', 'month', 'day', 'hour'],
                        'partition_examples': self._partition_examples_cache or [],
                    },
                    'campaign_analytics': {
                        'full_name': f'"{self.analytics_database}"."campaign_analytics"',
                        'description': 'Pre-aggregated campaign metrics by campaign_id and date (RECOMMENDED for campaign analytics)',
                        'columns': self._attach_examples('campaign_analytics', campaign_analytics_columns),
                        'partition_columns': []
                    },
                    'campaign_summary': {
                        'full_name': f'"{self.analytics_database}"."campaign_summary"',
                        'description': 'All-time campaign summary by campaign_id (RECOMMENDED for campaign overview)',
                        'columns': self._attach_examples('campaign_summary', campaign_summary_columns),
                        'partition_columns': []
                    },
                    'daily_summary': {
                        'full_name': f'"{self.analytics_database}"."daily_summary"',
                        'description': 'Per-day SES counts + rates across ALL campaigns (RECOMMENDED for cross-campaign volume / health trends)',
                        'columns': self._attach_examples('daily_summary', daily_summary_columns),
                        'partition_columns': []
                    },
                    'bounce_analysis': {
                        'full_name': f'"{self.analytics_database}"."bounce_analysis"',
                        'description': 'Bounce composition (type / subtype / domain) per day (RECOMMENDED for bounce pies + top-bouncing-domains lists)',
                        'columns': self._attach_examples('bounce_analysis', bounce_analysis_columns),
                        'partition_columns': []
                    }
                },
                'sample_events': self._sample_events_cache or [],
                'query_guidelines': [
                    'Each column has `example_values` showing real stored representations — use them verbatim for filter literals (case, quoting, padding). Do NOT guess.',
                    'For ses_events_raw, `partition_examples` shows the exact format of year/month/day/hour values — match it (e.g. zero-padded strings vs ints).',
                    'RECOMMENDED: Use campaign_analytics view for campaign performance queries (pre-aggregated, fast)',
                    'RECOMMENDED: Use campaign_summary view for all-time campaign overview (pre-aggregated, fast)',
                    'RECOMMENDED: Use daily_summary view for cross-campaign volume/health trends ("daily volume last 14 days", "bounce rate trend")',
                    'RECOMMENDED: Use bounce_analysis view for bounce composition (type/subtype/domain breakdowns)',
                    'Use ses_events_raw table only for detailed event-level analysis',
                    'Always filter by campaign_id when querying specific campaigns',
                    'campaign_name is included in campaign_* views for easy identification',
                    'Always include LIMIT clause to prevent expensive queries (max 1000)',
                    'Use DATE filtering for time-based analysis',
                    'Common event types in raw table: send, delivery, bounce, complaint, open, click',
                    f'IMPORTANT: Use double quotes around table/view names: "{self.analytics_database}"."campaign_analytics"'
                ]
            }
            
            self._schema_cache = schema_info
            return {'success': True, 'data': schema_info}
            
        except Exception as e:
            self.logger.error(f"Failed to get schema info: {e}")
            return {'success': False, 'error': f"Schema loading failed: {str(e)}"}
    
    async def _execute_athena_query(self, sql_query: str) -> dict:
        """Execute Athena query with safety controls."""
        try:
            if not self.athena_client:
                return {
                    'success': False,
                    'error': 'Athena client not available',
                    'results': []
                }
            
            self.logger.info("Executing Athena query")
            
            # Start query execution
            execution_config = {
                'QueryString': sql_query,
                'QueryExecutionContext': {'Database': self.analytics_database},
                'ResultConfiguration': {
                    'OutputLocation': self.athena_output_location
                },
                'WorkGroup': self.athena_workgroup
            }
            
            response = self.athena_client.start_query_execution(**execution_config)
            query_execution_id = response['QueryExecutionId']
            
            # Wait for query completion
            start_time = datetime.now()
            
            while True:
                execution_response = self.athena_client.get_query_execution(
                    QueryExecutionId=query_execution_id
                )
                
                status = execution_response['QueryExecution']['Status']['State']
                
                if status == 'SUCCEEDED':
                    break
                elif status in ['FAILED', 'CANCELLED']:
                    error_reason = execution_response['QueryExecution']['Status'].get('StateChangeReason', 'Unknown error')
                    return {
                        'success': False,
                        'error': f"Query {status.lower()}: {error_reason}",
                        'query_execution_id': query_execution_id,
                        'results': []
                    }
                
                # Check timeout
                if (datetime.now() - start_time).total_seconds() > self.query_timeout_seconds:
                    return {
                        'success': False,
                        'error': f"Query timed out after {self.query_timeout_seconds} seconds",
                        'query_execution_id': query_execution_id,
                        'results': []
                    }
                
                await asyncio.sleep(1)
            
            # Get query results
            results_response = self.athena_client.get_query_results(
                QueryExecutionId=query_execution_id,
                MaxResults=1000
            )
            
            # Parse results
            results = []
            if 'ResultSet' in results_response:
                result_set = results_response['ResultSet']
                
                # Get column names - Athena uses 'ColumnInfo' not 'ColumnInfos'
                columns = []
                metadata = result_set.get('ResultSetMetadata', {})
                if 'ColumnInfo' in metadata:
                    columns = [col['Name'] for col in metadata['ColumnInfo']]
                elif 'ColumnInfos' in metadata:
                    # Fallback for older API versions
                    columns = [col['Name'] for col in metadata['ColumnInfos']]
                
                self.logger.info(
                    "Query returned %d rows with %d columns",
                    len(result_set.get('Rows', [])), len(columns),
                )
                
                # Parse data rows (skip header)
                rows = result_set.get('Rows', [])
                for row_idx, row in enumerate(rows[1:]):  # Skip header row
                    row_data = {}
                    for i, col_name in enumerate(columns):
                        if i < len(row['Data']):
                            # Get value from Data dict - Athena returns VarCharValue for all types
                            cell_data = row['Data'][i]
                            # Check if VarCharValue exists, otherwise use empty string
                            value = cell_data.get('VarCharValue') if cell_data else None
                            row_data[col_name] = value if value is not None else ''
                    
                    results.append(row_data)
            
            execution_time = int((datetime.now() - start_time).total_seconds() * 1000)
            
            return {
                'success': True,
                'results': results,
                'query_execution_id': query_execution_id,
                'execution_time_ms': execution_time,
                'result_count': len(results)
            }
            
        except Exception as e:
            self.logger.error(f"Athena query execution error: {e}")
            return {
                'success': False,
                'error': f"Query execution failed: {str(e)}",
                'results': []
            }
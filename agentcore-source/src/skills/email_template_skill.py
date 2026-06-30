"""
Email Template Skill — DDB-backed identity, SES v2 body.

Step 3 of the v2 plan moves template **identity** into DynamoDB
(see [docs/v2/03-template-metadata.md](../../../../docs/v2/03-template-metadata.md)
and `template_metadata_store.py`). Every public method here speaks
`template_id` (a ULID); the SES `TemplateName` primitive is an internal
detail kept on each row's ``ses_template_name`` field.

Dual-write order per the spec:
- create: PutItem DDB → CreateTemplate SES (drift on SES failure)
- update body: UpdateTemplate SES → UpdateItem DDB (drift on DDB failure)
- update metadata only: UpdateItem DDB only
- delete: tombstone DDB → DeleteTemplate SES (drift on SES failure)
"""

from typing import Any, Dict, Iterable, List, Optional
from datetime import datetime
from decimal import Decimal
import re

import boto3
import structlog
from botocore.exceptions import ClientError

try:
    from strands import tool
    STRANDS_AVAILABLE = True
except ImportError:
    def tool(func):
        return func
    STRANDS_AVAILABLE = False

from .base_skill import BaseSkill
from .template_metadata_store import TemplateMetadataStore
from .ui_response_helper import NavAction, template_ui
from . import kb_search
from ..utils.template_helpers import get_available_template_fields

logger = structlog.get_logger(__name__)


class EmailTemplateSkill(BaseSkill):
    """Manage email templates via DDB metadata + SES v2 body."""

    def __init__(self):
        super().__init__(
            skill_name="EmailTemplateSkill",
            description="Email-template metadata in DynamoDB; body in Amazon SES v2"
        )

        try:
            self.ses_client = self.get_aws_client('sesv2')
        except Exception as e:
            self.logger.error(f"Failed to initialize SES v2 client in __init__: {e}")
            self.ses_client = None

        try:
            self.metadata_store = TemplateMetadataStore(
                table_name=self.get_table_name('email_template_metadata'),
                region_name=self.aws_region,
            )
            self.logger.info("Template metadata store initialized")
        except Exception as e:
            self.logger.error(f"Failed to init TemplateMetadataStore: {e}")
            self.metadata_store = None

        self.logger.info("EmailTemplateSkill initialized")

    async def initialize_skill(self) -> None:
        if self.ses_client is None:
            self.ses_client = self.get_aws_client('sesv2')
        if self.metadata_store is None:
            self.metadata_store = TemplateMetadataStore(
                table_name=self.get_table_name('email_template_metadata'),
                region_name=self.aws_region,
            )

    def get_tool_list(self) -> List[str]:
        tools = [
            'create_email_template',
            'list_email_templates',
            'get_email_template',
            'edit_email_template',
            'delete_email_template',
            'preview_email_template',
            'validate_template_html',
            'validate_template_variables',
        ]
        # KB-gated: search_templates only registers when a KB is wired
        # in. See KnowledgeBaseConstruct + AgentCoreConstruct env vars.
        if kb_search.kb_enabled():
            tools.append('search_templates')
        return tools

    def _get_account_id(self) -> str:
        try:
            sts = boto3.client('sts', region_name=self.aws_region)
            return sts.get_caller_identity()['Account']
        except Exception:
            return "unknown"

    # ==================== CREATE ====================

    async def create_email_template(
        self,
        name: str,
        subject: str,
        html_content: str,
        text_content: str = "",
        description: Optional[str] = None,
        category: Optional[str] = None,
        tags: Optional[Iterable[str]] = None,
    ) -> dict:
        """Create a new template — DDB row + SES body."""
        start_time = datetime.now()

        try:
            self.logger.info(f"Creating email template: {name}")

            if not name or not name.strip():
                return self.create_response(
                    success=False,
                    data={'error': 'Template name is required'},
                    message="Template name cannot be empty",
                    tool_name='create_email_template'
                )

            # Validate the user-facing label. The SES TemplateName
            # used downstream is the ULID — guaranteed to be SES-safe —
            # so the human label only needs a sane character set.
            if not re.match(r'^[a-zA-Z0-9 _\-\.]+$', name):
                return self.create_response(
                    success=False,
                    data={'error': 'Invalid template name'},
                    message="Template name can only contain letters, numbers, spaces, hyphens, underscores, and dots",
                    tool_name='create_email_template'
                )

            if not text_content:
                text_content = self._html_to_text(html_content)

            validation_result = await self.validate_template_html(html_content)
            if not validation_result['success']:
                return self.create_response(
                    success=False,
                    data={'validation_errors': validation_result['data']},
                    message=f"HTML validation failed: {validation_result['message']}",
                    tool_name='create_email_template'
                )

            var_error = self._validate_variables_against_schema(
                subject + html_content + text_content,
                tool_name='create_email_template',
            )
            if var_error is not None:
                return var_error

            # Case-insensitive name uniqueness — see Risk 3 in the spec
            # (eventually consistent; rare race accepted for now).
            existing = self.metadata_store.get_by_name_lower(name.lower())
            if existing is not None:
                return self.create_response(
                    success=False,
                    data={
                        'error': 'name_taken',
                        'existing_template_id': existing['template_id'],
                    },
                    message=f"Template name '{name}' is already taken (case-insensitive). Choose a different name.",
                    tool_name='create_email_template',
                    next_actions=["Choose a different template name", "Edit the existing template"]
                )

            template_id = self.metadata_store.new_template_id()

            # DDB first — see "Dual-write + drift" in the spec.
            self.metadata_store.put_new(
                template_id=template_id,
                name=name.strip(),
                ses_template_name=template_id,
                subject=subject,
                description=description,
                category=category,
                tags=tags,
                sync_status='synced',
            )

            try:
                self.ses_client.create_email_template(
                    TemplateName=template_id,
                    TemplateContent={
                        'Subject': subject,
                        'Html': html_content,
                        'Text': text_content,
                    }
                )
            except ClientError as e:
                self.metadata_store.mark_drift(template_id)
                self.logger.error(
                    f"SES create_email_template failed for {template_id}; row marked drift: {e}"
                )
                return self.create_response(
                    success=False,
                    data={
                        'error': 'ses_create_failed',
                        'template_id': template_id,
                        'sync_status': 'drift',
                        'aws_error': e.response['Error']['Code'],
                    },
                    message=f"DDB row written but SES create failed: {e.response['Error'].get('Message', str(e))}. Retry to fix drift.",
                    tool_name='create_email_template'
                )

            execution_time = Decimal(str(int((datetime.now() - start_time).total_seconds() * 1000)))

            return self.create_response(
                success=True,
                data={
                    'template_id': template_id,
                    'name': name,
                    'description': description,
                    'category': category,
                    'tags': list(tags) if tags else None,
                    'subject': subject,
                    'html_length': len(html_content),
                    'text_length': len(text_content),
                    'ses_template_name': template_id,
                    'sync_status': 'synced',
                    'template_arn': f"arn:aws:ses:{self.aws_region}:{self._get_account_id()}:template/{template_id}",
                    'validation_score': validation_result['data'].get('score', 0.8),
                    'personalization_variables': self._extract_variables(html_content + subject),
                },
                message=f"Email template '{name}' created (id {template_id})",
                tool_name='create_email_template',
                execution_time_ms=execution_time,
                next_actions=[
                    "Preview template with sample data",
                    "Test template by sending to yourself",
                    "Use template in email campaign",
                ],
                ui_field=template_ui(NavAction.CREATED, template_id),
            )

        except Exception as e:
            return self.handle_error(e, 'create_email_template', f"create email template '{name}'")

    # ==================== LIST (with adopt-on-read) ====================

    async def list_email_templates(
        self,
        name_contains: Optional[str] = None,
        category: Optional[str] = None,
        tag: Optional[str] = None,
    ) -> dict:
        """List templates from DDB, adopting any SES-direct creations.

        Strict DDB scan only — no per-row SES `get_email_template` call.
        The cached `subject` + `updated_date` columns are sufficient for
        list views; body fetches happen on detail open.

        Optional filters narrow results via DynamoDB FilterExpression
        on the underlying scan (and a re-application to adopt-on-read
        rows so the contract is consistent). NOTE: FilterExpression
        evaluates server-side AFTER scan reads, so RCU is billed on
        the pre-filter rows — this is NOT cheaper than scanning all
        and filtering client-side. The win is fewer tokens back to
        the LLM, not cheaper reads. Don't assume this scales.
        """
        start_time = datetime.now()

        try:
            self.logger.info("Listing email templates from DDB metadata")

            ddb_rows = self.metadata_store.scan_active(
                name_contains=name_contains,
                category=category,
                tag=tag,
            )
            ddb_by_ses = {r['ses_template_name']: r for r in ddb_rows}

            def _matches_filters(row: Dict[str, Any]) -> bool:
                if name_contains and name_contains not in (row.get('name') or ''):
                    return False
                if category and row.get('category') != category:
                    return False
                if tag:
                    row_tags = row.get('tags') or set()
                    if tag not in row_tags:
                        return False
                return True

            # Adopt-on-read: any SES name that DDB doesn't know about
            # gets a fresh metadata row written before we return. Keeps
            # ops out of the orphan-chasing loop.
            adopted_count = 0
            try:
                paginator = self.ses_client.get_paginator('list_email_templates')
                for page in paginator.paginate():
                    for tm in page.get('TemplatesMetadata') or []:
                        ses_name = tm['TemplateName']
                        if ses_name in ddb_by_ses:
                            continue
                        subject = self._safe_fetch_subject(ses_name)
                        row = self.metadata_store.adopt_ses_template(
                            ses_template_name=ses_name,
                            subject=subject,
                        )
                        ddb_by_ses[ses_name] = row
                        # Adopted rows have no category/tags and `name`
                        # defaults to ses_template_name — apply the same
                        # filter so callers see a consistent result.
                        if _matches_filters(row):
                            ddb_rows.append(row)
                            adopted_count += 1
            except Exception as e:
                self.logger.warning(f"Adopt-on-read pass failed (continuing with DDB-only): {e}")

            templates = [self._row_to_list_view(r) for r in ddb_rows]
            templates.sort(key=lambda x: x.get('updated_date') or '', reverse=True)

            execution_time = int((datetime.now() - start_time).total_seconds() * 1000)

            # `listed` (no resource_id) becomes a tab-switch nav_command
            # via nav_command_from_ui_field — opposite of `retrieved`
            # which auto-opens the detail view.
            ui_field = template_ui(NavAction.LISTED)

            return self.create_response(
                success=True,
                data={
                    'templates': templates,
                    'total_count': len(templates),
                    'adopted_count': adopted_count,
                },
                message=f"Found {len(templates)} email templates" + (
                    f" ({adopted_count} adopted from SES)" if adopted_count else ""
                ),
                tool_name='list_email_templates',
                execution_time_ms=execution_time,
                next_actions=[
                    "Preview a specific template",
                    "Create a new template",
                    "Edit an existing template",
                ],
                ui_components={
                    'templates_list': {
                        'columns': ['Name', 'Subject', 'Category', 'Updated', 'Sync'],
                        'data': templates,
                    }
                },
                ui_field=ui_field,
            )

        except Exception as e:
            return self.handle_error(e, 'list_email_templates', "list email templates")

    # ==================== GET ====================

    async def get_email_template(self, template_id: str) -> dict:
        """Return DDB metadata + SES body for one template."""
        start_time = datetime.now()

        try:
            row = self.metadata_store.get(template_id)
            if row is None or row.get('status') == 'deleted':
                return self._not_found('get_email_template', template_id)

            content = self._fetch_ses_content(row['ses_template_name'])

            execution_time = int((datetime.now() - start_time).total_seconds() * 1000)
            return self.create_response(
                success=True,
                data={
                    'template_id': row['template_id'],
                    'name': row.get('name'),
                    'description': row.get('description'),
                    'category': row.get('category'),
                    'tags': sorted(row['tags']) if row.get('tags') else None,
                    'subject': content.get('Subject', ''),
                    'html_content': content.get('Html', ''),
                    'text_content': content.get('Text', ''),
                    'ses_template_name': row['ses_template_name'],
                    'sync_status': row.get('sync_status'),
                    'created_date': row.get('created_date'),
                    'updated_date': row.get('updated_date'),
                },
                message=f"Template '{row.get('name')}' loaded",
                tool_name='get_email_template',
                execution_time_ms=execution_time,
                ui_field=template_ui(NavAction.RETRIEVED, template_id),
            )
        except Exception as e:
            return self.handle_error(e, 'get_email_template', f"get template '{template_id}'")

    # ==================== EDIT ====================

    async def edit_email_template(
        self,
        template_id: str,
        # body fields → SES
        subject: Optional[str] = None,
        html_content: Optional[str] = None,
        text_content: Optional[str] = None,
        # metadata-only fields → DDB
        name: Optional[str] = None,
        description: Optional[str] = None,
        category: Optional[str] = None,
        tags: Optional[Iterable[str]] = None,
    ) -> dict:
        """Edit template body and/or metadata.

        Body fields hit SES (via ``ses_template_name``) then DDB
        refreshes its cached subject. Metadata-only fields touch DDB
        alone — the SES TemplateName never changes (that would need a
        delete+recreate which would break active sends).
        """
        start_time = datetime.now()

        try:
            row = self.metadata_store.get(template_id)
            if row is None or row.get('status') == 'deleted':
                return self._not_found('edit_email_template', template_id)

            body_updates = {
                k: v for k, v in {
                    'subject': subject,
                    'html_content': html_content,
                    'text_content': text_content,
                }.items() if v is not None
            }
            metadata_updates = {
                k: v for k, v in {
                    'name': name,
                    'description': description,
                    'category': category,
                    'tags': tags,
                }.items() if v is not None
            }

            if not body_updates and not metadata_updates:
                return self.create_response(
                    success=False,
                    data={'error': 'No updates provided'},
                    message="At least one field must be provided",
                    tool_name='edit_email_template'
                )

            # ----- name uniqueness (case-insensitive) -----
            if 'name' in metadata_updates:
                new_name = metadata_updates['name']
                clash = self.metadata_store.get_by_name_lower(new_name.lower())
                if clash is not None and clash.get('template_id') != template_id:
                    return self.create_response(
                        success=False,
                        data={'error': 'name_taken', 'existing_template_id': clash['template_id']},
                        message=f"Template name '{new_name}' is already taken (case-insensitive).",
                        tool_name='edit_email_template'
                    )

            # ----- body update path -----
            if body_updates:
                current = self._fetch_ses_content(row['ses_template_name'])
                new_content = {
                    'Subject': body_updates.get('subject', current.get('Subject', '')),
                    'Html': body_updates.get('html_content', current.get('Html', '')),
                    'Text': body_updates.get('text_content', current.get('Text', '')),
                }

                if 'html_content' in body_updates:
                    validation_result = await self.validate_template_html(new_content['Html'])
                    if not validation_result['success']:
                        return self.create_response(
                            success=False,
                            data={'validation_errors': validation_result['data']},
                            message=f"HTML validation failed: {validation_result['message']}",
                            tool_name='edit_email_template'
                        )

                var_error = self._validate_variables_against_schema(
                    new_content['Subject'] + new_content['Html'] + new_content['Text'],
                    tool_name='edit_email_template',
                )
                if var_error is not None:
                    return var_error

                # SES first for body — opposite order from create (see
                # spec). DDB drift is recoverable on next write.
                try:
                    self.ses_client.update_email_template(
                        TemplateName=row['ses_template_name'],
                        TemplateContent=new_content,
                    )
                except ClientError as e:
                    return self.create_response(
                        success=False,
                        data={'error': 'ses_update_failed', 'aws_error': e.response['Error']['Code']},
                        message=f"SES update failed: {e.response['Error'].get('Message', str(e))}",
                        tool_name='edit_email_template'
                    )

                try:
                    self.metadata_store.update_subject_cache(template_id, new_content['Subject'])
                except ClientError as e:
                    self.metadata_store.mark_drift(template_id)
                    self.logger.error(f"DDB subject-cache update failed; row marked drift: {e}")

            # ----- metadata-only path -----
            updated_row = row
            if metadata_updates:
                updated_row = self.metadata_store.update_metadata(
                    template_id=template_id,
                    name=metadata_updates.get('name'),
                    description=metadata_updates.get('description'),
                    category=metadata_updates.get('category'),
                    tags=metadata_updates.get('tags'),
                )

            execution_time = int((datetime.now() - start_time).total_seconds() * 1000)
            return self.create_response(
                success=True,
                data={
                    'template_id': template_id,
                    'updated_body_fields': list(body_updates.keys()),
                    'updated_metadata_fields': list(metadata_updates.keys()),
                    'name': updated_row.get('name'),
                    'subject': updated_row.get('subject'),
                    'sync_status': updated_row.get('sync_status'),
                },
                message=f"Template '{updated_row.get('name')}' updated",
                tool_name='edit_email_template',
                execution_time_ms=execution_time,
                next_actions=["Preview updated template", "Use updated template in campaign"],
                ui_field=template_ui(NavAction.UPDATED, template_id),
            )

        except Exception as e:
            return self.handle_error(e, 'edit_email_template', f"edit template '{template_id}'")

    # ==================== DELETE ====================

    async def delete_email_template(self, template_id: str) -> dict:
        """Soft-delete in DDB → DeleteTemplate in SES (drift on SES failure)."""
        start_time = datetime.now()

        try:
            row = self.metadata_store.get(template_id)
            if row is None:
                return self._not_found('delete_email_template', template_id)

            self.metadata_store.tombstone(template_id)

            try:
                self.ses_client.delete_email_template(
                    TemplateName=row['ses_template_name']
                )
            except ClientError as e:
                code = e.response['Error']['Code']
                if code == 'NotFoundException':
                    # SES already gone — DDB tombstone is the truth
                    self.logger.info(f"SES template {row['ses_template_name']} already deleted")
                else:
                    self.metadata_store.mark_drift(template_id)
                    self.logger.error(f"SES delete failed; row tombstoned with drift: {e}")
                    return self.create_response(
                        success=False,
                        data={
                            'error': 'ses_delete_failed',
                            'template_id': template_id,
                            'sync_status': 'drift',
                            'aws_error': code,
                        },
                        message=f"DDB tombstoned but SES delete failed: {e.response['Error'].get('Message', str(e))}. Retry to fix drift.",
                        tool_name='delete_email_template'
                    )

            execution_time = int((datetime.now() - start_time).total_seconds() * 1000)
            return self.create_response(
                success=True,
                data={'template_id': template_id, 'name': row.get('name'), 'deleted_from_ses': True},
                message=f"Template '{row.get('name')}' deleted",
                tool_name='delete_email_template',
                execution_time_ms=execution_time,
                ui_field=template_ui(NavAction.DELETED, template_id),
            )

        except Exception as e:
            return self.handle_error(e, 'delete_email_template', f"delete template '{template_id}'")

    # ==================== PREVIEW ====================

    async def preview_email_template(
        self, template_id: str, sample_data: Optional[dict] = None
    ) -> dict:
        start_time = datetime.now()

        try:
            row = self.metadata_store.get(template_id)
            if row is None or row.get('status') == 'deleted':
                return self._not_found('preview_email_template', template_id)

            content = self._fetch_ses_content(row['ses_template_name'])

            variables = self._extract_variables(
                content.get('Subject', '') + content.get('Html', '')
            )
            if not sample_data:
                sample_data = self._generate_sample_data(variables)

            rendered_subject = self._render_template(content.get('Subject', ''), sample_data)
            rendered_html = self._render_template(content.get('Html', ''), sample_data)
            rendered_text = self._render_template(content.get('Text', ''), sample_data)

            execution_time = int((datetime.now() - start_time).total_seconds() * 1000)
            return self.create_response(
                success=True,
                data={
                    'template_id': template_id,
                    'name': row.get('name'),
                    'original': {
                        'subject': content.get('Subject', ''),
                        'html_content': content.get('Html', ''),
                        'text_content': content.get('Text', ''),
                    },
                    'rendered': {
                        'subject': rendered_subject,
                        'html_content': rendered_html,
                        'text_content': rendered_text,
                    },
                    'sample_data': sample_data,
                    'personalization_variables': variables,
                },
                message=f"Template '{row.get('name')}' preview generated",
                tool_name='preview_email_template',
                execution_time_ms=execution_time,
                ui_components={
                    'template_preview': {
                        'subject': rendered_subject,
                        'html_content': rendered_html,
                        'variables_used': variables,
                        'sample_data': sample_data,
                    }
                },
            )

        except Exception as e:
            return self.handle_error(e, 'preview_email_template', f"preview template '{template_id}'")

    # ==================== VALIDATE HTML ====================

    async def validate_template_html(self, html_content: str) -> dict:
        """Identity-free HTML validation (unchanged from pre-step-3)."""
        start_time = datetime.now()
        try:
            results: Dict[str, Any] = {
                'score': 1.0,
                'issues': [],
                'warnings': [],
                'is_valid': True,
            }

            if not html_content.strip():
                results['issues'].append("HTML content is empty")
                results['is_valid'] = False
                results['score'] = 0.0

            lower = html_content.lower()
            if '<script>' in lower or '<script ' in lower:
                results['issues'].append("JavaScript is not supported in email clients and will be stripped")
                results['score'] -= 0.3

            if 'background-image' in html_content:
                results['warnings'].append("Background images may not display in all email clients")

            variables = self._extract_variables(html_content)
            if variables:
                results['personalization_variables'] = variables

            execution_time = int((datetime.now() - start_time).total_seconds() * 1000)
            return self.create_response(
                success=results['is_valid'],
                data=results,
                message=f"HTML validation complete: {len(results['issues'])} critical, {len(results['warnings'])} warnings",
                tool_name='validate_template_html',
                execution_time_ms=execution_time,
            )
        except Exception as e:
            return self.handle_error(e, 'validate_template_html', "validate HTML content")

    # ==================== VALIDATE VARIABLES ====================

    async def validate_template_variables(self, template_id: str) -> dict:
        """Resolve `template_id` → SES name, then check variables."""
        start_time = datetime.now()

        try:
            row = self.metadata_store.get(template_id)
            if row is None or row.get('status') == 'deleted':
                return self._not_found('validate_template_variables', template_id)

            content = self._fetch_ses_content(row['ses_template_name'])
            template_variables = self._extract_variables(
                content.get('Subject', '') + content.get('Html', '') + content.get('Text', '')
            )

            if not template_variables:
                execution_time = int((datetime.now() - start_time).total_seconds() * 1000)
                return self.create_response(
                    success=True,
                    data={
                        'template_id': template_id,
                        'name': row.get('name'),
                        'has_variables': False,
                        'validation_result': 'no_variables',
                    },
                    message=f"Template '{row.get('name')}' has no personalization variables",
                    tool_name='validate_template_variables',
                    execution_time_ms=execution_time,
                )

            available_fields = get_available_template_fields()
            valid_variables: List[str] = []
            case_mismatch_variables: List[Dict[str, str]] = []
            invalid_variables: List[str] = []

            for var in template_variables:
                if var in available_fields:
                    valid_variables.append(var)
                else:
                    match = next((f for f in available_fields if f.lower() == var.lower()), None)
                    if match:
                        case_mismatch_variables.append({'template_variable': var, 'correct_field': match})
                    else:
                        invalid_variables.append(var)

            is_valid = len(case_mismatch_variables) == 0
            has_warnings = len(invalid_variables) > 0
            execution_time = int((datetime.now() - start_time).total_seconds() * 1000)

            return self.create_response(
                success=is_valid,
                data={
                    'template_id': template_id,
                    'name': row.get('name'),
                    'has_variables': True,
                    'total_variables': len(template_variables),
                    'valid_variables': valid_variables,
                    'case_mismatch_variables': case_mismatch_variables,
                    'invalid_variables': invalid_variables,
                    'available_fields': available_fields,
                    'validation_result': 'passed' if is_valid and not has_warnings else 'failed' if case_mismatch_variables else 'warnings',
                    'blocks_execution': not is_valid,
                },
                message=self._build_variable_validation_message(
                    row.get('name'), valid_variables, case_mismatch_variables,
                    invalid_variables, available_fields, is_valid, has_warnings,
                ),
                tool_name='validate_template_variables',
                execution_time_ms=execution_time,
                confidence_score=1.0 if is_valid else 0.7,
            )

        except Exception as e:
            return self.handle_error(e, 'validate_template_variables', f"validate variables for '{template_id}'")

    # ==================== HYBRID SEARCH (KB + DDB) ====================

    async def search_templates(
        self,
        query: str,
        category: Optional[str] = None,
        limit: int = 20,
    ) -> dict:
        """
        Free-text / semantic search over email templates (DDB metadata only —
        SES bodies never enter KB).

        Use for natural-language queries like "abandoned cart with discount"
        or "welcome email with login link". For exact-id reads use
        ``get_email_template``; for category/tag filtering with no semantic
        component use ``list_email_templates``.

        Runs KB hybrid retrieve and a DDB substring sweep in parallel — KB
        ranks first; DDB-only ids appended at the tail (KB ingest lag ≤90s).
        """
        from datetime import datetime as _dt
        start_time = _dt.now()
        try:
            query = (query or '').strip()
            if not query:
                return self.create_response(
                    success=False,
                    data={'error': 'Empty query'},
                    message="search_templates requires a non-empty query string.",
                    tool_name='search_templates',
                )

            def _kb_leg() -> List[str]:
                # `category` isn't a KB metadata filter (we'd need to add
                # it to the OSS index), so we filter category client-side
                # after the rows come back from BatchGetItem.
                return kb_search.kb_retrieve_ids('template', query, limit=limit)

            def _ddb_leg() -> List[str]:
                rows = self.metadata_store.scan_active(name_contains=query) or []
                return [r['template_id'] for r in rows[: limit * 2] if r.get('template_id')]

            kb_ids, ddb_ids = kb_search.run_legs_in_parallel(_kb_leg, _ddb_leg)
            merged = kb_search.merge_preserving_order(kb_ids, ddb_ids)[:limit]

            templates: List[Dict[str, Any]] = []
            seen: set = set()
            for tid in merged:
                if tid in seen:
                    continue
                seen.add(tid)
                row = self.metadata_store.get(tid)
                if not row or row.get('status') == 'deleted':
                    continue
                if category and row.get('category') != category:
                    continue
                templates.append(self._row_to_list_view(row))

            execution_time = int((_dt.now() - start_time).total_seconds() * 1000)
            return self.create_response(
                success=True,
                data={
                    'templates': templates,
                    'total_count': len(templates),
                    'query': query,
                    'kb_hit_count': len(kb_ids),
                    'ddb_only_count': len([i for i in ddb_ids if i not in kb_ids]),
                },
                message=(
                    f"Found {len(templates)} template(s) matching '{query}'"
                    + (f" in category '{category}'" if category else '')
                ),
                tool_name='search_templates',
                execution_time_ms=execution_time,
                next_actions=[
                    "Open a specific template",
                    "Refine the search query",
                ],
                ui_components={
                    'templates_list': {
                        'columns': ['Name', 'Subject', 'Category', 'Updated'],
                        'data': templates,
                    },
                },
                ui_field=template_ui(NavAction.LISTED),
            )
        except Exception as e:
            return self.handle_error(e, 'search_templates', f"search templates for '{query}'")

    # ==================== HELPERS ====================

    def _row_to_list_view(self, row: Dict[str, Any]) -> Dict[str, Any]:
        return {
            'template_id': row['template_id'],
            'name': row.get('name'),
            'description': row.get('description'),
            'category': row.get('category'),
            'tags': sorted(row['tags']) if row.get('tags') else None,
            'subject': row.get('subject'),
            'updated_date': row.get('updated_date'),
            'created_date': row.get('created_date'),
            'sync_status': row.get('sync_status'),
        }

    def _fetch_ses_content(self, ses_template_name: str) -> Dict[str, str]:
        try:
            resp = self.ses_client.get_email_template(TemplateName=ses_template_name)
            return resp.get('TemplateContent') or {}
        except ClientError as e:
            if e.response['Error']['Code'] == 'NotFoundException':
                return {}
            raise

    def _safe_fetch_subject(self, ses_template_name: str) -> Optional[str]:
        try:
            content = self._fetch_ses_content(ses_template_name)
            return content.get('Subject')
        except Exception as e:
            self.logger.warning(f"Failed to fetch SES subject for {ses_template_name}: {e}")
            return None

    def _not_found(self, tool_name: str, template_id: str) -> dict:
        return self.create_response(
            success=False,
            data={'error': 'template_not_found', 'template_id': template_id},
            message=f"Template id '{template_id}' not found",
            tool_name=tool_name,
            next_actions=["Use list_email_templates to see available template ids"],
        )

    def _validate_variables_against_schema(
        self, content: str, tool_name: str
    ) -> Optional[dict]:
        template_variables = self._extract_variables(content)
        if not template_variables:
            return None

        available_fields = get_available_template_fields()
        invalid_vars = [v for v in template_variables if v not in available_fields]
        if not invalid_vars:
            return None

        case_mismatches: List[str] = []
        truly_invalid: List[str] = []
        for var in invalid_vars:
            match = next((f for f in available_fields if f.lower() == var.lower()), None)
            if match:
                case_mismatches.append(f"{{{{{var}}}}} → use {{{{{match}}}}}")
            else:
                truly_invalid.append(f"{{{{{var}}}}}")

        error_parts: List[str] = []
        if case_mismatches:
            error_parts.append(f"Case mismatches: {', '.join(case_mismatches)}")
        if truly_invalid:
            error_parts.append(f"Unknown fields: {', '.join(truly_invalid)}")
        error_parts.append(f"Available fields: {', '.join(available_fields)}")

        return self.create_response(
            success=False,
            data={
                'error': 'invalid_template_variables',
                'invalid_variables': invalid_vars,
                'available_fields': available_fields,
            },
            message=f"Template has invalid placeholders. {' | '.join(error_parts)}",
            tool_name=tool_name,
            next_actions=[
                "Fix variable names to match available customer data fields",
                "Use only supported placeholders in your template",
            ],
        )

    def _build_variable_validation_message(
        self,
        template_name: Optional[str],
        valid_variables: List[str],
        case_mismatch_variables: List[Dict[str, str]],
        invalid_variables: List[str],
        available_fields: List[str],
        is_valid: bool,
        has_warnings: bool,
    ) -> str:
        parts: List[str] = []
        if is_valid and not has_warnings:
            parts.append(f"Template '{template_name}' validation passed!")
            parts.append(f"All {len(valid_variables)} personalization variables are valid:")
            for var in valid_variables:
                parts.append(f"  - {{{{{var}}}}}")
        else:
            parts.append(f"Template '{template_name}' validation results:")

        if valid_variables and (case_mismatch_variables or invalid_variables):
            parts.append(f"Valid variables ({len(valid_variables)}):")
            for var in valid_variables:
                parts.append(f"  - {{{{{var}}}}}")

        if case_mismatch_variables:
            parts.append(f"ERRORS - Case mismatches ({len(case_mismatch_variables)}):")
            for mm in case_mismatch_variables:
                parts.append(f"  - {{{{{mm['template_variable']}}}}} should be {{{{{mm['correct_field']}}}}}")

        if invalid_variables:
            parts.append(f"WARNINGS - Unknown variables ({len(invalid_variables)}):")
            for var in invalid_variables:
                parts.append(f"  - {{{{{var}}}}}")

        parts.append(f"Available customer fields: {', '.join(available_fields)}")
        return "\n".join(parts)

    def _extract_variables(self, content: str) -> List[str]:
        return list({m for m in re.findall(r'\{\{(\w+)\}\}', content)})

    def _html_to_text(self, html_content: str) -> str:
        text = re.sub(r'<[^>]+>', '', html_content)
        text = (
            text.replace('&nbsp;', ' ').replace('&amp;', '&')
                .replace('&lt;', '<').replace('&gt;', '>')
        )
        text = re.sub(r'\s+', ' ', text).strip()
        return text

    def _generate_sample_data(self, variables: List[str]) -> Dict[str, str]:
        sample: Dict[str, str] = {}
        for var in variables:
            v = var.lower()
            if 'name' in v or 'first' in v:
                sample[var] = 'John'
            elif 'last' in v or 'surname' in v:
                sample[var] = 'Doe'
            elif 'email' in v:
                sample[var] = 'john.doe@example.com'
            elif 'company' in v:
                sample[var] = 'Acme Corp'
            elif 'product' in v:
                sample[var] = 'Premium Service'
            elif 'discount' in v or 'percent' in v:
                sample[var] = '25%'
            elif 'price' in v or 'amount' in v:
                sample[var] = '$99.99'
            else:
                sample[var] = f'Sample {var}'
        return sample

    def _render_template(self, template_content: str, data: Dict[str, str]) -> str:
        rendered = template_content
        for key, value in data.items():
            rendered = rendered.replace(f'{{{{{key}}}}}', str(value))
        return rendered

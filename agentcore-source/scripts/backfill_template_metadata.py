"""Backfill EmailTemplateMetadataTable from existing SES templates.

For every template in `sesv2.list_email_templates`, write a metadata
row with a fresh ULID and the existing SES name preserved as
``ses_template_name`` + ``name``. Idempotent — re-running picks up any
SES-direct creations that happened between deploys (same logic as the
adopt-on-read path in the skill, but bulk and run by ops).

Usage::

    python agentcore-source/scripts/backfill_template_metadata.py
    # or
    make backfill-templates

The table name is resolved from the CloudFormation export
``EmailMarketingInfra-EmailTemplateMetadataTableName``. Override with
``EMAIL_TEMPLATE_METADATA_TABLE_NAME=<name>`` if your stack name differs.
"""

from __future__ import annotations

import os
import sys
from typing import Any, Dict, Iterable, Optional

import boto3


STACK_NAME = os.getenv("STACK_NAME", "EmailMarketingInfra")
EXPORT_NAME = f"{STACK_NAME}-EmailTemplateMetadataTableName"


def resolve_table_name() -> str:
    explicit = os.getenv("EMAIL_TEMPLATE_METADATA_TABLE_NAME")
    if explicit:
        return explicit

    cfn = boto3.client("cloudformation")
    resp = cfn.describe_stacks(StackName=STACK_NAME)
    outputs = (resp.get("Stacks") or [{}])[0].get("Outputs") or []
    for o in outputs:
        if o.get("ExportName") == EXPORT_NAME:
            return o["OutputValue"]
    raise RuntimeError(
        f"Could not find CloudFormation export {EXPORT_NAME!r}. Has the "
        f"stack been deployed with the step 3 changes?"
    )


def iter_ses_templates(ses) -> Iterable[Dict[str, Any]]:
    """Manual NextToken loop — sesv2 list_email_templates isn't always
    registered as paginatable in older botocore."""
    next_token = None
    while True:
        kwargs: Dict[str, Any] = {"PageSize": 100}
        if next_token:
            kwargs["NextToken"] = next_token
        resp = ses.list_email_templates(**kwargs)
        for tm in resp.get("TemplatesMetadata") or []:
            yield tm
        next_token = resp.get("NextToken")
        if not next_token:
            return


def fetch_subject(ses, name: str) -> Optional[str]:
    try:
        resp = ses.get_email_template(TemplateName=name)
        return (resp.get("TemplateContent") or {}).get("Subject")
    except Exception as e:
        print(f"  warn: could not fetch subject for {name!r}: {e}", file=sys.stderr)
        return None


def _load_store_module():
    """Import the store module directly, bypassing skills/__init__.py.

    The skills package's __init__ pulls in EmailTemplateSkill (and its
    relative ``..utils`` import), which is fine inside the runtime but
    fails when the script runs from outside the package root. Loading
    the file by path keeps the script side-effect-free.
    """
    import importlib.util

    here = os.path.dirname(os.path.abspath(__file__))
    repo_agentcore = os.path.dirname(here)
    store_path = os.path.join(
        repo_agentcore, "src", "skills", "template_metadata_store.py"
    )
    spec = importlib.util.spec_from_file_location(
        "template_metadata_store", store_path
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def main() -> int:
    store_mod = _load_store_module()
    TemplateMetadataStore = store_mod.TemplateMetadataStore

    table_name = resolve_table_name()
    region = os.getenv("AWS_REGION", "us-east-1")
    print(f"Backfilling into {table_name} ({region})")

    store = TemplateMetadataStore(table_name=table_name, region_name=region)
    ses = boto3.client("sesv2", region_name=region)

    seen = 0
    skipped = 0
    written = 0
    for tm in iter_ses_templates(ses):
        seen += 1
        ses_name = tm["TemplateName"]
        existing = store.get_by_ses_name(ses_name)
        if existing is not None:
            skipped += 1
            continue

        subject = fetch_subject(ses, ses_name)
        row = store.adopt_ses_template(
            ses_template_name=ses_name, subject=subject
        )
        written += 1
        print(f"  + {ses_name} -> {row['template_id']}")

    print(
        f"Done. Saw {seen} SES template(s); wrote {written}, skipped "
        f"{skipped} already-present."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

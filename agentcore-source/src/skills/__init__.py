"""
Email Marketing Skills Package.

This package contains specialized skills for the multi-skill email marketing architecture.
Each skill focuses on a specific domain and provides tools for AgentCore's automatic skill invocation.
"""

from .base_skill import BaseSkill, SkillResponse
from .email_template_skill import EmailTemplateSkill
from .campaign_scheduling_skill import CampaignSchedulingSkill

__all__ = [
    'BaseSkill',
    'SkillResponse', 
    'EmailTemplateSkill',
    'CampaignSchedulingSkill'
]
"""
Minimal configuration settings for AgentCore Runtime container.

This is a simplified version of the settings module for the container environment.
"""

import os
from typing import Dict, Any, Optional


class SimpleSettings:
    """Simplified settings for AgentCore Runtime container."""
    
    def __init__(self):
        # Environment
        self.environment = os.getenv('ENVIRONMENT', 'dev')
        self.debug = os.getenv('DEBUG', 'false').lower() == 'true'
        
        # AWS settings
        self.aws = SimpleAWSSettings()
        
        # AI settings
        self.ai = SimpleAISettings()


class SimpleAWSSettings:
    """Simplified AWS settings."""
    
    def __init__(self):
        self.region = os.getenv('AWS_REGION', 'us-east-1')
        self.account_id = os.getenv('AWS_ACCOUNT_ID')
        
        # Table names - read from environment variables set by CDK deployment
        # Fallback to hardcoded names for backward compatibility
        env = os.getenv('ENVIRONMENT', 'dev')
        self.campaign_table_name = os.getenv('CAMPAIGN_TABLE_NAME', f"email-marketing-campaigns-{env}")
        self.segment_table_name = os.getenv('SEGMENT_TABLE_NAME', f"email-marketing-segments-{env}")
        self.asset_table_name = os.getenv('ASSET_TABLE_NAME', f"email-marketing-assets-{env}")
        self.customer_table_name = os.getenv('CUSTOMER_TABLE_NAME', f"email-marketing-customers-{env}")
        
        # Bucket names
        self.assets_bucket_name = os.getenv('ASSETS_BUCKET_NAME')
        if not self.assets_bucket_name:
            if self.account_id:
                self.assets_bucket_name = f"email-marketing-assets-{env}-{self.account_id}"
            else:
                self.assets_bucket_name = f"email-marketing-assets-{env}"
        
        self.analytics_bucket_name = os.getenv('ANALYTICS_BUCKET_NAME')
        if not self.analytics_bucket_name:
            if self.account_id:
                self.analytics_bucket_name = f"email-marketing-analytics-{env}-{self.account_id}"
            else:
                self.analytics_bucket_name = f"email-marketing-analytics-{env}"
        
        # EventBridge
        self.event_bus_name = os.getenv('EVENT_BUS_NAME', f"email-marketing-events-{env}")
        
        # AgentCore Memory
        self.agentcore_memory_id = os.getenv('AGENTCORE_MEMORY_ID')


class SimpleAISettings:
    """Simplified AI settings."""
    
    def __init__(self):
        self.bedrock_model_id = os.getenv(
            'BEDROCK_MODEL_ID',
            'global.anthropic.claude-sonnet-4-6'
        )


# Global settings instance
_settings = None


def get_settings():
    """Get the global settings instance."""
    global _settings
    if _settings is None:
        _settings = SimpleSettings()
    return _settings
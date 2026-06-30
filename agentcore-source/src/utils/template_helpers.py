"""
Shared template helper utilities for email marketing system.

These utilities are used across multiple skills to ensure consistency
in template variable handling and validation.
"""

from typing import List


def get_available_template_fields() -> List[str]:
    """
    Get list of available fields that can be used in email templates.
    
    These fields are populated by the campaign executor lambda's prepare_template_data()
    function, which combines customer data from DynamoDB with campaign metadata.
    
    Returns:
        List of field names available for template personalization
    """
    # Customer data fields from DynamoDB (see lambda/campaign-executor/handler.py prepare_template_data)
    customer_fields = [
        'customer_id',
        'email',
        'first_name',
        'last_name',
        'full_name',  # Computed from first_name + last_name
        'city',
        'plan',
        'total_spent',
        'registration_date',
        'last_active_date'
    ]
    
    # Campaign metadata fields added by executor
    campaign_fields = [
        'campaign_name',
        'campaign_description',
        'unsubscribe_url',
        'preferences_url'
    ]
    
    return customer_fields + campaign_fields

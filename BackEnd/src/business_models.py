# business_models.py - survey value helpers.
#
# The business survey's request/response models went with its routes in step 5 (the
# profile is D1's, domains/story_discovery). What stays is the unwrapping of Web's
# StreamlitSurvey format, which project surveys are still stored in.

from typing import Any, Dict


def extract_survey_values(raw_data: Dict[str, Any]) -> Dict[str, Any]:
    """
    Extract clean values from raw StreamlitSurvey data format.
    Handles the {value: ..., timestamp: ...} field object format.
    """
    clean_data = {}
    for field_name, field_data in raw_data.items():
        if field_data is None:
            clean_data[field_name] = None
        elif isinstance(field_data, dict) and 'value' in field_data:
            clean_data[field_name] = field_data['value']
        elif isinstance(field_data, (str, list, int, float, bool)):
            clean_data[field_name] = field_data
        else:
            clean_data[field_name] = str(field_data)
    return clean_data

"""
Simplified Pydantic models for the brainstorm LLM endpoint with combined data
"""
from pydantic import BaseModel, Field
from typing import Optional, Dict, Any, List
from datetime import datetime
from enum import Enum

class RequestType(str, Enum):
    """Type of brainstorm request"""
    CONTENT_BRAINSTORM = "content_brainstorm"
    STRATEGIC_BRAINSTORM = "strategic_brainstorm"


class StrategicSurveyField(BaseModel):
    """Strategic survey field with question, value, and category"""
    question: str
    value: Optional[str] = None
    category: Optional[str] = None


class BrainstormRequest(BaseModel):
    """Simplified request object for the brainstorm LLM endpoint"""
    project_id: str
    # The business profile as "Label: answer" lines, read from D1 (profile_summary_text):
    # every answered question, labelled by the questionnaire (fixes L-05).
    business_context: str = ""
    strategic_survey: Dict[str, StrategicSurveyField]
    # Channel names the user picked for this project (a question marked
    # `channels: true` in the question set). Only names matching one of the user's
    # enabled channels are used; empty means "all enabled channels" (CORE-27).
    selected_channels: List[str] = Field(default_factory=list, max_length=50)
    timestamp: str = Field(default_factory=lambda: datetime.now().isoformat())
    request_type: RequestType = RequestType.CONTENT_BRAINSTORM
    
    class Config:
        use_enum_values = True
        json_encoders = {
            datetime: lambda v: v.isoformat()
        }

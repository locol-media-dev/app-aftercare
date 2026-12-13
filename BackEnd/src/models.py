from pydantic import BaseModel, Field
from typing import List,Optional,Dict,Any
from datetime import datetime

class SaveProjectRequest(BaseModel):
    project_id: str
    survey_type: str
    survey_data: Dict[str, Any]
    question_set: Optional[str] = None
    timestamp: Optional[str] = None

# The LLM, channel and template config models moved to the v2 routes (api/v2/llms.py,
# api/v2/channels.py), which forbid unknown fields.

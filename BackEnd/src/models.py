from pydantic import BaseModel, Field
from typing import List,Optional,Dict,Any
from datetime import datetime

class DropDownItem(BaseModel):
    id: str
    name: str
    parent: Optional[str] = None
    create_datetime: Optional[datetime] = None
    replace_datetime: Optional[datetime] = None

class DropDowndropdownList(BaseModel):
    dropdownList: List[DropDownItem]

class ChannelList(BaseModel):
    channelList: List[str]

class SaveProjectRequest(BaseModel):
    project_id: str
    survey_type: str
    survey_data: Dict[str, Any]
    question_set: Optional[str] = None
    timestamp: Optional[str] = None

# =============================================================================
# Configuration CRUD Models
# =============================================================================

class LLMConfig(BaseModel):
    id: str
    name: str
    APIstyle: str
    APIkey: Optional[str] = None
    APIurl: Optional[str] = None
    model: Optional[str] = None

class LLMConfigUpdate(BaseModel):
    name: Optional[str] = None
    APIstyle: Optional[str] = None
    APIkey: Optional[str] = None
    APIurl: Optional[str] = None
    model: Optional[str] = None

class ChannelConfig(BaseModel):
    id: str
    name: str
    description: Optional[str] = None
    content_types: Optional[List[str]] = None
    guidance: Optional[str] = None
    max_length: Optional[int] = None
    enabled: Optional[bool] = True
    tags: Optional[List[str]] = None

class ChannelConfigUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    content_types: Optional[List[str]] = None
    guidance: Optional[str] = None
    max_length: Optional[int] = None
    enabled: Optional[bool] = None
    tags: Optional[List[str]] = None

class PromptConfig(BaseModel):
    id: str
    name: str
    template: str
    tags: Optional[List[str]] = None

class PromptConfigUpdate(BaseModel):
    name: Optional[str] = None
    template: Optional[str] = None
    tags: Optional[List[str]] = None
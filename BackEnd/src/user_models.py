from pydantic import BaseModel, Field
from typing import Optional

class HoldInfo(BaseModel):
    """A hold as shown to the account's owner: which condition, and what to do about it."""
    name: str
    message: str

class RegisterUserRequest(BaseModel):
    username: str
    email: str
    password: str
    # Ignored: the server stamps created_at itself. Still accepted so a Web build that
    # sends it keeps working against this BackEnd.
    created_at: Optional[str] = None

class RegisterUserResponse(BaseModel):
    success: bool
    message: str
    user_id: Optional[str] = None
    # On failure, a short reference to the server log line, never exception text.
    error: Optional[str] = None
    # Why a registration was not completed, one entry per problem, shown as a list.
    reasons: list[str] = Field(default_factory=list)
    # Holds placed on the new account. Non-empty means it cannot log in yet.
    holds: list[HoldInfo] = Field(default_factory=list)

class RedeemHoldRequest(BaseModel):
    token: str

class RedeemHoldResponse(BaseModel):
    success: bool
    message: str
    # Holds still on the account after this one was lifted. Empty means it can log in.
    remaining_holds: list[HoldInfo] = Field(default_factory=list)

class LoginUserRequest(BaseModel):
    username: str
    password: str

class LoginUserResponse(BaseModel):
    success: bool
    authenticated: bool
    message: str
    user_id: Optional[str] = None
    jwt_token: Optional[str] = None
    error: Optional[str] = None
    # Only ever filled after a correct password (see holds.py).
    holds: list[HoldInfo] = Field(default_factory=list)

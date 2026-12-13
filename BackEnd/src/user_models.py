from pydantic import BaseModel, Field
from typing import Optional

class HoldInfo(BaseModel):
    """A hold as shown to the account's owner: which condition, and what to do about it."""
    name: str
    message: str
    # True when the owner can ask for this hold's link again from the login screen.
    resendable: bool = False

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
    # No jwt_token: BackEnd can't mint session tokens, only Web can (docs/jwt.md). The
    # field was always empty, so it is gone from the contract (04a §5, step 8).
    error: Optional[str] = None
    # Only ever filled after a correct password (see holds.py).
    holds: list[HoldInfo] = Field(default_factory=list)
    # Issued with holds when any is resendable: proof of the correct password that
    # POST /api/holds/resend-link accepts for 15 minutes (plugins/resend.py). Web keeps
    # it server-side. Never set on a failed login.
    hold_session: Optional[str] = None

class ResendHoldLinkRequest(BaseModel):
    hold_session: str
    hold: str

class ResendHoldLinkResponse(BaseModel):
    success: bool
    message: str

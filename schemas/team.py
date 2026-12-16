from pydantic import BaseModel, ConfigDict, Field
from typing import Optional
from datetime import datetime
from uuid import UUID

class TeamBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)

class TeamCreate(TeamBase):
    pass

class TeamResponse(TeamBase):
    id: UUID
    owner_id: UUID
    invite_token: str
    created_at: datetime
    updated_at: datetime
    # Filled in per request: the caller's role and the team's size.
    role: Optional[str] = None
    member_count: Optional[int] = None

    model_config = ConfigDict(from_attributes=True)

class TeamMemberBase(BaseModel):
    role: str = "member"

class TeamMemberAdd(TeamMemberBase):
    email: str = Field(..., max_length=320)

class TeamMemberResponse(TeamMemberBase):
    id: UUID
    team_id: UUID
    user_id: UUID
    joined_at: datetime

    # Optional fields for the frontend to show who they are
    user_email: Optional[str] = None
    user_name: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)

class JoinTeamRequest(BaseModel):
    # Depending on how we implement join APIs, we might use a body or just path param
    # Using path param /api/v1/teams/join/{token} is usually simpler, so this schema might be unused
    pass

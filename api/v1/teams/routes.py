from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session
from typing import List
from uuid import UUID

from db.session import get_db
from api.v1.auth.dependencies import get_current_user
from db.models.user import User
from schemas.team import TeamCreate, TeamResponse, TeamMemberAdd, TeamMemberResponse
from services.team_service import TeamService

router = APIRouter(prefix="/teams", tags=["Teams"])


@router.post("", response_model=TeamResponse, status_code=status.HTTP_201_CREATED)
def create_team(
    team_data: TeamCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Create a new team/group.
    The creator is automatically assigned the 'owner' role.
    """
    return TeamService.create_team(db, team_data, current_user)


@router.get("", response_model=List[TeamResponse])
def list_teams(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    List all teams the current user belongs to.
    """
    return TeamService.get_user_teams(db, current_user)


@router.get("/{team_id}/members", response_model=List[TeamMemberResponse])
def list_team_members(
    team_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    List all members of a specific team.
    User must be a member of the team.
    """
    return TeamService.get_team_members(db, team_id, current_user)


@router.post("/{team_id}/members", response_model=TeamMemberResponse)
def add_team_member(
    team_id: UUID,
    member_data: TeamMemberAdd,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Add a user to the team by email.
    Current user must be the 'owner' or 'admin' of the team.
    """
    return TeamService.add_member_by_email(db, team_id, member_data.email, current_user)


@router.post("/join/{token}", response_model=TeamResponse)
def join_team(
    token: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Join a team using its invite token.
    """
    return TeamService.join_team_by_token(db, token, current_user)


@router.delete("/{team_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_team_member(
    team_id: UUID,
    user_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Remove a member from the team. Pass your own user id to leave the team.
    """
    TeamService.remove_member(db, team_id, user_id, current_user)


@router.delete("/{team_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_team(
    team_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Delete the team and everything shared with it. Owner only.
    """
    TeamService.delete_team(db, team_id, current_user)

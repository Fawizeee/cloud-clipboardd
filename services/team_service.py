import secrets
from typing import List
from uuid import UUID
from fastapi import HTTPException, status
from sqlalchemy.orm import Session
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from db.models.team import Team, TeamMember
from db.models.user import User
from schemas.team import TeamCreate, TeamResponse, TeamMemberResponse


class TeamService:
    @staticmethod
    def create_team(db: Session, team_data: TeamCreate, user: User) -> TeamResponse:
        # Check if name is taken
        existing = db.query(Team).filter(Team.name == team_data.name).first()
        if existing:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Team name already exists.")

        invite_token = secrets.token_urlsafe(16)

        new_team = Team(
            name=team_data.name,
            owner_id=user.id,
            invite_token=invite_token
        )
        db.add(new_team)
        # Team and its owner membership are created in one transaction.
        new_team.members.append(TeamMember(user_id=user.id, role="owner"))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Team name already exists.")
        db.refresh(new_team)

        return TeamResponse.model_validate(new_team)

    @staticmethod
    def get_user_teams(db: Session, user: User) -> List[TeamResponse]:
        teams = (
            db.query(Team)
            .join(TeamMember, Team.id == TeamMember.team_id)
            .filter(TeamMember.user_id == user.id)
            .all()
        )
        return [TeamResponse.model_validate(t) for t in teams]

    @staticmethod
    def get_team_members(db: Session, team_id: UUID, user: User) -> List[TeamMemberResponse]:
        # Check if user is in team
        membership = db.query(TeamMember).filter_by(team_id=team_id, user_id=user.id).first()
        if not membership:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not a member of this team.")

        rows = (
            db.query(TeamMember, User.email)
            .join(User, User.id == TeamMember.user_id)
            .filter(TeamMember.team_id == team_id)
            .order_by(TeamMember.joined_at.asc())
            .all()
        )

        results = []
        for member, email in rows:
            resp = TeamMemberResponse.model_validate(member)
            resp.user_email = email
            results.append(resp)

        return results

    @staticmethod
    def add_member_by_email(db: Session, team_id: UUID, email: str, current_user: User) -> TeamMemberResponse:
        # Verify current_user is owner/admin
        membership = db.query(TeamMember).filter_by(team_id=team_id, user_id=current_user.id).first()
        if not membership or membership.role not in ["owner", "admin"]:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only owners/admins can add members.")

        target_user = (
            db.query(User)
            .filter(func.lower(User.email) == email.strip().lower(), User.is_deleted == False)  # noqa: E712
            .first()
        )
        if not target_user:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User with this email not found.")

        # Check if already a member
        existing = db.query(TeamMember).filter_by(team_id=team_id, user_id=target_user.id).first()
        if existing:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="User is already in the team.")

        new_member = TeamMember(
            team_id=team_id,
            user_id=target_user.id,
            role="member"
        )
        db.add(new_member)
        db.commit()
        db.refresh(new_member)

        resp = TeamMemberResponse.model_validate(new_member)
        resp.user_email = target_user.email
        return resp

    @staticmethod
    def join_team_by_token(db: Session, token: str, user: User) -> TeamResponse:
        team = db.query(Team).filter_by(invite_token=token).first()
        if not team:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invalid invite token.")

        # Check if already a member
        existing = db.query(TeamMember).filter_by(team_id=team.id, user_id=user.id).first()
        if existing:
            return TeamResponse.model_validate(team)  # Already joined

        new_member = TeamMember(
            team_id=team.id,
            user_id=user.id,
            role="member"
        )
        db.add(new_member)
        db.commit()

        return TeamResponse.model_validate(team)

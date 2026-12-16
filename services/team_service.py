import secrets
from typing import List
from uuid import UUID
from fastapi import HTTPException, status
from sqlalchemy.orm import Session
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from db.models.team import Team, TeamMember
from db.models.shared_item import SharedItem
from db.models.user import User
from schemas.team import TeamCreate, TeamResponse, TeamMemberResponse


def _display_name(user: User) -> str:
    return f"{user.first_name or ''} {user.last_name or ''}".strip() or user.email


def _team_response(db: Session, team: Team, user: User) -> TeamResponse:
    resp = TeamResponse.model_validate(team)
    membership = db.query(TeamMember).filter_by(team_id=team.id, user_id=user.id).first()
    resp.role = membership.role if membership else None
    resp.member_count = db.query(func.count(TeamMember.id)).filter(TeamMember.team_id == team.id).scalar()
    return resp


def _require_membership(db: Session, team_id: UUID, user: User) -> TeamMember:
    membership = db.query(TeamMember).filter_by(team_id=team_id, user_id=user.id).first()
    if not membership:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not a member of this team.")
    return membership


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

        return _team_response(db, new_team, user)

    @staticmethod
    def get_user_teams(db: Session, user: User) -> List[TeamResponse]:
        teams = (
            db.query(Team)
            .join(TeamMember, Team.id == TeamMember.team_id)
            .filter(TeamMember.user_id == user.id)
            .order_by(Team.created_at.asc())
            .all()
        )
        return [_team_response(db, t, user) for t in teams]

    @staticmethod
    def get_team_members(db: Session, team_id: UUID, user: User) -> List[TeamMemberResponse]:
        # Check if user is in team
        membership = db.query(TeamMember).filter_by(team_id=team_id, user_id=user.id).first()
        if not membership:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not a member of this team.")

        rows = (
            db.query(TeamMember, User)
            .join(User, User.id == TeamMember.user_id)
            .filter(TeamMember.team_id == team_id)
            .order_by(TeamMember.joined_at.asc())
            .all()
        )

        results = []
        for member, member_user in rows:
            resp = TeamMemberResponse.model_validate(member)
            resp.user_email = member_user.email
            resp.user_name = _display_name(member_user)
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
        resp.user_name = _display_name(target_user)
        return resp

    @staticmethod
    def join_team_by_token(db: Session, token: str, user: User) -> TeamResponse:
        team = db.query(Team).filter_by(invite_token=token).first()
        if not team:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invalid invite token.")

        # Check if already a member
        existing = db.query(TeamMember).filter_by(team_id=team.id, user_id=user.id).first()
        if existing:
            return _team_response(db, team, user)  # Already joined

        new_member = TeamMember(
            team_id=team.id,
            user_id=user.id,
            role="member"
        )
        db.add(new_member)
        db.commit()

        return _team_response(db, team, user)

    @staticmethod
    def remove_member(db: Session, team_id: UUID, member_user_id: UUID, current_user: User) -> None:
        """Remove a member, or leave the team when removing yourself.

        Owners/admins may remove members (admins cannot remove the owner or
        other admins). The owner cannot leave; they delete the team instead.
        """
        actor = _require_membership(db, team_id, current_user)
        target = db.query(TeamMember).filter_by(team_id=team_id, user_id=member_user_id).first()
        if not target:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Member not found.")

        if target.role == "owner":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The owner can't leave the team. Delete the team instead.",
            )
        leaving = target.user_id == current_user.id
        if not leaving:
            allowed = actor.role == "owner" or (actor.role == "admin" and target.role == "member")
            if not allowed:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="You don't have permission to remove this member.",
                )
        db.delete(target)
        db.commit()

    @staticmethod
    def delete_team(db: Session, team_id: UUID, current_user: User) -> None:
        membership = _require_membership(db, team_id, current_user)
        if membership.role != "owner":
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only the owner can delete the team.")
        db.query(SharedItem).filter(SharedItem.shared_with_team_id == team_id).delete(synchronize_session=False)
        team = db.get(Team, team_id)
        db.delete(team)
        db.commit()

    @staticmethod
    def member_user_ids(db: Session, team_name: str) -> List[str]:
        rows = (
            db.query(TeamMember.user_id)
            .join(Team, Team.id == TeamMember.team_id)
            .filter(Team.name == team_name)
            .all()
        )
        return [str(r[0]) for r in rows]

import uuid

from sqlalchemy import Column, ForeignKey, String
from sqlalchemy import Uuid as UUID

from core.datetime_utils import UTCDateTime, utcnow
from db.models.base import Base


class UserSession(Base):
    """
    One signed-in device/app instance.

    Every login creates its own row, so a user can be signed in on several
    devices at once and each one can be revoked independently. Access and
    refresh tokens carry the session id (``sid``); deleting the row revokes
    both immediately. Only a hash of the current refresh token is stored.
    """
    __tablename__ = "user_sessions"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    refresh_token_hash = Column(String(64), nullable=False)
    device_name = Column(String(255), nullable=True)
    platform = Column(String(50), nullable=True)

    created_at = Column(UTCDateTime, default=utcnow, nullable=False)
    last_used_at = Column(UTCDateTime, default=utcnow, nullable=False)
    expires_at = Column(UTCDateTime, nullable=False, index=True)

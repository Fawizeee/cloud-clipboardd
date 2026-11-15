from db.models.base import Base
from sqlalchemy import Column, ForeignKey, Enum
from sqlalchemy import Uuid as UUID
import uuid
from core.datetime_utils import UTCDateTime, utcnow


class SharedItem(Base):
    """
    Represents a clipboard item that has been shared from one user to another.
    Supports read/write permission levels.
    """
    __tablename__ = "shared_items"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    clipboard_item_id = Column(
        UUID(as_uuid=True),
        ForeignKey("clipboard.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    shared_by_user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    shared_with_user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,  # Now nullable, since it can be shared with a team instead
        index=True,
    )
    shared_with_team_id = Column(
        UUID(as_uuid=True),
        ForeignKey("teams.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    permission = Column(
        Enum("read", "write", name="shared_item_permission_enum"),
        default="read",
        nullable=False,
    )
    expires_at = Column(UTCDateTime, nullable=True)
    created_at = Column(UTCDateTime, default=utcnow)

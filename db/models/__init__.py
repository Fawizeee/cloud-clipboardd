"""Importing this package registers every model on ``Base.metadata``."""

from db.models.base import Base  # noqa: F401
from db.models import (  # noqa: F401
    clipboard,
    device,
    folder,
    shared_item,
    sync_event,
    team,
    user,
    user_session,
)

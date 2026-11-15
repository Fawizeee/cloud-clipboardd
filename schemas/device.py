from pydantic import BaseModel, ConfigDict, Field
from typing import Optional
from datetime import datetime


class DeviceRegisterRequest(BaseModel):
    device_name: str = Field(..., min_length=1, max_length=255)
    device_type: str = Field(..., min_length=1, max_length=50)   # mobile, desktop, web
    platform: str = Field(..., max_length=20)   # ios, android, windows, linux, macos, web
    os_version: Optional[str] = Field(None, max_length=100)
    app_version: Optional[str] = Field(None, max_length=50)
    device_token: Optional[str] = Field(None, max_length=500)   # push notification token
    public_key: Optional[str] = Field(None, max_length=8192)    # E2E encryption public key


class DeviceResponse(BaseModel):
    id: str
    device_name: str
    device_type: str
    platform: str
    os_version: Optional[str] = None
    app_version: Optional[str] = None
    last_seen: Optional[datetime] = None
    is_active: bool = True
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class DeviceStatusResponse(BaseModel):
    id: str
    name: str
    last_seen: Optional[datetime] = None
    status: str  # "online" | "offline"

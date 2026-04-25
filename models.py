from datetime import datetime
from typing import Optional, List, Literal
from pydantic import BaseModel, Field, EmailStr, field_validator
from enum import Enum


# ==================== Enums ====================

class UserRole(str, Enum):
    ADMIN = "Admin"
    SELLER = "Seller"
    BUYER = "Buyer"


class UserStatus(str, Enum):
    PENDING = "Pending"
    APPROVED = "Approved"
    REJECTED = "Rejected"
    SUSPENDED = "Suspended"


class AuctionStatus(str, Enum):
    DRAFT = "Draft"
    LIVE = "Live"
    CLOSED = "Closed"
    CANCELLED = "Cancelled"


class BidStatus(str, Enum):
    ACTIVE = "Active"
    WITHDRAWN = "Withdrawn"
    REPLACED = "Replaced"


# ==================== User Models ====================

class UserBase(BaseModel):
    email: EmailStr
    firstName: str = Field(..., min_length=1, max_length=100)
    lastName: str = Field(..., min_length=1, max_length=100)


class UserCreate(UserBase):
    password: str = Field(..., min_length=8, max_length=100)
    role: UserRole = UserRole.BUYER


class LoginRequest(BaseModel):
    """JSON body for POST /auth/login (web + mobile clients)."""

    email: EmailStr
    password: str = Field(..., min_length=1, max_length=200)


class UserUpdate(BaseModel):
    firstName: Optional[str] = None
    lastName: Optional[str] = None
    consentTerms: Optional[bool] = None


class UserApproval(BaseModel):
    status: UserStatus


class User(UserBase):
    userId: str = Field(alias="_id")
    role: UserRole
    status: UserStatus
    createdAt: datetime
    updatedAt: datetime
    approvedBy: Optional[str] = None
    consentTerms: bool = False
    consentTermsAt: Optional[datetime] = None

    class Config:
        populate_by_name = True


class UserInDB(User):
    passwordHash: str


class UserResponse(User):
    """User model for API responses (no password)."""
    pass


# ==================== JWT Token Models ====================

class TokenData(BaseModel):
    sub: str  # user_id
    email: str
    role: UserRole
    status: UserStatus


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
    userId: str
    role: UserRole


# ==================== Auction Models ====================

class ExtensionEvent(BaseModel):
    extendedAt: datetime
    oldBidCloseTime: datetime
    newBidCloseTime: datetime
    reason: Literal["new_bid", "rank_change"] = "new_bid"


class AuctionBase(BaseModel):
    rfqName: str = Field(..., min_length=3, max_length=200)
    description: Optional[str] = Field(None, max_length=2000)
    startTime: datetime
    bidCloseTime: datetime
    forcedCloseTime: datetime
    triggerWindow: int = Field(300, ge=60, le=3600)  # 1-60 minutes
    extensionDuration: int = Field(600, ge=60, le=3600)  # 1-60 minutes

    @field_validator("bidCloseTime", "forcedCloseTime")
    @classmethod
    def validate_times(cls, v, info):
        if "startTime" in info.data:
            if v <= info.data["startTime"]:
                raise ValueError("Bid times must be after start time")
        return v

    @field_validator("forcedCloseTime")
    @classmethod
    def validate_forced_close(cls, v, info):
        if "bidCloseTime" in info.data:
            if v < info.data["bidCloseTime"]:
                raise ValueError("Forced close time must be after or equal to bid close time")
        return v


class AuctionCreate(AuctionBase):
    pass


class AuctionUpdate(BaseModel):
    rfqName: Optional[str] = None
    description: Optional[str] = None
    startTime: Optional[datetime] = None
    bidCloseTime: Optional[datetime] = None
    forcedCloseTime: Optional[datetime] = None


class Auction(AuctionBase):
    eventId: str = Field(alias="_id")
    createdBySellerId: str
    status: AuctionStatus
    currentHighestBidId: Optional[str] = None
    currentHighestAmount: Optional[float] = None
    participantCount: int = 0
    createdAt: datetime
    updatedAt: datetime
    approvedAt: Optional[datetime] = None
    approvedBy: Optional[str] = None
    extensionHistory: List[ExtensionEvent] = []

    class Config:
        populate_by_name = True


class AuctionResponse(Auction):
    """Auction model for API responses."""
    pass


# ==================== Bid Models ====================

class BidBase(BaseModel):
    eventId: str
    amount: float = Field(..., gt=0)


class BidCreate(BidBase):
    pass


class Bid(BidBase):
    bidId: str = Field(alias="_id")
    buyerId: str
    timestamp: datetime
    status: BidStatus
    consentVerified: bool = True
    ipAddress: Optional[str] = None

    class Config:
        populate_by_name = True


class BidResponse(Bid):
    """Bid model for API responses."""
    pass


# ==================== Event Models (for messaging) ====================

class BidPlacedEvent(BaseModel):
    event: str = "BID_PLACED"
    eventId: str
    bidId: str
    amount: float
    buyerId: str
    timestamp: datetime


class AuctionExtendedEvent(BaseModel):
    event: str = "AUCTION_EXTENDED"
    eventId: str
    oldBidCloseTime: datetime
    newBidCloseTime: datetime
    reason: str = "new_bid"
    timestamp: datetime


class AuctionClosingSoonEvent(BaseModel):
    event: str = "AUCTION_CLOSING_SOON"
    eventId: str
    rfqName: str
    bidCloseTime: datetime
    timestamp: datetime


class AuctionClosedEvent(BaseModel):
    event: str = "AUCTION_CLOSED"
    eventId: str
    rfqName: str
    winningBidId: Optional[str] = None
    winningAmount: Optional[float] = None
    timestamp: datetime


class RegistrationApprovedEvent(BaseModel):
    event: str = "REGISTRATION_APPROVED"
    userId: str
    email: str
    firstName: str
    timestamp: datetime


# ==================== Audit Log Models ====================

class AuditLog(BaseModel):
    action: str
    userId: str
    eventId: Optional[str] = None
    details: dict
    timestamp: datetime
    ipAddress: Optional[str] = None

    class Config:
        populate_by_name = True


# ==================== Query Models ====================

class AuctionListQuery(BaseModel):
    status: Optional[AuctionStatus] = None
    createdBySellerId: Optional[str] = None
    skip: int = Field(0, ge=0)
    limit: int = Field(20, ge=1, le=100)


class BidListQuery(BaseModel):
    eventId: Optional[str] = None
    buyerId: Optional[str] = None
    skip: int = Field(0, ge=0)
    limit: int = Field(50, ge=1, le=500)

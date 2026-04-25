"""
Auth & Auction Service - Combined FastAPI Application

This service handles:
- User authentication and management
- Auction (Biding_Event) management
- Bid placement and tracking
- RBAC enforcement
"""

from fastapi import FastAPI, Depends, HTTPException, Header, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Optional, List
from bson.objectid import ObjectId
import logging

# Application modules
from config import settings
from database import connect_to_db, close_db_connection, get_db
from models import (
    UserCreate, UserResponse, User, UserRole, UserStatus,
    Token, UserUpdate, UserApproval, LoginRequest,
    AuctionCreate, AuctionResponse, AuctionStatus,
    BidCreate, BidResponse, BidStatus,
    TokenData, BidPlacedEvent
)
from security import (
    create_access_token, decode_access_token, hash_password, verify_password
)
from messaging import event_queue

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


# ==================== Lifespan Events ====================

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Handle startup and shutdown events."""
    # Startup
    logger.info("Starting FastAPI application...")
    await connect_to_db()
    yield
    # Shutdown
    logger.info("Shutting down FastAPI application...")
    await close_db_connection()


# ==================== FastAPI App ====================

app = FastAPI(
    title="British Auction RFQ System API",
    description="Production-grade backend for auction management",
    version="1.0.0",
    lifespan=lifespan
)

# CORS Middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Trusted Host Middleware
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=settings.ALLOWED_HOSTS,
)


# ==================== Dependency Injection ====================

async def get_current_user(
    authorization: Optional[str] = Header(None),
    db = Depends(get_db)
) -> dict:
    """
    Extract and validate current user from JWT token.
    
    Raises:
        HTTPException: If token is invalid or missing
    """
    if not authorization:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing authorization header"
        )
    
    try:
        scheme, token = authorization.split()
        if scheme.lower() != "bearer":
            raise ValueError("Invalid authentication scheme")
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authorization header format"
        )
    
    token_data = decode_access_token(token)
    if not token_data:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token"
        )
    
    # Fetch user from database
    users = db["users"]
    user = await users.find_one({"_id": ObjectId(token_data.sub)})
    
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found"
        )
    
    # Check if user is approved (except for admins during first setup)
    if user["status"] != UserStatus.APPROVED and user["role"] != UserRole.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account not approved"
        )
    
    return {
        "userId": str(user["_id"]),
        "email": user["email"],
        "role": user["role"],
        "status": user["status"],
        "firstName": user["firstName"],
        "lastName": user["lastName"],
        "consentTerms": user.get("consentTerms", False),
    }


def require_role(*allowed_roles: UserRole):
    """Dependency to enforce role-based access control."""

    async def role_checker(current_user: dict = Depends(get_current_user)) -> dict:
        # MongoDB stores role strings; UserRole is a str Enum so `role in (UserRole.X,)` works.
        if current_user["role"] not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Insufficient permissions. Required roles: {', '.join([r.value for r in allowed_roles])}"
            )
        return current_user
    return role_checker


def require_consent(current_user: dict = Depends(get_current_user)) -> dict:
    """Dependency to verify user has accepted terms."""
    if not current_user.get("consentTerms"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Must accept terms and conditions before proceeding"
        )
    return current_user


# ==================== Auth Endpoints ====================

@app.post("/auth/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def register_user(
    user_create: UserCreate,
    db = Depends(get_db)
):
    """
    Register a new user.
    
    Default role: Buyer
    Default status: Pending (requires admin approval)
    """
    users = db["users"]
    
    # Check if email already exists
    existing_user = await users.find_one({"email": user_create.email})
    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered"
        )
    
    # Hash password
    password_hash = hash_password(user_create.password)
    
    # Create user document
    new_user = {
        "email": user_create.email,
        "passwordHash": password_hash,
        "firstName": user_create.firstName,
        "lastName": user_create.lastName,
        "role": user_create.role.value,
        "status": UserStatus.PENDING.value,
        "createdAt": datetime.now(timezone.utc),
        "updatedAt": datetime.now(timezone.utc),
        "consentTerms": False,
        "consentTermsAt": None
    }
    
    result = await users.insert_one(new_user)
    new_user["_id"] = result.inserted_id
    
    logger.info(f"New user registered: {user_create.email} (awaiting approval)")
    
    return UserResponse(**{**new_user, "userId": str(new_user["_id"])})


@app.post("/auth/login", response_model=Token)
async def login(
    credentials: LoginRequest,
    db = Depends(get_db)
):
    """
    Login user and return JWT token.

    Accepts JSON body `{ "email", "password" }` (same contract as the RFQ web app).

    Note: Users must be Approved, except Admin role (bootstrap: first admin can sign in while Pending).
    """
    users = db["users"]
    email = credentials.email
    password = credentials.password

    user = await users.find_one({"email": email})
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password"
        )
    
    # Check password
    if not verify_password(password, user["passwordHash"]):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password"
        )
    
    # Check user status (Admin may log in while Pending for first-time setup)
    if user["status"] != UserStatus.APPROVED and user["role"] != UserRole.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Account not approved. Current status: {user['status']}"
        )
    
    # Generate token
    access_token = create_access_token(
        user_id=str(user["_id"]),
        email=user["email"],
        role=UserRole(user["role"]),
        status=UserStatus(user["status"])
    )
    
    logger.info(f"User logged in: {email}")
    
    return Token(
        access_token=access_token,
        userId=str(user["_id"]),
        role=UserRole(user["role"])
    )


@app.get("/auth/me", response_model=UserResponse)
async def get_current_user_info(
    current_user: dict = Depends(get_current_user)
):
    """Get current authenticated user's information."""
    return UserResponse(**current_user)


@app.put("/auth/profile", response_model=UserResponse)
async def update_profile(
    update: UserUpdate,
    current_user: dict = Depends(get_current_user),
    db = Depends(get_db)
):
    """Update user profile information."""
    users = db["users"]
    
    update_data = update.dict(exclude_unset=True)
    update_data["updatedAt"] = datetime.now(timezone.utc)
    
    if update.consentTerms:
        update_data["consentTermsAt"] = datetime.now(timezone.utc)
    
    result = await users.find_one_and_update(
        {"_id": ObjectId(current_user["userId"])},
        {"$set": update_data},
        return_document=True
    )
    
    if not result:
        raise HTTPException(status_code=404, detail="User not found")
    
    return UserResponse(**{**result, "userId": str(result["_id"])})


@app.put("/auth/approve/{user_id}", response_model=UserResponse)
async def approve_user(
    user_id: str,
    approval: UserApproval,
    current_user: dict = Depends(require_role(UserRole.ADMIN)),
    db = Depends(get_db)
):
    """
    Admin endpoint to approve/reject user registration.
    
    Requires: Admin role
    """
    users = db["users"]
    
    try:
        user_oid = ObjectId(user_id)
    except:
        raise HTTPException(status_code=400, detail="Invalid user ID format")
    
    update_data = {
        "status": approval.status.value,
        "approvedBy": current_user["userId"],
        "updatedAt": datetime.now(timezone.utc)
    }
    
    result = await users.find_one_and_update(
        {"_id": user_oid},
        {"$set": update_data},
        return_document=True
    )
    
    if not result:
        raise HTTPException(status_code=404, detail="User not found")
    
    logger.info(f"Admin {current_user['email']} approved user {user_id} with status: {approval.status}")
    
    return UserResponse(**{**result, "userId": str(result["_id"])})


# ==================== Auction Endpoints ====================

@app.post("/auctions", response_model=AuctionResponse, status_code=status.HTTP_201_CREATED)
async def create_auction(
    auction_create: AuctionCreate,
    current_user: dict = Depends(require_role(UserRole.SELLER, UserRole.ADMIN)),
    db = Depends(get_db)
):
    """
    Create a new auction (RFQ).
    
    Requires: Seller or Admin role
    Status: Draft (requires admin approval to go live)
    """
    auctions = db["auctions"]
    
    new_auction = {
        "createdBySellerId": current_user["userId"],
        "rfqName": auction_create.rfqName,
        "description": auction_create.description or "",
        "status": AuctionStatus.DRAFT.value,
        "startTime": auction_create.startTime,
        "bidCloseTime": auction_create.bidCloseTime,
        "forcedCloseTime": auction_create.forcedCloseTime,
        "triggerWindow": auction_create.triggerWindow,
        "extensionDuration": auction_create.extensionDuration,
        "currentHighestBidId": None,
        "currentHighestAmount": None,
        "participantCount": 0,
        "createdAt": datetime.now(timezone.utc),
        "updatedAt": datetime.now(timezone.utc),
        "approvedAt": None,
        "approvedBy": None,
        "extensionHistory": []
    }
    
    result = await auctions.insert_one(new_auction)
    new_auction["_id"] = result.inserted_id
    
    logger.info(f"New auction created by {current_user['email']}: {auction_create.rfqName}")
    
    return AuctionResponse(**{**new_auction, "eventId": str(new_auction["_id"])})


@app.get("/auctions", response_model=List[AuctionResponse])
async def list_auctions(
    status: Optional[AuctionStatus] = None,
    skip: int = 0,
    limit: int = 20,
    current_user: dict = Depends(get_current_user),
    db = Depends(get_db)
):
    """
    List auctions with optional filtering by status.
    
    Query Parameters:
    - status: Filter by auction status (Draft, Live, Closed, Cancelled)
    - skip: Number of auctions to skip (pagination)
    - limit: Number of auctions to return (max 100)
    """
    auctions = db["auctions"]
    
    query = {}
    if status:
        query["status"] = status.value
    
    # Limit to max 100 per request
    limit = min(limit, 100)
    
    cursor = auctions.find(query).skip(skip).limit(limit).sort("createdAt", -1)
    auction_list = await cursor.to_list(length=limit)
    
    return [
        AuctionResponse(**{**auction, "eventId": str(auction["_id"])})
        for auction in auction_list
    ]


@app.get("/auctions/{event_id}", response_model=AuctionResponse)
async def get_auction(
    event_id: str,
    current_user: dict = Depends(get_current_user),
    db = Depends(get_db)
):
    """Get auction details by ID."""
    auctions = db["auctions"]
    
    try:
        auction_oid = ObjectId(event_id)
    except:
        raise HTTPException(status_code=400, detail="Invalid event ID format")
    
    auction = await auctions.find_one({"_id": auction_oid})
    if not auction:
        raise HTTPException(status_code=404, detail="Auction not found")
    
    return AuctionResponse(**{**auction, "eventId": str(auction["_id"])})


@app.put("/auctions/{event_id}/approve", response_model=AuctionResponse)
async def approve_auction(
    event_id: str,
    current_user: dict = Depends(require_role(UserRole.ADMIN)),
    db = Depends(get_db)
):
    """
    Admin endpoint to approve auction and set status to Live.
    
    Requires: Admin role
    """
    auctions = db["auctions"]
    
    try:
        auction_oid = ObjectId(event_id)
    except:
        raise HTTPException(status_code=400, detail="Invalid event ID format")
    
    update_data = {
        "status": AuctionStatus.LIVE.value,
        "approvedBy": current_user["userId"],
        "approvedAt": datetime.now(timezone.utc),
        "updatedAt": datetime.now(timezone.utc)
    }
    
    result = await auctions.find_one_and_update(
        {"_id": auction_oid},
        {"$set": update_data},
        return_document=True
    )
    
    if not result:
        raise HTTPException(status_code=404, detail="Auction not found")
    
    logger.info(f"Admin {current_user['email']} approved auction {event_id}")
    
    return AuctionResponse(**{**result, "eventId": str(result["_id"])})


# ==================== Bid Endpoints ====================

@app.post("/bids", response_model=BidResponse, status_code=status.HTTP_201_CREATED)
async def place_bid(
    bid_create: BidCreate,
    current_user: dict = Depends(require_role(UserRole.BUYER)),
    db = Depends(get_db)
):
    """
    Place a new bid on an auction.
    
    Requires: Buyer role + accepted terms
    Validation:
    - Auction must be in "Live" status
    - Bid amount must be higher than current highest bid
    """
    auctions = db["auctions"]
    bids = db["bids"]
    
    # Verify user consent
    if not current_user.get("consentTerms"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Must accept terms and conditions before bidding"
        )
    
    # Get auction
    try:
        auction_oid = ObjectId(bid_create.eventId)
    except:
        raise HTTPException(status_code=400, detail="Invalid event ID format")
    
    auction = await auctions.find_one({"_id": auction_oid})
    if not auction:
        raise HTTPException(status_code=404, detail="Auction not found")
    
    # Check auction status
    if auction["status"] != AuctionStatus.LIVE.value:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cannot bid on auction with status: {auction['status']}"
        )
    
    # Check if auction is still open
    now = datetime.now(timezone.utc)
    if now > auction["forcedCloseTime"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Auction has closed"
        )
    
    # Check bid amount
    if auction["currentHighestAmount"] and bid_create.amount <= auction["currentHighestAmount"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Bid amount must be greater than current highest bid ({auction['currentHighestAmount']})"
        )
    
    # Create bid
    new_bid = {
        "eventId": bid_create.eventId,
        "buyerId": current_user["userId"],
        "amount": bid_create.amount,
        "timestamp": now,
        "status": BidStatus.ACTIVE.value,
        "consentVerified": True,
        "ipAddress": "127.0.0.1"  # In production, extract from request
    }
    
    bid_result = await bids.insert_one(new_bid)
    new_bid["_id"] = bid_result.inserted_id
    
    # Update auction with highest bid
    await auctions.update_one(
        {"_id": auction_oid},
        {
            "$set": {
                "currentHighestBidId": str(new_bid["_id"]),
                "currentHighestAmount": bid_create.amount,
                "updatedAt": now
            },
            "$inc": {"participantCount": 1}
        }
    )
    
    # Publish event to Redis queue (notification worker)
    if event_queue:
        try:
            event = BidPlacedEvent(
                eventId=bid_create.eventId,
                bidId=str(new_bid["_id"]),
                amount=bid_create.amount,
                buyerId=current_user["userId"],
                timestamp=now
            )
            await event_queue.publish_event(
                event.model_dump(mode="json"),
                message_group_id=bid_create.eventId,
            )
        except Exception as e:
            logger.error(f"Failed to publish bid event: {e}")
    
    logger.info(f"Bid placed by {current_user['email']}: ${bid_create.amount} on auction {bid_create.eventId}")
    
    return BidResponse(**{**new_bid, "bidId": str(new_bid["_id"])})


@app.get("/bids", response_model=List[BidResponse])
async def list_bids(
    eventId: Optional[str] = None,
    skip: int = 0,
    limit: int = 50,
    current_user: dict = Depends(get_current_user),
    db = Depends(get_db)
):
    """
    List bids with optional filtering by auction ID.
    
    Query Parameters:
    - eventId: Filter by auction ID
    - skip: Number of bids to skip (pagination)
    - limit: Number of bids to return (max 500)
    """
    bids = db["bids"]
    
    query = {}
    if eventId:
        query["eventId"] = eventId
    
    limit = min(limit, 500)
    
    cursor = bids.find(query).skip(skip).limit(limit).sort("timestamp", -1)
    bid_list = await cursor.to_list(length=limit)
    
    return [
        BidResponse(**{**bid, "bidId": str(bid["_id"])})
        for bid in bid_list
    ]


@app.get("/bids/{bid_id}", response_model=BidResponse)
async def get_bid(
    bid_id: str,
    current_user: dict = Depends(get_current_user),
    db = Depends(get_db)
):
    """Get bid details by ID."""
    bids = db["bids"]
    
    try:
        bid_oid = ObjectId(bid_id)
    except:
        raise HTTPException(status_code=400, detail="Invalid bid ID format")
    
    bid = await bids.find_one({"_id": bid_oid})
    if not bid:
        raise HTTPException(status_code=404, detail="Bid not found")
    
    return BidResponse(**{**bid, "bidId": str(bid["_id"])})


# ==================== Health Check ====================

@app.get("/health")
async def health_check():
    """Health check endpoint."""
    return {"status": "healthy", "timestamp": datetime.now(timezone.utc).isoformat()}


# ==================== Root ====================

@app.get("/")
async def root():
    """Root endpoint."""
    return {
        "service": "British Auction RFQ System API",
        "version": "1.0.0",
        "docs": "/docs",
        "status": "running"
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)

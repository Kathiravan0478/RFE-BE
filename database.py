from typing import Optional

from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase

from config import settings
import logging

logger = logging.getLogger(__name__)

# Global database connection
_db: Optional[AsyncIOMotorDatabase] = None
_client: Optional[AsyncIOMotorClient] = None


async def connect_to_db():
    """Initialize database connection."""
    global _db, _client
    try:
        _client = AsyncIOMotorClient(settings.DATABASE_URL)
        _db = _client[settings.DATABASE_NAME]
        
        # Test connection
        await _db.command("ping")
        logger.info(f"Connected to MongoDB: {settings.DATABASE_NAME}")
        
        # Create indexes
        await create_indexes()
    except Exception as e:
        logger.error(f"Failed to connect to MongoDB: {e}")
        raise


async def close_db_connection():
    """Close database connection."""
    global _db, _client
    if _client:
        await _client.close()
        _client = None
        _db = None
        logger.info("Closed MongoDB connection")


async def get_db() -> AsyncIOMotorDatabase:
    """Get database connection."""
    if _db is None:
        raise RuntimeError("Database not initialized. Call connect_to_db() first.")
    return _db


async def create_indexes():
    """Create necessary database indexes."""
    db = await get_db()
    
    try:
        # Users collection indexes
        users = db["users"]
        await users.create_index("email", unique=True)
        await users.create_index("role")
        await users.create_index("status")
        await users.create_index("createdAt")
        
        # Auctions collection indexes
        auctions = db["auctions"]
        await auctions.create_index("createdBySellerId")
        await auctions.create_index("status")
        await auctions.create_index("bidCloseTime")
        await auctions.create_index("forcedCloseTime")
        await auctions.create_index([("status", 1), ("forcedCloseTime", 1)])
        await auctions.create_index("createdAt")
        
        # Bids collection indexes
        bids = db["bids"]
        await bids.create_index("eventId")
        await bids.create_index("buyerId")
        await bids.create_index("timestamp")
        await bids.create_index([("eventId", 1), ("amount", -1)])
        await bids.create_index("eventId")
        await bids.create_index([("eventId", 1), ("timestamp", -1)])
        
        # Audit logs collection indexes
        audit_logs = db["audit_logs"]
        await audit_logs.create_index("userId")
        await audit_logs.create_index("action")
        await audit_logs.create_index("timestamp")
        await audit_logs.create_index([("timestamp", -1)])
        
        logger.info("Database indexes created successfully")
    except Exception as e:
        logger.error(f"Error creating indexes: {e}")
        raise

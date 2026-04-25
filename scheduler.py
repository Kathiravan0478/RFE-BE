"""
Scheduler Service - Background Task Worker

Handles:
- Auction closing and extension logic
- Monitoring trigger windows for bid extensions
- Publishing events to the Redis notification queue
"""

import asyncio
import logging
from datetime import datetime, timezone, timedelta
from bson.objectid import ObjectId
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from motor.motor_asyncio import AsyncIOMotorClient

from config import settings
from models import AuctionStatus, AuctionExtendedEvent, AuctionClosedEvent, AuctionClosingSoonEvent
from messaging import event_queue

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)


class AuctionScheduler:
    """Background scheduler for auction lifecycle management."""
    
    def __init__(self):
        self.scheduler = AsyncIOScheduler()
        self.db_client = None
        self.db = None
    
    async def connect_db(self):
        """Initialize database connection."""
        self.db_client = AsyncIOMotorClient(settings.DATABASE_URL)
        self.db = self.db_client[settings.DATABASE_NAME]
        logger.info(f"Connected to MongoDB: {settings.DATABASE_NAME}")
    
    async def disconnect_db(self):
        """Close database connection."""
        if self.db_client:
            await self.db_client.close()
            self.db_client = None
            logger.info("Closed MongoDB connection")
    
    async def check_auctions(self):
        """
        Check all live auctions for:
        1. Extension window logic
        2. Closing soon notifications
        3. Forced close time reached
        """
        try:
            auctions = self.db["auctions"]
            now = datetime.now(timezone.utc)
            
            # Find all live auctions
            live_auctions = await auctions.find({
                "status": AuctionStatus.LIVE.value
            }).to_list(length=None)
            
            for auction in live_auctions:
                auction_id = str(auction["_id"])
                time_until_forced_close = (auction["forcedCloseTime"] - now).total_seconds()
                time_until_bid_close = (auction["bidCloseTime"] - now).total_seconds()
                
                # Check if forced close time reached
                if time_until_forced_close <= 0:
                    await self.close_auction(auction)
                
                # Check if closing soon (5 minutes before bid close time)
                elif (0 < time_until_bid_close <= settings.CLOSING_SOON_THRESHOLD_MINUTES * 60 and
                      time_until_forced_close > settings.CLOSING_SOON_THRESHOLD_MINUTES * 60):
                    await self.notify_closing_soon(auction)
                
                # Check for extension window
                elif time_until_bid_close <= settings.TRIGGER_WINDOW_SECONDS:
                    await self.check_extension_window(auction)
        
        except Exception as e:
            logger.error(f"Error checking auctions: {e}")
    
    async def check_extension_window(self, auction):
        """
        Check if auction should be extended based on recent bids.
        
        Logic:
        - If bid placed or rank changed within trigger window of bidCloseTime:
          - Extend bidCloseTime by extensionDuration
          - Ensure bidCloseTime <= forcedCloseTime
        """
        try:
            auctions = self.db["auctions"]
            bids = self.db["bids"]
            
            now = datetime.now(timezone.utc)
            auction_id = ObjectId(auction["_id"])
            
            # Get most recent bid
            recent_bid = await bids.find_one(
                {
                    "eventId": str(auction["_id"]),
                    "timestamp": {
                        "$gte": now - timedelta(seconds=settings.TRIGGER_WINDOW_SECONDS)
                    }
                },
                sort=[("timestamp", -1)]
            )
            
            # Only extend if there's a recent bid
            if recent_bid:
                new_bid_close_time = now + timedelta(seconds=settings.EXTENSION_DURATION_SECONDS)
                
                # Ensure we don't exceed forced close time
                if new_bid_close_time > auction["forcedCloseTime"]:
                    new_bid_close_time = auction["forcedCloseTime"]
                
                # Only extend if new time is later than current
                if new_bid_close_time > auction["bidCloseTime"]:
                    old_bid_close_time = auction["bidCloseTime"]
                    
                    # Update auction
                    await auctions.update_one(
                        {"_id": auction_id},
                        {
                            "$set": {
                                "bidCloseTime": new_bid_close_time,
                                "updatedAt": now
                            },
                            "$push": {
                                "extensionHistory": {
                                    "extendedAt": now,
                                    "oldBidCloseTime": old_bid_close_time,
                                    "newBidCloseTime": new_bid_close_time,
                                    "reason": "new_bid"
                                }
                            }
                        }
                    )
                    
                    # Publish extension event
                    if event_queue:
                        event = AuctionExtendedEvent(
                            eventId=str(auction["_id"]),
                            oldBidCloseTime=old_bid_close_time,
                            newBidCloseTime=new_bid_close_time,
                            reason="new_bid",
                            timestamp=now
                        )
                        await event_queue.publish_event(
                            event.model_dump(mode="json"),
                            message_group_id=str(auction["_id"]),
                        )
                    
                    logger.info(f"Auction {str(auction['_id'])} extended to {new_bid_close_time}")
        
        except Exception as e:
            logger.error(f"Error checking extension window for auction: {e}")
    
    async def notify_closing_soon(self, auction):
        """Send notification that auction is closing soon."""
        try:
            if event_queue and not auction.get("_closing_soon_notified"):
                now = datetime.now(timezone.utc)
                
                event = AuctionClosingSoonEvent(
                    eventId=str(auction["_id"]),
                    rfqName=auction["rfqName"],
                    bidCloseTime=auction["bidCloseTime"],
                    timestamp=now
                )
                
                await event_queue.publish_event(
                    event.model_dump(mode="json"),
                    message_group_id=str(auction["_id"]),
                )
                
                # Mark as notified (to avoid duplicate notifications)
                auctions = self.db["auctions"]
                await auctions.update_one(
                    {"_id": auction["_id"]},
                    {"$set": {"_closing_soon_notified": True}}
                )
                
                logger.info(f"Auction {str(auction['_id'])} closing soon notification sent")
        
        except Exception as e:
            logger.error(f"Error sending closing soon notification: {e}")
    
    async def close_auction(self, auction):
        """Close an auction that has reached forced close time."""
        try:
            auctions = self.db["auctions"]
            bids = self.db["bids"]
            
            auction_id = ObjectId(auction["_id"])
            now = datetime.now(timezone.utc)
            
            # Get winning bid (highest amount, earliest timestamp for ties)
            winning_bid = await bids.find_one(
                {
                    "eventId": str(auction["_id"]),
                    "status": "Active"
                },
                sort=[("amount", -1), ("timestamp", 1)]
            )
            
            # Update auction status
            update_data = {
                "status": AuctionStatus.CLOSED.value,
                "updatedAt": now
            }
            
            if winning_bid:
                update_data["currentHighestBidId"] = str(winning_bid["_id"])
                update_data["currentHighestAmount"] = winning_bid["amount"]
            
            await auctions.update_one(
                {"_id": auction_id},
                {"$set": update_data}
            )
            
            # Publish auction closed event
            if event_queue:
                event = AuctionClosedEvent(
                    eventId=str(auction["_id"]),
                    rfqName=auction["rfqName"],
                    winningBidId=str(winning_bid["_id"]) if winning_bid else None,
                    winningAmount=winning_bid["amount"] if winning_bid else None,
                    timestamp=now
                )
                await event_queue.publish_event(
                    event.model_dump(mode="json"),
                    message_group_id=str(auction["_id"]),
                )
            
            logger.info(f"Auction {str(auction['_id'])} closed. Winning bid: ${winning_bid['amount'] if winning_bid else 'N/A'}")
        
        except Exception as e:
            logger.error(f"Error closing auction: {e}")
    
    async def start(self):
        """Start the scheduler."""
        await self.connect_db()
        
        # Add job to check auctions every 30 seconds
        self.scheduler.add_job(
            self.check_auctions,
            "interval",
            seconds=settings.AUCTION_CHECK_INTERVAL_SECONDS,
            id="check_auctions",
            name="Check auctions for closings and extensions"
        )
        
        self.scheduler.start()
        logger.info("Scheduler started - checking auctions every 30 seconds")
        
        try:
            await asyncio.Event().wait()  # Keep running indefinitely
        except KeyboardInterrupt:
            await self.stop()
    
    async def stop(self):
        """Stop the scheduler."""
        self.scheduler.shutdown()
        await self.disconnect_db()
        logger.info("Scheduler stopped")


async def main():
    """Main entry point."""
    scheduler = AuctionScheduler()
    await scheduler.start()


if __name__ == "__main__":
    asyncio.run(main())

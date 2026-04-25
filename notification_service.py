"""
Notification Service Worker - Email Consumer

Handles:
- Consuming events from a Redis-backed queue (open alternative to SQS)
- Rendering email templates (Jinja2)
- Sending mail over SMTP (open alternative to SES; same transport model as Nodemailer)
"""

import logging
import asyncio
from typing import Dict, Any
from jinja2 import Environment, FileSystemLoader, select_autoescape
from datetime import datetime
from motor.motor_asyncio import AsyncIOMotorClient
from bson.objectid import ObjectId

from config import settings
from messaging import event_queue, smtp_email_service

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)


class NotificationService:
    """Service for consuming events and sending notifications."""
    
    def __init__(self):
        self.db_client = None
        self.db = None
        self.jinja_env = None
    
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
    
    def setup_jinja(self):
        """Setup Jinja2 template engine."""
        self.jinja_env = Environment(
            loader=FileSystemLoader(settings.EMAIL_TEMPLATES_DIR),
            autoescape=select_autoescape(['html', 'xml'])
        )
    
    async def consume_events(self):
        """
        Consume events from the Redis queue (BRPOP).

        Supported events:
        - BID_PLACED
        - AUCTION_EXTENDED
        - AUCTION_CLOSING_SOON
        - AUCTION_CLOSED
        - REGISTRATION_APPROVED
        """
        if not event_queue:
            logger.warning("Event queue not configured (EVENT_QUEUE_ENABLED / REDIS_URL) — exiting")
            return

        await self.connect_db()
        self.setup_jinja()

        if not smtp_email_service.configured():
            logger.warning("SMTP not configured — worker will dequeue events but cannot send mail")

        logger.info("Starting event consumption from Redis queue")

        while True:
            try:
                body = await event_queue.brpop_event(timeout=10)
                if body:
                    await self.process_event_payload(body)
            except Exception as e:
                logger.error(f"Error consuming events: {e}")
                await asyncio.sleep(5)

    async def process_event_payload(self, body: Dict[str, Any]):
        """Process one decoded queue message."""
        try:
            event_type = body.get("event")
            logger.info(f"Processing event: {event_type}")

            if event_type == "BID_PLACED":
                await self.handle_bid_placed(body)
            elif event_type == "AUCTION_EXTENDED":
                await self.handle_auction_extended(body)
            elif event_type == "AUCTION_CLOSING_SOON":
                await self.handle_auction_closing_soon(body)
            elif event_type == "AUCTION_CLOSED":
                await self.handle_auction_closed(body)
            elif event_type == "REGISTRATION_APPROVED":
                await self.handle_registration_approved(body)
            else:
                logger.warning(f"Unknown event type: {event_type}")

        except Exception as e:
            logger.error(f"Error processing message: {e}")
    
    async def handle_bid_placed(self, event: Dict[str, Any]):
        """
        Handle BID_PLACED event.
        
        Notifications:
        - Send confirmation email to bidder
        - Notify other participants
        """
        try:
            event_id = event["eventId"]
            buyer_id = event["buyerId"]
            bid_amount = event["amount"]
            
            auctions = self.db["auctions"]
            users = self.db["users"]
            
            # Get auction details
            auction = await auctions.find_one({"_id": ObjectId(event_id)})
            if not auction:
                logger.warning(f"Auction not found: {event_id}")
                return
            
            # Get buyer details
            buyer = await users.find_one({"_id": ObjectId(buyer_id)})
            if not buyer:
                logger.warning(f"Buyer not found: {buyer_id}")
                return
            
            # Get seller details
            seller = await users.find_one({"_id": ObjectId(auction["createdBySellerId"])})
            if not seller:
                logger.warning(f"Seller not found: {auction['createdBySellerId']}")
                return
            
            # Send bid confirmation to buyer
            template = self.jinja_env.get_template("bid_confirmation.html")
            html_body = template.render(
                buyerName=buyer["firstName"],
                rfqName=auction["rfqName"],
                bidAmount=bid_amount,
                auctionLink=f"https://app.auction.example.com/auctions/{event_id}",
                bidCloseTime=auction["bidCloseTime"].isoformat()
            )
            
            if smtp_email_service.configured():
                await smtp_email_service.send_email(
                    recipient=buyer["email"],
                    subject=f"Bid Confirmation - {auction['rfqName']}",
                    html_body=html_body,
                )
            
            # Notify seller of new bid
            template = self.jinja_env.get_template("new_bid_notification.html")
            html_body = template.render(
                sellerName=seller["firstName"],
                rfqName=auction["rfqName"],
                bidAmount=bid_amount,
                buyerName=buyer["firstName"],
                auctionLink=f"https://app.auction.example.com/auctions/{event_id}"
            )
            
            if smtp_email_service.configured():
                await smtp_email_service.send_email(
                    recipient=seller["email"],
                    subject=f"New Bid Placed - {auction['rfqName']}",
                    html_body=html_body,
                )
            
            logger.info(f"BID_PLACED event handled: {event_id}")
        
        except Exception as e:
            logger.error(f"Error handling BID_PLACED event: {e}")
    
    async def handle_auction_extended(self, event: Dict[str, Any]):
        """
        Handle AUCTION_EXTENDED event.
        
        Notify all auction participants of extension.
        """
        try:
            event_id = event["eventId"]
            new_bid_close_time = event["newBidCloseTime"]
            
            auctions = self.db["auctions"]
            users = self.db["users"]
            bids = self.db["bids"]
            
            # Get auction
            auction = await auctions.find_one({"_id": ObjectId(event_id)})
            if not auction:
                logger.warning(f"Auction not found: {event_id}")
                return
            
            # Get all bidders for this auction
            bidders = await bids.find({"eventId": event_id}).distinct("buyerId")
            
            # Get seller
            seller = await users.find_one({"_id": ObjectId(auction["createdBySellerId"])})
            
            # Prepare email
            template = self.jinja_env.get_template("auction_extended.html")
            html_body = template.render(
                rfqName=auction["rfqName"],
                newBidCloseTime=new_bid_close_time,
                auctionLink=f"https://app.auction.example.com/auctions/{event_id}"
            )
            
            # Send to all bidders and seller
            recipients = []
            for bidder_id in bidders:
                bidder = await users.find_one({"_id": ObjectId(bidder_id)})
                if bidder:
                    recipients.append(bidder["email"])
            
            if seller:
                recipients.append(seller["email"])
            
            if recipients and smtp_email_service.configured():
                await smtp_email_service.send_bulk_email(
                    recipients=recipients,
                    subject=f"Auction Extended - {auction['rfqName']}",
                    html_body=html_body,
                )
            
            logger.info(f"AUCTION_EXTENDED event handled: {event_id}")
        
        except Exception as e:
            logger.error(f"Error handling AUCTION_EXTENDED event: {e}")
    
    async def handle_auction_closing_soon(self, event: Dict[str, Any]):
        """
        Handle AUCTION_CLOSING_SOON event.
        
        Alert participants that auction is closing soon.
        """
        try:
            event_id = event["eventId"]
            bid_close_time = event["bidCloseTime"]
            
            auctions = self.db["auctions"]
            users = self.db["users"]
            bids = self.db["bids"]
            
            # Get auction
            auction = await auctions.find_one({"_id": ObjectId(event_id)})
            if not auction:
                logger.warning(f"Auction not found: {event_id}")
                return
            
            # Get all bidders
            bidders = await bids.find({"eventId": event_id}).distinct("buyerId")
            
            # Prepare email
            template = self.jinja_env.get_template("auction_closing_soon.html")
            html_body = template.render(
                rfqName=auction["rfqName"],
                bidCloseTime=bid_close_time,
                minutesRemaining=5,
                auctionLink=f"https://app.auction.example.com/auctions/{event_id}"
            )
            
            # Send to bidders
            recipients = []
            for bidder_id in bidders:
                bidder = await users.find_one({"_id": ObjectId(bidder_id)})
                if bidder:
                    recipients.append(bidder["email"])
            
            if recipients and smtp_email_service.configured():
                await smtp_email_service.send_bulk_email(
                    recipients=recipients,
                    subject=f"Action Required: Auction Closing Soon - {auction['rfqName']}",
                    html_body=html_body,
                )
            
            logger.info(f"AUCTION_CLOSING_SOON event handled: {event_id}")
        
        except Exception as e:
            logger.error(f"Error handling AUCTION_CLOSING_SOON event: {e}")
    
    async def handle_auction_closed(self, event: Dict[str, Any]):
        """
        Handle AUCTION_CLOSED event.
        
        Send results to seller and winning bidder.
        """
        try:
            event_id = event["eventId"]
            winning_bid_id = event["winningBidId"]
            winning_amount = event["winningAmount"]
            
            auctions = self.db["auctions"]
            users = self.db["users"]
            bids = self.db["bids"]
            
            # Get auction
            auction = await auctions.find_one({"_id": ObjectId(event_id)})
            if not auction:
                logger.warning(f"Auction not found: {event_id}")
                return
            
            # Get seller
            seller = await users.find_one({"_id": ObjectId(auction["createdBySellerId"])})
            if not seller:
                logger.warning(f"Seller not found: {auction['createdBySellerId']}")
                return
            
            # Send results to seller
            template = self.jinja_env.get_template("auction_closed_seller.html")
            html_body = template.render(
                sellerName=seller["firstName"],
                rfqName=auction["rfqName"],
                winningAmount=winning_amount,
                participantCount=auction["participantCount"],
                auctionLink=f"https://app.auction.example.com/auctions/{event_id}"
            )
            
            if smtp_email_service.configured():
                await smtp_email_service.send_email(
                    recipient=seller["email"],
                    subject=f"Auction Closed - {auction['rfqName']}",
                    html_body=html_body,
                )
            
            # Send results to winning bidder
            if winning_bid_id:
                winning_bid = await bids.find_one({"_id": ObjectId(winning_bid_id)})
                if winning_bid:
                    winner = await users.find_one({"_id": ObjectId(winning_bid["buyerId"])})
                    if winner:
                        template = self.jinja_env.get_template("auction_closed_winner.html")
                        html_body = template.render(
                            winnerName=winner["firstName"],
                            rfqName=auction["rfqName"],
                            winningAmount=winning_amount,
                            sellerName=seller["firstName"],
                            auctionLink=f"https://app.auction.example.com/auctions/{event_id}"
                        )
                        
                        if smtp_email_service.configured():
                            await smtp_email_service.send_email(
                                recipient=winner["email"],
                                subject=f"Congratulations: You Won the Auction - {auction['rfqName']}",
                                html_body=html_body,
                            )
            
            logger.info(f"AUCTION_CLOSED event handled: {event_id}")
        
        except Exception as e:
            logger.error(f"Error handling AUCTION_CLOSED event: {e}")
    
    async def handle_registration_approved(self, event: Dict[str, Any]):
        """
        Handle REGISTRATION_APPROVED event.
        
        Send welcome email to newly approved user.
        """
        try:
            first_name = event["firstName"]
            email = event["email"]
            
            template = self.jinja_env.get_template("registration_approved.html")
            html_body = template.render(
                firstName=first_name,
                loginLink="https://app.auction.example.com/login",
                supportEmail=settings.SUPPORT_EMAIL
            )
            
            if smtp_email_service.configured():
                await smtp_email_service.send_email(
                    recipient=email,
                    subject="Welcome to British Auction System - Account Approved",
                    html_body=html_body,
                )
            
            logger.info(f"REGISTRATION_APPROVED event handled: {email}")
        
        except Exception as e:
            logger.error(f"Error handling REGISTRATION_APPROVED event: {e}")


async def main():
    """Main entry point."""
    service = NotificationService()
    await service.consume_events()


if __name__ == "__main__":
    asyncio.run(main())

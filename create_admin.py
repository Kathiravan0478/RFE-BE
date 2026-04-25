"""
Admin User Creation Script
Run this to easily create an admin user for the system
"""

import asyncio
from datetime import datetime, timezone
import os
import sys
from getpass import getpass

# Add parent directory to path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from security import hash_password
from config import settings
from motor.motor_asyncio import AsyncIOMotorClient


async def create_admin_user(email: str, password: str, first_name: str, last_name: str):
    """Create an admin user in MongoDB"""
    
    try:
        # Connect to MongoDB
        print(f"📡 Connecting to MongoDB: {settings.DATABASE_URL}")
        client = AsyncIOMotorClient(settings.DATABASE_URL)
        db = client[settings.DATABASE_NAME]
        users = db["users"]
        
        # Check if user already exists
        existing = await users.find_one({"email": email})
        if existing:
            print(f"❌ User with email {email} already exists!")
            await client.close()
            return False
        
        # Create admin user
        admin_user = {
            "email": email,
            "passwordHash": hash_password(password),
            "firstName": first_name,
            "lastName": last_name,
            "role": "Admin",
            "status": "Approved",
            "createdAt": datetime.now(timezone.utc),
            "updatedAt": datetime.now(timezone.utc),
            "consentTerms": True
        }
        
        result = await users.insert_one(admin_user)
        print(f"✅ Admin user created successfully!")
        print(f"   User ID: {result.inserted_id}")
        print(f"   Email: {email}")
        print(f"   Role: Admin")
        
        await client.close()
        return True
        
    except Exception as e:
        print(f"❌ Error creating admin user: {e}")
        return False


async def list_users():
    """List all users in the database"""
    
    try:
        client = AsyncIOMotorClient(settings.DATABASE_URL)
        db = client[settings.DATABASE_NAME]
        users = db["users"]
        
        user_list = await users.find({}).to_list(None)
        
        if not user_list:
            print("No users found in database")
            return
        
        print("\n📋 Users in Database:")
        print("-" * 80)
        for user in user_list:
            print(f"  Email: {user['email']}")
            print(f"  Role: {user.get('role', 'N/A')}")
            print(f"  Status: {user.get('status', 'N/A')}")
            print(f"  Created: {user.get('createdAt', 'N/A')}")
            print("-" * 80)
        
        await client.close()
        
    except Exception as e:
        print(f"❌ Error listing users: {e}")


async def main():
    """Main menu"""
    
    print("\n" + "=" * 80)
    print("🔐 ADMIN USER CREATION UTILITY")
    print("=" * 80)
    
    while True:
        print("\nOptions:")
        print("  1. Create new admin user")
        print("  2. List all users")
        print("  3. Exit")
        
        choice = input("\nSelect option (1-3): ").strip()
        
        if choice == "1":
            print("\n📝 Creating new admin user...")
            email = input("Email: ").strip()
            
            if not email or "@" not in email:
                print("❌ Invalid email!")
                continue
            
            password = getpass("Password: ")
            if len(password) < 8:
                print("❌ Password must be at least 8 characters!")
                continue
            
            password_confirm = getpass("Confirm password: ")
            if password != password_confirm:
                print("❌ Passwords don't match!")
                continue
            
            first_name = input("First name: ").strip()
            last_name = input("Last name: ").strip()
            
            if not first_name or not last_name:
                print("❌ First name and last name required!")
                continue
            
            success = await create_admin_user(email, password, first_name, last_name)
            if success:
                print("\n✅ Admin user ready to login!")
        
        elif choice == "2":
            await list_users()
        
        elif choice == "3":
            print("\n👋 Goodbye!")
            break
        
        else:
            print("❌ Invalid option!")


if __name__ == "__main__":
    print("\n" + "=" * 80)
    print("🚀 Starting Admin User Creation Utility...")
    print("=" * 80)
    
    print("\n⚠️  Make sure:")
    print("   1. MongoDB Atlas is running and accessible")
    print("   2. .env file is configured with DATABASE_URL")
    print("   3. You have the required permissions")
    
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n\n⚠️  Interrupted by user")
    except Exception as e:
        print(f"\n\n❌ Fatal error: {e}")
        sys.exit(1)

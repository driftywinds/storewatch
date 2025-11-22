#!/usr/bin/env python3

import os
import json
import logging
import asyncio
import aiohttp
from datetime import datetime
from typing import Dict, List, Optional
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, ChatMember
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters
)
from telegram.constants import ParseMode, ChatType
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

# Configure logging
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# Data storage files
DATA_DIR = os.getenv('DATA_DIR', './data')
DATA_FILE = os.path.join(DATA_DIR, 'monitored_apps_gt.json')

# Configuration from environment
ADMIN_USER_ID = int(os.getenv('ADMIN_USER_ID', '0'))
ALLOWED_GROUP_ID = int(os.getenv('ALLOWED_GROUP_ID', '0'))
ALLOWED_TOPIC_ID = int(os.getenv('ALLOWED_TOPIC_ID', '0'))  # 0 means general topic

# Telegram's anonymous admin user ID
ANONYMOUS_ADMIN_ID = 1087968824

# Ensure data directory exists
try:
    os.makedirs(DATA_DIR, exist_ok=True)
except PermissionError:
    logger.error(f"Permission denied creating directory: {DATA_DIR}")
    logger.error("Please ensure the directory exists or use a different DATA_DIR")
    raise

class AppStoreMonitor:
    """Handles App Store API interactions"""
    
    BASE_URL = "https://itunes.apple.com/lookup"
    
    # Headers to mimic a browser request
    HEADERS = {
        'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'application/json, text/javascript, */*; q=0.01',
        'Accept-Language': 'en-US,en;q=0.9',
        'Accept-Encoding': 'gzip, deflate, br',
        'Connection': 'keep-alive'
    }
    
    @staticmethod
    async def fetch_app_info(session: aiohttp.ClientSession, app_id: str) -> Optional[Dict]:
        """Fetch app information from iTunes API"""
        try:
            # Try as numeric ID first
            params = {'id': app_id} if app_id.isdigit() else {'bundleId': app_id}
            
            async with session.get(
                AppStoreMonitor.BASE_URL, 
                params=params,
                headers=AppStoreMonitor.HEADERS
            ) as response:
                if response.status == 200:
                    # Force content type to be treated as JSON
                    text = await response.text()
                    data = json.loads(text)
                    if data.get('resultCount', 0) > 0:
                        return data['results'][0]
            return None
        except json.JSONDecodeError as e:
            logger.error(f"JSON decode error for {app_id}: {e}")
            return None
        except Exception as e:
            logger.error(f"Error fetching app info for {app_id}: {e}")
            return None
    
    @staticmethod
    def extract_app_id_from_url(url: str) -> Optional[str]:
        """Extract app ID from App Store URL"""
        # URL format: https://apps.apple.com/us/app/app-name/id123456789
        if 'id' in url:
            parts = url.split('id')
            if len(parts) > 1:
                app_id = ''.join(filter(str.isdigit, parts[1].split('?')[0]))
                return app_id if app_id else None
        return None

class DataManager:
    """Manages persistent data storage"""
    
    @staticmethod
    def load_data() -> Dict:
        """Load monitored apps data"""
        if os.path.exists(DATA_FILE):
            try:
                with open(DATA_FILE, 'r') as f:
                    return json.load(f)
            except Exception as e:
                logger.error(f"Error loading data: {e}")
        return {'apps': {}}
    
    @staticmethod
    def save_data(data: Dict) -> None:
        """Save monitored apps data"""
        try:
            with open(DATA_FILE, 'w') as f:
                json.dump(data, f, indent=2)
        except Exception as e:
            logger.error(f"Error saving data: {e}")

def is_dm(chat_type: str) -> bool:
    """Check if the chat is a private DM"""
    return chat_type == ChatType.PRIVATE

def is_admin_user(user_id: int) -> bool:
    """Check if user ID matches the admin"""
    return user_id == ADMIN_USER_ID

async def is_user_admin_in_group(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Check if user is admin in group context - handles anonymous admins"""
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    
    # Check if it's the configured admin user
    if user_id == ADMIN_USER_ID:
        return True
    
    # Check if it's an anonymous admin
    if user_id == ANONYMOUS_ADMIN_ID:
        # Anonymous admin detected - verify they have admin rights in the group
        try:
            chat_member = await context.bot.get_chat_member(chat_id, ADMIN_USER_ID)
            # If the configured admin is an admin in the group, allow anonymous admin commands
            if chat_member.status in ['creator', 'administrator']:
                logger.info(f"Anonymous admin command accepted in chat {chat_id}")
                return True
        except Exception as e:
            logger.warning(f"Could not verify anonymous admin: {e}")
            # Fallback: allow anonymous admins in the configured group
            if chat_id == ALLOWED_GROUP_ID:
                logger.info(f"Anonymous admin allowed in configured group {chat_id}")
                return True
    
    return False

def is_allowed_chat(chat_id: int, message_thread_id: Optional[int] = None) -> bool:
    """Check if the chat and topic are allowed"""
    if chat_id != ALLOWED_GROUP_ID:
        return False
    
    # If ALLOWED_TOPIC_ID is 0, allow general topic (None or 0)
    if ALLOWED_TOPIC_ID == 0:
        return message_thread_id is None or message_thread_id == 0
    
    # Otherwise, check for specific topic
    return message_thread_id == ALLOWED_TOPIC_ID

async def check_permissions(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """
    Check if user has permissions based on context:
    - In DMs: Only the admin user can interact
    - In groups: Admin user or anonymous admin in the configured group/topic
    """
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    chat_type = update.effective_chat.type
    message_thread_id = update.message.message_thread_id if update.message else None
    
    # In DMs, only allow the admin user
    if is_dm(chat_type):
        if not is_admin_user(user_id):
            # Silently ignore messages from non-admin users in DM
            logger.info(f"Ignoring DM from non-admin user {user_id}")
            return False
        return True
    
    # In groups, check both admin status and allowed chat
    if not await is_user_admin_in_group(update, context):
        await update.message.reply_text(
            "❌ Only the bot admin can use this command.",
            message_thread_id=message_thread_id
        )
        return False
    
    if not is_allowed_chat(chat_id, message_thread_id):
        await update.message.reply_text(
            "❌ This bot can only be used in the configured group and topic.",
            message_thread_id=message_thread_id
        )
        return False
    
    return True

# Bot command handlers
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Start command handler"""
    if not await check_permissions(update, context):
        return
    
    chat_type = update.effective_chat.type
    message_thread_id = update.message.message_thread_id if not is_dm(chat_type) else None
    
    if is_dm(chat_type):
        welcome_message = (
            "👋 *App Store Version Monitor - Admin Panel*\n\n"
            "Welcome to the admin control panel! You can manage all bot settings from here.\n\n"
            "*Available Commands:*\n"
            "/add - Add an app to monitor\n"
            "/list - View all monitored apps\n"
            "/remove - Remove an app from monitoring\n"
            "/status - Check monitoring status\n"
            "/config - Show current configuration\n"
            "/help - Show this help message\n\n"
            "💡 *Tip:* All commands work here in DM for easier management!\n\n"
            "🔔 Updates are posted to your configured group/topic automatically."
        )
    else:
        welcome_message = (
            "👋 *App Store Version Monitor - Group Topic Edition*\n\n"
            "This bot monitors iOS app versions and posts updates to this topic.\n\n"
            "*Admin Commands:*\n"
            "/add - Add an app to monitor (ID, bundle ID, or URL)\n"
            "/list - View all monitored apps\n"
            "/remove - Remove an app from monitoring\n"
            "/status - Check monitoring status\n"
            "/config - Show current configuration\n"
            "/help - Show this help message\n\n"
            "Apps are checked every hour for updates! 🔄\n\n"
            "_Note: Only the bot admin can manage apps._\n"
            "_✓ Anonymous admin mode supported!_\n"
            "_💬 You can also manage the bot via DM!_"
        )
    
    await update.message.reply_text(
        welcome_message, 
        parse_mode=ParseMode.MARKDOWN,
        message_thread_id=message_thread_id
    )

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Help command handler"""
    await start(update, context)

async def config_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show current configuration"""
    if not await check_permissions(update, context):
        return
    
    chat_type = update.effective_chat.type
    message_thread_id = update.message.message_thread_id if not is_dm(chat_type) else None
    user_id = update.effective_user.id
    
    if is_dm(chat_type):
        admin_status = f"👤 Admin (You)"
    else:
        admin_status = "👤 Anonymous Admin" if user_id == ANONYMOUS_ADMIN_ID else f"👤 User ID: {user_id}"
    
    config_message = (
        "*Current Configuration:*\n\n"
        f"{admin_status}\n"
        f"👤 Admin User ID: `{ADMIN_USER_ID}`\n"
        f"👥 Allowed Group ID: `{ALLOWED_GROUP_ID}`\n"
        f"💬 Allowed Topic ID: `{ALLOWED_TOPIC_ID if ALLOWED_TOPIC_ID != 0 else 'General (0)'}`\n"
        f"📁 Data Directory: `{DATA_DIR}`\n\n"
        "_These are configured via environment variables._"
    )
    await update.message.reply_text(
        config_message,
        parse_mode=ParseMode.MARKDOWN,
        message_thread_id=message_thread_id
    )

async def add_app(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Add app to monitor"""
    if not await check_permissions(update, context):
        return
    
    chat_type = update.effective_chat.type
    message_thread_id = update.message.message_thread_id if not is_dm(chat_type) else None
    
    if not context.args:
        await update.message.reply_text(
            "Please provide an App Store URL, App ID, or Bundle ID.\n\n"
            "Examples:\n"
            "`/add https://apps.apple.com/us/app/telegram/id686449807`\n"
            "`/add 686449807`\n"
            "`/add ph.telegra.Telegraph`",
            parse_mode=ParseMode.MARKDOWN,
            message_thread_id=message_thread_id
        )
        return
    
    app_identifier = context.args[0]
    
    # Extract app ID from URL if needed
    if app_identifier.startswith('http'):
        extracted_id = AppStoreMonitor.extract_app_id_from_url(app_identifier)
        if extracted_id:
            app_identifier = extracted_id
        else:
            await update.message.reply_text(
                "❌ Could not extract App ID from URL.",
                message_thread_id=message_thread_id
            )
            return
    
    # Fetch app info
    status_msg = await update.message.reply_text(
        "🔍 Fetching app information...",
        message_thread_id=message_thread_id
    )
    
    async with aiohttp.ClientSession() as session:
        app_info = await AppStoreMonitor.fetch_app_info(session, app_identifier)
    
    if not app_info:
        await status_msg.edit_text(
            "❌ Could not find app. Please check the ID/URL and try again."
        )
        return
    
    # Store app data
    data = DataManager.load_data()
    track_id = str(app_info['trackId'])
    
    data['apps'][track_id] = {
        'name': app_info['trackName'],
        'version': app_info['version'],
        'bundle_id': app_info['bundleId'],
        'track_id': track_id,
        'url': app_info['trackViewUrl'],
        'added_at': datetime.now().isoformat(),
        'added_by': update.effective_user.id,
        'last_checked': datetime.now().isoformat()
    }
    
    DataManager.save_data(data)
    
    location_msg = "Updates will be posted to the configured topic! 🔔" if is_dm(chat_type) else "Updates will be posted to this topic! 🔔"
    
    await status_msg.edit_text(
        f"✅ *Added to monitoring:*\n\n"
        f"📱 {app_info['trackName']}\n"
        f"📊 Current Version: `{app_info['version']}`\n"
        f"🆔 Bundle ID: `{app_info['bundleId']}`\n\n"
        f"{location_msg}",
        parse_mode=ParseMode.MARKDOWN
    )

async def list_apps(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """List monitored apps"""
    if not await check_permissions(update, context):
        return
    
    chat_type = update.effective_chat.type
    message_thread_id = update.message.message_thread_id if not is_dm(chat_type) else None
    data = DataManager.load_data()
    apps = data.get('apps', {})
    
    if not apps:
        await update.message.reply_text(
            "No apps are being monitored yet. Use /add to start!",
            message_thread_id=message_thread_id
        )
        return
    
    message = "📱 *Monitored Apps:*\n\n"
    
    for track_id, app_data in apps.items():
        message += (
            f"• *{app_data['name']}*\n"
            f"  Version: `{app_data['version']}`\n"
            f"  ID: `{track_id}`\n\n"
        )
    
    message += f"Total: {len(apps)} app(s)"
    await update.message.reply_text(
        message,
        parse_mode=ParseMode.MARKDOWN,
        message_thread_id=message_thread_id
    )

async def remove_app(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Remove app from monitoring"""
    if not await check_permissions(update, context):
        return
    
    chat_type = update.effective_chat.type
    message_thread_id = update.message.message_thread_id if not is_dm(chat_type) else None
    data = DataManager.load_data()
    apps = data.get('apps', {})
    
    if not apps:
        await update.message.reply_text(
            "No apps are being monitored.",
            message_thread_id=message_thread_id
        )
        return
    
    # Create keyboard with app list
    keyboard = []
    for track_id, app_data in apps.items():
        keyboard.append([
            InlineKeyboardButton(
                f"🗑️ {app_data['name']}",
                callback_data=f"remove_{track_id}"
            )
        ])
    
    keyboard.append([InlineKeyboardButton("❌ Cancel", callback_data="cancel")])
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    await update.message.reply_text(
        "Select an app to remove:",
        reply_markup=reply_markup,
        message_thread_id=message_thread_id
    )

async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle button callbacks"""
    query = update.callback_query
    await query.answer()
    
    # Check if user is admin (supports anonymous admin in groups, only admin in DMs)
    user_id = query.from_user.id
    chat_type = query.message.chat.type
    is_admin = False
    
    if is_dm(chat_type):
        # In DMs, only the actual admin user
        is_admin = is_admin_user(user_id)
    else:
        # In groups, allow anonymous admin too
        is_admin = (user_id == ADMIN_USER_ID or user_id == ANONYMOUS_ADMIN_ID)
    
    if not is_admin:
        await query.edit_message_text("❌ Only the admin can do this.")
        return
    
    if query.data == "cancel":
        await query.edit_message_text("❌ Cancelled")
        return
    
    if query.data.startswith("remove_"):
        track_id = query.data.replace("remove_", "")
        data = DataManager.load_data()
        apps = data.get('apps', {})
        
        if track_id in apps:
            app_name = apps[track_id]['name']
            del apps[track_id]
            DataManager.save_data(data)
            await query.edit_message_text(
                f"✅ Removed *{app_name}* from monitoring",
                parse_mode=ParseMode.MARKDOWN
            )
        else:
            await query.edit_message_text("❌ App not found")

async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show monitoring status"""
    if not await check_permissions(update, context):
        return
    
    chat_type = update.effective_chat.type
    message_thread_id = update.message.message_thread_id if not is_dm(chat_type) else None
    data = DataManager.load_data()
    apps = data.get('apps', {})
    app_count = len(apps)
    
    message = (
        f"*Monitoring Status*\n\n"
        f"📱 Monitored Apps: {app_count}\n"
        f"⏰ Check Interval: Every hour\n"
        f"💬 Topic ID: {ALLOWED_TOPIC_ID if ALLOWED_TOPIC_ID != 0 else 'General'}\n"
        f"👥 Group ID: `{ALLOWED_GROUP_ID}`\n"
        f"🕐 Current Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
    )
    
    await update.message.reply_text(
        message,
        parse_mode=ParseMode.MARKDOWN,
        message_thread_id=message_thread_id
    )

async def check_updates(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Background job to check for app updates"""
    logger.info("Running scheduled update check...")
    data = DataManager.load_data()
    apps = data.get('apps', {})
    
    if not apps:
        logger.info("No apps to check")
        return
    
    async with aiohttp.ClientSession() as session:
        for track_id, app_data in list(apps.items()):
            try:
                # Fetch current app info
                current_info = await AppStoreMonitor.fetch_app_info(session, track_id)
                
                if current_info:
                    current_version = current_info['version']
                    stored_version = app_data['version']
                    
                    # Check if version changed
                    if current_version != stored_version:
                        logger.info(f"Update detected: {app_data['name']} {stored_version} -> {current_version}")
                        
                        # Send notification to group topic
                        message = (
                            f"🔔 *App Update Detected*\n\n"
                            f"📱 *{app_data['name']}*\n"
                            f"📊 Version: `{stored_version}` → `{current_version}`\n"
                            f"🔗 [View on App Store]({app_data['url']})\n"
                            f"⏰ {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
                        )
                        
                        try:
                            await context.bot.send_message(
                                chat_id=ALLOWED_GROUP_ID,
                                text=message,
                                parse_mode=ParseMode.MARKDOWN,
                                disable_web_page_preview=True,
                                message_thread_id=ALLOWED_TOPIC_ID if ALLOWED_TOPIC_ID != 0 else None
                            )
                        except Exception as e:
                            logger.error(f"Error sending notification: {e}")
                        
                        # Update stored version
                        apps[track_id]['version'] = current_version
                        apps[track_id]['last_checked'] = datetime.now().isoformat()
                    else:
                        apps[track_id]['last_checked'] = datetime.now().isoformat()
                
                # Small delay to avoid rate limiting
                await asyncio.sleep(1)
                
            except Exception as e:
                logger.error(f"Error checking app {track_id}: {e}")
    
    # Save updated data
    DataManager.save_data(data)

def main() -> None:
    """Start the bot"""
    # Get bot token from environment
    token = os.getenv('TELEGRAM_BOT_TOKEN')
    if not token:
        logger.error("TELEGRAM_BOT_TOKEN not found in environment variables!")
        logger.error("Please create a .env file with: TELEGRAM_BOT_TOKEN=your_token_here")
        raise ValueError("TELEGRAM_BOT_TOKEN environment variable not set")
    
    # Check if admin and group are configured
    if ADMIN_USER_ID == 0:
        logger.error("ADMIN_USER_ID not configured!")
        logger.error("Please set ADMIN_USER_ID in your .env file")
        raise ValueError("ADMIN_USER_ID must be set")
    
    if ALLOWED_GROUP_ID == 0:
        logger.error("ALLOWED_GROUP_ID not configured!")
        logger.error("Please set ALLOWED_GROUP_ID in your .env file")
        raise ValueError("ALLOWED_GROUP_ID must be set")
    
    logger.info(f"Bot configured - Admin: {ADMIN_USER_ID}, Group: {ALLOWED_GROUP_ID}, Topic: {ALLOWED_TOPIC_ID}")
    logger.info("Anonymous admin support enabled in groups!")
    logger.info("DM management enabled for admin user!")
    
    # Create application
    application = Application.builder().token(token).build()
    
    # Register handlers
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("config", config_command))
    application.add_handler(CommandHandler("add", add_app))
    application.add_handler(CommandHandler("list", list_apps))
    application.add_handler(CommandHandler("remove", remove_app))
    application.add_handler(CommandHandler("status", status_command))
    application.add_handler(CallbackQueryHandler(button_callback))
    
    # Schedule hourly checks
    job_queue = application.job_queue
    job_queue.run_repeating(check_updates, interval=3600, first=10)
    
    logger.info("Bot started. Checking for updates every hour.")
    logger.info(f"Posting updates to Group ID: {ALLOWED_GROUP_ID}, Topic ID: {ALLOWED_TOPIC_ID}")
    
    # Start the bot
    application.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == '__main__':
    main()

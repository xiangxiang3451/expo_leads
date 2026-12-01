import asyncio
import logging
import os
import sqlite3

from telegram import (
    BotCommand,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    Update,
)
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

from app import app as flask_app
from db import get_db


logger = logging.getLogger(__name__)

# Four stages of lead entry.
COMPANY, CONTACT, PRODUCT, CONFIRM = range(4)

# Handle text messages in private chats.
PRIVATE = filters.ChatType.PRIVATE
TEXT = PRIVATE & filters.TEXT & ~filters.COMMAND


def save_lead(lead):
    """Save a lead using the Flask application's database configuration."""
    with flask_app.app_context():
        with get_db() as connection:
            cursor = connection.execute(
                """
                INSERT INTO leads (company, contact, product, status)
                VALUES (?, ?, ?, ?)
                """,
                (
                    lead["company"],
                    lead["contact"],
                    lead["product"],
                    "pending",
                ),
            )
            lead_id = cursor.lastrowid

        return lead_id


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show the available commands."""
    await update.message.reply_text(
        "Welcome to the Trade Show Lead Tracker.\n\n"
        "/new - Add a lead\n"
        "/cancel - Cancel the current entry\n"
        "/help - Show instructions"
    )


async def begin_lead(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Create a draft for the current user and start lead entry."""
    context.user_data["lead_draft"] = {}

    await update.message.reply_text(
        "Enter the company name (up to 200 characters).\n"
        "Send /cancel at any time to cancel.",
        reply_markup=ReplyKeyboardRemove(),
    )

    return COMPANY


async def read_text(update, label, limit):
    """Check that the message contains text within the character limit."""
    value = update.message.text.strip()

    if not value:
        await update.message.reply_text(
            f"Please fill in the {label} field and try again."
        )
        return None

    if len(value) > limit:
        await update.message.reply_text(
            f"Use no more than {limit} characters for {label}. Please try again."
        )
        return None

    return value


async def receive_company(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Store the company name and ask for the contact's name."""
    value = await read_text(update, "Company Name", 200)

    if value is None:
        return COMPANY

    context.user_data["lead_draft"]["company"] = value

    await update.message.reply_text(
        "Enter the contact's name (up to 200 characters)."
    )

    return CONTACT


async def receive_contact(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Store the contact's name and ask for the product requirements."""
    value = await read_text(update, "Contact Name", 200)

    if value is None:
        return CONTACT

    context.user_data["lead_draft"]["contact"] = value

    await update.message.reply_text(
        "Enter the product requirements (up to 2000 characters)."
    )

    return PRODUCT


async def receive_product(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Store the product requirements and show the draft for confirmation."""
    value = await read_text(update, "Product Requirements", 2000)

    if value is None:
        return PRODUCT

    lead = context.user_data["lead_draft"]
    lead["product"] = value

    await update.message.reply_text(
        "Review the lead details before saving.\n\n"
        f"Company Name: {lead['company']}\n"
        f"Contact Name: {lead['contact']}\n"
        "Initial Status: Awaiting Contact\n\n"
        "The next message contains the product requirements."
    )

    # Send the requirements separately to keep long entries within the message limit.
    await update.message.reply_text(
        f"Product Requirements\n{lead['product']}",
        reply_markup=ReplyKeyboardMarkup(
            [["Save Lead", "Cancel Entry"]],
            resize_keyboard=True,
            one_time_keyboard=True,
        ),
    )

    return CONFIRM


async def confirm_lead(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Save the lead to the database after confirmation."""
    text = update.message.text.strip()

    if text == "Cancel Entry":
        return await cancel(update, context)

    if text != "Save Lead":
        await update.message.reply_text(
            'Tap "Save Lead" to confirm, or send /cancel to cancel.'
        )
        return CONFIRM

    lead = context.user_data["lead_draft"]
    lead_id = lead.get("saved_id")

    if lead_id is None:
        try:
            # Run the synchronous database operation in a worker thread.
            lead_id = await asyncio.to_thread(
                save_lead,
                dict(lead),
            )
        except sqlite3.Error:
            logger.exception("Failed to save the lead")

            await update.message.reply_text(
                'Could not save the lead. Send "Save Lead" again later '
                "to retry, or send /cancel to cancel."
            )
            return CONFIRM

        # Keep the saved ID so a failed reply can be retried without inserting a duplicate.
        lead["saved_id"] = lead_id

    await update.message.reply_text(
        f"Lead #{lead_id} saved. Status: Awaiting Contact.\n"
        "Refresh the web page to see it. Send /new to add another lead.",
        reply_markup=ReplyKeyboardRemove(),
    )

    context.user_data.pop("lead_draft", None)

    return ConversationHandler.END


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """End the current user's entry and clear their draft."""
    lead = context.user_data.pop("lead_draft", {})

    if lead.get("saved_id") is not None:
        text = (
            f"Lead #{lead['saved_id']} has already been saved. "
            "You can view it on the web page."
        )
    else:
        text = "Entry canceled. Send /new to start again."

    await update.message.reply_text(
        text,
        reply_markup=ReplyKeyboardRemove(),
    )

    return ConversationHandler.END


async def reminder(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Respond to messages the bot does not recognize."""
    await update.message.reply_text(
        "Reply with text as prompted. "
        "Send /new to add a lead or /cancel to cancel."
    )


async def set_commands(application):
    """Set up the Telegram command menu."""
    await application.bot.set_my_commands(
        [
            BotCommand("start", "Show instructions"),
            BotCommand("new", "Add a lead"),
            BotCommand("cancel", "Cancel the current entry"),
            BotCommand("help", "Show instructions"),
        ]
    )


async def on_error(update, context):
    """Log the error and notify the user if possible."""
    logger.error(
        "Could not process the update. Error type: %s",
        type(context.error).__name__,
    )

    if isinstance(update, Update) and update.effective_message is not None:
        try:
            await update.effective_message.reply_text(
                "Could not process your message. Send /new to start again. "
                "You can view saved leads on the web page."
            )
        except TelegramError:
            logger.warning("Could not send a reply on Telegram")


def build_application(token):
    """Create the bot and register its commands and conversation handlers."""
    application = (
        Application.builder()
        .token(token)
        .concurrent_updates(False)
        .post_init(set_commands)
        .build()
    )

    conversation = ConversationHandler(
        entry_points=[
            CommandHandler("new", begin_lead, filters=PRIVATE),
        ],
        states={
            COMPANY: [
                MessageHandler(TEXT, receive_company),
            ],
            CONTACT: [
                MessageHandler(TEXT, receive_contact),
            ],
            PRODUCT: [
                MessageHandler(TEXT, receive_product),
            ],
            CONFIRM: [
                MessageHandler(TEXT, confirm_lead),
            ],
        },
        fallbacks=[
            CommandHandler("cancel", cancel, filters=PRIVATE),
            CommandHandler(
                ["start", "help"],
                start,
                filters=PRIVATE,
            ),
            MessageHandler(PRIVATE, reminder),
        ],
        allow_reentry=True,
        per_chat=True,
        per_user=True,
    )

    application.add_handler(conversation)

    application.add_handler(
        CommandHandler(
            ["start", "help"],
            start,
            filters=PRIVATE,
        )
    )

    application.add_handler(
        CommandHandler(
            "cancel",
            cancel,
            filters=PRIVATE,
        )
    )

    application.add_handler(
        MessageHandler(PRIVATE, reminder)
    )

    application.add_error_handler(on_error)

    return application


def main():
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()

    if not token:
        raise RuntimeError(
            "Set TELEGRAM_BOT_TOKEN in the .env file."
        )

    # Check that the database has been initialized before starting the bot.
    try:
        with flask_app.app_context():
            get_db().execute(
                """
                SELECT company, contact, product, status
                FROM leads
                LIMIT 1
                """
            )
    except sqlite3.Error as error:
        raise RuntimeError(
            "Run 'python -m flask --app app init-db' "
            "to initialize the database first."
        ) from error

    application = build_application(token)

    logger.info(
        "Starting the bot with database %s",
        flask_app.config["DATABASE"],
    )

    application.run_polling(
        allowed_updates=["message"],
        drop_pending_updates=False,
    )


if __name__ == "__main__":
    logging.basicConfig(
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        level=logging.INFO,
    )

    # Suppress routine HTTP request logs because request URLs contain the bot token.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    main()
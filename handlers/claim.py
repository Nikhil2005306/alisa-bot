# handlers/claim.py

import sqlite3
import random
import time
import asyncio
from pyrogram import filters
from pyrogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery
from config import app

# ---------------- Connect to your main DB ----------------
db = sqlite3.connect("waifu_bot.db", check_same_thread=False)
cursor = db.cursor()

# ---------------- Ensure user claims table exists ----------------
cursor.execute("""
CREATE TABLE IF NOT EXISTS user_claims (
    user_id INTEGER PRIMARY KEY,
    last_claim INTEGER DEFAULT 0
)
""")
db.commit()

# Public identifiers / links for checks
SUPPORT_USERNAME = "Alisabotsupport"                  # support group username (without @)
UPDATE_CHANNEL_USERNAME = "AlisaMikhailovnaKujoui"    # update channel username (without @)
SUPPORT_LINK = "https://t.me/Alisabotsupport"
UPDATE_LINK = "https://t.me/AlisaMikhailovnaKujoui"


# cooldown seconds (24 hours)
COOLDOWN = 86400


async def is_member_of(client, chat_username: str, user_id: int) -> bool:
    """
    Returns True if user_id is a member of chat_username (public username).
    If any error occurs or status indicates left/kicked, returns False.
    """
    try:
        chat = "@" + chat_username if not chat_username.startswith("@") else chat_username
        member = await client.get_chat_member(chat, user_id)
        status = getattr(member, "status", "")
        if status in ("left", "kicked"):
            return False
        return True
    except Exception:
        # if we can't determine membership (private channel, API error, etc.) treat as not member
        return False


def get_remaining_cooldown(user_id: int) -> int:
    """
    Returns remaining seconds of cooldown (0 if available).
    """
    cursor.execute("SELECT last_claim FROM user_claims WHERE user_id=?", (user_id,))
    row = cursor.fetchone()
    current_time = int(time.time())
    if row:
        last_claim = row[0]
        if current_time - last_claim < COOLDOWN:
            return COOLDOWN - (current_time - last_claim)
    return 0


async def give_reward(client, chat_id: int, user_id: int, username: str, reply_to_message_id: int = None):
    """
    Performs the reward flow:
    - double-check cooldown
    - pick random waifu from waifu_cards
    - update last_claim in DB
    - send reactions (real reactions if possible), send temporary emoji message and delete it
    - send the waifu card (photo/video)
    Returns a tuple (success: bool, text_if_not_successful: str)
    """
    # Check cooldown again
    remaining = get_remaining_cooldown(user_id)
    if remaining > 0:
        hours = remaining // 3600
        minutes = (remaining % 3600) // 60
        return False, f"⏳ You already claimed a waifu! Come back in {hours}h {minutes}m."

    # Fetch waifu cards
    cursor.execute("SELECT id, name, anime, rarity, event, media_type, media_file FROM waifu_cards")
    waifus = cursor.fetchall()
    if not waifus:
        return False, "❌ No waifus available yet."

    waifu = random.choice(waifus)
    waifu_id, name, anime, rarity, event, media_type, media_file = waifu

    # Update last claim time now (we do this before sending to prevent race)
    current_time = int(time.time())
    cursor.execute("INSERT OR REPLACE INTO user_claims (user_id, last_claim) VALUES (?, ?)", (user_id, current_time))
    db.commit()

    # Reaction sequence (try send_reaction only if we have a message id)
    if reply_to_message_id is not None:
        try:
            for e in REACTION_EMOJIS:
                try:
                    await client.send_reaction(chat_id=chat_id, message_id=reply_to_message_id, emoji=e)
                except Exception:
                    # ignore single-emoji failure
                    pass
        except Exception:
            pass

    # Fallback visual: temporary emoji message then delete (reply if possible)
    try:
        if reply_to_message_id is not None:
            temp = await client.send_message(chat_id=chat_id, text=" ".join(REACTION_EMOJIS), reply_to_message_id=reply_to_message_id)
        else:
            temp = await client.send_message(chat_id=chat_id, text=" ".join(REACTION_EMOJIS))
        await asyncio.sleep(0.6)
        try:
            await temp.delete()
        except Exception:
            pass
    except Exception:
        pass

    # Prepare profile text
    profile_text = (
        f"🌸 Yay~ you caught a cutie! 🌸\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"🆔 𝐖𝐚𝐢𝐟𝐮 𝐈𝐃: {waifu_id}\n"
        f"✨ 𝐍𝐚𝐦𝐞: {name}\n"
        f"⛩️ 𝐀𝐧𝐢𝐦𝐞: {anime}\n"
        f"💖 𝐑𝐚𝐫𝐢𝐭𝐲: {rarity}\n"
        f"🎀 𝐄𝐯𝐞𝐧𝐭/𝐓𝐡𝐞𝐦𝐞: {event}\n"
        f"🕊️ 𝐂𝐥𝐚𝐢𝐦𝐞𝐝 𝐛𝐲: {username}\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"⏳ Next claim ready in 24h~ 💫🎀"
    )

    # Send waifu card
    try:
        if media_type == "photo":
            if reply_to_message_id is not None:
                await client.send_photo(chat_id=chat_id, photo=media_file, caption=profile_text, reply_to_message_id=reply_to_message_id)
            else:
                await client.send_photo(chat_id=chat_id, photo=media_file, caption=profile_text)
        else:
            if reply_to_message_id is not None:
                await client.send_video(chat_id=chat_id, video=media_file, caption=profile_text, reply_to_message_id=reply_to_message_id)
            else:
                await client.send_video(chat_id=chat_id, video=media_file, caption=profile_text)
    except Exception:
        # if sending fails, still consider reward "given" because DB was updated; but notify
        try:
            await client.send_message(chat_id=chat_id, text="✅ Claimed (but failed to deliver media).")
        except Exception:
            pass

    return True, None


# ---------------- /claim Command ----------------
@app.on_message(filters.command("claim"))
async def claim_waifu(client, message: Message):
    user_id = message.from_user.id
    username = message.from_user.first_name

    # Check cooldown first
    remaining = get_remaining_cooldown(user_id)
    if remaining > 0:
        hours = remaining // 3600
        minutes = (remaining % 3600) // 60
        await message.reply_text(f"⏳ You already claimed a waifu! Come back in {hours}h {minutes}m.")
        return

    # Check membership
    joined_support = await is_member_of(client, SUPPORT_USERNAME, user_id)
    joined_update = await is_member_of(client, UPDATE_CHANNEL_USERNAME, user_id)

    if joined_support and joined_update:
        # Direct reward
        success, info = await give_reward(client, message.chat.id, user_id, username, reply_to_message_id=message.id)
        if not success:
            await message.reply_text(info)
        return

    # Not joined -> send join buttons + "I've joined" inline button (callback_data includes user id)
    buttons = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("💬 Join Support Group", url=SUPPORT_LINK)],
            [InlineKeyboardButton("📢 Join Update Channel", url=UPDATE_LINK)],
            [InlineKeyboardButton("✅ I've joined", callback_data=f"claim_joined:{user_id}")]
        ]
    )

    await message.reply_text(
        "🔒 You must join both the Support Group and the Update Channel to claim rewards.\n\n"
        "Use the buttons below to join, then press ✅ I've joined to re-check membership.",
        reply_markup=buttons
    )


# ---------------- Callback to re-check membership after user joins ----------------
@app.on_callback_query(filters.regex(r"^claim_joined:(\d+)$"))
async def claim_joined_cb(client, callback: CallbackQuery):
    """
    Callback handler for "I've joined" button.
    Only the user who initiated /claim can use the button (we check user id in callback_data).
    """
    try:
        data = callback.data or ""
        parts = data.split(":")
        if len(parts) != 2:
            await callback.answer("Invalid data.", show_alert=True)
            return

        expected_user_id = int(parts[1])
        pressing_user_id = callback.from_user.id

        # ensure only the original user can press
        if pressing_user_id != expected_user_id:
            await callback.answer("This button isn't for you.", show_alert=True)
            return

        # check cooldown again
        remaining = get_remaining_cooldown(pressing_user_id)
        if remaining > 0:
            hours = remaining // 3600
            minutes = (remaining % 3600) // 60
            await callback.answer(f"⏳ You already claimed a waifu! Come back in {hours}h {minutes}m.", show_alert=True)
            return

        # Check membership now
        joined_support = await is_member_of(client, SUPPORT_USERNAME, pressing_user_id)
        joined_update = await is_member_of(client, UPDATE_CHANNEL_USERNAME, pressing_user_id)

        if not (joined_support and joined_update):
            # edit the original message to inform they're still not joined (best-effort)
            try:
                await callback.message.edit_text(
                    "🔒 You're still not a member of both chats. Use the buttons to join, then press ✅ I've joined again.",
                    reply_markup=callback.message.reply_markup
                )
            except Exception:
                pass
            await callback.answer("Still not a member of both chats.", show_alert=True)
            return

        # Now give the reward
        success, info = await give_reward(client, callback.message.chat.id, pressing_user_id, callback.from_user.first_name, reply_to_message_id=callback.message.id)
        if not success:
            await callback.answer(info, show_alert=True)
            return

        # Edit original message to indicate success and remove buttons (best-effort)
        try:
            await callback.message.edit_text("✅ Claim successful! Check the waifu card sent above.")
        except Exception:
            pass

        await callback.answer("Claim granted! 🎉")

    except Exception as e:
        # generic fallback
        try:
            await callback.answer("An error occurred. Try /claim again.", show_alert=True)
        except Exception:
            pass
        print(f"❌ Error in claim_joined_cb: {e}")

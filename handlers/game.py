# handlers/game.py
"""
Mini games with rewards.

Commands:
    /dart       -> Throw a dart 🎯 (+500 💎 on win)
    /football   -> Kick a football ⚽️ (+500 💎 on win)
    /basketball -> Shoot a basketball 🏀 (+500 💎 on win)
    /dice       -> Roll a dice 🎲 (+500 💎 on win)

Behavior:
 - Bot sends the emoji immediately when command is used.
 - After 5 seconds the bot sends the result (win/loss) and credits +500 on win.
 - 5 minute cooldown per user *per game* (each command has its own cooldown).
"""

from datetime import datetime
import random
import asyncio
import os

try:
    from main import app
except Exception:
    # fallback if your project exposes `app` from config
    from config import app

from pyrogram import filters
from database import Database

db = Database()

# create cooldown table if not exists (per-user per-game primary key)
db.cursor.execute("""
CREATE TABLE IF NOT EXISTS game_cooldowns (
    user_id INTEGER,
    game TEXT,
    last_play_iso TEXT,
    PRIMARY KEY(user_id, game)
)
""")
db.conn.commit()

COOLDOWN_SECONDS = 5 * 60  # 5 minutes per game
REWARD = 500
RESULT_DELAY_SECONDS = 5   # wait 5 seconds after sending emoji, then show result


def _parse_last_iso(row):
    if not row or not row[0]:
        return None
    try:
        return datetime.fromisoformat(row[0])
    except Exception:
        return None


def _can_play(user_id: int, game_name: str):
    """Return (allowed: bool, seconds_left: int).
    Uses per-game lookup; falls back to legacy single-row behavior if needed.
    """
    try:
        db.cursor.execute(
            "SELECT last_play_iso FROM game_cooldowns WHERE user_id = ? AND game = ?",
            (user_id, game_name),
        )
        row = db.cursor.fetchone()
    except Exception:
        # fallback to legacy global lookup
        db.cursor.execute("SELECT last_play_iso FROM game_cooldowns WHERE user_id = ?", (user_id,))
        row = db.cursor.fetchone()

    last = _parse_last_iso(row)
    if not last:
        return True, 0
    diff = datetime.utcnow() - last
    left = COOLDOWN_SECONDS - int(diff.total_seconds())
    if left <= 0:
        return True, 0
    return False, left


def _set_play_time(user_id: int, game_name: str):
    now_iso = datetime.utcnow().isoformat()
    try:
        db.cursor.execute(
            "INSERT OR REPLACE INTO game_cooldowns (user_id, game, last_play_iso) VALUES (?, ?, ?)",
            (user_id, game_name, now_iso),
        )
        db.conn.commit()
        return
    except Exception:
        # fallback to legacy single-row schema
        db.cursor.execute(
            "INSERT OR REPLACE INTO game_cooldowns (user_id, last_play_iso) VALUES (?, ?)",
            (user_id, now_iso),
        )
        db.conn.commit()
        return


def _credit_user(user_id: int, amount: int):
    """
    Credit crystals to user.
    Uses existing db.add_crystals(user_id, given=amount).
    """
    db.add_crystals(user_id, given=amount)
    db.log_event("game_reward", user_id=user_id, details=f"amount={amount}")


def _get_user_total(user_id: int):
    """Return user's total crystals (daily+weekly+monthly+given)."""
    daily, weekly, monthly, total, last_claim, given = db.get_crystals(user_id)
    return total


async def _play_game_handler(client, message, game_name: str, emoji: str):
    user = message.from_user
    user_id = user.id

    # ensure user row exists
    db.add_user(
        user_id,
        username=user.username if hasattr(user, "username") else None,
        first_name=user.first_name if hasattr(user, "first_name") else None,
    )

    allowed, left = _can_play(user_id, game_name)
    if not allowed:
        minutes = left // 60
        seconds = left % 60
        await message.reply_text(f"⏳ You are on cooldown for *{game_name}*. Try again in {minutes}m {seconds}s.")
        return

    # send emoji immediately for instant feedback
    try:
        await message.reply_text(emoji)
    except Exception:
        # fallback: try sending as plain message
        try:
            await client.send_message(chat_id=message.chat.id, text=emoji)
        except Exception:
            # if even that fails, continue without emoji
            pass

    # set cooldown immediately for this specific game (prevents spamming while waiting)
    _set_play_time(user_id, game_name)

    # wait the requested delay, then resolve win/loss and send result
    await asyncio.sleep(RESULT_DELAY_SECONDS)

    # 50/50 chance
    win = random.choice([True, False])

    if win:
        _credit_user(user_id, REWARD)
        new_total = _get_user_total(user_id)
        await message.reply_text(f"{emoji} You played *{game_name}* — 🎉 You won! +{REWARD} 💎\nYour new balance: {new_total:,} 💎")
    else:
        new_total = _get_user_total(user_id)
        await message.reply_text(f"{emoji} You played *{game_name}* — 😢 You lost this round. Better luck next time!\nYour balance: {new_total:,} 💎")


# Individual command handlers
@app.on_message(filters.command("dart"))
async def dart_handler(client, message):
    await _play_game_handler(client, message, "Dart", "🎯")


@app.on_message(filters.command("football"))
async def football_handler(client, message):
    await _play_game_handler(client, message, "Football", "⚽️")


@app.on_message(filters.command("basketball"))
async def basketball_handler(client, message):
    await _play_game_handler(client, message, "Basketball", "🏀")


@app.on_message(filters.command("dice"))
async def dice_handler(client, message):
    await _play_game_handler(client, message, "Dice", "🎲")

# handlers/gift_trade.py
"""
Gift & Trade handler.

- /gift <waifu_id>     (reply to recipient) -> create gift offer (pending)
- /massgift <waifu_id> <waifu_id> ... (reply to recipient) -> create multiple gift offers (pending)
- /trade <your_id> <their_id>  (reply to recipient) -> create trade offer (pending)

Pending offers stored in DB table `pending_offers` so they persist across restarts.

Callback buttons:
 - gift_accept:<id>, gift_decline:<id>
 - massgift_accept:<group_key>:<from_user>:<to_user>, massgift_decline:<group_key>:<from_user>:<to_user>
 - trade_accept:<id>, trade_decline:<id>
"""

from datetime import datetime
from pyrogram import filters
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from config import app
from database import Database

db = Database()


# ---------- Ensure pending_offers table ----------
def ensure_pending_offers_table():
    db.cursor.execute("""
        CREATE TABLE IF NOT EXISTS pending_offers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            type TEXT,                  -- 'gift' or 'trade'
            from_user INTEGER,
            to_user INTEGER,
            offered_waifu INTEGER,
            requested_waifu INTEGER,    -- nullable, used for trade
            status TEXT DEFAULT 'pending', -- 'pending','accepted','declined','cancelled'
            created_at TEXT
        )
    """)
    db.conn.commit()

ensure_pending_offers_table()


# ---------- Helpers ----------
def now_iso():
    return datetime.utcnow().isoformat()


def waifu_by_id(wid: int):
    db.cursor.execute(
        "SELECT id, name, anime, rarity, event, media_type, media_file, media_file_id FROM waifu_cards WHERE id = ?",
        (wid,)
    )
    return db.cursor.fetchone()


def user_owns_waifu(user_id: int, waifu_id: int) -> int:
    """Return amount owned (0 if none)"""
    db.cursor.execute("SELECT amount FROM user_waifus WHERE user_id = ? AND waifu_id = ?", (user_id, waifu_id))
    r = db.cursor.fetchone()
    return int(r[0]) if r and r[0] is not None else 0


def add_waifu_to_user(user_id: int, waifu_id: int, qty: int = 1):
    db.cursor.execute("SELECT amount FROM user_waifus WHERE user_id = ? AND waifu_id = ?", (user_id, waifu_id))
    r = db.cursor.fetchone()
    if r:
        db.cursor.execute("UPDATE user_waifus SET amount = amount + ? WHERE user_id = ? AND waifu_id = ?", (qty, user_id, waifu_id))
    else:
        db.cursor.execute("INSERT INTO user_waifus (user_id, waifu_id, amount) VALUES (?, ?, ?)", (user_id, waifu_id, qty))


def remove_waifu_from_user(user_id: int, waifu_id: int, qty: int = 1):
    cur = user_owns_waifu(user_id, waifu_id)
    if cur <= qty:
        # delete row
        db.cursor.execute("DELETE FROM user_waifus WHERE user_id = ? AND waifu_id = ?", (user_id, waifu_id))
    else:
        db.cursor.execute("UPDATE user_waifus SET amount = amount - ? WHERE user_id = ? AND waifu_id = ?", (qty, user_id, waifu_id))


async def send_waifu_preview(client, chat_id, waifu_row, caption, reply_markup=None):
    """waifu_row: (id, name, anime, rarity, event, media_type, media_file, media_file_id)"""
    if not waifu_row:
        await client.send_message(chat_id, caption, reply_markup=reply_markup)
        return

    media_type = waifu_row[5]
    media_file = waifu_row[6] or waifu_row[7]
    try:
        if media_file and media_type == "photo":
            await client.send_photo(chat_id, media_file, caption=caption, reply_markup=reply_markup)
            return
        if media_file and media_type == "video":
            await client.send_video(chat_id, media_file, caption=caption, reply_markup=reply_markup)
            return
    except Exception:
        # fallback to text
        pass
    await client.send_message(chat_id, caption, reply_markup=reply_markup)


def build_waifu_text(w):
    # w is waifu_row tuple or None
    if not w:
        return "⚠️ Waifu not found."
    wid, name, anime, rarity, event, media_type, media_file, media_file_id = w
    lines = [
        f"🎴 ID: {wid}",
        f"Name: {name}",
        f"Anime: {anime or '—'}",
        f"Rarity: {rarity or '—'}",
        f"Theme: {event or '—'}"
    ]
    return "\n".join(lines)


# ---------- /gift handler (reply-only) ----------
@app.on_message(filters.command("gift"))
async def gift_handler(client, message):
    # Must be reply to recipient
    if not message.reply_to_message or not message.reply_to_message.from_user:
        await message.reply_text("Please reply to the recipient's message when using /gift <waifu_id>.")
        return

    sender = message.from_user
    recipient = message.reply_to_message.from_user
    chat_id = message.chat.id

    # parse waifu id
    parts = (message.text or "").strip().split()
    if len(parts) < 2:
        await message.reply_text("Usage: reply to the recipient's message with `/gift <waifu_id>`")
        return
    try:
        waifu_id = int(parts[1])
    except Exception:
        await message.reply_text("Invalid waifu id. It must be a number.")
        return

    if sender.id == recipient.id:
        await message.reply_text("You cannot gift to yourself.")
        return

    owned = user_owns_waifu(sender.id, waifu_id)
    if owned <= 0:
        await message.reply_text("You don't own that waifu (or amount is 0).")
        return

    waifu = waifu_by_id(waifu_id)
    if not waifu:
        await message.reply_text("Waifu not found.")
        return

    # create pending offer in DB
    created = now_iso()
    db.cursor.execute("""
        INSERT INTO pending_offers (type, from_user, to_user, offered_waifu, requested_waifu, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, ("gift", sender.id, recipient.id, waifu_id, None, "pending", created))
    offer_id = db.cursor.lastrowid
    db.conn.commit()

    # build preview and buttons
    caption = f"🎁 Gift Offer #{offer_id}\n\nFrom: {sender.first_name} (ID: {sender.id})\nTo: {recipient.first_name} (ID: {recipient.id})\n\n" + build_waifu_text(waifu)
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Confirm", callback_data=f"gift_accept:{offer_id}"),
         InlineKeyboardButton("❌ Decline", callback_data=f"gift_decline:{offer_id}")]
    ])

    # send preview to recipient in the chat where command was used (reply target will see it)
    await send_waifu_preview(client, chat_id, waifu, caption, reply_markup=kb)
    # notify sender
    try:
        await client.send_message(sender.id, f"✅ Gift offer #{offer_id} created and sent to {recipient.first_name}.")
    except Exception:
        pass


# ---------- /massgift handler (reply-only) ----------
# Usage: reply to recipient with `/massgift 12 15 20 12`
# Each id is a single unit to gift. The same id can be repeated to gift multiple copies.
@app.on_message(filters.command("massgift"))
async def massgift_handler(client, message):
    # Must be reply to recipient
    if not message.reply_to_message or not message.reply_to_message.from_user:
        await message.reply_text("Please reply to the recipient's message when using /massgift <waifu_id> [<waifu_id> ...].")
        return

    sender = message.from_user
    recipient = message.reply_to_message.from_user
    chat_id = message.chat.id

    if sender.id == recipient.id:
        await message.reply_text("You cannot gift to yourself.")
        return

    # parse list of ids after command
    parts = (message.text or "").strip().split()
    if len(parts) < 2:
        await message.reply_text("Usage: reply to the recipient's message with `/massgift <waifu_id> [<waifu_id> ...]`")
        return

    tokens = parts[1:]
    ids = []
    bad = []
    for tok in tokens:
        try:
            wid = int(tok)
            ids.append(wid)
        except Exception:
            bad.append(tok)

    if bad:
        await message.reply_text(f"Invalid waifu id tokens: {', '.join(bad)}\nMake sure you provide space-separated numeric IDs.")
        return

    if not ids:
        await message.reply_text("No valid waifu ids provided.")
        return

    # validate all waifus exist and sender owns enough copies for repeats
    not_found = []
    insufficient = []  # list of (wid, requested_count, owned)
    # count requested per waifu id
    req_counts = {}
    for wid in ids:
        req_counts[wid] = req_counts.get(wid, 0) + 1

    for wid, req_qty in req_counts.items():
        waifu = waifu_by_id(wid)
        if not waifu:
            not_found.append(wid)
            continue
        owned = user_owns_waifu(sender.id, wid)
        if owned < req_qty:
            insufficient.append((wid, req_qty, owned))

    if not_found or insufficient:
        lines = []
        if not_found:
            lines.append("Some waifu IDs were not found: " + ", ".join(str(x) for x in not_found))
        if insufficient:
            for wid, req_qty, owned in insufficient:
                lines.append(f"You do not own enough of waifu ID {wid}: requested {req_qty}, you own {owned}")
        lines.append("\nNo offers were created. Fix the issues and try again.")
        await message.reply_text("\n".join(lines))
        return

    # All validations passed -> create pending offers (one DB row per unit)
    # We'll use a short group key (unix timestamp int) to tie them together for mass accept/decline
    group_key = str(int(datetime.utcnow().timestamp()))
    created_at = group_key
    created_offers = []  # list of (offer_id, waifu_row)
    for wid in ids:
        db.cursor.execute("""
            INSERT INTO pending_offers (type, from_user, to_user, offered_waifu, requested_waifu, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, ("gift", sender.id, recipient.id, wid, None, "pending", created_at))
        offer_id = db.cursor.lastrowid
        db.conn.commit()
        waifu = waifu_by_id(wid)
        created_offers.append((offer_id, waifu))

    # Build combined caption and single pair of buttons (accept all / decline all)
    caption_lines = [
        f"🎁 Mass Gift Offer — {len(created_offers)} item(s)",
        "",
        f"From: {sender.first_name} (ID: {sender.id})",
        f"To: {recipient.first_name} (ID: {recipient.id})",
        "",
        "Items:"
    ]
    for offer_id, waifu in created_offers:
        if waifu:
            caption_lines.append(f"- Offer #{offer_id}: {waifu[1]} (ID: {waifu[0]})")
        else:
            caption_lines.append(f"- Offer #{offer_id}: Waifu ID unknown")

    caption = "\n".join(caption_lines)
    # callback_data encodes group_key, from_user, to_user so handlers can find relevant rows
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Confirm All", callback_data=f"massgift_accept:{group_key}:{sender.id}:{recipient.id}"),
        InlineKeyboardButton("❌ Decline All", callback_data=f"massgift_decline:{group_key}:{sender.id}:{recipient.id}")
    ]])

    # send combined preview into the chat where command was used
    await client.send_message(chat_id, caption, reply_markup=kb)

    # try DMing the recipient with a short preview (best-effort)
    try:
        dm_caption = f"🎁 {sender.first_name} sent you {len(created_offers)} gift offer(s). Reply here or accept from the chat."
        await client.send_message(recipient.id, dm_caption)
    except Exception:
        pass

    # notify sender
    try:
        await client.send_message(sender.id, f"✅ Created {len(created_offers)} gift offers to {recipient.first_name}. They can accept or decline them.")
    except Exception:
        pass


# ---------- massgift callback handlers ----------
@app.on_callback_query(filters.regex(r"^massgift_accept:(\d+):(\d+):(\d+)$"))
async def massgift_accept_cb(client, callback):
    group_key = callback.matches[0].group(1)
    from_user = int(callback.matches[0].group(2))
    to_user = int(callback.matches[0].group(3))
    user = callback.from_user

    # only the recipient may accept
    if user.id != to_user:
        await callback.answer("Only the recipient can accept these gifts.", show_alert=True)
        return

    # fetch all pending gift offers in this group
    db.cursor.execute("""
        SELECT id, offered_waifu, status FROM pending_offers
        WHERE type = 'gift' AND from_user = ? AND to_user = ? AND created_at = ? AND status = 'pending'
    """, (from_user, to_user, str(group_key)))
    rows = db.cursor.fetchall()
    if not rows:
        await callback.answer("No pending offers found for this group (already handled?).", show_alert=True)
        try:
            await callback.message.edit_reply_markup(None)
        except Exception:
            pass
        return

    # verify sender still owns all required waifus (counts)
    needed = {}
    for _id, offered_waifu, status in rows:
        needed[offered_waifu] = needed.get(offered_waifu, 0) + 1

    lacking = []
    for wid, qty in needed.items():
        owned = user_owns_waifu(from_user, wid)
        if owned < qty:
            lacking.append((wid, qty, owned))

    if lacking:
        # cancel all rows in this group
        db.cursor.execute("""
            UPDATE pending_offers SET status = 'cancelled' WHERE type = 'gift' AND from_user = ? AND to_user = ? AND created_at = ? AND status = 'pending'
        """, (from_user, to_user, str(group_key)))
        db.conn.commit()
        txt_lines = ["Cannot complete mass gift — sender no longer owns enough of some waifus:"]
        for wid, req, owned in lacking:
            txt_lines.append(f"- ID {wid}: required {req}, owner has {owned}")
        try:
            await client.send_message(to_user, "\n".join(txt_lines))
        except Exception:
            pass
        try:
            await client.send_message(from_user, "Some of your pending mass gift items could not be delivered and were cancelled.")
        except Exception:
            pass
        try:
            await callback.message.edit_reply_markup(None)
        except Exception:
            pass
        await callback.answer("Mass gift cancelled — sender lacks required items.", show_alert=True)
        return

    # perform transfers atomically
    try:
        db.cursor.execute("BEGIN IMMEDIATE")
        # For each pending row, remove from sender and add to recipient, mark accepted
        for _id, offered_waifu, status in rows:
            remove_waifu_from_user(from_user, offered_waifu, 1)
            add_waifu_to_user(to_user, offered_waifu, 1)
            db.cursor.execute("UPDATE pending_offers SET status = 'accepted' WHERE id = ?", (_id,))
        db.conn.commit()
    except Exception:
        try:
            db.conn.rollback()
        except Exception:
            pass
        # mark them cancelled to be safe
        try:
            db.cursor.execute("""
                UPDATE pending_offers SET status = 'cancelled' WHERE type = 'gift' AND from_user = ? AND to_user = ? AND created_at = ? AND status = 'pending'
            """, (from_user, to_user, str(group_key)))
            db.conn.commit()
        except Exception:
            pass
        await callback.answer("Failed to complete mass transfer. Try again later.", show_alert=True)
        return

    # notify both parties
    try:
        await client.send_message(from_user, f"🎁 Your mass gift to {callback.from_user.first_name} was accepted.")
    except Exception:
        pass
    try:
        await client.send_message(to_user, f"🎉 Mass gift accepted! You received {len(rows)} item(s).")
    except Exception:
        pass

    # update message UI
    try:
        await callback.message.edit_reply_markup(None)
    except Exception:
        pass
    await callback.answer("Mass gift accepted!")

@app.on_callback_query(filters.regex(r"^massgift_decline:(\d+):(\d+):(\d+)$"))
async def massgift_decline_cb(client, callback):
    group_key = callback.matches[0].group(1)
    from_user = int(callback.matches[0].group(2))
    to_user = int(callback.matches[0].group(3))
    user = callback.from_user

    # only the recipient may decline
    if user.id != to_user:
        await callback.answer("Only the recipient can decline these gifts.", show_alert=True)
        return

    # fetch pending rows
    db.cursor.execute("""
        SELECT id FROM pending_offers
        WHERE type = 'gift' AND from_user = ? AND to_user = ? AND created_at = ? AND status = 'pending'
    """, (from_user, to_user, str(group_key)))
    rows = db.cursor.fetchall()
    if not rows:
        await callback.answer("No pending offers found for this group (already handled?).", show_alert=True)
        try:
            await callback.message.edit_reply_markup(None)
        except Exception:
            pass
        return

    # mark all as declined
    ids = [r[0] for r in rows]
    db.cursor.execute(f"""
        UPDATE pending_offers SET status = 'declined' WHERE type = 'gift' AND from_user = ? AND to_user = ? AND created_at = ? AND status = 'pending'
    """, (from_user, to_user, str(group_key)))
    db.conn.commit()

    # notify sender
    try:
        await client.send_message(from_user, f"Your mass gift (group {group_key}) was declined by the recipient.")
    except Exception:
        pass

    try:
        await callback.message.edit_reply_markup(None)
    except Exception:
        pass
    await callback.answer("Mass gift declined.")


# ---------- /trade handler (reply-only) ----------
@app.on_message(filters.command("trade"))
async def trade_handler(client, message):
    # Must be reply to target user
    if not message.reply_to_message or not message.reply_to_message.from_user:
        await message.reply_text("Please reply to the target user's message when using /trade.")
        return

    sender = message.from_user
    target = message.reply_to_message.from_user
    chat_id = message.chat.id

    parts = (message.text or "").strip().split()
    # Expect: /trade <your_waifu_id> <their_waifu_id>
    if len(parts) < 3:
        await message.reply_text("Usage: reply to the target user's message with `/trade <your_waifu_id> <their_waifu_id>`")
        return

    try:
        your_wid = int(parts[1])
        their_wid = int(parts[2])
    except Exception:
        await message.reply_text("Invalid waifu ids; must be integers.")
        return

    if sender.id == target.id:
        await message.reply_text("You cannot trade with yourself.")
        return

    # check ownerships
    your_owned = user_owns_waifu(sender.id, your_wid)
    if your_owned <= 0:
        await message.reply_text("You don't own the offered waifu.")
        return

    their_owned = user_owns_waifu(target.id, their_wid)
    if their_owned <= 0:
        await message.reply_text("Target user does not own the requested waifu.")
        return

    your_waifu = waifu_by_id(your_wid)
    their_waifu = waifu_by_id(their_wid)
    if not your_waifu or not their_waifu:
        await message.reply_text("One of the waifus not found.")
        return

    # create pending trade in DB
    created = now_iso()
    db.cursor.execute("""
        INSERT INTO pending_offers (type, from_user, to_user, offered_waifu, requested_waifu, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, ("trade", sender.id, target.id, your_wid, their_wid, "pending", created))
    offer_id = db.cursor.lastrowid
    db.conn.commit()

    # build combined preview caption
    caption_lines = [
        f"🔁 Trade Offer #{offer_id}",
        "",
        f"From: {sender.first_name} (ID: {sender.id})",
        f"To: {target.first_name} (ID: {target.id})",
        "",
        "📤 Offered:",
        *build_waifu_text(your_waifu).splitlines(),
        "",
        "📥 Requested:",
        *build_waifu_text(their_waifu).splitlines()
    ]
    caption = "\n".join(caption_lines)
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Confirm Trade", callback_data=f"trade_accept:{offer_id}"),
         InlineKeyboardButton("❌ Decline", callback_data=f"trade_decline:{offer_id}")]
    ])

    # attempt to send combined preview: first try to send offered media then requested media (if same message isn't possible)
    # We'll send a text message with buttons and then send two previews privately to target for clarity.
    await client.send_message(chat_id, caption, reply_markup=kb)
    try:
        await send_waifu_preview(client, target.id, your_waifu, f"📤 Offered by {sender.first_name}:", reply_markup=None)
        await send_waifu_preview(client, target.id, their_waifu, f"📥 This is what you'll give:", reply_markup=None)
    except Exception:
        # ignore failures to DM target
        pass

    try:
        await client.send_message(sender.id, f"✅ Trade offer #{offer_id} created and sent to {target.first_name}.")
    except Exception:
        pass


# ---------- Callback handlers for gift ---------
@app.on_callback_query(filters.regex(r"^gift_accept:(\d+)$"))
async def gift_accept_cb(client, callback):
    offer_id = int(callback.matches[0].group(1))
    user = callback.from_user

    # fetch offer
    db.cursor.execute("SELECT id, type, from_user, to_user, offered_waifu, status FROM pending_offers WHERE id = ?", (offer_id,))
    row = db.cursor.fetchone()
    if not row:
        await callback.answer("Offer not found.", show_alert=True)
        return
    _id, typ, from_user, to_user, offered_waifu, status = row
    if typ != "gift":
        await callback.answer("Offer type mismatch.", show_alert=True)
        return

    # only the recipient may accept
    if user.id != to_user:
        await callback.answer("Only the recipient can accept this gift.", show_alert=True)
        return

    if status != "pending":
        await callback.answer(f"Offer already {status}.", show_alert=True)
        return

    # verify sender still owns the waifu
    owned = user_owns_waifu(from_user, offered_waifu)
    if owned <= 0:
        # decline and update DB
        db.cursor.execute("UPDATE pending_offers SET status = ? WHERE id = ?", ("cancelled", offer_id))
        db.conn.commit()
        await callback.answer("Sender no longer owns that waifu. Offer cancelled.", show_alert=True)
        return

    # perform transfer atomically
    try:
        db.cursor.execute("BEGIN IMMEDIATE")
        remove_waifu_from_user(from_user, offered_waifu, 1)
        add_waifu_to_user(to_user, offered_waifu, 1)
        db.cursor.execute("UPDATE pending_offers SET status = ? WHERE id = ?", ("accepted", offer_id))
        db.conn.commit()
    except Exception:
        try:
            db.conn.rollback()
        except Exception:
            pass
        await callback.answer("Failed to complete transfer. Try again later.", show_alert=True)
        return

    waifu = waifu_by_id(offered_waifu)
    txt = f"🎉 Gift accepted! {user.first_name} received {waifu[1] if waifu else offered_waifu}."
    # notify both users (best-effort)
    try:
        await client.send_message(from_user, f"🎁 Your gift to {user.first_name} was accepted.")
    except Exception:
        pass
    try:
        await client.send_message(user.id, txt)
    except Exception:
        pass

    # update callback message (inform)
    try:
        await callback.message.edit_reply_markup(None)
    except Exception:
        pass
    await callback.answer("Gift accepted!")

@app.on_callback_query(filters.regex(r"^gift_decline:(\d+)$"))
async def gift_decline_cb(client, callback):
    offer_id = int(callback.matches[0].group(1))
    user = callback.from_user

    db.cursor.execute("SELECT id, type, from_user, to_user, offered_waifu, status FROM pending_offers WHERE id = ?", (offer_id,))
    row = db.cursor.fetchone()
    if not row:
        await callback.answer("Offer not found.", show_alert=True)
        return
    _id, typ, from_user, to_user, offered_waifu, status = row
    if typ != "gift":
        await callback.answer("Offer type mismatch.", show_alert=True)
        return

    if user.id != to_user:
        await callback.answer("Only the recipient can decline this gift.", show_alert=True)
        return

    if status != "pending":
        await callback.answer(f"Offer already {status}.", show_alert=True)
        return

    db.cursor.execute("UPDATE pending_offers SET status = ? WHERE id = ?", ("declined", offer_id))
    db.conn.commit()

    try:
        await client.send_message(from_user, f"Your gift offer #{offer_id} was declined.")
    except Exception:
        pass
    try:
        await callback.message.edit_reply_markup(None)
    except Exception:
        pass
    await callback.answer("Gift declined.")


# ---------- Callback handlers for trade ---------
@app.on_callback_query(filters.regex(r"^trade_accept:(\d+)$"))
async def trade_accept_cb(client, callback):
    offer_id = int(callback.matches[0].group(1))
    user = callback.from_user

    db.cursor.execute("SELECT id, type, from_user, to_user, offered_waifu, requested_waifu, status FROM pending_offers WHERE id = ?", (offer_id,))
    row = db.cursor.fetchone()
    if not row:
        await callback.answer("Offer not found.", show_alert=True)
        return
    _id, typ, from_user, to_user, offered_waifu, requested_waifu, status = row
    if typ != "trade":
        await callback.answer("Offer type mismatch.", show_alert=True)
        return

    # only recipient can accept
    if user.id != to_user:
        await callback.answer("Only the trade target can accept this offer.", show_alert=True)
        return

    if status != "pending":
        await callback.answer(f"Offer already {status}.", show_alert=True)
        return

    # verify both still own respective cards
    a_has = user_owns_waifu(from_user, offered_waifu)
    b_has = user_owns_waifu(to_user, requested_waifu)
    if a_has <= 0 or b_has <= 0:
        db.cursor.execute("UPDATE pending_offers SET status = ? WHERE id = ?", ("cancelled", offer_id))
        db.conn.commit()
        await callback.answer("One of the users no longer owns the required waifu. Trade cancelled.", show_alert=True)
        return

    # perform the swap atomically
    try:
        db.cursor.execute("BEGIN IMMEDIATE")
        # remove one of each from owners
        remove_waifu_from_user(from_user, offered_waifu, 1)
        remove_waifu_from_user(to_user, requested_waifu, 1)
        # add to opposite owners
        add_waifu_to_user(from_user, requested_waifu, 1)
        add_waifu_to_user(to_user, offered_waifu, 1)
        db.cursor.execute("UPDATE pending_offers SET status = ? WHERE id = ?", ("accepted", offer_id))
        db.conn.commit()
    except Exception:
        try:
            db.conn.rollback()
        except Exception:
            pass
        await callback.answer("Failed to complete trade. Try again later.", show_alert=True)
        return

    # notify both
    try:
        await client.send_message(from_user, f"🔁 Your trade offer #{offer_id} was accepted by {user.first_name}.")
    except Exception:
        pass
    try:
        await client.send_message(user.id, f"🔁 Trade accepted. You received the card.")
    except Exception:
        pass

    try:
        await callback.message.edit_reply_markup(None)
    except Exception:
        pass
    await callback.answer("Trade completed!")

@app.on_callback_query(filters.regex(r"^trade_decline:(\d+)$"))
async def trade_decline_cb(client, callback):
    offer_id = int(callback.matches[0].group(1))
    user = callback.from_user

    db.cursor.execute("SELECT id, type, from_user, to_user, offered_waifu, requested_waifu, status FROM pending_offers WHERE id = ?", (offer_id,))
    row = db.cursor.fetchone()
    if not row:
        await callback.answer("Offer not found.", show_alert=True)
        return
    _id, typ, from_user, to_user, offered_waifu, requested_waifu, status = row
    if typ != "trade":
        await callback.answer("Offer type mismatch.", show_alert=True)
        return

    if user.id != to_user:
        await callback.answer("Only the trade target can decline this offer.", show_alert=True)
        return

    if status != "pending":
        await callback.answer(f"Offer already {status}.", show_alert=True)
        return

    db.cursor.execute("UPDATE pending_offers SET status = ? WHERE id = ?", ("declined", offer_id))
    db.conn.commit()

    try:
        await client.send_message(from_user, f"Your trade offer #{offer_id} was declined.")
    except Exception:
        pass
    try:
        await callback.message.edit_reply_markup(None)
    except Exception:
        pass
    await callback.answer("Trade declined.")

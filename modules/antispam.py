
import time
from collections import defaultdict, deque
from datetime import timedelta
from pathlib import Path

import aiosqlite
import discord

from modules.protection import is_protection_enabled


MAX_MESSAGES = 5
TIME_WINDOW = 8
SPAM_DB = Path("database/antispam.db")

TIMEOUT_LEVELS = [
    60,      # 1 minute
    300,     # 5 minutes
    900,     # 15 minutes
    1800,    # 30 minutes
    3600     # 1 heure
]

message_history = defaultdict(deque)


async def get_spam_timeout(guild_id, user_id):
    SPAM_DB.parent.mkdir(parents=True, exist_ok=True)

    async with aiosqlite.connect(SPAM_DB) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS spam_strikes (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                strikes INTEGER NOT NULL DEFAULT 0,
                last_spam REAL NOT NULL,
                PRIMARY KEY (guild_id, user_id)
            )
        """)

        async with db.execute(
            """
            SELECT strikes, last_spam
            FROM spam_strikes
            WHERE guild_id = ? AND user_id = ?
            """,
            (guild_id, user_id)
        ) as cursor:
            row = await cursor.fetchone()

        now = time.time()

        if row is None or now - row[1] > 86400:
            strikes = 1
        else:
            strikes = row[0] + 1

        await db.execute("""
            INSERT INTO spam_strikes
                (guild_id, user_id, strikes, last_spam)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(guild_id, user_id)
            DO UPDATE SET
                strikes = excluded.strikes,
                last_spam = excluded.last_spam
        """, (guild_id, user_id, strikes, now))

        await db.commit()

    timeout = TIMEOUT_LEVELS[
        min(strikes - 1, len(TIMEOUT_LEVELS) - 1)
    ]

    return strikes, timeout


def setup_antispam(bot, security_log):

    @bot.event
    async def on_message(message):
        if message.guild is None or message.author.bot:
            return

        permissions = message.author.guild_permissions

        if permissions.administrator or permissions.manage_messages:
            await bot.process_commands(message)
            return

        protection_active = await is_protection_enabled(
            message.guild.id
        )

        if not protection_active:
            await bot.process_commands(message)
            return

        now = time.monotonic()
        user_id = (message.guild.id, message.author.id)
        history = message_history[user_id]

        while history and now - history[0][0] > TIME_WINDOW:
            history.popleft()

        history.append((now, message))

        if len(history) >= MAX_MESSAGES:
            messages_to_delete = [msg for _, msg in history]
            history.clear()

            strikes, timeout_seconds = await get_spam_timeout(
                message.guild.id,
                message.author.id
            )

            duration = timedelta(seconds=timeout_seconds)

            try:
                await message.author.timeout(
                    duration,
                    reason=f"Anti-spam Dev & Defend - Infraction n°{strikes}"
                )
            except discord.Forbidden:
                print(
                    "[ANTISPAM] Permissions insuffisantes "
                    "pour appliquer le timeout."
                )
                return
            except discord.HTTPException as error:
                print(f"[ANTISPAM] Erreur timeout : {error}")
                return

            deleted = 0

            for spam_message in messages_to_delete:
                try:
                    await spam_message.delete()
                    deleted += 1
                except discord.NotFound:
                    pass
                except discord.Forbidden:
                    print(
                        "[ANTISPAM] Impossible de supprimer "
                        "certains messages."
                    )
                except discord.HTTPException as error:
                    print(f"[ANTISPAM] Erreur suppression : {error}")

            minutes = timeout_seconds // 60

            if minutes >= 60:
                duration_text = f"{minutes // 60} heure(s)"
            else:
                duration_text = f"{minutes} minute(s)"

            dm_message = (
                f"⚠️ **<@{message.author.id}> — Sanction Anti-spam**\n\n"
                f"Tu as été sanctionné sur **{message.guild.name}** "
                "pour spam.\n\n"
                f"🔇 Durée du timeout : **{duration_text}**\n"
                f"🔢 Infraction : **{strikes}**\n"
                f"🗑️ Messages supprimés : **{deleted}**\n\n"
                "Merci de respecter les règles du serveur."
            )

            try:
                await message.author.send(dm_message)
                dm_status = "MP envoyé"
            except discord.Forbidden:
                dm_status = "MP impossible : messages privés fermés"
            except discord.HTTPException:
                dm_status = "Échec de l'envoi du MP"

            try:
                await message.channel.send(
                    f"⚠️ {message.author.mention} a été sanctionné "
                    "pour spam !\n"
                    f"🔇 Timeout appliqué : **{duration_text}**.\n"
                    "📩 Un MP lui a été envoyé avec les détails.",
                    allowed_mentions=discord.AllowedMentions(users=True)
                )
            except discord.HTTPException as error:
                print(
                    f"[ANTISPAM] Impossible d'envoyer "
                    f"l'avertissement : {error}"
                )

            await security_log(
                message.guild,
                (
                    "🚨 **SANCTION ANTI-SPAM**\n"
                    f"Membre : {message.author.mention}\n"
                    f"Infraction : {strikes}\n"
                    f"Timeout : {duration_text}\n"
                    f"Messages supprimés : {deleted}\n"
                    f"Notification : {dm_status}"
                )
            )
            return

        await bot.process_commands(message)

    @bot.event
    async def on_member_update(before, after):
        if (
            before.timed_out_until is not None
            and after.timed_out_until is None
        ):
            try:
                await after.send(
                    f"✅ **<@{after.id}> — Timeout terminé**\n\n"
                    f"Ton timeout sur **{after.guild.name}** est terminé.\n\n"
                    "🔓 Tu peux de nouveau envoyer des messages "
                    "sur le serveur.\n\n"
                    "Merci de respecter les règles de **Dev & Defend**."
                )
                print(
                    f"[ANTISPAM] Fin du timeout notifiée à {after}."
                )

            except discord.Forbidden:
                print(f"[ANTISPAM] MP impossible pour {after}.")
            except discord.HTTPException as error:
                print(f"[ANTISPAM] Erreur MP : {error}")

    print("[ANTISPAM] Module chargé.")

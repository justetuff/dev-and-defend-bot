
import discord
from discord import app_commands
import aiosqlite
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "database" / "protection.db"


async def init_protection_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS guild_protection (
                guild_id INTEGER PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 0
            )
        """)
        await db.commit()


async def is_protection_enabled(guild_id: int) -> bool:
    await init_protection_db()

    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT enabled FROM guild_protection WHERE guild_id = ?",
            (guild_id,)
        ) as cursor:
            row = await cursor.fetchone()

    return bool(row[0]) if row else False


async def set_protection(guild_id: int, enabled: bool):
    await init_protection_db()

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT INTO guild_protection (guild_id, enabled)
            VALUES (?, ?)
            ON CONFLICT(guild_id)
            DO UPDATE SET enabled = excluded.enabled
        """, (guild_id, int(enabled)))

        await db.commit()


def setup_protection(bot, security_log):

    protection_group = app_commands.Group(
        name="protection",
        description="Gestion du système de protection."
    )

    @protection_group.command(
        name="on",
        description="Active le mode protection."
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def protection_on(interaction: discord.Interaction):

        if interaction.guild is None:
            await interaction.response.send_message(
                "Cette commande doit être utilisée sur un serveur.",
                ephemeral=True
            )
            return

        await set_protection(interaction.guild.id, True)

        await interaction.response.send_message(
            "🛡️ Mode protection **ACTIVÉ**.",
            ephemeral=True
        )

        await security_log(
            interaction.guild,
            f"🛡️ Mode protection activé par {interaction.user}."
        )

    @protection_group.command(
        name="off",
        description="Désactive le mode protection."
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def protection_off(interaction: discord.Interaction):

        if interaction.guild is None:
            await interaction.response.send_message(
                "Cette commande doit être utilisée sur un serveur.",
                ephemeral=True
            )
            return

        await set_protection(interaction.guild.id, False)

        await interaction.response.send_message(
            "⚪ Mode protection **DÉSACTIVÉ**.",
            ephemeral=True
        )

        await security_log(
            interaction.guild,
            f"⚪ Mode protection désactivé par {interaction.user}."
        )

    @protection_group.command(
        name="status",
        description="Affiche l'état du mode protection."
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def protection_status(interaction: discord.Interaction):

        if interaction.guild is None:
            await interaction.response.send_message(
                "Cette commande doit être utilisée sur un serveur.",
                ephemeral=True
            )
            return

        enabled = await is_protection_enabled(interaction.guild.id)

        if enabled:
            status = "🟢 ACTIVÉ"
        else:
            status = "🔴 DÉSACTIVÉ"

        await interaction.response.send_message(
            f"**ÉTAT DE LA PROTECTION**\n\n"
            f"Mode général : {status}\n"
            f"Serveur : {interaction.guild.name}",
            ephemeral=True
        )

    @protection_group.command(
        name="config",
        description="Affiche la configuration de protection."
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def protection_config(interaction: discord.Interaction):

        if interaction.guild is None:
            await interaction.response.send_message(
                "Cette commande doit être utilisée sur un serveur.",
                ephemeral=True
            )
            return

        enabled = await is_protection_enabled(interaction.guild.id)

        status = "🟢 Activé" if enabled else "🔴 Désactivé"

        await interaction.response.send_message(
            "**🛡️ CONFIGURATION DEV & DEFEND**\n\n"
            f"Mode général : {status}\n"
            "Sauvegarde : SQLite\n"
            "Anti-raid : à connecter\n"
            "Anti-spam : à connecter\n"
            "Anti-phishing : à connecter\n\n"
            "Les modules seront reliés au mode général "
            "dans les prochaines étapes.",
            ephemeral=True
        )

    bot.tree.add_command(protection_group)

    print("[PROTECTION] Module V2 chargé.")

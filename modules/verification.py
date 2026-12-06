import discord
from discord import app_commands

pending_members = set()

def setup_verification(bot, security_log):

    @bot.tree.command(
        name="verification",
        description="Active ou désactive la vérification des nouveaux membres."
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def verification(interaction: discord.Interaction):

        guild_id = interaction.guild.id
        enabled = guild_id not in pending_members

        if enabled:
            pending_members.add(guild_id)
            message = "🛡️ Vérification activée."
        else:
            pending_members.discard(guild_id)
            message = "⚪ Vérification désactivée."

        await interaction.response.send_message(
            message,
            ephemeral=True
        )

        await security_log(interaction.guild, message)

    print("[VERIFICATION] Module chargé.")
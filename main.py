
import os
import discord

from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()

from modules.antiraid import setup_antiraid
from modules.protection import setup_protection
from modules.verification import setup_verification
from modules.antiphishing import setup_antiphishing
from modules.moderation import setup_moderation
from modules.antispam import setup_antispam
from modules.antinuke import setup_antinuke
from modules.tickets import setup_tickets


# =========================
# CONFIGURATION
# =========================

load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN")
LOG_CHANNEL_ID = int(os.getenv("LOG_CHANNEL_ID", "0"))

GUILD_ID = 1565755585276805250


# =========================
# INTENTS
# =========================

intents = discord.Intents.default()

intents.message_content = True
intents.members = True
intents.moderation = True


# =========================
# INITIALISATION DU BOT
# =========================

bot = commands.Bot(
    command_prefix="!",
    intents=intents
)


# =========================
# SYSTÈME DE LOGS
# =========================

async def security_log(guild, message):

    print(f"[SECURITY] {message}")

    if LOG_CHANNEL_ID == 0:
        return

    channel = bot.get_channel(LOG_CHANNEL_ID)

    if channel is None:
        try:
            channel = await bot.fetch_channel(LOG_CHANNEL_ID)
        except discord.HTTPException:
            print("[LOGS] Impossible de trouver le salon de logs.")
            return

    try:
        await channel.send(
            message,
            allowed_mentions=discord.AllowedMentions.none()
        )

    except discord.Forbidden:
        print("[LOGS] Permission manquante pour envoyer les logs.")

    except discord.HTTPException as error:
        print(f"[LOGS] Erreur Discord : {error}")


# =========================
# CHARGEMENT DES MODULES
# =========================

setup_antiraid(bot, security_log)
setup_protection(bot, security_log)
setup_verification(bot, security_log)
setup_antiphishing(bot, security_log)
setup_moderation(bot, security_log)
setup_antispam(bot, security_log)
setup_antinuke(bot, security_log)
setup_tickets(bot, security_log)


# =========================
# DÉMARRAGE DU BOT
# =========================

@bot.event
async def on_ready():

    print("----------------------------------")
    print(f" BOT : {bot.user}")
    print(f" ID : {bot.user.id}")
    print(" DEV & DEFEND SECURITY")
    print("----------------------------------")

    try:
        guild = discord.Object(id=GUILD_ID)

        bot.tree.copy_global_to(guild=guild)

        synced = await bot.tree.sync(guild=guild)

        print(f"[COMMANDES] {len(synced)} commandes synchronisées.")

    except discord.HTTPException as error:
        print(f"[COMMANDES] Erreur de synchronisation : {error}")


# =========================
# LANCEMENT
# =========================

if not TOKEN:
    raise RuntimeError(
        "DISCORD_TOKEN introuvable. Vérifie ton fichier .env"
    )

bot.run(TOKEN)

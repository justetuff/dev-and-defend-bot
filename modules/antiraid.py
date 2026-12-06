
import asyncio
import time
from collections import defaultdict, deque
from datetime import timedelta

import discord

from modules.protection import is_protection_enabled


# CONFIGURATION
JOIN_LIMIT = 20
JOIN_WINDOW = 40
ALERT_COOLDOWN = 60

NEW_ACCOUNT_DAYS = 7
LOCKDOWN_DURATION = 600  # 10 minutes

# MODE LANCEMENT
# True  = alertes uniquement, aucun confinement automatique
# False = confinement automatique activé
LAUNCH_MODE = True


# HISTORIQUES
join_history = defaultdict(deque)
last_alert = defaultdict(float)

# État des confinements actifs
raid_states = {}


async def restore_lockdown(guild_id, security_log):
    """Restaure les permissions après 10 minutes sans nouveau raid."""

    state = raid_states.get(guild_id)

    if state is None:
        return

    try:
        await asyncio.sleep(LOCKDOWN_DURATION)

        guild = state["guild"]
        default_role = guild.default_role

        print(f"[ANTIRAID] Restauration de {guild.name}...")

        # Restaurer les permissions précédentes
        for channel_id, (channel, original_overwrite) in list(
            state["channels"].items()
        ):
            try:
                await channel.set_permissions(
                    default_role,
                    overwrite=original_overwrite,
                    reason="Fin du confinement Anti-Raid"
                )
            except discord.Forbidden:
                print(
                    f"[ANTIRAID] Impossible de restaurer "
                    f"{channel.name}."
                )
            except discord.HTTPException as error:
                print(f"[ANTIRAID] Erreur restauration : {error}")

        # Restaurer le niveau de vérification précédent
        original_level = state["verification_level"]

        if original_level is not None:
            try:
                await guild.edit(
                    verification_level=original_level,
                    reason="Fin du confinement Anti-Raid"
                )
            except discord.Forbidden:
                print(
                    "[ANTIRAID] Impossible de restaurer "
                    "le niveau de vérification."
                )
            except discord.HTTPException as error:
                print(f"[ANTIRAID] Erreur vérification : {error}")

        if raid_states.get(guild_id) is state:
            del raid_states[guild_id]

        await security_log(
            guild,
            (
                "🔓 **FIN DU CONFINEMENT ANTI-RAID**\n"
                "Le serveur a retrouvé ses permissions précédentes.\n"
                "Aucune nouvelle alerte n'a prolongé le confinement."
            )
        )

        print(f"[ANTIRAID] Confinement terminé sur {guild.name}.")

    except asyncio.CancelledError:
        return


async def activate_lockdown(guild, security_log):
    """Active ou prolonge le confinement du serveur."""

    guild_id = guild.id
    state = raid_states.get(guild_id)

    # Si un confinement existe déjà, prolonger sa durée
    if state is not None:
        state["task"].cancel()

        state["task"] = asyncio.create_task(
            restore_lockdown(guild_id, security_log)
        )

        print(f"[ANTIRAID] Confinement prolongé sur {guild.name}.")
        return

    print(f"[ANTIRAID] ACTIVATION DU CONFINEMENT : {guild.name}")

    state = {
        "guild": guild,
        "channels": {},
        "verification_level": guild.verification_level,
        "task": None
    }

    raid_states[guild_id] = state
    default_role = guild.default_role

    # Renforcer la vérification Discord
    try:
        await guild.edit(
            verification_level=discord.VerificationLevel.highest,
            reason="Détection automatique d'un raid"
        )
    except discord.Forbidden:
        print(
            "[ANTIRAID] Permission Manage Server manquante "
            "pour modifier la vérification."
        )
    except discord.HTTPException as error:
        print(f"[ANTIRAID] Erreur niveau de vérification : {error}")

    # Bloquer temporairement les messages de @everyone
    for channel in guild.text_channels:
        try:
            original_overwrite = channel.overwrites_for(default_role)

            state["channels"][channel.id] = (
                channel,
                original_overwrite
            )

            new_overwrite = discord.PermissionOverwrite(
                **{
                    name: getattr(original_overwrite, name)
                    for name in discord.Permissions.VALID_FLAGS
                    if getattr(original_overwrite, name) is not None
                }
            )

            new_overwrite.send_messages = False

            await channel.set_permissions(
                default_role,
                overwrite=new_overwrite,
                reason="Confinement automatique Anti-Raid"
            )

        except discord.Forbidden:
            print(
                f"[ANTIRAID] Impossible de verrouiller {channel.name}."
            )
        except discord.HTTPException as error:
            print(
                f"[ANTIRAID] Erreur verrouillage "
                f"{channel.name} : {error}"
            )

    # Programmer la restauration
    state["task"] = asyncio.create_task(
        restore_lockdown(guild_id, security_log)
    )

    await security_log(
        guild,
        (
            "🔒 **CONFINEMENT ANTI-RAID ACTIVÉ**\n\n"
            f"Serveur : **{guild.name}**\n"
            "• Vérification Discord renforcée.\n"
            "• Messages de @everyone temporairement bloqués "
            "dans les salons textuels.\n"
            f"• Restauration prévue après "
            f"{LOCKDOWN_DURATION // 60} minutes sans nouvelle alerte.\n\n"
            "⚠️ Vérifiez les membres récemment arrivés."
        )
    )


def setup_antiraid(bot, security_log):

    @bot.listen("on_member_join")
    async def detect_raid(member):

        guild = member.guild
        guild_id = guild.id

        try:
            protection_active = await is_protection_enabled(guild_id)
        except Exception as error:
            print(f"[ANTIRAID] Erreur protection : {error}")
            return

        if not protection_active:
            return

        now = time.monotonic()
        history = join_history[guild_id]

        # Nettoyer les anciennes arrivées
        while history and now - history[0][0] > JOIN_WINDOW:
            history.popleft()

        # Vérifier l'âge du compte
        account_is_new = (
            discord.utils.utcnow() - member.created_at
            < timedelta(days=NEW_ACCOUNT_DAYS)
        )

        history.append((now, member, account_is_new))

        # Déclencher uniquement à partir du seuil
        if len(history) < JOIN_LIMIT:
            return

        # Éviter les alertes répétitives
        if now - last_alert[guild_id] < ALERT_COOLDOWN:
            return

        last_alert[guild_id] = now

        recent_accounts = [
            joined_member
            for _, joined_member, is_new in history
            if is_new
        ]

        recent_list = "\n".join(
            f"• {joined_member} — `{joined_member.id}`"
            for joined_member in recent_accounts[:10]
        )

        if not recent_list:
            recent_list = "Aucun compte récent détecté."

        # Envoyer l'alerte
        await security_log(
            guild,
            (
                "🚨 **ALERTE ANTI-RAID**\n\n"
                f"Serveur : **{guild.name}**\n"
                f"Arrivées : **{len(history)}** "
                f"en {JOIN_WINDOW} secondes.\n"
                f"Comptes récents : **{len(recent_accounts)}**\n\n"
                f"{recent_list}\n\n"
                + (
                    "🟡 **Mode lancement :** confinement automatique désactivé."
                    if LAUNCH_MODE
                    else "🔒 Activation du confinement automatique..."
                )
            )
        )

        # En mode lancement, ne jamais verrouiller automatiquement
        if LAUNCH_MODE:
            print(
                f"[ANTIRAID] Alerte sur {guild.name}. "
                "Mode lancement : aucun confinement."
            )
            return

        # Prolonger un confinement déjà actif
        if guild_id in raid_states:
            await activate_lockdown(guild, security_log)
            return

        # Activer le confinement si le mode lancement est désactivé
        await activate_lockdown(guild, security_log)

    print("[ANTIRAID] Protection active chargée.")

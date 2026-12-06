
import asyncio
import time
from collections import defaultdict, deque

import discord


# =========================
# CONFIGURATION
# =========================

ACTION_LIMIT = 3
TIME_WINDOW = 10

RESTORE_DELAY = 600  # 10 minutes
ALERT_COOLDOWN = 60

WHITELIST = {
    # Ajoute ici les IDs des administrateurs de confiance.
    # Exemple : 123456789012345678,
}

# Permissions considérées comme dangereuses.
DANGEROUS_PERMISSIONS = (
    "administrator",
    "manage_guild",
    "manage_roles",
    "manage_channels",
    "manage_webhooks",
    "ban_members",
    "kick_members",
    "manage_messages",
    "mention_everyone",
)


# =========================
# ACTIONS SURVEILLÉES
# =========================

ACTION_NAMES = {
    discord.AuditLogAction.channel_delete: "Suppression de salon",
    discord.AuditLogAction.channel_create: "Création de salon",
    discord.AuditLogAction.role_delete: "Suppression de rôle",
    discord.AuditLogAction.role_create: "Création de rôle",
    discord.AuditLogAction.ban: "Bannissement",
    discord.AuditLogAction.kick: "Expulsion",
    discord.AuditLogAction.webhook_create: "Création de webhook",
    discord.AuditLogAction.webhook_delete: "Suppression de webhook",
    discord.AuditLogAction.bot_add: "Ajout de bot",
    discord.AuditLogAction.overwrite_create: "Création de permissions",
    discord.AuditLogAction.overwrite_update: "Modification de permissions",
    discord.AuditLogAction.overwrite_delete: "Suppression de permissions",
}

action_history = defaultdict(deque)
active_quarantines = {}
last_alert = defaultdict(float)


# =========================
# OUTILS
# =========================

def has_dangerous_permissions(role):
    permissions = role.permissions

    return any(
        getattr(permissions, permission, False)
        for permission in DANGEROUS_PERMISSIONS
    )


def is_sensitive_role_update(entry):
    before = getattr(entry, "before", None)
    after = getattr(entry, "after", None)

    if before is None or after is None:
        return False

    before_permissions = getattr(before, "permissions", None)
    after_permissions = getattr(after, "permissions", None)

    if before_permissions is None or after_permissions is None:
        return False

    for permission in DANGEROUS_PERMISSIONS:
        if (
            not getattr(before_permissions, permission, False)
            and getattr(after_permissions, permission, False)
        ):
            return True

    return False


async def send_owner_alert(guild, message):
    try:
        owner = guild.owner

        if owner is None:
            owner = await guild.fetch_member(guild.owner_id)

        await owner.send(message)

    except (discord.Forbidden, discord.HTTPException):
        print("[ANTINUKE] Impossible d'envoyer un MP au propriétaire.")


async def send_member_dm(member, guild):
    try:
        await member.send(
            f"🚨 **DEV & DEFEND SECURITY — ALERTE ANTI-NUKE**\n\n"
            f"Une activité administrative suspecte a été détectée "
            f"sur le serveur **{guild.name}**.\n\n"
            f"Tes rôles disposant de permissions sensibles ont été "
            f"temporairement retirés par le système de protection.\n\n"
            f"Durée prévue : **10 minutes**.\n"
            f"Le propriétaire du serveur a été averti.\n\n"
            f"Si tu penses qu'il s'agit d'une erreur, contacte "
            f"le propriétaire du serveur."
        )

    except (discord.Forbidden, discord.HTTPException):
        print(f"[ANTINUKE] MP impossible pour {member}.")


# =========================
# RESTAURATION DES RÔLES
# =========================

async def restore_roles(guild_id, member_id, role_ids, security_log):
    await asyncio.sleep(RESTORE_DELAY)

    guild = bot_reference.get_guild(guild_id)

    if guild is None:
        return

    member = guild.get_member(member_id)

    if member is None:
        try:
            member = await guild.fetch_member(member_id)
        except discord.NotFound:
            active_quarantines.pop((guild_id, member_id), None)
            return
        except discord.HTTPException:
            return

    restored = []
    failed = []

    for role_id in role_ids:
        role = guild.get_role(role_id)

        if role is None:
            continue

        if role in member.roles:
            continue

        if role >= guild.me.top_role or role.managed:
            failed.append(role.name)
            continue

        try:
            await member.add_roles(
                role,
                reason="Fin de la protection Anti-Nuke V3"
            )
            restored.append(role.name)

        except (discord.Forbidden, discord.HTTPException):
            failed.append(role.name)

    active_quarantines.pop((guild_id, member_id), None)

    message = (
        f"🔓 **ANTI-NUKE V3 — RESTAURATION**\n"
        f"Membre : {member} (`{member.id}`)\n"
        f"Rôles restaurés : {len(restored)}\n"
        f"Rôles non restaurés : {len(failed)}"
    )

    await security_log(guild, message)

    await send_owner_alert(
        guild,
        message
    )


# =========================
# NEUTRALISATION
# =========================

async def quarantine_member(guild, member, security_log, actions):
    key = (guild.id, member.id)

    if key in active_quarantines:
        return

    if member.id == guild.owner_id:
        return

    bot_member = guild.me

    if bot_member is None:
        return

    dangerous_roles = [
        role for role in member.roles
        if role != guild.default_role
        and not role.managed
        and role < bot_member.top_role
        and has_dangerous_permissions(role)
    ]

    if not dangerous_roles:
        await security_log(
            guild,
            f"⚠️ ANTI-NUKE : activité suspecte détectée chez "
            f"{member} (`{member.id}`), mais aucun rôle dangereux "
            f"retirable n'a été trouvé."
        )

        await send_owner_alert(
            guild,
            f"⚠️ **ANTI-NUKE V3 — ACTION IMPOSSIBLE**\n"
            f"Membre : {member} (`{member.id}`)\n"
            f"Aucune permission dangereuse retirable n'a été trouvée.\n"
            f"Actions détectées : {', '.join(actions)}"
        )
        return

    original_role_ids = [role.id for role in dangerous_roles]
    removed_roles = []

    for role in dangerous_roles:
        try:
            await member.remove_roles(
                role,
                reason="Anti-Nuke V3 : activité administrative suspecte"
            )
            removed_roles.append(role)

        except (discord.Forbidden, discord.HTTPException):
            print(
                f"[ANTINUKE] Impossible de retirer le rôle "
                f"{role.name} à {member}."
            )

    if not removed_roles:
        await send_owner_alert(
            guild,
            f"🚨 **ANTI-NUKE V3 — ÉCHEC DE NEUTRALISATION**\n"
            f"Membre : {member} (`{member.id}`)\n"
            f"Le bot n'a pas réussi à retirer ses rôles."
        )
        return

    active_quarantines[key] = original_role_ids

    role_names = ", ".join(role.name for role in removed_roles)

    message = (
        f"🚨 **ANTI-NUKE V3 — MENACE NEUTRALISÉE**\n"
        f"Membre : {member} (`{member.id}`)\n"
        f"Actions détectées : {', '.join(actions)}\n"
        f"Rôles retirés : {role_names}\n"
        f"Restauration prévue dans 10 minutes."
    )

    await security_log(guild, message)
    await send_member_dm(member, guild)
    await send_owner_alert(guild, message)

    asyncio.create_task(
        restore_roles(
            guild.id,
            member.id,
            original_role_ids,
            security_log
        )
    )


# =========================
# INITIALISATION
# =========================

bot_reference = None


def setup_antinuke(bot, security_log):
    global bot_reference
    bot_reference = bot

    @bot.listen("on_audit_log_entry_create")
    async def detect_nuke(entry):

        guild = entry.guild
        actor = entry.user

        if guild is None or actor is None:
            return

        if actor.bot:
            return

        if actor.id == guild.owner_id:
            return

        if actor.id in WHITELIST:
            return

        action = entry.action
        action_name = ACTION_NAMES.get(action)

        # Détecte aussi les promotions de rôles sensibles.
        if action == discord.AuditLogAction.role_update:
            if not is_sensitive_role_update(entry):
                return
            action_name = "Attribution de permissions sensibles"

        if action_name is None:
            return

        key = (guild.id, actor.id)

        if key in active_quarantines:
            return

        now = time.monotonic()
        history = action_history[key]

        history.append((now, action_name))

        while history and now - history[0][0] > TIME_WINDOW:
            history.popleft()

        if len(history) < ACTION_LIMIT:
            return

        if now - last_alert[key] < ALERT_COOLDOWN:
            return

        last_alert[key] = now

        try:
            member = guild.get_member(actor.id)

            if member is None:
                member = await guild.fetch_member(actor.id)

        except (discord.NotFound, discord.HTTPException):
            return

        detected_actions = [name for _, name in history]

        print(
            f"[ANTINUKE V3] Activité suspecte : "
            f"{actor} sur {guild.name}"
        )

        await quarantine_member(
            guild,
            member,
            security_log,
            detected_actions
        )

    print("[ANTINUKE V3] Protection automatique chargée.")

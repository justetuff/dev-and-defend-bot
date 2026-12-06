
import discord
from discord import app_commands
from datetime import timedelta, datetime, timezone
from pathlib import Path
import aiosqlite

DB_PATH = Path(__file__).resolve().parent.parent / "database" / "moderation.db"


# =========================
# BASE DE DONNEES
# =========================

async def init_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS moderation_cases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                user_name TEXT NOT NULL,
                moderator_id INTEGER NOT NULL,
                moderator_name TEXT NOT NULL,
                action TEXT NOT NULL,
                reason TEXT NOT NULL,
                duration INTEGER,
                created_at TEXT NOT NULL,
                corrected INTEGER DEFAULT 0,
                correction_reason TEXT,
                corrected_by INTEGER
            )
        """)
        await db.commit()


async def save_case(guild, user_id, user_name, moderator,
                    action, reason, duration=None):

    await init_db()

    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("""
            INSERT INTO moderation_cases (
                guild_id, user_id, user_name,
                moderator_id, moderator_name,
                action, reason, duration, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            guild.id,
            user_id,
            str(user_name),
            moderator.id,
            str(moderator),
            action,
            reason[:1000],
            duration,
            datetime.now(timezone.utc).isoformat()
        ))

        case_id = cursor.lastrowid
        await db.commit()

    return case_id


async def get_recurrence_count(guild_id, user_id):
    await init_db()

    since = (
        datetime.now(timezone.utc) - timedelta(days=30)
    ).isoformat()

    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("""
            SELECT COUNT(*)
            FROM moderation_cases
            WHERE guild_id = ?
            AND user_id = ?
            AND action IN ('MUTE', 'BAN')
            AND corrected = 0
            AND created_at >= ?
        """, (guild_id, user_id, since))

        result = await cursor.fetchone()

    return result[0]


async def send_log(security_log, guild, message):
    try:
        await security_log(guild, message)
    except Exception as error:
        print(f"[MODERATION] Erreur de log : {error}")


async def check_recurrence(guild, user_id, user_name,
                           security_log):

    count = await get_recurrence_count(guild.id, user_id)

    if count >= 2:
        await send_log(
            security_log,
            guild,
            f"⚠️ **RÉCIDIVE DÉTECTÉE**\n"
            f"Membre : {user_name} (`{user_id}`)\n"
            f"Sanctions sur 30 jours : **{count}**\n"
            f"Une vérification par l'équipe de modération est recommandée."
        )


# =========================
# AFFICHAGE HISTORIQUE
# =========================

def create_case_embed(row):

    (case_id, user_id, user_name, moderator_name,
     action, reason, duration, created_at,
     corrected, correction_reason) = row

    try:
        date = datetime.fromisoformat(created_at)
        date_text = discord.utils.format_dt(date, style="F")
    except ValueError:
        date_text = created_at

    embed = discord.Embed(
        title=f"Dossier de modération #{case_id}",
        color=discord.Color.orange()
    )

    embed.add_field(
        name="Membre",
        value=f"{user_name}\n`{user_id}`",
        inline=False
    )

    embed.add_field(
        name="Sanction",
        value=action,
        inline=True
    )

    embed.add_field(
        name="Modérateur",
        value=moderator_name,
        inline=True
    )

    embed.add_field(
        name="Motif",
        value=reason[:1000],
        inline=False
    )

    if duration:
        embed.add_field(
            name="Durée",
            value=f"{duration} minute(s)",
            inline=True
        )

    embed.add_field(
        name="Date",
        value=date_text,
        inline=False
    )

    if corrected:
        embed.add_field(
            name="Statut",
            value=f"Corrigé : {correction_reason or 'Aucun détail'}",
            inline=False
        )

    return embed


# =========================
# COMMANDES
# =========================

def setup_moderation(bot, security_log):

    moderation = app_commands.Group(
        name="moderation",
        description="Commandes de modération Dev & Defend."
    )

    # MUTE
    @moderation.command(name="mute", description="Mute un membre.")
    @app_commands.checks.has_permissions(moderate_members=True)
    async def mute(
        interaction: discord.Interaction,
        membre: discord.Member,
        duree: app_commands.Range[int, 1, 40320],
        raison: str = "Aucune raison précisée"
    ):

        if membre.bot or membre.id == interaction.user.id:
            return await interaction.response.send_message(
                "Tu ne peux pas sanctionner ce membre.",
                ephemeral=True
            )

        if membre.top_role >= interaction.user.top_role:
            return await interaction.response.send_message(
                "Tu ne peux pas sanctionner un membre ayant un rôle égal ou supérieur au tien.",
                ephemeral=True
            )

        if membre.top_role >= interaction.guild.me.top_role:
            return await interaction.response.send_message(
                "Mon rôle est trop bas pour sanctionner ce membre.",
                ephemeral=True
            )

        try:
            await membre.timeout(
                timedelta(minutes=duree),
                reason=raison
            )
        except discord.Forbidden:
            return await interaction.response.send_message(
                "Je n'ai pas les permissions nécessaires.",
                ephemeral=True
            )
        except discord.HTTPException as error:
            return await interaction.response.send_message(
                f"Erreur Discord : {error}",
                ephemeral=True
            )

        case_id = await save_case(
            interaction.guild,
            membre.id,
            membre,
            interaction.user,
            "MUTE",
            raison,
            duree
        )

        try:
            await membre.send(
                f"🔇 **Timeout appliqué**\n"
                f"Serveur : {interaction.guild.name}\n"
                f"Durée : {duree} minute(s)\n"
                f"Raison : {raison}"
            )
        except discord.HTTPException:
            pass

        await interaction.response.send_message(
            f"🔇 {membre.mention} a été mute pendant {duree} minute(s).\n"
            f"Dossier : `#{case_id}`"
        )

        await send_log(
            security_log,
            interaction.guild,
            f"🔇 **MUTE**\n"
            f"Membre : {membre.mention}\n"
            f"Modérateur : {interaction.user.mention}\n"
            f"Durée : {duree} minute(s)\n"
            f"Motif : {raison}\n"
            f"Dossier : #{case_id}"
        )

        await check_recurrence(
            interaction.guild,
            membre.id,
            membre,
            security_log
        )

    # UNMUTE
    @moderation.command(name="unmute", description="Retire le timeout.")
    @app_commands.checks.has_permissions(moderate_members=True)
    async def unmute(
        interaction: discord.Interaction,
        membre: discord.Member,
        raison: str = "Aucune raison précisée"
    ):

        if membre.timed_out_until is None:
            return await interaction.response.send_message(
                "Ce membre n'est pas en timeout.",
                ephemeral=True
            )

        if membre.top_role >= interaction.user.top_role:
            return await interaction.response.send_message(
                "Tu ne peux pas modifier le timeout de ce membre.",
                ephemeral=True
            )

        try:
            await membre.timeout(None, reason=raison)
        except discord.Forbidden:
            return await interaction.response.send_message(
                "Permission manquante.",
                ephemeral=True
            )
        except discord.HTTPException as error:
            return await interaction.response.send_message(
                f"Erreur Discord : {error}",
                ephemeral=True
            )

        await interaction.response.send_message(
            f"🔊 Timeout retiré pour {membre.mention}."
        )

        await send_log(
            security_log,
            interaction.guild,
            f"🔓 **UNMUTE**\n"
            f"Membre : {membre.mention}\n"
            f"Modérateur : {interaction.user.mention}\n"
            f"Motif : {raison}"
        )

    # BAN
    @moderation.command(name="ban", description="Bannit un membre.")
    @app_commands.checks.has_permissions(ban_members=True)
    async def ban(
        interaction: discord.Interaction,
        membre: discord.Member,
        raison: str = "Aucune raison précisée"
    ):

        if membre.id == interaction.user.id:
            return await interaction.response.send_message(
                "Tu ne peux pas te bannir toi-même.",
                ephemeral=True
            )

        if membre.id == interaction.guild.owner_id:
            return await interaction.response.send_message(
                "Impossible de bannir le propriétaire.",
                ephemeral=True
            )

        if membre.top_role >= interaction.user.top_role:
            return await interaction.response.send_message(
                "Tu ne peux pas bannir ce membre.",
                ephemeral=True
            )

        if membre.top_role >= interaction.guild.me.top_role:
            return await interaction.response.send_message(
                "Mon rôle est trop bas pour bannir ce membre.",
                ephemeral=True
            )

        try:
            await interaction.guild.ban(
                membre,
                reason=f"{raison} | Modérateur : {interaction.user}"
            )
        except discord.Forbidden:
            return await interaction.response.send_message(
                "Permission manquante.",
                ephemeral=True
            )
        except discord.HTTPException as error:
            return await interaction.response.send_message(
                f"Erreur Discord : {error}",
                ephemeral=True
            )

        case_id = await save_case(
            interaction.guild,
            membre.id,
            membre,
            interaction.user,
            "BAN",
            raison
        )

        await interaction.response.send_message(
            f"🔨 **{membre}** a été banni.\nDossier : `#{case_id}`"
        )

        await send_log(
            security_log,
            interaction.guild,
            f"🔨 **BAN**\n"
            f"Membre : {membre} (`{membre.id}`)\n"
            f"Modérateur : {interaction.user.mention}\n"
            f"Motif : {raison}\n"
            f"Dossier : #{case_id}"
        )

        await check_recurrence(
            interaction.guild,
            membre.id,
            membre,
            security_log
        )

    # UNBAN
    @moderation.command(name="unban", description="Débannit un utilisateur.")
    @app_commands.checks.has_permissions(ban_members=True)
    async def unban(
        interaction: discord.Interaction,
        user_id: str,
        raison: str = "Aucune raison précisée"
    ):

        if not user_id.isdigit():
            return await interaction.response.send_message(
                "Identifiant Discord invalide.",
                ephemeral=True
            )

        try:
            user = discord.Object(id=int(user_id))
            await interaction.guild.unban(
                user,
                reason=f"{raison} | Modérateur : {interaction.user}"
            )
        except discord.NotFound:
            return await interaction.response.send_message(
                "Cet utilisateur n'est pas banni.",
                ephemeral=True
            )
        except discord.Forbidden:
            return await interaction.response.send_message(
                "Permission manquante.",
                ephemeral=True
            )
        except discord.HTTPException as error:
            return await interaction.response.send_message(
                f"Erreur Discord : {error}",
                ephemeral=True
            )

        await interaction.response.send_message(
            f"✅ Utilisateur `{user_id}` débanni."
        )

        await send_log(
            security_log,
            interaction.guild,
            f"🔓 **UNBAN**\n"
            f"ID : `{user_id}`\n"
            f"Modérateur : {interaction.user.mention}\n"
            f"Motif : {raison}"
        )

    # HISTORIQUE D'UN UTILISATEUR
    @moderation.command(
        name="historique",
        description="Consulte l'historique d'un utilisateur."
    )
    @app_commands.checks.has_permissions(moderate_members=True)
    async def historique(
        interaction: discord.Interaction,
        utilisateur_id: str
    ):

        if not utilisateur_id.isdigit():
            return await interaction.response.send_message(
                "ID utilisateur invalide.",
                ephemeral=True
            )

        await init_db()

        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute("""
                SELECT id, user_id, user_name, moderator_name,
                       action, reason, duration, created_at,
                       corrected, correction_reason
                FROM moderation_cases
                WHERE guild_id = ? AND user_id = ?
                ORDER BY id DESC LIMIT 10
            """, (interaction.guild.id, int(utilisateur_id)))

            rows = await cursor.fetchall()

        count = await get_recurrence_count(
            interaction.guild.id,
            int(utilisateur_id)
        )

        if not rows:
            return await interaction.response.send_message(
                "Aucun historique trouvé pour cet utilisateur.",
                ephemeral=True
            )

        await interaction.response.send_message(
            f"📚 **Historique de `{utilisateur_id}`**\n"
            f"Sanctions sur les 30 derniers jours : **{count}**",
            embeds=[create_case_embed(row) for row in rows],
            ephemeral=True
        )

    # HISTORIQUE DU SERVEUR
    @moderation.command(
        name="historique_serveur",
        description="Consulte les dernières sanctions du serveur."
    )
    @app_commands.checks.has_permissions(moderate_members=True)
    async def historique_serveur(interaction: discord.Interaction):

        await init_db()

        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute("""
                SELECT id, user_id, user_name, moderator_name,
                       action, reason, duration, created_at,
                       corrected, correction_reason
                FROM moderation_cases
                WHERE guild_id = ?
                ORDER BY id DESC LIMIT 10
            """, (interaction.guild.id,))

            rows = await cursor.fetchall()

        if not rows:
            return await interaction.response.send_message(
                "Aucune sanction enregistrée.",
                ephemeral=True
            )

        await interaction.response.send_message(
            "📚 **Dernières sanctions du serveur**",
            embeds=[create_case_embed(row) for row in rows],
            ephemeral=True
        )

    # CORRECTION D'UN DOSSIER
    @moderation.command(
        name="corriger_historique",
        description="Marque un dossier comme corrigé sans effacer sa trace."
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def corriger_historique(
        interaction: discord.Interaction,
        dossier_id: app_commands.Range[int, 1, 2147483647],
        raison: str
    ):

        await init_db()

        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute("""
                UPDATE moderation_cases
                SET corrected = 1,
                    correction_reason = ?,
                    corrected_by = ?
                WHERE id = ? AND guild_id = ? AND corrected = 0
            """, (
                raison[:1000],
                interaction.user.id,
                dossier_id,
                interaction.guild.id
            ))

            await db.commit()

        if cursor.rowcount == 0:
            return await interaction.response.send_message(
                "Dossier introuvable ou déjà corrigé.",
                ephemeral=True
            )

        await interaction.response.send_message(
            f"✅ Dossier `#{dossier_id}` marqué comme corrigé.\n"
            "La trace est conservée. Cette commande ne retire pas "
            "un timeout ou un bannissement Discord.",
            ephemeral=True
        )

        await send_log(
            security_log,
            interaction.guild,
            f"📝 **DOSSIER CORRIGÉ**\n"
            f"Dossier : #{dossier_id}\n"
            f"Administrateur : {interaction.user.mention}\n"
            f"Motif : {raison}"
        )

    bot.tree.add_command(moderation)

    print("[MODERATION] Historique et récidive chargés.")

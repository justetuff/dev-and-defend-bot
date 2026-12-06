
import os
import io
import discord
import aiosqlite

from datetime import datetime, timezone
from pathlib import Path
from discord import app_commands
from discord.ext import commands


# ==========================================
# CONFIGURATION
# ==========================================

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "database" / "tickets.db"

STAFF_ROLE_IDS = {
    int(role_id.strip())
    for role_id in os.getenv("TICKET_STAFF_ROLE_IDS", "").split(",")
    if role_id.strip().isdigit()
}
TICKET_CATEGORY_ID = int(os.getenv("TICKET_CATEGORY_ID", "0"))
TICKET_LOG_CHANNEL_ID = int(
    os.getenv("TICKET_LOG_CHANNEL_ID", "0")
)

TICKET_REVIEWS_CHANNEL_ID = int(
    os.getenv("TICKET_REVIEWS_CHANNEL_ID", "0")
)

TICKET_CATEGORIES = {
    "support": "Support général",
    "programmation": "Aide en programmation",
    "cybersecurite": "Cybersécurité",
    "partenariat": "Partenariat",
    "signalement": "Signalement",
}


# ==========================================
# BASE DE DONNÉES
# ==========================================

async def init_database():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                category TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                created_at TEXT NOT NULL,
                closed_at TEXT
            )
        """)

        await db.execute("""
            CREATE INDEX IF NOT EXISTS idx_ticket_user_category
            ON tickets(user_id, category, status)
        """)
        cursor = await db.execute("PRAGMA table_info(tickets)")
        columns = [row[1] for row in await cursor.fetchall()]

        if "claimed_by" not in columns:
            await db.execute(
                "ALTER TABLE tickets ADD COLUMN claimed_by INTEGER"
            )

        await db.execute("""
            CREATE TABLE IF NOT EXISTS ticket_reviews (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_channel_id INTEGER NOT NULL UNIQUE,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                rating INTEGER NOT NULL,
                comment TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)

        await db.commit()


async def get_ticket(channel_id):
    await init_database()

    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row

        cursor = await db.execute(
            "SELECT * FROM tickets WHERE channel_id = ?",
            (channel_id,)
        )

        return await cursor.fetchone()


async def create_ticket_record(
    guild_id,
    channel_id,
    user_id,
    category
):
    await init_database()

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT INTO tickets (
                guild_id,
                channel_id,
                user_id,
                category,
                status,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
        """, (
            guild_id,
            channel_id,
            user_id,
            category,
            "open",
            datetime.now(timezone.utc).isoformat()
        ))

        await db.commit()


async def update_ticket_status(channel_id, status):
    await init_database()

    async with aiosqlite.connect(DB_PATH) as db:
        if status == "closed":
            await db.execute("""
                UPDATE tickets
                SET status = ?, closed_at = ?
                WHERE channel_id = ?
            """, (
                status,
                datetime.now(timezone.utc).isoformat(),
                channel_id
            ))
        else:
            await db.execute("""
                UPDATE tickets
                SET status = ?, closed_at = NULL
                WHERE channel_id = ?
            """, (status, channel_id))

        await db.commit()


async def has_open_ticket(user_id, guild_id, category):
    await init_database()

    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("""
            SELECT channel_id
            FROM tickets
            WHERE user_id = ?
            AND guild_id = ?
            AND category = ?
            AND status = 'open'
        """, (user_id, guild_id, category))

        return await cursor.fetchone()


# ==========================================
# PERMISSIONS
# ==========================================

def is_staff(member):
    if not isinstance(member, discord.Member):
        return False

    if member.guild_permissions.administrator:
        return True

    return any(role.id in STAFF_ROLE_IDS for role in member.roles)


def get_staff_roles(guild):
    return [
        role for role in guild.roles
        if role.id in STAFF_ROLE_IDS
    ]


# ==========================================
# LOGS
# ==========================================

async def send_ticket_log(bot, guild, message, file=None):
    channel_id = TICKET_LOG_CHANNEL_ID

    if channel_id == 0:
        channel_id = int(os.getenv("LOG_CHANNEL_ID", "0"))

    if channel_id == 0:
        return

    channel = bot.get_channel(channel_id)

    if channel is None:
        try:
            channel = await bot.fetch_channel(channel_id)
        except discord.HTTPException:
            return

    try:
        await channel.send(
            message,
            file=file,
            allowed_mentions=discord.AllowedMentions.none()
        )
    except discord.HTTPException:
        pass


# ==========================================
# TRANSCRIPT
# ==========================================

async def generate_transcript(channel):
    lines = [
        f"Transcript du ticket : {channel.name}",
        f"Serveur : {channel.guild.name}",
        f"Date : {datetime.now(timezone.utc).isoformat()}",
        "=" * 60,
        ""
    ]

    async for message in channel.history(
        limit=1000,
        oldest_first=True
    ):
        timestamp = message.created_at.strftime(
            "%d/%m/%Y %H:%M:%S"
        )

        content = message.content or "[Aucun texte]"

        lines.append(
            f"[{timestamp}] {message.author} : {content}"
        )

        for attachment in message.attachments:
            lines.append(
                f"  Pièce jointe : {attachment.filename}"
            )

        for embed in message.embeds:
            if embed.title:
                lines.append(f"  Embed : {embed.title}")

        lines.append("")

    content = "\n".join(lines)

    return discord.File(
        io.BytesIO(content.encode("utf-8")),
        filename=f"transcript-{channel.name}.txt"
    )


# ==========================================
# CRÉATION D'UN TICKET
# ==========================================


async def create_ticket(interaction, category_key):
    guild = interaction.guild
    member = interaction.user

    # Répond immédiatement à Discord pour éviter le délai dépassé.
    await interaction.response.defer(ephemeral=True)

    if guild is None:
        await interaction.followup.send(
            "Cette fonction est uniquement disponible sur un serveur.",
            ephemeral=True
        )
        return

    category_name = TICKET_CATEGORIES[category_key]

    # Vérification du ticket déjà ouvert.
    existing = await has_open_ticket(
        member.id,
        guild.id,
        category_key
    )

    if existing:
        channel = guild.get_channel(existing[0])

        if channel:
            await interaction.followup.send(
                f"Tu as déjà un ticket ouvert : {channel.mention}",
                ephemeral=True
            )
            return

        await update_ticket_status(existing[0], "deleted")

    bot_member = guild.me

    if bot_member is None:
        await interaction.followup.send(
            "Impossible de récupérer les permissions du bot.",
            ephemeral=True
        )
        return

    overwrites = {
        guild.default_role: discord.PermissionOverwrite(
            view_channel=False
        ),
        member: discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            attach_files=True,
            embed_links=True
        ),
        bot_member: discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            manage_channels=True
        )
    }

    for staff_role in get_staff_roles(guild):
        overwrites[staff_role] = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            manage_messages=True
        )

    parent = None

    if TICKET_CATEGORY_ID:
        parent = guild.get_channel(TICKET_CATEGORY_ID)

        if not isinstance(parent, discord.CategoryChannel):
            parent = None

    safe_name = member.display_name.lower().replace(" ", "-")[:20]

    channel = None

    try:
        channel = await guild.create_text_channel(
            name=f"ticket-{safe_name}",
            category=parent,
            overwrites=overwrites,
            topic=f"Ticket de {member} | Catégorie : {category_name}"
        )

        await create_ticket_record(
            guild.id,
            channel.id,
            member.id,
            category_key
        )

        embed = discord.Embed(
            title=f"🎫 {category_name}",
            description=(
                f"Bienvenue {member.mention} sur le support de Dev & Defend !\n\n"
                "Ton ticket a bien été ouvert. Un membre du staff "
                "viendra prendre en charge ta demande.\n\n"
                "**📌 Comment va se dérouler ton ticket ?**\n\n"
                "1. Explique clairement ta demande.\n"
                "2. Ajoute les informations utiles à ta demande.\n"
                "3. Patiente jusqu'à la réponse du staff.\n"
                "4. Réponds aux éventuelles questions.\n"
                "5. Une fois ta demande résolue, ferme ton ticket.\n\n"
                "**⚠️ Quelques règles :**\n"
                "• Reste respectueux avec le staff.\n"
                "• Évite les messages inutiles.\n"
                "• Ne partage jamais tes mots de passe.\n\n"
                "Utilise le bouton ci-dessous pour fermer ton ticket."
            ),
            color=discord.Color.blue()
        )

        embed.add_field(
            name="👤 Créé par",
            value=member.mention,
            inline=True
        )

        embed.add_field(
            name="📂 Catégorie",
            value=category_name,
            inline=True
        )

        embed.set_footer(
            text="Dev & Defend • Système de support"
        )

        await channel.send(
            content=member.mention,
            embed=embed,
            view=TicketControls()
        )

        await interaction.followup.send(
            f"✅ Ton ticket a été créé : {channel.mention}",
            ephemeral=True
        )

        await send_ticket_log(
            interaction.client,
            guild,
            f"🎫 Ticket créé : {channel.mention} par {member.mention} ({category_name})"
        )

    except discord.Forbidden:
        await interaction.followup.send(
            "❌ Le bot n'a pas les permissions nécessaires pour créer ou configurer le ticket.",
            ephemeral=True
        )

        if channel:
            await channel.delete(reason="Échec de création du ticket")

    except Exception as error:
        print(f"[TICKETS] Erreur création : {error}")

        await interaction.followup.send(
            "❌ Une erreur est survenue pendant la création du ticket. Consulte la console du bot.",
            ephemeral=True
        )

        if channel:
            await channel.delete(reason="Échec de création du ticket")



# ==========================================
# MENU DE SÉLECTION
# ==========================================

class TicketSelect(discord.ui.Select):
    def __init__(self):
        options = [
            discord.SelectOption(
                label="Support général",
                value="support",
                description="Une question sur le serveur.",
                emoji="🛠️"
            ),
            discord.SelectOption(
                label="Aide en programmation",
                value="programmation",
                description="Besoin d'aide en développement.",
                emoji="💻"
            ),
            discord.SelectOption(
                label="Cybersécurité",
                value="cybersecurite",
                description="Une question de cybersécurité.",
                emoji="🛡️"
            ),
            discord.SelectOption(
                label="Partenariat",
                value="partenariat",
                description="Proposer un partenariat.",
                emoji="🤝"
            ),
            discord.SelectOption(
                label="Signalement",
                value="signalement",
                description="Signaler un problème.",
                emoji="🚩"
            )
        ]

        super().__init__(
            placeholder="Choisis la catégorie de ton ticket...",
            min_values=1,
            max_values=1,
            options=options,
            custom_id="devdefend:ticket_select"
        )

    async def callback(self, interaction):
        await create_ticket(
            interaction,
            self.values[0]
        )


class TicketPanel(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(TicketSelect())

# ==========================================
# AVIS DE SATISFACTION
# ==========================================


class ReviewModal(discord.ui.Modal):
    def __init__(self, ticket_channel_id, rating, guild_id):
        super().__init__(title="Donner ton avis")

        self.ticket_channel_id = ticket_channel_id
        self.rating = rating
        self.guild_id = guild_id

        self.comment = discord.ui.TextInput(
            label="Ton commentaire",
            placeholder="Explique ton expérience avec notre équipe...",
            style=discord.TextStyle.paragraph,
            min_length=5,
            max_length=1000,
            required=True
        )

        self.add_item(self.comment)

    async def on_submit(self, interaction: discord.Interaction):
        await init_database()

        async with aiosqlite.connect(DB_PATH) as db:
            try:
                await db.execute("""
                    INSERT INTO ticket_reviews (
                        ticket_channel_id,
                        guild_id,
                        user_id,
                        rating,
                        comment,
                        created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (
                    self.ticket_channel_id,
                    self.guild_id,
                    interaction.user.id,
                    self.rating,
                    self.comment.value,
                    datetime.now(timezone.utc).isoformat()
                ))

                await db.commit()

            except aiosqlite.IntegrityError:
                await interaction.response.send_message(
                    "Tu as déjà donné ton avis pour ce ticket.",
                    ephemeral=True
                )
                return

        review_channel = interaction.client.get_channel(
            TICKET_REVIEWS_CHANNEL_ID
        )

        if review_channel is None and TICKET_REVIEWS_CHANNEL_ID:
            try:
                review_channel = await interaction.client.fetch_channel(
                    TICKET_REVIEWS_CHANNEL_ID
                )
            except discord.HTTPException:
                review_channel = None

        if review_channel is None:
            await interaction.response.send_message(
                "Ton avis est enregistré, mais le salon public est introuvable.",
                ephemeral=True
            )
            return

        embed = discord.Embed(
            title="⭐ Nouvel avis reçu",
            description=(
                f"**Note :** {'⭐' * self.rating} ({self.rating}/5)\n\n"
                f"**Commentaire :**\n{self.comment.value}"
            ),
            color=discord.Color.gold(),
            timestamp=datetime.now(timezone.utc)
        )

        embed.add_field(
            name="Membre",
            value=interaction.user.mention,
            inline=True
        )

        embed.set_footer(
            text="Dev & Defend • Avis de satisfaction"
        )

        await review_channel.send(
            embed=embed,
            allowed_mentions=discord.AllowedMentions.none()
        )

        await interaction.response.send_message(
            "Merci ! Ton avis a bien été publié. ⭐",
            ephemeral=True
        )


class ReviewSelect(discord.ui.Select):
    def __init__(self, ticket_channel_id, guild_id):
        self.ticket_channel_id = ticket_channel_id
        self.guild_id = guild_id

        options = [
            discord.SelectOption(
                label=f"{rating}/5 étoiles",
                value=str(rating),
                emoji="⭐"
            )
            for rating in range(5, 0, -1)
        ]

        super().__init__(
            placeholder="Choisis ta note...",
            min_values=1,
            max_values=1,
            options=options
        )

    async def callback(self, interaction: discord.Interaction):
        rating = int(self.values[0])

        await interaction.response.send_modal(
            ReviewModal(
                self.ticket_channel_id,
                rating,
                self.guild_id
            )
        )


class ReviewView(discord.ui.View):
    def __init__(self, ticket_channel_id, guild_id):
        super().__init__(timeout=604800)

        self.add_item(
            ReviewSelect(ticket_channel_id, guild_id)
        )

async def send_review_request(bot, ticket):
    await init_database()

    # Vérifier si un avis existe déjà
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("""
            SELECT id FROM ticket_reviews
            WHERE ticket_channel_id = ?
        """, (ticket["channel_id"],))

        existing_review = await cursor.fetchone()

    if existing_review:
        return "already_sent"

    try:
        # Récupérer le membre même s'il n'est pas dans le cache
        user = await bot.fetch_user(ticket["user_id"])

        await user.send(
            "⭐ **Merci d'avoir utilisé le support de Dev & Defend !**\n\n"
            "Ton ticket vient d'être clôturé.\n"
            "Nous aimerions connaître ton avis sur l'aide reçue.\n\n"
            "Choisis une note puis laisse un commentaire.",
            view=ReviewView(
                ticket["channel_id"],
                ticket["guild_id"]
            )
        )

        return "sent"

    except discord.Forbidden:
        return "blocked"

    except discord.HTTPException as error:
        print(f"[AVIS] Erreur d'envoi du MP : {error}")
        return "error"

# ==========================================
# BOUTONS DES TICKETS
# ==========================================

class TicketControls(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Prendre en charge",
        emoji="🙋",
        style=discord.ButtonStyle.primary,
        custom_id="devdefend:ticket_claim"
    )
    async def claim_ticket(self, interaction, button):
        ticket = await get_ticket(interaction.channel.id)

        if ticket is None:
            await interaction.response.send_message(
                "Ticket introuvable.",
                ephemeral=True
            )
            return

        if not is_staff(interaction.user):
            await interaction.response.send_message(
                "Seul le staff peut prendre en charge un ticket.",
                ephemeral=True
            )
            return

        if ticket["status"] != "open":
            await interaction.response.send_message(
                "Impossible de prendre en charge un ticket fermé.",
                ephemeral=True
            )
            return

        await init_database()

        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute("""
                UPDATE tickets
                SET claimed_by = ?
                WHERE channel_id = ?
                AND status = 'open'
                AND claimed_by IS NULL
            """, (
                interaction.user.id,
                interaction.channel.id
            ))

            await db.commit()

            claimed = cursor.rowcount

        if claimed == 0:
            await interaction.response.send_message(
                "Ce ticket est déjà pris en charge par un membre du staff.",
                ephemeral=True
            )
            return

        await interaction.response.send_message(
            f"🙋 {interaction.user.mention} prend en charge ce ticket."
        )

        await send_ticket_log(
            interaction.client,
            interaction.guild,
            f"🙋 {interaction.user.mention} a pris en charge {interaction.channel.mention}."
        )

    @discord.ui.button(
        label="Libérer le ticket",
        emoji="↩️",
        style=discord.ButtonStyle.secondary,
        custom_id="devdefend:ticket_unclaim"
    )
    async def unclaim_ticket(self, interaction, button):
        ticket = await get_ticket(interaction.channel.id)

        if ticket is None:
            await interaction.response.send_message(
                "Ticket introuvable.",
                ephemeral=True
            )
            return

        if not is_staff(interaction.user):
            await interaction.response.send_message(
                "Seul le staff peut libérer un ticket.",
                ephemeral=True
            )
            return

        if ticket["claimed_by"] is None:
            await interaction.response.send_message(
                "Ce ticket n'est actuellement pris en charge par personne.",
                ephemeral=True
            )
            return

        if (
            ticket["claimed_by"] != interaction.user.id
            and not interaction.user.guild_permissions.administrator
        ):
            await interaction.response.send_message(
                "Seul le membre qui a pris le ticket ou un administrateur peut le libérer.",
                ephemeral=True
            )
            return

        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("""
                UPDATE tickets
                SET claimed_by = NULL
                WHERE channel_id = ?
            """, (interaction.channel.id,))

            await db.commit()

        await interaction.response.send_message(
            f"↩️ {interaction.user.mention} a libéré ce ticket."
        )

        await send_ticket_log(
            interaction.client,
            interaction.guild,
            f"↩️ Ticket libéré : {interaction.channel.mention}."
        )

        super().__init__(timeout=None)

    @discord.ui.button(
        label="Fermer",
        emoji="🔒",
        style=discord.ButtonStyle.secondary,
        custom_id="devdefend:ticket_close"
    )
    async def close_ticket(self, interaction, button):
        ticket = await get_ticket(interaction.channel.id)

        if ticket is None:
            await interaction.response.send_message(
                "Ce salon n'est pas un ticket enregistré.",
                ephemeral=True
            )
            return

        if interaction.user.id != ticket["user_id"] and not is_staff(interaction.user):
            await interaction.response.send_message(
                "Tu ne peux pas fermer ce ticket.",
                ephemeral=True
            )
        result = await send_review_request(
            interaction.client,
            ticket
        )

        if result == "blocked":
            await channel.send(
                "⚠️ Impossible d'envoyer le formulaire : les MP du membre sont fermés."
            )

            return

        if ticket["status"] != "open":
            await interaction.response.send_message(
                "Ce ticket est déjà fermé.",
                ephemeral=True
            )
            return

        channel = interaction.channel
        owner = channel.guild.get_member(ticket["user_id"])

        if owner:
            overwrite = channel.overwrites_for(owner)
            overwrite.send_messages = False
            await channel.set_permissions(owner, overwrite=overwrite)

        await update_ticket_status(channel.id, "closed")

        transcript = await generate_transcript(channel)

        await send_ticket_log(
            interaction.client,
            channel.guild,
            f"🔒 Ticket fermé : {channel.mention} par {interaction.user.mention}",
            file=transcript
        )

        await interaction.response.send_message(
            "🔒 Ce ticket a été fermé. Le staff peut le rouvrir si nécessaire."
        )

    @discord.ui.button(
        label="Rouvrir",
        emoji="🔓",
        style=discord.ButtonStyle.success,
        custom_id="devdefend:ticket_reopen"
    )
    async def reopen_ticket(self, interaction, button):
        ticket = await get_ticket(interaction.channel.id)

        if ticket is None:
            await interaction.response.send_message(
                "Ticket introuvable.",
                ephemeral=True
            )
            return

        if not is_staff(interaction.user):
            await interaction.response.send_message(
                "Seul le staff peut rouvrir un ticket.",
                ephemeral=True
            )
            return

        if ticket["status"] != "closed":
            await interaction.response.send_message(
                "Ce ticket n'est pas fermé.",
                ephemeral=True
            )
            return

        owner = interaction.guild.get_member(ticket["user_id"])

        if owner:
            overwrite = interaction.channel.overwrites_for(owner)
            overwrite.view_channel = True
            overwrite.send_messages = True
            overwrite.read_message_history = True

            await interaction.channel.set_permissions(
                owner,
                overwrite=overwrite
            )

        await update_ticket_status(
            interaction.channel.id,
            "open"
        )

        await interaction.response.send_message(
            f"🔓 Ticket rouvert par {interaction.user.mention}."
        )

        await send_ticket_log(
            interaction.client,
            interaction.guild,
            f"🔓 Ticket rouvert : {interaction.channel.mention}"
        )

    @discord.ui.button(
        label="Supprimer",
        emoji="🗑️",
        style=discord.ButtonStyle.danger,
        custom_id="devdefend:ticket_delete"
    )
    async def delete_ticket(self, interaction, button):
        ticket = await get_ticket(interaction.channel.id)

        if ticket is None:
            await interaction.response.send_message(
                "Ticket introuvable.",
                ephemeral=True
            )
            return

        if not is_staff(interaction.user):
            await interaction.response.send_message(
                "Seul le staff peut supprimer un ticket.",
                ephemeral=True
            )
            return

        channel = interaction.channel

        await update_ticket_status(
            channel.id,
            "deleted"
        )

        await send_ticket_log(
            interaction.client,
            interaction.guild,
            f"🗑️ Ticket supprimé : #{channel.name} par {interaction.user.mention}"
        )

        result = await send_review_request(
            interaction.client,
            ticket
        )

        if result == "sent":
            message = "🗑️ Ticket supprimé. Le formulaire d'avis a été envoyé en MP."
        elif result == "already_sent":
            message = "🗑️ Ticket supprimé. Un formulaire d'avis a déjà été envoyé."
        elif result == "blocked":
            message = "🗑️ Ticket supprimé, mais les MP du membre sont fermés."
        else:
            message = "🗑️ Ticket supprimé, mais l'envoi du formulaire a échoué."

        await interaction.response.send_message(message)

        await channel.delete(
            reason=f"Ticket supprimé par {interaction.user}"
        )


# ==========================================
# COMMANDE POUR PUBLIER LE PANNEAU
# ==========================================

def setup_tickets(bot, security_log=None):

    bot.add_view(TicketPanel())
    bot.add_view(TicketControls())

    @bot.tree.command(
        name="ticket_panel",
        description="Publier le panneau de création des tickets."
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def ticket_panel(interaction: discord.Interaction):

        embed = discord.Embed(
            title="🎫 Support • Dev & Defend",
            description=(
                "Bienvenue dans le centre de support de Dev & Defend !\n\n"
                "Sélectionne la catégorie correspondant à ta demande "
                "dans le menu ci-dessous.\n\n"
                "• 🛠️ Support général\n"
                "• 💻 Aide en programmation\n"
                "• 🛡️ Cybersécurité\n"
                "• 🤝 Partenariat\n"
                "• 🚩 Signalement\n\n"
                "Un salon privé sera automatiquement créé."
            ),
            color=discord.Color.blue()
        )

        embed.set_footer(
            text="Dev & Defend • Système de tickets"
        )

        await interaction.response.send_message(
            embed=embed,
            view=TicketPanel()
        )

    @ticket_panel.error
    async def ticket_panel_error(interaction, error):
        if isinstance(
            error,
            app_commands.MissingPermissions
        ):
            message = "Tu dois être administrateur pour publier le panneau."
        else:
            message = "Une erreur est survenue."

        if interaction.response.is_done():
            await interaction.followup.send(
                message,
                ephemeral=True
            )
        else:
            await interaction.response.send_message(
                message,
                ephemeral=True
            )

    print("[TICKETS] Système de tickets chargé.")

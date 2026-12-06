import re
import ipaddress
import asyncio
import difflib
from pathlib import Path
from datetime import datetime, timezone
from urllib.parse import urlsplit, parse_qs

import aiosqlite
import discord
from discord import app_commands


# ==========================================================
# DEV & DEFEND SECURITY — ANTI-PHISHING V2
# ==========================================================

DB_PATH = Path(__file__).resolve().parent.parent / "database" / "blacklist.db"

# These are convenience domains, NOT a guarantee that a URL is safe.
ALLOWED_DOMAINS = {
    "discord.com",
    "discord.gg",
    "youtube.com",
    "youtu.be",
    "github.com",
    "spotify.com",
}

SHORTENER_DOMAINS = {
    "bit.ly",
    "tinyurl.com",
    "t.co",
    "is.gd",
    "cutt.ly",
    "rebrand.ly",
    "ow.ly",
    "buff.ly",
    "shorturl.at",
}

REDIRECT_PARAMETERS = {
    "url", "redirect", "redirect_url", "next", "target",
    "destination", "continue", "return",
}

# Known phishing domains can be added here. Per-server blacklist
# entries are stored in SQLite through /blacklist add.
BLOCKED_DOMAINS = {
    "exemple-phishing.invalid",
}

# Brand names are used only for a basic lookalike-domain heuristic.
# This is not a complete brand-protection or reputation service.
PROTECTED_BRANDS = {
    "discord", "github", "google", "microsoft",
    "steam", "roblox", "paypal", "instagram",
}

URL_PATTERN = re.compile(
    r"""(?i)\b(?:https?://|www\.)[^\s<>"']+"""
)

MAX_URLS_PER_MESSAGE = 10
AUTO_DELETE_SCORE = 70
ALERT_SCORE = 50
MAX_MESSAGE_LENGTH = 1900


# ==========================================================
# DATABASE
# ==========================================================

async def init_database():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS blacklist (
                guild_id INTEGER NOT NULL,
                domain TEXT NOT NULL,
                added_by INTEGER,
                PRIMARY KEY (guild_id, domain)
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS allowlist (
                guild_id INTEGER NOT NULL,
                domain TEXT NOT NULL,
                added_by INTEGER,
                PRIMARY KEY (guild_id, domain)
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS scan_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,                scanned_by INTEGER NOT NULL,
                domain TEXT NOT NULL,
                score INTEGER NOT NULL,
                reasons TEXT,
                scanned_at TEXT NOT NULL
            )
        """)

        await db.execute("""
            CREATE INDEX IF NOT EXISTS idx_scan_guild
            ON scan_history(guild_id, id)
        """)

        await db.commit()


async def save_scan(guild_id, message_id, scanned_by, domain, score, reasons):
    await init_database()

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT INTO scan_history (
                guild_id, message_id, scanned_by,
                domain, score, reasons, scanned_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            guild_id,
            message_id,
            scanned_by,
            domain,
            score,
            " | ".join(reasons),
            datetime.now(timezone.utc).isoformat(),
        ))
        await db.commit()


# ==========================================================
# DOMAIN NORMALIZATION / LISTS
# ==========================================================

def normalize_domain(value):
    if not isinstance(value, str):
        return None

    value = value.strip().strip("<>")

    if not value:
        return None

    if value.lower().startswith("www."):
        value = "https://" + value
    elif "://" not in value:
        value = "https://" + value

    try:
        parsed = urlsplit(value)
        domain = (parsed.hostname or "").lower().rstrip(".")

        if not domain:
            return None

        domain = domain.encode("idna").decode("ascii")

        if len(domain) > 253:
            return None

        # IP addresses are returned as normalized hosts too.
        try:
            ipaddress.ip_address(domain)
            return domain
        except ValueError:
            pass

        labels = domain.split(".")
        for label in labels:
            if (
                not label
                or len(label) > 63
                or not re.fullmatch(r"[a-z0-9-]+", label)
                or label.startswith("-")
                or label.endswith("-")
            ):
                return None

        return domain

    except (ValueError, UnicodeError):
        return None


def domain_matches(domain, listed_domain):
    return domain == listed_domain or domain.endswith("." + listed_domain)


async def get_list_match(guild_id, domain, table):
    # table is selected internally, never supplied by a user.
    await init_database()
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            f"SELECT domain FROM {table} WHERE guild_id = ?",
            (guild_id,),
        ) as cursor:
            rows = await cursor.fetchall()

    for (listed_domain,) in rows:
        if domain_matches(domain, listed_domain):
            return listed_domain

    return None


async def is_blacklisted(guild_id, domain):
    if any(domain_matches(domain, item) for item in BLOCKED_DOMAINS):
        return True

    return await get_list_match(guild_id, domain, "blacklist") is not None


async def is_allowlisted(guild_id, domain):
    return await get_list_match(guild_id, domain, "allowlist") is not None


def is_allowed_reference_domain(domain):
    return any(domain_matches(domain, item) for item in ALLOWED_DOMAINS)


# ==========================================================
# URL EXTRACTION
# ==========================================================

def extract_urls(content):
    if not content:
        return []

    found = []
    for match in URL_PATTERN.findall(content):
        url = match.rstrip(".,!?;:)]}")

        if url.lower().startswith("www."):
            url = "https://" + url

        if url:
            found.append(url)

    return list(dict.fromkeys(found))


def extract_message_urls(message):
    texts = [message.content or ""]

    # Discord embeds may contain URLs outside message.content.
    for embed in message.embeds:
        if embed.url:
            texts.append(embed.url)
        if embed.title:
            texts.append(embed.title)
        if embed.description:
            texts.append(embed.description)
        if embed.author and embed.author.url:
            texts.append(embed.author.url)
        if embed.footer and embed.footer.text:
            texts.append(embed.footer.text)
        for field in embed.fields:
            texts.append(field.name)
            texts.append(field.value)

    urls = []
    for text in texts:
        urls.extend(extract_urls(text))

    return list(dict.fromkeys(urls))


# ==========================================================
# URL ANALYSIS
# ==========================================================

def add_reason(result, points, reason):
    result["score"] += points
    result["reasons"].append(reason)


def looks_like_brand(domain):
    labels = domain.split(".")
    for label in labels[:-1]:
        # Avoid matching official brand domains as lookalikes.
        for brand in PROTECTED_BRANDS:
            if label == brand:
                continue
            similarity = difflib.SequenceMatcher(None, label, brand).ratio()
            if similarity >= 0.84 and len(label) >= 5:
                return brand
    return None


async def analyze_url(guild_id, url):
    domain = normalize_domain(url)
    result = {
        "url": url,
        "domain": domain or "Domaine inconnu",
        "score": 0,
        "reasons": [],
        "level": "Faible",
        "blocked": False,
        "allowlisted": False,
    }

    if not domain:
        add_reason(result, 25, "URL ou domaine impossible à normaliser")
    else:
        if await is_allowlisted(guild_id, domain):
            result["allowlisted"] = True
            result["reasons"].append(
                "Domaine présent dans la liste blanche du serveur"
            )
            # An allowlist suppresses heuristic scoring, but never overrides
            # the explicit blacklist or a malformed URL.
            if await is_blacklisted(guild_id, domain):
                result["allowlisted"] = False

        if await is_blacklisted(guild_id, domain):
            result["blocked"] = True
            result["score"] = 100
            result["reasons"].append("Domaine présent dans la blacklist")

        elif result["allowlisted"]:
            result["score"] = 0

        else:
            parsed = urlsplit(url if "://" in url else "https://" + url)

            if parsed.username or parsed.password:
                add_reason(
                    result, 45,
                    "Identifiants intégrés dans l'adresse (risque de tromperie)"
                )

            try:
                ipaddress.ip_address(domain)
                add_reason(result, 80, "Utilisation d'une adresse IP")
            except ValueError:
                pass

            if any(label.startswith("xn--") for label in domain.split(".")):
                add_reason(result, 65, "Domaine internationalisé en Punycode")

            if domain in SHORTENER_DOMAINS:
                add_reason(result, 35, "Service de raccourcissement d'URL")

            brand = looks_like_brand(domain)
            if brand:
                add_reason(
                    result, 50,
                    f"Domaine ressemblant au nom d'un service connu ({brand})"
                )

            # A domain such as discord.com.example.net is not discord.com.
            for brand in PROTECTED_BRANDS:
                if any(
                    label == brand
                    for label in domain.split(".")[:-1]
                ):
                    registered_part = domain.split(".")[-2] if len(domain.split(".")) >= 2 else ""
                    if registered_part != brand:
                        add_reason(
                            result, 35,
                            f"Nom de service ({brand}) placé dans un sous-domaine"
                        )
                    break

            parameters = parse_qs(parsed.query)
            for key, values in parameters.items():
                if key.lower() not in REDIRECT_PARAMETERS:
                    continue

                for value in values:
                    target = normalize_domain(value)
                    if target and target != domain:
                        add_reason(
                            result, 35,
                            "Paramètre de redirection vers un autre domaine"
                        )
                        break
                else:
                    continue
                break

            if parsed.scheme.lower() == "http":
                add_reason(result, 10, "Connexion sans HTTPS")

            if is_allowed_reference_domain(domain) and not result["reasons"]:
                result["reasons"].append(
                    "Domaine figurant dans la liste de référence"
                )

    result["score"] = min(result["score"], 100)
    if result["score"] >= 80:
        result["level"] = "Critique"
    elif result["score"] >= 50:
        result["level"] = "Élevé"
    elif result["score"] >= 20:
        result["level"] = "Modéré"
    else:
        result["level"] = "Faible"

    return result


# Compatibility with the previous anti-phishing module.
async def check_url(guild_id, url):
    result = await analyze_url(guild_id, url)
    suspicious = result["score"] >= ALERT_SCORE or result["blocked"]
    reason = ", ".join(result["reasons"])
    return suspicious, reason or None


# ==========================================================
# REPORT HELPERS
# ==========================================================

def format_result(result):
    if result["blocked"]:
        icon = "🚫"
    elif result["score"] >= AUTO_DELETE_SCORE:
        icon = "🚨"
    elif result["score"] >= ALERT_SCORE:
        icon = "⚠️"
    elif result["score"] >= 20:
        icon = "🟡"
    else:
        icon = "✅"

    reasons = ", ".join(result["reasons"]) or "Aucun indicateur détecté"

    return (
        f"{icon} `{result['domain']}`\n"
        f"Score : **{result['score']}/100** — {result['level']}\n"
        f"Raisons : {reasons}"
    )


async def send_member_warning(member, domain, score):
    try:
        await member.send(
            "🛡️ **DEV & DEFEND SECURITY — LIEN BLOQUÉ**\n\n"
            f"Un message contenant le domaine `{domain}` a été supprimé "
            f"sur le serveur où tu l'as publié.\n"
            f"Score de risque détecté : **{score}/100**.\n\n"
            "Si tu penses qu'il s'agit d'une erreur, contacte un modérateur. "
            "Les liens inconnus ne sont pas automatiquement considérés "
            "comme dangereux : le système utilise des indicateurs heuristiques."
        )
    except (discord.Forbidden, discord.HTTPException):
        pass


# ==========================================================
# COMMAND REGISTRATION
# ==========================================================

def setup_antiphishing(bot, security_log):

    # --------------------------
    # BLACKLIST COMMANDS
    # --------------------------

    blacklist = app_commands.Group(
        name="blacklist",
        description="Gestion des domaines bloqués.",
    )

    @blacklist.command(name="add", description="Ajoute un domaine à la blacklist.")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def blacklist_add(interaction: discord.Interaction, domaine: str):
        domain = normalize_domain(domaine)
        if not domain:
            await interaction.response.send_message(
                "❌ Domaine invalide.", ephemeral=True
            )
            return

        await init_database()
        async with aiosqlite.connect(DB_PATH) as db:
            try:
                await db.execute(
                    "INSERT INTO blacklist (guild_id, domain, added_by) VALUES (?, ?, ?)",
                    (interaction.guild_id, domain, interaction.user.id),
                )
                await db.commit()
            except aiosqlite.IntegrityError:
                await interaction.response.send_message(
                    "ℹ️ Ce domaine est déjà bloqué.", ephemeral=True
                )
                return

        await interaction.response.send_message(
            f"🚫 `{domain}` ajouté à la blacklist.", ephemeral=True
        )
        await security_log(
            interaction.guild, f"🚫 Domaine ajouté à la blacklist : `{domain}`."
        )

    @blacklist.command(name="remove", description="Retire un domaine de la blacklist.")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def blacklist_remove(interaction: discord.Interaction, domaine: str):
        domain = normalize_domain(domaine)
        if not domain:
            await interaction.response.send_message(
                "❌ Domaine invalide.", ephemeral=True
            )
            return

        await init_database()
        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute(
                "DELETE FROM blacklist WHERE guild_id = ? AND domain = ?",
                (interaction.guild_id, domain),
            )
            await db.commit()
            removed = cursor.rowcount > 0

        message = (
            f"✅ `{domain}` retiré de la blacklist."
            if removed else f"ℹ️ `{domain}` n'était pas dans la blacklist."
        )
        await interaction.response.send_message(message, ephemeral=True)

        if removed:
            await security_log(
                interaction.guild, f"✅ Domaine retiré de la blacklist : `{domain}`."
            )

    @blacklist.command(name="list", description="Affiche les domaines bloqués.")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def blacklist_list(interaction: discord.Interaction):
        await init_database()
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                "SELECT domain FROM blacklist WHERE guild_id = ? ORDER BY domain",
                (interaction.guild_id,),
            ) as cursor:
                rows = await cursor.fetchall()

        domains = [row[0] for row in rows]
        message = (
            "📭 Aucun domaine dans ta blacklist."
            if not domains
            else "🚫 **Domaines bloqués :**\n" +
                 "\n".join(f"• `{domain}`" for domain in domains)
        )
        await interaction.response.send_message(
            message[:MAX_MESSAGE_LENGTH], ephemeral=True
        )

    bot.tree.add_command(blacklist)

    # --------------------------
    # ALLOWLIST COMMANDS
    # --------------------------

    allowlist = app_commands.Group(
        name="allowlist",
        description="Gestion des domaines de confiance du serveur.",
    )

    @allowlist.command(
        name="add",
        description="Ajoute un domaine à la liste blanche."
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def allowlist_add(
        interaction: discord.Interaction,
        domaine: str
    ):
        domain = normalize_domain(domaine)

        if not domain:
            await interaction.response.send_message(
                "❌ Domaine invalide.",
                ephemeral=True
            )
            return

        await init_database()

        async with aiosqlite.connect(DB_PATH) as db:
            try:
                await db.execute(
                    "INSERT INTO allowlist (guild_id, domain, added_by) VALUES (?, ?, ?)",
                    (interaction.guild_id, domain, interaction.user.id)
                )
                await db.commit()

            except aiosqlite.IntegrityError:
                await interaction.response.send_message(
                    "ℹ️ Ce domaine est déjà dans la liste blanche.",
                    ephemeral=True
                )
                return

        await interaction.response.send_message(
            f"✅ `{domain}` ajouté à la liste blanche.",
            ephemeral=True
        )

        await security_log(
            interaction.guild,
            f"✅ Domaine ajouté à la liste blanche : `{domain}`."
        )

    @allowlist.command(name="remove", description="Retire un domaine de la liste blanche.")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def allowlist_remove(interaction: discord.Interaction, domaine: str):
        domain = normalize_domain(domaine)
        if not domain:
            await interaction.response.send_message(
                "❌ Domaine invalide.", ephemeral=True
            )
            return

        await init_database()
        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute(
                "DELETE FROM allowlist WHERE guild_id = ? AND domain = ?",
                (interaction.guild_id, domain),
            )
            await db.commit()
            removed = cursor.rowcount > 0

        await interaction.response.send_message(
            (
                f"✅ `{domain}` retiré de la liste blanche."
                if removed else f"ℹ️ `{domain}` n'était pas dans la liste blanche."
            ),
            ephemeral=True,
        )

    @allowlist.command(name="list", description="Affiche les domaines de confiance.")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def allowlist_list(interaction: discord.Interaction):
        await init_database()
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                "SELECT domain FROM allowlist WHERE guild_id = ? ORDER BY domain",
                (interaction.guild_id,),
            ) as cursor:
                rows = await cursor.fetchall()

        domains = [row[0] for row in rows]
        message = (
            "📭 Aucun domaine dans la liste blanche."
            if not domains
            else "✅ **Domaines de confiance :**\n" +
                 "\n".join(f"• `{domain}`" for domain in domains)
        )
        await interaction.response.send_message(
            message[:MAX_MESSAGE_LENGTH], ephemeral=True
        )

    bot.tree.add_command(allowlist)

    # --------------------------
    # SECURITY COMMANDS
    # --------------------------

    security_group = app_commands.Group(
        name="security",
        description="Outils de sécurité du serveur.",
    )

    @security_group.command(
        name="scan",
        description="Analyse un message par ID ou une URL directement.",
    )
    @app_commands.checks.has_permissions(manage_messages=True)
    async def security_scan(
        interaction: discord.Interaction,
        message_id: str = None,
        url: str = None,
    ):
        if interaction.guild is None:
            await interaction.response.send_message(
                "❌ Utilise cette commande dans un serveur.", ephemeral=True
            )
            return

        if bool(message_id) == bool(url):
            await interaction.response.send_message(
                "❌ Fournis soit `message_id`, soit `url` (un seul des deux).",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        urls = []
        scanned_message_id = 0
        author_text = "Analyse directe"

        if message_id:
            if not message_id.isdigit():
                await interaction.followup.send(
                    "❌ Identifiant invalide.", ephemeral=True
                )
                return

            if not hasattr(interaction.channel, "fetch_message"):
                await interaction.followup.send(
                    "❌ Salon incompatible.", ephemeral=True
                )
                return
            try:
                message = await interaction.channel.fetch_message(int(message_id))
            except discord.NotFound:
                await interaction.followup.send(
                    "❌ Message introuvable.", ephemeral=True
                )
                return
            except discord.Forbidden:
                await interaction.followup.send(
                    "❌ Le bot n'a pas accès à ce message.", ephemeral=True
                )
                return
            except discord.HTTPException:
                await interaction.followup.send(
                    "❌ Impossible de récupérer le message.", ephemeral=True
                )
                return

            urls = extract_message_urls(message)
            scanned_message_id = message.id
            author_text = str(message.author)
        else:
            urls = extract_urls(url)
            if not urls and normalize_domain(url):
                urls = [url]

        if not urls:
            await interaction.followup.send(
                "ℹ️ Aucun lien exploitable trouvé.", ephemeral=True
            )
            return

        results = []
        suspicious_count = 0
        maximum_score = 0

        for item in urls[:MAX_URLS_PER_MESSAGE]:
            result = await analyze_url(interaction.guild.id, item)
            maximum_score = max(maximum_score, result["score"])

            if result["score"] >= ALERT_SCORE or result["blocked"]:
                suspicious_count += 1

            results.append(format_result(result))

            await save_scan(
                interaction.guild.id,
                scanned_message_id,
                interaction.user.id,
                result["domain"],
                result["score"],
                result["reasons"],
            )

        report = (
            "🔎 **DEV & DEFEND — RAPPORT DE SÉCURITÉ**\n\n"
            f"Source : {author_text}\n"
            f"Liens trouvés : {len(urls)}\n"
            f"Liens analysés : {min(len(urls), MAX_URLS_PER_MESSAGE)}\n"
            f"Indicateurs suspects : {suspicious_count}\n"
            f"Score maximal : **{maximum_score}/100**\n\n"
            "**ANALYSE :**\n" + "\n\n".join(results)
        )

        if len(urls) > MAX_URLS_PER_MESSAGE:
            report += (
                f"\n\n⚠️ Seuls les {MAX_URLS_PER_MESSAGE} premiers liens "
                "ont été analysés."
            )

        report += (
            "\n\nℹ️ Score heuristique : ce résultat ne garantit pas "
            "la sécurité ou la dangerosité d'un site."
        )

        await interaction.followup.send(
            report[:MAX_MESSAGE_LENGTH], ephemeral=True
        )

        if suspicious_count:
            await security_log(
                interaction.guild,
                "⚠️ **SCAN MANUEL SUSPECT**\n"
                f"Modérateur : {interaction.user.mention}\n"
                f"Message : `{scanned_message_id or 'URL directe'}`\n"
                f"Indicateurs suspects : {suspicious_count}\n"
                f"Score maximal : {maximum_score}/100",
            )

    @security_group.command(
        name="history",
        description="Consulte les derniers scans de sécurité.",
    )
    @app_commands.checks.has_permissions(manage_messages=True)
    async def security_history(
        interaction: discord.Interaction,        limite: app_commands.Range[int, 1, 10] = 5,
    ):
        if interaction.guild_id is None:
            await interaction.response.send_message(
                "Commande réservée aux serveurs.", ephemeral=True
            )
            return

        await init_database()
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute("""
                SELECT domain, score, reasons, scanned_at, message_id
                FROM scan_history
                WHERE guild_id = ?
                ORDER BY id DESC
                LIMIT ?
            """, (interaction.guild_id, limite)) as cursor:
                rows = await cursor.fetchall()

        if not rows:
            await interaction.response.send_message(
                "📭 Aucun scan enregistré.", ephemeral=True
            )
            return

        lines = ["📚 **HISTORIQUE DES SCANS**\n"]
        for domain, score, reasons, scanned_at, msg_id in rows:
            icon = "🚨" if score >= 80 else "⚠️" if score >= 50 else "🟡" if score >= 20 else "✅"
            lines.append(
                f"{icon} `{domain}` — **{score}/100**\n"
                f"Message : `{msg_id or 'URL directe'}`\n"
                f"Raisons : {reasons or 'Aucune'}\n"
                f"Date : {scanned_at[:19].replace('T', ' ')} UTC"
            )

        await interaction.response.send_message(
            "\n\n".join(lines)[:MAX_MESSAGE_LENGTH],
            ephemeral=True,
        )

    bot.tree.add_command(security_group)

    # ======================================================
    # AUTOMATIC MESSAGE SCANNING
    # ======================================================

    @bot.listen("on_message")
    async def detect_phishing(message):
        if message.guild is None or message.author.bot:
            return

        urls = extract_message_urls(message)
        if not urls:
            return

        await init_database()

        highest_result = None
        results = []

        for item in urls[:MAX_URLS_PER_MESSAGE]:
            result = await analyze_url(message.guild.id, item)
            results.append(result)

            await save_scan(
                message.guild.id,
                message.id,
                0,
                result["domain"],
                result["score"],
                result["reasons"],
            )

            if (
                highest_result is None
                or result["score"] > highest_result["score"]
            ):
                highest_result = result

        if highest_result is None:
            return

        # Delete only explicitly blacklisted domains or high-risk scores.
        # A shortener by itself (35 points) is not enough to delete a message.
        should_delete = (
            highest_result["blocked"]
            or highest_result["score"] >= AUTO_DELETE_SCORE
        )

        if highest_result["score"] >= ALERT_SCORE or highest_result["blocked"]:
            alert = (
                "🚨 **ALERTE ANTI-PHISHING V2**\n"
                f"Membre : {message.author.mention} (`{message.author.id}`)\n"
                f"Salon : {message.channel.mention}\n"
                f"Domaine : `{highest_result['domain']}`\n"
                f"Score : **{highest_result['score']}/100**\n"
                f"Niveau : **{highest_result['level']}**\n"
                f"Raisons : {', '.join(highest_result['reasons']) or 'Aucune'}\n"
                f"Message supprimé : {'Oui' if should_delete else 'Non'}"
            )
            await security_log(message.guild, alert)

        if should_delete:
            try:
                await message.delete()
                await send_member_warning(
                    message.author,
                    highest_result["domain"],
                    highest_result["score"],
                )
            except discord.NotFound:
                pass
            except discord.Forbidden:
                print(
                    "[ANTIPHISHING V2] Permission manquante : "
                    "impossible de supprimer le message."
                )
            except discord.HTTPException as error:
                print(f"[ANTIPHISHING V2] Erreur Discord : {error}")

    print("[ANTIPHISHING V2] Module chargé avec succès.")

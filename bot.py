import discord
from discord.ext import commands
import os
import json
import re

# ====== CONFIG ======
TOKEN = os.getenv("DISCORD_BOT_TOKEN")  # taruh token di environment variable, JANGAN hardcode

WARNING_TITLE = "⚠️ DO NOT SEND MESSAGES HERE!"
WARNING_DESC = "this channel is a **trap** for hacked accounts!\nsending any message here will result in a **softban**."

STATE_FILE = "trap_state.json"  # nyimpen config tiap server: {guild_id: {trap_channel_id, count, pinned_message_id, log_channel_id, media_helper}}

# ====== MEDIA HELPER (auto-embed fixer) ======
MEDIA_PATTERNS = [
    # (regex domain asli, domain pengganti)
    (re.compile(r"(https?://)(www\.|vm\.|vt\.)?tiktok\.com", re.IGNORECASE), r"\1vxtiktok.com"),
    (re.compile(r"(https?://)(www\.)?instagram\.com", re.IGNORECASE), r"\1ddinstagram.com"),
    (re.compile(r"(https?://)(www\.)?(facebook\.com|fb\.watch)", re.IGNORECASE), r"\1facebookez.com"),
]

URL_REGEX = re.compile(r"https?://\S+")


def fix_media_links(content: str):
    """Cari link tiktok/ig/fb di content, return list link yang sudah di-convert (atau [] kalau gaada)."""
    fixed_links = []
    for url in URL_REGEX.findall(content):
        for pattern, replacement in MEDIA_PATTERNS:
            if pattern.search(url):
                fixed_links.append(pattern.sub(replacement, url))
                break
    return fixed_links


# ====== INTENTS ======
intents = discord.Intents.default()
intents.message_content = True
intents.members = True

bot = commands.Bot(command_prefix="!", intents=intents)


# ====== STATE HELPERS ======
def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r") as f:
            return json.load(f)
    return {}


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f)


state = load_state()  # key: str(guild_id) -> dict


def get_guild_config(guild_id: int):
    return state.get(str(guild_id))


def set_guild_config(guild_id: int, **kwargs):
    key = str(guild_id)
    if key not in state:
        state[key] = {
            "trap_channel_id": None,
            "count": 0,
            "pinned_message_id": None,
            "log_channel_id": None,
            "media_helper": False,  # default OFF, harus di-enable manual per server
        }
    state[key].update(kwargs)
    save_state(state)


def build_warning_embed(count: int):
    embed = discord.Embed(
        title=WARNING_TITLE,
        description=WARNING_DESC,
        color=discord.Color.orange(),
    )
    embed.add_field(name="", value=f"❌ accounts caught: **{count}**", inline=False)
    return embed


async def ensure_pinned_warning(channel: discord.TextChannel, guild_id: int):
    cfg = get_guild_config(guild_id)

    if cfg.get("pinned_message_id"):
        try:
            msg = await channel.fetch_message(cfg["pinned_message_id"])
            return msg
        except (discord.NotFound, discord.Forbidden):
            pass

    msg = await channel.send(embed=build_warning_embed(cfg["count"]))
    try:
        await msg.pin()
    except discord.Forbidden:
        print(f"[{guild_id}] Gagal pin pesan, cek permission bot (Manage Messages).")

    set_guild_config(guild_id, pinned_message_id=msg.id)
    return msg


async def update_pinned_warning(channel: discord.TextChannel, guild_id: int):
    cfg = get_guild_config(guild_id)
    msg = await ensure_pinned_warning(channel, guild_id)
    try:
        await msg.edit(embed=build_warning_embed(cfg["count"]))
    except discord.HTTPException:
        pass


@bot.event
async def on_ready():
    print(f"Bot aktif sebagai {bot.user}, terhubung ke {len(bot.guilds)} server")
    for guild in bot.guilds:
        cfg = get_guild_config(guild.id)
        if cfg and cfg.get("trap_channel_id"):
            channel = bot.get_channel(cfg["trap_channel_id"])
            if channel:
                await ensure_pinned_warning(channel, guild.id)


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        return

    cfg = get_guild_config(message.guild.id)

    if cfg and cfg.get("trap_channel_id") == message.channel.id:
        member = message.author

        if message.id == cfg.get("pinned_message_id"):
            return

        try:
            await message.delete()
        except discord.Forbidden:
            print(f"[{message.guild.id}] Gagal hapus pesan, cek permission bot (Manage Messages).")
        except discord.NotFound:
            pass

        try:
            await message.guild.ban(member, reason="Mengirim pesan di trap channel (indikasi bot/hack)", delete_message_seconds=86400)
            await message.guild.unban(member, reason="Softban - unban otomatis setelah ban")
            print(f"[{message.guild.id}] Softban diterapkan ke {member} ({member.id})")
        except discord.Forbidden:
            print(f"[{message.guild.id}] Gagal softban, cek permission bot (Ban Members) & role hierarchy.")

        set_guild_config(message.guild.id, count=cfg["count"] + 1)
        await update_pinned_warning(message.channel, message.guild.id)

        log_channel_id = cfg.get("log_channel_id")
        if log_channel_id:
            log_channel = bot.get_channel(log_channel_id)
            if log_channel:
                embed = discord.Embed(
                    title="🚨 Trap Channel Triggered",
                    description=f"**User:** {member.mention} (`{member.id}`)\n**Aksi:** Softban",
                    color=discord.Color.red(),
                )
                await log_channel.send(embed=embed)

        return

    # ====== MEDIA HELPER ======
    if cfg and cfg.get("media_helper"):
        fixed_links = fix_media_links(message.content)
        if fixed_links:
            reply_text = "\n".join(fixed_links)
            try:
                await message.channel.send(
                    f"🔗 Fixed embed dari **{message.author.display_name}**:\n{reply_text}"
                )
                await message.edit(suppress=True)  # matiin embed asli yang jelek dari pesan awal
            except discord.HTTPException:
                pass

    await bot.process_commands(message)


@bot.command()
@commands.has_permissions(administrator=True)
async def settrap(ctx, channel: discord.TextChannel = None):
    """Set channel ini (atau channel yang di-mention) sebagai trap channel untuk server ini."""
    target = channel or ctx.channel
    set_guild_config(ctx.guild.id, trap_channel_id=target.id)
    await ctx.send(f"✅ Trap channel di-set ke {target.mention} untuk server ini.")
    await ensure_pinned_warning(target, ctx.guild.id)


@bot.command()
@commands.has_permissions(administrator=True)
async def setlogchannel(ctx, channel: discord.TextChannel = None):
    """Set channel log untuk notifikasi tiap ada yang kena trap."""
    target = channel or ctx.channel
    set_guild_config(ctx.guild.id, log_channel_id=target.id)
    await ctx.send(f"✅ Log channel di-set ke {target.mention} untuk server ini.")


@bot.command()
async def trapstatus(ctx):
    """Cek status konfigurasi trap untuk server ini."""
    cfg = get_guild_config(ctx.guild.id)
    if not cfg or not cfg.get("trap_channel_id"):
        await ctx.send("Trap channel belum di-set di server ini. Pakai `!settrap #channel` dulu.")
        return
    channel = bot.get_channel(cfg["trap_channel_id"])
    log_channel = bot.get_channel(cfg["log_channel_id"]) if cfg.get("log_channel_id") else None
    await ctx.send(
        f"**Trap channel:** {channel.mention if channel else 'tidak ditemukan'}\n"
        f"**Accounts caught:** {cfg['count']}\n"
        f"**Log channel:** {log_channel.mention if log_channel else 'tidak di-set'}"
    )


@bot.command()
async def camp(ctx, *, channel_name: str = None):
    """Bot join & nongkrong terus di voice channel kamu (atau channel yang disebut namanya)."""
    target_vc = None

    if channel_name:
        target_vc = discord.utils.find(
            lambda c: isinstance(c, discord.VoiceChannel) and c.name.lower() == channel_name.lower(),
            ctx.guild.channels,
        )
        if not target_vc:
            await ctx.send(f"❌ Voice channel bernama `{channel_name}` gak ketemu.")
            return
    elif ctx.author.voice and ctx.author.voice.channel:
        target_vc = ctx.author.voice.channel
    else:
        await ctx.send("❌ Kamu harus join voice channel dulu, atau sebutin nama channel-nya: `!camp nama-channel`")
        return

    voice_client = ctx.guild.voice_client
    try:
        if voice_client and voice_client.is_connected():
            await voice_client.move_to(target_vc)
        else:
            await target_vc.connect()
    except Exception as e:
        await ctx.send(f"❌ Gagal join voice channel: `{e}`")
        return

    await ctx.send(f"✅ Nongkrong di **{target_vc.name}**.")


@bot.command()
async def uncamp(ctx):
    """Bot keluar dari voice channel."""
    voice_client = ctx.guild.voice_client
    if voice_client and voice_client.is_connected():
        await voice_client.disconnect()
        await ctx.send("👋 Keluar dari voice channel.")
    else:
        await ctx.send("Bot lagi gak di voice channel manapun.")


@bot.command()
@commands.has_permissions(administrator=True)
async def mediahelper(ctx, mode: str = None):
    """Aktifin/matiin auto-embed fixer untuk TikTok/Instagram/Facebook. Contoh: !mediahelper on"""
    if mode not in ("on", "off"):
        await ctx.send("Pakai: `!mediahelper on` atau `!mediahelper off`")
        return
    set_guild_config(ctx.guild.id, media_helper=(mode == "on"))
    status = "diaktifkan ✅" if mode == "on" else "dimatikan ❌"
    await ctx.send(f"Media helper (auto-embed TikTok/IG/FB) {status} untuk server ini.")


@bot.command()
async def ping(ctx):
    await ctx.send("pong")


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("DISCORD_BOT_TOKEN belum di-set di environment variable!")
    bot.run(TOKEN)
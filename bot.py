import discord
from discord.ext import commands, tasks
import os
import json
import re
import uuid
import asyncio
import io
import unicodedata
import hashlib
import random
import datetime
import time
import yt_dlp
import aiohttp
from PIL import Image, ImageDraw, ImageFont, ImageFilter, ImageOps

# ====== CONFIG ======
TOKEN = os.getenv("DISCORD_BOT_TOKEN")  # taruh token di environment variable, JANGAN hardcode

WARNING_TITLE = "⚠️ DO NOT SEND MESSAGES HERE!"
WARNING_DESC = "this channel is a **trap** for hacked accounts!\nsending any message here will result in a **softban**."

DATA_DIR = os.getenv("DATA_DIR", ".")  # folder buat data persistent, di-set via volume mount path
os.makedirs(DATA_DIR, exist_ok=True)
STATE_FILE = os.path.join(DATA_DIR, "trap_state.json")  # nyimpen config tiap server: {guild_id: {trap_channel_id, count, pinned_message_id, log_channel_id, media_helper}}

# ====== MEDIA HELPER (download & re-upload video) ======
MEDIA_URL_REGEX = re.compile(
    r"https?://(?:www\.|vm\.|vt\.)?(?:tiktok\.com|instagram\.com|facebook\.com|fb\.watch)\S+",
    re.IGNORECASE,
)

DOWNLOAD_DIR = "downloads"
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

# limit upload Discord ikut boost tier server (berlaku sama buat bot maupun member biasa)
UPLOAD_LIMITS_BY_TIER = {
    0: 25 * 1024 * 1024,
    1: 25 * 1024 * 1024,
    2: 50 * 1024 * 1024,
    3: 100 * 1024 * 1024,
}
SAFETY_MARGIN = 512 * 1024  # dikurangin dikit dari limit asli biar ada ruang buat overhead


def get_max_upload_bytes(guild: discord.Guild) -> int:
    tier = getattr(guild, "premium_tier", 0) or 0
    limit = UPLOAD_LIMITS_BY_TIER.get(tier, UPLOAD_LIMITS_BY_TIER[0])
    return limit - SAFETY_MARGIN


def find_media_urls(content: str):
    return MEDIA_URL_REGEX.findall(content)


# ====== ANTI-PHISHING ======
GENERIC_URL_REGEX = re.compile(r"https?://\S+", re.IGNORECASE)

# domain yang udah diketahui/dilaporkan sebagai phishing (bisa terus ditambah)
KNOWN_PHISHING_DOMAINS = {
    "discocl.com", "discordapp.gift", "discord-nitro.info", "dlscord.com",
    "discordgift.site", "discordnitro.gift", "discrod-nitro.com",
    "steamcommunlty.com", "steamcommnuity.com", "steampoweredd.com",
    "steamwallet-gift.com", "roblox-gift.com", "robux-free.com",
    "dlscordapp.com", "discord-airdrop.com", "discord-gg.net",
    "steamcomrnunity.com", "stearncommunity.com",
}

# domain resmi yang harus di-whitelist (biar link Discord invite/Steam asli gak ke-flag)
OFFICIAL_DOMAINS = {
    "discord.com", "discordapp.com", "discord.gg", "discord.media",
    "discordstatus.com", "steamcommunity.com", "steampowered.com",
    "roblox.com", "rbxcdn.com", "robloxlabs.com",
}

# kata kunci brand yang sering ditiru typosquatting
BRAND_KEYWORDS = ["discord", "steamcommunity", "steampowered", "roblox", "nitro"]


def _extract_domain(url: str) -> str:
    match = re.match(r"https?://([^/\s]+)", url, re.IGNORECASE)
    if not match:
        return ""
    return match.group(1).lower().lstrip("www.")


def _is_official_domain(domain: str) -> bool:
    return any(domain == d or domain.endswith("." + d) for d in OFFICIAL_DOMAINS)


def find_phishing_urls(content: str):
    """Scan pesan, return list (url, domain) yang kedeteksi phishing."""
    results = []
    for url in GENERIC_URL_REGEX.findall(content):
        domain = _extract_domain(url)
        if not domain:
            continue

        if _is_official_domain(domain):
            continue

        # cek 1: domain persis ada di daftar known phishing
        if domain in KNOWN_PHISHING_DOMAINS or any(domain.endswith("." + d) for d in KNOWN_PHISHING_DOMAINS):
            results.append((url, domain))
            continue

        # cek 2: domain nyerempet nama brand tapi bukan domain resmi -> typosquat mencurigakan
        if any(brand in domain for brand in BRAND_KEYWORDS):
            results.append((url, domain))

    return results


def download_video(url: str, max_bytes: int) -> str:
    """Download video pakai yt-dlp, return path file. Dijalanin di thread terpisah biar gak nge-block bot."""
    filename = os.path.join(DOWNLOAD_DIR, f"{uuid.uuid4().hex}.mp4")
    ydl_opts = {
        "outtmpl": filename,
        "format": "mp4/best",
        "quiet": True,
        "no_warnings": True,
        "max_filesize": max_bytes,
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        ydl.download([url])
    return filename


# ====== QUOTE MAKER ======
QUOTE_SIZE = (1200, 630)
FONTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")
FONT_REGULAR = os.path.join(FONTS_DIR, "DejaVuSans.ttf")
FONT_BOLD = os.path.join(FONTS_DIR, "DejaVuSans-Bold.ttf")
FONT_ITALIC = os.path.join(FONTS_DIR, "DejaVuSans-Oblique.ttf")


def _load_font(size: int, italic: bool = False):
    path = FONT_ITALIC if italic else FONT_REGULAR
    if os.path.exists(path):
        return ImageFont.truetype(path, size)
    if os.path.exists(FONT_BOLD):
        return ImageFont.truetype(FONT_BOLD, size)
    return ImageFont.load_default()


EMOJI_PATTERN = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0001F1E6-\U0001F1FF"
    "\U00002700-\U000027BF"
    "\U0001F900-\U0001F9FF"
    "\U00002190-\U000021FF"
    "\U00002B00-\U00002BFF"
    "]+",
    flags=re.UNICODE,
)


def strip_emoji(text: str) -> str:
    return EMOJI_PATTERN.sub("", text).strip()


def normalize_font_safe(text: str) -> str:
    """Convert karakter unicode stylized (math alphanumeric symbols dkk) balik ke huruf normal,
    biar gak muncul kotak putih pas dirender pakai font yang gak support glyph itu."""
    if not text:
        return text
    normalized = unicodedata.normalize("NFKD", text)
    ascii_version = normalized.encode("ascii", "ignore").decode("ascii").strip()
    # kalau abis di-strip malah kosong (misal nama isinya emoji/simbol doang), balikin teks asli
    return ascii_version if ascii_version else text


def _wrap_text(draw, text, font, max_width):
    words = text.split()
    lines = []
    current = ""
    for word in words:
        trial = f"{current} {word}".strip()
        if draw.textlength(trial, font=font) <= max_width:
            current = trial
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def build_quote_image(avatar_bytes: bytes, quote_text: str, author_name: str, username: str = None) -> io.BytesIO:
    """Bikin gambar quote: foto profil tajam di kiri, sisanya hitam solid, teks di-center di area kanan."""
    W, H = QUOTE_SIZE
    photo_width = int(W * 0.42)  # lebar area foto di kiri (sebelum fade)
    feather = 180  # lebar zona transisi foto -> hitam
    quote_text = strip_emoji(quote_text) or "..."
    quote_text = normalize_font_safe(quote_text)
    author_name = normalize_font_safe(author_name)
    username = normalize_font_safe(username) if username else username

    # siapin foto profil, crop biar penuh dari kiri, extend dikit ke kanan biar ke-cover pas fade
    photo_extended_width = min(W, photo_width + feather)
    avatar = Image.open(io.BytesIO(avatar_bytes)).convert("RGB")
    avatar = ImageOps.fit(avatar, (photo_extended_width, H), method=Image.LANCZOS)

    # layer foto full-canvas (sisanya hitam), dan canvas hitam polos
    photo_layer = Image.new("RGB", (W, H), (0, 0, 0))
    photo_layer.paste(avatar, (0, 0))
    black_layer = Image.new("RGB", (W, H), (0, 0, 0))

    # mask: solid putih (tampilin foto) sampai photo_width, fade halus ke hitam sepanjang `feather`
    mask = Image.new("L", (W, H), 0)
    mask_draw = ImageDraw.Draw(mask)
    fade_start = photo_width - feather // 2
    fade_end = photo_width + feather // 2
    for x in range(W):
        if x < fade_start:
            alpha = 255
        elif x > fade_end:
            alpha = 0
        else:
            progress = (x - fade_start) / (fade_end - fade_start)
            # smoothstep biar transisinya halus, gak linear kaku
            smooth = progress * progress * (3 - 2 * progress)
            alpha = int(255 * (1 - smooth))
        mask_draw.line([(x, 0), (x, H)], fill=alpha)

    bg = Image.composite(photo_layer, black_layer, mask)
    draw = ImageDraw.Draw(bg)

    # area teks: dari tepi foto sampai tepi kanan
    text_area_x0 = photo_width + 40
    text_area_x1 = W - 60
    max_text_width = text_area_x1 - text_area_x0

    # font besar buat quote pendek, mengecil bertahap kalau kepanjangan
    if len(quote_text) <= 20:
        font_size = 88
    elif len(quote_text) <= 40:
        font_size = 68
    elif len(quote_text) <= 70:
        font_size = 54
    elif len(quote_text) <= 110:
        font_size = 42
    else:
        font_size = 34

    quote_font = _load_font(font_size, italic=True)
    lines = _wrap_text(draw, quote_text, quote_font, max_text_width)
    while len(lines) > 6 and font_size > 22:
        font_size -= 4
        quote_font = _load_font(font_size, italic=True)
        lines = _wrap_text(draw, quote_text, quote_font, max_text_width)

    line_height = int(font_size * 1.25)
    name_font_size = max(24, int(font_size * 0.42))
    username_font_size = max(16, int(font_size * 0.28))
    name_font = _load_font(name_font_size, italic=True)
    username_font = _load_font(username_font_size)

    block_height = (
        line_height * len(lines)
        + 18  # jarak quote -> nama
        + name_font_size
        + (10 + username_font_size if username else 0)
    )
    start_y = (H - block_height) // 2

    # gambar tiap baris quote, di-center horizontal di area teks
    y = start_y
    for line in lines:
        line_width = draw.textlength(line, font=quote_font)
        x = text_area_x0 + (max_text_width - line_width) // 2
        draw.text((x, y), line, font=quote_font, fill="white")
        y += line_height

    y += 18
    name_text = f"- {author_name}"
    name_width = draw.textlength(name_text, font=name_font)
    x = text_area_x0 + (max_text_width - name_width) // 2
    draw.text((x, y), name_text, font=name_font, fill="white")
    y += name_font_size + 10

    if username:
        uname_text = f"@{username}"
        uname_width = draw.textlength(uname_text, font=username_font)
        x = text_area_x0 + (max_text_width - uname_width) // 2
        draw.text((x, y), uname_text, font=username_font, fill=(150, 150, 150))

    buf = io.BytesIO()
    bg.save(buf, format="PNG")
    buf.seek(0)
    return buf


async def fetch_avatar_bytes(user: discord.abc.User) -> bytes:
    avatar_url = user.display_avatar.replace(size=512, format="png").url
    async with aiohttp.ClientSession() as session:
        async with session.get(avatar_url) as resp:
            return await resp.read()


# ====== SHIP ======
SHIP_CAPTIONS = [
    (20, "Yah, mending temenan aja deh 💀"),
    (40, "Hmm, agak maksa sih tapi boleh dicoba"),
    (60, "Lumayan nih, ada potensi!"),
    (80, "Cocok banget, tinggal nembak aja!"),
    (101, "MATCH SEMPURNA! Nikahin aja sekalian 💍"),
]


def compute_ship_percentage(id1: int, id2: int, salt: str = "") -> int:
    """Persentase konsisten buat pasangan yang sama, biar gak random tiap dipanggil ulang.
    `salt` beda -> hasil semua pasangan berubah (dipake buat fitur reset)."""
    combined = "-".join(sorted([str(id1), str(id2)])) + f"::{salt}"
    digest = hashlib.md5(combined.encode()).hexdigest()
    return int(digest, 16) % 101


def get_ship_caption(pct: int) -> str:
    for threshold, caption in SHIP_CAPTIONS:
        if pct <= threshold:
            return caption
    return SHIP_CAPTIONS[-1][1]


def _make_circle_avatar(avatar_bytes: bytes, size: int) -> Image.Image:
    avatar = Image.open(io.BytesIO(avatar_bytes)).convert("RGB")
    avatar = ImageOps.fit(avatar, (size, size), method=Image.LANCZOS)
    mask = Image.new("L", (size, size), 0)
    mask_draw = ImageDraw.Draw(mask)
    mask_draw.ellipse((0, 0, size, size), fill=255)
    result = Image.new("RGBA", (size, size))
    result.paste(avatar, (0, 0), mask=mask)
    return result


def _draw_heart(draw: ImageDraw.ImageDraw, center_x: int, center_y: int, size: int, color):
    r = size // 4
    draw.ellipse((center_x - r * 2, center_y - r, center_x, center_y + r), fill=color)
    draw.ellipse((center_x, center_y - r, center_x + r * 2, center_y + r), fill=color)
    draw.polygon(
        [
            (center_x - r * 2, center_y),
            (center_x + r * 2, center_y),
            (center_x, center_y + r * 3),
        ],
        fill=color,
    )


def build_ship_image(avatar1_bytes: bytes, avatar2_bytes: bytes, pct: int) -> io.BytesIO:
    W, H = 900, 420
    bg = Image.new("RGB", (W, H), (18, 18, 24))
    draw = ImageDraw.Draw(bg)

    avatar_size = 220
    circle1 = _make_circle_avatar(avatar1_bytes, avatar_size)
    circle2 = _make_circle_avatar(avatar2_bytes, avatar_size)
    avatar_y = 60
    bg.paste(circle1, (60, avatar_y), circle1)
    bg.paste(circle2, (W - avatar_size - 60, avatar_y), circle2)

    # heart di tengah, warnanya makin merah tua kalau persentase makin tinggi
    heart_color = (255, max(40, 180 - pct), max(60, 180 - pct))
    _draw_heart(draw, W // 2, avatar_y + avatar_size // 2 - 10, 70, heart_color)

    pct_font = _load_font(40, italic=False)
    pct_text = f"{pct}%"
    pct_w = draw.textlength(pct_text, font=pct_font)
    draw.text((W // 2 - pct_w // 2, avatar_y + avatar_size // 2 - 18), pct_text, font=pct_font, fill="white")

    # progress bar
    bar_x0, bar_x1 = 80, W - 80
    bar_y = avatar_y + avatar_size + 50
    bar_h = 26
    draw.rounded_rectangle((bar_x0, bar_y, bar_x1, bar_y + bar_h), radius=bar_h // 2, fill=(40, 40, 48))
    fill_width = int((bar_x1 - bar_x0) * (pct / 100))
    if fill_width > 0:
        draw.rounded_rectangle((bar_x0, bar_y, bar_x0 + fill_width, bar_y + bar_h), radius=bar_h // 2, fill=heart_color)

    # caption
    caption = get_ship_caption(pct)
    caption_font = _load_font(28, italic=True)
    caption_w = draw.textlength(caption, font=caption_font)
    draw.text((W // 2 - caption_w // 2, bar_y + bar_h + 30), caption, font=caption_font, fill=(210, 210, 216))

    buf = io.BytesIO()
    bg.save(buf, format="PNG")
    buf.seek(0)
    return buf


# ====== RATE ======
RATE_TIERS = [
    (10, "Astaghfirullah... {emoji}"),
    (30, "Yah lumayan lah, masih ada harapan {emoji}"),
    (50, "Standar-standar aja sih {emoji}"),
    (70, "Wih lumayan tinggi nih! {emoji}"),
    (90, "GILA TINGGI BANGET {emoji}"),
    (101, "PERFECT SCORE! Gak masuk akal ini {emoji}"),
]
RATE_EMOJIS = ["💀", "😭", "😐", "👀", "🔥", "👑"]


def compute_rate_score(user_id: int, category: str) -> int:
    combined = f"{user_id}::{category.lower().strip()}"
    digest = hashlib.md5(combined.encode()).hexdigest()
    return int(digest, 16) % 101


def get_rate_comment(score: int) -> str:
    for i, (threshold, template) in enumerate(RATE_TIERS):
        if score <= threshold:
            return template.format(emoji=RATE_EMOJIS[i])
    return RATE_TIERS[-1][1].format(emoji=RATE_EMOJIS[-1])


# ====== NASIB (ramalan harian ngaco) ======
NASIB_LIST = [
    "Hari ini rezekimu lancar, asal jangan rebahan mulu.",
    "Hati-hati, ada drama kecil menghampiri hari ini. Diem aja, jangan ikutan.",
    "Kamu bakal dapet chat penting. Atau cuma promo online shop, siapa tau.",
    "Keuanganmu hari ini stabil... di angka nol.",
    "Ada yang mikirin kamu hari ini. Kemungkinan besar debt collector.",
    "Energi kamu lagi tinggi banget, cocok buat produktif atau war diskon.",
    "Jangan buka aib orang hari ini, karma cepat banget muternya.",
    "Cocok buat mager, alam semesta juga lagi males gerak.",
    "Ada kejutan kecil nunggu, mungkin cuma paket yang lama nyampe.",
    "Waspada typo pas chat gebetan hari ini.",
    "Rejeki nomplok kemungkinan kecil, tapi tetep semangat ya.",
    "Hari yang cocok buat mulai hal baru, atau tidur lagi abis baca ini.",
    "Ada yang gosipin kamu dikit, santai aja gak penting-penting amat.",
    "Kans ketemu jodoh hari ini: 2%. Tapi kans ketemu kucing lucu: 98%.",
    "Ide bagus muncul di kepala kamu hari ini, jangan lupa dicatet.",
]


def get_daily_fortune(user_id: int) -> str:
    today = datetime.date.today().isoformat()
    combined = f"{user_id}::{today}"
    digest = hashlib.md5(combined.encode()).hexdigest()
    index = int(digest, 16) % len(NASIB_LIST)
    return NASIB_LIST[index]


# ====== JODOH (random dari member server, ganti tiap hari) ======
def pick_daily_jodoh(user_id: int, guild_id: int, candidate_ids: list):
    """Pilih 1 kandidat, konsisten per hari per user per server."""
    if not candidate_ids:
        return None
    today = datetime.date.today().isoformat()
    combined = f"{user_id}::{guild_id}::{today}"
    digest = hashlib.md5(combined.encode()).hexdigest()
    index = int(digest, 16) % len(candidate_ids)
    return candidate_ids[index]


JODOH_COMMENTS = [
    "Cieee kalian cocok banget hari ini!",
    "Hmm lumayan nih, coba deket-deketin.",
    "Random doang sih, jangan baper.",
    "Semesta udah ngatur, tinggal eksekusi.",
    "Modal nekat aja dulu, gaskeun.",
]


# ====== IQ / KENTANG ======
IQ_TIERS = [
    (40, "Butuh healing serius ini {emoji}"),
    (70, "Standar kentang goreng {emoji}"),
    (100, "Normal-normal aja {emoji}"),
    (130, "Wih pinter juga ternyata {emoji}"),
    (160, "GENIUS LEVEL, jangan disia-siain {emoji}"),
    (200, "EINSTEIN KEDUA MUNCUL {emoji}"),
]
IQ_EMOJIS = ["🥔", "😐", "🙂", "🤓", "🧠", "👑"]


def compute_iq_score(user_id: int) -> int:
    digest = hashlib.md5(f"{user_id}::iq".encode()).hexdigest()
    return int(digest, 16) % 201  # 0-200


def get_iq_comment(score: int) -> str:
    for i, (threshold, template) in enumerate(IQ_TIERS):
        if score <= threshold:
            return template.format(emoji=IQ_EMOJIS[i])
    return IQ_TIERS[-1][1].format(emoji=IQ_EMOJIS[-1])


# ====== WANTED POSTER ======
def build_wanted_poster(avatar_bytes: bytes, name: str) -> io.BytesIO:
    W, H = 700, 900
    sepia_bg = (222, 197, 145)
    border_color = (60, 40, 20)

    bg = Image.new("RGB", (W, H), sepia_bg)
    draw = ImageDraw.Draw(bg)

    # border tebal ala poster koboi jadul
    border = 20
    draw.rectangle((border, border, W - border, H - border), outline=border_color, width=6)

    title_font = _load_font(90, italic=False)
    title_text = "WANTED"
    title_w = draw.textlength(title_text, font=title_font)
    draw.text(((W - title_w) // 2, 50), title_text, font=title_font, fill=border_color)

    sub_font = _load_font(28, italic=True)
    sub_text = "DEAD OR ALIVE"
    sub_w = draw.textlength(sub_text, font=sub_font)
    draw.text(((W - sub_w) // 2, 155), sub_text, font=sub_font, fill=border_color)

    # avatar diconvert sepia/grayscale biar berasa foto jadul
    avatar_size = 460
    avatar = Image.open(io.BytesIO(avatar_bytes)).convert("L")
    avatar = ImageOps.fit(avatar, (avatar_size, avatar_size), method=Image.LANCZOS)
    avatar_sepia = ImageOps.colorize(avatar, black=(40, 25, 10), white=(230, 205, 160))
    avatar_x = (W - avatar_size) // 2
    avatar_y = 210
    bg.paste(avatar_sepia, (avatar_x, avatar_y))
    draw.rectangle(
        (avatar_x - 4, avatar_y - 4, avatar_x + avatar_size + 4, avatar_y + avatar_size + 4),
        outline=border_color, width=4,
    )

    name_font = _load_font(46, italic=False)
    name_w = draw.textlength(name.upper(), font=name_font)
    name_y = avatar_y + avatar_size + 30
    draw.text(((W - name_w) // 2, name_y), name.upper(), font=name_font, fill=border_color)

    reward = random.choice([500, 750, 1000, 2500, 5000, 10000, 50000, 100000, 999999])
    reward_font = _load_font(34, italic=False)
    reward_text = f"REWARD: Rp {reward:,}".replace(",", ".")
    reward_w = draw.textlength(reward_text, font=reward_font)
    draw.text(((W - reward_w) // 2, name_y + 65), reward_text, font=reward_font, fill=border_color)

    charge_font = _load_font(20, italic=True)
    charges = random.choice([
        "atas tuduhan: gabut berlebihan",
        "atas tuduhan: PHP tingkat dewa",
        "atas tuduhan: war diskon tengah malam",
        "atas tuduhan: spoiler tanpa peringatan",
        "atas tuduhan: ghosting massal",
        "atas tuduhan: julid tapi baperan",
        "atas tuduhan: nyolong pisang di dapur kantor",
    ])
    charge_w = draw.textlength(charges, font=charge_font)
    draw.text(((W - charge_w) // 2, name_y + 115), charges, font=charge_font, fill=(80, 60, 40))

    buf = io.BytesIO()
    bg.save(buf, format="PNG")
    buf.seek(0)
    return buf


# ====== LAST.FM SOTD (Song of the Day) ======
LASTFM_API_KEY = os.getenv("LASTFM_API_KEY")
LASTFM_CHART_URL = "https://ws.audioscrobbler.com/2.0/"


async def fetch_top_tracks(limit: int = 50):
    """Ambil chart top tracks global mingguan dari Last.fm (gratis, gak butuh Premium/OAuth)."""
    params = {
        "method": "chart.gettoptracks",
        "api_key": LASTFM_API_KEY,
        "format": "json",
        "limit": limit,
    }
    async with aiohttp.ClientSession() as session:
        async with session.get(LASTFM_CHART_URL, params=params) as resp:
            data = await resp.json()

    if "error" in data:
        raise RuntimeError(f"Last.fm API error: {data.get('message', data)}")

    raw_tracks = data.get("tracks", {}).get("track", [])
    tracks = []
    for t in raw_tracks:
        images = t.get("image", [])
        cover = None
        for img in reversed(images):  # ambil resolusi paling gede yang ada
            if img.get("#text"):
                cover = img["#text"]
                break
        tracks.append({
            "name": t.get("name", "Unknown"),
            "artist": t.get("artist", {}).get("name", "Unknown"),
            "url": t.get("url", ""),
            "cover": cover,
        })
    return tracks


def pick_daily_track(tracks: list, guild_id: int):
    if not tracks:
        return None
    today = datetime.date.today().isoformat()
    digest = hashlib.md5(f"{guild_id}::{today}".encode()).hexdigest()
    return tracks[int(digest, 16) % len(tracks)]


def build_sotd_embed(track: dict) -> discord.Embed:
    embed = discord.Embed(
        title="🎵 Song of the Day",
        description=f"**{track['name']}**\n{track['artist']}\n\n[Lihat di Last.fm]({track['url']})",
        color=discord.Color.green(),
    )
    if track.get("cover"):
        embed.set_thumbnail(url=track["cover"])
    return embed


@tasks.loop(seconds=60)
async def sotd_task():
    now_wib = datetime.datetime.utcnow() + datetime.timedelta(hours=7)
    current_hm = now_wib.strftime("%H:%M")
    today_str = now_wib.date().isoformat()

    for guild_id_str, cfg in list(state.items()):
        channel_id = cfg.get("sotd_channel_id")
        sotd_time = cfg.get("sotd_time")
        last_posted = cfg.get("sotd_last_posted_date")

        if not channel_id or not sotd_time:
            continue
        if sotd_time != current_hm or last_posted == today_str:
            continue

        channel = bot.get_channel(channel_id)
        if channel:
            try:
                tracks = await fetch_top_tracks()
                track = pick_daily_track(tracks, int(guild_id_str))
                if track:
                    await channel.send(embed=build_sotd_embed(track))
            except Exception as e:
                print(f"[sotd] Gagal post di guild {guild_id_str}: {e}")

        set_guild_config(int(guild_id_str), sotd_last_posted_date=today_str)


@sotd_task.before_loop
async def before_sotd_task():
    await bot.wait_until_ready()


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
            "media_helper": True,  # default ON, gak perlu di-enable manual lagi
            "anti_phishing": False,  # default OFF, harus di-enable manual per server
            "ship_salt": "",  # diganti tiap !resetship dipanggil, biar hasil ship berubah semua
            "sotd_channel_id": None,
            "sotd_time": None,  # format "HH:MM" (WIB)
            "sotd_last_posted_date": None,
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

    if not sotd_task.is_running():
        sotd_task.start()


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        return

    cfg = get_guild_config(message.guild.id) or {}

    if cfg.get("trap_channel_id") == message.channel.id:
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

    # ====== ANTI-PHISHING ======
    if cfg.get("anti_phishing"):
        phishing_hits = find_phishing_urls(message.content)
        if phishing_hits:
            author = message.author
            try:
                await message.delete()
            except (discord.Forbidden, discord.NotFound):
                pass

            domains = ", ".join(f"`{d}`" for _, d in phishing_hits)
            await message.channel.send(
                f"🚨 **PHISHING TERDETEKSI!**\n"
                f"Pesan dari {author.mention} mengandung link berbahaya dan sudah dihapus.\n"
                f"Domain mencurigakan: {domains}\n"
                f"⚠️ Jangan klik link seperti ini, apalagi masukin data akun/kartu."
            )

            log_channel_id = cfg.get("log_channel_id")
            if log_channel_id:
                log_channel = bot.get_channel(log_channel_id)
                if log_channel:
                    embed = discord.Embed(
                        title="🚨 Phishing Link Terdeteksi",
                        description=f"**User:** {author.mention} (`{author.id}`)\n**Domain:** {domains}",
                        color=discord.Color.red(),
                    )
                    await log_channel.send(embed=embed)
            return

    # ====== MEDIA HELPER ======
    if cfg.get("media_helper", True):
        urls = find_media_urls(message.content)
        if urls:
            max_bytes = get_max_upload_bytes(message.guild)
            max_mb = max_bytes // (1024 * 1024)
            async with message.channel.typing():
                for url in urls:
                    filepath = None
                    size_limit_msg = (
                        f"⚠️ Video dari **{message.author.display_name}** kegedean buat di-upload "
                        f"(limit server ini {max_mb}MB). Boost server bisa naikin limit ini. "
                        f"Link asli: {url}"
                    )
                    try:
                        filepath = await asyncio.to_thread(download_video, url, max_bytes)

                        # yt-dlp diem-diem skip download (gak nge-throw) kalau ukurannya kelebihan max_filesize,
                        # jadi file gak kebuat sama sekali -> ini tandanya kegedean, bukan video private/kehapus
                        if not filepath or not os.path.exists(filepath) or os.path.getsize(filepath) == 0:
                            await message.channel.send(size_limit_msg)
                            continue

                        if os.path.getsize(filepath) > max_bytes:
                            await message.channel.send(size_limit_msg)
                            continue

                        await message.channel.send(
                            f"🎬 Video dari **{message.author.display_name}**:",
                            file=discord.File(filepath),
                        )
                        try:
                            await message.edit(suppress=True)  # matiin embed asli yang jelek dari pesan awal
                        except discord.HTTPException:
                            pass
                    except Exception as e:
                        # yt-dlp kadang tetep nge-throw exception yang nyebut filesize/size limit,
                        # cek dulu sebelum nganggep ini error video private/kehapus
                        error_text = str(e).lower()
                        if "max-filesize" in error_text or "filesize" in error_text:
                            await message.channel.send(size_limit_msg)
                        else:
                            print(f"[media_helper] Gagal download {url}: {e}")
                            await message.channel.send(
                                f"❌ Gagal proses link dari **{message.author.display_name}**, mungkin video private/kehapus."
                            )
                    finally:
                        if filepath and os.path.exists(filepath):
                            os.remove(filepath)

    await bot.process_commands(message)


@bot.command()
@commands.has_permissions(manage_guild=True)
async def settrap(ctx, channel: discord.TextChannel = None):
    """Set channel ini (atau channel yang di-mention) sebagai trap channel untuk server ini."""
    target = channel or ctx.channel
    set_guild_config(ctx.guild.id, trap_channel_id=target.id)
    await ctx.send(f"✅ Trap channel di-set ke {target.mention} untuk server ini.")
    await ensure_pinned_warning(target, ctx.guild.id)


@bot.command()
@commands.has_permissions(manage_guild=True)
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
@commands.has_permissions(manage_guild=True)
async def mediahelper(ctx, mode: str = None):
    """Aktifin/matiin auto-embed fixer untuk TikTok/Instagram/Facebook. Contoh: !mediahelper on"""
    if mode not in ("on", "off"):
        await ctx.send("Pakai: `!mediahelper on` atau `!mediahelper off`")
        return
    set_guild_config(ctx.guild.id, media_helper=(mode == "on"))
    status = "diaktifkan ✅" if mode == "on" else "dimatikan ❌"
    await ctx.send(f"Media helper (auto-embed TikTok/IG/FB) {status} untuk server ini.")


@bot.command()
@commands.has_permissions(manage_guild=True)
async def antiphishing(ctx, mode: str = None):
    """Aktifin/matiin deteksi link phishing otomatis di semua channel. Contoh: !antiphishing on"""
    if mode not in ("on", "off"):
        await ctx.send("Pakai: `!antiphishing on` atau `!antiphishing off`")
        return
    set_guild_config(ctx.guild.id, anti_phishing=(mode == "on"))
    status = "diaktifkan ✅" if mode == "on" else "dimatikan ❌"
    await ctx.send(f"Anti-phishing (deteksi link berbahaya) {status} untuk server ini.")


@bot.command()
async def quote(ctx, *, text: str = None):
    """Bikin gambar quote. Reply ke pesan orang + ketik !quote (auto ambil teks & foto profil),
    atau manual: !quote teks quote nya | Nama"""
    target_user = None
    quote_text = None

    if ctx.message.reference:
        # mode reply
        try:
            replied = await ctx.channel.fetch_message(ctx.message.reference.message_id)
        except discord.NotFound:
            await ctx.send("❌ Pesan yang di-reply gak ketemu.")
            return
        target_user = replied.author
        quote_text = replied.content
        if not quote_text:
            await ctx.send("❌ Pesan yang di-reply gak ada teksnya (mungkin cuma gambar/attachment).")
            return
    elif text:
        # mode manual: "!quote teks nya | Nama"
        if "|" in text:
            quote_text, name_part = text.rsplit("|", 1)
            quote_text = quote_text.strip()
            name_part = name_part.strip()
            target_user = discord.utils.find(
                lambda m: m.display_name.lower() == name_part.lower() or m.name.lower() == name_part.lower(),
                ctx.guild.members,
            )
            author_display_name = target_user.display_name if target_user else name_part
        else:
            quote_text = text.strip()
            target_user = ctx.author
            author_display_name = target_user.display_name
    else:
        await ctx.send(
            "Pakai salah satu cara:\n"
            "• Reply ke pesan orang + ketik `!quote`\n"
            "• Manual: `!quote teks quote nya | Nama`"
        )
        return

    if target_user:
        author_display_name = target_user.display_name

    async with ctx.typing():
        try:
            avatar_source = target_user if target_user else ctx.author
            avatar_bytes = await fetch_avatar_bytes(avatar_source)
            username = target_user.name if target_user else None
            image_buf = await asyncio.to_thread(build_quote_image, avatar_bytes, quote_text, author_display_name, username)
        except Exception as e:
            await ctx.send(f"❌ Gagal bikin quote: `{e}`")
            return

    await ctx.send(file=discord.File(image_buf, filename="quote.png"))


@bot.command()
async def ship(ctx, user1: discord.Member, user2: discord.Member = None):
    """Bikin ship 2 orang. Contoh: !ship @user2 (otomatis ship kamu sama dia), atau !ship @user1 @user2"""
    if user2 is None:
        user2 = user1
        user1 = ctx.author

    if user1.id == user2.id:
        await ctx.send("❌ Gak bisa ship orang sama diri sendiri sendirian gitu, twin.")
        return

    async with ctx.typing():
        try:
            avatar1 = await fetch_avatar_bytes(user1)
            avatar2 = await fetch_avatar_bytes(user2)
            cfg = get_guild_config(ctx.guild.id) or {}
            salt = cfg.get("ship_salt", "")
            pct = compute_ship_percentage(user1.id, user2.id, salt)
            image_buf = await asyncio.to_thread(build_ship_image, avatar1, avatar2, pct)
        except Exception as e:
            await ctx.send(f"❌ Gagal bikin ship: `{e}`")
            return

    await ctx.send(
        content=f"**{user1.display_name}** 💞 **{user2.display_name}**",
        file=discord.File(image_buf, filename="ship.png"),
    )


@bot.command()
@commands.has_permissions(manage_guild=True)
async def resetship(ctx):
    """Reset semua hasil !ship di server ini, biar persentase pasangan berubah semua."""
    new_salt = uuid.uuid4().hex
    set_guild_config(ctx.guild.id, ship_salt=new_salt)
    await ctx.send("🔄 Semua hasil ship di server ini udah di-reset! Coba `!ship` lagi buat hasil baru.")


@bot.command()
async def rate(ctx, user: discord.Member = None, *, category: str = "ganteng/cantik"):
    """Kasih skor random (tapi konsisten) ke orang. Contoh: !rate @user ganteng"""
    target = user or ctx.author
    score = compute_rate_score(target.id, category)
    comment = get_rate_comment(score)
    await ctx.send(f"**{target.display_name}** tingkat *{category}*: **{score}/100**\n{comment}")


@bot.command()
async def nasib(ctx):
    """Ramalan ngaco harian, ganti tiap hari."""
    fortune = get_daily_fortune(ctx.author.id)
    await ctx.send(f"🔮 **Nasib {ctx.author.display_name} hari ini:**\n{fortune}")


@bot.command()
async def jodoh(ctx):
    """Cari jodoh random dari member server, ganti tiap hari."""
    candidates = [
        m.id for m in ctx.guild.members
        if not m.bot and m.id != ctx.author.id
    ]
    match_id = pick_daily_jodoh(ctx.author.id, ctx.guild.id, candidates)
    if match_id is None:
        await ctx.send("❌ Gak ada kandidat jodoh di server ini, sepi banget woy.")
        return
    match_member = ctx.guild.get_member(match_id)
    comment = JODOH_COMMENTS[compute_ship_percentage(ctx.author.id, match_id) % len(JODOH_COMMENTS)]
    await ctx.send(f"💘 Jodoh **{ctx.author.display_name}** hari ini adalah **{match_member.display_name}**!\n{comment}")


@bot.command(aliases=["kentang"])
async def iq(ctx, user: discord.Member = None):
    """Skor IQ ngaco (konsisten per orang). Contoh: !iq @user atau !kentang @user"""
    target = user or ctx.author
    score = compute_iq_score(target.id)
    comment = get_iq_comment(score)
    await ctx.send(f"🧠 IQ **{target.display_name}**: **{score}**\n{comment}")


@bot.command()
async def wanted(ctx, user: discord.Member = None):
    """Bikin poster buronan ala koboi jadul dari foto profil. Contoh: !wanted @user"""
    target = user or ctx.author
    async with ctx.typing():
        try:
            avatar_bytes = await fetch_avatar_bytes(target)
            name = normalize_font_safe(target.display_name)
            image_buf = await asyncio.to_thread(build_wanted_poster, avatar_bytes, name)
        except Exception as e:
            await ctx.send(f"❌ Gagal bikin poster: `{e}`")
            return
    await ctx.send(file=discord.File(image_buf, filename="wanted.png"))


@bot.command()
@commands.has_permissions(manage_guild=True)
async def setsotd(ctx, channel: discord.TextChannel, waktu: str):
    """Set channel & jam (WIB, format HH:MM) buat auto-post Song of the Day. Contoh: !setsotd #sotd 09:00"""
    try:
        datetime.datetime.strptime(waktu, "%H:%M")
    except ValueError:
        await ctx.send("❌ Format jam salah. Pakai format HH:MM, contoh: `!setsotd #sotd 09:00`")
        return

    set_guild_config(ctx.guild.id, sotd_channel_id=channel.id, sotd_time=waktu, sotd_last_posted_date=None)
    await ctx.send(f"✅ Song of the Day bakal diposting tiap hari jam **{waktu} WIB** di {channel.mention}.")


@bot.command()
async def sotdnow(ctx):
    """Post Song of the Day sekarang juga (buat testing)."""
    async with ctx.typing():
        try:
            tracks = await fetch_top_tracks()
            track = pick_daily_track(tracks, ctx.guild.id)
        except Exception as e:
            await ctx.send(f"❌ Gagal ambil data dari Spotify: `{e}`")
            return

    if not track:
        await ctx.send("❌ Gak nemu lagu, coba lagi nanti.")
        return

    await ctx.send(embed=build_sotd_embed(track))


@bot.command()
async def ping(ctx):
    await ctx.send("pong")


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("DISCORD_BOT_TOKEN belum di-set di environment variable!")
    bot.run(TOKEN)
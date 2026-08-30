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
    (20, "Yah, mending temenan aja deh :>"),
    (40, "Hmm, agak maksa sih tapi boleh dicoba"),
    (60, "Lumayan nih, ada potensi!"),
    (80, "Cocok banget, tinggal nembak aja!"),
    (101, "MATCH SEMPURNA! Nikahin aja sekalian "),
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
    (30, "Not bad lah ya {emoji}"),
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
    'kiw"',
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
        "atas tuduhan: matiin streak amani",
    ])
    charge_w = draw.textlength(charges, font=charge_font)
    draw.text(((W - charge_w) // 2, name_y + 115), charges, font=charge_font, fill=(80, 60, 40))

    buf = io.BytesIO()
    bg.save(buf, format="PNG")
    buf.seek(0)
    return buf


# ====== ROASTING ======
ROASTING_LIST = [
    "Katanya sibuk, tapi Discord online terus. Kesibukanmu cuma pindah-pindah channel.",
    "Online jam 3 pagi terus, besoknya ngeluh hidup gak produktif. Bro, penyebabnya lagi online.",
    "Kamu bukan nocturnal, kamu cuma gak punya kehidupan di siang hari.",
    "Discord status-mu lebih aktif daripada kehidupan sosialmu.",
    "Katanya mau tidur cepat, tapi jam 2 pagi masih debat sama orang random di Discord.",
    "Kalau Discord kasih penghargaan buat orang paling gak punya kehidupan, kamu udah verified.",
    
    "Wishlist belanjaanmu lebih panjang daripada daftar pencapaian hidupmu.",
    "Keranjang Shopee penuh, saldo rekening kosong. Sebuah hubungan yang toxic tapi dipertahankan.",
    "Kamu punya 99 wishlist dan 0 checkout. Bahkan barang-barangnya udah pasrah gak akan dibeli.",
    "Setiap lihat diskon langsung merasa miskin kalau gak beli, padahal beli juga bikin miskin.",
    "Financial planning-mu cuma: 'nanti juga ada uang'.",
    "Dompetmu bukan kosong, cuma sedang menjalani fase minimalisme ekstrem.",
    "Saldo rekening tinggal Rp20 ribu tapi masih browsing barang seharga Rp2 juta dengan penuh harapan.",
    "Kamu kalau miskin bukan karena keadaan, tapi karena terlalu sering bilang 'murah ini'.",
    
    "Chat 'wkwk' dari orang lain bisa kamu analisis selama 45 menit kayak sedang memecahkan kasus kriminal.",
    "Dia cuma bilang 'iya', kamu sudah bikin tiga kemungkinan hubungan, dua skenario putus, dan satu playlist galau.",
    "Kamu bukan overthinking. Otakmu cuma terlalu banyak waktu luang.",
    "Tanda titik di chat orang bisa kamu tafsirkan lebih serius daripada skripsi.",
    "Kalau dia lama balas, kamu langsung buka profilnya, last seen, playlist, story, sampai jejak digital leluhurnya.",
    "Kamu bisa membaca satu chat berkali-kali dan tetap menemukan makna baru yang sebenarnya gak ada.",
    "Dia bilang 'hehe', kamu kira itu kode. Bro, itu cuma hehe.",
    "Kamu kalau ditanya 'kenapa belum move on?' jawabannya pasti 'siapa bilang belum?' sambil stalking lima menit kemudian.",
    "Move on-mu bukan gagal, cuma belum pernah dimulai.",
    
    "Alarm bunyi sepuluh kali dan semuanya kamu snooze. Bahkan alarm sudah kehilangan kepercayaan padamu.",
    "Kamu bukan susah bangun, kamu cuma terlalu konsisten mengecewakan alarm.",
    "Bangun kesiangan lalu bilang 'ketiduran'. Seolah-olah tidur adalah kecelakaan.",
    "Setiap malam bilang 'besok gue bangun pagi'. Besoknya bahkan matahari lebih dulu menyerah menunggumu.",
    "Jam tidurmu gak berantakan lagi, itu sudah masuk proyek konstruksi.",
    "Kamu punya jadwal tidur yang konsisten: selalu salah.",
    
    "Niat diet tiap Senin. Senin malam sudah makan seperti sedang balas dendam kepada kulkas.",
    "Kamu gak gagal diet. Kamu cuma terlalu setia kepada makanan.",
    "Kalori yang kamu hitung cuma kalori yang keburu kamu sesali setelah makan.",
    "Gym membership ada, badan tetap sama. Yang berkembang cuma tagihan bulanan.",
    "Olahraga paling rutin yang kamu lakukan adalah mengangkat HP dari kasur.",
    
    "PP profile tiga tahun gak ganti. Bukan aesthetic, cuma malas update.",
    "Bio penuh quotes motivasi, kehidupan nyata penuh 'nanti aja'.",
    "Profile-mu terlihat mysterious, padahal sebenarnya cuma gak punya perkembangan karakter.",
    "Kamu bilang suka personal growth tapi satu-satunya yang tumbuh cuma jumlah screenshot di galeri.",
    "Foto profile masih dari masa kamu merasa hidup bakal berubah setelah ganti style.",
    
    "Nonton tutorial produktivitas dua jam, lalu merasa sudah produktif karena menonton orang lain bekerja.",
    "Kamu bukan procrastinator biasa. Kamu bisa menunda sesuatu sampai deadline-nya sendiri yang datang menjemput.",
    "Tugas dikasih dua minggu, dikerjakan dua jam sebelum deadline, lalu menyalahkan Wi-Fi.",
    "Kalau deadline adalah motivasi, kamu sudah seharusnya jadi manusia paling produktif di dunia.",
    "Laptop dibuka untuk nugas, tapi browser kebuka 17 tab yang semuanya gak berhubungan dengan tugas.",
    "Kamu punya kemampuan luar biasa untuk mengubah waktu kosong menjadi waktu terbuang.",
    "To-do list-mu bukan daftar tugas, itu museum rencana yang tidak pernah terealisasi.",
    "Setiap bikin jadwal produktif, kamu lupa satu hal penting: dirimu sendiri gak pernah mengikuti jadwal itu.",
    "Kamu beli planner bukan untuk mengatur hidup, tapi untuk mencatat semua hal yang akhirnya gak kamu lakukan.",
    
    "Chat gebetan dipikirin seharian, tugas kuliah dilupain seminggu. Prioritasmu memang luar biasa buruk.",
    "Kalau tugas kuliah bisa nge-chat 'kangen', mungkin baru kamu kerjakan.",
    "Kamu hafal jadwal online orang lain tapi lupa jadwal deadline sendiri.",
    "Kamu bisa mengingat detail percakapan tiga tahun lalu tapi lupa naruh charger lima menit yang lalu.",
    "Kalau mengingat hal gak penting bisa jadi SKS, kamu sudah cum laude.",
    
    "Baterai HP 100% pas bangun, 5% sebelum Subuh. HP-mu lebih sering kerja daripada kamu.",
    "Screen time-mu bukan screen time lagi, itu sudah hubungan jangka panjang.",
    "HP-mu panas bukan karena performa, tapi karena dipaksa menemani kamu sepanjang hari.",
    "Kamu bilang mau mengurangi screen time sambil mencari tutorial cara mengurangi screen time.",
    "Battery health HP-mu turun lebih cepat daripada produktivitasmu.",
    
    "Bilang 'bentar lagi' dari kemarin. Kalau bentar itu manusia, dia sudah resign.",
    "Kalimat '5 menit lagi' darimu sudah kehilangan arti.",
    "Kamu bilang OTW padahal masih rebahan. GPS-mu bukan masalah, kejujuranmu yang bermasalah.",
    "Kalau kamu bilang 'sebentar', orang harus bertanya: sebentar versi manusia atau versi kamu?",
    "Kamu selalu tepat waktu... kalau definisi tepat waktunya adalah terlambat.",
    
    "Suka julid tapi baper kalau digituin balik. Mulutmu kuat, mentalmu versi trial.",
    "Berani ngomong di belakang, tapi begitu dikonfrontasi langsung berubah jadi diplomat.",
    "Kamu bisa roast orang selama lima menit, tapi satu kritik dari orang lain bikin kamu mikir seminggu.",
    "Mental baja katanya. Kena satu sindiran langsung masuk mode 'gak apa-apa kok' padahal jelas apa-apa.",
    "Kamu gak sensitif, kamu cuma punya ego yang gampang lecet.",
    
    "Streak Duolingo dijaga mati-matian, tapi streak produktif tiga hari aja sudah putus.",
    "Bahasa asing dipelajari tiap hari, kemampuan mengatur hidup masih level pemula.",
    "Duolingo bangga punya kamu. Orang rumah belum tentu.",
    
    "Kamu punya banyak rencana masa depan untuk seseorang yang masih bingung mau mulai dari mana.",
    "Potensimu besar. Sayangnya potensinya masih menunggu kamu login.",
    "Kamu bukan kurang mampu, kamu cuma terlalu nyaman menjadi 'hampir'.",
    "Yang paling konsisten dalam hidupmu adalah inkonsistensi.",
    "Kamu selalu merasa waktumu masih banyak sampai waktu itu habis.",
    "Kamu punya standar tinggi untuk hasil, tapi effort-mu minta diskon.",
    "Kamu ingin hidup berubah tapi rutinitasmu masih sama seperti tahun lalu.",
    "Kamu berharap hidupmu punya character development, tapi tiap hari mengulang side quest yang sama.",
    "Masalahmu bukan gak tahu harus ngapain. Kamu tahu, cuma lebih suka melakukan hal lain.",
    "Kamu punya kemampuan untuk melihat kesempatan, mempertimbangkannya, lalu tidak melakukan apa-apa.",
    "Kalau niat bisa menghasilkan hasil, kamu sudah sukses dari dulu.",
    
    "Kamu kalau punya kesempatan kedua malah dipakai buat mengulangi kesalahan pertama dengan lebih percaya diri.",
    "Kamu gak belajar dari pengalaman. Kamu cuma mengoleksi pengalaman.",
    "Kesalahan yang sama kamu ulangi dengan kualitas yang semakin profesional.",
    "Kamu bukan red flag, kamu sudah satu paket traffic light.",
    "Kalau hidupmu film, genre-nya comedy karena bahkan masalahmu kadang gak bisa dianggap serius.",
    "Kamu bukan main character. Kamu NPC yang kebetulan punya akses internet.",
    "Kalau hidup adalah game, kamu sudah punya 200 jam playtime tapi masih belum tahu objective-nya.",
    "Achievement paling besar dalam hidupmu sejauh ini mungkin cuma 'survived another Monday'.",
    
    "Kamu kalau bilang 'gue udah berubah', perubahan yang terjadi cuma wallpaper HP.",
    "Kamu suka bilang 'era baru', padahal cuma ganti profile picture.",
    "Setiap awal bulan bilang mau jadi versi terbaik diri sendiri. Tanggal 3 sudah balik ke versi beta.",
    "Kamu gak punya glow up, kamu punya update kecil yang bug-nya belum diperbaiki.",
    "Self-improvement-mu seperti software bajakan: banyak fitur dijanjikan, banyak error saat dijalankan.",
    
    "Kamu kalau diberi waktu seminggu akan menunggu enam hari untuk mulai panik.",
    "Panik adalah mesin produktivitas utama dalam hidupmu.",
    "Kamu gak bekerja di bawah tekanan. Kamu menciptakan tekanan lalu pura-pura hebat karena bisa menyelesaikannya.",
    "Deadline bukan sesuatu yang kamu hindari. Deadline adalah alarm yang akhirnya kamu dengarkan.",
    
    "Kamu bisa online 12 jam tapi kalau ditanya hari ini ngapain, jawabannya 'gak banyak sih'.",
    "Satu hari penuh berlalu dan pencapaianmu cuma mengetahui drama terbaru orang yang bahkan gak kamu kenal.",
    "Kamu punya energi luar biasa untuk hal-hal yang gak penting dan energi nol untuk hal yang menentukan masa depanmu.",
    "Kalau buang waktu adalah investasi, kamu sudah jadi konglomerat.",
    "Waktumu sebenarnya berharga, cuma kamu yang terus memberikannya gratis ke TikTok.",
    
    "Kamu punya 47 tab browser, 19 aplikasi terbuka, dan satu tugas yang belum selesai sejak kemarin.",
    "Desktop-mu lebih berantakan daripada pikiranmu, dan itu sudah pencapaian tersendiri.",
    "Folder Downloads-mu bukan folder, itu tempat barang bukti.",
    "Nama file tugasmu 'final_fix_beneran_final_2_revisi_FIX.docx'. Bahkan file-nya sudah gak percaya sama kamu.",
    
    "Kamu suka bilang 'gue bisa sendiri'. Iya, bisa. Tapi biasanya salah sendiri juga.",
    "Kamu terlalu percaya diri untuk seseorang yang sering harus Google hal yang sama dua kali.",
    "Tutorial sudah jelas, kamu tetap berhasil menemukan cara paling ribet.",
    "Kamu bukan unlucky. Kadang memang keputusanmu yang questionable.",
    "Kalau keputusan buruk bisa dikoleksi, kamu sudah punya limited edition.",
    
    "Kamu punya standar tinggi dalam memilih pasangan, tapi standar rendah dalam memilih jam tidur.",
    "Mau pasangan green flag tapi diri sendiri masih buffering.",
    "Kamu mencari seseorang yang bisa memahami dirimu, padahal dirimu sendiri kadang gak ngerti kamu maunya apa.",
    "Romantis banget kalau cerita soal cinta, sampai kenyataan hubunganmu seperti dokumenter bencana.",
    
    "Kamu bilang gak peduli, tapi masih kepikiran. Bahkan kepedulianmu punya lembur.",
    "Kalau benar-benar gak peduli, kenapa masih ngecek?",
    "Kamu bisa bilang 'whatever' sambil mikirin hal itu sampai jam 4 pagi.",
    "Ego bilang 'udah lupain', otak bilang 'tapi coba cek sekali lagi'.",
    
    "Kamu gak butuh musuh. Keputusanmu sendiri sudah cukup menyulitkan hidupmu.",
    "Orang lain gak perlu menjatuhkanmu. Kamu cukup kasih waktu dan biasanya kamu melakukannya sendiri.",
    "Hidup sudah memberikanmu banyak kesempatan, tapi kamu selalu memilih opsi 'remind me later'.",
    "Semesta sudah kasih hint berkali-kali, kamu tetap menganggapnya optional dialogue.",
    "Kamu bukan korban keadaan setiap saat. Kadang kamu memang pelakunya.",
    
    "Kalau kebodohan adalah pengalaman, kamu sudah sangat berpengalaman.",
    "Kamu punya confidence seorang expert dengan decision making seorang NPC.",
    "Otakmu sebenarnya bagus, cuma penggunanya sering AFK.",
    "Potensi otakmu 100%, utilization-nya kadang cuma 12%.",
    "Kamu bukan gak pintar. Kamu cuma sering membuat pilihan yang membuat kecerdasanmu terlihat seperti rumor.",
    
    "Kalau hidupmu punya autosave, mungkin kamu sudah minta reload dari tiga tahun lalu.",
    "Kamu butuh patch update, bukan motivasi.",
    "Character development-mu lama banget karena kamu masih stuck di tutorial.",
    "Plot hidupmu sebenarnya menarik, cuma protagonist-nya sering bikin keputusan bodoh.",
    "Bahkan side character di hidupmu punya perkembangan lebih cepat daripada kamu.",
    
    "Kamu punya banyak alasan kenapa belum berhasil, tapi hampir gak pernah punya satu alasan kenapa harus mulai sekarang.",
    "Kamu menunggu mood untuk mulai, padahal mood-mu sendiri gak pernah datang tepat waktu.",
    "Kamu terlalu sibuk memikirkan apakah bisa gagal sampai lupa bahwa kamu bahkan belum mencoba.",
    "Yang menghalangi kamu dari versi terbaik dirimu sering kali cuma versi dirimu yang sekarang.",
    "Kamu bukan stuck karena gak punya jalan. Kamu stuck karena nyaman berdiri di tempat.",
    
    "Kalau kemalasan punya leaderboard, namamu sudah masuk top 10.",
    "Kalau procrastination adalah olahraga, kamu sudah punya medali.",
    "Kalau rebahan adalah pekerjaan, CV-mu akhirnya relevan.",
    "Kalau scrolling adalah skill, kamu sudah senior.",
    "Kalau 'nanti' bisa dibayar, kamu sudah kaya raya.",
    
    "Kamu punya satu kemampuan spesial: membuat masalah kecil terasa seperti season finale.",
    "Satu masalah datang, kamu langsung bikin cinematic universe di kepala.",
    "Kamu bisa overthink satu kalimat sampai menghasilkan lore yang bahkan penulisnya gak pernah maksudkan.",
    "Kamu bukan drama queen, kamu seluruh production team-nya.",
    
    "Kamu kalau gagal bilang 'gapapa, pengalaman'. Gagal lagi bilang 'proses'. Gagal lagi bilang 'belum waktunya'. Kapan waktunya, bro?",
    "Kamu selalu bilang 'everything happens for a reason'. Kadang alasannya ya karena kamu salah pencet.",
    "Kamu percaya pada timing, padahal kadang masalahnya cuma kamu telat.",
    "Kamu menunggu tanda dari semesta padahal semesta sudah teriak pakai megafon.",
    
    "Kamu adalah bukti bahwa seseorang bisa punya internet cepat tapi progress hidup tetap loading.",
    "Wi-Fi rumahmu lebih stabil daripada arah hidupmu.",
    "Internetmu 100 Mbps, tapi keputusanmu tetap lemot.",
    "Download game 80 GB bisa sabar, download satu file tugas 20 MB langsung malas.",
    
    "Kamu bilang 'gue lagi healing'. Bro, kamu cuma tidur 14 jam dan menghindari tanggung jawab.",
    "Istilah 'self-care' jangan dipakai buat membenarkan kemalasan.",
    "Kamu bukan taking a break, kamu sudah check-out dari tanggung jawab.",
    "Rest itu penting. Tapi kamu sudah istirahat sejak tanggung jawab terakhir datang.",
    
    "Kalau hidupmu punya customer service, mereka mungkin sudah bilang 'maaf, kami tidak bisa membantu kasus ini'.",
    "Bahkan Google Search kadang menyerah memahami pertanyaanmu.",
    "Kamu punya masalah yang unik. Bukan karena spesial, tapi karena cuma kamu yang kepikiran.",
    
    "Kamu gak perlu validasi orang lain, tapi tetap refresh chat tiap dua menit.",
    "Notifikasi gak bunyi, kamu cek HP. Bunyi juga cuma promo marketplace.",
    "Kamu buka HP tanpa tujuan, lalu 30 menit kemudian masih gak tahu kenapa tadi buka HP.",
    
    "Kamu bilang 'aku cuma penasaran'. Penasaran kok sampai scroll 4 tahun ke belakang?",
    "Stalking-mu sudah bukan rasa ingin tahu, itu penelitian akademik.",
    "Kalau stalking ada sertifikat, kamu sudah punya gelar.",
    
    "Kamu bisa menghabiskan satu jam memilih lagu, lalu skip semuanya setelah 20 detik.",
    "Playlist-mu lebih terorganisir daripada hidupmu.",
    "Kamu punya playlist untuk setiap mood, tapi gak punya solusi untuk satu pun mood tersebut.",
    "Denger lagu sedih bukan healing kalau setelahnya kamu malah tambah overthinking.",
    
    "Kamu kalau bilang 'last game' itu bukan pernyataan, itu franchise.",
    "Satu game lagi katanya. Tiga jam kemudian matahari hampir terbit.",
    "Kamu main game buat refreshing, lalu kalah dan hidupmu malah tambah stres.",
    "Rank turun satu bintang, mental turun satu lantai.",
    
    "Kamu bisa marah karena teammate random, tapi lupa bahwa keputusanmu sendiri juga sering criminal.",
    "Kamu menyalahkan ping, teammate, device, matchmaking, dan server. Musuh terakhir: skill issue.",
    "Replay gameplay-mu bukan untuk belajar, tapi untuk mencari bukti bahwa semua orang salah kecuali kamu.",
    
    "Kamu kalau punya deadline besok, hari ini masih sempat redesign wallpaper desktop.",
    "Tugas belum selesai tapi font sudah dipilih 40 menit. Prioritasmu benar-benar karya seni.",
    "Presentation belum jadi tapi transisi slide sudah dipikirkan. CEO of avoiding the actual problem.",
    
    "Kamu gak malas setiap saat. Kadang kamu cuma sangat rajin menghindari hal yang penting.",
    "Kamu punya passion, ambition, vision, dan 0 execution.",
    "Ide-idemu bagus. Sayangnya ide juga butuh dikerjakan, bukan cuma dibicarakan.",
    "Kamu punya 100 alasan untuk mulai besok dan 0 alasan untuk mulai hari ini.",
    "Versi terbaik dirimu mungkin sudah menyerah menunggu kamu.",
]


def get_roast(target_id: int) -> str:
    """Random tapi dibikin agak konsisten per hari biar gak spam re-roll."""
    today = datetime.date.today().isoformat()
    digest = hashlib.md5(f"{target_id}::roast::{today}".encode()).hexdigest()
    return ROASTING_LIST[int(digest, 16) % len(ROASTING_LIST)]


# ====== NIKAH (surat nikah absurd) ======
MAHAR_LIST = [
    "seblak level 10", "kuota internet 1GB", "dompet kosong tapi tulus",
    "receh 5000 perak", "voucher gojek expired", "tiket war konser yang gagal checkout",
    "pisang goreng sebungkus", "chat 'met pagi' tiap hari seumur hidup",
    "baterai power bank 20%", "kaos oblong bekas study tour",
]
SAKSI_LIST = [
    "Tuhan dan warga kompleks", "seluruh member grup WA keluarga",
    "satpam kosan", "kucing tetangga", "admin warnet sebelah",
    "seluruh jamaah masjid", "grup Discord tercinta",
]


def build_nikah_poster(avatar1_bytes: bytes, avatar2_bytes: bytes, name1: str, name2: str) -> io.BytesIO:
    W, H = 900, 700
    bg_color = (250, 245, 235)
    border_color = (120, 90, 40)

    bg = Image.new("RGB", (W, H), bg_color)
    draw = ImageDraw.Draw(bg)
    draw.rectangle((15, 15, W - 15, H - 15), outline=border_color, width=5)
    draw.rectangle((25, 25, W - 25, H - 25), outline=border_color, width=1)

    title_font = _load_font(52, italic=False)
    title_text = "SURAT NIKAH"
    title_w = draw.textlength(title_text, font=title_font)
    draw.text(((W - title_w) // 2, 45), title_text, font=title_font, fill=border_color)

    avatar_size = 180
    circle1 = _make_circle_avatar(avatar1_bytes, avatar_size)
    circle2 = _make_circle_avatar(avatar2_bytes, avatar_size)
    avatar_y = 140
    bg.paste(circle1, (110, avatar_y), circle1)
    bg.paste(circle2, (W - avatar_size - 110, avatar_y), circle2)

    heart_color = (200, 60, 70)
    _draw_heart(draw, W // 2, avatar_y + avatar_size // 2 - 10, 60, heart_color)

    name_font = _load_font(32, italic=True)
    n1_w = draw.textlength(name1, font=name_font)
    n2_w = draw.textlength(name2, font=name_font)
    draw.text((110 + avatar_size // 2 - n1_w // 2, avatar_y + avatar_size + 15), name1, font=name_font, fill=border_color)
    draw.text((W - 110 - avatar_size // 2 - n2_w // 2, avatar_y + avatar_size + 15), name2, font=name_font, fill=border_color)

    detail_font = _load_font(24, italic=False)
    today_str = datetime.date.today().strftime("%d %B %Y")
    mahar = random.choice(MAHAR_LIST)
    saksi = random.choice(SAKSI_LIST)

    lines = [
        f"Tanggal: {today_str}",
        f"Mahar: {mahar}",
        f"Saksi: {saksi}",
    ]
    y = avatar_y + avatar_size + 90
    for line in lines:
        w = draw.textlength(line, font=detail_font)
        draw.text(((W - w) // 2, y), line, font=detail_font, fill=(70, 55, 30))
        y += 40

    stamp_font = _load_font(48, italic=False)
    stamp_text = "SAH!"
    stamp_w = draw.textlength(stamp_text, font=stamp_font)
    draw.text(((W - stamp_w) // 2, y + 20), stamp_text, font=stamp_font, fill=(180, 30, 30))

    buf = io.BytesIO()
    bg.save(buf, format="PNG")
    buf.seek(0)
    return buf


# ====== FBI ======
def build_fbi_image(avatar_bytes: bytes) -> io.BytesIO:
    size = 600
    avatar = Image.open(io.BytesIO(avatar_bytes)).convert("RGB")
    avatar = ImageOps.fit(avatar, (size, size), method=Image.LANCZOS)

    overlay = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # garis warning merah-putih ala police tape di atas & bawah
    tape_h = 50
    for y0, y1 in [(0, tape_h), (size - tape_h, size)]:
        for x in range(0, size, 40):
            draw.polygon([(x, y0), (x + 20, y0), (x + 40, y1), (x + 20, y1)], fill=(200, 30, 30, 220))

    bg = avatar.convert("RGBA")
    bg = Image.alpha_composite(bg, overlay)

    draw2 = ImageDraw.Draw(bg)
    stamp_font = _load_font(64, italic=False)
    stamp_text = "FBI OPEN UP!"
    # bikin efek stroke/outline biar kebaca di background apapun
    stamp_w = draw2.textlength(stamp_text, font=stamp_font)
    x = (size - stamp_w) // 2
    y = size // 2 - 40
    for dx in (-3, 3):
        for dy in (-3, 3):
            draw2.text((x + dx, y + dy), stamp_text, font=stamp_font, fill="black")
    draw2.text((x, y), stamp_text, font=stamp_font, fill=(230, 30, 30))

    buf = io.BytesIO()
    bg.convert("RGB").save(buf, format="PNG")
    buf.seek(0)
    return buf


# ====== FANFIC ======
FANFIC_TEMPLATES = [
    "Terjebak di Lift Bersama {b}: Kisah Cinta {a} yang Tak Terduga",
    "CEO Toxic {b} dan Sekretaris Polos {a}",
    "Dijodohkan Paksa: {a} Harus Menikahi {b} demi Warisan Keluarga",
    "Mantan Jadi Atasan: {a} Kembali Bertemu {b} Setelah 10 Tahun",
    "{a} dan {b}: Cinta Bersemi di Warung Kopi Ujung Gang",
    "Rahasia {b} yang Membuat {a} Jatuh Cinta Diam-Diam",
    "Suami Kontrak: {a} Terpaksa Menikah dengan {b} Selama Setahun",
    "Bad Boy {b} Ternyata Menyukai {a} Sejak SMA",
    "{a} Salah Kirim Chat ke {b}, Berujung Cinta Lokasi",
    "Reinkarnasi: {a} dan {b} Bertemu Lagi di Kehidupan Kedua",
]
FANFIC_TAGS = ["[ANGST]", "[FLUFF]", "[COMEDY]", "[DRAMA]", "[SLOW BURN]", "[HAPPY ENDING]", "[PLOT TWIST]"]


def generate_fanfic_title(name_a: str, name_b: str) -> str:
    template = random.choice(FANFIC_TEMPLATES)
    tag = random.choice(FANFIC_TAGS)
    return f"{tag} {template.format(a=name_a, b=name_b)}"


# ====== FAKTA NGACO ======
FAKTA_TEMPLATES = [
    "{name} ternyata pernah menang lomba tidur tingkat RT.",
    "{name} punya kemampuan tersembunyi: bisa ngilang pas giliran bayar.",
    "Menurut penelitian gak jelas, {name} adalah keturunan ke-7 dari raja rebahan.",
    "{name} pernah dijuluki 'manusia kuota' karena boros paket data.",
    "Ilmuwan masih meneliti kenapa {name} online 24/7 tapi gak pernah bales chat.",
    "{name} tercatat sebagai orang paling sering bilang 'bentar' tapi gak pernah bentar.",
    "Konon katanya {name} bisa hidup cuma modal mie instan sebulan penuh.",
    "{name} punya rekor dunia gak resmi: rebahan terlama tanpa alasan jelas.",
    "Menurut mitos setempat, {name} adalah reinkarnasi dari alarm yang gak pernah digubris.",
    "{name} dipercaya bisa memprediksi cuaca lewat mood WhatsApp Story-nya.",
]


def generate_fakta(name: str) -> str:
    template = random.choice(FAKTA_TEMPLATES)
    return template.format(name=name)


# ====== LAST.FM SOTD (Song of the Day) ======
LASTFM_API_KEY = os.getenv("LASTFM_API_KEY")
LASTFM_CHART_URL = "https://ws.audioscrobbler.com/2.0/"


async def fetch_top_tracks(limit: int = 200):
    """Ambil chart top tracks global dari Last.fm, lalu dedup per artist biar gak didominasi
    1 fandom doang (K-pop stan kayak ARMY BTS terkenal suka mass-scrobble buat naikin chart)."""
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
    seen_artists = set()
    for t in raw_tracks:
        artist_name = t.get("artist", {}).get("name", "Unknown")
        # skip kalau artist ini udah ada di list, biar gak 1 fandom nyapu banyak slot
        if artist_name.lower() in seen_artists:
            continue
        seen_artists.add(artist_name.lower())

        images = t.get("image", [])
        cover = None
        for img in reversed(images):  # ambil resolusi paling gede yang ada
            if img.get("#text"):
                cover = img["#text"]
                break
        tracks.append({
            "name": t.get("name", "Unknown"),
            "artist": artist_name,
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
async def roasting(ctx, user: discord.Member = None):
    """Roasting receh (bukan nyakitin beneran). Contoh: !roasting @user"""
    target = user or ctx.author
    roast = get_roast(target.id)
    await ctx.send(f"🔥 **Roasting {target.display_name}:**\n{roast}")


@bot.command()
async def nikah(ctx, user1: discord.Member, user2: discord.Member = None):
    """Bikin surat nikah absurd. Contoh: !nikah @pasangan (otomatis nikahin kamu), atau !nikah @a @b"""
    if user2 is None:
        user2 = user1
        user1 = ctx.author

    if user1.id == user2.id:
        await ctx.send("❌ Gak bisa nikah sama diri sendiri, twin.")
        return

    async with ctx.typing():
        try:
            avatar1 = await fetch_avatar_bytes(user1)
            avatar2 = await fetch_avatar_bytes(user2)
            name1 = normalize_font_safe(user1.display_name)
            name2 = normalize_font_safe(user2.display_name)
            image_buf = await asyncio.to_thread(build_nikah_poster, avatar1, avatar2, name1, name2)
        except Exception as e:
            await ctx.send(f"❌ Gagal bikin surat nikah: `{e}`")
            return

    await ctx.send(
        content=f"💍 **{user1.display_name}** & **{user2.display_name}** resmi menikah!",
        file=discord.File(image_buf, filename="nikah.png"),
    )


@bot.command(name="fbi")
async def fbi_command(ctx, user: discord.Member = None):
    """FBI OPEN UP! Contoh: !fbi @user"""
    target = user or ctx.author
    async with ctx.typing():
        try:
            avatar_bytes = await fetch_avatar_bytes(target)
            image_buf = await asyncio.to_thread(build_fbi_image, avatar_bytes)
        except Exception as e:
            await ctx.send(f"❌ Gagal: `{e}`")
            return
    await ctx.send(
        content=f"🚨 **{target.display_name}**, KAMU KETAUAN! 🚨",
        file=discord.File(image_buf, filename="fbi.png"),
    )


@bot.command()
async def fanfic(ctx, user1: discord.Member, user2: discord.Member = None):
    """Generate judul fanfic absurd. Contoh: !fanfic @user (kamu + dia), atau !fanfic @a @b"""
    if user2 is None:
        user2 = user1
        user1 = ctx.author

    name1 = normalize_font_safe(user1.display_name)
    name2 = normalize_font_safe(user2.display_name)
    title = generate_fanfic_title(name1, name2)
    await ctx.send(f"📖 **Judul Fanfic Baru:**\n{title}")


@bot.command()
async def fakta(ctx, user: discord.Member = None):
    """Fakta ngaco receh tentang seseorang. Contoh: !fakta @user"""
    target = user or ctx.author
    name = normalize_font_safe(target.display_name)
    fact = generate_fakta(name)
    await ctx.send(f"📌 **Fakta unik:**\n{fact}")


@bot.command()
async def ping(ctx):
    await ctx.send("pong")


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("DISCORD_BOT_TOKEN belum di-set di environment variable!")
    bot.run(TOKEN)
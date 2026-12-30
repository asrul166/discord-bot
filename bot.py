import discord
from copy import deepcopy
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
import math
import yt_dlp
import aiohttp
from PIL import Image, ImageDraw, ImageFont, ImageFilter, ImageOps

from captions import (JODOH_COMMENTS, LEAGUE_COMMENTS, PROFILE_COMMENTS, WANTED_COMMENTS,
                      get_ship_caption, get_vs_caption, next_comment)

# ====== CONFIG ======
TOKEN = os.getenv("DISCORD_BOT_TOKEN")  # taruh token di environment variable, JANGAN hardcode

WARNING_TITLE = "⚠️ DO NOT SEND MESSAGES HERE!"
WARNING_DESC = "this channel is a **trap** for hacked accounts!\nsending any message here will result in a **softban**."

DATA_DIR = os.getenv("DATA_DIR", ".")  # folder buat data persistent, di-set via volume mount path
os.makedirs(DATA_DIR, exist_ok=True)
STATE_FILE = os.path.join(DATA_DIR, "trap_state.json")  # nyimpen config tiap server: {guild_id: {trap_channel_id, count, pinned_message_id, log_channel_id, media_helper}}

# ====== MEDIA HELPER ======
# TikTok: cukup ganti domain ke versi "fix" biar Discord auto-embed (gak di-download,
# soalnya kebanyakan link yang share itu TikTok dan size-nya sering gak muat di-download+upload)
TIKTOK_URL_REGEX = re.compile(r"https?://(?:www\.|vm\.|vt\.)?tiktok\.com\S+", re.IGNORECASE)
TIKTOK_DOMAIN_REGEX = re.compile(r"(https?://)(?:www\.|vm\.|vt\.)?tiktok\.com", re.IGNORECASE)

# Instagram & Facebook: didownload beneran terus di-upload ulang sebagai file video
DOWNLOAD_URL_REGEX = re.compile(
    r"https?://(?:www\.)?(?:instagram\.com|facebook\.com|fb\.watch)\S+",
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


def find_tiktok_urls(content: str):
    return TIKTOK_URL_REGEX.findall(content)


def fix_tiktok_link(url: str) -> str:
    return TIKTOK_DOMAIN_REGEX.sub(r"\1tnktok.com", url)


def find_media_urls(content: str):
    """Link IG/FB doang yang didownload; TikTok ditangani terpisah lewat find_tiktok_urls."""
    return DOWNLOAD_URL_REGEX.findall(content)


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

def compute_ship_percentage(id1: int, id2: int, salt: str = "") -> int:
    """Persentase konsisten buat pasangan yang sama, biar gak random tiap dipanggil ulang.
    `salt` beda -> hasil semua pasangan berubah (dipake buat fitur reset)."""
    combined = "-".join(sorted([str(id1), str(id2)])) + f"::{salt}"
    digest = hashlib.md5(combined.encode()).hexdigest()
    return int(digest, 16) % 101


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


def _make_square_avatar(avatar_bytes: bytes, size: int, rotate_deg: float, border_color) -> Image.Image:
    """Avatar kotak dengan border, dirotasi dikit biar keliatan dinamis kayak trading card."""
    avatar = Image.open(io.BytesIO(avatar_bytes)).convert("RGB")
    avatar = ImageOps.fit(avatar, (size, size), method=Image.LANCZOS)

    bordered = Image.new("RGB", (size + 16, size + 16), border_color)
    bordered.paste(avatar, (8, 8))

    rotated = bordered.convert("RGBA").rotate(rotate_deg, expand=True, resample=Image.BICUBIC)
    return rotated


def _draw_starburst(draw: ImageDraw.ImageDraw, cx: int, cy: int, r_outer: int, r_inner: int, points: int, color):
    angle_step = 360 / (points * 2)
    coords = []
    for i in range(points * 2):
        r = r_outer if i % 2 == 0 else r_inner
        angle = math.radians(i * angle_step - 90)
        coords.append((cx + r * math.cos(angle), cy + r * math.sin(angle)))
    draw.polygon(coords, fill=color)


def _draw_crown(draw: ImageDraw.ImageDraw, cx: int, top_y: int, width: int, height: int, color):
    """Gambar mahkota manual (vector), bukan emoji, biar konsisten renderin di semua environment."""
    half_w = width // 2
    base_y = top_y + height
    points = [
        (cx - half_w, base_y),
        (cx - half_w, top_y + height * 0.45),
        (cx - half_w * 0.5, top_y + height * 0.75),
        (cx - half_w * 0.5, top_y),
        (cx, top_y + height * 0.4),
        (cx + half_w * 0.5, top_y),
        (cx + half_w * 0.5, top_y + height * 0.75),
        (cx + half_w, top_y + height * 0.45),
        (cx + half_w, base_y),
    ]
    draw.polygon(points, fill=color)
    draw.rectangle((cx - half_w, base_y, cx + half_w, base_y + height * 0.15), fill=color)


def build_ship_image(avatar1_bytes, avatar2_bytes, pct, name1="Player 1", name2="Player 2", *, caption=None):
    """Kartu kecocokan dengan langit malam dan meter sesuai persentase pasangan."""
    sky = Image.linear_gradient("L").resize((1200, 620))
    bg = ImageOps.colorize(sky, "#100f35", "#ae508d", mid="#402364")
    draw = ImageDraw.Draw(bg, "RGBA")
    rng = random.Random(21)
    for _ in range(270):
        x, y = rng.randrange(1200), rng.randrange(490)
        r = rng.choice([1, 1, 2])
        draw.ellipse((x-r, y-r, x+r, y+r), fill=(255, 230, 247, rng.randrange(60, 210)))
    for y, amplitude, phase, color in [(458, 48, 1, "#593172"), (476, 40, 4, "#361f54"),
                                       (492, 27, 2, "#1c153d")]:
        ridge = [(x, y + amplitude * math.sin(x/120 + phase)) for x in range(0, 1201, 4)]
        draw.polygon(ridge + [(1200,620), (0,620)], fill=color)
    for x, y, r in [(83,89,17),(404,144,13),(482,339,15),(775,117,19),
                    (710,363,12),(1092,98,13),(78,346,9),(1104,338,18)]:
        _draw_starburst(draw, x, y, r, r//3, 4, "#ffdfad")

    _card_text(draw, (600,63), "Seberapa Cocok?", 56, "#ffebed", 620, italic=True)
    for i, (cx, data, name, accent) in enumerate([
        (265, avatar1_bytes, name1, "#ffa8cd"), (935, avatar2_bytes, name2, "#c5afff")
    ]):
        for radius, width in [(149, 2), (139, 7)]:
            draw.ellipse((cx-radius, 248-radius, cx+radius, 248+radius), outline=accent, width=width)
        photo = _make_circle_avatar(data, 252)
        bg.paste(photo, (cx-126,122), photo)
        _card_text(draw, (cx,435), name, 38, "white", 404, fallback=f"Player {i+1}")

    heart_font = ImageFont.truetype(FONT_BOLD, 336)
    heart = Image.new("L", bg.size)
    ImageDraw.Draw(heart).text((600,269), "♥", font=heart_font, anchor="mm", fill=255)
    bg.paste("#ff489a", (0,0,1200,620), heart.filter(ImageFilter.GaussianBlur(36)))
    draw.text((600,269), "♥", font=heart_font, anchor="mm", fill="#a62060",
              stroke_width=6, stroke_fill="#ffbfd9")
    _card_text(draw, (600,245), f"{pct}%", 74, "white", 172)
    _draw_starburst(draw, 505, 183, 14, 5, 4, "white")

    draw.rounded_rectangle((150,497,1050,519), 11, fill="#4a3969")
    meter = Image.linear_gradient("L").rotate(90).resize((900,22))
    meter = ImageOps.colorize(meter, "#ffa5bf", "#bc9aff")
    mask = Image.new("L", meter.size)
    ImageDraw.Draw(mask).rounded_rectangle((0,0,899,21), 10, fill=255)
    if pct < 100:
        ImageDraw.Draw(mask).rectangle((pct*9,0,899,21), fill=0)
    bg.paste(meter, (150,497), mask)
    end = 150 + pct*9
    draw.ellipse((end-14,494,end+14,522), fill="white", outline="#ffa5ce", width=4)
    _card_text(draw, (600,565), caption or get_ship_caption(pct), 34, "#ffe5f1", 1080, italic=True)
    return _card_png(bg)


def _card_text(draw, at, text, size, color, width, *, italic=False, fallback=""):
    text = strip_emoji(unicodedata.normalize("NFKC", text)).replace("\ufe0f", "").strip() or fallback
    face = os.path.join(FONTS_DIR, "DejaVuSans-BoldOblique.ttf") if italic else FONT_BOLD
    while True:
        font = ImageFont.truetype(face, size)
        if draw.textlength(text, font=font) <= width:
            break
        if size <= 24:
            while text and draw.textlength(text + "…", font=font) > width:
                text = text[:-1]
            text += "…"
            break
        size -= 2
    draw.text(at, text, fill=color, font=font, anchor="mm")


def _card_png(image):
    buf = io.BytesIO()
    image.convert("RGB").save(buf, format="PNG")
    buf.seek(0)
    return buf


def build_vs_image(avatar1_bytes, avatar2_bytes, winner_side, score, caption,
                   name1="Player 1", name2="Player 2", big_match=False):
    ink, gold = "#090d21", "#ffdf47"
    bg = Image.new("RGB", (1200, 600), ink)
    draw = ImageDraw.Draw(bg, "RGBA")
    for right, (avatar, name, base, light) in enumerate([
        (avatar1_bytes, name1, "#183ec1", "#55daff"),
        (avatar2_bytes, name2, "#bb1647", "#ff8666"),
    ]):
        cx = 905 if right else 295
        won = winner_side == ("right" if right else "left")
        points = score if won else 100 - score
        panel = Image.new("RGB", (730, 520), base)
        p = ImageDraw.Draw(panel, "RGBA")
        for y in range(520):
            p.line((0, y, 730, y), fill=(5, 7, 32, int(215*(y/520)**2)))
        for x in range(-100, 1000, 140):
            p.polygon([(x,0),(x+70,0),(x-270,520),(x-340,520)], fill=(0,0,30,38))
            p.line((x+85,0,x-255,520), fill=(255,255,255,45), width=3)
        for y in range(5, 480, 16):
            r = 5 - y//100
            for x in range(0, 180, 16):
                p.ellipse((x-r,y-r,x+r,y+r), fill=(255,255,255,55))
        if right:
            panel = ImageOps.mirror(panel)
        mask = Image.new("L", panel.size)
        edge = [(0,0),(710,0),(480,520),(0,520)]
        ImageDraw.Draw(mask).polygon(edge, fill=255)
        bg.paste(panel, (470 if right else 0, 0), ImageOps.flip(ImageOps.mirror(mask)) if right else mask)
        ring = gold if won else light
        for radius, color in [(158, ink), (151, ring), (142, ink)]:
            draw.ellipse((cx-radius,184-radius,cx+radius,184+radius), fill=color)
        photo = _make_circle_avatar(avatar, 270)
        bg.paste(photo, (cx-135,49), photo)
        draw.polygon([(cx-115,302),(cx+130,302),(cx+110,354),(cx-135,354)], fill=ink)
        draw.polygon([(cx-110,298),(cx+125,298),(cx+105,348),(cx-130,348)], fill=ring)
        _card_text(draw, (cx,322), "MENANG" if won else "KALAH", 31, ink, 205, italic=True)
        _card_text(draw, (cx,392), name, 42, "white", 444, fallback=f"Player {right+1}")
        _card_text(draw, (cx,463), str(points), 68, ring, 188, italic=True)
        for direction in (-1, 1):
            for i in range(6):
                x = cx + direction*(105+i*18)
                draw.polygon([(x,449),(x+12,449),(x,477),(x-12,477)], fill=ring if i < 3 else (255,255,255,65))

    draw.polygon([(700,0),(747,0),(627,212),(704,212),(452,520),(566,282),(500,282)], fill=gold)
    font = ImageFont.truetype(os.path.join(FONTS_DIR, "DejaVuSans-BoldOblique.ttf"), 133)
    draw.text((587,245), "VS", font=font, anchor="mm", fill="white", stroke_width=10, stroke_fill=ink)
    if big_match:
        draw.polygon([(476,19),(742,19),(722,74),(456,74)], fill=ink)
        _card_text(draw, (600,46), "BIG MATCH", 31, gold, 235, italic=True)
    draw.rectangle((0,515,1200,600), fill=ink)
    _card_text(draw, (600,555), caption.upper(), 32, "white", 820, italic=True)
    for start, end, tint in [(0,165,"#55daff"),(1035,1200,"#ff8666")]:
        draw.rectangle((start,553,end,558), fill=tint)
    return _card_png(bg)


def build_jodoh_image(avatar1, avatar2, name1, name2, today):
    plum, berry = "#59294f", "#d43062"
    bg = Image.new("RGB", (1200, 680), "#fff2ed")
    draw = ImageDraw.Draw(bg, "RGBA")
    for x in range(0, 1200, 64):
        draw.rectangle((x,0,x+31,680), fill=(238,119,156,27))
    for y in range(0, 680, 64):
        draw.rectangle((0,y,1200,y+31), fill=(238,119,156,27))
    draw.rounded_rectangle((42,28,1158,652), radius=48, fill="#fff9f3", outline="#e9a7b8", width=3)
    _card_text(draw, (600,91), "Jodoh Hari Ini", 66, plum, 800, italic=True)
    for x, y, size in [(152,156,27),(226,98,15),(1016,115,26),(1081,182,13),
                       (130,489,18),(1060,495,23),(600,511,14),(600,186,14)]:
        _draw_starburst(draw, x, y, size, size//3, 4, "#efaa43")
    for i, (avatar, name, cx, angle, tape) in enumerate([
        (avatar1, name1, 363, 7, "#e7d6ff"), (avatar2, name2, 837, -7, "#ffbdc6")
    ]):
        card = Image.new("RGBA", (376,434))
        pen = ImageDraw.Draw(card)
        pen.rounded_rectangle((3,21,372,431), radius=12, fill="white", outline="#e9c8cb", width=3)
        photo = Image.open(io.BytesIO(avatar)).convert("RGBA")
        card.alpha_composite(ImageOps.fit(photo,(336,313),method=Image.LANCZOS), (20,38))
        _card_text(pen, (188,389), name, 35, plum, 330, fallback=f"Player {i+1}")
        pen.rectangle((116,0,260,47), fill=tape)
        for x in range(129,260,22):
            pen.line((x,0,x-10,47), fill="white", width=3)
        card = card.rotate(angle, expand=True, resample=Image.BICUBIC)
        pos = (cx-card.width//2, 355-card.height//2)
        shadow = card.getchannel("A").filter(ImageFilter.GaussianBlur(10)).point(lambda a: a//5)
        bg.paste(plum, (pos[0], pos[1]+10, pos[0]+card.width, pos[1]+10+card.height), shadow)
        bg.paste(card, pos, card)
    heart = ImageFont.truetype(FONT_BOLD, 175)
    for width, color in [(14,"#ed9dad"), (11,"white")]:
        draw.text((600,355), "♥", font=heart, anchor="mm", fill=berry, stroke_width=width, stroke_fill=color)
    _draw_starburst(draw, 568,327,13,4,4,"white")
    date = datetime.date.fromisoformat(today).strftime("%d • %m • %Y")
    _card_text(draw, (600,609), date + "   /   WIB", 25, berry, 480)
    return _card_png(bg)


# ====== VS BATTLE ======
VS_RESET_SECONDS = 5 * 60  # reset tiap 5 menit


def get_vs_period() -> int:
    """Bucket waktu 5 menitan, dipakai biar hasil !vs konsisten dalam 1 window lalu ganti tiap 5 menit."""
    return int(time.time() // VS_RESET_SECONDS)


def compute_vs_result(id1: int, id2: int, guild_id: int):
    """Konsisten per window 5 menit per pasangan per server. Return (winner_is_id1, score)."""
    period = get_vs_period()
    sorted_ids = sorted([id1, id2])
    combined = f"{sorted_ids[0]}-{sorted_ids[1]}::{guild_id}::{period}"
    digest = hashlib.md5(combined.encode()).hexdigest()
    num = int(digest, 16)

    winner_is_first_sorted = (num % 2 == 0)
    winner_id = sorted_ids[0] if winner_is_first_sorted else sorted_ids[1]
    score = 50 + (num % 51)  # 50-100
    return winner_id == id1, score


def _get_vs_record(cfg: dict, user_id: int) -> tuple:
    """Ambil (wins, losses) user dari config. Support format lama (cuma int = wins) buat backward-compat."""
    stats = cfg.get("vs_stats", {})
    entry = stats.get(str(user_id))
    if entry is None:
        return 0, 0
    if isinstance(entry, dict):
        return entry.get("wins", 0), entry.get("losses", 0)
    return entry, 0  # format lama: cuma nyimpen jumlah menang


def get_vs_record(guild_id: int, user_id: int) -> tuple:
    """Return (wins, losses) user di server ini."""
    cfg = get_guild_config(guild_id) or {}
    return _get_vs_record(cfg, user_id)


def record_vs_win(guild_id: int, id1: int, id2: int, winner_id: int) -> bool:
    """Tambah 1 menang buat pemenang & 1 kalah buat yang kalah, TAPI cuma sekali per pasangan per window 5 menit.
    Return True kalau beneran dicatat, False kalau udah pernah (anti-farming spam !vs)."""
    period = get_vs_period()
    pair_key = "-".join(str(x) for x in sorted([id1, id2]))
    loser_id = id2 if winner_id == id1 else id1

    cfg = get_guild_config(guild_id) or {}
    recorded = {pair: p for pair, p in cfg.get("vs_recorded", {}).items() if p == period}

    if recorded.get(pair_key) == period:
        return False  # pasangan ini udah battle & dicatat di window sekarang, skip biar gak numpuk

    stats = dict(cfg.get("vs_stats", {}))
    winner_wins, winner_losses = _get_vs_record(cfg, winner_id)
    loser_wins, loser_losses = _get_vs_record(cfg, loser_id)
    stats[str(winner_id)] = {"wins": winner_wins + 1, "losses": winner_losses}
    stats[str(loser_id)] = {"wins": loser_wins, "losses": loser_losses + 1}
    recorded[pair_key] = period

    set_guild_config(guild_id, vs_stats=stats, vs_recorded=recorded)
    return True


def get_vs_leaderboard(guild_id: int, limit: int = 10):
    """Return list (user_id, net_score, wins, losses) urut dari net score (wins - losses) tertinggi.
    limit=None buat return semua (dipakai buat cari rank user tertentu)."""
    cfg = get_guild_config(guild_id) or {}
    stats = cfg.get("vs_stats", {})
    rows = []
    for uid, _ in stats.items():
        wins, losses = _get_vs_record(cfg, int(uid))
        rows.append((int(uid), wins - losses, wins, losses))
    rows.sort(key=lambda row: row[1], reverse=True)
    return rows if limit is None else rows[:limit]


def get_vs_rank(guild_id: int, user_id: int) -> tuple:
    """Return (rank, total_participant) user ini di leaderboard vs server. rank None kalau belum pernah battle."""
    all_rows = get_vs_leaderboard(guild_id, limit=None)
    total = len(all_rows)
    for i, row in enumerate(all_rows):
        if row[0] == user_id:
            return i + 1, total
    return None, total


def is_big_match(guild_id: int, id1: int, id2: int) -> bool:
    """True kalau id1 & id2 adalah top 1 & top 2 di leaderboard vs server ini."""
    top2 = get_vs_leaderboard(guild_id, limit=2)
    if len(top2) < 2:
        return False
    top_ids = {top2[0][0], top2[1][0]}
    return {id1, id2} == top_ids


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


# ====== HELPER WAKTU (WIB) ======
def get_wib_today() -> str:
    """Tanggal hari ini di WIB (UTC+7), dipakai buat semua fitur yang reset harian.
    Biar hari ganti PAS jam 00:00 WIB, bukan ikut jam server (UTC)."""
    now_wib = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=7)
    return now_wib.date().isoformat()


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
    "Hari ini cocok buat nagih utang, siapa tau ada yang lupa.",
    "Kuota internetmu bakal habis di saat paling gak enak.",
    "Ada yang bakal nanya 'masih di sana?' padahal jelas-jelas online.",
    "Hidupmu bakal baik-baik aja, minimal sampai jam makan siang.",
    "Waspada, hari ini rawan salah kirim chat ke grup yang salah.",
    "Charger HP kamu bakal ketuker sama punya orang, dan gak balik-balik.",
    "Ada notifikasi penting masuk, ternyata cuma iklan pinjol.",
    "Kamu bakal lupa satu hal penting hari ini, tapi santai aja, biasa juga lupa.",
    "Rencana healing hari ini berpotensi gagal karena laper duluan.",
    "Ada satu emoji yang bakal kamu pake berlebihan hari ini.",
    "Kans dapet diskon: tinggi. Kans keinget checkout: rendah.",
    "Hari ini kamu bakal ketawa sendiri liat chat lama, terus mendadak nyesek.",
    "Wifi tetangga bakal lebih setia sama kamu daripada providermu sendiri.",
    "Ada satu barang ilang hari ini, ternyata cuma keselip di kantong sendiri.",
    "Kemungkinan besar kamu bakal buka aplikasi cuma buat nutup lagi.",
    "Hari ini pas buat mikir keras, tapi ujungnya rebahan juga.",
    "Ada yang read doang chat kamu, tapi santai, mungkin dia lagi sibuk (denial).",
    "Semangat kerja hari ini setara dengan baterai HP 4%.",
    "Kans battle di !vs hari ini bakal lumayan seru, coba aja.",
    "Hari ini pas banget buat !wanted-in temen yang paling julid.",
]


def get_daily_fortune(user_id: int) -> str:
    today = get_wib_today()
    combined = f"{user_id}::{today}"
    digest = hashlib.md5(combined.encode()).hexdigest()
    index = int(digest, 16) % len(NASIB_LIST)
    return NASIB_LIST[index]


# ====== JODOH (random dari member server, ganti tiap hari) ======
def pick_daily_jodoh(user_id: int, guild_id: int, candidate_ids: list):
    """Pilih 1 kandidat, konsisten per hari per user per server."""
    if not candidate_ids:
        return None
    today = get_wib_today()
    combined = f"{user_id}::{guild_id}::{today}"
    digest = hashlib.md5(combined.encode()).hexdigest()
    index = int(digest, 16) % len(candidate_ids)
    return candidate_ids[index]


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
WANTED_MAX_REWARD = 2_500_000
WANTED_MIN_REWARD = 500
WANTED_NET_SCORE_CAP = 20  # net menang (wins - losses) buat capai reward maksimal


def compute_wanted_reward(guild_id: int, user_id: int) -> tuple:
    """Reward !wanted nyambung ke net score (wins - losses) di !vs. Return (reward, is_most_wanted).
    Deterministik dari catatan menang/kalah -> gak berubah kalau di-spam !wanted berkali-kali (no gacha),
    reward cuma naik kalau menang !vs lagi, dan TURUN kalau kalah !vs."""
    wins, losses = get_vs_record(guild_id, user_id)
    net_score = wins - losses
    net_clamped = max(0, min(net_score, WANTED_NET_SCORE_CAP))

    span = WANTED_MAX_REWARD - WANTED_MIN_REWARD
    reward = WANTED_MIN_REWARD + int(span * (net_clamped / WANTED_NET_SCORE_CAP))
    reward = (reward // 100) * 100  # dibulatin ke ratusan biar rapi diliat

    leaderboard = get_vs_leaderboard(guild_id, limit=1)
    is_most_wanted = bool(leaderboard) and leaderboard[0][0] == user_id and leaderboard[0][1] > 0
    if is_most_wanted:
        reward = WANTED_MAX_REWARD

    return max(reward, WANTED_MIN_REWARD), is_most_wanted


def _paper_vignette(W: int, H: int, base_color) -> Image.Image:
    """Kertas sepia dengan vignette gelap di pinggir biar berasa poster jadul yang lecek/lusuh."""
    bg = Image.new("RGB", (W, H), base_color)
    vignette = Image.new("L", (W, H), 0)
    vdraw = ImageDraw.Draw(vignette)
    vdraw.ellipse((-W * 0.25, -H * 0.25, W * 1.25, H * 1.25), fill=255)
    vignette = vignette.filter(ImageFilter.GaussianBlur(80))
    dark = Image.new("RGB", (W, H), (60, 40, 20))
    return Image.composite(bg, dark, vignette)


def _arena_panel(height, title, subtitle):
    image = Image.new("RGB", (1100, height), "#0b1026")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0,0,1100,112), fill="#2347bd")
    for x in range(500, 1250, 85):
        draw.polygon([(x,0),(x+50,0),(x-25,112),(x-75,112)], fill="#3057d1")
    draw.polygon([(757,0),(1100,0),(1100,112),(676,112)], fill="#163293")
    draw.polygon([(750,0),(767,0),(686,112),(669,112)], fill="#ffdc54")
    _card_text(draw, (323,54), title, 54, "white", 595, italic=True)
    _card_text(draw, (901,55), subtitle, 32, "#fff3b2", 330)
    return image, draw


def build_league_card(rows, total, comment):
    height = 306 + len(rows)*70
    image, draw = _arena_panel(height, "KLASEMEN VS", f"{total} PESERTA")
    columns = (85, 343, 626, 793, 981)
    for cx, title in zip(columns, ("POS", "PEMAIN", "MENANG", "KALAH", "SELISIH")):
        _card_text(draw, (cx,152), title, 23, "#a1b0d6", 152)
    for i, (name, net, wins, losses) in enumerate(rows):
        y = 220 + i*70
        color = ("#ffda59", "#cedefa", "#ffa772")[i] if i < 3 else "#8798c5"
        draw.rounded_rectangle((28,y-31,1072,y+31), 10, fill="#34304a" if not i else "#171f3d")
        draw.rounded_rectangle((42,y-24,128,y+24), 8, fill=color)
        _card_text(draw, (85,y), str(i+1), 30, "#10152e", 78)
        _card_text(draw, (343,y), name, 31, "white", 388, fallback=f"Pemain {i+1}")
        for cx, value, tint in zip(columns[2:], (str(wins), str(losses), f"{net:+d}"),
                                   ("#70e3ff", "#ff96aa", color)):
            _card_text(draw, (cx,y), value, 30, tint, 145)
    _card_text(draw, (550,height-78), comment, 29, "#ffda59", 1020, italic=True)
    _card_text(draw, (550,height-33), "Peringkat berdasarkan selisih menang dan kalah  •  !vsstats @user",
               22, "#b7c4e6", 1040)
    return _card_png(image)


def build_profile_card(avatar, name, rank, total, wins, losses, comment):
    image, draw = _arena_panel(534, "REKOR DUEL", f"#{rank}  /  {total}")
    games = wins + losses
    rate = wins / max(1, games)
    draw.ellipse((53,153,321,421), outline="#ffda59" if rank <= 3 else "#59d9ff", width=7)
    photo = _make_circle_avatar(avatar, 240)
    image.paste(photo, (67,167), photo)
    _card_text(draw, (699,165), name, 44, "white", 704, fallback=f"Pemain #{rank}")
    for i, (label, value, tint) in enumerate([
        ("DUEL", str(games), "white"), ("MENANG", str(wins), "#70e3ff"),
        ("KALAH", str(losses), "#ff96aa"), ("SELISIH", f"{wins-losses:+d}", "#ffda59")
    ]):
        x = 435 + 176*i
        draw.rounded_rectangle((x-82,213,x+82,326), 14, fill="#1b2649")
        _card_text(draw, (x,244), label, 22, "#bdc9ef", 150)
        _card_text(draw, (x,290), value, 39, tint, 150)
    _card_text(draw, (699,368), f"Persentase menang   {rate:.1%}", 29, "white", 680)
    draw.rectangle((355,400,1042,419), fill="#ff829e")
    if wins:
        draw.rectangle((355,400,354+max(1, round(688*rate)),419), fill="#70e3ff")
    _card_text(draw, (550,481), comment, 32, "#ffda59", 1020, italic=True)
    return _card_png(image)


def build_wanted_poster(avatar_bytes, name, reward, is_most_wanted=False, wins=0,
                        losses=0, rank=None, total_participants=0, comment=""):
    ink, red = "#422319", "#962f22"
    bg = _paper_vignette(840, 1060, (246, 216, 159))
    grain = Image.effect_noise(bg.size, 42).convert("RGB")
    bg = Image.blend(bg, grain, 0.09)
    draw = ImageDraw.Draw(bg)
    for pad, width in [(22,6),(34,2)]:
        draw.rectangle((pad,pad,840-pad,1060-pad), outline=ink, width=width)
    for x in (88,752):
        _draw_starburst(draw, x, 105, 37, 16, 5, red)
        for y in range(285,630,78):
            _draw_starburst(draw, x, y, 16, 7, 4, ink)
    _card_text(draw, (420,100), "WANTED", 105, ink, 580)
    draw.rectangle((52,172,788,222), fill=red if is_most_wanted else ink)
    status = "BURONAN UTAMA" if is_most_wanted else "DICARI DI ARENA VS"
    _card_text(draw, (420,195), status, 31, "#ffe9b6", 700)
    photo = ImageOps.fit(Image.open(io.BytesIO(avatar_bytes)).convert("L"), (424,424), method=Image.LANCZOS)
    photo = ImageOps.colorize(photo, "#29191a", "#ffedbf", mid="#b27c54")
    draw.rectangle((197,237,643,683), outline=ink, width=6)
    bg.paste(photo, (208,248))
    if rank is not None:
        badge = Image.new("RGBA", (226,90))
        pen = ImageDraw.Draw(badge)
        pen.rounded_rectangle((2,2,223,87), 9, fill="#fae1af", outline=red, width=6)
        _card_text(pen, (113,44), f"#{rank} / {total_participants}", 35, red, 205)
        badge = badge.rotate(-12, expand=True, resample=Image.BICUBIC)
        bg.paste(badge, (551,235), badge)
    _card_text(draw, (420,729), name.upper(), 55, ink, 718, fallback="MISTERIUS")
    draw.line((65,773,775,773), fill=ink, width=3)
    rupiah = f"Rp {reward:,}".replace(",", ".")
    _card_text(draw, (420,825), f"HADIAH   {rupiah}", 51, red, 725)
    draw.line((65,870,775,870), fill=ink, width=3)
    record = (f"{wins} menang   •   {losses} kalah   •   Selisih {wins-losses:+d}"
              if rank is not None else "Belum pernah duel")
    _card_text(draw, (420,911), record, 29, ink, 718)
    lines = _wrap_text(draw, comment, ImageFont.truetype(FONT_BOLD, 26), 690)
    for i, line in enumerate(lines):
        _card_text(draw, (420,977 + (2*i-len(lines)+1)*16), line, 26, red, 733, italic=True)
    return _card_png(bg)


# ====== ROASTING ======
ROASTING_LIST = [
    "Muka lu kayak password WiFi tetangga: gak ada yang mau tahu.",
    "Lu bukan NPC, NPC masih punya fungsi.",
    "Kalau otak lu dijual kiloan, tukang loak juga mikir dua kali.",
    "Lu kalau jadi jawaban ujian, dosen mungkin nanya balik.",
    "Bahkan Google kalau lihat history lu mungkin nyaranin terapi.",
    "Lu punya muka yang cocok buat jadi blur background.",
    "Kalau ketampanan adalah aset, lu masuk kategori liabilitas.",
    "Lu bukan jelek, cuma desainnya terlalu berani.",
    "Muka lu kayak hasil render yang belum selesai.",
    "Kalau Tuhan kasih kesempatan kedua, mungkin Dia juga akan mempertimbangkan refund.",
    "Lu bukti bahwa evolusi kadang cuma coba-coba.",
    "Lu bukan gagal berkembang, lu kayaknya gak pernah install update.",
    "Kalau otak adalah hardware, punya lu masih mode demo.",
    "Lu punya dua sel otak dan keduanya sedang konflik internal.",
    "Otak lu gak kosong, cuma isinya tidak relevan.",
    "Lu punya processing power kalkulator, tapi confidence supercomputer.",
    "Lu kalau mikir terlalu keras mungkin Windows-nya blue screen.",
    "Kalau IQ bisa ditransfer, lu tetap minta tutorial.",
    "Lu bukan lemot, lu cuma loading dengan resolusi 144p.",
    "Bahkan buffering punya progress yang lebih jelas daripada hidup lu.",
    
    "Lu kalau ngomong orang harus mikir dulu: ini manusia atau side quest?",
    "Lu punya aura orang yang kalau ditanya 'apa kabar?' jawabannya bikin suasana makin buruk.",
    "Kalau kehadiran lu adalah hadiah, gue minta struknya.",
    "Lu bukan red flag, lu papan reklame peringatan bencana.",
    "Lu punya personality kayak Terms & Conditions: panjang, membingungkan, dan semua orang skip.",
    "Lu kalau masuk ruangan bukan membawa energi, tapi mengurangi oksigen.",
    "Lu bukan mood breaker, lu mood destroyer.",
    "Kalau awkwardness bisa menghasilkan listrik, lu bisa menerangi satu kota.",
    "Lu bisa bikin suasana nyaman jadi kayak interview kerja.",
    "Lu punya kemampuan sosial seperti printer kantor: ada saat dibutuhkan, error saat penting.",
    
    "Lu kalau jadi teman, konsepnya lebih cocok trial version.",
    "Persahabatan sama lu terasa seperti subscription yang lupa dibatalkan.",
    "Gue gak bilang lu gak berguna, cuma fitur bergunanya belum ditemukan.",
    "Lu adalah bukti bahwa quantity teman gak selalu berarti quality.",
    "Kalau circle ini punya standar minimum, lu masuk lewat celah.",
    "Lu bukan bagian dari circle, lu bug yang belum di-patch.",
    "Kalau kita semua karakter utama, lu bagian loading screen.",
    "Lu cocok jadi teman cadangan kalau semua orang lain lagi unavailable.",
    "Kalau ada tombol 'skip interaction', semua orang bakal pencet.",
    
    "Lu punya muka orang yang kalau jadi foto KTP, petugasnya minta ulang.",
    "Kamera depan HP lu mungkin punya trauma.",
    "Face ID lu bukan gagal mengenali muka, dia cuma denial.",
    "Lu gak photogenic. Kamera cuma jujur.",
    "Filter bukan memperbaiki muka lu, cuma memperpanjang proses penipuan.",
    "Kalau foto lu buram, itu bukan kamera jelek. Kamera sedang menjaga privasi publik.",
    "Lu cocok jadi contoh kenapa manusia gak boleh dinilai dari cover.",
    "Lu punya wajah yang bikin algoritma face recognition minta resign.",
    
    "Lu kalau punya fans, kemungkinan besar mereka sedang menjalani hukuman.",
    "Satu-satunya audience setia lu adalah orang yang belum tahu cara mute.",
    "Kalau popularitas adalah mata uang, lu masih barter.",
    "Lu bukan underrated, memang gak ada yang rate.",
    "Lu bukan kurang dihargai. Market-nya memang gak ada.",
    "Lu punya haters? Congratulations, akhirnya ada yang memperhatikan.",
    "Bahkan haters lu mungkin lama-lama capek.",
    
    "Lu kalau flirting bukan bikin deg-degan, bikin orang mikir ulang.",
    "Rizz lu bukan negative, sudah masuk utang.",
    "Kalau flirting adalah skill, lu masih baca tutorial.",
    "Lu bukan hopeless romantic, lu hopeless.",
    "Lu kalau dapat nomor orang langsung bikin skenario pernikahan di kepala.",
    "Lu bisa jatuh cinta cuma gara-gara dibales 'wkwk'.",
    "Standar lu rendah sampai bare minimum terlihat seperti soulmate.",
    "Lu bukan red flag magnet, lu red flag enthusiast.",
    "Lu punya taste pasangan yang konsisten: selalu salah.",
    "Kriteria pasangan lu tinggi, kemampuan mempertahankan hubungan rendah.",
    
    "Lu kalau ditolak bukan move on, tapi update playlist.",
    "Lu gak healing, lu cuma mengganti wallpaper sambil mendengarkan lagu sedih.",
    "Playlist galau lu sudah lebih stabil daripada hubunganmu.",
    "Lu bilang 'udah biasa' tapi lagunya makin sedih.",
    "Lu gak punya emotional baggage, lu punya satu koper penuh dan masih overweight.",
    "Lu kalau patah hati gak cari solusi, cari lagu.",
    "Spotify Wrapped lu mungkin butuh therapist.",
    
    "Lu punya lebih banyak alasan daripada prestasi.",
    "CV lu kalau jujur cuma satu halaman kosong.",
    "Lu bukan underqualified, lu overconfident.",
    "Lu punya confidence seorang CEO dan skill seorang intern hari pertama.",
    "Kalau incompetence punya leaderboard, lu speedrun top 1.",
    "Lu kalau dikasih tugas sederhana bisa menemukan cara untuk membuatnya jadi proyek nasional.",
    "Tugas tiga langkah bisa lu ubah jadi debugging tiga hari.",
    "Lu bukan problem solver, lu problem multiplier.",
    "Lu gak menyelesaikan masalah. Lu memberi masalah itu sequel.",
    "Lu punya bakat mengubah solusi menjadi masalah baru.",
    
    "Deadline bukan bikin lu panik. Lu memang lahir dalam keadaan panik.",
    "Lu gak kerja under pressure, lu kerja ketika pressure sudah mengancam nyawa.",
    "Kalau deadline besok, lu baru buka file hari ini sambil bilang 'masih aman'.",
    "Lu menganggap H-1 sebagai H-0.",
    "Waktu dua minggu lu pakai untuk mempersiapkan dua jam terakhir.",
    "Kalau menunda bisa jadi pekerjaan, lu sudah punya jabatan.",
    "Lu bukan procrastinator, lu time waster profesional.",
    
    "Lu buka laptop buat tugas, lima menit kemudian Steam, Discord, Spotify, YouTube. Multitasking? Enggak. Menghindar.",
    "RAM laptop lu lebih produktif daripada otak lu.",
    "Laptop lu kipasnya kerja keras karena harus menopang keputusanmu.",
    "HP lu panas bukan karena dipakai, tapi karena malu punya owner kayak lu.",
    "Battery health turun setiap kali lu bilang 'cuma lima menit'.",
    
    "Lu punya 47 tab browser karena bahkan lu sendiri gak tahu mana yang penting.",
    "Folder Downloads lu isinya bukti bahwa lu punya niat, bukan hasil.",
    "File FINAL_FIX_FIX_BENERAN_FINAL lu sudah lebih banyak daripada pencapaian.",
    "Lu bikin backup karena sadar kesalahanmu akan terulang.",
    "GitHub lu penuh repository yang lebih banyak dead daripada alive.",
    "Commit terakhir lu biasanya 'final', lalu ada 14 commit setelahnya.",
    
    "Lu kalau online gak dicari, kalau offline gak dicari juga.",
    "Kehadiran lu tidak wajib, ketidakhadiran lu juga tidak terasa.",
    "Kalau lu menghilang seminggu, yang berubah cuma jumlah orang di server.",
    "Lu bukan center of attention, lu loading icon di pojokan.",
    "Lu merasa semua orang memperhatikan lu. Bro, orang lain juga punya masalah.",
    "Lu kira mereka ngomongin lu. Mereka bahkan lupa nama lu.",
    
    "Lu kalau ngomong 'gue punya rahasia' semua orang sebenarnya berharap rahasianya tentang lu gak penting.",
    "Lu punya aura orang yang dikasih rahasia lalu lima menit kemudian bilang 'eh tapi jangan bilang siapa-siapa'.",
    "Kalau gosip adalah olahraga, lu atlet. Kalau menjaga rahasia, lu cedera.",
    
    "Lu kalau debat gak menang, cuma bikin lawan capek.",
    "Argumentasi lu kayak WiFi publik: konek, tapi gak ada isinya.",
    "Lu punya confidence untuk ngomong salah dengan volume yang benar.",
    "Lu bisa salah dengan sangat meyakinkan sampai orang lain hampir ikut salah.",
    "Kalau salah adalah seni, lu sudah punya galeri.",
    "Lu kalau bilang 'percaya gue', orang langsung mulai mencari jalan keluar.",
    
    "Lu punya moral compass, tapi baterainya 2%.",
    "Prinsip lu kuat sampai ada keuntungan pribadi.",
    "Lu sangat idealis kalau bukan lu yang rugi.",
    "Lu punya standar moral yang fleksibel seperti karet gelang.",
    
    "Lu suka bilang 'gue gak peduli' dengan energi orang yang peduli sampai ke detail metadata.",
    "Lu bilang gak stalking, cuma melakukan background check tanpa izin.",
    "Lu bukan penasaran, lu investigasi kriminal tanpa surat tugas.",
    "Lu tahu terlalu banyak tentang orang yang katanya gak lu pedulikan.",
    "Lu bilang 'cuma kebetulan lihat' setelah scroll sampai postingan tahun 2019.",
    
    "Lu punya screen time yang cukup untuk membuktikan bahwa lu sebenarnya punya waktu.",
    "Lu bilang gak ada waktu sambil menghabiskan empat jam scrolling.",
    "TikTok bukan aplikasi buat lu, itu tempat tinggal.",
    "Lu gak scroll FYP, lu menjalani kehidupan kedua di sana.",
    "Kalau scrolling bisa masuk CV, lu sudah senior.",
    
    "Lu bilang mau tidur jam 10, jam 2 masih online. Bahkan insomnia punya batas profesional.",
    "Jam tidur lu bukan jadwal, itu rumor.",
    "Lu bangun siang bukan karena kurang tidur, tapi karena tubuh lu sudah menyerah.",
    "Alarm lu sudah gak bunyi buat membangunkan, cuma buat memenuhi kontrak.",
    
    "Lu punya 24 jam sehari dan somehow semuanya habis tanpa bukti.",
    "Sehari penuh berlalu dan kontribusi terbesar lu adalah view story orang.",
    "Lu bukan buang waktu. Lu melemparkannya dengan penuh dedikasi.",
    "Kalau waktu adalah uang, lu sudah bangkrut secara spiritual.",
    
    "Lu kalau main game kalah langsung menyalahkan teammate. Statistik gak ikut membela lu.",
    "Skill issue lu sudah punya lore.",
    "Lu bukan carry, lu emotional baggage tim.",
    "Teammate lu bukan beban. Mereka cuma belum tahu kalau beban sebenarnya sudah join dari awal.",
    "Lu main ranked bukan buat menang, tapi buat menguji batas kesabaran.",
    "Kalau elo bisa mencerminkan mental, rank lu sudah masuk neraka.",
    
    "Lu kalau bilang 'last game', semua orang tahu itu kebohongan.",
    "Satu game lagi katanya. Burung sudah bangun, lu masih queue.",
    "Lu tidur setelah menang karena puas. Lu tidur setelah kalah karena mau balas dendam. Intinya tidur selalu kalah.",
    
    "Lu bukan bad luck. RNG cuma tahu siapa yang layak dikasih kesempatan.",
    "Kalau keberuntungan memilih orang, dia swipe left waktu lihat profil lu.",
    "Luck lu seperti saldo rekening: muncul sebentar lalu hilang tanpa penjelasan.",
    
    "Lu kalau dikasih kesempatan emas mungkin nanya 'bisa ditukar warna lain gak?'",
    "Kesempatan datang ke pintu lu, lalu pulang karena lu bilang 'nanti'.",
    "Lu punya timing yang luar biasa. Selalu salah.",
    "Lu bisa datang terlambat bahkan ke masalah yang lu buat sendiri.",
    
    "Lu bukan chaos. Chaos masih punya struktur.",
    "Hidup lu bukan roller coaster, cuma kendaraan tanpa rem.",
    "Plot hidup lu bukan complicated, penulisnya cuma kehilangan draft.",
    "Kalau hidup lu film, genre-nya documentary karena gak ada yang percaya ini scripted.",
    "Kalau hidup lu game, tutorialnya sudah selesai tapi lu masih nanya tombol mana buat jalan.",
    "Lu bukan side character. Side character masih punya kontribusi.",
    
    "Lu punya aura 'gue tahu yang gue lakukan' tepat sebelum sesuatu meledak.",
    "Kalimat 'tenang, gue ngerti' dari lu biasanya opening bencana.",
    "Kalau lu bilang 'gampang', semua orang mulai berdoa.",
    "Lu punya bakat membuat hal mudah menjadi kasus nasional.",
    
    "Lu kalau jadi aplikasi pasti rating 2.1 dengan komentar 'potential but buggy'.",
    "Lu bukan software bug. Lu fitur.",
    "Masalahnya bukan sistemnya. User-nya memang lu.",
    "Kalau hidup lu open source, maintainer-nya sudah archived.",
    "Lu butuh patch note, bukan nasihat.",
    "Versi terbaru lu masih punya bug yang sama sejak release.",
    
    "Lu punya potensi besar. Sayangnya cuma besar di kalimat pembuka.",
    "Lu bukan unfinished project, lu abandoned project.",
    "Ide lu keren. Eksekusinya seperti ditulis oleh orang lain.",
    "Lu punya roadmap panjang, tapi repository-nya kosong.",
    
    "Lu kalau jadi produk, orang minta refund bukan karena rusak, tapi karena ekspektasinya terlalu tinggi.",
    "Lu bukan limited edition. Stoknya banyak, cuma gak laku.",
    "Lu bukan premium version, lu free trial yang lupa expired.",
    "Lu bukan rare item. Lu common drop.",
    "Lu punya value, cuma market-nya belum ditemukan.",
    
    "Lu kalau bercermin bukan introspeksi, itu quality control.",
    "Cermin lu setiap pagi mungkin butuh mental preparation.",
    "Bahkan kamera depan punya batas kesabaran.",
    "Lu bukan ugly, lu cuma aggressively average.",
    "Muka lu gak bikin orang takut. Cuma bikin mereka gak yakin.",
    
    "Lu kalau jadi villain, backstory-nya lebih sedih daripada kejahatannya.",
    "Lu bukan villain, lu terlalu gak kompeten buat jadi ancaman.",
    "Kalau dunia mau kiamat, lu mungkin masih nanya 'jam berapa?'",
    "Zombie apocalypse pun mungkin nge-skip lu karena gak ada daging yang worth it.",
    "Kalau alien datang dan melihat hidup lu, mereka mungkin balikin bumi sambil bilang 'gak jadi'.",
    
    "Lu bukan useless. Lu berguna sebagai contoh.",
    "Lu bukan warning sign. Lu sudah tutorial keselamatan.",
    "Lu bukan contoh buruk. Lu contoh lengkap.",
    "Kalau ada buku '101 Kesalahan yang Harus Dihindari', foto lu ada di cover.",
    "Lu adalah studi kasus yang seharusnya tidak diulang.",
    "Waspada Hewan buas",
    
    "Lu gak perlu di-roast. Riwayat hidup lu sudah menyediakan materinya.",
    "Gue mau nge-roast lu, tapi takut bahan bakarnya habis.",
    "Masalahnya kalau roasting lu terlalu panjang, kita malah bikin dokumenter.",
    "Lu terlalu gampang di-roast sampai rasanya kayak bullying terhadap target yang tidak melawan.",
    "Roasting lu bukan tantangan. Itu administrative task.",
    "Lu adalah satu-satunya orang yang bisa bikin roast terasa seperti laporan audit.",
    "Gue gak takut roast lu balik. Gue takut lu butuh waktu tiga hari buat ngerti punchline-nya.",
    "Kalau kebodohan bisa diwariskan, keluarga lu punya warisan budaya yang kuat.",
    "Lu bukan clown, clown masih dibayar buat menghibur orang.",
    "Kalau ketidakbergunaan punya mascot, kemungkinan besar mukanya mirip lu.",
    "Bau orang belum imo",
]


def get_roast(target_id: int) -> str:
    """Random tiap kali dipanggil, gak konsisten per hari lagi (reset tiap command dijalankan)."""
    return random.choice(ROASTING_LIST)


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
    # romance (dikit aja, jangan monoton)
    "Terjebak di Lift Bersama {b}: Kisah Cinta {a} yang Tak Terduga",
    "CEO Toxic {b} dan Sekretaris Polos {a}",
    "Dijodohkan Paksa: {a} Harus Menikahi {b} demi Warisan Keluarga",
    "Bad Boy {b} Ternyata Menyukai {a} Sejak SMA",
    # comedy/absurd
    "{a} dan {b} Kena Tilang Bareng Gara-Gara Lupa Bawa SIM",
    "Salah Masuk Grup WA: {a} Ketauan Julidin {b} Sendiri",
    "{a} Ngutang ke {b} Seumur Hidup Gara-Gara Kalah Taruhan Bola",
    "Petualangan {a} dan {b} Nyari Colokan di Mall Pas Mati Lampu",
    "{a} Kena Prank {b} Pas Lagi Video Call Sama Gebetan",
    "Kasus Misterius: Siapa yang Ngabisin Snack {a} di Kulkas Kantor? Tersangka Utama: {b}",
    # action/horror/mystery
    "{a} dan {b} Terjebak di Rumah Hantu Pas Study Tour",
    "Misi Rahasia: {a} dan {b} Diam-Diam Jadi Agen Mata-Mata Kompleks",
    "{a} Dikejar Debt Collector, {b} Malah Sibuk Rekam buat Konten",
    "Detektif {a} Menyelidiki Kasus Hilangnya Charger {b}",
    "{a} dan {b} Selamat dari Zombie Apocalypse Modal Sepeda Ontel",
    # slice of life absurd
    "{a} Nekat War Diskon Jam 3 Pagi, {b} Cuma Bisa Nonton",
    "Drama Kosan: {a} dan {b} Rebutan Kamar Mandi Tiap Pagi",
    "{a} Jadi Admin Grup Julid, {b} Korban Pertamanya",
    "Rahasia Dapur: {a} Ternyata Diam-Diam Belajar Masak buat {b}",
    "{a} dan {b} Nyasar Pas Healing ke Gunung, Sinyal Ilang Total",
]
FANFIC_TAGS = [
    "[ANGST]", "[FLUFF]", "[COMEDY]", "[DRAMA]", "[SLOW BURN]",
    "[HAPPY ENDING]", "[PLOT TWIST]", "[ACTION]", "[HORROR]", "[MYSTERY]", "[CRACK FIC]",
]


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
    "{name} punya sertifikat gak resmi sebagai juara bertahan war diskon tengah malam.",
    "Konon {name} bisa buka 47 tab browser tanpa laptop nge-lag, ajaib.",
    "{name} pernah tercatat ketiduran pas lagi ngomong sendiri di video call.",
    "Menurut legenda warkop, {name} adalah pelanggan setia meja pojok sejak SMP.",
    "{name} punya kekuatan super: bisa telat padahal udah siap dari sejam lalu.",
    "Ilmuwan menyebut {name} sebagai spesies langka: bangun pagi tanpa alarm.",
    "{name} diduga kuat adalah admin anonim grup gosip sekolah dulu.",
    "Konon {name} hafal semua playlist Spotify-nya sendiri di luar kepala.",
    "{name} tercatat sebagai orang yang paling jago bikin alasan telat kreatif.",
    "Menurut warga sekitar, {name} adalah pelanggan tetap ojol tengah malam.",
    "{name} dipercaya bisa nebak isi kulkas orang cuma dari baunya doang.",
    "Rumor beredar {name} punya PhD tidak resmi di bidang rebahan produktif.",
    "{name} pernah menang debat sama diri sendiri dan tetap kalah juga.",
    "Kabarnya {name} bisa nyanyi full lirik lagu tapi lupa nama penyanyinya.",
    "{name} punya rekam jejak gak pernah nonton film sampai abis tanpa ketiduran.",
]


def generate_fakta(target_id: int) -> str:
    """Konsisten per hari (WIB) per orang, biar gak beda-beda tiap kali dipanggil dalam sehari."""
    today = get_wib_today()
    digest = hashlib.md5(f"{target_id}::fakta::{today}".encode()).hexdigest()
    index = int(digest, 16) % len(FAKTA_TEMPLATES)
    return FAKTA_TEMPLATES[index]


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
    today = get_wib_today()
    digest = hashlib.md5(f"{guild_id}::{today}".encode()).hexdigest()
    return tracks[int(digest, 16) % len(tracks)]


async def fetch_cover_art(name: str, artist: str):
    """Last.fm chart API sering ngebalikin placeholder generik (bintang putih),
    jadi ambil cover art asli dari iTunes Search API (gratis, gak perlu API key)."""
    params = {"term": f"{artist} {name}", "entity": "song", "limit": 1}
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get("https://itunes.apple.com/search", params=params) as resp:
                data = await resp.json()
        results = data.get("results", [])
        if results:
            art_url = results[0].get("artworkUrl100", "")
            if art_url:
                return art_url.replace("100x100bb", "600x600bb")
    except Exception as e:
        print(f"[sotd] Gagal ambil cover art: {e}")
    return None


def build_sotd_embed(track: dict) -> discord.Embed:
    embed = discord.Embed(
        title="🎵 Song of the Day",
        description=f"**{track['name']}**\n{track['artist']}\n\n[Visit Song]({track['url']})",
        color=discord.Color.green(),
    )
    if track.get("cover"):
        embed.set_image(url=track["cover"])  # set_image (bukan thumbnail) biar tampil gede
    return embed


@tasks.loop(seconds=60)
async def sotd_task():
    now_wib = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=7)
    current_hm = now_wib.strftime("%H:%M")
    today_str = now_wib.date().isoformat()

    for guild_id_str, cfg in list(state.items()):
        if not isinstance(cfg, dict):
            continue  # skip key non-guild kayak "__reminders__"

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
                    track["cover"] = await fetch_cover_art(track["name"], track["artist"])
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

bot = commands.Bot(command_prefix="!", intents=intents, help_command=None)


# ====== STATE HELPERS ======
def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r") as f:
            return json.load(f)
    return {}


def save_state(state):
    temp = STATE_FILE + ".tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(state, f)
    os.replace(temp, STATE_FILE)


state = load_state()  # key: str(guild_id) -> dict, kecuali "__reminders__" -> list, "__afk__" -> dict


def get_reminders() -> list:
    return state.get("__reminders__", [])


def save_reminders(reminders: list):
    state["__reminders__"] = reminders
    save_state(state)


def add_reminder(user_id: int, channel_id: int, remind_at: float, message: str):
    reminders = get_reminders()
    reminder_id = uuid.uuid4().hex
    reminders.append({
        "id": reminder_id,
        "user_id": user_id,
        "channel_id": channel_id,
        "remind_at": remind_at,
        "message": message,
    })
    save_reminders(reminders)
    return reminder_id


def remove_reminder(reminder_id):
    save_reminders([r for r in get_reminders() if r["id"] != reminder_id])


# ====== AFK ======
def _afk_key(guild_id: int, user_id: int) -> str:
    return f"{guild_id}:{user_id}"


def get_afk_data() -> dict:
    return state.get("__afk__", {})


def save_afk_data(data: dict):
    state["__afk__"] = data
    save_state(state)


def set_afk(guild_id: int, user_id: int, reason: str):
    data = get_afk_data()
    data[_afk_key(guild_id, user_id)] = {"reason": reason, "since": time.time()}
    save_afk_data(data)


def get_afk(guild_id: int, user_id: int):
    return get_afk_data().get(_afk_key(guild_id, user_id))


def clear_afk(guild_id: int, user_id: int):
    data = get_afk_data()
    key = _afk_key(guild_id, user_id)
    if key in data:
        entry = data.pop(key)
        save_afk_data(data)
        return entry
    return None


def format_relative_time(since_ts: float) -> str:
    """Format durasi jadi teks relatif ala 'X menit lalu', 'X jam lalu', dst."""
    diff = int(time.time() - since_ts)
    if diff < 60:
        return "baru aja"
    minutes = diff // 60
    if minutes < 60:
        return f"{minutes} menit lalu"
    hours = minutes // 60
    if hours < 24:
        return f"{hours} jam lalu"
    days = hours // 24
    return f"{days} hari lalu"


DURATION_REGEX = re.compile(r"([0-9]{1,10})([smhd])")
DURATION_MULTIPLIER = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_duration(text: str):
    text = text.strip().lower()
    parts = DURATION_REGEX.findall(text)
    if not parts or "".join(n + unit for n, unit in parts) != text:
        return None
    seconds = sum(int(n) * DURATION_MULTIPLIER[unit] for n, unit in parts)
    return seconds if time.time() + seconds < 253402300800 else None


@tasks.loop(seconds=5)
async def reminder_task():
    now = time.time()
    for r in list(get_reminders()):
        if r.get("retry_at", r["remind_at"]) > now or r not in get_reminders():
            continue
        content = f"⏰ Reminder buat <@{r['user_id']}>: {r['message']}"
        mentions = discord.AllowedMentions(everyone=False, roles=False,
                                           users=[discord.Object(id=r["user_id"])])
        try:
            channel = bot.get_channel(r["channel_id"])
            if channel is None:
                channel = await bot.fetch_user(r["user_id"])
                if r not in get_reminders():
                    continue
            await channel.send(content, allowed_mentions=mentions)
        except Exception as e:
            print(f"[reminder] Gagal kirim reminder: {e}")
            r["attempts"] = min(8, r.get("attempts", 0) + 1)
            r["retry_at"] = time.time() + min(3600, 30 * 2 ** (r["attempts"] - 1))
            save_state(state)
        else:
            remove_reminder(r["id"])


@reminder_task.before_loop
async def before_reminder_task():
    await bot.wait_until_ready()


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
            "vs_stats": {},  # {user_id_str: {"wins": int, "losses": int}}, dipakai buat leaderboard & bounty !wanted
            "vs_recorded": {},  # {"id1-id2": period_terakhir_dicatat}, anti-farming spam !vs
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

    if not reminder_task.is_running():
        reminder_task.start()

    try:
        synced = await bot.tree.sync()
        print(f"Slash commands synced: {len(synced)} command(s)")
    except Exception as e:
        print(f"Gagal sync slash commands: {e}")


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        return

    cfg = get_guild_config(message.guild.id) or {}

    # ====== AFK: balik lagi ngetik -> auto clear status AFK ======
    own_afk = get_afk(message.guild.id, message.author.id)
    if own_afk:
        clear_afk(message.guild.id, message.author.id)
        duration = format_relative_time(own_afk["since"])
        try:
            await message.channel.send(
                f"👋 Welcome back, {message.author.mention}! Kamu udah AFK sejak **{duration}**.",
                delete_after=10,
            )
        except discord.HTTPException:
            pass

    # ====== AFK: ada yang di-mention/reply ke orang yang lagi AFK ======
    afk_targets = list(message.mentions)
    if message.reference and message.reference.resolved and isinstance(message.reference.resolved, discord.Message):
        replied_author = message.reference.resolved.author
        if replied_author not in afk_targets:
            afk_targets.append(replied_author)

    notified = set()
    for target in afk_targets:
        if target.bot or target.id == message.author.id or target.id in notified:
            continue
        target_afk = get_afk(message.guild.id, target.id)
        if target_afk:
            notified.add(target.id)
            duration = format_relative_time(target_afk["since"])
            reason = target_afk.get("reason") or "AFK"
            try:
                await message.channel.send(f"💤 {target.mention} sedang AFK: **{reason}** — {duration}")
            except discord.HTTPException:
                pass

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
        # TikTok: cukup fix domain-nya, biar Discord auto-embed sendiri (gak didownload)
        tiktok_urls = find_tiktok_urls(message.content)
        if tiktok_urls:
            fixed_links = "\n".join(fix_tiktok_link(u) for u in tiktok_urls)
            try:
                await message.channel.send(
                    f"{message.author.display_name}\n{fixed_links}"
                )
                await message.edit(suppress=True)
            except discord.HTTPException:
                pass

        # Instagram & Facebook: didownload beneran, di-upload ulang sebagai file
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


@bot.hybrid_command()
@commands.has_permissions(manage_guild=True)
async def settrap(ctx, channel: discord.TextChannel = None):
    """Set channel ini (atau channel yang di-mention) sebagai trap channel untuk server ini."""
    target = channel or ctx.channel
    set_guild_config(ctx.guild.id, trap_channel_id=target.id)
    await ctx.send(f"✅ Trap channel di-set ke {target.mention} untuk server ini.")
    await ensure_pinned_warning(target, ctx.guild.id)


@bot.hybrid_command()
@commands.has_permissions(manage_guild=True)
async def setlogchannel(ctx, channel: discord.TextChannel = None):
    """Set channel log untuk notifikasi tiap ada yang kena trap."""
    target = channel or ctx.channel
    set_guild_config(ctx.guild.id, log_channel_id=target.id)
    await ctx.send(f"✅ Log channel di-set ke {target.mention} untuk server ini.")


@bot.hybrid_command()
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


@bot.hybrid_command()
@commands.has_permissions(manage_guild=True)
async def mediahelper(ctx, mode: str = None):
    """Aktifin/matiin auto-embed fixer untuk TikTok/Instagram/Facebook. Contoh: !mediahelper on"""
    if mode not in ("on", "off"):
        await ctx.send("Pakai: `!mediahelper on` atau `!mediahelper off`")
        return
    set_guild_config(ctx.guild.id, media_helper=(mode == "on"))
    status = "diaktifkan ✅" if mode == "on" else "dimatikan ❌"
    await ctx.send(f"Media helper (auto-embed TikTok/IG/FB) {status} untuk server ini.")


@bot.hybrid_command()
@commands.has_permissions(manage_guild=True)
async def antiphishing(ctx, mode: str = None):
    """Aktifin/matiin deteksi link phishing otomatis di semua channel. Contoh: !antiphishing on"""
    if mode not in ("on", "off"):
        await ctx.send("Pakai: `!antiphishing on` atau `!antiphishing off`")
        return
    set_guild_config(ctx.guild.id, anti_phishing=(mode == "on"))
    status = "diaktifkan ✅" if mode == "on" else "dimatikan ❌"
    await ctx.send(f"Anti-phishing (deteksi link berbahaya) {status} untuk server ini.")


@bot.hybrid_command()
async def quote(ctx, *, text: str = None):
    """Bikin gambar quote. Reply pesan + !quote, atau manual: !quote teks | Nama"""
    target_user = None
    quote_text = None

    if ctx.message and ctx.message.reference:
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


@bot.hybrid_command()
async def ship(ctx, user1: discord.Member, user2: discord.Member = None):
    """Bikin ship 2 orang. Contoh: !ship @user2 (otomatis ship kamu sama dia), atau !ship @user1 @user2"""
    if user2 is None:
        user2 = user1
        user1 = ctx.author

    if user1.id == user2.id:
        await ctx.send("Sayang diri sendiri itu bagus. Sekarang pilih satu orang lagi, yuk!")
        return

    cfg = get_guild_config(ctx.guild.id) or {}
    pct = compute_ship_percentage(user1.id, user2.id, cfg.get("ship_salt", ""))
    caption = get_ship_caption(pct)
    summary = f"{user1.display_name} dan {user2.display_name} • {pct}% • {caption}"
    async with ctx.typing():
        try:
            avatar1, avatar2 = await asyncio.gather(fetch_avatar_bytes(user1), fetch_avatar_bytes(user2))
            image_buf = await asyncio.to_thread(
                build_ship_image, avatar1, avatar2, pct, user1.display_name, user2.display_name, caption=caption
            )
        except Exception as e:
            print(f"[ship] Gagal membuat kartu: {e}")
            await ctx.send(summary, allowed_mentions=discord.AllowedMentions.none())
            return

    try:
        await ctx.send(file=discord.File(image_buf, filename="ship.png", description=summary))
    except discord.Forbidden:
        await ctx.send(summary, allowed_mentions=discord.AllowedMentions.none())


@bot.hybrid_command()
@commands.has_permissions(manage_guild=True)
async def resetship(ctx):
    """Reset semua hasil !ship di server ini, biar persentase pasangan berubah semua."""
    new_salt = uuid.uuid4().hex
    set_guild_config(ctx.guild.id, ship_salt=new_salt)
    await ctx.send("🔄 Semua hasil ship di server ini udah di-reset! Coba `!ship` lagi buat hasil baru.")


@bot.hybrid_command(name="vs")
async def vs_command(ctx, user1: discord.Member, user2: discord.Member = None):
    """Battle 2 orang, ada pemenangnya, reset tiap 5 menit."""
    if user2 is None:
        user2 = user1
        user1 = ctx.author

    if user1.id == user2.id:
        await ctx.send("Bayanganmu lagi libur. Pilih lawan lain dulu, ya!")
        return

    user1_wins, score = compute_vs_result(user1.id, user2.id, ctx.guild.id)
    winner = user1 if user1_wins else user2
    winner_side = "left" if user1_wins else "right"
    caption = get_vs_caption(score)
    big_match = is_big_match(ctx.guild.id, user1.id, user2.id)

    async with ctx.typing():
        try:
            avatar1, avatar2 = await asyncio.gather(fetch_avatar_bytes(user1), fetch_avatar_bytes(user2))
            image_buf = await asyncio.to_thread(
                build_vs_image, avatar1, avatar2, winner_side, score, caption,
                user1.display_name, user2.display_name, big_match,
            )
        except Exception as e:
            await ctx.send(f"❌ Gagal bikin battle: `{e}`")
            return

    newly_recorded = record_vs_win(ctx.guild.id, user1.id, user2.id, winner.id)

    header = "🔥 **BIG MATCH!** 🔥 (Top 1 vs Top 2)\n" if big_match else ""
    reset = (get_vs_period() + 1) * VS_RESET_SECONDS
    status = "Skor sudah masuk klasemen" if newly_recorded else "Duel ulang, poin tetap"
    footer = f"\n-# {status} • Duel kalian dihitung lagi <t:{reset}:R>."
    await ctx.send(
        content=f"{header}⚔️ **{user1.display_name}** VS **{user2.display_name}**\n🏆 Pemenang: **{winner.display_name}**{footer}",
        file=discord.File(image_buf, filename="vs.png"),
    )


async def _send_stats_card(ctx, filename, summary, render, *args, member=None):
    async with ctx.typing():
        try:
            if member is not None:
                args = (await fetch_avatar_bytes(member), *args)
            image = await asyncio.to_thread(render, *args)
        except Exception as exc:
            print(f"[{filename}] Gagal membuat kartu: {exc}")
        else:
            try:
                await ctx.send(file=discord.File(image, filename=filename, description=summary[:1024]))
                return
            except discord.Forbidden:
                pass
        await ctx.send(summary, allowed_mentions=discord.AllowedMentions.none())


@bot.hybrid_command(name="vsstats", aliases=["vstop", "vsleaderboard"])
async def vsstats_command(ctx, user: discord.Member = None):
    """Lihat klasemen 10 besar atau kartu rekor duel seorang pemain."""
    guild = ctx.guild
    if user:
        rank, total = get_vs_rank(guild.id, user.id)
        if rank is None:
            await ctx.send("Pemain ini belum masuk arena. Coba tantang lewat `!vs @user`.")
            return
        wins, losses = get_vs_record(guild.id, user.id)
        games = wins + losses
        net = wins - losses
        tier = "ahead" if net > 0 else "behind" if net < 0 else "even"
        if rank == 1 and net > 0:
            tier = "first"
        comment = next_comment(PROFILE_COMMENTS[tier])
        summary = (f"{user.display_name} • #{rank}/{total} • {games} duel • {wins} menang, "
                   f"{losses} kalah • Selisih {net:+d} • Menang {wins/max(1, games):.1%}\n{comment}")
        await _send_stats_card(ctx, "vsstats.png", summary, build_profile_card,
                               user.display_name, rank, total, wins, losses, comment, member=user)
        return

    board = get_vs_leaderboard(guild.id, limit=None)
    if not board:
        await ctx.send("Klasemen masih kosong. Buka duel pertama lewat `!vs @user`!")
        return
    rows = []
    lines = ["Klasemen VS"]
    for i, (uid, net, wins, losses) in enumerate(board[:10], 1):
        member = guild.get_member(uid)
        name = member.display_name if member else f"ID {uid}"
        rows.append((name, net, wins, losses))
        lines.append(f"#{i} {name} • {wins} menang, {losses} kalah • {net:+d}")
    comment = next_comment(LEAGUE_COMMENTS)
    lines.append(comment)
    await _send_stats_card(ctx, "klasemen.png", "\n".join(lines), build_league_card,
                           rows, len(board), comment)


@bot.hybrid_command()
async def rate(ctx, user: discord.Member = None, *, category: str = "ganteng/cantik"):
    """Kasih skor random (tapi konsisten) ke orang. Contoh: !rate @user ganteng"""
    target = user or ctx.author
    score = compute_rate_score(target.id, category)
    comment = get_rate_comment(score)
    await ctx.send(f"**{target.display_name}** tingkat *{category}*: **{score}/100**\n{comment}")


@bot.hybrid_command()
async def nasib(ctx):
    """Ramalan ngaco harian, ganti tiap hari."""
    fortune = get_daily_fortune(ctx.author.id)
    await ctx.send(f"🔮 **Nasib {ctx.author.display_name} hari ini:**\n{fortune}")


@bot.hybrid_command()
async def jodoh(ctx):
    """Cari jodoh random dari member server, ganti tiap hari."""
    candidates = [
        m.id for m in ctx.guild.members
        if not m.bot and m.id != ctx.author.id
    ]
    match_id = pick_daily_jodoh(ctx.author.id, ctx.guild.id, candidates)
    if match_id is None:
        await ctx.send("💌 Baru ada kamu dan para bot. Ajak satu teman dulu, yuk!")
        return
    match_member = ctx.guild.get_member(match_id)
    comment = next_comment(JODOH_COMMENTS)
    message = f"💘 **{ctx.author.display_name}** × **{match_member.display_name}**\n{comment}"
    async with ctx.typing():
        try:
            avatars = await asyncio.gather(fetch_avatar_bytes(ctx.author), fetch_avatar_bytes(match_member))
            card = await asyncio.to_thread(
                build_jodoh_image, *avatars, ctx.author.display_name, match_member.display_name, get_wib_today()
            )
        except Exception as exc:
            print(f"[jodoh] Gagal membuat kartu: {exc}")
            await ctx.send(message, allowed_mentions=discord.AllowedMentions.none())
            return
    try:
        await ctx.send(message, file=discord.File(card, filename="jodoh.png"),
                       allowed_mentions=discord.AllowedMentions.none())
    except discord.Forbidden:
        await ctx.send(message, allowed_mentions=discord.AllowedMentions.none())


@bot.hybrid_command(aliases=["kentang"])
async def iq(ctx, user: discord.Member = None):
    """Skor IQ ngaco (konsisten per orang). Contoh: !iq @user atau !kentang @user"""
    target = user or ctx.author
    score = compute_iq_score(target.id)
    comment = get_iq_comment(score)
    await ctx.send(f"🧠 IQ **{target.display_name}**: **{score}**\n{comment}")


@bot.hybrid_command()
async def wanted(ctx, user: discord.Member = None):
    """Cek poster buronan, peringkat, dan hadiah berdasarkan hasil duel VS."""
    target = user or ctx.author
    reward, most = compute_wanted_reward(ctx.guild.id, target.id)
    wins, losses = get_vs_record(ctx.guild.id, target.id)
    rank, total = get_vs_rank(ctx.guild.id, target.id)
    if rank is None:
        tier = "new"
    elif most:
        tier = "first"
    else:
        tier = "ahead" if wins > losses else "base"
    comment = next_comment(WANTED_COMMENTS[tier])
    position = f"#{rank}/{total}" if rank else "Belum pernah duel"
    title = "Buronan utama" if most else "Dicari"
    rupiah = f"Rp {reward:,}".replace(",", ".")
    summary = (f"{title} • {target.display_name} • {rupiah} • {position} • "
               f"{wins} menang, {losses} kalah • Selisih {wins-losses:+d}\n{comment}")
    await _send_stats_card(ctx, "wanted.png", summary, build_wanted_poster, target.display_name,
                           reward, most, wins, losses, rank, total, comment, member=target)


@bot.hybrid_command()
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


@bot.hybrid_command()
async def sotdnow(ctx):
    """Post Song of the Day sekarang juga (buat testing)."""
    async with ctx.typing():
        try:
            tracks = await fetch_top_tracks()
            track = pick_daily_track(tracks, ctx.guild.id)
            if track:
                track["cover"] = await fetch_cover_art(track["name"], track["artist"])
        except Exception as e:
            await ctx.send(f"❌ Gagal ambil data dari Last.fm: `{e}`")
            return

    if not track:
        await ctx.send("❌ Gak nemu lagu, coba lagi nanti.")
        return

    await ctx.send(embed=build_sotd_embed(track))


@bot.hybrid_command()
async def roasting(ctx, user: discord.Member = None):
    """Roasting receh (bukan nyakitin beneran). Contoh: !roasting @user"""
    target = user or ctx.author
    roast = get_roast(target.id)
    await ctx.send(f"🔥 **Roasting {target.display_name}:**\n{roast}")


@bot.hybrid_command()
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


@bot.hybrid_command(name="fbi")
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


@bot.hybrid_command()
async def fanfic(ctx, user1: discord.Member, user2: discord.Member = None):
    """Generate judul fanfic absurd. Contoh: !fanfic @user (kamu + dia), atau !fanfic @a @b"""
    if user2 is None:
        user2 = user1
        user1 = ctx.author

    name1 = normalize_font_safe(user1.display_name)
    name2 = normalize_font_safe(user2.display_name)
    title = generate_fanfic_title(name1, name2)
    await ctx.send(f"📖 **Judul Fanfic Baru:**\n{title}")


@bot.hybrid_command()
async def fakta(ctx, user: discord.Member = None):
    """Fakta ngaco receh tentang seseorang, ganti tiap hari. Contoh: !fakta @user"""
    target = user or ctx.author
    name = normalize_font_safe(target.display_name)
    template = generate_fakta(target.id)
    fact = template.format(name=name)
    await ctx.send(f"📌 **Fakta unik:**\n{fact}")


@bot.hybrid_command()
async def remindme(ctx, durasi: str, *, pesan: str = "Waktunya!"):
    """Isi durasi seperti 1h30m, list untuk daftar, atau cancel dengan ID di kolom pesan."""
    action = durasi.strip().lower()
    if action in ("list", "cancel"):
        mine = sorted((r for r in get_reminders()
                       if r["user_id"] == ctx.author.id and r["channel_id"] == ctx.channel.id),
                      key=lambda r: r["remind_at"])
        if action == "cancel":
            key = pesan.strip().lower()
            matches = [r for r in mine if len(key) >= 8 and r["id"].startswith(key)]
            if len(matches) != 1:
                await ctx.send("ID tidak ditemukan. Cek `!remindme list` di channel ini.", ephemeral=True)
                return
            remove_reminder(matches[0]["id"])
            await ctx.send(f"✅ Reminder `{key}` dibatalkan.", ephemeral=True)
            return
        if not mine:
            await ctx.send("Kamu belum punya reminder di channel ini.", ephemeral=True)
            return
        page = int(pesan) if re.fullmatch(r"[0-9]{1,8}", pesan) else 1
        pages = (len(mine) + 9) // 10
        if not 1 <= page <= pages:
            await ctx.send(f"Pilih halaman 1 sampai {pages}.", ephemeral=True)
            return
        lines = []
        for r in mine[(page-1)*10:page*10]:
            preview = discord.utils.escape_markdown(" ".join(r["message"].split())[:40])
            when = int(r.get("retry_at", r["remind_at"]))
            label = "coba lagi " if "retry_at" in r else ""
            lines.append(f"`{r['id'][:8]}` • {label}<t:{when}:R> • {preview}")
        await ctx.send(f"**Reminder di sini • Halaman {page}/{pages}**\n" + "\n".join(lines)
                       + "\n`!remindme list nomor_halaman` • `!remindme cancel ID`",
                       ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        return
    seconds = parse_duration(durasi)
    if seconds is None or seconds <= 0:
        await ctx.send("❌ Format durasi salah. Pakai angka + satuan, contoh: `30m`, `2h`, `1d`, `45s`")
        return

    if len(pesan) > 1900:
        await ctx.send("Pesan reminder maksimal 1.900 karakter.")
        return
    remind_at = time.time() + seconds
    key = add_reminder(ctx.author.id, ctx.channel.id, remind_at, pesan)[:8]
    await ctx.send(f"⏰ Reminder `{key}` dijadwalkan <t:{int(remind_at)}:F> (<t:{int(remind_at)}:R>)."
                   f"\nBatalkan dengan `!remindme cancel {key}`.")


@bot.hybrid_command()
async def afk(ctx, *, reason: str = "AFK"):
    """Set status AFK, auto-clear & auto-notify pas ada yang mention/reply ke kamu."""
    set_afk(ctx.guild.id, ctx.author.id, reason)
    await ctx.send(f"💤 Oke {ctx.author.display_name}, status kamu sekarang AFK: **{reason}**")


class HelpView(discord.ui.View):
    def __init__(self, owner_id, embed):
        super().__init__(timeout=180)
        self.owner_id = owner_id
        self.full = embed
        for i, field in enumerate(embed.fields):
            self.category.add_option(label=field.name, value=str(i))

    async def interaction_check(self, interaction):
        if interaction.user.id == self.owner_id:
            return True
        await interaction.response.send_message("Buka `/help` untuk pilih kategori sendiri.", ephemeral=True)
        return False

    @discord.ui.select(placeholder="Pilih kategori", options=[discord.SelectOption(label="Semua command", value="all")])
    async def category(self, interaction, select):
        choice = select.values[0]
        embed = deepcopy(self.full)
        if choice != "all":
            field = self.full.fields[int(choice)]
            embed.clear_fields()
            embed.add_field(name=field.name, value=field.value, inline=False)
        await interaction.response.edit_message(embed=embed, view=self)

    async def on_timeout(self):
        try:
            await self.message.edit(embed=self.full, view=None)
        except discord.HTTPException:
            pass


@bot.hybrid_command(name="help")
async def help_command(ctx):
    """Nunjukin semua fitur/command yang ada."""
    embed = discord.Embed(
        title="📖 Daftar Command",
        description="Gunakan `!` atau `/`. Pilih kategori di bawah untuk menyaring daftar.",
        color=discord.Color.blurple(),
    )

    embed.add_field(
        name="🎉 Fun & Social",
        value=(
            "`!vs @user` — Battle 2 orang, hasil reset tiap 5 menit\n"
            "`!vsstats [@user]` — Top 10 atau statistik duel member\n"
            "`!ship @a @b` — Ship 2 orang, dapet persentase jodoh\n"
            "`!rate @user [kategori]` — Kasih skor random\n"
            "`!nasib` — Ramalan ngaco harian\n"
            "`!jodoh` — Jodoh random dari member server, ganti tiap hari\n"
            "`!iq @user` (alias `!kentang`) — Skor IQ ngaco\n"
            "`!wanted @user` — Poster buronan koboi, reward naik/turun sesuai net menang !vs (maks Rp 2.500.000)\n"
            "`!roasting @user` — Roasting receh\n"
            "`!nikah @a @b` — Surat nikah absurd\n"
            "`!fbi @user` — FBI OPEN UP!\n"
            "`!fanfic @a @b` — Judul fanfic absurd\n"
            "`!fakta @user` — Fakta ngaco receh"
        ),
        inline=False,
    )

    embed.add_field(
        name="🛠️ Utility",
        value=(
            "`!quote [teks | Nama]` — Bikin gambar quote (bisa reply pesan)\n"
            "`!remindme 1h30m makan` — Jadwalkan pengingat\n"
            "`!remindme list` / `!remindme cancel ID` — Cek atau batalkan pengingat di sini\n"
            "`!afk [alasan]` — Set status AFK, auto notify orang yang mention/reply ke kamu\n"
            "`!sotdnow` — Post Song of the Day sekarang\n"
            "`!trapstatus` — Cek status trap channel\n"
            "`!ping` — Cek latensi bot"
        ),
        inline=False,
    )

    embed.add_field(
        name="🔒 Admin (butuh Manage Server)",
        value=(
            "`!settrap [#channel]` — Set trap channel buat akun kehack\n"
            "`!setlogchannel [#channel]` — Set channel log trap\n"
            "`!mediahelper on/off` — Auto-embed fixer TikTok/IG/FB\n"
            "`!antiphishing on/off` — Deteksi link phishing otomatis\n"
            "`!resetship` — Reset semua hasil !ship di server\n"
            "`!setsotd #channel HH:MM` — Set jadwal auto-post Song of the Day"
        ),
        inline=False,
    )

    embed.set_footer(text="Tips: banyak command bisa dipakai tanpa mention user (otomatis pakai diri sendiri).")
    view = HelpView(ctx.author.id, embed)
    view.message = await ctx.send(embed=embed, view=view)


@bot.hybrid_command()
async def ping(ctx):
    """Cek latensi koneksi bot ke Discord."""
    latency = bot.latency
    value = f"{latency * 1000:.0f} ms" if math.isfinite(latency) else "mengukur latensi…"
    await ctx.send(f"🏓 Pong! {value}")


@bot.command()
@commands.has_permissions(manage_guild=True)
async def synccommands(ctx):
    """Sync slash command instan ke server ini doang (biar gak nunggu propagasi global sampai 1 jam)."""
    bot.tree.copy_global_to(guild=ctx.guild)
    synced = await bot.tree.sync(guild=ctx.guild)
    await ctx.send(f"✅ {len(synced)} slash command langsung aktif di server ini.")


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("DISCORD_BOT_TOKEN belum di-set di environment variable!")
    bot.run(TOKEN)

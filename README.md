# Trap Channel Auto-Timeout Bot

Bot Discord sederhana: kalau ada yang kirim pesan di channel "trap", otomatis pesan dihapus + member kena timeout.

## Panduan cepat

| Perintah | Kegunaan |
| --- | --- |
| `!help` | Pilih kategori dari menu selama 3 menit. |
| `!vs @user` | Duel dan lihat kapan pasangan yang sama bisa dapat poin lagi. |
| `!vsstats` | Lihat 10 peserta teratas berdasarkan selisih menang dan kalah. |
| `!vsstats @user` | Cek peringkat, total duel, menang, kalah, dan persentase kemenangan. |
| `!remindme 1h30m makan` | Jadwalkan pengingat. Satuan s, m, h, dan d bisa digabung tanpa spasi. |
| `!remindme list` | Lihat pengingat milikmu di channel ini. Gunakan `!remindme list 2` untuk halaman kedua. |
| `!remindme cancel ab12cd34` | Ganti contoh ID dengan ID dari konfirmasi atau daftar pengingat. |
| `!ping` | Cek latensi koneksi bot ke Discord dalam milidetik. |

Untuk versi slash, isi kolom `durasi` di `/remindme` dengan `list` atau `cancel`. Isi kolom `pesan` dengan nomor halaman atau ID yang ingin dibatalkan. Daftar lewat slash hanya terlihat olehmu. Daftar lewat prefix `!` dan pesan pengingat yang jatuh tempo terlihat di channel.

Bot memeriksa pengingat setiap 5 detik. Jika pengiriman gagal, bot mencoba lagi setelah 30 detik dan menggandakan jeda hingga maksimal satu jam. Jika channel tidak ditemukan di cache, bot mencoba mengirim lewat DM.

## Setup

1. **Buat bot di Discord Developer Portal**
   - Ke https://discord.com/developers/applications → New Application
   - Bot → Add Bot → copy token
   - Di tab "Bot", aktifkan **Privileged Gateway Intents**: `MESSAGE CONTENT INTENT` dan `SERVER MEMBERS INTENT`

2. **Invite bot ke server**
   - OAuth2 → URL Generator → centang `bot`
   - Permission yang wajib dicentang: `Manage Messages`, `Moderate Members`, `View Channel`, `Send Messages`
   - Buka link yang di-generate, invite ke server kamu

3. **Install dependency**
   ```bash
   pip install -r requirements.txt
   ```

4. **Set token sebagai environment variable** (jangan taruh langsung di kode!)
   ```bash
   export DISCORD_BOT_TOKEN="token_kamu_disini"
   ```

5. **Edit `bot.py`**
   - Ganti `TRAP_CHANNEL_ID` dengan ID channel trap kamu (klik kanan channel → Copy Channel ID, aktifkan Developer Mode dulu di Settings > Advanced)
   - Opsional: isi `LOG_CHANNEL_ID` kalau mau ada notifikasi ke channel mod
   - Sesuaikan `TIMEOUT_DURATION` sesuai kebutuhan

6. **Jalankan**
   ```bash
   python bot.py
   ```

## Fitur baru: pesan pinned + counter otomatis

Sekarang begitu bot start, dia otomatis kirim + pin pesan warning ("DO NOT SEND MESSAGES HERE!") di trap channel, mirip contoh server 6ure. Tiap ada yang kena trap, pesan itu otomatis ke-update angkanya ("accounts caught: N").

- Data counter disimpan di file `trap_state.json` (otomatis dibuat di folder yang sama), jadi kalau bot restart angkanya gak reset.
- Kalau mau reset counter, tinggal hapus file `trap_state.json` lalu restart bot — nanti pesan pinned baru otomatis dibuat.
- Kalau mau ganti teks warning, edit `WARNING_TITLE` dan `WARNING_DESC` di bagian atas `bot.py`.

5. **Set token sebagai environment variable** (jangan taruh langsung di kode!)
   ```bash
   export DISCORD_BOT_TOKEN="token_kamu_disini"
   ```

6. **Jalankan**
   ```bash
   python bot.py
   ```

## Setup trap channel per server (bisa banyak server sekaligus!)

Bot ini sekarang bisa jalan di banyak server bersamaan, masing-masing dengan trap channel sendiri — gak perlu edit kode tiap invite ke server baru.

Setelah bot online, invite ke server manapun (pakai invite link dari OAuth2 URL Generator), lalu di server itu:

1. Masuk ke channel yang mau dijadiin trap
2. Ketik `!settrap` (harus admin) — bot otomatis kirim + pin pesan warning di situ
3. Opsional: `!setlogchannel` di channel lain buat notifikasi tiap ada yang kena
4. `!trapstatus` kapan aja buat cek channel trap & jumlah "accounts caught" server itu

Semua config per-server disimpan di `trap_state.json`, jadi survive restart.

## Catatan penting

- **Role hierarchy**: role bot harus lebih tinggi dari role member yang mau di-timeout, kalau tidak akan gagal (Forbidden error).
- **Trap channel harus benar-benar tidak dipakai siapapun** untuk chat normal — pastikan permission channel itu di-set read-only untuk @everyone kecuali kamu memang sengaja biarkan writable sebagai umpan.
- Timeout Discord maksimal 28 hari. Kalau mau ban permanen, ganti `member.timeout(...)` dengan `member.ban(reason=...)`.
- Jalankan bot ini terus-menerus (24/7) supaya efektif — bisa pakai VPS kecil, atau layanan hosting bot seperti Railway/Render kalau mau gratisan buat awal.

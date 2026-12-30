"""Komentar kartu Discord. Setiap kelompok diacak ulang setelah habis."""
import random


SHIP_CAPTIONS = (
    (0, (
        "Nol persen. Bluetooth kalian mati dua-duanya.",
        "Sinyalnya kosong, coba keluar rumah dulu.",
        "Kalian kayak dua ujung penggaris. Jauh.",
        "Belum ada percikan. Koreknya ketinggalan.",
        "Angkanya bulat. Bulat banget malah.",
        "Kalian beda jalur, kayak kereta dan kapal.",
    )),
    (20, (
        "Lebih cocok jadi admin dan wakil admin.",
        "Baru sebatas saling tahu foto profil.",
        "Benang merahnya nyangkut di pagar.",
        "Kalau jadi duo, fokus objektif dulu aja.",
        "Baru ngetik hai, udah kehabisan topik.",
        "Ada sinyal, tapi cuma satu bar.",
    )),
    (40, (
        "Cocok sih, buat patungan ongkir.",
        "Masih di fase saling pinjam stiker.",
        "Kayaknya perlu satu ronde mabar lagi.",
        "Ada percikan kecil. Jangan dikipas dulu.",
        "Obrolan nyambung kalau bahas makanan.",
        "Satu frekuensi, kadang kena iklan.",
    )),
    (60, (
        "Antara teman dekat dan dekat doang.",
        "Sama-sama nunggu yang mulai duluan.",
        "Separuh hati, separuh lagi masih mikir.",
        "Udah saling tag, tinggal saling peka.",
        "Plotnya masih bisa ke mana-mana.",
        "Ada peluang. Coba ngobrol tanpa meme.",
    )),
    (80, (
        "Udah cocok, tinggal cocokin jadwal.",
        "Dari teman mabar ke teman cerita, nih.",
        "Tanda-tandanya mulai susah disangkal.",
        "Tinggal satu ajakan makan mi ayam.",
        "Kalian kalau duet kayaknya seru.",
        "Mulai ada yang senyum tiap dapat notif.",
    )),
    (99, (
        "Teman satu server udah curiga dari dulu.",
        "Beda playlist, tapi lagunya nyambung.",
        "Tinggal pilih foto profil couple.",
        "Kalau ini film, sekarang adegan hujan.",
        "Kalian kompak sampai bikin bot salting.",
        "Niatnya cek skor, malah dapat spoiler.",
    )),
    (100, (
        "Seratus persen! Kalkulator ikut salting.",
        "Skor penuh! Admin siap jadi saksi.",
        "Penuh sampai ujung! Gak muat ditambah.",
        "Kalian berdua dapat nilai sempurna.",
        "Pas banget, kayak tutup sama toplesnya.",
        "100%! Satu server boleh tepuk tangan.",
    )),
)

VS_CAPTIONS = (
    (50, (
        "Skor seri, gelar beda!",
        "Imbang! Penentunya di luar skor.",
        "50 lawan 50. Dramatis!",
        "Poin sama, juara cuma satu.",
        "Seri begini wajib tanding ulang!",
        "Sama kuat sampai akhir!",
    )),
    (59, (
        "Menang setipis tisu!",
        "Satu kedipan bisa beda hasil.",
        "Nyaris! Penonton lupa napas.",
        "Tipis banget, cek tayangan ulang!",
        "Jantung aman, kan?",
        "Menang sambil gemetar!",
    )),
    (69, (
        "Lawan ngotot, juara tetap tenang.",
        "Panas juga duel kali ini!",
        "Masih sempat bikin deg-degan.",
        "Menang, tapi keringetan!",
        "Lawan sengit, poin aman.",
        "Duel begini layak ditonton lagi.",
    )),
    (84, (
        "Menang meyakinkan!",
        "Strateginya matang banget.",
        "Unggul jauh, santai dulu.",
        "Lawan mulai cari tutorial.",
        "Beda tempo, beda hasil!",
        "Boleh selebrasi sekarang.",
    )),
    (94, (
        "Skornya bikin ruang chat hening.",
        "Lawan butuh sesi latihan.",
        "Ini duel apa unjuk bakat?",
        "Unggul telak, gaya tetap kalem.",
        "Lawan masih cari tombol balas.",
        "Satu arena, beda kelas!",
    )),
    (99, (
        "Nyaris tanpa cela!",
        "Sisa poin buat oleh-oleh.",
        "Sedikit lagi sapu bersih!",
        "Lawan cuma kebagian remah.",
        "Hampir sempurna. Gila sih!",
        "Tipis lagi masuk buku rekor.",
    )),
    (100, (
        "Sapu bersih! 100 lawan 0.",
        "Tanpa ampun, tanpa kebobolan!",
        "Skor sempurna. Foto dulu!",
        "Semua poin dibawa pulang!",
        "Nol balasan. Arena langsung sepi.",
        "Lawan belum sempat pemanasan!",
    )),
)

JODOH_COMMENTS = (
    "Satu server banyak orang, kok jatuhnya ke dia, ya?",
    "Coba saling kirim lagu yang lagi kalian putar.",
    "Kalian berdua dapat giliran jadi bahan cie-cie hari ini.",
    "Kalau ketemu di voice, jangan mendadak mute.",
    "Misi hari ini, cari satu makanan favorit yang sama.",
    "Aku udah kenalin. Bagian salting aku serahin ke kalian.",
    "Kata semesta, coba mulai dari stiker kucing.",
    "Ini hasil undian. Kalau beneran cocok, aku minta kabar.",
    "Yang baca duluan boleh mulai dengan satu pantun.",
    "Coba tebak pesanan minuman dia. Siapa tahu tepat.",
    "Dua nama ini kayak judul komik romantis.",
    "Kalau jadi duo, siapa yang bakal ngajak mabar duluan?",
    "Plot hari ini ditulis sama admin yang lagi gabut.",
    "Bisa jadi awal cerita, bisa juga awal perang stiker.",
    "Satu pertanyaan penting dulu. Bubur diaduk atau enggak?",
    "Kalau kalian buka warung, kira-kira namanya apa?",
    "Aku lihat ada potensi saling kirim meme jam dua pagi.",
    "Jangan panik, ini belum sampai tahap ketemu keluarga.",
    "Kalau ini drama, kalian baru masuk episode satu.",
    "Yang lain minggir sebentar, dua pemeran utama lewat.",
    "Coba cocokkan emoji yang paling sering kalian pakai.",
    "Katanya jodoh dekat. Ternyata satu server.",
    "Kalau kalian satu tim, siapa yang paling sering nyasar?",
    "Baru dipasangin bot aja udah senyum-senyum.",
    "Hari ini Cupid lagi piket di channel ini.",
    "Kalian mau kencan virtual di map mana?",
    "Semesta baru buka pintu. Masuknya santai aja.",
    "Coba pilih satu film buat ditonton bareng.",
    "Ada yang mendadak rajin cek notifikasi, nih.",
    "Kalau salah tingkah, pura-pura cek ping aja.",
    "Cocok jadi pasangan detektif yang lupa kasusnya.",
    "Saling rekomendasiin jajanan terenak di kota kalian, yuk.",
    "Mau mulai dari halo atau langsung debat soal seblak?",
    "Dari semua kemungkinan, bot milih duo ini buat hari ini.",
    "Kalian kayaknya punya selera humor yang sama absurdnya.",
    "Kalau nanti jadi dekat, ingat siapa yang ngenalin.",
)

# Komentar klasemen, profil, dan poster memakai rotasi yang sama.
LEAGUE_COMMENTS = (
    "Siapa yang berani nantang penghuni puncak?",
    "Klasemen hari ini, bahan debat malam ini.",
    "Yang di atas jangan keburu nyaman.",
    "Ada yang mau naik peringkat sebelum tidur?",
    "Satu duel lagi bisa bikin suasana panas.",
    "Cek posisi dulu, baru pilih lawan.",
    "Yang baca sampai bawah biasanya lagi cari nama sendiri.",
    "Simpan tangkapan layar sebelum disalip.",
)

PROFILE_COMMENTS = {
    "first": (
        "Puncak klasemen lagi ada pemiliknya.",
        "Kursi nomor satu masih hangat.",
        "Siap jadi lawan terakhir hari ini?",
        "Paling atas, paling gampang ditantang.",
        "Namanya jadi patokan satu server.",
        "Dari sini kelihatan semua penantang.",
    ),
    "ahead": (
        "Tabungan menangnya mulai kelihatan.",
        "Modal buat nantang papan atas udah ada.",
        "Lebih sering senyum daripada minta ulang.",
        "Menang lebih banyak, boleh gaya sedikit.",
        "Rekornya enak dilihat, lanjutkan!",
        "Yang mau nantang, siapkan strategi dulu.",
    ),
    "even": (
        "Menang dan kalah kompak banget.",
        "Rekor seimbang, hati tenang.",
        "Satu kemenangan lagi buat masuk zona positif.",
        "Timbangan duel lagi pas di tengah.",
        "Sama rata, kayak bagi gorengan.",
        "Duel berikutnya bakal pecah kebuntuan.",
    ),
    "behind": (
        "Hari ini latihan, besok bikin kejutan.",
        "Kisah comeback selalu mulai dari sini.",
        "Yang penting berani masuk arena lagi.",
        "Kalah boleh, pensiun jangan dulu.",
        "Coba ganti taktik, siapa tahu cocok.",
        "Rekor bisa dikejar pelan-pelan.",
    ),
}

WANTED_COMMENTS = {
    "new": (
        "Dicari karena belum kelihatan di arena.",
        "Poster sudah terbit, duel perdana kapan?",
        "Terakhir terlihat membaca aturan duel.",
        "Belum tanding, sudah masuk koran.",
        "Berkas masih kosong, fotonya sudah siap.",
        "Saksi cuma ingat foto profilnya.",
    ),
    "first": (
        "Sheriff ikut antre minta tanda tangan.",
        "Buronan utama, hadiah mentok!",
        "Kabarnya satu kota hafal wajah ini.",
        "Nama pertama di buku catatan sheriff.",
        "Papan pengumuman penuh foto orang ini.",
        "Juara arena bikin kas kota menipis.",
    ),
    "ahead": (
        "Makin sering menang, makin ramai yang cari.",
        "Terakhir terlihat membawa pulang poin.",
        "Jejaknya mengarah ke papan atas.",
        "Sheriff mulai mencatat gerak-geriknya.",
        "Pemburu hadiah mulai pasang mata.",
        "Dicari karena bikin lawan minta rematch.",
    ),
    "base": (
        "Harga poster lebih mahal dari hadiahnya.",
        "Hadiahnya cukup buat parkir kuda sebentar.",
        "Sheriff cuma punya uang receh.",
        "Dicari buat diajak latihan bareng.",
        "Pemburu hadiah masih hitung ongkos jalan.",
        "Hadiah bisa naik kalau menang lebih banyak.",
    ),
}


_remaining = {}


def next_comment(options):
    """Habiskan satu putaran dan hindari pengulangan saat berganti putaran."""
    bag = _remaining.get(options)
    if bag is None:
        bag = list(options)
        random.shuffle(bag)
        _remaining[options] = bag
    result = bag.pop()
    if not bag:
        bag.extend(options)
        random.shuffle(bag)
        if bag[-1] == result:
            bag[0], bag[-1] = bag[-1], bag[0]
    return result


def get_ship_caption(pct):
    return next_comment(next(lines for limit, lines in SHIP_CAPTIONS if pct <= limit))


def get_vs_caption(score):
    return next_comment(next(lines for limit, lines in VS_CAPTIONS if score <= limit))

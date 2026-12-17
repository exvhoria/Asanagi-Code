# Diagnosis koneksi lokal dan pemulihan OpenCode

Pemeriksaan ini tidak menginstal, menjalankan ulang, atau mengubah gateway.
Ia tidak membaca konfigurasi maupun kredensial, tidak melakukan inferensi,
tidak mengikuti redirect, dan tidak mengulangi permintaan setelah HTTP 429.

## Periksa dari lingkungan tempat kegagalan terjadi

Jalankan dari root repo, pertama di Termux native lalu dari proot (bila OpenCode
dijalankan di sana). Perlu Python 3, tanpa paket Python eksternal.

```sh
python3 scripts/check-local-gateway.py
```

Gateway authorized standalone memakai port 8123 secara default; launcher
`asanagi serve` memilih port loopback bebas saat memakai gateway. Bila
belum ada upstream yang siap, OpenCode jalan langsung tanpa pertanyaan
setup. Untuk wajib lewat gateway dan mengatur upstream, gunakan
`asanagi serve --gateway`. Port 8125 adalah engine
legacy dan tidak dipakai arsitektur authorized. Untuk port yang berbeda,
berikan argumen port, misalnya `python3 scripts/check-local-gateway.py 8123`.

- `ECONNREFUSED`: periksa pesan startup **pertama** pada proses yang seharusnya
  menerima koneksi; catat port dan lingkungan yang dipakai. Ini bukan HTTP 429
  dan tidak cukup untuk menentukan mengapa proses gagal mendengarkan.
- HTTP 2xx hanya membuktikan endpoint kesehatan menjawab dari lingkungan
  tersebut. Belum membuktikan autentikasi, pemilihan model, atau inferensi.
- HTTP 429: ikuti batas resmi provider dan tunggu sesuai `Retry-After` jika ada.
  Kuota yang habis memerlukan reset kuota, bukan restart berulang atau penggantian identitas.
- HTTP 503: endpoint menjawab, tetapi layanannya belum bisa memenuhi permintaan.
  Gunakan log layanan yang dijalankan secara sah untuk diagnosis lebih lanjut.

## Jalur inferensi yang bisa dipakai tanpa gateway Unlimited

Jalankan OpenCode resmi. Pilih provider resmi yang sudah Anda punya aksesnya
(atau endpoint model lokal yang Anda operasikan sendiri) sesuai
[dokumentasi provider OpenCode](https://opencode.ai/docs/providers/).
Jika menggunakan layanan dengan kuota gratis, pastikan model yang dipilih
memang gratis untuk akun tersebut sebelum mengirim permintaan. Jangan kirim
API key melalui chat atau simpan di repo. Pastikan OpenCode tidak menggunakan
profil Asanagi lama untuk uji ini.

```sh
opencode
```

Di OpenCode gunakan `/connect` jika diperlukan, lalu pilih model yang berhak
Anda gunakan. Setelah provider dan model dikonfigurasi:

```sh
opencode run --model '<provider>/<model>' 'Balas hanya dengan kata OK.'
```

Hanya hitung sebagai verifikasi inferensi jika permintaan yang sah mendapat
jawaban model. Jangan anggap daftar model atau status /healthz sebagai hasil.

## Pengujian perubahan ini

```sh
python3 -m unittest discover -s tests -v
```

Pengujian diagnostik menggunakan fixture HTTP/transport, bukan respons model.
Di komputer cloud tanpa gateway aktif, probe melaporkan `ECONNREFUSED` pada
kedua port. Kondisi Termux/proot pengguna, sebab perangkat, dan inferensi
upstream tidak diverifikasi.


## Diagnosis cepat: ECONNREFUSED vs DNS vs 429 vs 503 vs TLS

- `ECONNREFUSED` dari probe lokal: tidak ada proses yang mendengarkan di port
  itu dari lingkungan tersebut (gateway belum jalan, port salah, atau proot
  tidak bisa menjangkau listener Termux). Ini bukan kuota.
- Gateway membalas 503 dengan `failures: ["dns"]`: resolver lingkungan itu
  gagal menyelesaikan hostname provider. Periksa DNS Termux/proot; jangan
  mengandalkan nameserver loopback seperti `[::1]:53` di dalam proot.
- `failures: ["refused"]` / `["timeout"]` / `["tls"]`: koneksi ke semua
  endpoint yang dikonfigurasi gagal sebelum request terkirim. Periksa jaringan,
  URL base provider (harus berakhiran `/v1`), dan coba lagi; fallback antar
  endpoint yang sah memang terjadi pada tahap ini.
- HTTP 502 "TLS verification failed": sertifikat upstream tidak terverifikasi.
  Gateway sengaja tidak fallback. Periksa jam perangkat dan CA; jangan matikan
  verifikasi sertifikat.
- HTTP 429 dari provider: batas resmi provider tercapai. Tunggu sesuai
  `Retry-After`. Gateway tidak mengulang request ke endpoint lain.
- HTTP 503 dari provider (bukan dari gateway): layanan provider sedang tidak
  bisa memenuhi request. Request juga tidak diulang oleh gateway.

## Perintah persis di Poco X8 Pro (Termux native)

Jalankan di Termux native, bukan proot. OpenCode resmi harus sudah terpasang
dan ada di `PATH` (`command -v opencode`).

```sh
pkg update && pkg install -y python git
git clone https://github.com/exvhoria/Asanagi-Code.git
cd Asanagi-Code
less install.sh
bash install.sh
python3 "$HOME/.local/bin/asanagi-gateway.pyz" --version
python3 "$HOME/.local/bin/asanagi-gateway.pyz" --self-test
```

Update berikutnya dari checkout yang sama (idempotent; config dan kredensial
tidak disentuh):

```sh
cd "$HOME/Asanagi-Code"
git pull --ff-only
bash install.sh
```

Jalankan OpenCode lewat launcher:

```sh
"$HOME/.local/bin/asanagi" serve
```

Sejak v0.3.2 launcher memakai ulang konfigurasi yang sudah ada (environment,
pengaturan Asanagi tersimpan, lalu provider/model dari config OpenCode
existing), jadi tidak ada prompt URL bila konfigurasi valid sudah ada. Bila
yang ada hanya profil legacy `asanagi` ke gateway lama `127.0.0.1:8123`,
profil itu dipertahankan apa adanya dan launcher meminta upstream sah
**sekali** (URL + model + API key tersembunyi); URL/model/nama env var key
disimpan di `~/.config/asanagi/config.json` (tanpa API key), sehingga serve
berikutnya tidak meminta URL lagi. Agar key juga tidak diminta lagi, set
`ASANAGI_PROVIDER_API_KEY` di shell Termux Anda sendiri — jangan kirim key
lewat chat. Update dari v0.3.1 cukup install ulang:

```sh
curl -fsSL https://raw.githubusercontent.com/exvhoria/Asanagi-Code/main/install.sh | bash
"$HOME/.local/bin/asanagi" serve
```

Uji inferensi nyata satu kali (memakai provider existing/terkonfigurasi;
key dari environment atau diminta tersembunyi oleh launcher):

```sh
"$HOME/.local/bin/asanagi" run 'Balas hanya dengan kata OK.'
```

Mode standalone + health check, bila ingin gateway tetap di port 8123:

```sh
read -rsp 'Authorized provider API key: ' PROVIDER_API_KEY; printf '\n'
export PROVIDER_API_KEY
export ASANAGI_GATEWAY_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
export ASANAGI_UPSTREAMS='[{"url":"https://provider.example/v1","key_env":"PROVIDER_API_KEY"}]'
python3 "$HOME/.local/bin/asanagi-gateway.pyz" --port 8123 &
gateway_pid=$!
curl --noproxy '*' --fail --silent --show-error http://127.0.0.1:8123/healthz
python3 scripts/check-local-gateway.py 8123
kill "$gateway_pid"
```

Catatan proot: gateway sebaiknya tetap jalan native di Termux. Bila OpenCode
dijalankan dari proot, verifikasi dulu dari dalam proot bahwa
`python3 scripts/check-local-gateway.py 8123` bisa menjangkau listener
Termux sebelum mengubah profil klien; kegagalan di sini biasanya
`ECONNREFUSED` atau DNS `[::1]:53`, bukan 429.

## Update ke v0.3.3 dan repair kasus 8085 (Termux)

Bila `asanagi serve --gateway` melaporkan upstream `http://127.0.0.1:8085/v1`
unreachable: 8085 adalah OpenRouter Bridge legacy v2.0, bukan upstream sah,
dan discovery v0.3.2 salah memilihnya. Update lalu repair:

```sh
curl -fsSL https://raw.githubusercontent.com/exvhoria/Asanagi-Code/main/install.sh | bash
# menu installer: pilih 4 (Repair) untuk kasus 8085,
# atau 1 (Original) untuk instalasi musl + gateway terintegrasi
"$HOME/.local/bin/asanagi" doctor
"$HOME/.local/bin/asanagi" serve
```

Non-interaktif setara:

```sh
curl -fsSL https://raw.githubusercontent.com/exvhoria/Asanagi-Code/main/install.sh | bash -s -- --mode repair
"$HOME/.local/bin/asanagi" serve
```

Yang terjadi: installer memperbarui bundle/launcher dan menjalankan repair —
saved upstream 8085 yang invalid dicadangkan lalu dibuang (provider/model/
referensi key/mode dipertahankan, config OpenCode tidak diubah). `serve`
berikutnya meminta upstream sah **sekali** bila belum ada yang valid, menyimpan
URL/model/nama env var key (bukan API key), dan serve setelahnya tanpa prompt
URL. Pipeline yang benar: OpenCode -> gateway lokal `127.0.0.1:8123` ->
upstream sah. Port 8080/8085/8125 adalah komponen legacy dan tidak dipakai.
Gateway terintegrasi bisa dikelola dengan
`asanagi gateway start|status|stop`; gateway yang listening belum membuktikan
inferensi berhasil — upstream di belakangnya juga harus menjawab.

## Chat lama kena limit (v0.3.4)

Tiga limit berbeda yang sering tercampur:

1. **Kuota provider (HTTP 429, `X-Asanagi-Error-Class: quota`)** — batas
   provider. Historisnya chat lama "terbakar" sementara chat baru jalan
   karena kuota free-tier per sesi; gateway ini tidak mengakali itu.
   Tunggu reset/`Retry-After` atau pakai provider/model yang kuotanya ada.
2. **Context window model (`context-limit`)** — riwayat chat lama melebihi
   jendela konteks model. Compact sesi di OpenCode, atau mulai sesi baru
   dengan ringkasan chat lama. Gateway tidak pernah memotong/menghapus
   history diam-diam.
3. **Body limit gateway (`body-limit`, 413 lokal)** — payload melebihi
   batas gateway (default 32 MiB). Naikkan dengan
   `ASANAGI_MAX_BODY_BYTES` (1048576-67108864) lalu restart Asanagi, atau
   compact sesi. Request over-limit tidak dikirim ke upstream.

Update: jalankan installer dari repo seperti biasa (menu Update/Repair),
lalu `asanagi doctor` untuk diagnosis dan `asanagi serve` untuk lanjut.
Commit lama `751801f` sengaja tidak di-restore verbatim: itu tree legacy
quota-evasion; pengalaman stabilnya yang sah sudah direstore sejak v0.3.3.

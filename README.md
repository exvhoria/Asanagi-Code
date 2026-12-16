# Asanagi Code

> **⚠️ Beta / belum stabil.** Asanagi Code masih dalam tahap beta. Bug, kegagalan
> startup, atau gangguan koneksi dan kompatibilitas provider bisa muncul
> sewaktu-waktu. Cadangkan konfigurasi dan jangan andalkan proyek ini sebagai
> satu-satunya jalur untuk pekerjaan penting.

## Instal atau update

Perlu Bash, Git, dan Python 3.10+ dengan SSL. Installer interaktif menampilkan
menu original: **1) Original Asanagi installation (ARM64 musl + integrated
gateway)**, 2) Authorized-provider gateway, 3) Update, 4) Repair, 5) Exit.
Mode original memasang OpenCode CLI v2.2.7 ARM64 musl + runtime musl Alpine
seperti installer historis, lalu gateway lokal terintegrasi; mode authorized
memakai OpenCode CLI resmi yang sudah terpasang. Non-interaktif:
`bash install.sh --mode original|authorized|update|repair`. Mode tersimpan
di `~/.config/asanagi/config.json` dan dihormati update/repair. Komponen
legacy pengelak kuota (engine/WARP/bridge 8085) tidak dihidupkan lagi.

```sh
git clone https://github.com/exvhoria/Asanagi-Code.git
cd Asanagi-Code
less install.sh
bash install.sh
"$HOME/.local/bin/asanagi" serve
```

Launcher memakai ulang konfigurasi yang sudah ada: environment
`ASANAGI_UPSTREAMS`/`ASANAGI_MODEL`, pengaturan Asanagi tersimpan
(`~/.config/asanagi/config.json`, hanya non-secret), lalu provider/model dari
config OpenCode existing (`~/.config/opencode/opencode.jsonc`). Profil legacy
yang menunjuk listener lokal lama (`127.0.0.1:8080/8085/8123/8125`, termasuk
bridge OpenRouter 8085) dikenali dan dipertahankan apa adanya, tetapi bukan
upstream: launcher meminta upstream
sah **sekali**, menyimpan URL/model/nama env var key (bukan API key), dan
serve berikutnya tidak meminta URL lagi. API key dimasukkan tersembunyi atau
lewat environment variable dan tidak disimpan. Installer bersifat idempotent: install/update berulang aman, bundle yang tidak
berubah tidak diganti, launcher PRoot lama dicadangkan, dan profil OpenCode
serta kredensial yang ada tidak diubah.
`asanagi repair` memperbaiki saved upstream invalid (mis. 8085) dengan backup;
`asanagi gateway start|status|stop` mengelola gateway lokal terintegrasi.
Lihat [panduan setup, upgrade, dan pengujian](docs/authorized-gateway.md).

Gateway hanya menerima koneksi loopback. Fallback hanya terjadi bila koneksi
ke upstream gagal sebelum request dikirim. Respons 429/503 tidak diulang
dan batas resmi provider tetap berlaku.

Contoh profil klien ada di `opencode.example.jsonc` (provider
`asanagi-authorized`, model placeholder `your-model-id`, API key gateway dari
environment). Untuk perintah persis di Termux Android dan diagnosis
ECONNREFUSED/DNS/429/503/TLS, lihat
[docs/opencode-recovery.md](docs/opencode-recovery.md). Verifikasi saat ini
berbasis mock upstream di Linux; live inference dan perangkat Android belum
terverifikasi.

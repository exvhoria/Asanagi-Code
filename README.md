# Asanagi Code

> **⚠️ Beta / belum stabil.** Asanagi Code masih dalam tahap beta. Bug, kegagalan
> startup, atau gangguan koneksi dan kompatibilitas provider bisa muncul
> sewaktu-waktu. Cadangkan konfigurasi dan jangan andalkan proyek ini sebagai
> satu-satunya jalur untuk pekerjaan penting.

## Instal atau update

Perlu Bash, Git, dan Python 3.10+ dengan SSL. Launcher memakai OpenCode CLI resmi
yang sudah terpasang; installer tidak menggantinya.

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
`asanagi` yang menunjuk gateway lokal lama `127.0.0.1:8123` dikenali dan
dipertahankan apa adanya, tetapi bukan upstream: launcher meminta upstream
sah **sekali**, menyimpan URL/model/nama env var key (bukan API key), dan
serve berikutnya tidak meminta URL lagi. API key dimasukkan tersembunyi atau
lewat environment variable dan tidak disimpan. Installer bersifat idempotent: install/update berulang aman, bundle yang tidak
berubah tidak diganti, launcher PRoot lama dicadangkan, dan profil OpenCode
serta kredensial yang ada tidak diubah.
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

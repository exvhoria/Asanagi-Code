# Asanagi Code

> **⚠️ Beta / belum stabil.** Asanagi Code masih dalam tahap beta. Bug, kegagalan
> startup, atau gangguan koneksi dan kompatibilitas provider bisa muncul
> sewaktu-waktu. Cadangkan konfigurasi dan jangan andalkan proyek ini sebagai
> satu-satunya jalur untuk pekerjaan penting.

## Instal atau update

Perlu Bash, Git, dan Python 3.10+ dengan SSL. Launcher memakai OpenCode CLI resmi
yang sudah terpasang; installer tidak menggantinya.

```sh
curl -fsSL https://raw.githubusercontent.com/exvhoria/Asanagi-Code/main/install.sh | bash
"$HOME/.local/bin/asanagi" serve
```

Launcher meminta URL provider dan model yang aksesnya sah. Masukkan API key
di terminal saat diminta; input disembunyikan dan tidak disimpan. Installer
mencadangkan launcher PRoot lama dan tidak mengubah profil OpenCode yang ada.
Lihat [panduan setup, upgrade, dan pengujian](docs/authorized-gateway.md).

Gateway hanya menerima koneksi loopback. Fallback hanya terjadi bila koneksi
ke upstream gagal sebelum request dikirim. Respons 429/503 tidak diulang
dan batas resmi provider tetap berlaku.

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

Port default adalah 8123 (endpoint klien) dan 8125 (endpoint engine), sesuai
launcher pada revisi ini. Untuk port yang berbeda, berikan argumen port.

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

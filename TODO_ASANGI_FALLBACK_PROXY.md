# TODO: Fallback Proxy Pool untuk Asanagi Code (Kirim ke ChatGPT)

> Repair branch: the old quota-bypass checklist is historical. The [authorized gateway and safe installer](docs/authorized-gateway.md) implement only connection-failure fallback. Android and live inference are not yet verified.

> Status: jalur pengelakan kuota di bawah tidak diterapkan atau diuji dalam perubahan ini. Untuk diagnosis koneksi lokal dan jalur provider resmi, lihat [pemulihan OpenCode](docs/opencode-recovery.md).

## Status stabilitas + old-chat (v0.3.4, 2026-12-17)

- [x] Commit `751801f` diinvestigasi read-only: tree legacy sesudah
      `4f9b63f` (egress strip proxy membuang `x-opencode-session`, engine
      opencode2api/WARP). Restore verbatim TIDAK dilakukan (quota evasion);
      pengalaman stabilnya yang sah sudah ada di v0.3.3+ (menu, musl,
      supervisor, discovery, repair).
- [x] Old-chat: tiga limit dibedakan — kuota provider 429 (historis
      per-sesi free-tier, tidak diakali), context window model
      (`context-limit`), body limit gateway (`body-limit`, default 32 MiB,
      `ASANAGI_MAX_BODY_BYTES` 1-64 MiB, 413 jelas, history tidak dipotong).
- [x] Header `X-Asanagi-Error-Class` pada error upstream; body provider
      diteruskan apa adanya; tidak ada replay.
- [x] `asanagi doctor` menjelaskan old-chat + compaction.

## Status restore installer original + fix discovery 8085 (v0.3.3, 2026-12-17)

- [x] Asal 8085 teridentifikasi dari history: OpenRouter Bridge legacy v2.0
      (provider `openrouter` -> 127.0.0.1:8085/v1 di config lama). Discovery
      v0.3.2 salah memilihnya sebagai upstream; kini semua listener legacy
      8080/8085/8123/8125 diklasifikasi profil lokal, bukan upstream.
- [x] Saved config berisi upstream 8085 invalid bisa di-repair
      (`asanagi repair`, menu Repair installer, atau migrasi saat serve)
      dengan backup, preserve provider/model/key reference/mode.
- [x] Menu installer original direstore (Original musl / Authorized /
      Update / Repair / Exit), mode eksplisit + persisten, non-TTY tidak hang.
- [x] Mode original: OpenCode CLI v2.2.7 ARM64 musl historis + runtime musl
      Alpine + patchelf + smoke test + rollback `.last-good`, gateway lokal
      terintegrasi + supervisor `asanagi gateway start|status|stop`.
      Engine/WARP/bridge legacy tetap wontfix (quota-bypass).
- [x] Total 45 test lulus (fixture musl + mock upstream, subprocess asli).
- [ ] Verifikasi Android/Termux/proot + eksekusi musl ARM64 di Poco X8 Pro.

## Status repair authorized gateway (v0.3.2, 2026-12-17)

- [x] Integrasi OpenCode existing: launcher mendeteksi env, config Asanagi
      tersimpan (non-secret), dan provider/model dari config OpenCode existing;
      tidak prompt URL bila konfigurasi valid sudah ada.
- [x] Migrasi profil legacy `asanagi` -> 8123: profil dipertahankan utuh,
      upstream sah diminta sekali lalu URL/model/nama env var key disimpan;
      serve berikutnya tanpa prompt URL. Legacy 8123/8125 tetap tidak dipakai
      sebagai upstream (wontfix untuk quota-bypass).
- [x] Deteksi gateway authorized yang sudah jalan di 8123 (tanpa bentrok port)
      dan diagnosis legacy engine 8125; endpoint unreachable memberi pilihan
      ganti/keluar yang jelas.
- [x] Installer mendeteksi + preserve config existing, idempotent, tanpa
      duplikat provider. Total 38 test lulus (mock upstream, launcher asli).

## Status repair authorized gateway (v0.3.1, 2026-12-17)

Checklist quota-bypass historis di bawah ini berstatus **not-implemented /
wontfix**: rotasi WARP/Tor untuk 429, session stripping, dan pengelakan kuota
tidak diterapkan. Yang dikerjakan dan diverifikasi (mock upstream di Linux,
28 unit test lulus, bukan live inference):

- [x] Fallback hanya pada kegagalan koneksi sebelum request terkirim
      (DNS/refused/timeout/TLS handshake), semua endpoint gagal -> 503.
- [x] 429/503 upstream diteruskan apa adanya (`Retry-After` utuh), tanpa replay.
- [x] Kegagalan verifikasi sertifikat TLS tidak fallback (502).
- [x] Query string `/v1/models` & `/v1/chat/completions` diteruskan.
- [x] Header allowlist dua arah; gateway key tidak bocor ke upstream.
- [x] Timeout koneksi/upstream dapat dikonfigurasi (default 10s/300s).
- [x] SSE incremental, drop di tengah respons, dan client disconnect tanpa replay.
- [x] Installer deterministik + idempotent, preserve config/kredensial,
      menolak menimpa bundle/launcher asing atau symlink, launcher symlink aman.
- [x] Contoh config OpenCode diganti profil authorized (`your-model-id`).
- [ ] Verifikasi Android/Termux/proot di perangkat (Poco X8 Pro) — perintah
      persis ada di `docs/opencode-recovery.md`.
- [ ] Live inference dengan provider sah milik pengguna — belum diverifikasi.

Detail root cause, perintah test, dan hasil aktual: `docs/authorized-gateway.md`.

## Konteks Masalah
- **Strip proxy sudah jalan** (commit `4f9b63f`) — header `x-opencode-session` dibuang, engine pakai session kanonik + rotasi WARP IPv6 `/64`
- **MASALAH SEKARANG**: Semua exit WARP cooling (8/32 exit cooling, 1 active, 1 standby) → semua request 429 "Free usage limit reached"
- **Akar**: Cloudflare WARP hanya mendaftarkan ~8 exit per IP, sisanya pending. Kuota free-tier per `/64` habis → cooling 1 jam rolling

## Solusi yang Dibutuhkan: Fallback Proxy Chain (mirip openhop)

### Arsitektur Target
```
Client → Strip Proxy (8123) → Engine (8125) → [WARP Pool] → Jika semua 429 → [Tor / Custom Proxy / Clean Endpoint] → Upstream
```

### Referensi Implementasi (Sudah Ada di Repo/Live)

| File | Lokasi | Fungsi |
|------|--------|--------|
| `egress-strip-proxy.py` | `~/.opencode-proxy/` | Strip `x-opencode-session`, forward ke engine |
| `gateway-launch.sh` | `~/.opencode-proxy/` | Manager engine + strip proxy |
| `config.json` | `~/.opencode-proxy/` | Engine config: `warp: {pool_size:32, stack:ipv6, proxy_fallback:true}` |
| `proxy_chain.py` | `openhop/src/proxy_chain.py` | **Referensi**: Chain WARP → Tor → Custom proxies |
| `tor_manager.py` | `openhop/src/tor_manager.py` | **Referensi**: Start/manage Tor, new circuit per hop |
| `clean_endpoint.py` | `openhop/src/clean_endpoint.py` | **Referensi**: WARP pinned ke IP Cloudflare unthrottled |

### Repo Referensi Utama
1. **openhop** (commit `e796fe9`): https://openhop.cfd/source/tree/src/
   - `proxy_chain.py` — chain logic dengan fallback
   - `tor_manager.py` — Tor lifecycle
   - `warp_keeper.py` — WARP registration pool
2. **leangtg123-art/opencode-unlimited-proxy**: `stack/config.json` → `proxy_fallback: true`, `proxies: ["direct", "http://..."]`

---

## TODO LIST untuk ChatGPT

### 1. Tambah Tor Support ke Engine Config
**File**: `~/.opencode-proxy/config.json` (dan `gateway/config.example.json` di repo)

```json
{
  "warp": { "enabled": true, "stack": "ipv6", "pool_size": 32, "proxy_fallback": true },
  "proxies": [
    "direct",
    "socks5://127.0.0.1:9050"
  ],
  "tor": {
    "enabled": true,
    "control_port": 9051,
    "socks_port": 9050,
    "new_circuit_on_429": true,
    "max_circuits": 10
  },
  "clean_endpoints": [
    "https://cf-unthrottled.example.com"
  ]
}
```

### 2. Install & Manage Tor (Termux)
**File**: `gateway/tor-manager.sh` (baru) — dipanggil dari `gateway-launch.sh`

```bash
# Logic:
# 1. pkg install tor -y
# 2. Generate torrc: SOCKSPort 9050, ControlPort 9051, CookieAuthentication 1
# 3. Start tor daemon
# 4. Verify: curl --socks5 127.0.0.1:9050 https://api.ipify.org
# 5. NEWNYM signal on 429 exhaustion
```

### 3. Modifikasi Engine (opencode2api) — **Butuh Rebuild Binary**
**Catatan**: Engine Go (`opencode2api`) sudah support `proxies` array di config. Cek `--help` atau source `jasonxu114514/opencode2api`.

**Yang perlu ditambahkan di config engine**:
- `proxies` array sudah dibaca (ada di config live)
- `tor` config block (baru) — perlu patch engine Go
- Logic: saat semua WARP exit 429 → round-robin ke `proxies[1:]` (Tor, custom)

**Alternatif tanpa rebuild**: Gunakan `proxy_chain.py` style — strip proxy yang *juga* handle fallback chain sebelum forward ke engine. Tapi engine yang punya logic WARP rotation, jadi lebih bersih di engine.

### 4. Strip Proxy Enhanced (Optional — Fallback di Edge)
**File**: `~/.opencode-proxy/egress-strip-proxy.py`

Tambah logic:
```python
# Jika engine return 429 DAN header X-Warp-Exhausted (custom) → 
# retry ke Tor proxy (socks5://127.0.0.1:9050) dengan header X-Forwarded-For strip
# Max 3 retry across chain
```

### 5. Gateway Launch Integration
**File**: `gateway-launch.sh`
- Start Tor sebelum engine
- Health check Tor (curl via socks5)
- Stop Tor saat stop gateway
- Pass Tor config ke engine via env atau config.json patch

### 6. Repo Sync (Agar Reinstall Bisa)
- Commit `gateway/tor-manager.sh`
- Update `install.sh` download `tor-manager.sh`
- Update `gateway/config.example.json` dengan `tor` + `proxies` defaults
- Push ke `exvhoria/Asanagi-Code`

---

## File yang Harus Dibuat/Diubah

| File | Aksi | Status |
|------|------|--------|
| `gateway/tor-manager.sh` | **BARU** — install/start/stop Tor, NEWNYM | ⬜ |
| `gateway/config.example.json` | Tambah `tor` + `proxies` defaults | ⬜ |
| `gateway-launch.sh` | Integrasi Tor lifecycle | ⬜ |
| `install.sh` | Download `tor-manager.sh`, pkg install tor | ⬜ |
| `egress-strip-proxy.py` | (Optional) Fallback chain di edge | ⬜ |
| **Engine Go rebuild** | (Jika perlu) Tambah `tor` config parsing + fallback logic | ⬜ |

---

## Test Plan (Untuk Verifikasi ChatGPT)

```bash
# 1. Tor hidup
curl --socks5 127.0.0.1:9050 https://api.ipify.org

# 2. Engine config load Tor
curl --noproxy '*' http://127.0.0.1:8125/healthz | jq '.tor'

# 3. Force 429 di WARP (simulasi) → fallback ke Tor
#    Bisa pakai: curl -H "X-Debug-Force-Fallback: tor" ...

# 4. Chat lama (sesi terbakar) via CLI → harus OK lewat Tor
opencode run --model asanagi/deepseek-v4.1-flash-free "say ok"

# 5. Reinstall test
curl -fsSL https://raw.githubusercontent.com/exvhoria/Asanagi-Code/main/install.sh | bash
# → Tor auto-install, gateway up, chat lama jalan
```

---

## Catatan Penting untuk ChatGPT

1. **Termux environment**: `pkg install tor`, binary di `$PREFIX/bin/tor`, config di `$PREFIX/etc/tor/torrc`
2. **PRoot compatibility**: Tor harus jalan di Termux native (bukan proot) — `gateway-launch.sh` sudah handle proot child
3. **No systemd**: Pakai background process + PID file (mirip `gateway-launch.sh` pattern)
4. **Cookie auth**: Tor control port pakai cookie (`/data/data/com.termux/files/home/.tor/control_auth_cookie`)
5. **NEWNYM rate limit**: Tor batasi 10 detik per circuit — handle gracefully
6. **Fallback order**: WARP (pool 32) → Tor (circuit baru) → Custom proxy list → Clean endpoint → Direct (last resort)
7. **Metrics**: Tambah log `fallback_used=tor` / `fallback_used=custom` di `proxy.log` untuk debugging

---

## Resource Links untuk ChatGPT

- openhop source: https://openhop.cfd/source/tree/src/ (download zip: https://openhop.cfd/download/openhop-source-e796fe9.zip)
- opencode2api repo: https://github.com/jasonxu114514/opencode2api
- leangtg123 config: https://raw.githubusercontent.com/leangtg123-art/opencode-termux-unlimited/main/config.example.json
- Asanagi repo: https://github.com/exvhoria/Asanagi-Code (branch `main`)

---

## Current Live State (Untuk Context)

```bash
# Engine
listen: 127.0.0.1:8125
warp: {enabled: true, stack: ipv6, pool_size: 32, proxy_fallback: true}
proxies: ["direct"]

# Strip Proxy
listen: 127.0.0.1:8123 → forward ke 8125
strips: x-opencode-session, x-opencode-session-id, x-session-id

# Models OK: 10/10 free models
# Chat baru: OK
# Chat lama (sesi terbakar): Strip proxy OK, TAPI WARP pool exhausted → 429
```

---

**Kirim file ini + screenshot error ke ChatGPT dengan prompt:**

> "Implementasikan fallback proxy chain (Tor + custom proxies) untuk Asanagi Code gateway. Strip proxy sudah jalan dan strip header sesi. Masalah: WARP pool 32 exit tapi hanya ~8 terdaftar, semuanya cooling 429. Butuh Tor manager + engine config fallback + gateway launch integration. Detail di TODO_ASANGI_FALLBACK_PROXY.md"
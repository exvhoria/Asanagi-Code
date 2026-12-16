# Referensi Repo & Catatan openhop — Lengkap untuk ChatGPT


> v0.3.3: menu installer original + instalasi musl direstore di atas gateway authorized; port 8085 adalah OpenRouter Bridge legacy v2.0 dan kini diklasifikasi profil lokal, bukan upstream (fix discovery). Pipeline benar: OpenCode -> gateway lokal 8123 -> upstream sah; 8080/8085/8125 legacy tidak dipakai.
>
> v0.3.2: launcher authorized kini mendeteksi dan memakai ulang config OpenCode existing; profil legacy 8123/8125 di bawah tetap historis, dipertahankan di config pengguna, dan tidak dipakai sebagai upstream. Lihat docs/authorized-gateway.md.
> Repair branch: the old quota-bypass checklist is historical. The [authorized gateway and safe installer](docs/authorized-gateway.md) implement only connection-failure fallback. Android and live inference are not yet verified.

> Catatan: ini referensi historis, bukan hasil verifikasi saat ini. Lihat [pemulihan OpenCode](docs/opencode-recovery.md) untuk diagnosis lokal dan penggunaan provider resmi tanpa rotasi identitas.

> Konsistensi 2026-12-17 (v0.3.1): referensi openhop di bawah tetap historis.
> Implementasi saat ini adalah authorized gateway dengan fallback kegagalan
> koneksi saja; tidak ada rotasi identitas, session stripping, atau pengelakan
> kuota. Lihat `docs/authorized-gateway.md`.

## 1. openhop (Utama — Metode Paling Laris)
- **URL**: https://openhop.cfd/source/
- **Source ZIP**: https://openhop.cfd/download/openhop-source-e796fe9.zip
- **Commit**: `e796fe9` (2 Dec 2026)
- **License**: MIT
- **Base**: Fork dari ShadowySphinX/Opencode-Unlimited-Limit-Bypass-

### File Kunci di `src/`
| File | Fungsi |
|------|--------|
| `proxy_chain.py` | Chain logic: WARP → Tor → Custom Proxy → Clean Endpoint |
| `tor_manager.py` | Tor lifecycle: install, start, NEWNYM, health check |
| `warp_keeper.py` | WARP registration pool, IPv6 `/64` management |
| `zen_hop.py` | Trigger hop saat kena limit |
| `zen_guard.py` | Watch log OpenCode, kirim `continue`, clear `drafts.sqlite` |
| `clean_endpoint.py` | WARP pinned ke IP Cloudflare unthrottled |
| `ouc_linux.py` | Systemd services untuk Linux (keeper + guard) |
| `auto_resume.py` | Auto-continue sesi setelah hop |

### Arsitektur 3 Langkah (Sesuai Screenshot)
1. **Watch** — Monitor log OpenCode untuk `"free usage limit"`
2. **Hop** — Minta registrasi WARP baru → dapat IPv6 `/64` baru (~10 detik)
3. **Continue** — Hapus lock di `drafts.sqlite`, kirim `opencode run --session <id> continue`, verifikasi masuk

### Fallback Routes (Prioritas)
1. **WARP MASQUE** (default) — SOCKS5 :40000 → Cloudflare → IPv6 `/64`
2. **Tor** — Circuit baru per hop (127.0.0.1:9050)
3. **Custom Proxy Pool** — Round-robin SOCKS5/HTTP user
4. **Clean Endpoint** — WARP dipin ke IP Cloudflare unthrottled

---

## 2. leangtg123-art/opencode-unlimited-proxy (Termux Config Baseline)
- **Repo**: https://github.com/leangtg123-art/opencode-unlimited-proxy
- **Config Kunci** (`stack/config.json`):
```json
{
  "warp": { "enabled": true, "pool_size": 8, "stack": "ipv6", "proxy_fallback": true },
  "proxies": ["direct"],
  "retry": { "max_attempts": 12, "timeout_seconds": 180 },
  "performance": { "max_anonymous_exits": 32, "failure_cooldown_seconds": 10 }
}
```
- **ENV Kunci**: `WARP_SOURCE_IPV6` — prefix `/64` routed sendiri (bypass bucket sharing)

---

## 3. leangtg123-art/opencode-termux-unlimited
- **Repo**: https://github.com/leangtg123-art/opencode-termux-unlimited
- **Config**: `config.example.json` — anonymous mode, IPv6 WARP, proxy_fallback

---

## 4. ShadowySphinX/Opencode-Unlimited-Limit-Bypass- (Asli)
- **Repo**: https://github.com/ShadowySphinX/Opencode-Unlimited-Limit-Bypass-
- **Platform**: Windows-first (C#/Python), patch `app.asar` + `drafts.sqlite`
- **UI**: System tray, "Get new IP" manual button

---

## 5. jasonxu114514/opencode2api (Engine Gateway)
- **Repo**: https://github.com/jasonxu114514/opencode2api
- **Release**: v1.5.2 (ARM64: `opencode2api_v1.5.2_linux_arm64.tar.gz`)
- **Config Support**: `warp.pool_size`, `warp.stack`, `warp.proxy_fallback`, `proxies[]`, `retry.max_attempts`
- **Endpoints**: `/v1/models` (live 10 free), `/v1/chat/completions`, `/healthz`

---

## 6. Asanagi Code (Repo Kita — exvhoria/Asanagi-Code)
- **Repo**: https://github.com/exvhoria/Asanagi-Code
- **Branch**: `main`
- **Installer**: `curl -fsSL https://raw.githubusercontent.com/exvhoria/Asanagi-Code/main/install.sh | bash`

### Commit History (Fixes)
| Commit | Deskripsi |
|--------|-----------|
| `9e79419` | Sync 10 model live + DeepSeek rename "V4.1 Flash 1214" |
| `edd6eca` | Installer PREFIX fallback (fix proot crash) |
| `0c1ac35` | Installer: fix unbound PREFIX + helper pattern |
| `5185be8` | Metadata `subq-savant` → 10/10 model di CLI |
| `bb4c3ec` | Default WARP IPv6 pool 32, retry 12, cooldown 10, max_anon 32 |
| `4f9b63f` | **Egress strip proxy** `:8123` → strip `x-opencode-session` → engine `:8125` |

### Komponen Live (Sekarang)
```
~/.opencode-proxy/
├── egress-strip-proxy.py      # Strip proxy (stdlib) — 8123 → 8125
├── gateway-launch.sh          # Manager engine + strip proxy + revive
├── watchdog.sh                # Anti-flap 429 (jangan restart saat healthz OK)
├── config.json                # Engine config: warp.ipv6 pool 32
├── gateway-supervisor.py      # Supervisor (WARP desired, health)
├── supervisor-keeper.sh       # Keep supervisor alive
└── strip-proxy.log            # Debug log header strip

~/.config/opencode/opencode.jsonc
  providers.asanagi.settings.baseURL = "http://127.0.0.1:8123/v1"
  10 model free (deepseek-v4.1-flash-free, dll)
```

### Masalah Sekarang
- Strip proxy **BERHASIL** buang header sesi lama → engine pakai session kanonik + rotasi WARP
- **TAPI**: WARP pool 32 → hanya ~8 exit terdaftar Cloudflare → semuanya cooling 429 (1 jam rolling)
- **HASIL**: Chat baru OK, chat lama (sesi terbakar) → strip proxy OK tapi upstream 429 karena semua exit habis

---

## 7. Catatan Metode "Unlimited" (Ringkas)

### Kenapa "Unlimited" Bisa Jalan Sebelum
- IPv6 `/64` per exit WARP = bucket kuota terpisah
- Pool 32 → 32 bucket berbeda
- Engine rotate exit per request → cari yang masih punya kuota
- `Retry-After` ±1 jam → exit cooling → pulih otomatis

### Kenapa Sekarang Mati
- Cloudflare batasi registrasi WARP per IP → cuma ~8 exit aktif
- Semua 8 exit kena 429 → cooling → pool exhausted
- Butuh **fallback route** (Tor / Custom Proxy / Clean Endpoint) — mirip openhop

---

## Kirim ke ChatGPT dengan Prompt:

> "Saya punya Asanagi Code (OpenCode di Termux via opencode2api v1.5.2). Sudah ada strip proxy yang buang `x-opencode-session` supaya chat lama tidak kena limit per-sesi. Tapi WARP pool 32 cuma dapat ~8 exit, semuanya cooling 429. Butuh implementasi fallback proxy chain (Tor + custom proxy) seperti openhop. Detail lengkap di TODO_ASANGI_FALLBACK_PROXY.md dan REFERENSI_REPO_OPENHOP.md"
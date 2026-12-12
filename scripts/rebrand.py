#!/usr/bin/env python3
"""
Asanagi Code rebrand patcher - same-length byte patches on the Bun-compiled
OpenCode v2.2.7 binary. Never changes file size. Functional identifiers
(env var names, data dirs, event/export names, headers, spawn commands,
URLs) are protected.

Usage: python3 rebrand.py <src_bin> <dst_bin>

Includes the TUI splash banner patch (string-table region v14
"asanagi code", 444 B at 115329092). Size never changes.
"""
import re
import sys

SRC, DST = sys.argv[1], sys.argv[2]
data = bytearray(open(SRC, 'rb').read())
orig_len = len(data)
log = []
fail = []

def apply(old, new, expect=None, label=''):
    assert len(old) == len(new), f"LENGTH MISMATCH {label}: {len(old)} vs {len(new)}"
    n = data.count(old)
    if expect is not None and n != expect:
        fail.append(f"{label}: expected {expect} hits, found {n}")
        return
    if n == 0:
        fail.append(f"{label}: 0 hits")
        return
    data[:] = data.replace(old, new)
    log.append(f"  x{n:<3} {old.decode('latin1')[:48]!r} -> {new.decode('latin1')[:48]!r}")

# ------------------------------------------------------- root command identity
apply(b'u("opencode",{description:"OpenCode command line interface"',
      b'u("asanagi ",{description:"Asanagi Code command line tools"',
      1, 'root cmd name+desc')

# table-site copy of the root description (code site consumed above)
apply(b'OpenCode command line interface',  b'Asanagi Code command line tools', 1, 'cli desc table')

# ------------------------------------------------------- curated CLI/UI strings
apply(b'Run OpenCode with a message',      b'Run Asanagi Code (headless)',   2, 'run desc')
apply(b'Directory to start OpenCode in',   b'Directory to launch Asanagi in',2, 'directory flag')
apply(b'Upgrade OpenCode to the latest or a specific version',
      b'Upgrade Asanagi Code to the latest or chosen version', 2, 'upgrade desc')
apply(b'Uninstall OpenCode, keeping session data, configuration, and state',
      b'Uninstall Asanagi Code, removing sessions, config, and state files', 2, 'uninstall desc')
apply(b'Could not check for OpenCode updates', b'Could not check for Asanagi updates ', 4, 'update-check')
apply(b'OpenCode update available',        b'Asanagi Code update ready',     2, 'update-avail')
apply(b'updated OpenCode',                 b'updated Asanagi ',              2, 'updated')
apply(b'Loading OpenCode',                 b'Loading Asanagi ',              2, 'splash')
apply(b'Installing OpenCode ',             b'Installing Asanagi  ',          2, 'installing')
apply(b'OpenCode is now connected to ',    b'Asanagi  is now connected to ', 4, 'auth-ok')
apply(b'OpenCode Go',                      b'Asanagi  Go',                   None, 'Go product')
apply(b'OpenCode Console',                 b'Asanagi  Console',              None, 'Console')
apply(b'OpenCode server',                  b'Asanagi service',               None, 'server msg')

# ------------------------------------------------------- TUI identity
apply(b'qb(v,"OpenCode")',                 b'qb(v,"Asanagi ")',              2, 'window title v')
apply(b'qb(a,"OpenCode")',                 b'qb(a,"Asanagi ")',              1, 'window title a')
apply(b'return"OpenCode";',                b'return"Asanagi ";',             1, 'display name fn')
apply(b'agentInfo:{name:"OpenCode"',       b'agentInfo:{name:"Asanagi "',    1, 'agentInfo')
apply(b'OC | ',                            b'AC | ',                         4, 'session title prefix')

# ------------------------------------------------------- system prompts (UTF-8)
apply(b'# Tool Use - OpenCode Specifics',  b'# Tool Use - Asanagi  Specifics', 1, 'prompt header')
apply(b'in OpenCode, a coding agent harness.',
      b'in Asanagi, a coding agent harness. ', 2, 'prompt harness line')

# =====================================================================
# GLOBAL PASS - everything not caught above, with functional protections
# =====================================================================
PROTECT = [
    b'OpenCodeEvent',          # event class + isOpenCodeEvent
    b'OpenCodeTools',          # plugin namespace
    b'OpenCode-User',          # HTTP header OpenCode-User/1.0
    b'-OpenCode-',             # X-OpenCode-Capabilities etc.
    b'Anomaly.OpenCode',       # winget id
    b'OpenCode.make',          # Effect service tag
    b"property 'OpenCode'",    # destructuring error message
    b']??"OpenCode"',          # X-BILLING-INVOKE-ORIGIN default (sent upstream)
]

def build_protected_ranges(buf):
    ranges = []
    for pat in PROTECT:
        start = 0
        while True:
            i = buf.find(pat, start)
            if i < 0:
                break
            ranges.append((i, i + len(pat)))
            start = i + 1
    return ranges

def in_ranges(off, ranges):
    return any(a <= off < b for a, b in ranges)

def global_ascii_pass(buf):
    ranges = build_protected_ranges(buf)
    out = bytearray()
    pos = 0
    count_plain = count_punct = 0
    for m in re.finditer(rb'OpenCode', bytes(buf)):
        s, e = m.span()
        if s < pos:            # already consumed by a punct replacement
            continue
        if in_ranges(s, ranges):
            out += buf[pos:e]
            pos = e
            continue
        if s >= 8 and bytes(buf[s-8:s-4]) == b'\x08\x00\x00\x80':
            # len-8 string-table entry = interned identifier (error class
            # namespace / data-dir name) - never a display string, keep it
            out += buf[pos:e]
            pos = e
            continue
        nxt = buf[e:e+1]
        if nxt in (b':',):     # object key / destructuring - functional
            out += buf[pos:e]
            pos = e
            continue
        if nxt in (b'.', b',', b';', b')', b'!', b'?'):
            out += buf[pos:s] + b'Asanagi' + nxt + b' '
            pos = e + 1
            count_punct += 1
        else:
            out += buf[pos:s] + b'Asanagi '
            pos = e
            count_plain += 1
    out += buf[pos:]
    return out, count_plain, count_punct

data, n_plain, n_punct = global_ascii_pass(data)
log.append(f"  global ASCII: x{n_plain} plain 'Asanagi ', x{n_punct} punct-aware")

def global_utf16_pass(buf):
    o = 'OpenCode'.encode('utf-16-le')
    a = 'Asanagi '.encode('utf-16-le')
    ocomma = (',').encode('utf-16-le')
    ranges = []
    for pat in ['OpenCodeEvent'.encode('utf-16-le')]:
        start = 0
        while True:
            i = buf.find(pat, start)
            if i < 0: break
            ranges.append((i, i + len(pat)))
            start = i + 1
    out = bytearray()
    pos = 0
    cnt = 0
    for m in re.finditer(re.escape(o), bytes(buf)):
        s, e = m.span()
        if s < pos:
            continue
        if any(a_ <= s < b_ for a_, b_ in ranges):
            out += buf[pos:e]; pos = e
            continue
        nxt = buf[e:e+2]
        if nxt == ocomma:
            out += buf[pos:s] + 'Asanagi,'.encode('utf-16-le') + ' '.encode('utf-16-le')
            pos = e + 2
        else:
            out += buf[pos:s] + a
            pos = e
        cnt += 1
    out += buf[pos:]
    return out, cnt

data, n16 = global_utf16_pass(data)
log.append(f"  global UTF-16: x{n16}")

# =====================================================================
# BANNER - string-table region patch (v14 "ASANAGI" 2 baris, art user)
# Region: offset 115329092..115329536 (444 B, 13 entry, slot-locked).
# Entry: [u32 len|0x80000000 jika ASCII][u32 hash24] + data + pad ke 4.
# Aturan: len per entry bebas tapi TIDAK BOLEH melebihi slot aslinya
# (overflow korup header entry berikutnya -> Bun abort()); total region
# tetap 444 B; hash asli tiap entry dipertahankan.
# =====================================================================
import struct as _struct

REGION_OFF, REGION_END = 115329092, 115329536

def _parse_region(buf, off=REGION_OFF, end=REGION_END):
    ents, p = [], off
    while p < end:
        w0, w1 = _struct.unpack_from("<II", buf, p)
        asc = bool(w0 & 0x80000000)
        ln = w0 & 0x7FFFFFFF
        p += 8
        raw = buf[p:p + (ln if asc else ln * 2)]
        p += ln if asc else ln * 2
        p += (-p) % 4
        ents.append({"ascii": asc, "len": ln, "hash": w1,
                     "text": raw.decode("ascii" if asc else "utf-16-le",
                                        errors="replace")})
    return ents

def _build_entry(asc, text, hash24):
    raw = text.encode("ascii") if asc else text.encode("utf-16-le")
    ln = len(text)
    hdr = _struct.pack("<II", (0x80000000 | ln) if asc else ln, hash24)
    return hdr + raw + b"\x00" * ((-(8 + len(raw))) % 4)

# Banner v14: ASCII art 2 baris dari user ("ASANAGI").
# Entri 0-3 = kolom kiri (baris 0-3), entri 4-7 = kolom kanan (baris 0-3);
# renderer top-aligned, kolom kanan mulai setelah blok kiri + 1 spasi.
LEFT = [
    "▀▀▀█ █▀▀ ▀▀▀█ █▀▀▄",   # ASAN baris 1 (18 kolom)
    "▄▄█ ▄▄█ █▄▄█ █  █",    # ASAN baris 2
]
RIGHT = [
    "▀▀▀█ █▀▀▀ ▀█",          # AGI baris 1 (12 kolom)
    "█▄▄█ █▄▀█ █",           # AGI baris 2
]
assert all(len(r) <= 20 for r in LEFT + RIGHT), "baris banner > 20 kolom"

ents = _parse_region(data)
assert len(ents) == 13, f"banner region: {len(ents)} entry (harus 13)"
H = [e["hash"] for e in ents]
assert len(ents[0]["text"]) <= 20, "slot row0 berubah?"

_blank = " " * 20
content = [
    _blank, LEFT[0].ljust(20), LEFT[1].ljust(20), _blank,
    _blank, RIGHT[0].ljust(20), RIGHT[1].ljust(20), _blank,
]
region = _build_entry(True, content[0], H[0])
for i in range(1, 8):
    region += _build_entry(False, content[i], H[i])
for i in range(8, 13):
    region += _build_entry(False, ents[i]["text"], H[i])
assert len(region) == REGION_END - REGION_OFF, len(region)
data[REGION_OFF:REGION_END] = region
log.append(f"  banner: string-table v14 'ASANAGI' 2 baris (region {REGION_OFF}..{REGION_END}, 444 B)")

# Catatan: renderer TUI mengganti karakter ^~_, pada baris banner dengan
# piksel shadow berwarna; breakpoint: h<12 null, w<22, w<44 stacked,
# w>=44 side-by-side (banner ini 31 kolom).

# ------------------------------------------------------- verify & write
assert len(data) == orig_len, "SIZE CHANGED!"
open(DST, 'wb').write(data)
print(f"OK wrote {DST} ({len(data)} bytes, size preserved)")
print("\n--- applied ---")
print('\n'.join(log))
if fail:
    print("\n--- FAILED EXPECTATIONS ---")
    print('\n'.join(fail))
    sys.exit(1)

print("\n--- leftover 'OpenCode' (should be functional only) ---")
left = 0
for m in re.finditer(rb'OpenCode', bytes(data)):
    off = m.start()
    ctx = data[max(0,off-45):off+55]
    ctx = re.sub(rb'[\x00-\x08\x0b-\x1f]', b'.', ctx).decode('latin1')
    left += 1
    if left <= 40:
        print(f"  {off} :: {ctx}")
print(f"  total leftover: {left}")

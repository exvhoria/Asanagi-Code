#!/usr/bin/env python3
"""
Hapus payload gambar dari riwayat sesi OpenCode v2 (SQLite).

Provider OpenAI-compatible tertentu (mis. route GLM/Dahl) menolak part
`{"type":"image_url"}` dengan HTTP 400:

    messages[N].content[0].type has unsupported value "image_url"

Gambar bisa masuk dari lampiran user (`files` berisi base64) atau dari hasil
tool `read` pada file gambar (`{"type":"file","uri":"data:image/..."}`).
Script ini mengganti payload gambar dengan teks placeholder agar sesi bisa
dilanjutkan tanpa mengubah teks percakapan.

Default = dry-run (hanya melaporkan). Tambahkan --apply untuk menulis.
Backup baris yang diubah disimpan sebagai JSON sebelum update.

Contoh:
  python3 clean-session-images.py --db ~/.local/share/opencode/opencode.db \
      --session ses_xxx --apply
  python3 clean-session-images.py --all
"""
import argparse
import json
import os
import sqlite3
import sys
import time

PLACEHOLDER = "[image removed: provider ini tidak mendukung image_url]"
IMG_EXT = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".avif")


def is_image_file(obj):
    if not isinstance(obj, dict):
        return False
    if obj.get("type") == "image":
        return True
    mime = str(obj.get("mime") or "").lower()
    uri = obj.get("uri") or obj.get("url") or obj.get("data") or ""
    if obj.get("type") == "file":
        if mime.startswith("image/"):
            return True
        if isinstance(uri, str) and uri.startswith("data:image"):
            return True
        name = str(obj.get("name") or obj.get("filename") or "").lower()
        if name.endswith(IMG_EXT):
            return True
    return False


def is_image_attachment(obj):
    """Item pada array `files` user (bisa tanpa field type)."""
    if not isinstance(obj, dict):
        return False
    mime = str(obj.get("mime") or "").lower()
    if mime.startswith("image/"):
        return True
    name = str(obj.get("name") or obj.get("filename") or "").lower()
    if name.endswith(IMG_EXT):
        return True
    # Sebagian entri lama tidak punya mime/name; kenali magic base64 umum.
    data = obj.get("data")
    if isinstance(data, str):
        head = data[:16]
        if head.startswith(("/9j/", "iVBORw0KGgo", "R0lGOD", "UklGR", "Qk0")):
            return True
    return False


def sanitize(node):
    """Ganti part gambar di dalam struktur JSON. Return jumlah perubahan."""
    changed = 0
    if isinstance(node, dict):
        for key, value in list(node.items()):
            # metadata hanya untuk tampilan UI, bukan payload provider
            if key in ("metadata", "time"):
                continue
            if key == "content" and isinstance(value, list):
                for i, item in enumerate(value):
                    if is_image_file(item):
                        value[i] = {"type": "text", "text": PLACEHOLDER}
                        changed += 1
                    else:
                        changed += sanitize(item)
            elif key == "files" and isinstance(value, list):
                kept = [x for x in value if not is_image_attachment(x)]
                if len(kept) != len(value):
                    changed += len(value) - len(kept)
                    node[key] = kept
            else:
                changed += sanitize(value)
    elif isinstance(node, list):
        for item in node:
            changed += sanitize(item)
    return changed


def tables(con):
    return {r[0] for r in con.execute("select name from sqlite_master where type='table'")}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.path.expanduser("~/.local/share/opencode/opencode.db"))
    ap.add_argument("--session", action="append", default=[], help="session ID (boleh berulang)")
    ap.add_argument("--all", action="store_true", help="scan semua sesi")
    ap.add_argument("--apply", action="store_true", help="tulis perubahan (default dry-run)")
    ap.add_argument("--backup-dir", default=os.path.expanduser("~/.local/share/opencode/session-image-backups"))
    args = ap.parse_args()

    if not args.all and not args.session:
        ap.error("sebutkan --session <id> atau --all")
    if not os.path.exists(args.db):
        sys.exit(f"DB tidak ditemukan: {args.db}")

    con = sqlite3.connect(args.db, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("pragma busy_timeout=30000")
    present = tables(con)
    targets = []  # (table, rowid, key_desc, session_id, data)
    where = "" if args.all else " where session_id in (%s)" % ",".join("?" * len(args.session))
    params = [] if args.all else args.session

    if "session_message" in present:
        for r in con.execute(f"select rowid, id, session_id, data from session_message{where}", params):
            targets.append(("session_message", r["rowid"], r["id"], r["session_id"], r["data"]))
    if "part" in present:
        for r in con.execute(f"select rowid, id, session_id, data from part{where}", params):
            targets.append(("part", r["rowid"], r["id"], r["session_id"], r["data"]))
    if "session_part" in present:
        for r in con.execute(f"select rowid, message_id, session_id, data from session_part{where}", params):
            targets.append(("session_part", r["rowid"], r["message_id"], r["session_id"], r["data"]))

    per_session = {}
    backups = []
    updates = []
    for table, rowid, key, session_id, raw in targets:
        try:
            data = json.loads(raw)
        except Exception:
            continue
        n = sanitize(data)
        if n:
            per_session[session_id] = per_session.get(session_id, 0) + n
            backups.append({"table": table, "rowid": rowid, "key": key,
                            "session_id": session_id, "data": json.loads(raw)})
            updates.append((table, rowid, json.dumps(data, ensure_ascii=False,
                                                     separators=(",", ":"))))

    for sid, n in sorted(per_session.items(), key=lambda x: -x[1]):
        print(f"{sid}: {n} payload gambar")
    print(f"total: {sum(per_session.values())} payload pada {len(per_session)} sesi")

    if not updates:
        con.close()
        return
    if not args.apply:
        print("dry-run: tidak ada perubahan. Jalankan dengan --apply untuk menulis.")
        con.close()
        return

    os.makedirs(args.backup_dir, exist_ok=True)
    backup_path = os.path.join(args.backup_dir, f"backup-{int(time.time())}.json")
    with open(backup_path, "w", encoding="utf-8") as f:
        json.dump(backups, f, ensure_ascii=False)
    print("backup:", backup_path)

    now = int(time.time() * 1000)
    with con:
        for table, rowid, data in updates:
            if table == "session_message":
                con.execute("update session_message set data=?, time_updated=? where rowid=?", (data, now, rowid))
            else:
                con.execute(f"update {table} set data=? where rowid=?", (data, rowid))
    print(f"OK: {len(updates)} baris diperbarui di {args.db}")
    con.close()


if __name__ == "__main__":
    main()

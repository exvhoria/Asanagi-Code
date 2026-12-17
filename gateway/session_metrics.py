"""Aggregate OpenCode v2 committed metadata without dispatching work or writing to the client database."""
from contextlib import closing
from pathlib import Path
import json
import sqlite3
from statistics import median

_FIELDS = ("model.providerID", "finish", "time.created", "time.streamed",
           "time.completed", "content[0].time.created", "tokens.output",
           "tokens.reasoning", "content[0].type", "model.id", "model.variant")
# Only return the fields needed for aggregate diagnostics. No prompt or tool arguments.
_QUERY = """
SELECT session_id, seq, length(CAST(data AS BLOB)),
       CASE WHEN type='assistant' AND length(CAST(data AS BLOB)) <= 262144
            THEN CASE WHEN json_valid(data) THEN json_extract(data, %s) END END
FROM session_message ORDER BY rowid DESC LIMIT ?
""" % ", ".join("'$." + field + "'" for field in _FIELDS)


def snapshot(db, limit):
    """Read at most limit recent message rows. Errors count turns, recovery counts sessions.

    A recovered session has a successful assistant turn after its latest observed
    error. This cannot establish who initiated that turn or whether output resumed.
    """
    result = dict(state="unavailable", count=0, pairs=0, gap_ms=None, stalls=0, first_ms=None, p95_ms=None,
                  stream_ms=None, tps=None, tool_ms=None, errors=0, recovered=0, pending=0)
    if not db or type(limit) is not int or limit < 1:
        return result
    first, stream, after, rates = [], [], [], []
    latest, failed = {}, set()
    errors = 0
    upcoming, gaps = {}, []
    try:
        path = Path(db).absolute()
        if not path.is_file():
            return result
        # An immutable SQLite connection ignores recent turns in a live WAL.
        # Use the existing shared index or report unavailable while it is missing.
        wal = Path(str(path) + "-wal").exists()
        if wal and not Path(str(path) + "-shm").exists():
            return result
        uri = path.as_uri() + ("?mode=ro" if wal else "?mode=ro&immutable=1")
        with closing(sqlite3.connect(uri, uri=True, timeout=0)) as con:
            con.set_progress_handler(lambda: 1, 150000)
            budget = 8 * 1024 * 1024
            for sid, seq, size, raw in con.execute(_QUERY, (min(limit, 1000),)):
                budget -= size or 0
                if budget < 0:
                    break
                # Descending insertion order. Any intervening row (including
                # user input, compaction, error or a large skipped message)
                # breaks the pair for this session.
                nxt = upcoming.pop(sid, None)
                if not raw or not sid:
                    continue
                (provider, finish, start, end, done, part, output, reasoning,
                 kind, model, variant) = json.loads(raw)
                if provider not in ("asanagi", "opencode-unlimited-proxy"):
                    continue
                if finish == "error":
                    errors += 1
                    failed.add(sid)
                    latest.setdefault(sid, False)
                    continue
                if finish not in ("stop", "tool-calls", "length"):
                    continue
                latest.setdefault(sid, True)
                if not all(type(x) is int for x in (start, part, end)) or not 0 <= start <= part <= end:
                    continue
                if type(seq) is int and isinstance(model, str) and model:
                    identity = (provider, model, variant)
                    if (nxt and finish == "tool-calls" and type(done) is int
                            and nxt[0] > seq and nxt[1] == identity and end <= done <= nxt[2]):
                        gaps.append(nxt[2] - done)
                        result["stalls"] += 121000 <= nxt[2] - end <= 124000
                    upcoming[sid] = (seq, identity, start)
                first.append(part - start)
                stream.append(end - start)
                if type(done) is int and done >= end:
                    after.append(done - end)
                if (kind in ("reasoning", "text") and end > part and
                        all(type(n) is int and n >= 0 for n in (output, reasoning)) and
                        output + reasoning >= 500):
                    rates.append((output + reasoning) * 1000 / (end - part))
    except (OSError, sqlite3.Error, ValueError, TypeError, RecursionError):
        return result
    recovered = sum(latest[sid] for sid in failed)
    result.update(state="ready" if latest else "empty", count=len(first), errors=errors,
                  recovered=recovered, pending=len(failed) - recovered)
    if gaps:
        result.update(pairs=len(gaps), gap_ms=median(gaps))
    if first:
        first.sort()
        result.update(first_ms=median(first), p95_ms=first[(95 * len(first) - 1) // 100],
                      stream_ms=median(stream), tool_ms=median(after) if after else None,
                      tps=round(median(rates), 1) if rates else None)
    return result

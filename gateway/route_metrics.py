"""Passive request diagnostics. Raw log fields never cross the API boundary."""
import json
import re
from datetime import datetime
from pathlib import Path
from statistics import median

_TAIL = 1 << 20
_LEG = re.compile(r"(?:[^:\s]+:)?([0-5][0-9]{2}|transport|timeout):([0-9]{1,9})ms@([a-zA-Z0-9_-]+)(?:[:/@].*)?")
_CANCEL = {"canceled", "cancelled", "client_canceled", "client_cancelled", "client_disconnected"}
_CUSTOM = {"proxy", "custom", "http", "https", "socks", "socks5", "socks5h"}


def _legs(text):
    for token in re.finditer(r"\S+", text):
        m = _LEG.fullmatch(token.group())
        if not m:
            continue
        code, duration, kind = m.groups()
        name = kind.lower()
        if name in _CUSTOM:
            name = "custom"
        elif name not in ("warp", "direct", "tor"):
            name = "other"
        yield name, int(code) if code.isdigit() else code, int(duration)


def _record(line):
    try:
        row = json.loads(line.decode("utf-8"))
        if not isinstance(row, dict) or row.get("event") != "request_routed":
            return
        stamp = datetime.fromisoformat(row["time"]).time().isoformat(timespec="seconds")
        code, ms, outcome = row["status"], row["duration_ms"], row["outcome"]
        if type(code) is not int or not 0 <= code <= 599 or type(ms) is not int or not 0 <= ms < 2**53:
            return
        if not isinstance(outcome, str) or not outcome or not isinstance(row.get("legs", ""), str):
            return
        legs = list(_legs(row.get("legs", "")))
        attempts = row.get("attempts", len(legs) or 1)
        if type(attempts) is not int or not len(legs) <= attempts <= 65535:
            return
    except (KeyError, ValueError, TypeError, RecursionError, OverflowError):
        return
    limited = code == 429 or any(status == 429 for _, status, _ in legs)
    cancelled = code == 499 or outcome in _CANCEL
    success = 200 <= code < 300 and outcome == "success"
    severity = "ok" if success else "error"
    if cancelled or (success and (limited or attempts > 1)):
        severity = "warn"
    event = dict(time=stamp, status=code, route=legs[-1][0] if legs else "other",
                 attempts=attempts, ms=ms, severity=severity, limited=limited, cancelled=cancelled)
    return event, legs, success, row.get("stream") is True


def _recent(log, limit):
    with log.open("rb") as f:
        size = f.seek(0, 2)
        f.seek(max(0, size - _TAIL))
        data = f.read(_TAIL)
    # A clipped first line or a partial append must not contaminate the sample.
    start = data.find(b"\n") + 1 if size > _TAIL else 0
    if size > _TAIL and start == 0:
        return
    end = len(data)
    while end > start and limit > 0:
        pos = data.rfind(b"\n", start, end)
        line = data[max(pos + 1, start):end]
        end = pos
        if not line:
            continue
        record = _record(line)
        if record is not None:
            yield record
            limit -= 1


def snapshot(log: Path, limit: int, threshold: int) -> dict:
    """Summarize newest valid completions. Cancellations are neutral in failure streaks."""
    if type(limit) is not int or type(threshold) is not int or min(limit, threshold) < 1:
        raise ValueError("Sample size and failure threshold must be positive integers")
    result = dict(state="empty", retry_ms=0, incomplete=0, network=0, count=0, successes=0, retries=0, limited=0, recovered=0,
                  cancelled=0, streams=0, failures=0, streak=0, alert=False, median_ms=None,
                  p95_ms=None, routes=[], events=[])
    durations, routes = [], {}
    in_streak = True
    try:
        for event, legs, success, stream in _recent(log, limit):
            if len(result["events"]) < 15:
                result["events"].append(event)
            durations.append(event["ms"])
            result["streams"] += stream
            result["successes"] += success
            result["retries"] += max(0, event["attempts"] - 1)
            if event["attempts"] == len(legs):
                result["retry_ms"] += sum(ms for _, _, ms in legs[:-1])
            else:
                result["incomplete"] += 1
            result["limited"] += event["limited"]
            result["recovered"] += int(event["limited"] and success)
            result["cancelled"] += event["cancelled"]
            if success:
                in_streak = False
            elif not event["cancelled"]:
                result["failures"] += 1
                result["streak"] += in_streak
            # Only attribute attempts and timings explicitly recorded in the leg list.
            for name, code, ms in legs:
                if name not in routes:
                    routes[name] = dict(limited=0, successes=0, network=0), []
                counts, samples = routes[name]
                counts["limited"] += code == 429
                counts["successes"] += isinstance(code, int) and 200 <= code < 300
                network = code in ("timeout", "transport")
                counts["network"] += network
                result["network"] += network
                samples.append(ms)
    except OSError:
        result["state"] = "unavailable"
        return result
    if durations:
        durations.sort()
        n = len(durations)
        result.update(state="ready", count=n, alert=result["streak"] >= threshold,
                      median_ms=median(durations), p95_ms=durations[n - 1 - n // 20])
    for name, (counts, samples) in sorted(routes.items()):
        result["routes"].append(dict(route=name, attempts=len(samples), **counts,
                                     median_ms=median(samples)))
    return result

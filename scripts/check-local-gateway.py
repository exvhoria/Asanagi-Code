#!/usr/bin/env python3
"""Read-only loopback diagnostic; never sends inference or uses a proxy."""
import argparse
import errno
import http.client


def probe(port, path="/healthz", timeout=2.0):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        if response.status == 429:
            return "rate-limited (HTTP 429); respect the provider limit", False
        if 200 <= response.status < 300:
            return f"HTTP {response.status}; endpoint reachable, inference not tested", True
        return f"HTTP {response.status}; endpoint reachable but check did not succeed", False
    except OSError as exc:
        if exc.errno == errno.ECONNREFUSED:
            return "ECONNREFUSED; no connection accepted from this environment", False
        if isinstance(exc, TimeoutError):
            return "timed out", False
        return f"transport error ({type(exc).__name__})", False
    except http.client.HTTPException as exc:
        return f"invalid HTTP response ({type(exc).__name__})", False
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ports", nargs="*", type=int, default=[8123, 8125])
    args = parser.parse_args()
    if any(not 1 <= port <= 65535 for port in args.ports):
        parser.error("ports must be in the range 1–65535")
    all_ok = True
    for port in args.ports:
        summary, ok = probe(port)
        print(f"127.0.0.1:{port}/healthz: {summary}")
        all_ok = all_ok and ok
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

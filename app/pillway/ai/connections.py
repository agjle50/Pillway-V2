"""Keeps internet connections to the AI service OPEN between requests, so each reply skips the
"handshake" (look up the address, connect, agree on encryption) that a fresh connection needs.

Called by: ai/deepseek.py (Sarah's replies, safety checks, memory) and voice/deepseek_voice.py
(Sarah's voice). Both talk to the same address (api.deepseek.com), so they share the connections.

Why (plain words): opening a secure connection costs two or three round trips to the server before
the request can even be sent: often 0.2-0.6 s from home internet. A call makes 3-5 requests per
reply (the reply, the safety check, the voice pieces), and each one used to pay that again.

How:
  * After a request, its connection goes back into a small pool instead of being closed.
  * warm(url, count) opens connections AHEAD of time (when a call starts, and the moment the
    patient starts talking), so they are ready when Sarah's reply is requested.
  * A server closes connections that sit unused. If a kept connection turns out to be closed, the
    request is sent again ONCE on a fresh connection (the server never saw the first try).
  * A connection kept longer than [ai] keep_connections_seconds is not reused (opened again instead).
  * Behind a network proxy (HTTPS_PROXY), or with [ai] reuse_connections = false, nothing is
    pooled: callers use the old way (urllib), exactly as before.
Standard library only: nothing to install.
"""

import contextlib
import http.client
import threading
import time
import urllib.parse
import urllib.request

# errors that mean "this kept connection was already closed by the server": safe to try once more
STALE = (http.client.RemoteDisconnected, http.client.BadStatusLine, BrokenPipeError, ConnectionResetError,
         ConnectionAbortedError)

_idle = {}                  # (scheme, host, port) -> [(connection, time it was put back)]
_lock = threading.Lock()
_warming = set()            # addresses being warmed right now (never two warm-ups at once)


def _settings():
    try:
        from config import get_settings
        return get_settings().ai
    except Exception:
        return None


def _max_idle():
    return float(getattr(_settings(), "keep_connections_seconds", 50.0))


def enabled():
    return bool(getattr(_settings(), "reuse_connections", True))


def _key(url):
    parts = urllib.parse.urlsplit(url)
    scheme = parts.scheme.lower()
    port = parts.port or (443 if scheme == "https" else 80)
    return scheme, parts.hostname, port


def usable(url):
    """True when `url` can go through the pool (http/https, no proxy in the way, switched on)."""
    try:
        scheme, host, _port = _key(url)
    except ValueError:
        return False
    if scheme not in ("http", "https") or not host or not enabled():
        return False
    proxies = urllib.request.getproxies()
    if proxies.get(scheme) and not urllib.request.proxy_bypass(host):
        return False                # a proxy would be skipped: keep the old (urllib) way
    return True


def _open(key, timeout):
    scheme, host, port = key
    if scheme == "https":
        from .deepseek import _ssl_context
        connection = http.client.HTTPSConnection(host, port, timeout=timeout, context=_ssl_context())
    else:
        connection = http.client.HTTPConnection(host, port, timeout=timeout)
    connection.connect()
    return connection


def _take(key):
    """A kept connection for this address (the newest one), or None. Old ones are closed."""
    now = time.monotonic()
    with _lock:
        kept = _idle.get(key, [])
        while kept:
            connection, since = kept.pop()
            if now - since <= _max_idle():
                return connection
            connection.close()
    return None


def _give_back(key, connection):
    with _lock:
        _idle.setdefault(key, []).append((connection, time.monotonic()))


def idle_count(url):
    with _lock:
        return len(_idle.get(_key(url), []))


def warm(url, count=2):
    """Open up to `count` connections to `url` in the background, so the next requests are instant.
    Never raises, never blocks the caller."""
    if count <= 0 or not usable(url):
        return
    key = _key(url)
    with _lock:
        if key in _warming:
            return
        _warming.add(key)

    def work():
        try:
            now = time.monotonic()
            with _lock:             # drop kept ones that are about to be too old to use
                kept = _idle.get(key, [])
                fresh = [(c, t) for c, t in kept if now - t <= _max_idle() * 0.8]
                for connection, _t in kept:
                    if (connection, _t) not in fresh:
                        connection.close()
                _idle[key] = fresh
                missing = count - len(fresh)
            for _ in range(max(0, missing)):
                _give_back(key, _open(key, 10))
        except Exception as error:      # no internet etc.: the request itself will report it
            try:
                from .. import debug_log
                debug_log.log("ai", "couldn't open a connection ahead of time",
                              error=f"{type(error).__name__}: {error}"[:120])
            except Exception:
                pass
        finally:
            with _lock:
                _warming.discard(key)
    threading.Thread(target=work, daemon=True).start()


@contextlib.contextmanager
def post(url, body, headers, timeout):
    """POST `body` (bytes) and yield the http.client response (read it as it arrives).

    The connection is kept for the next request only if the response was read to the end.
    Raises OSError/http.client errors like urllib would (the caller turns them into plain words)."""
    key = _key(url)
    parts = urllib.parse.urlsplit(url)
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    response = connection = None
    for attempt in (1, 2):
        connection = _take(key) if attempt == 1 else None
        reused = connection is not None
        if connection is None:
            connection = _open(key, timeout)
        try:
            if connection.sock is not None:
                connection.sock.settimeout(timeout)
            connection.request("POST", path, body=body, headers=headers)
            response = connection.getresponse()
            break
        except STALE as error:
            connection.close()
            if not reused:
                raise
            # the server had closed this kept connection: try once more on a fresh one
            try:
                from .. import debug_log
                debug_log.log("ai", "kept connection had been closed: sent again on a new one",
                              error=type(error).__name__)
            except Exception:
                pass
        except BaseException:
            connection.close()
            raise
    finished = False
    try:
        yield response
        finished = True
    finally:
        if finished and response.isclosed() and not response.will_close:
            _give_back(key, connection)       # read to the end: ready for the next request
        else:
            connection.close()


def close_all():
    """Close every kept connection (tests; also safe to call when the app quits)."""
    with _lock:
        for kept in _idle.values():
            for connection, _since in kept:
                connection.close()
        _idle.clear()

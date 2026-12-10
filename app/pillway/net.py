"""Kept-open HTTPS connections, for speed ([ai] keep_connections_open).

Why: measured on the owner's PC, every request to DeepSeek opened a brand-new secure connection,
~0.3 s each time (Sarah's voice: 0.33 s to connect + 1.25 s to her first sound; the AI reply too).
DeepSeek keeps an idle connection open for at least 60 s, longer than the pauses in a call, so a
connection is reused instead, and opened as a call starts (warm).

Called by: ai/deepseek.py (Sarah's replies, the safety check) and voice/deepseek_voice.py (her voice).
Errors look exactly like urllib's (HTTPError with .code and a readable body; URLError when the
service can't be reached), so the app's error messages don't change.
Not used behind a proxy (only urllib knows the proxy settings) or for plain-http local AI servers.
"""
import http.client
import io
import os
import queue
import urllib.error
import urllib.parse

from config import get_settings

_idle = {}                      # host -> idle connections (newest first)
DROPPED = (http.client.RemoteDisconnected, http.client.BadStatusLine, ConnectionResetError,
           ConnectionAbortedError, BrokenPipeError)


def enabled(url):
    """Kept connections for this address? (setting on, https, no proxy in the way)"""
    if not getattr(get_settings().ai, "keep_connections_open", True):
        return False
    if urllib.parse.urlsplit(url).scheme != "https":
        return False
    return not any(os.environ.get(name) for name in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"))


def _context():
    from .ai.deepseek import _ssl_context
    return _ssl_context()


def _pool(host):
    return _idle.setdefault(host, queue.LifoQueue())


def _take(host, timeout):
    pool = _pool(host)
    while True:
        try:
            conn = pool.get_nowait()
        except queue.Empty:
            return http.client.HTTPSConnection(host, timeout=timeout, context=_context())
        if conn.sock is not None:
            conn.sock.settimeout(timeout)
            return conn
        conn.close()


def release(conn, response):
    """Give the connection back once its answer has been read to the end (or close it)."""
    if response is not None and not response.will_close and conn.sock is not None:
        _pool(conn.host).put(conn)
    else:
        conn.close()


def drop_all():
    """Close every idle connection (tests, a fresh start)."""
    for pool in list(_idle.values()):
        while True:
            try:
                pool.get_nowait().close()
            except queue.Empty:
                break


def warm(base_url, count=1, timeout=10.0):
    """Open `count` connections now (a call is starting), so the first reply doesn't pay for them."""
    if not enabled(base_url):
        return
    host = urllib.parse.urlsplit(base_url).netloc
    for _ in range(count):
        conn = http.client.HTTPSConnection(host, timeout=timeout, context=_context())
        try:
            conn.connect()
        except OSError:
            conn.close()
            return                       # offline now: requests will simply connect (and fail) later
        _pool(host).put(conn)


def open_post(url, body, headers, timeout):
    """POST and return (conn, response) with the answer still to be read (it can be streamed).
    Call release(conn, response) when done. A connection the server dropped while idle is replaced
    once, silently. HTTP errors raise urllib.error.HTTPError, like urlopen."""
    parts = urllib.parse.urlsplit(url)
    path = parts.path + (f"?{parts.query}" if parts.query else "")
    for attempt in (1, 2):
        conn = _take(parts.netloc, timeout)
        reused = conn.sock is not None
        try:
            conn.request("POST", path, body, headers)
            response = conn.getresponse()
        except DROPPED:
            conn.close()
            if attempt == 1 and reused:
                continue
            raise
        except TimeoutError:
            conn.close()
            raise
        except OSError as error:            # couldn't connect at all: same as urlopen
            conn.close()
            raise urllib.error.URLError(error) from None
        if response.status >= 400:
            data = response.read()
            release(conn, response)
            raise urllib.error.HTTPError(url, response.status, response.reason, response.headers, io.BytesIO(data))
        return conn, response


def post_json(url, body, headers, timeout):
    """POST and read the whole JSON answer."""
    import json
    conn, response = open_post(url, body, headers, timeout)
    try:
        data = response.read()
    except BaseException:
        conn.close()
        raise
    release(conn, response)
    return json.loads(data.decode("utf-8"))

"""
线程本地 HTTP keep-alive 连接，避免每次翻译都建连/拆连。
"""
from __future__ import annotations

import http.client
import ssl
import threading
from urllib.parse import urlparse

_local = threading.local()


def _conn_key(url: str) -> tuple[str, str, int]:
    p = urlparse(url)
    host = p.hostname or ""
    port = p.port or (443 if p.scheme == "https" else 80)
    return p.scheme or "http", host, port


def get_connection(url: str, timeout: int | float) -> http.client.HTTPConnection:
    """Return a thread-local keep-alive connection for the URL's host."""
    scheme, host, port = _conn_key(url)
    pool: dict = getattr(_local, "conns", None)
    if pool is None:
        pool = {}
        _local.conns = pool
    key = (scheme, host, port)
    conn = pool.get(key)
    if conn is not None:
        return conn
    if scheme == "https":
        conn = http.client.HTTPSConnection(
            host,
            port,
            timeout=timeout,
            context=ssl.create_default_context(),
        )
    else:
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
    pool[key] = conn
    return conn


def drop_connection(url: str) -> None:
    """Close and discard the thread-local connection (call after errors)."""
    pool: dict | None = getattr(_local, "conns", None)
    if not pool:
        return
    key = _conn_key(url)
    conn = pool.pop(key, None)
    if conn is not None:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass

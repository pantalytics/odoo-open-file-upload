"""A one-answer HTTP server that breaks the rules a bucket keeps."""

from __future__ import annotations

import socket
import threading
from contextlib import contextmanager


@contextmanager
def answers(*raw: bytes):
    """Serve each of ``raw`` to one connection, in order, then hang up on the rest."""
    listener = socket.create_server(("127.0.0.1", 0))
    sent: list[int] = []

    def serve() -> None:
        for answer in raw:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            with conn:
                conn.recv(65536)
                at = 0
                try:
                    while at < len(answer):
                        at += conn.send(answer[at : at + 65536])
                except OSError:
                    pass
                sent.append(at)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{listener.getsockname()[1]}", sent
    finally:
        listener.close()


def http(status: str, body: bytes = b"", **headers: str) -> bytes:
    lines = [f"HTTP/1.1 {status}"]
    headers.setdefault("content_length", str(len(body)))
    lines += [f"{k.replace('_', '-')}: {v}" for k, v in headers.items()]
    return "\r\n".join(lines).encode() + b"\r\n\r\n" + body

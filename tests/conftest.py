"""Shared fixtures: a local S3 server (moto) for the round-trip tests.

moto does not check signatures, so it proves that our requests are well
formed and that the flow works, not that a provider accepts our signatures.
The signatures themselves are checked against AWS's published examples in
test_sigv4.py; expiry is checked at unit level.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from odoo_open_file_upload import Bucket

SECRET = b"s" * 32


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def moto_endpoint():
    pytest.importorskip("moto")
    exe = shutil.which("moto_server", path=str(Path(sys.executable).parent)) or shutil.which(
        "moto_server"
    )
    if exe is None:
        pytest.skip("moto_server not installed (pip install 'moto[server]')")
    port = _free_port()
    env = {**os.environ, "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"}
    proc = subprocess.Popen(
        [exe, "-H", "127.0.0.1", "-p", str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
    )
    endpoint = f"http://127.0.0.1:{port}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.time() + 30
    while True:
        try:
            opener.open(endpoint + "/", timeout=1).close()
            break
        except OSError:
            if time.time() > deadline or proc.poll() is not None:
                proc.kill()
                pytest.fail("moto_server did not start")
            time.sleep(0.2)
    yield endpoint
    proc.terminate()
    proc.wait(timeout=10)


@pytest.fixture(autouse=True)
def _no_proxy_for_localhost(monkeypatch):
    # urllib honours HTTP(S)_PROXY; the tests only ever talk to 127.0.0.1
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")


@pytest.fixture
def bucket(moto_endpoint, request):
    name = "test-" + request.node.name.lower().replace("_", "-")[:40].strip("-")
    # moto knows AWS regions only; Hetzner uses fsn1, nbg1, hel1
    b = Bucket(moto_endpoint, "eu-central-1", name, "test-access", "test-secret")
    config = (
        "<CreateBucketConfiguration><LocationConstraint>eu-central-1</LocationConstraint>"
        "</CreateBucketConfiguration>"
    )
    b._call(
        "PUT", body=config.encode(), headers={"content-type": "application/xml"}
    )  # create the bucket in moto; products get theirs made
    return b

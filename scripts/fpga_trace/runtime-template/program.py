"""Shared Vivado hardware-server session management for AES experiments."""
from contextlib import contextmanager

from datetime import datetime, timezone

import hashlib

import json

import os

from pathlib import Path

import re

import shutil

import signal

import socket

import subprocess

import time

ROOT = next(parent for parent in Path(__file__).resolve().parents if (parent / "AGENTS.md").is_file())

def server_available(server):
    """Check the owned server's listener before reusing it for another image."""
    host, port = server.rsplit(":", 1)
    try:
        with socket.create_connection((host, int(port)), timeout=1):
            return True
    except OSError:
        return False

@contextmanager
def _temporary_server(log_path):
    """Own and clean up a fresh server without changing an existing server."""
    executable = shutil.which("hw_server")
    if executable is None:
        raise RuntimeError("hw_server is not on PATH; load the Vivado environment first")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            # No idle exit: a campaign may capture baseline for many hours
            # before reusing this same server to load the CM image.
            [executable, "-s", f"tcp:127.0.0.1:{port}", "-p0"],
            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            deadline = time.monotonic() + 15
            while True:
                if process.poll() is not None:
                    raise RuntimeError(f"hw_server exited before listening; see {log_path}")
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                        break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise RuntimeError(f"hw_server did not start; see {log_path}")
                    time.sleep(0.1)
            yield f"localhost:{port}"
        finally:
            # Xilinx's executable can be a shell wrapper. Killing only that
            # shell leaves its real server alive and its USB/JTAG lock held.
            # This session owns its complete process group, even if the wrapper
            # already exited, so terminate every member before returning.
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            finally:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()

@contextmanager
def programming_session(log_path, server=None, target=None):
    """Reuse one server for several explicit SRAM programming operations.

    An externally selected server is never stopped. A private server and all
    wrapper children are stopped on normal return, failure, or interruption.
    """
    server = server or os.environ.get("SASEBO_HW_SERVER")
    target = target or os.environ.get("SASEBO_HW_TARGET")
    if target and not server:
        server = target.split("/", 1)[0]
    if server:
        yield server
        return
    log_path = Path(log_path).resolve()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with _temporary_server(log_path) as selected:
        yield selected


def implementation_root(default_root):
    """Use a historical source tree only when explicitly selected; verify all hashes normally."""
    value = os.environ.get("AES_IMAGE_SOURCE_ROOT")
    selected = Path(value).resolve() if value else Path(default_root).resolve()
    if not (selected / "rtl/spinal").is_dir() or not (selected / "firmware/sdk").is_dir():
        raise ValueError(f"Invalid implementation source root: {selected}")
    return selected

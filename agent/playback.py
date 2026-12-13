"""Authenticated, TLS-only access to completed MP4 files (never arbitrary paths)."""
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import re
import secrets
import ssl
import subprocess
import threading


def byte_range(value, size):
    if not value:
        return 0, size - 1
    match = re.fullmatch(r'bytes=(\d*)-(\d*)', value)
    if not match or not any(match.groups()):
        raise ValueError('Invalid range')
    first, last = match.groups()
    if not first:
        if int(last) <= 0:
            raise ValueError('Invalid suffix')
        return max(0, size - int(last)), size - 1
    start = int(first)
    end = min(int(last), size - 1) if last else size - 1
    if start > end or start >= size:
        raise ValueError('Unsatisfiable range')
    return start, end


class PlaybackServer:
    def __init__(self, root, port, bind='0.0.0.0', state_root=None, guard=None, storage_only=False):
        raise RuntimeError("Unavailable in the public portfolio edition.")

    def info(self):
        info = {'port': self.server.server_port, 'fingerprint': self.fingerprint, 'token': self.token}
        if self.guard:
            info.update(storage_id=self.guard.storage_id, storage_only=self.storage_only)
        return info

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

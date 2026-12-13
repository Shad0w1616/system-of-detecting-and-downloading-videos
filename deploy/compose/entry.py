"""Bootstrap the Linux Compose deployment, then exec the selected service."""
import ipaddress
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys

STATE = Path('/run/les')
MANAGE = [sys.executable, '/app/coordinator/manage.py']


def persistent_secret(name):
    path = STATE / name
    if not path.exists():
        temporary = path.with_suffix('.tmp')
        temporary.write_text(secrets.token_urlsafe(48))
        temporary.replace(path)
    return path.read_text().strip()


def initialize():
    raise RuntimeError("Unavailable in the public portfolio edition.")


def main():
    raise SystemExit("LES portfolio edition. Runtime is disabled.")


if __name__ == '__main__':
    main()

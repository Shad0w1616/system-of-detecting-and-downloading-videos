"""Optional TCP bridge for Docker Desktop and Windows host-only VMs."""
import argparse
import hashlib
import hmac
import ipaddress
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import select
import socket
import sys
from threading import Thread


def pump(source, destination):
    try:
        while data := os.read(source, 65536):
            if isinstance(destination, socket.socket):
                destination.sendall(data)
            else:
                while data:
                    data = data[os.write(destination, data):]
    except OSError:
        pass
    finally:
        if isinstance(destination, socket.socket):
            try:
                destination.shutdown(socket.SHUT_WR)
            except OSError:
                pass


class Relay(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_CONNECT(self):
        raise RuntimeError("Unavailable in the public portfolio edition.")


def client(relay, host, port):
    raise RuntimeError("Unavailable in the public portfolio edition.")


def main():
    raise SystemExit("LES portfolio edition. Runtime is disabled.")


if __name__ == '__main__':
    main()

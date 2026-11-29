#!/usr/bin/env python3
"""Carry a private Unix stream over SSH stdin/stdout without framing changes."""
import argparse
import os
import socket
import sys
import threading

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--socket", required=True)
    args = ap.parse_args()
    peer = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        peer.connect(args.socket)
    except OSError as exc:
        print(f"stdio relay: connect: {exc}", file=sys.stderr)
        return 1
    failed = threading.Event()

    def forward_input():
        try:
            while True:
                data = os.read(0, 65536)
                if not data:
                    break
                peer.sendall(data)
        except OSError as exc:
            failed.set()
            print(f"stdio relay: input: {exc}", file=sys.stderr)
            try:
                peer.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        finally:
            try:
                peer.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    writer = threading.Thread(target=forward_input, daemon=True)
    writer.start()
    try:
        while True:
            data = peer.recv(65536)
            if not data:
                break
            view = memoryview(data)
            while view:
                count = os.write(1, view)
                if count <= 0:
                    raise OSError("stdout closed")
                view = view[count:]
    except OSError as exc:
        failed.set()
        print(f"stdio relay: output: {exc}", file=sys.stderr)
    finally:
        try:
            peer.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        peer.close()
    return int(failed.is_set())

if __name__ == "__main__":
    raise SystemExit(main())

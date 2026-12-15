"""Minimaler Telnet-Client gegen das Liquidsoap-Kontroll-Interface.

Voice-Clips landen in der request.queue mit id "voice":
    voice.push /onair/<clip>.mp3
"""

import logging
import socket

from config import S

log = logging.getLogger("radiomatically.queue")


def push_clip(onair_path: str) -> None:
    """Schiebt einen Clip in die Liquidsoap-Queue (blockierend, kurz)."""
    with socket.create_connection((S.LS_TELNET_HOST, S.LS_TELNET_PORT),
                                  timeout=10) as sock:
        sock.settimeout(10)
        cmd = f"voice.push {onair_path}\n".encode()
        sock.sendall(cmd)
        response = b""
        try:
            while b"\n" not in response:
                chunk = sock.recv(1024)
                if not chunk:
                    break
                response += chunk
        except socket.timeout:
            pass
        log.info("Queue push: %s -> %s", onair_path, response.decode(errors="replace").strip())

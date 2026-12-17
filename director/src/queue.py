"""Minimaler Telnet-Client gegen das Liquidsoap-Kontroll-Interface.

Voice-Clips landen in den request.queues des Playouts:
    breaks.push /onair/<clip>.mp3   Host-Breaks (wartet das Lied ab)
    news.push   /onair/<clip>.mp3   News (unterbricht exakt, M0.5.3)

Dazu der Playlist-Skip (M0.5.2c):
    music.skip                     laufenden Track sofort abschneiden
    (playlist(id="music", register_server_commands ist Default, in
    src/libs/playlist.liq im Savonet-Repo v2.4.7 verifiziert)
"""

import logging
import socket

from config import S

log = logging.getLogger("radiomatically.queue")


def _telnet(cmd: str) -> str:
    """Kommando senden, Antwort lesen (blockierend, kurz)."""
    with socket.create_connection((S.LS_TELNET_HOST, S.LS_TELNET_PORT),
                                  timeout=10) as sock:
        sock.settimeout(10)
        sock.sendall((cmd + "\n").encode())
        response = b""
        try:
            while b"\n" not in response:
                chunk = sock.recv(1024)
                if not chunk:
                    break
                response += chunk
        except socket.timeout:
            pass
        return response.decode(errors="replace").strip()


def push_clip(onair_path: str, queue_id: str = "breaks") -> None:
    """Schiebt einen Clip in eine Liquidsoap-Queue."""
    response = _telnet(f"{queue_id}.push {onair_path}")
    log.info("Queue push: %s -> %s", onair_path, response)


def skip_source(source_id: str = "music") -> None:
    """Schneidet den laufenden Track einer Quelle sofort ab.

    Der naechste Track kommt aus der (ggf. frisch geschnittenen)
    Playlist. Fuer den manuellen Sprung (directorctl truth-jump): Der
    falsche Song soll nicht ausspielen, sondern direkt der korrekte
    kommen. Der crossfade-Operator macht den Rand wie bei jedem
    Trackwechsel.
    """
    response = _telnet(f"{source_id}.skip")
    log.info("Skip: %s -> %s", source_id, response)

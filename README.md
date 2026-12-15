# Radiomatically

24/7-Radiosender fürs Homelab: ein KI-Host, der zwischen den Songs dazwischenquatscht, Musik aus der eigenen Bibliothek, News zur vollen Stunde. Läuft als Docker-Compose-Stack auf `vm-services`, Empfang über den Icecast-Stream im LAN/Tailnet. Nicht öffentlich (GEMA). **Stationsprache: Englisch** (Entscheidung 15.12.2026).

## Architektur

```
                ┌──────────────────────── vm-services ────────────────────────┐
                │                                                              │
  llama.cpp API │   director (Python)         liquidsoap          icecast     │
  (vm-intell.,  │   - Programmpläne (Clock)   - Playlist (watch)  - :8000     │
  10.0.0.50) ◄──┤   - Host-Lines (LLM)        - Voice-Queue       Mount:     │
                │   - TTS + ffmpeg-Post        - Telnet :1234       /radio-    │
   Musik (NFS) ─┴─► - News (RSS + LLM)      ◄─┘                    matically  │
                                                    │                .mp3     │
                                                    └── ducking/fallback       │
                │                                                             │
                └────────────────────┬────────────────────────────────────────┘
                                     │  http://10.0.0.30:8000/radiomatically.mp3
                          Tailnet/LAN: jede Radio-App, VLC, Browser
```

Drei Container, bewusst getrennt, damit der Stream weiterläuft, während am Director geschraubt wird:

| Container | Rolle | Prinzip |
|---|---|---|
| `icecast` | Stream-Endpoint :8000, Mount `/radiomatically.mp3` | boring, nie anfassen |
| `liquidsoap` | Playout: Musik-Playlist (watch-mode), Voice-Queue per Telnet, Crossfade | boring, stabil |
| `director` | Python: Programmpläne, Host-Lines (LLM), TTS, News, ffmpeg-Post-Processing | hier wird iteriert |

Der Director schiebt fertige Voice-Clips per Telnet in die Liquidsoap-Queue (`voice.push /onair/...`). Bricht der Director ab, läuft der Sender einfach mit Musik weiter.

## Quickstart (vm-services)

```bash
git clone https://github.com/Jakobgab/radiomatically.git && cd radiomatically
cp .env.example .env        # Passwörter + Musikpfad eintragen!
docker compose build
docker compose up -d
```

- Stream: `http://10.0.0.30:8000/radiomatically.mp3` (im Tailnet/LAN, z. B. VLC)
- Status: `http://10.0.0.30:8000/` (Icecast-WebUI)
- Director-API: `http://10.0.0.30:8010/now-playing`

Wichtig: `MUSIC_DIR` in `.env` muss auf den NFS-Mount von `tank/jellyfin-media/musik` zeigen (dort, wo ihn vm-services sieht).

## TTS-Probeclips (Engine-Entscheidung)

Der Director hat ein pluggables TTS-Interface (`director/src/engines/`). **Stationsprache ist Englisch** (bessere Bandnamen-Aussprache, bessere Stimmenauswahl; deutsche ORF-Schlagzeilen übersetzt der LLM für die News). Vor der Entscheidung einmal auf einer Maschine mit Internet (z. B. vm-intelligence) rendern und anhören:

```bash
cd scripts
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-piper.txt       # Rückfall-Engine, rendert sicher
python3 probe_clips.py --engine piper
# Kokoro (Top-Kandidat für Englisch; Modell ~330 MB, einmalig: apt install espeak-ng):
pip install -r requirements-kokoro.txt
python3 probe_clips.py --engine kokoro [--voice am_fenrir]
# Chatterbox / Qwen3-TTS je nach Lust (schwer, ~1,5-2 GB Download je Engine):
python3 probe_clips.py --engine chatterbox
python3 probe_clips.py --engine qwen3
```

Alle Clips landen in `scripts/probe_out/` mit identischem Text (Uhrzeiten, Bandnamen, Zahlen als Stolpersteine). Nach dem Hören in `.env` `TTS_ENGINE=` setzen.

## Konfiguration

Alle Einstellungen über `.env` (siehe `.env.example`). Design-Details, Programmschema und Referenzen: [docs/DESIGN.md](docs/DESIGN.md).

## Status / Roadmap

- [x] Grundgerüst: Compose-Stack, Icecast, Liquidsoap-Playout, Director-Skelett
- [x] TTS-Interface + Piper-Engine (Rückfall, englische Stimme ryan-high)
- [x] Stationsprache Englisch (15.12.2026)
- [ ] TTS-Engine-Entscheidung nach Probeclips (Kokoro / Chatterbox / Qwen3 vs. Piper)
- [ ] Persona / Host-Charakter ausarbeiten (bewusst auf später verschoben)
- [ ] Ducking (Stimme über Musik) statt Unterbrechung, sobald Liquidsoap-Version verifiziert
- [ ] AudioMuse-Mood-Daten für tageszeitbasierte Song-Auswahl einbinden
- [ ] Jingles / Station-IDs, Wetter

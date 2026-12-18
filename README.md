# Radiomatically

24/7-Radiosender fürs Homelab: KI-Hosts, die zwischen den Songs dazwischenquatschen, Musik aus der eigenen Bibliothek, News zur vollen Stunde. Läuft als Docker-Compose-Stack auf `vm-services`, Empfang über den Icecast-Stream im LAN/Tailnet. Nicht öffentlich (GEMA). **Stationsprache: Englisch** (Entscheidung 15.12.2026). **On air heißt der Sender The B-Side** (Entscheidung 18.12.2026); *Radiomatically* ist nur der Projektname (SPEC 0) und wird nie gesagt.

## Architektur

```
                ┌──────────────────────── vm-services ────────────────────────┐
                │                                                              │
  llama.cpp API │   director (Python)         liquidsoap          icecast     │
  (vm-intell.,  │   - Programmpläne (Clock)   - Playlist (watch)  - :8000     │
  10.0.0.50) ◄──┤   - Host-Lines (LLM)        - Voice-Queue       Mount:     │
                │   - TTS + ffmpeg-Post        - Telnet :1234     /thebside    │
   Musik (NFS) ─┴─► - News (RSS + LLM)      ◄─┘                    .mp3       │
                                                    │                         │
                                                    └── ducking/fallback       │
                │                                                             │
                └────────────────────┬────────────────────────────────────────┘
                                     │  http://10.0.0.30:8000/thebside.mp3
                          Tailnet/LAN: jede Radio-App, VLC, Browser
```

Drei Container, bewusst getrennt, damit der Stream weiterläuft, während am Director geschraubt wird:

| Container | Rolle | Prinzip |
|---|---|---|
| `icecast` | Stream-Endpoint :8000, Mount `/thebside.mp3` | boring, nie anfassen |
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

- Stream: `http://10.0.0.30:8000/thebside.mp3` (im Tailnet/LAN, z. B. VLC)
- Status: `http://10.0.0.30:8000/` (Icecast-WebUI)
- Director-API: `http://10.0.0.30:8010/now-playing`

Wichtig: `MUSIC_DIR` in `.env` muss auf den NFS-Mount von `tank/jellyfin-media/musik` zeigen (dort, wo ihn vm-services sieht).

## Hosts (Host-Modell v3)

Zwei Hosts (station.yaml `hosts:`), PRO Show-Format genau einer (formats.yaml `host:`):

- **Matto** (Stations-Default): sharp-tongued, deadpan, im Stil von darkviperau.
- **Benni** (seit M0.5.10): lustig, leicht aggressiv, moderiert die High-Energy-Rock-Formate 13-17 und beleidigt das Publikum gern grundlos; kündigt er Billy Idol an, bekennt er jedes Mal aggressiv seine Fucking-Liebe (Pflicht-Regel, `song_rules`).

News-Hosts sind davon getrennt (`news_hosts: [matto, benni]`): Die Bulletin-Blöcke alternieren logisch, bei den News gilt bewusst KEINE Persona, nur die Stimme. Stimmen je Host per Namenskonvention `<state>/voice/<host_id>.wav`.

## TTS: llama-server auf der P100 (Empfehlung)

Orpheus ist aus dem aktuellen llama.cpp entfernt worden; der Plan ist stattdessen ein **zweiter llama-server auf vm-intelligence** mit einem TTS-GGUF (Empfehlung: ZONOS3-Mini oder Chatterbox Turbo, Details und Compose-Snippet in [docs/DESIGN.md](docs/DESIGN.md)). Der Director spricht ihn per HTTP an (`llamacpp`-Engine, OpenAI-kompatibel).

## TTS-Probeclips (Engine-Entscheidung)

Der Director hat ein pluggables TTS-Interface (`director/src/engines/`). **Stationsprache ist Englisch** (bessere Bandnamen-Aussprache, bessere Stimmenauswahl; deutsche ORF-Schlagzeilen übersetzt der LLM für die News). Vor der Entscheidung auf einer Maschine mit Internet (z. B. vm-intelligence) rendern und anhören:

```bash
cd scripts
# llama.cpp-TTS (Empfehlung; kein venv nötig, nur Standardbibliothek):
python3 probe_clips.py --engine llamacpp --url http://10.0.0.50:8081 \
    --voice Savannah_en-American_F_1,Imogen_en-British_F_1
# Chatterbox Turbo als zweiter TTS-Server (Port 8082, optional):
python3 probe_clips.py --engine llamacpp --url http://10.0.0.50:8082 --voice default
# Server-Default-Stimme (per --tts-voice im Server gesetzt):
python3 probe_clips.py --engine llamacpp --voice ""

# Rückfall Piper (falls gerade keine GPU frei ist):
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-piper.txt       # Rückfall-Engine, rendert sicher
python3 probe_clips.py --engine piper
```

Alle Clips landen in `scripts/probe_out/` mit identischem Text (Uhrzeiten, Bandnamen, Zahlen als Stolpersteine). Nach dem Hören in `.env` `TTS_ENGINE=llamacpp` plus `LLAMACPP_TTS_*` setzen.

## Konfiguration

Alle Einstellungen über `.env` (siehe `.env.example`). Design-Details, Programmschema und Referenzen: [docs/DESIGN.md](docs/DESIGN.md).

## Status / Roadmap

- [x] Grundgerüst: Compose-Stack, Icecast, Liquidsoap-Playout, Director-Skelett
- [x] TTS-Interface + Piper-Engine (Rückfall, englische Stimme ryan-high)
- [x] Stationsprache Englisch (15.12.2026)
- [x] Orpheus geprüft und gestrichen (raus aus llama.cpp) -> llamacpp-Engine für llama-server-TTS (ZONOS3-Mini / Chatterbox Turbo)
- [x] Host-Modell v3: Persona & Running Gags je Host, Matto + Benni (M0.5.10), News-Host-Alternierung ohne Persona
- [x] Programmschema: Mood-Grid, Tagesplan, Stundenuhr 57 min/h + Auffüll-Schwanz (M0.5.9g)
- [x] Fenster-Zwang: Programme laufen nur in ihrem Programmfenster, Laufzeit-Sprung + Build-seitige Fenster-Füllung (M0.5.10)
- [ ] TTS-Engine-Entscheidung nach Probeclips auf der P100 (vs. Piper-Rückfall)
- [ ] Ducking (Stimme über Musik) statt Unterbrechung, sobald Liquidsoap-Version verifiziert
- [ ] AudioMuse-Mood-Daten für tageszeitbasierte Song-Auswahl einbinden
- [ ] Jingles / Station-IDs, Wetter
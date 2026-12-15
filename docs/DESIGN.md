# Radiomatically: Design-Entscheidungen

Stand: 15.12.2026 (Design abgeschlossen; Sprachwechsel auf Englisch abends, Build läuft; abends Orpheus geprüft und gestrichen)

## Kernidee

Persönlicher Radiosender im Homelab, 24/7 voll moderiert (auch nachts um 3 Uhr), mit KI-Host: Begrüßungen, Uhrzeiten, Song-Ankündigungen, News jede volle Stunde, Wetter. Musik aus der eigenen Jellyfin-Bibliothek. Empfang als Internetradio-Stream im Tailnet. Ausdrückliches Ziel: echtes Radio-Gefühl, kein Zufalls-Shuffle der gelikten Songs.

## Leitentscheidungen

1. **Bestehende Bausteine statt Eigenbau**: Playout (Liquidsoap), Streaming (Icecast), TTS (Engine nach Probe), LLM (bestehende llama.cpp-API auf vm-intelligence). Selbst gebaut wird nur der "Programmdirektor" (Python-Container): Playlist-Logik, Host-Lines, News, Scheduling, Post-Processing.
2. **Drei Container, nie einer**: Icecast, Liquidsoap und Director getrennt, damit Director-Deploys/Abstürze den Stream nicht killen. Liquidsoap spielt bei Director-Ausfall einfach weiter Musik.
3. **Keine vorgerenderten Audio-Stunden** (~2 GB/Tag, News wären sofort alt). Stattdessen: Playlist + einzelne Voice-Clips, Playout on the fly.
4. **LLM lokal**: Gemma-4-12B QAT auf der P100 (llama.cpp, http://10.0.0.50:8080/v1, statische LAN-IP, kein MagicDNS im produktiven Pfad). Director braucht keine GPU.
5. **Repo privat**, GitHub, kein Veröffentlichungsfokus.
6. **Stationsprache Englisch** (Jakobs Entscheidung, 15.12.2026): Bandnamen lassen sich auf englischen TTS-Stimmen natürlicher aussprechen, und die Stimmenauswahl ist deutlich besser. News-Quellen bleiben ORF + international; der LLM übersetzt deutsche Meldungen ins Englische.
7. **TTS auf der P100, nicht im Director** (15.12.2026 abends): ein zweiter llama-server auf vm-intelligence bedient TTS-Requests; der Director spricht ihn per HTTP an (`llamacpp`-Engine). Der Director-Container bleibt schlank (kein torch), die GPU arbeitet.

## Chunking (was wird wann generiert?)

| Job | Cadence | Inhalt |
|---|---|---|
| `plan_day` | täglich 04:30 | Programmskelett des Tages: Stundenpläne nach Format-Clock, `playlist.m3u` |
| `gen_window` | alle 30 min | Host-Lines für die nächsten ~3 h: LLM → TTS → ffmpeg → planbare Clips |
| `news` | :48, Ausstrahlung :00 | RSS (ORF + international) → LLM-Sendung (~45 s) → TTS, frisch |

Voice-Clips werden vom Director zum geplanten Zeitpunkt per Telnet in die Liquidsoap-Queue geschoben (`voice.push`).

## Musik-Programmierung: wie es echte Sender machen

- **Format Clock**: Stunde als Laufzettel mit Kategorien, nicht mit konkreten Songs (Station-ID, Current, Recurrent, Gold, Host-Break, News um :00).
- **Rotations-Kategorien**: Power (Ultra-Rotation), Recurrent, Gold, Specialty/Overnight, plus Scheduling-Regeln (kein Künstler doppelt innerhalb X Stunden, Song-Cooldowns).
- **Dayparting** mit eigener Bibliothek besetzt:

| Zeitfenster | Sendung | Musik-Fokus |
|---|---|---|
| 05-09 | The Early Shift | Fleetwood Mac, Doobie Brothers, Bob Seger, Eagles |
| 09-13 | Midday Smooth | Steely Dan, America, Gerry Rafferty, Masayoshi Takanaka |
| 13-17 | The Afternoon Drive | Billy Idol, Def Leppard, Pearl Jam, Led Zeppelin |
| 17-20 | The Album Hour | King Crimson, Genesis, Pink Floyd, lange Tracks |
| 20-23 | The Specialty Show | rotierende Themenstunden: Indie/Lo-fi, Tame Impala, 80er, City Pop |
| 23-05 | Late Night | Radiohead, Smashing Pumpkins, Deep Cuts, ruhig, seltene Ansagen |

Kategorien-Zuweisung automatisiert per Library-Scan (Genre/Ära/Tempo), Korrektur von Ausreißern manuell. Später: AudioMuse-Mood-Daten (Stimmung/Tempo, bereits für Jellyfin analysiert) für tageszeitbasierte Feinsteuerung.

## Wiederholungs-Schutz (writ-fm-Prinzip)

- **Ledger**: redaktionelles Gedächtnis (`state/ledger.json`): zuletzt angesagte Zeilen, kürzlich gespielte Songs, verbrauchte Themen/Gags. Fließt in jeden LLM-Prompt ("sagte zuletzt: ...").
- **Topic-Bank**: Themenpool für Themenstunden und Host-Breaks, Themen werden als "verbraucht" markiert.

## TTS: Recherche-Stand (15.12.2026 abends: Orpheus gestrichen, llama.cpp-native TTS auf der P100)

Anspruch: möglichst natürlich, Aufwand zweitrangig; die P100 darf arbeiten. Engine bleibt plug-and-play (Interface in `director/src/tts.py`), Entscheidung erst nach Probeclips.

**Orpheus-Rückzug:** Orpheus 3B läuft NICHT im aktuellen llama.cpp. Die TTS-Unterstützung wurde auf libmtmd umgebaut, Orpheus steht nicht mehr auf der offiziellen Liste unterstützter Modelle (docs/multimodal/tts.md, Stand Dez 2026). Die historischen Wege (llama.cpp-Builds Mitte 2025, der FastAPI-Wrapper von März 2025) sind stale. Ersatz mit gleichem Architektur-Gefühl (LLM-Backbone, GPU, llama-server): ein zweiter llama-server auf vm-intelligence (Port 8081 ff.) lädt ein aktuelles TTS-Modell als GGUF. Der Director spricht ihn per HTTP an (`llamacpp`-Engine: OpenAI-kompatibel /v1/audio/speech, Rückfall nativ /tts).

Kandidaten (alle nativ im aktuellen llama.cpp, fertige GGUFs vorhanden):

| Modell | Größe / Lizenz | Bewertung |
|---|---|---|
| ZONOS3-Mini (`ggml-org/ZONOS3-Mini-GGUF`) | 800M, Apache 2.0 | Primärkandidat: ausdrucksstarke Preset-Stimmen (Liste via GET /props), speed/loudness-Regler im Server, eingebaute Text-Normalisierung: Uhrzeiten ("3:30 pm"), Geldbeträge, Prozent, Jahre - genau das, wovon Radio-Host-Lines voll sind |
| Chatterbox Turbo (`ggml-org/chatterbox-turbo-GGUF`) | ~0.5B, MIT | der Emotions-Kandidat: Turbo-Design zielt auf expressive Delivery, Englisch-only (passt zur Stationsprache), vom llama-server unterstützt |
| Qwen3-TTS 1.7B Base (`ggml-org/Qwen3-TTS-12Hz-1.7B-Base-GGUF`) | 1.7B, Apache 2.0 | hauptsächlich Voice-Cloning (Referenz-Clip bis 30 s); ohne eigene Referenzstimme wenig spannend |
| Fish Audio S2 Pro | 4B | Inline-Emotions-Tags ([laughing], [whisper], [pause]) wie einst Orpheus - GGUF muss aber selbst konvertiert werden; späterer Upgrade-Pfad, falls die Tag-Idee gebraucht wird |
| Piper (en_US-ryan-high) | MIT | bleibt Rückfall: rendert immer, auf der CPU, blitzschnell |

VRAM-Rechnung P100 (16 GB): Gemma-4-12B QAT ~9 GB + ZONOS3-Mini Q8 < 2 GB + optional Chatterbox Turbo ~2 GB -> passt nebeneinander. Die Python-Engines kokoro/chatterbox/qwen3 bleiben als Code im Repo (CPU-Rückfall), werden aber von den llama.cpp-nativen Varianten abgelöst.

Praxis-Lektionen (Wulff-IT-Praxistest) bleiben gültig: TTS-Server persistent halten (Modell-Load-Kosten nicht pro Clip); Referenz-Audio entscheidet beim Cloning (nur echte menschliche Aufnahmen); Batch-Rendering im Director macht hohe RTF unkritisch.

## Referenzen

- savonet/ai-radio: https://github.com/savonet/ai-radio (offizielles Liquidsoap-AI-Radio-Beispiel)
- keltokhy/writ-fm: https://github.com/keltokhy/writ-fm (24/7-AI-Radio: Hosts, Topic-Bank, Ledger, pluggable TTS)
- llama.cpp TTS-Doku: https://github.com/ggml-org/llama.cpp/blob/master/docs/multimodal/tts.md (unterstützte Modelle, /tts + /v1/audio/speech)
- Wulff IT TTS-Praxistest: https://wulffit.de/artikel/tts-deutsch/ (April 2026)
- Format Clocks: https://www.nobexradio.com/blog/rule-based-rotation, https://zeno.fm/blog/radio-music-rotation/
- Rotations-Kategorien: https://www1.udel.edu/nero/Radio/readings/elements.html
- Dayparting: https://en.wikipedia.org/wiki/Dayparting

## Betriebsregeln

- Inter-Dienst-Verbindungen über statische LAN-IPs (10.0.0.30 vm-services, 10.0.0.50 vm-intelligence), kein MagicDNS im produktiven Pfad.
- Stream nur im LAN/Tailnet, kein Port-Forwarding, kein öffentlicher Zugriff (Musik-GEMA).
- Docker auf dem Proxmox-Host bleibt deaktiviert (FORWARD-DROP-Falle); der Stack läuft als Compose auf vm-services.
- Auf der P100 (Pascal, sm_60): nur die server-cuda-Tags von llama.cpp, keine CUDA-13-Images (Treiber 550).

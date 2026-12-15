# Radiomatically: Design-Entscheidungen

Stand: 15.12.2026 (Design abgeschlossen; Sprachwechsel auf Englisch abends, Build läuft)

## Kernidee

Persönlicher Radiosender im Homelab, 24/7 voll moderiert (auch nachts um 3 Uhr), mit KI-Host: Begrüßungen, Uhrzeiten, Song-Ankündigungen, News jede volle Stunde, Wetter. Musik aus der eigenen Jellyfin-Bibliothek. Empfang als Internetradio-Stream im Tailnet. Ausdrückliches Ziel: echtes Radio-Gefühl, kein Zufalls-Shuffle der gelikten Songs.

## Leitentscheidungen

1. **Bestehende Bausteine statt Eigenbau**: Playout (Liquidsoap), Streaming (Icecast), TTS (Engine nach Probe), LLM (bestehende llama.cpp-API auf vm-intelligence). Selbst gebaut wird nur der "Programmdirektor" (Python-Container): Playlist-Logik, Host-Lines, News, Scheduling, Post-Processing.
2. **Drei Container, nie einer**: Icecast, Liquidsoap und Director getrennt, damit Director-Deploys/Abstürze den Stream nicht killen. Liquidsoap spielt bei Director-Ausfall einfach weiter Musik.
3. **Keine vorgerenderten Audio-Stunden** (~2 GB/Tag, News wären sofort alt). Stattdessen: Playlist + einzelne Voice-Clips, Playout on the fly.
4. **LLM lokal**: Gemma-4-12B QAT auf der P100 (llama.cpp, http://10.0.0.50:8080/v1, statische LAN-IP, kein MagicDNS im produktiven Pfad). Director braucht keine GPU.
5. **Repo privat**, GitHub, kein Veröffentlichungsfokus.
6. **Stationsprache Englisch** (Jakobs Entscheidung, 15.12.2026): Bandnamen lassen sich auf englischen TTS-Stimmen natürlicher aussprechen, und die Stimmenauswahl (v. a. Kokoro) ist deutlich besser. News-Quellen bleiben ORF + international; der LLM übersetzt deutsche Meldungen ins Englische.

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

## TTS: Recherche-Stand (15.12.2026, nach Sprachwechsel auf Englisch)

Anspruch: möglichst natürlich, Aufwand zweitrangig. Engine ist plug-and-play (Interface in `director/src/tts.py`), Entscheidung erst nach Probeclips. Wichtig: Durch den Wechsel auf Englisch ist Kokoro wieder im Rennen (für Deutsch war es raus, da keine offiziellen deutschen Stimmen).

| Engine | Lizenz | Sprachqualität (Englisch) | Geschwindigkeit (CPU) | Anmerkung |
|---|---|---|---|---|
| Kokoro-82M | Apache 2.0 | exzellent | RTF ~0,5x | Top-Kandidat seit Sprachwechsel; writ-fm-Standard |
| Chatterbox | MIT | exzellent, Voice-Cloning | mittel, ~6 GB VRAM wenn GPU | produktiv bei writ-fm; Standard-Stimme Englisch |
| Qwen3-TTS 0.6B | Apache 2.0 | sehr gut | RTF ~4,3x | Testsieger Deutsch; auf Englisch durch Kokoro/Chatterbox geschlagen |
| Piper (en_US-ryan-high) | MIT | "klingt nach 2020" | RTF ~0,07x | Rückfall, blitzschnell, sicher |

Praxis-Lektionen (Wulff-IT-Praxistest): TTS-Server persistent halten (Modell-Load 4-42 s); autoregressive Decoder skalieren schlecht über 4-8 CPU-Threads; "500M-Mauer" (XTTS/F5/Fish nur mittel); Referenz-Audio entscheidet beim Cloning (nur echte menschliche Aufnahmen). Batch-Rendering im Director macht langsame RTF unkritisch: Clips entstehen minutenweise im Voraus.

## Referenzen

- savonet/ai-radio: https://github.com/savonet/ai-radio (offizielles Liquidsoap-AI-Radio-Beispiel)
- keltokhy/writ-fm: https://github.com/keltokhy/writ-fm (24/7-AI-Radio: Hosts, Topic-Bank, Ledger, pluggable TTS)
- Wulff IT TTS-Praxistest: https://wulffit.de/artikel/tts-deutsch/ (April 2026)
- Format Clocks: https://www.nobexradio.com/blog/rule-based-rotation, https://zeno.fm/blog/radio-music-rotation/
- Rotations-Kategorien: https://www1.udel.edu/nero/Radio/readings/elements.html
- Dayparting: https://en.wikipedia.org/wiki/Dayparting

## Betriebsregeln

- Inter-Dienst-Verbindungen über statische LAN-IPs (10.0.0.30 vm-services, 10.0.0.50 vm-intelligence), kein MagicDNS im produktiven Pfad.
- Stream nur im LAN/Tailnet, kein Port-Forwarding, kein öffentlicher Zugriff (Musik-GEMA).
- Docker auf dem Proxmox-Host bleibt deaktiviert (FORWARD-DROP-Falle); der Stack läuft als Compose auf vm-services.

# =====================================================================
# Radiomatically - Playout (Liquidsoap 2.x)
#
# - Musik: Playlist-Datei /onair/playlist.m3u (Director schreibt sie,
#   watch-mode lädt automatisch neu)
# - Voice: request.queue mit id "voice"; der Director schiebt Clips per
#   Telnet:  voice.push /onair/<clip>.mp3
# - Übergangsstrategie: Voice unterbricht Musik (fallback). Upgrade-Pfad
#   auf Ducking (Stimme über Musik) weiter unten, sobald die eingesetzte
#   Liquidsoap-Version duck() verifiziert ist.
# =====================================================================

settings.log.stdout := true
settings.log.level := 3

# Kontroll-Interface für den Director (nur im Compose-Netz exponiert)
settings.server.telnet := true
settings.server.telnet.bind_addr := "0.0.0.0"
settings.server.telnet.port := 1234

# ---------------------------------------------------------------- Musik
# mode="watch": Director überschreibt die Datei, Liquidsoap lädt neu.
music = playlist(mode="watch", "/onair/playlist.m3u")
# mksafe: bei leerer/fehlerhafter Playlist stille Sicherheit statt Absturz
music = mksafe(music)

# Weiche Übergänge zwischen Songs (Radio-Gefühl)
music = crossfade(
  start_next   = 4.,
  duration     = 5.,
  default      = fun(meta, log) -> 8.,
  transition_in  = fun(a, b) -> fade.in(duration=3., b),
  transition_out = fun(a, b) -> fade.out(duration=3., a),
  music
)

# ---------------------------------------------------------------- Voice
voice = request.queue(id="voice")

# --------------------------------------------------------- Zusammenschnitt
# Variante A (aktiv, garantiert kompatibel): Voice unterbricht die Musik.
radio = fallback(track_sensitive=false, [voice, music])

# Variante B (Upgrade auf Ducking, Radio-Feel: Stimme über angespielter
# Musik). duck() gibt es in neueren 2.x-Versionen; Reihenfolge und Labels
# beim Aktivieren gegen die Doku prüfen:
#   radio = duck(sensitivity=0.02, range=0.9, attack=0.2, release=2., voice, music)

# ---------------------------------------------------------------- Output
output.icecast(
  %mp3(bitrate=192, samplerate=44100, stereo=true),
  host    = getenv("ICECAST_HOST", "icecast"),
  port    = int_of_string(getenv("ICECAST_PORT", "8000")),
  password = getenv("ICECAST_SOURCE_PASSWORD", ""),
  mount   = getenv("MOUNT", "radiomatically.mp3"),
  name    = "Radiomatically",
  genre   = "Eclectic",
  description = "24/7 aus dem Homelab - nur im Tailnet",
  radio
)

# =====================================================================
# Radiomatically - Playout (Liquidsoap 2.4.x)
#
# - Musik: Playlist-Datei /onair/playlist.m3u (Director schreibt sie,
#   watch-mode laedt automatisch neu)
# - Voice: request.queue mit id "voice"; der Director schiebt Clips per
#   Telnet:  voice.push /onair/<clip>.mp3
# - Uebergangsstrategie: Voice unterbricht Musik (fallback). Upgrade-Pfad
#   auf Ducking (Stimme ueber Musik) weiter unten, sobald die eingesetzte
#   2.4-Version duck() verifiziert ist.
#
# 2.4-Migration (M0.4.4): crossfade kennt start_next/default/
# transition_in/transition_out NICHT mehr - der Operator waehlt die
# Transition selbst nach Pegeln (crossed/nur fade-in/nur fade-out/keine),
# fade_in/fade_out sind die Fadelangen, duration das Analysefenster.
# getenv(default, name): Default ZUERST, dann Variablenname
# (2.4-Signatur, gespiegelt am offiziellen Deprecation-Shim zu environment.get).
# =====================================================================

settings.log.stdout := true
settings.log.level := 3

# Kontroll-Interface fuer den Director (nur im Compose-Netz exponiert)
settings.server.telnet := true
settings.server.telnet.bind_addr := "0.0.0.0"
settings.server.telnet.port := 1234

# ---------------------------------------------------------------- Env

def getenv_or(key, default) =
  v = environment.get(default=default, key)
  if v == "" then
    default
  else
    v
  end
end

# ---------------------------------------------------------------- Musik
# reload_mode="watch": Director ueberschreibt die Datei, Liquidsoap laedt neu.
# mode="normal": Reihenfolge wie in der M3U (der Director sequenziert den Sende-Tag).
music = playlist(mode="normal", reload_mode="watch", "/onair/playlist.m3u")
# mksafe: bei leerer/fehlerhafter Playlist stille Sicherheit statt Absturz
music = mksafe(music)

# Weiche Uebergaenge zwischen Songs (Radio-Gefuehl). Der 2.4-crossfade
# entscheidet nach db_level, ob voll ueberblendet oder nur ein Rand
# gefadet wird - die alten handgeschriebenen 3s-Transitionen sind damit
# eingeschlossen (fade_in/fade_out=3. sind ohnehin die Defaults).
music = crossfade(
  duration  = 5.,
  fade_in   = 3.,
  fade_out  = 3.,
  music
)

# ---------------------------------------------------------------- Voice
voice = request.queue(id="voice")

# --------------------------------------------------------- Zusammenschnitt
# Variante A (aktiv, garantiert kompatibel): Voice unterbricht die Musik.
# request.queue ist in 2.4 fallible (leere Queue = keine Quelle), damit ist der
# ganze fallback fallible - output.icecast verlangt aber infallible. mksafe drumrum
# ist reine Typ-Absicherung: music ist schon mksafe'd, der fallback ist nie down.
radio = mksafe(fallback(track_sensitive=false, [voice, music]))

# Variante B (Upgrade auf Ducking, Radio-Feel: Stimme ueber angespielter
# Musik). duck() in 2.4: Reihenfolge und Labels beim Aktivieren gegen die
# Doku pruefen:
#   radio = duck(sensitivity=0.02, range=0.9, attack=0.2, release=2., voice, music)

# ---------------------------------------------------------------- Output
output.icecast(
  %mp3(bitrate=192, samplerate=44100, stereo=true),
  host     = getenv_or("ICECAST_HOST", "icecast"),
  port     = int_of_string(getenv_or("ICECAST_PORT", "8000")),
  password = getenv_or("ICECAST_SOURCE_PASSWORD", ""),
  mount    = getenv_or("MOUNT", "radiomatically.mp3"),
  name     = "Radiomatically",
  genre    = "Eclectic",
  description = "24/7 aus dem Homelab - nur im Tailnet",
  radio
)

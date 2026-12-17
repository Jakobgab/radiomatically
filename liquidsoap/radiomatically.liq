# =====================================================================
# Radiomatically - Playout (Liquidsoap 2.4.x)
#
# - Musik: Playlist-Datei /onair/playlist.m3u (Director schreibt sie,
#   watch-mode laedt automatisch neu)
# - Voice, ZWEI Queues (M0.5.2, SPEC 1.1):
#     breaks  Host-Breaks 3x pro Stunde. track_sensitive=true: wartet
#            das laufende Lied ab - nie eine Schere mitten im Song.
#            Push per Telnet:  breaks.push /onair/<clip>.mp3
#     news    Nachrichten (M0.5.3). track_sensitive=false: unterbricht
#            exakt zur vollen Stunde. Push:  news.push /onair/<clip>.mp3
# - Uebergangsstrategie: Voice vor Musik (fallback), Break-Segues per
#   fallback-transitions (M0.5.2b, siehe unten). Talk-over-Bett
#   (Stimme ueber laufender Musik) waere Stufe 2; duck() existiert in
#   2.4.x nicht.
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
# id="music": registriert Telnet-Kommandos auf der Quelle (register_server_
# commands ist per Default an, src/libs/playlist.liq im Savonet-Repo v2.4.7):
#   music.skip    laufenden Track sofort abschneiden (truth-jump)
#   music.next    die bis zu 10 naechsten URIs anzeigen (Debug)
#   music.reload  Playlist neu laden
music = playlist(id="music", mode="normal", reload_mode="watch", "/onair/playlist.m3u")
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
# Zwei getrennte Queues: News duerfen/kommen exakt (unterbrechen),
# Host-Breaks warten das laufende Lied ab. Beide in 2.4 fallible
# (leere Queue = keine Quelle), der aessere fallback ist dadurch
# fallible - mksafe drumrum ist reine Typ-Absicherung (music ist
# schon mksafe'd, der fallback ist nie down).
news   = request.queue(id="news")
breaks = request.queue(id="breaks")

# Break-Segues (M0.5.2b): Voice blendet kurz ein, das Lied nach der
# Zeile kommt weich hochgezogen - kein hartes An-/Abschnappen mehr.
# duck() existiert in 2.4.x NICHT (1.x-Operator, im 2.x-Rewrite
# gestrichen; gegen Tag v2.4.7 verifiziert). Stattdessen fallback-
# transitions: die Uebergangsquelle laeuft max. transition_length
# (Default 5 s), danach uebernimmt sequence-Mechanik den Ziel-Source
# und laeuft nahtlos weiter (src/libs/switches.liq, operators/switch.ml).
# Der fade.in-Wrapper wirkt dadurch NUR auf den ersten Track des
# Uebergangs (die Host-Zeile bzw. das erste Lied danach), nicht auf
# jeden Song.
def to_breaks(_, new) =
  # Host-Zeile sanft einschleifen
  fade.in(type="sin", duration=0.3, new)
end

def to_music(_, new) =
  # Nach der Zeile: Lied weich hochziehen (Radio-Segue)
  fade.in(type="sin", duration=3., new)
end

# --------------------------------------------------------- Zusammenschnitt
# News zuerst (unterbrechen exakt), dann Breaks (wartet den Song ab),
# dann Musik. Der innere fallback ist track_sensitive=true: waehrend
# ein Song laeuft, wandert der Break nicht vor ihn, sondern dahinter.
radio = mksafe(fallback(track_sensitive=false, [
  news,
  fallback(track_sensitive=true,
           transitions=[to_breaks, to_music],
           [breaks, music])
]))

# Stufe 2 (Talk-over-Bett, Radio-Feel: Stimme ueber angespielter Musik):
# duck() existiert in 2.4.x NICHT (1.x-Operator, im 2.x-Rewrite gestrichen,
# gegen Tag v2.4.7 verifiziert). Realisierung waere ein add()-Bett mit per
# Getter gerampertem amplify auf die Musik + on_track/on_end-Duck am
# Voice-Clip; erst angehen, wenn Stufe 1 (Segues) on air beurteilt ist.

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

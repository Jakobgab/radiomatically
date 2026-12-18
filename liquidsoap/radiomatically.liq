# =====================================================================
# Radiomatically - Playout (Liquidsoap 2.4.x)
#
# - Musik: Playlist-Datei /onair/playlist.m3u (Director schreibt sie,
#   watch-mode laedt automatisch neu)
# - Voice, ZWEI Queues (M0.5.2; Slot-Logik v2 M0.5.4, SPEC 1.5):
#     breaks  Host-Breaks + News am Songrand (Fall A) + statische
#            Clips (Programm-Intro). track_sensitive=true: wartet
#            das laufende Lied ab - nie eine Schere mitten im Song.
#            Push per Telnet:  breaks.push /onair/<clip>.mp3
#     news    Nachrichten-Block-Clips im Punkt-Interrupt (Fall B,
#            keine Grenze in der x:00-Minute). track_sensitive=false:
#            unterbricht exakt um x:00:00 mit ~2 s Fade auf der Musik
#            (to_news), nach dem Bulletin Resume an gemerkter Position
#            (from_news) oder Skip-Rest (Director: music.skip).
#            Push:  news.push /onair/<clip>.mp3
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

# Deterministische Ueberblendung (M0.5.9c): crossfade mit 8 s in ALLEN
# drei Parametern - Uebergangsfenster (duration) und beide Fadelaengen.
# Der Folgesong startet EXAKT 8 s vor dem Ende des Vorgaengers =
# Plan-Modell (station.yaml audio.crossfade_s: 8 - bei Config-Aenderung
# diese Zahlen hier mitdenken).
# Die 2.4.7-Stdlib baut crossfade als cross() mit FESTER sin-Transition
# (cross.simple: add(fade.out(a), fade.in(b)) + persist_overrides,
# src/libs/fades.liq im Savonet-Tag v2.4.7) - NICHT pegelabhaengig
# (das war die falsche M0.5.9-Annahme, gespeist vom cross.smart-Beispiel
# der Doku). Vorher stand hier duration=5., fade 3./3. - das reale
# Timing traf das 8-s-Plan-Modell nicht (On-Air-Fund 18.12.2026: Uhr
# lief je Songgrenze mehrere Sekunden vor).
# M0.5.9/M0.5.9b hatten eine handgeschriebene Transition via
# cross(to_next, music) versucht; die kompilierte nicht (2.4-Records:
# old.source/new.source), und die Typ-Interferenz des eigenen
# Transition-Defs vergiftete im selben Compile auch die Fallback-
# Transitions (to_breaks/to_music: "Error 5"; der Compiler stoppt beim
# ERSTEN Fehler, deshalb sah man die Kaskade erst nach dem Record-Fix).
# Loesung: zurueck zur stdlib-crossfade - dieselbe Transition, die
# crossfade intern verwendet, nur 8/8/8 statt 5/3/3: semantisch
# dasselbe Ziel (feste 8-s-Ueberlappung), null eigener Uebergangs-Code.
music = crossfade(
  duration  = 8.,
  fade_in   = 8.,
  fade_out  = 8.,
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

# Break-Segues (M0.5.2b; Slot-Logik v2 M0.5.4): KEIN Fade-IN in den
# Clip (SPEC 1.5) - Host-Zeile und Programm-Intro-Clip starten trocken,
# nur NACH dem Clip zieht das Folgende weich hoch. duck() existiert in
# 2.4.x NICHT (1.x-Operator, im 2.x-Rewrite gestrichen; gegen Tag
# v2.4.7 verifiziert). Stattdessen fallback-transitions: die
# Uebergangsquelle laeuft max. transition_length (Default 5 s), danach
# uebernimmt sequence-Mechanik den Ziel-Source und laeuft nahtlos
# weiter (src/libs/switches.liq, operators/switch.ml). Der fade.in-
# Wrapper wirkt dadurch NUR auf den ersten Track des Uebergangs.
def to_breaks(_, new) =
  # kein Fade-IN: Clip/Zeile startet trocken (Jakobs SPEC-Entscheidung).
  # M0.5.9d: fade.in mit duration=0. = Pegelrampe der Laenge null =
  # akustisch trocken, aber KEIN reiner Identitaets-Return: Eine reine
  # Identitaets-Transition in derselben transitions-Liste wie to_music
  # (fade.in-Return mit fade_duration-Feldern) vereint die Typ-Interferenz
  # so, dass der PARAMETER der Listenelemente zum Record-Typ wird;
  # switch erwartet aber (source, source) -> source -> "Error 5" beim
  # Compile. Beide Transitionen mit fade.in-Wrapper kompilieren bewiesen
  # (M0.5.2b-Muster lief 17./18.12. on air). Wurzel des Vorfalls: Diese
  # .liq-Aenderung stammt aus M0.5.4 (fc7f340), wurde aber erst 18.12.
  # abends beim M0.5.9-Restart ERSTMALS kompiliert - der Liquidsoap-
  # Container lief seit dem M0.5.3i-Deploy (~11:30) mit dem alten
  # kompilierten Skript weiter; up -d hat ihn bei den M0.5.4-8-Deploys
  # nicht neu erstellt. Lehre: .liq-Aenderungen brauchen IMMER einen
  # expliziten "docker compose restart liquidsoap" + Container-Status-
  # Check im Deploy.
  fade.in(type="lin", duration=0., new)
end

def to_music(_, new) =
  # Nach dem Clip: Lied weich hochziehen (Radio-Segue)
  fade.in(type="sin", duration=3., new)
end

# News-Transitions (M0.5.4, SPEC 1.5) am AEUSSEREN fallback:
#   to_news   Punkt-Interrupt um x:00:00 - die Musik wird ~2 s
#             ausgeblendet, WAHREND die News schon starten (add:
#             alte Quelle faded, neue laeuft ab Sekunde 0). Der
#             Director merkt sich die Position am Fade-Ende (Truth)
#             und setzt nach dem Bulletin mit from_news fort
#             (kurzes Fade-In). Faellt die Musik-Quelle beim
#             Abwaehlen still (Freeze, auf der VM verifizieren),
#             ist der Resume sample-genau gratis.
#   from_news Rueckkehr zur Musik: kurzes Fade-In (SPEC 1.5) - im
#             Resume-Fall auf den fortgesetzten Song, nach Skip auf
#             den naechsten Track.
def to_news(old, new) =
  # M0.5.9e: Das nackte `new` in dieser add-Liste war der zweite Compile-
  # Fehler der gleichen Klasse (latente seit M0.5.4/fc7f340, erstmals
  # kompiliert 18.12. abends): Die add-Liste vereint per Typ-Interferenz
  # das nackte `new` mit dem fade.out-Return (Record mit fade_duration/
  # fade_delay/fade_type), der new-PARAMETER erhaelt damit Pflichtfelder;
  # ueber die transitions-Liste [to_news, from_news] kippt der Parametertyp
  # beider Elemente -> "Error 5" gegen (source, source) -> source. Der
  # Compiler meldet nur EINEN Fehler pro Compile und die Reihenfolge folgt
  # der Constraint-Loesung, nicht der Datei - deshalb tauchte dieser
  # Fehler erst nach dem M0.5.9d-Fix (to_breaks) auf.
  # Fix wie bei to_breaks (M0.5.9d): fade.in-Wrapper mit duration=0. =
  # Pegelrampe der Laenge null = News startet weiter TROCKEN ab Sekunde 0
  # (SPEC 1.5 unberuehrt). Bewusstes Muster: add([fade.out(a), fade.in(b)])
  # = exakt cross.simple aus der Stdlib (src/libs/fades.liq, Tag v2.4.7).
  add(normalize=false, [
    fade.out(type="sin", duration=2., old),
    fade.in(type="lin", duration=0., new)
  ])
end

def from_news(_, new) =
  fade.in(type="sin", duration=1., new)
end

# --------------------------------------------------------- Zusammenschnitt
# News zuerst (unterbrechen exakt um x:00:00, danach Resume/Skip),
# dann Breaks (wartet den Song ab), dann Musik. Der innere fallback
# ist track_sensitive=true: waehrend ein Song laeuft, wandert der
# Break nicht vor ihn, sondern dahinter.
radio = mksafe(fallback(track_sensitive=false,
           transitions=[to_news, from_news], [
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
  mount    = getenv_or("MOUNT", "thebside.mp3"),
  name     = "The B-Side",
  genre    = "Eclectic",
  description = "24/7 aus dem Homelab - nur im Tailnet",
  radio
)

# Radiomatically: Sendungsstruktur & Senderarchitektur

**v0.5, 18.12.2026.** Slot-Logik v2.1 „Rolling" (Abschnitt 1.5, M0.5.5) ist eingearbeitet: Abschied von Planminuten, Outro+News als unteilbarer Block, rollende Zwischen-Meldungen. v0.4 (Slot-Logik v2, M0.5.4) war von Jakob abgenommen. Jakobs Feedback aus v0.2 ist eingearbeitet (Tagesplan = Zufallsalgorithmus statt KI). Von Jakob abgenommen (17.12.2026). Verbindliche Spezifikation für den Build; Änderungen künftig über dieses Dokument (Version hochzählen).

## 0. Fixierte Entscheidungen

- **Nomenklatur:** *Radiomatically* ist der Projekt-/Repo-Name (Programm, Director, Stack) und wird NIE on air gesagt (Validierungs-Guard in persona.py wirft Zeilen mit ihm zurueck). Der **Sendername on air ist The B-Side** (Jakobs Entscheidung, 18.12.2026): als einzelner Wert `station_name` in `station.yaml` gesetzt. Host- und News-Prompts sprechen ihn, Icecast-Metadaten und WebUI tragen ihn, der Mount heisst `thebside.mp3`.

- Stack: **Liquidsoap + Icecast** auf vm-services, **Director** (Python) als Sendeleitung, Musik via NFS von tank.
- LLM: Gemma-4-12B (llama.cpp) auf vm-intelligence:8080. TTS: **S2 Pro** auf :8083, Host-Stimme = Jakobs Clone-Referenz, per Request (`/tts` + `speaker_ref`).
- Stationsprache durchgängig **Englisch**, Persona-Stil **amerikanisch**.
- **News-Hosts:** News-Hosts aus der Host-Verwaltung (`news_hosts`, Liste; identisch waere erlaubt - seit M0.5.10 "matto" + "benni"). Das Bulletin sind GETRENNNTE Clips je Block, die Stimmen alternieren LOGISCH: Block 1 spricht IMMER News-Host 1, dann 2, 1, 2 ... egal welche Bloecke existieren; jede Stunde beginnt neu mit Host 1 (Jakobs Entscheidung, 18.12.2026). Bei den News gilt BEWUSST KEINE Persona und KEIN Running Gag: Die News-Hosts liefern nur ihre STIMME (speaker_ref), der News-System-Prompt ist persona-frei (Jakob 18.12.2026).
- **Imaging-Stimme (Promo-Voice):** vorgefertigte Audio-Lines für Sendungsnamen („The B-Side Album Hour"), produziert und abgemischt von Jakob (Effekte/Post sind seine Domäne, Support bei Bedarf). Der Director spielt nur Dateien.
- **VRAM:** sequenzielles Rendering, nie parallel (Abschnitt 4.3).
- **Keine Redundanz-Maschinerie:** fällt was aus, fallen Ansagen aus; Musik läuft weiter. Der Sender ist privat, Verfügbarkeit ist unkritisch.
- Betrieb nur LAN/Tailnet. AudioMuse-AI auf vm-intelligence:8000 liefert Sonic-Embeddings.

## 1. Programmschema

### 1.1 Grundprinzip: Die Stundenuhr ist heilig

Nachrichten exakt zur vollen Stunde, alles andere füllt definierte Zeitfenster:

| Zeit | Element |
|---|---|
| x:00:00-x:00:59 | Outro + News, UNTRENNBARER Block (Outro-Zeile -> News-Intro -> Block-Clips, s. 1.5/4.4) |
| nach den News | Stunden-Intro (Host-Zeile -> statischer Programm-Intro-Clip -> Song) |
| rollend | Back-Announce: min. 10 min nach der letzten Sprech-Einheit, dann die naechste Songluecke (s. 1.5) |
| Musikblocke | fuellen die Restzeit zwischen den Sprech-Einheiten |

**Host-Breaks (M0.5.2):** Keine Ansage pro Song - auch echte Sender sprechen
nur 3-4x pro Stunde, dazwischen laufen Music-Sweeps. Drei Break-Typen mit
eigenem Prompt-Auftrag:

| Position | Typ | Auftrag |
|---|---|---|
| Stunden-Anfang | `intro` | Immer NACH den News: Show begruessen/fortsetzen, Vibe setzen, EINEN kommenden Song anreissen; danach der statische Programm-Intro-Clip |
| rollend | `backannounce` | "That was X by Y" ueber die Songs seit der letzten Zeile + hoechstens ein kurzer persoenlicher Kommentar + Bruecke zum naechsten Block; danach der statische Programm-Intro-Clip (M0.5.11, FIFO in derselben breaks-Queue: Zeile -> Clip -> Song) |
| direkt vor den News | `outro` | Kurzer Time-Check, Ueberleitung ins Bulletin; die KI weiss, ob der Song danach fortgesetzt wird oder die Show endet/wechselt |

Planminuten gibt es ab v2.1 KEINE mehr: Der TATSACHLICHE Zeitpunkt ist
immer eine Songgrenze auf der Playout-Uhr (Slot-Logik v2.1, Abschnitt
1.5).

- **Musikdichte (M0.5.9g Fund, M0.5.13 Fenster-Bau):** Die M3U spielt
  lueckenlos durch - Stundenuhr-Luecken existieren im Playout nie, News/
  Intros sind Insertions OBENDRAUF. 50 min Musik je Stunde liessen die
  verkettete Uhr deshalb real ~7 min/h gegen die Wanduhr gewinnen
  (Late-Night-Fenster startete 21:44 statt 23:00, die M3U war ~23:35
  erschöpft = Stille bis 02:00). M0.5.13 (Jakob 19.12.2026: "es darf nie
  ein underfilled geben") ist die Planungseinheit das GANZE
  Programmfenster statt der Stundenuhr mit zwei Bloecken: daybuild pickt
  je Fenster EINEN Lauf auf Wandlaenge + `day.window_margin_min`
  (Wandzeit-Beitrag je Song = Laenge minus Crossfade), die Artist-
  Trennung innerhalb des Fensters ist zeitbasiert auf der Content-Uhr,
  und eine Restluecke am Fensterende laesst die FENSTER-Fallback-Leiter
  los (picker.pick_window): Stufe 0 normaler Gummi, Stufe 1 Artist-
  Trennung gelockert (Boden `artist_separation_floor_min`), Stufe 2
  zusaetzlich Song-Coollist auf Boden `song_cooldown_floor_min` gelockert
  + breiteres Suchfenster (`gummi_max_extra_s_relaxed`), danach Re-Rolls
  (-R1 normale Regeln mit anderem Seed, -R2 gelockert), der beste
  Versuch gewinnt. underfilled kann danach praktisch nicht mehr
  auftreten - einzig ein Pool, in dem selbst voll gelockert kein Song
  irgendeiner passenden Laenge existiert, bleibt unterfilled (diag-Fall,
  in day_summary mit `*` markiert). Der Auffuell-Schwanz (Block C) am
  Tagesende bleibt und deckt 24 h + `day.fill_margin_min`; die Stunden/
  Bloecke im Plan-JSON sind seit M0.5.13 reine Container (ein Block M
  je Stunde, Songs nach Content-Zeit zugeteilt) - Ueberschuss
  schneidet der 02:00-Swap ab, Stille vor dem Swap gibt es nicht mehr.
- **Fenster-Zwang (M0.5.10, Jakob 18.12.2026: "die Programmfenster
  sind heilig"):** Programme laufen NUR in ihrem Fenster. Runtime:
  news.py erzwingt an jeder Fensterstart-Stunde (6/9/13/17/20/23) den
  Start des neuen Fensters - haengt die Kette im Altfenster, springt
  der News-Push per M3U-Schnitt + music.skip an den ersten Song des
  Zielfensters (`jump_to`, uebersprungene Songs `jump_songs`, Wahr-
  heit an der projektiven Startzeit verankert). Fallen die News aus
  (failed/skipped/nie gerendert), erzwingt der Tick denselben Sprung
  OHNE Bulletin (winjump-Marker, idempotent). Der 02:00-Swap schneidet
  den Vortag scharf ab (music.skip). Ein "zu spaet" laesst sich damit
  immer reparieren; "zu frueh" (Kette voraus) ist runtime-UNFIXIERBAR,
  wird nur gemessen (`early_s`) - die Antwort ist die Build-Seite:
  daybuild plant JE Fenster als einen Lauf auf Wandlaenge +
  `day.window_margin_min` (M0.5.13 Fenster-Bau, s. Musikdichte-Absatz;
  Kosten: 1-3 Songs je Fensterrand werden am Fensterstart geskippt -
  "lieber zu viel Musik" ist die sichere Richtung). Mid-Window-Wechsel
  der Kette loesen KEINEN Programmstart mehr aus.

- **Rotation:** Ledger-Digest der letzten Lines im Prompt; n-Gramm-Check
  gegen Wiederholungen (M0.5.9: vor dem Vergleich werden feste Persona-
  Floskeln - Sign-off, Zeitcheck, Running-Gag-Phrasen - aus beiden
  Seiten entfernt, s. 4.4); Front-Sell/Back-Sell-Mix ergibt sich aus den Typen.
- **Late-Night:** 23-02 Uhr nur `outro` (Verabschiedung vor den News, `quiet_hours`, Autopilot-Feeling).
- **Validierung je Zeile:** Laenge 40-320 Zeichen, kein Markdown/URLs,
  Typ-Bezug (echte Artist-/Titel-Namen aus dem Plan), sonst wird die
  Ansage verworfen und uebersprungen; Musik laeuft weiter (kein
  Redundanz-Layer, SPEC 0).
- **Playout-Topologie:** Zwei Voice-Queues. News-Queue unterbricht exakt
  (`track_sensitive=false`, volle Stunde), Break-Queue wartet das laufende
  Lied ab (`track_sensitive=true`): nie eine Schere mitten im Song.
  Talk-over (Stimme ueber Intro/Outro, `duck()`) bleibt Upgrade-Pfad.

### 1.2 Mood-Grid (fix) + Format-Pool (variabel) + Tagesplan (Algorithmus)

Jakobs Anforderung: nicht jeden Tag derselbe Ablauf, aber Stimmung passt zur Uhrzeit. Die Lösung hat drei Ebenen:

**Ebene 1 — Mood-Grid (fix):** Jedes Tageszeitfenster hat ein festes Stimmungsprofil. Das ändert sich nie.

| Zeit | Mood | Energie |
|---|---|---|
| 06-09 | Aufwachen, Schwung, Classic-Rock-Energie | hoch |
| 09-13 | Fokus, entspannt, album-orientiert + City Pop | mittel |
| 13-17 | Drive, nachmittäglich, Rock + 80er | hoch |
| 17-20 | Höhepunkt: Featured Album, lange Strecken | episch |
| 20-23 | Abend: Rock-Kern, 80er, Specialty | mittel-hoch |
| 23-02 | Runterkommen, mellow, Lo-fi | niedrig |
| 02-06 | Overnight: Flow, fast ohne Moderation | minimal |

**Ebene 2 — Format-Pool (pro Mood-Fenster 3-5 Show-Formate):** Jedes Format ist ein benanntes „Show-Konstrukt" mit Musikprofil, Ansagestil und Imaging-Line. Beispiele:

- 06-09: *The Morning Drive* (Classic Rock 70s), *Wake-Up Call* (Eagles/Doobie/Fleetwood-Fokus), *Rise & Rock* (härter: Zeppelin/Stones)
- 09-13: *Deep Cuts* (Genesis, Steely Dan, King Crimson), *City Pop Brunch* (Takanaka, Mariya Takeuchi), *The Sunday Paper* (soft: America, Gerry Rafferty)
- 13-17: *Afternoon Drive* (Billy Idol, Def Leppard), *80s Overdrive* (dicht 80er), *Guitar Hour* (Pearl Jam, Zeppelin, Guitar-Lastiges)
- 17-20: *Album Hour* (Featured Album des Tages, s. 3.3), *Progressive Nights* (King Crimson, Floyd-Langecks), *Songwriters* (Steely Dan, Genesis-LPs)
- 20-23: *Evening Core* (Classic-Rock-Rotation), *Neo-Psychedelia Night* (Tame Impala), *Indie Hour* (Car Seat Headrest), *Vinyl Classics* (City Pop + 70er)
- 23-02: *Late Night Low* (mellow, Radiohead, Deep Cuts), *The Night Shift* (Lo-fi, instrumentale Strecken)

Der Pool wächst später beliebig (jede neue Zeile im Config = neues Format).

**Ebene 3 — Tagesplan (nächtlicher Zufallsalgorithmus mit Regeln):** Jede Nacht (Tier A, s. 4.1) würfelt der Director den Programmplan für den Folgetag. Kein LLM, ein simpler, reproduzierbarer Algorithmus (Seed = Datum, also nachvollziehbar und im Nachhinein erklärbar): für jedes Mood-Fenster wird ein Format aus dem Pool gewählt — gewichtetes Ziehen unter harten Constraints:

- nie dasselbe Format wie gestern im selben Fenster (harte Sperre)
- jedes Pool-Format mindestens 1x pro Woche: Gewichte bevorzugen Formate, die ihre Wochen-Quote noch nicht erfüllt haben (bei 3-5 Formaten pro Fenster mathematisch entspannt)
- Wochenend-Anker bleiben fix: Sa = *Album Marathon* (nur Langecks), So = *Classic Rock Countdown* (Top 20 der Woche aus Playstatistik) + Double Shots
- Special Days per Konfiguration (z. B. 20 % Chance auf einen „Artist Spotlight"-Tag: ein Artist bekommt 2-3 Slots, durchs Tagesprogramm mit rotem Faden; oder manuell für den nächsten Tag gesetzt)

Ergebnis: ein Plan-JSON pro Tag (Format-Clock), verbindlich für den Director. **Jeder Tag sieht anders aus, klingt aber immer zur richtigen Zeit richtig** — die Kreativität kommt aus Poolgröße + Zufall, die Verlässlichkeit aus den Regeln. Die „immer dieselben 4 Songs"-Falle killen zusätzlich die Rotationsregeln aus 3.2.

### 1.3 Podcast-Fenster (echte Podcasts, Englisch)

- Podcasts sind kostenlos: jeder öffentliche Podcast liefert seine Episoden über seinen RSS-Feed. Der Director lädt selbst (nächtlich: neueste Episode je Abo), **kein zusätzlicher Container nötig**. Wer später lieber eine UI will: Podgrab oder PodFetch sind arr-artige Selfhosted-Downloader, optionaler Zusatz, nicht Teil des MVP.
- Abos: 2-3 englische Podcasts von Jakobs Wahl (offen, s. 6).
- Slot: flexibel über den Tagesplan: 3-4 Podcast-Fenster pro Woche, geplant in Midday- oder Late-Night-Fenstern (20-45 min je Episode-Länge), mit Imaging-Line „The Podcast Corner" + Ansage, danach die ganze Episode.
- Lizenz: Wiedergabe nur im privaten LAN, sauber.

### 1.4 Timing-Mathe: „Wie geht sich das aus?"

Blöcke sind Zeitfenster, keine Songlisten. Der Director plant rückwärts von fixen Punkten:

1. Kandidatenset je Block (Abschnitt 3.2).
2. **Duration-Matching**: Songfolge per echter Datei-Laufzeiten so wählen, dass die Summe ins Fenster passt (±30 s).
3. Restzeit: Talk-over über das Song-Intro, sanfter früherer Fade, kurzer Bed als Gummi.
4. Liquidsoap erzwingt harte Grenzen; News haben Vorrang, notals wird ein Song gefadet.

### 1.5 Slot-Logik v2.1 „Rolling" (M0.5.5; Jakob-Anforderung 18.12.2026)

Seit v2 wird fuer jeden geplanten Sprech-Slot der TATSAECHLICHE
Zeitpunkt vorausberechnet, statt Clips nach Minuten-Takt in Queues zu
werfen. v2.1 schafft die letzten Planminuten ab (:25/:57): Der Host
redet, wann es die Musik hergibt - alles haengt an der REALen
Ausspielzeit der Sprech-Einheiten. Verbindliche Regeln:

**Playout-Uhr** (src/clock.py): deterministische Vorausberechnung des
Tages aus echten Songdauern (Bibliotheks-Scan) und nomineller
Crossfade-Ueberlappung (`audio.crossfade_s`, wie im Tagesplan). Der
Anker ist die Wahrheit (ICY, truth.json): Bei jedem Positionswechsel
re-ankert die Uhr, Drift kann nur innerhalb des laufenden Songs
entstehen. Jede eingefuegte Sprech-Einheit (News-Intro, News-Bloecke,
Host-Clip, statischer Programm-Intro-Clip) verschiebt alles Danach um
ihre VOLEN Dauer und wird persistiert (state/playclock.json,
pro Sende-Tag) - nach Director-Neustart baut sich die Uhr deterministisch
wieder auf. M0.5.9 (On-Air-Fund 18.12.2026): Die .liq-Queues spielen
Clips TROCKEN (to_breaks ohne Fade-In, to_music faded nur den Folgesong
hoch, ohne dessen Start zu verschieben) - der Clip belegt also seine
volle Dauer, und die Songgrenze mit Insertion bekommt KEINEN
Crossfade-Anteil (vorher: dur minus Overlap PLUS Grenze minus Overlap,
Prognosen hinter einem Break liefen ~16 s zu frueh). Gleichzeitig
ersetzt die .liq den pegelabhaengigen Auto-Crossfade (0-3 s, mitunter
keine Ueberlappung) durch eine deterministische 8-s-Transition
(`cross(to_next, music)`), exakt dem Plan-Modell entsprechend: vorher
war JEDE Song-Ende-Prognose real 5-8 s zu frueh und sprang beim
naechsten ICY-Re-Anker auf den korrekten Wert (Drift wuchs real nur
~0.5 s je Grenze, Song 227 startete 38 s spaeter als prognostiziert).
M0.5.8: Die Plan-Zeitleiste ist VERKETTET wie die
durchlaufende M3U (orchestrate._flatten startet nur den ersten Block
nominal, jeder weitere klebt ans Ende des Vorgaengers); Underfill und
Overflow sammeln sich im Anker-Drift, der bei jedem ICY-Positionswechsel
neu gemessen wird. On-Air-Fund 18.12.2026: Ein per Gummi ueberlanger
Filler liess die Plan-Zeiten den Folgeblock ueberlappen, der globale
Drift projizierte alles Danach zu frueh (Echoes 23:21 in einer
~100-s-Restluecke, Folgesong laut Uhr 13:38 vor wirklichem Ende).

**Slot-Regeln (Host-Breaks, Rolling):** "Freier Zeitpunkt" =
Songgrenze. Es gibt keine Planminuten, kein Suchfenster, keine
Obergrenze mehr.

- **Back-Announce (rollend):** Basis ist das Ende der REAL ausgespielten
  letzten Sprech-Einheit (Stunden-Intro, vorherige Back-Announce-Zeile;
  die Uhr-Insertion entsteht mit dem Push). Danach muessen mindestens
  `voice.min_gap_s` (600 s) vergehen; Ziel ist die ERSTE Songgrenze
  danach - egal ob ein langer Song, zwei oder drei dazwischen laufen.
  Nach dem echten Abspielen dieser Zeile gilt dieselbe Regel wieder.
- **Unterdrueckung (7-Minuten-Regel):** Wuerde der Outro+News-Block
  weniger als `voice.outro_gap_s` (420 s) nach der geplanten Zeile
  kommen, entfaellt die Zeile (nicht nur verschoben: entfaellt). Der
  Host schweigt vor dem Block still.
- **Genau EINE aktive Zeile gleichzeitig:** Der Planner adoptiert das
  eine aktive Marker-File pro Sende-Tag (Ziele koennen durch Drift/
  Insertionen wandern); gepushte/verfallene Marker sind keine
  Konkurrenz mehr. Haengengebliebene Renders heilen selbst
  (15-Min-Stale -> zurueck auf planned).

**Outro+News-Block (unteilbar):** Das Outro ist KEIN eigenstaeendiger
Slot mehr, sondern der erste Clip des News-Blocks: Outro-Zeile ->
News-Intro -> Block-Clips, EIN unteilbarer Block in derselben Queue.
Die News-Fenster-Regeln (x:00:00-x:00:59, Fall A/B) und die
30-Sekunden-Regel gelten fuer den GESAMTEN Block. Host des Outros ist
die ENDENDE Show (nicht die kommende). Die KI weiss aus `news_block`
im Kontext, ob der unterbrochene Song nach den News FORTGESETZT wird
("song continues right after the news") oder endet (Showwechsel:
"song ends, next show after news" / Showfortsetzung: "song ends, same
show continues"). Outro fehlt oder failt -> Block laeuft ohne (News
pusht NIE auf das Outro wartend); News entfallen -> kein Outro. Die
Uhr-Insertion deckt den ganzen Block ab (bei Resume inkl. Song-Rest,
damit alle Folgegrenzen stimmen).

**Reihenfolge nach dem Block:** Bei Resume zuerst der Song-Rest, DANN
das Intro; sonst direkt das Intro. Danach rollt die Kette weiter
(Basis = reale Ausspielzeit des Intros).

**Stunden-Intro:** Immer nach den News (News-Ende = fruehester Anker,
nie davor). Reihenfolge: Host-Zeile -> statischer Programm-Intro-Clip
-> Song (Jakobs Entscheidung 18.12.2026). Ausnahme: bei News-Interrupt
mit Programmfortsetzung wird der unterbrochene Song erst zu Ende
gespielt, DANN das Intro. Die KI weiss, ob das Programm anfaengt
(Willkommen) oder nur die Stunde weiterlaeuft (KEINE Neu-Vorstellung).
Bei Shows ohne Host-Zeile (Autopilot) ertont der Programm-Intro-Clip
trotzdem - allein.

**News:** IMMER zwischen x:00:00 und x:00:59. Liegt eine Songgrenze in
der x:00-Minute, starten die News exakt dort (Fall A, nichts wird
geschnitten); sonst exakt um x:00:00 mit kurzem Fade (~2 s, .liq-
Transition) und Interrupt (Fall B): Die Position am Fade-Ende wird
gemerkt, nach dem Bulletin setzt der Song exakt dort fort (kurzes
Fade-In). AUSNAHMEN: (a) Rest <= 30 s (`news.min_rest_resume_s`) ->
Rest verwerfen, naechstes Element (Sicherheitsnetz gegen Uhr-Abweichung;
bei sauberer Uhr gewinnt in dem Fall immer Fall A); (b) FENSTER-ZWANG
(M0.5.10): In einer Fensterstart-Stunde (Plan-Fenster mit start_hour ==
Stunde) gibt es NIE Fortsetzung - das neue Programm startet nach den
News wirklich. Haengt die Kette im Altfenster, schneidet der Push die
M3U auf das Zielfenster und skippt; die Kette exakt am Fensterstart
ist der Klammer-Fall ohne Schnitt. Die Kette im Zielfenster ist ein
FRUEH-Verstoss (Messung `early_s`, s. 1.1). News-Deferral/Album-
Schonung ist GESTRICHEN (abgesegnt): News werden erzwungen, Interrupt
+ Resume machen den Eingriff ertraeglich.

**KI-Kontext:** Der Prompt bekommt die exakt berechnete Playout-Uhr-
Zeit (auf Minute gerundet) UND die Songs, die real davor/danach
laufen (Uhr-Indizes, nicht Plan-Rechnung). Back-Announce zeigt die
Songs SEIT der letzten Sprech-Einheit (`first_past_idx`, max. 4, nicht
ein festes Fenster) - die KI weiss exakt, was seit ihrer letzten
Zeile lief. Das Outro bekommt `news_block` (Modus, Resume,
unterbrochener Song). Dazu Ledger-Digest (eigene + alle Zeilen) und
Gags.

**Berechnungs-Zeitpunkt:** Die Rolling-Kette plant die naechste
Zeile, sobald die vorherige gepusht ist (Insertion = reale Basis);
ausstehende, aber noch nicht gepushte Einheiten (Intro nach Resume-
Rest) haelt der Marker vor (die Kette misst sich an der geplanten
REALen Ausspielung). Sonderfall Intro nach News: Vorausberechnung nach
dem :50-News-Render (deterministisch aus der Uhr), Push vor News-Ende
(Fall A: direkt hinter die News-Clips in dieselbe Queue, FIFO; Fall B
ohne Resume: waehrend der News), Validierung nach dem Abspielen. Das
Outro wird geplant, sobald der News-Marker gerendert ist (~:50), und
vom News-Push MIT gepusht (FIFO: Outro zuerst).

**Programm-Intro-Clips (statisch, Jakob produziert):** Ertoenen am
Programmanfang bzw. bei Programmfortsetzung nach den News, im Resume-Fall
nach dem fortgesetzten Song, und seit
M0.5.11 (Jakob 19.12.2026) ZUSAETZLICH nach jeder Backannounce-Zeile
(voice.program_clip_after_backannounce, Default true; Best effort: faellt
der Clip-Push aus, bleibt er weg, KEIN Retry, die Zeile doppelt nicht).
v3 (Jakob 18.12.2026): KEIN intro_clip-Key je Format mehr - die Datei
wird per Namenskonvention erkannt: <onair>/imaging/intro_<fmt_key>.mp3
(Format "album_marathon" -> intro_album_marathon.mp3). Fehlt sie,
greift der Stations-Fallback voice.program_intro_clip. Die News haben
ihr eigenes, SEPARATES Intro (news.intro_clip). Kein Fade-IN in
den Clip (er startet trocken), nur Fade/Crossfade NACH dem Clip in den
Folgesong; alle Dauern stehen in der Playout-Uhr. Sonderfall 02:00
(Programmanfang ohne News): Der Clip laeuft am Songrand der alten
Nacht (der neue Sende-Tag beginnt), Host-Zeile nur, wenn die Show-Politik
intro erlaubt.

**Host-Verwaltung (station.yaml `hosts:`):** Hosts zentral
konfiguriert (ID, speaker_ref, Persoenlichkeit, Running Gags).
Aufloesung v3 (Jakob 18.12.2026): PRO FORMAT genau EIN Host -
format.host (String) oder Liste (deterministische Zufallswahl EINES
Hosts pro Sendung, Seed Tag|Format: alle Zeilen derselben Show
sprechen denselben Host) -> Stations-Default (hosts.default_host).
Aufgabe-spezifische Overrides (hosts:-Map) ENTFALLEN; die News
behalten ihr eigenes Modell (news_hosts-Alternierung, SPEC 0).
TTS speaker_ref PRO REQUEST (llamacpp-Engine); Kaskade v3: expliziter
speaker_ref in station.yaml -> Namenskonvention <state>/voice/
<host_id>.wav (Host "matto" -> matto.wav, keine Config noetig) ->
Env-Default (LLAMACPP_TTS_SPEAKER_REF). Running Gags v3: Eintrag
String (Phrase) oder {phrase, hint} - der Hint ist die Einsatz-
Anweisung im Prompt, gebucht/erkannt wird NUR die phrase (Substring,
stabiler Ledger-Schluessel).

**Pflicht-Regeln (M0.5.10, song_rules):** Ein Host kann in station.yaml
PRO ARTIST eine Regel definieren ({artist, rule}, hosts.definitions).
Anders als Running Gags: PFLICHT ohne Limit (jedes Vorkommen des
Artists in past/upcoming), KEINE Ledger-Buchung. Der Prompt rendert
sie als MANDATORY-Block (persona.py), die zugehoerigen Floskeln sind
von der n-Gramm-Wiederholungspruefung ausgenommen (voice.py
FIXED_PHRASE_PATTERNS, sonst wuerde die unlimitierte Pflicht den
zweiten Einsatz toeten). Erster Fall: Benni + Billy Idol - Benni
erklaert JEDES Mal aggressiv seine Fucking-Liebe (Jakob 18.12.2026,
Profanity on air ist okay, der Sender ist rein privat). Benni
moderiert die High-Energy-Rock-Formate 13-17 (afternoon_drive,
eighties_overdrive, guitar_hour; formats.yaml host:) und ist
News-Host 2 - bei News gilt keine Persona (SPEC 0).

**Ledger v2:** Ein gemeinsames Ledger bleibt; jede Zeile traegt die
Host-ID. Zwei Prompt-Sichten: eigene Zeilen (Phrasen-Dedupe) + alle
Zeilen des Senders (thematische Dedupe ueber Hosts hinweg). Running
Gags kommen aus der Host-Config, das Ledger zaehlt Einsaetze;
Default-Rhythmus: max. 1x pro Sendung (pro Programm, Datum + Fenster)
je Gag - verschiedene Gags sind parallel moeglich (Jakobs Entscheidung
18.12.2026).

**Entfallen (v1/v2-Mechanik):** render_lead-Fenster-Push-Logik,
push_grace, 30-min-Album-Deferral, Stacking-Guard, news_defer/
album_defer_max_s, News als EIN Clip, alte Plan-Uhr-Zeitansage; ab
v2.1 ZUSAETZLICH die Planminuten (voice.slots :25/:57), das
+-1-Minuten-Suchfenster (slot_window_s), die 10-Minuten-Obergrenze
(max_late_min) und das nächtliche Outro-Fallback (ein Outro ohne
News existiert nicht mehr; ohne aufloesbare Show gilt nachts: gar
keine Breaks). Bleiben: Show-Politik (breaks-Listen), Validierung,
Ledger, Notfall-Verhalten (SPEC 0), News-Render um :50, Neustart-
Selbstheilung, track_sensitive fuer Breaks.

## 2. Kontinuität: das Ledger

- **Play-History**: alle Songs mit Timestamp + Format (Basis für Countdowns, Coollists, Statistiken).
- **Wortlautprotokoll**: letzte ~10 Ansagen wörtlich, mit Sendung und Uhrzeit.
- **Threads**: offene Themen, Running Gags, Tagesmotto, Wetter-Snapshots, News-Schlagzeilen der letzten Stunden.
- **Formulierungs-Sperrliste**: benutzte Phrasen der letzten 2 h.

Prompt-Schichten je Ansage: Persona → Show-Kontext → Ledger-Auszug → Aufgabenprompt. Hard rule: Callbacks nur mit Ledger-Beleg, keine erfundenen Songs/Fakten. Der Host kennt den Tagesplan und darf auf frühere Sendungen des Tages anspielen („this morning we heard...").

## 3. Ansagen & Musik

### 3.1 Zwei Stimmebenen + Ansage-Typen

- **Host (dynamisch, S2 Pro + Clone):** Intro, Back-Announce, Transition, Time/Weather, Teaser, News-Überleitung. Dichte nach Mood-Fenster (Morning dicht, Deep Cuts sparsam, Late Night selten; Startwerte im Config, feinjustiert nach Hörerfühl). Emotion-Tags sparsam (ca. jede 3.-4. Ansage eine Zutat).
- **Imaging (statisch, vorgefertigt):** Sendungsnamen, Station-IDs, Top-of-Hour-Elemente als fertige Audio-Dateien. Jakob produziert sie (Stimme + Effekte + Mixing), der Director spielt sie getaktet. Starter-Pack (Vorschlag): Stationsname-Sweeper, die ~12 Formatnamen aus 1.2, „News is coming up at the top of the hour", Countdown-Fanfare.
- **News-Voice (dynamisch, eigene Referenz):** nur die Nachrichten, immer dieselbe Stimme.

### 3.2 Musikauswahl: AudioMuse + Regelwerk, das LLM wählt NICHT

Der Picker pro Musikblock läuft in vier festen Schritten, jede Entscheidung wird mit Begründung geloggt (Auditierbarkeit: jede gespielte Song-Wahl ist im Nachhinein erklärbar):

**Schritt 1 — Kandidatenset:** Jedes Format (aus dem Format-Pool) definiert seine Klangidentität über **5-10 Seed-Songs** in der Config (nicht einen Song: eine Liste deckt die Bandbreite des Formats ab). Die **Seeds selbst sind Teil des Kandidatensets** (sie sind die definierenden Songs des Formats und müssen im Sender natürlich laufen), dazu liefert AudioMuse für jeden Seed die ähnlichsten Songs der Bibliothek (z. B. Top 50 je Seed); die Vereinigung ergibt das Kandidatenset (typisch 100-400 Songs, dedupe). Seeds und Songs mit Ähnlichkeit zu mehreren Seeds bilden den Format-Kern und bekommen ein höheres Ziehungsgewicht (Overlap-Zählung) — das sortiert automatisch: der typische Sound des Formats bleibt präsenter als Grenzfälle. Gegen Überdrehung schützen die normalen Regeln (Coollists/Sperren), auch für Seeds. Fällt der AudioMuse-API-Weg weg: Kandidatenset rein über Genre-Tags (Seeds inklusive), Rest identisch.

**Schritt 2 — Harte Regeln (Screening):** Aus der Kandidatenmenge fliegen raus:
- Song-Coollist: in den letzten 8 h gespielt
- Artist-Sperrfrist: Artist lief in den letzten 60 min
- Max. 1 Song pro Artist und Trennfenster (zeitbasiert, `artist_separation_min` auf der Content-Uhr; M0.5.13: das Fenster statt des Blocks ist die Planungseinheit), kein Album zweimal im selben Trennfenster
- Energie-Filter nach Slot-Position: jeder Block hat eine Energiekurve (Einstieg energiegeladen, Mitte trägt, Ende Richtung Überleitung abflachend); zulässig ist nur, was in das Energieband der Position passt (AudioMuse-Energy-Wert)
- Format-Ausnahmen dürfen Regeln bewusst brechen: Double-Shot-Formate ignorieren die Artist-Sperre, die Album Hour spielt ausnahmsweise ganze Alben

**Schritt 3 — Sequenz-Bau (Duration-Matching):** Aus dem Screen-Rest (typisch 30-400 Songs) baut der Picker die Songfolge: M0.5.13 plant er das GANZE Programmfenster in EINEM Lauf (`picker.pick_window`), kumuliert echte Datei-Laufzeiten als Wandzeit (Laenge minus Crossfade je Songgrenze) und landet innerhalb ±30 s am Fensterziel (Wandlaenge + `day.window_margin_min`). Die Artist-Trennung innerhalb des Fensters ist zeitbasiert auf der Content-Uhr (ein Artist fruehestens nach `artist_separation_min` wieder, Double-Shot 2x; Alben analog, ungelockert). Passt keine Kombination (z. B. 3 min Rest, aber kein passender Song): Schritt 4, ansonsten fertig.

**Schritt 4 — Gummi + FENSTER-Fallback-Leiter:** Restluecke am Fensterende auffuellen. M0.5.8: Der Filler muss PASSEN (Suchfenster `gap - tolerance` bis `gap + gummi_max_extra_s`, Default 120 s, Auswahl nach minimaler Abweichung von der Luecke), nicht mehr der laengste Kandidat sein. M0.5.13 (Jakob: "es darf nie ein underfilled geben"): Bleibt danach eine Luecke, laeuft die Leiter am Fensterende: Stufe 1 Artist-Trennung gelockert (in-Fenster auf Boden `artist_separation_floor_min`, Default 20 min, plus Ledger-Trennung; die Double-Shot-Obergrenze und die Album-Regel bleiben aktiv), Stufe 2 zusaetzlich Song-Coollist auf Boden `song_cooldown_floor_min` (Default 60 min) gelockert + breiteres Suchfenster bis Luecke + `gummi_max_extra_s_relaxed` (Default 300 s). Danach Re-Rolls (-R1 normale Regeln mit anderem Seed, -R2 voll gelockert mit denselben Boeden), der beste Versuch gewinnt (Score: gefuellte Wandzeit, gedeckelt). underfilled bleibt NUR, wenn der Pool selbst voll gelockert keinen Song irgendeiner passenden Laenge hat - dann ist der Pool das Problem (diag), nicht der Picker; day_summary markiert solche Fenster. Der Auffuell-Schwanz (Block C, letztes Fenster) deckt den Tag auf 24 h + `day.fill_margin_min` und nutzt dieselbe Leiter; ein Block F existiert seit M0.5.13 nicht mehr (das Fenster pickt sein Ziel selbst).

**Rotation über Tage:** Jedes Spielen aktualisiert die Coollists; dadurch arbeitet der Sender die Bibliothek über Tage gleichmäßig durch, statt Favoriten zu loopen. Optionaler Config-Knob (M1+): Rotationsgewichte (z. B. Lieblingsstärken aus der Jellyfin-Bibliothek erhöhen die Ziehungswahrscheinlichkeit leicht). Die Woche-Statistik dieser Historie füttert den Sonntag-Countdown.

### 3.3 Featured Album (Album Hour, 17-20 Uhr)

Algorithmus statt Zufall (nächtlicher Lauf, Seed = Datum):

1. **Kandidaten + Qualitäts-Gate:** Alben der Bibliothek mit überwiegend langen Tracks (Filter: mind. die Hälfte der Songs > 6 min) UND Abend-Mood-Passung (AudioMuse-Energie „episch/niedrig-mittel") UND **Affinitäts-Score**: Jakobs eigenes Hörverhalten (Jellyfin/Jellystat-Play-Historie) als Hauptsignal — ein Album braucht ein Mindestmaß an eigenen Plays, um überhaupt kandidieren zu können; mehr eigene Plays erhöhen auch die Ziehungswahrscheinlichkeit (Gewicht). Damit ist „gut genug" definiert als: *Album, das Jakob tatsächlich hört und das in den Abend passt* — die einzige Wertung, die auf seinem Sender zählt. Bei Gleichstand entscheidet Zufall. Plus **Blacklist-Config**: einmal gevetoertes Album kandidiert nie wieder.
2. **Core-Disc-Logik (Disc-2-Falle):** Der Kandidaten-Filter (Länge, Affinität) rechnet nur mit der **Haupt-Disc** eines Albums (Disc 1, bzw. die Disc mit den meisten Normal-Tracks); Bonus-/Live-Discs verfälschen weder Länge noch Score und disqualifizieren so kein eigentlich passendes Album. Die Album Hour spielt standardmäßig ebenfalls nur die Haupt-Disc in Track-Reihenfolge; Ausnahmen (echte Live-/Konzept-Doppelalben, bei denen Disc 2 dazugehört) per Config-Flag pro Album (`include_discs`).
3. **Screening:** nicht in den letzten 14 Tagen featured; Artist nicht unter den letzten 3 Featured Albums; Genre nicht identisch mit gestrigen (wöchentliche Streuung).
4. **Auswahl:** gewichteter Zufall über den Rest (derselbe Mechanismus wie der Tagesplan).

**Takt:** täglich im Album-Hour-Fenster (17-20 Uhr). Sinkt der qualifizierte Pool unter ~25 Alben, reduziert der Director die Taktung automatisch (z. B. 3x pro Woche + normale Musikblöcke an den übrigen Tagen).

**Fakten für den Host — vollautomatisch, keine manuelle Pflege:** Sobald das Album des Tages gezogen ist, recherchiert der Director overnight selbst: MusicBrainz (verlässliche Metadaten: Jahr, Label, Besetzung) + Wikipedia-Zusammenfassung (falls ein Artikel existiert). **Quellenhierarchie bewusst: MusicBrainz ist die Wahrheit, NICHT die Datei-Tags** (in Jakobs Bibliothek sind Jahres-Tags bekannt unzuverlässig, alle anderen Tags verlässlich). Gemma bekommt nur die verifizierten Fakten geliefert und formuliert daraus zwei, drei englische Sätze im Host-Stil — es darf keine eigenen Jahreszahlen/Wissen einbringen, nur das vorgelegte Material sprachlich formen. Keine Quellen gefunden → generische Intro-Ansage ohne Fakten. Ergebnis wird gecacht (ein Album wird nur beim ersten Feature recherchiert). Manuelle Korrektur bleibt möglich (Config-Edit), ist aber nie nötig.

## 4. Technische Architektur

### 4.1 Render-Philosophie: gestaffelte Frische

- **Tier A (nacht, ~03:00):** Tagesplan-Algorithmus (Format-Clock) + Featured Album + Show-Intros + Teaser + Evergreen-Rubriken: Skripte und Renders für den ganzen Tag.
- **Same-Day-Rebuild (M0.5.12, On-Air-Fund 19.12.2026):** Wird der laufende Sende-Tag neu gebaut (z. B. `directorctl build --date <heute>` + `truth-jump`), blockieren Ledger-Einträge mit Zukunfts-ts (der Plantag des Morgigen) die Artist bewusst NICHT: `_played_map` sieht age < 0 als Sperre, der Morgen-Plan deckte sonst jeden Genre-Pool ab (Overnight und Album Marathon LEER, Morning/Deep Cuts ausgehungert). Tier A bleibt unberührt (baut nie den laufenden Tag); moegliche Artist-Wiederholungen gegen morgen sind die kleinere Suende.
- **Tier B (rollierend, 60-120 min Vorlauf):** normale Musik-Ansagen laufen nach.
- **Tier C (kurzfristig):** News um :50 (frisch gezogen, übersetzt, gerendert), Wetter um :40.

```mermaid
flowchart TD
  subgraph director["Director, vm-services"]
    plan["Tier A nachts: Tagesplan + Skripte"]
    roll["Tier B rollierend + Tier C :40/:50"]
    ledger["Ledger JSON"]
    rules["Regelwerk + AudioMuse + Duration-Matching"]
  end
  subgraph gpu["vm-intelligence, sequenziell"]
    gemma["Phase 1: Gemma 4-12B, Skripte"]
    s2["Phase 2: S2 Pro, Renders mit speaker_ref"]
  end
  subgraph air["On Air"]
    queue["Clip-Queue WAV, -16 LUFS"]
    liq["Liquidsoap + Imaging-Pack"]
    ice["Icecast + Now-Playing"]
  end
  plan --> rules --> gemma --> s2 --> queue --> liq --> ice
  roll --> gemma
  ledger <--> gemma
```

### 4.2 Director-Pipeline pro Ansage

Scheduler → Prompt (Persona + Format + Ledger + Aufgabe) → Gemma → Skript-Validierung (nur echte Songs, Länge ok) → S2-Pro-Render (mit `speaker_ref`, News mit News-Referenz) → Audio-Check (Dauer plausibel) → ffmpeg: -16 LUFS → Queue → Ledger-Update. Fehler bei einem Schritt = Ansage wird verworfen und übersprungen. Musik läuft unabhängig weiter. Mehr nicht (bewusst, nach Jakobs Redundanz-Verzicht).

### 4.3 VRAM: sequenzielles Rendering (Jakobs Entscheidung)

Nie LLM und TTS gleichzeitig. Der Director orchestriert Phasen: erst alle Skripte einer Charge (Gemma), dann alle Renders (S2 Pro). Zwei Umsetzungsvarianten, Build-Verifikation entscheidet:

- **Variante A (bevorzugt, zu verifizieren):** Ein llama.cpp-Router mit **beiden Modellen im `--models-dir` und `--models-max 1`**: der Router lädt Modelle on demand und wirft das jeweils andere raus. Ein Dienst, kein Container-Gewechsel, Open WebUI bleibt angeschlossen.
- **Variante B (Fallback):** Zwei Dienste, der Director stoppt/startet sie über ein kleines Script nur während der Renderfenster.

Ladezeit ~30-60 s pro Wechsel ist im Batch-Betrieb egal (Alles im Voraus, on air merkt man nichts). Tagesprofil: 1 großes Tier-A-Fenster nachts, Tier-B-Chargen alle ~60 min, News-Render :50. Damit ist die P100 nie überlastet, und die Q8-Qualität bleibt komplett erhalten (kein kleineres Quant nötig).

### 4.4 News-Pipeline (englisch, Drei-Block-Format)

- **Quellen:** ORF Österreich (`rss.orf.at/oesterreich.xml`), Tagesschau Europa (`tagesschau.de/ausland/europa/index~rss2.xml`), Der Standard International (`derstandard.at/rss/international`).
- **Verarbeitung :50:** RSS ziehen -> Gemma (EIN Call, Bloecke durch `%%%`-Trennzeilen getrennt) dedupliziert Ueberschneidungen, sortiert jede Meldung in genau einen Block, uebersetzt ins Englische, Nachrichten-Stil (kurz, faktisch, keine Kommentare, keine Wertung): **Austria** (2-3 Meldungen) -> **Europe** (2-3) -> **World** (2-3). Gesamt-Fenster 15-75 s (je Block 3-45 s), Validierung je Block UND gesamt.
- **Voice:** GETRENNTE Clips je Block (per-Request speaker_ref), Host-Alternierung logisch - IMMER News-Host 1 zuerst (1.5/SPEC 0). Statisches News-Intro (Jakobs Produktion, <onair>/imaging/) davor; alle Dauern in die Playout-Uhr.
- **On air x:00:00-x:00:59:** EIN unteilbarer Block: Outro-Zeile der endenden Show (v2.1) -> News-Intro -> Block-Clips. Fall A (Songgrenze in der Minute) -> breaks-Queue am Songrand; Fall B -> news-Queue exakt um x:00:00 (Fade ~2 s), danach Resume an gemerkter Position oder Skip bei Rest <= 30 s / Fenster-Zwang (1.5, M0.5.10: an Fensterstart-
Stunden schneidet der Push die M3U auf das Zielfenster und die
Wahrheit wird am Sprungziel verankert). Die Uhr-Insertion deckt den
ganzen Block ab (Resume: inkl. Song-Rest; Sprung: hinter dem Anker,
die projektive Startzeit im Truth-Anker ersetzt sie).
- **Dedup-Regel:** dieselbe Story aus mehreren Quellen = eine Meldung, die relevantere/zeitnaehere Quelle gewinnt. Der Ledger merkt sich die Schlagzeilen der letzten Stunden (mit Host-Attribution), damit die :00-News nicht die :00-News von vor drei Stunden nacherzaehlen. Generator-seitiges Story-Dedupe (M0.5.7, On-Air-Fund 18.12.): Die News-Zeilen (`kind=news`) der letzten 6 h aus dem Ledger wandern als `already_reported`-Liste in den News-User-Prompt („OLD NEWS - do NOT retell"), NUR die News-Zeilen, keine Host-Lines; die 5-Gramm-Validierung gegen `recent_lines` aller Arten bleibt als Backstop scharf. M0.5.9 (zweiter On-Air-Fund 18.12.): Beide Seiten der 5-Gramm-Pruefung werden vor dem Vergleich um die bewusst GLEICHBLEIBENDEN Floskeln bereinigt (voice.strip_fixed_phrases: News-Sign-off „More music right here on …", Zeitcheck-Opener „It's N o'clock, the news:", alle Running-Gag-Phrasen aller Hosts) - der Sign-off steht wortidentisch am Ende JEDES Bulletins und killte sonst nach der ersten erfolgreichen News des Tages jedes Folge-Bulletin am letzten Block; Gag-Einsaetze kollidierten analog mit dem Vorfenster. Story-Inhalt bleibt voll scharf.

### 4.5 Podcast-Pipeline

Director-Plugin (kein Extra-Dienst): nächtlicher RSS-Pull je Abo, neueste Episode in tank-Musikverzeichnis-Unkanal (eigener Ordner), Slots kommen aus dem Tagesplan (1.3). Ansage + Imaging-Sting + Episode + Übergang zurück ins Format. „Jetzt läuft" zeigt Podcastname.

### 4.6 Wetter

Open-Meteo (keyless, DSGVO-sauber) für Rohrbach/Wien. Zeitpunkte: Morning Drive, Time-Slots, Teaser. Fällt die API aus: Ansagen ohne Wetter, Punkt.

### 4.7 Konfiguration & Verwaltung (Extension & Steuerung)

**Grundsatz: Config-first, keine Web-Oberfläche fürs MVP.** Alles Steuerbare lebt in versionierten Config-Dateien im Repo (Git = Historie, Diffs, Rollback). Die Ledger- und Play-Daten sind Laufzeit-Daten und liegen getrennt im Datenverzeichnis.

| Datei | Inhalt |
|---|---|
| `config/station.yaml` | Stationsname (The B-Side), Sprache, LUFS, Pfade, Stunden-Anker (News-Slot), Sonderregeln |
| `config/persona.md` | Der komplette Host-Prompt als Markdown: Charakter, Stil (amerikanisch), harte Regeln (keine Erfindungen, Tag-Dosierung), Beispiele |
| `config/formats.yaml` | Mood-Grid + Format-Pool: pro Format Name, Imaging-Line, Seed-Songs, Ansage-Dichte, Musikprofil, Regelausnahmen (Double Shots etc.) |
| `config/news.yaml` | RSS-Feeds, Blockzuordnung (Austria/Europe/World), Meldungsanzahl |
| `config/podcasts.yaml` | Abos (RSS-URLs), Fenster-Häufigkeit |
| `config/albums.yaml` | Blacklist, `include_discs`-Flags, fakultative Fakten-Overrides |

**Erweiterung = Config-Edit:** Neuer Programmpunkt = ein neuer Eintrag in `formats.yaml` (Name, Seeds, Dichte, Imaging-Line-Zuordnung) — ab der nächsten nächtlichen Planung ist er im Zufallspool. Neuer Feed, neues Podcast-Abo, neues Album-Veto: je eine Zeile. Die Formatnamen mit Stationspräfix („The B-Side Album Hour") heißen nach der Namensentscheidung neu; Imaging-Lines referenzieren den Config-Wert.

**Betrieb:** kleines CLI (`directorctl status | plan | override | …`) für Diagnose und manuelle Tagesplan-Overrides; keine UI-Zwangsjacke. Eine schlanke Weboberfläche (Jetzt läuft, Tagesplan einsehen, Overrides setzen, Blacklist verwalten) ist als optionale Erweiterung nach M3 vorgesehen, bewusst nicht früher: erst wenn der Sender läuft und die Bedürfnisse klar sind.

### 4.8 Deployment, Container & API-Integrationen

**Laufort & Compose:** Der Sender läuft als **eigener Compose-Stack auf vm-services** (getrennt von arr-suite etc.), ein zentrales `docker-compose.yml` im Repo mit **drei Containern**:

1. `liquidsoap` — Playout (Playlists, Crossfade, Ducking, sendet an Icecast; boring & stabil, keine Abhängigkeit zum Director außer dem Queue-Ordner)
2. `icecast` — Stream-Endpoint :8000
3. `director` — Python-Sendeleitung (Scheduler, Picker, Ledger, LLM/TTS-Calls, ffmpeg-Post)

Begründung (Beschluss 15.12.): drei Container statt einem, damit Director-Updates den Playout nicht unterbrechen. Geteilte Volumes: `onair/` (Director schreibt Clips, Liquidsoap spielt sie) und die Musikbibliothek read-only per NFS-Mount in liquidsoap + director.

**vm-intelligence bleibt separat:** Der Radio-Stack dupliziert KEINE Inferenz-Container. Der Director konsumiert über statische LAN-IPs (10.0.0.50) die bestehenden Dienste der intelligence-Compose: Gemma über llama.cpp :8080, S2 Pro-TTS :8083 (sequenziell nach 4.3), AudioMuse :8000. Die KI-VM wird also nur per HTTP integriert, nie direkt angefasst.

**API-Endpunkte & Credentials:** Alle Integrationen stehen in **`config/integrations.yaml`** (URLs, Ports, Referenz-Clip-Pfade für Host- und News-Stimme), Secrets (API-Keys für Jellyfin/Jellystat und AudioMuse) über **`.env`** außerhalb des Git. Keyless-APIs (Open-Meteo, MusicBrainz, Wikipedia, News-RSS) brauchen keine Credentials. Übersicht:

| Integration | Zweck | Config |
|---|---|---|
| llama.cpp :8080 | Gemma-Skripte | `integrations.yaml` |
| S2 Pro-TTS :8083 | Renders (+ `speaker_ref`-Pfade) | `integrations.yaml` |
| AudioMuse :8000 | Similarity/Energie | `integrations.yaml` + `.env` (Token) |
| Jellyfin/Jellystat | Hör-Historie (Affinitäts-Score) | `integrations.yaml` + `.env` (API-Key) |
| Open-Meteo, MusicBrainz, Wikipedia, RSS-Feeds | Wetter, Album-Fakten, News | keyless, URLs in den jeweiligen Configs |
| Musikbibliothek | NFS read-only | Compose-Volume |

## 5. Sounddesign (Jakobs Domäne)

- Imaging-Pack: Stationsname-Sweeper, Formatnamen, News-Chime, Countdown-Fanfare — als Dateien produziert von Jakob (Effekte, Mixing), Director spielt sie getaktet.
- LUFS: Musik unberührt, Sprachclips -16 LUFS (ffmpeg im Director), Imaging-Dateien bringt Jakob fertig gemischt.
- Icecast-Now-Playing-Metadata sauber; „Jetzt läuft"-Webseite (Phase 3, optional).

## 6. Noch offen (nur noch Feinheiten)

1. Podcast-Abos: welche 2-3 englischen Podcasts?
2. Imaging: Stimm-Rohmaterial für die Promo-Voices (Jakob produziert) — Zeitbedarf abschätzen, bis dahin Imaging-Slots leer lassen (News-Intro/Programm-Intro-Clips laufen dann ohne, kein Fehler).
3. Feinjustierung Ansagedichte nach ersten echten Sendertagen.
4. On-Air-Verifikation v2.1 (M0.5.4-Checks gelten weiter): Liquidsoap-Freeze beim Resume (Song setzt exakt fort), music.skip waehrend der News, News x:00-x:01, Intro-Reihenfolge Host-Zeile -> Clip -> Song. NEU: Outro direkt vor den News im selben Block, Rolling-Abstaende >= 10 min zwischen Hostlines, 7-Min-Unterdrueckung vor dem Block, `directorctl slots` zeigt die Kette. M0.5.10 zusaetzlich pruefen: Fensterwechsel zur vollen Stunde startet WIRKLICH das neue Programm (Fensternamen gegen Wanduhr in `directorctl slots`, Sprung-Notiz in der News-Zeile), geskippte Songs am Fensterrand sind Toleranz, Benni moderiert 13-17 (aggressive Persona, Billy-Idol-Pflicht) und liest als News-Host 2 nur mit seiner Stimme, 02:00-Swap schneidet den Vortag scharf ab.

## 7. Build-Reihenfolge

- **M0 (Sender geht on air):** Format-Clock-Scheduler + Mood-Grid/Format-Pool + Tagesplan + Regelwerk-Musikwahl + Liquidsoap-Grid + Intro/Back-Announce + Ledger + sequenzielles Rendering (4.3, Variante A verifizieren). Voller Musikbetrieb mit amerikanisch moderiertem Host, ohne News/Podcasts.
- **M1:** News-Pipeline (4.4) + Wetter + Time-Slots.
- **M2:** Podcast-Fenster + Countdown/Double Shots + Featured-Album-Logik.
- **M3:** Imaging-Pack-Integration + News-Voice als eigene Stimme + „Jetzt läuft"-Seite + Feinjustierung.
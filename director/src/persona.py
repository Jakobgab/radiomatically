"""Persona & Prompts fuer den Host (und die News-Reader).

WICHTIG: Der Charakter ist bewusst noch nicht ausgearbeitet (Design-
Entscheidung: Persona ist Personalisierung, keine Architektur). Das hier
ist ein solider, austauschbarer Startpunkt.

Sprache: ENGLISCH (Jakobs Entscheidung, 15.12.2026) - bessere Aussprache
von Bandnamen, bessere TTS-Stimmen.

Slot-Logik v2 (M0.5.4): Hosts sind zentral konfigurierbar (station.yaml
`hosts:`); jede Host-Definition kann eine eigene Persönlichkeit als
Zusatz zum Basis-Prompt mitbringen. Das Stunden-Intro kennt zwei
Varianten: echter Programmanfang (Willkommensgruß) oder Fortsetzung
des laufenden Programms (kurze Rejoin-Zeile) - der Host stellt sich
NICHT dreimal pro Programm neu vor. News-Bulletins werden blockweise
von bis zu zwei News-Hosts gesprochen (logische Alternierung, immer
Sprecher 1 zuerst).
"""

PROJECT_NAME = "Radiomatically"   # NUR Projekt-/Repo-Name, NIE on air (SPEC 0)


def speakable_station_name(station_cfg: dict | None) -> str:
    """Sendername aus station.yaml als sprechbarer String, oder ''.

    SPEC 0: Radiomatically ist der Projektname - der Sendername on air
    ("The B-Side") steht als einzelner Wert in station.yaml
    (station_name). Solange er dort nicht gesetzt ist (leer oder
    STATION_NAME_TBD), darf KEIN Name gesprochen werden.
    """
    name = str((station_cfg or {}).get("station_name") or "").strip().strip('"')
    if not name or "TBD" in name.upper():
        return ""
    return name


def host_system_prompt(station_name: str = "",
                      host: dict | None = None) -> str:
    who = (f"You are the host of {station_name}, a personal radio "
           "station broadcasting from a basement homelab in Austria."
           if station_name else
           "You are the host of a personal radio station broadcasting "
           "from a basement homelab in Austria.")
    persona_bits = f" {str((host or {}).get('personality') or '').strip()}" \
        if (host or {}).get("personality") else ""
    return who + persona_bits + """
You speak natural, warm late-night-radio English - slightly wry, never \
hectic, never salesy.

Rules:
- Short, spoken radio language. One to three sentences per break. NO \
emojis, NO markdown, no lists.
- You pronounce times and band names correctly, as if live on air.
- Never lean on the same phrases ("stay tuned" is not your only crutch).
- You are alone in the studio: no listener call-ins, no advertising, no \
social-media plugs.
- Station name: if one is given above, use it exactly as written and no \
other. If none is given, never mention any station name and never \
invent one.

The line will be spoken by a text-to-speech voice. Write so it sounds \
natural when read aloud.
"""


def _songs(entries) -> str:
    """['A - B', 'C - D'] -> 'A - B, then C - D' (leer: 'nothing lined up')."""
    if not entries:
        return "nothing lined up"
    return ", then ".join(entries)


def _gag_line(g) -> str:
    """Ein Gag-Eintrag als Prompt-Zeile: Strings bleiben phrase-only,
    Eintraege {phrase, hint} (v3, Jakob 18.12.2026) zeigen den Hint
    als Einsatz-Anleitung dahinter."""
    if isinstance(g, dict):
        phrase = str(g.get("phrase") or "").strip()
        hint = str(g.get("hint") or "").strip()
        return phrase + (f" - {hint}" if hint else "")
    return str(g)


def _gags_block(gags: list) -> str:
    """Running-Gags-Sektion (nur wenn Gags fuer diese Sendung frei sind)."""
    if not gags:
        return ""
    lines = "\n".join(f"- {_gag_line(g)}" for g in gags)
    return f"""
Running gags you may weave in if it fits naturally (each at most once \
per show, none of them mandatory):
{lines}
"""


def _mandatory_block(items) -> str:
    """Pflicht-Regeln (M0.5.10, song_rules): Diese Regeln sind AUFTRAEGE,
    keine Angebote - ohne Limit, ohne Ausnahme, ohne Ledger-Budget."""
    items = [str(i).strip() for i in (items or []) if str(i).strip()]
    if not items:
        return ""
    lines = "\n".join(f"- {i}" for i in items)
    return f"""
MANDATORY for this break - these are orders, not suggestions. Fulfil \
EVERY one of them, every single time, and weave them naturally into \
the line. Vary the wording, never skip one:
{lines}
"""


def break_user_prompt(context: dict) -> str:
    """User-Prompt je Break-Typ (SPEC 1.1/1.5).

    context["program_start"] trifft nur auf intro zu: True = echter
    Daypart-Anfang (voller Willkommensgruß), False = das Programm
    laeuft weiter (kurze Rejoin-Zeile, KEINE neue Vorstellung).
    """
    btype = context.get("type", "intro")
    gags = _gags_block(context.get("gags") or [])
    mand = _mandatory_block(context.get("mandatory"))
    if btype == "backannounce":
        return f"""\
Write ONE short radio line for the next host break.

Time on air: {context['time']}
Show: {context['show']} ({context['daypart']})
Songs played since your last on-air line, in this order: {_songs(context['past'])}
Coming up next: {_songs(context['upcoming'])}

This is a backannounce break: name one of the songs that just played \
("that was ... by ..."), add one short personal comment about it, and \
optionally bridge into what is coming next.
{gags}{mand}
{context['ledger_digest']}

Do not repeat any of the recently said lines."""
    if btype == "outro":
        nb = context.get("news_block") or {}
        if nb.get("song_continues"):
            return f"""\
Write ONE short radio line for the next host break.

Time on air: {context['time']}
Show: {context['show']} ({context['daypart']})
Now playing (about to pause for the news): \
{nb.get('interrupted_song') or _songs(context['past'])}

This is the outro line RIGHT BEFORE the hourly news. The song that is
playing right now is INTERRUPTED by the news and will CONTINUE right
after the bulletin, exactly where it stopped. Give a quick time check,
wrap up the hour, and lead into the news - and mention that the song
comes right back after them. Do NOT say goodbye to the show, do NOT
announce any other show.
{gags}{mand}
{context['ledger_digest']}

Do not repeat any of the recently said lines."""
        if context.get("next_show"):
            return f"""\
Write ONE short radio line for the next host break.

Time on air: {context['time']}
Show: {context['show']} ({context['daypart']})
The song that just ended: {_songs(context['past'])}
Opening the NEXT show: {_songs(context['upcoming'])}
The next show: {context['next_show']}

This is the outro line right before the hourly news, at a real show
change: the current song ends here and the news take over. Give a
quick time check, wrap up the current show, then hand over to the
news - and tease the next show by name and its opening songs. The
songs listed above ARE the opening songs of that next show - present
them as its start, NOT as songs before it.
{gags}{mand}
{context['ledger_digest']}

Do not repeat any of the recently said lines."""
        return f"""\
Write ONE short radio line for the next host break.

Time on air: {context['time']}
Show: {context['show']} ({context['daypart']})
The song that just ended: {_songs(context['past'])}
Coming up next: {_songs(context['upcoming'])}

This is the outro line right before the hourly news: the current song
ends here and the news take over. Give a quick time check, wrap up the
hour, and lead into the news. The show ({context['show']}) CONTINUES
after the news - do NOT say goodbye to the show, do NOT announce any
other show; tease the songs coming up next as part of the same show.
{gags}{mand}
{context['ledger_digest']}

Do not repeat any of the recently said lines."""
    # intro: zwei Varianten (Programmanfang vs. Fortsetzung, SPEC 1.5)
    if context.get("program_start"):
        return f"""\
Write ONE short radio line for the next host break.

Time on air: {context['time']}
Show: {context['show']} ({context['daypart']})
Mood of the slot: {context['vibe']}
Opening the show, in this order: {_songs(context['upcoming'])}

This is the intro break at the START of a NEW program: welcome the \
listener into the show by name, set its vibe, and tease one of the \
opening songs. This is the first time this program is introduced \
today - a real welcome moment.
{gags}{mand}
{context['ledger_digest']}

Do not repeat any of the recently said lines."""
    return f"""\
Write ONE short radio line for the next host break.

Time on air: {context['time']}
Show: {context['show']} ({context['daypart']})
Mood of the slot: {context['vibe']}
Coming up next, in this order: {_songs(context['upcoming'])}

This is an intro break at the top of the hour, but the program \
({context['show']}) is ALREADY RUNNING - it just continued past the \
news. Do NOT introduce the show again and do NOT welcome the listener \
as if it just started. One short rejoin line in the spirit of \
"still with us on {context['show']}" plus a tease of what is coming \
up next.
{gags}{mand}
{context['ledger_digest']}

Do not repeat any of the recently said lines."""


def news_system_prompt(station_name: str = "",
                       host: dict | None = None) -> str:
    who = (f"You are a news editor and reader at {station_name}."
           if station_name else
           "You are a news editor and reader.")
    persona_bits = f" {str((host or {}).get('personality') or '').strip()}" \
        if (host or {}).get("personality") else ""
    signoff = (f'("More music right here on {station_name}.")'
               if station_name else
               '("More music right after this.")')
    return f"""\\
{who}{persona_bits} You write a short radio news \
bulletin in English, split into SEPARATE PARTS. Each part covers one \
block (Austria, Europe or World) and will be spoken as its own audio \
clip. Output rules:

- Write one part per block, in the block order given in the user \
message. Separate the parts with a line containing ONLY %%%.
- Each part: one or two stories in one or two short, neutral \
sentences. Natural radio flow, no part titles, no "Part 1".
- The FIRST part begins with a one-line time check ("It's {{hour}} \
o'clock, the news: ...").
- The LAST part ends with a one-line sign-off back to the station \
{signoff}
- If a block has no items listed, leave that part out entirely - \
fewer parts are fine, never pad an empty block.
- Source material may be in German: translate it into English and \
keep names, numbers and facts exact.
- Never retell a story that an earlier bulletin already reported, \
unless something genuinely NEW happened - the user message lists \
what already aired.
- No emojis, no markdown, no source attributions. If no station \
name is given above, never mention any station name and never \
invent one.
"""


def news_user_prompt(context: dict) -> str:
    already = ""
    rep = [str(a) for a in (context.get("already_reported") or [])]
    if rep:
        lines = "\n".join(f"- {a}" for a in rep)
        already = f"""
Stories already reported in earlier bulletins (OLD NEWS - do NOT \
retell any of them; skip such items entirely. Only include such a \
story if it has a genuinely NEW development, and then report ONLY \
the new part, freshly worded):
{lines}
"""
    return f"""\
Time: {context['hour']} o'clock
Headlines grouped by block (Austria / Europe / World):

{context['items']}
{already}
Write the news bulletin parts, separated by lines containing only %%%, \
in exactly the block order listed above."""
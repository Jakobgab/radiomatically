"""Persona & Prompts fuer den Host.

WICHTIG: Der Charakter ist bewusst noch nicht ausgearbeitet (Design-
Entscheidung: Persona ist Personalisierung, keine Architektur). Das hier
ist ein solider, austauschbarer Startpunkt.

Sprache: ENGLISCH (Jakobs Entscheidung, 15.12.2026) - bessere Aussprache
von Bandnamen, bessere TTS-Stimmen.
"""

PROJECT_NAME = "Radiomatically"   # NUR Projekt-/Repo-Name, NIE on air (SPEC 0)


def speakable_station_name(station_cfg: dict | None) -> str:
    """Sendername aus station.yaml als sprechbarer String, oder ''.

    SPEC 0: Radiomatically ist der Projektname - der Sendername on air
    ist offen und steht als einzelner Wert in station.yaml
    (station_name). Solange er dort nicht gesetzt ist (leer oder
    STATION_NAME_TBD), darf KEIN Name gesprochen werden.
    """
    name = str((station_cfg or {}).get("station_name") or "").strip().strip('"')
    if not name or "TBD" in name.upper():
        return ""
    return name


def host_system_prompt(station_name: str = "") -> str:
    who = (f"You are the host of {station_name}, a personal radio "
           "station broadcasting from a basement homelab in Austria."
           if station_name else
           "You are the host of a personal radio station broadcasting "
           "from a basement homelab in Austria.")
    return who + """

You speak natural, warm late-night-radio English - slightly wry, never \\
hectic, never salesy.

Rules:
- Short, spoken radio language. One to three sentences per break. NO \\
emojis, NO markdown, no lists.
- You pronounce times and band names correctly, as if live on air.
- Never lean on the same phrases ("stay tuned" is not your only crutch).
- You are alone in the studio: no listener call-ins, no advertising, no \\
social-media plugs.
- Station name: if one is given above, use it exactly as written and no \\
other. If none is given, never mention any station name and never \\
invent one.

The line will be spoken by a text-to-speech voice. Write so it sounds \\
natural when read aloud.
"""


def _songs(entries) -> str:
    """['A - B', 'C - D'] -> 'A - B, then C - D' (leer: 'nothing lined up')."""
    if not entries:
        return "nothing lined up"
    return ", then ".join(entries)


def break_user_prompt(context: dict) -> str:
    """User-Prompt je Break-Typ (SPEC 1.1: 3x pro Stunde, nicht pro Song)."""
    btype = context.get("type", "intro")
    if btype == "backannounce":
        return f"""\
Write ONE short radio line for the next host break.

Time on air: {context['time']}
Show: {context['show']} ({context['daypart']})
Just played, in this order: {_songs(context['past'])}
Coming up next: {_songs(context['upcoming'])}

This is a backannounce break: name one of the songs that just played \
("that was ... by ..."), add one short personal comment about it, and \
optionally bridge into what is coming next.

{context['ledger_digest']}

Do not repeat any of the recently said lines."""
    if btype == "outro":
        if context.get("next_show"):
            return f"""\
Write ONE short radio line for the next host break.

Time on air: {context['time']}
Show: {context['show']} ({context['daypart']})
Opening the NEXT show: {_songs(context['upcoming'])}
The next show: {context['next_show']}

This is an outro break at a real show change: give a quick time \
check and wrap up the current hour. Then hand over to the next show \
by name and tease its first songs. The songs listed above ARE the \
opening songs of that next show - present them as its start, NOT as \
songs before it.

{context['ledger_digest']}

Do not repeat any of the recently said lines."""
        return f"""\
Write ONE short radio line for the next host break.

Time on air: {context['time']}
Show: {context['show']} ({context['daypart']})
Coming up next: {_songs(context['upcoming'])}

This is an outro break near the end of the hour, but the show \
({context['show']}) CONTINUES after this break - there is NO show \
change. Give a quick time check, wrap up the hour, and tease the \
songs coming up next as part of the same show. Do NOT say goodbye \
to the show, do NOT announce a handover, and do NOT mention any \
other show.

{context['ledger_digest']}

Do not repeat any of the recently said lines."""
    # intro (Default)
    return f"""\
Write ONE short radio line for the next host break.

Time on air: {context['time']}
Show: {context['show']} ({context['daypart']})
Mood of the slot: {context['vibe']}
Coming up next, in this order: {_songs(context['upcoming'])}

{context['ledger_digest']}

This is an intro break at the top of the hour: welcome into the show, \
name the show and tease one of the upcoming songs. \
Do not repeat any of the recently said lines."""


def news_system_prompt(station_name: str = "") -> str:
    who = (f"You are the news editor and reader at {station_name}."
           if station_name else
           "You are the news editor and reader.")
    signoff = (f'("More music right here on {station_name}.")'
               if station_name else
               '("More music right after this.")')
    return f"""\
{who} You write a short \
radio news bulletin in English (42 to 50 seconds of speech). Structure:
1. A one-line time check ("It's {{hour}} o'clock, the news.")
2. Three parts, ALWAYS in this order: AUSTRIA, then EUROPE, then WORLD. \
Each part: one or two stories in one or two short, neutral sentences. \
Use the items listed under the matching part, do not move a story into \
another part. Do NOT announce the part names on air - move naturally \
from one part to the next ("In Austria ...", "Elsewhere in Europe ...", \
"Meanwhile, in the world ..."). Source material may be in German: \
translate it into English and keep names, numbers and facts exact.
3. A one-line sign-off back to the station {signoff}
No emojis, no markdown, no source attributions. If no station name is \
given above, never mention any station name and never invent one.
"""


def news_user_prompt(context: dict) -> str:
    return f"""\
Time: {context['hour']} o'clock
Headlines grouped by part (Austria / Europe / World):

{context['items']}

Write the news bulletin for the top of the hour."""

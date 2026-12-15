"""Sendeformat: Dayparts (wie es echte Sender machen, siehe docs/DESIGN.md).

Eine Stunde wird als "Format Clock" geplant: Slots nennen Kategorien,
nicht konkrete Songs. Kategorien:
  power     Ultra-Rotation, die grossen Songs
  recurrent Vertrautes aus den 80ern/90ern
  gold      Klassiker / Deep Cuts der 70er
  specialty Themenstunde / Spezial
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Daypart:
    start_hour: int          # Start-Stunde (0-23)
    key: str
    show: str                # Sendungsname
    vibe: str                # fuer den Host-Prompt: Stimmung des Fensters
    categories: dict         # Kategorie -> Gewicht bei der Song-Auswahl


DAYPARTS = [
    Daypart(5,  "morning",  "Frueher Morgen",
            "Energie fuer den Start, aber nicht ueberdreht",
            {"power": 5, "recurrent": 3, "gold": 2}),
    Daypart(9,  "midday",   "Vormittag",
            "smooth, entspannt, Kaffeehaus",
            {"gold": 4, "recurrent": 2, "specialty": 1}),
    Daypart(13, "drive",    "Afternoon Drive",
            "Rock-Schiene, treibt nach Hause",
            {"power": 4, "recurrent": 3, "gold": 2}),
    Daypart(17, "prime",    "Album Hour",
            "progressive, lange Tracks, Album-Seite",
            {"specialty": 4, "gold": 2, "power": 1}),
    Daypart(20, "evening",  "Specialty",
            "rotierende Themenstunde (Indie, Neo-Psychedelia, 80er, City Pop)",
            {"specialty": 5, "recurrent": 2}),
    Daypart(23, "latenight", "Late Night",
            "ruhig, deep cuts, wenig Ansagen",
            {"specialty": 3, "gold": 3}),
]


def daypart_for_hour(hour: int) -> Daypart:
    """Liefert das Daypart fuer eine Stunde (gueltig ab start_hour)."""
    if hour < DAYPARTS[0].start_hour:
        # 0-4 Uhr gehoert noch zum Late Night des Vortags-Fensters
        return DAYPARTS[-1]
    current = DAYPARTS[0]
    for dp in DAYPARTS:
        if hour >= dp.start_hour:
            current = dp
    return current


# Host-Breaks: Minuten, an denen der Director einen Voice-Clip einschiebt.
# Late Night: weniger Host-Gerede (probiert sich aus).
BREAK_MINUTES = {
    "morning":  (9, 24, 39, 54),
    "midday":   (12, 29, 46),
    "drive":    (9, 24, 39, 54),
    "prime":    (5, 25, 45),
    "evening":  (7, 27, 47),
    "latenight": (20, 50),
}

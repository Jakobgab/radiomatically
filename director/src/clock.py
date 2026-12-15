"""Sendeformat: Dayparts (wie es echte Sender machen, siehe docs/DESIGN.md).

Eine Stunde wird als "Format Clock" geplant: Slots nennen Kategorien,
nicht konkrete Songs. Kategorien:
  power     Ultra-Rotation, die grossen Songs
  recurrent Vertrautes aus den 80ern/90ern
  gold      Klassiker / Deep Cuts der 70er
  specialty Themenstunde / Spezial

On-air-Sprache ist Englisch (Design-Entscheidung 15.12.2026).
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Daypart:
    start_hour: int          # Start-Stunde (0-23)
    key: str
    show: str                # Sendungsname (on air)
    vibe: str                # fuer den Host-Prompt: Stimmung des Fensters
    categories: dict         # Kategorie -> Gewicht bei der Song-Auswahl


DAYPARTS = [
    Daypart(5,  "morning",  "The Early Shift",
            "energy for the morning, not overcaffeinated",
            {"power": 5, "recurrent": 3, "gold": 2}),
    Daypart(9,  "midday",   "Midday Smooth",
            "smooth, unhurried, coffee-house",
            {"gold": 4, "recurrent": 2, "specialty": 1}),
    Daypart(13, "drive",    "The Afternoon Drive",
            "rock lane, driving you home",
            {"power": 4, "recurrent": 3, "gold": 2}),
    Daypart(17, "prime",    "The Album Hour",
            "progressive, long tracks, album sides",
            {"specialty": 4, "gold": 2, "power": 1}),
    Daypart(20, "evening",  "The Specialty Show",
            "rotating themed hours: indie, neo-psychedelia, 80s, city pop",
            {"specialty": 5, "recurrent": 2}),
    Daypart(23, "latenight", "Late Night",
            "quiet, deep cuts, sparse talking",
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

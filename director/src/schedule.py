"""Tagesplan: Mood-Grid + Format-Pool + Zufallsalgorithmus (SPEC 1.2, Ebene 3).

Deterministisch und reproduzierbar: Seed = seed_prefix + Datum. Der Plan
eines Tages laesst sich also im Nachhinein exakt erklaeren und neu erzeugen.

Harte Regeln:
  - nie dasselbe Format wie gestern im selben Fenster
  - jedes Format mindestens 1x pro Woche (Booster + Sonntag-Rettung)
  - Wochenend-Anker bleiben fix (Samstag-Marathon, Sonntag-Countdown)

Ausgabe: state/plans/YYYY-MM-DD.json (Schema v2), siehe plan_schema().
"""

import json
import os
import random
from datetime import date, timedelta

PLAN_VERSION = 2


# ---------------------------------------------------------------- Planoese I/O

def plans_dir(state_dir: str) -> str:
    return os.path.join(state_dir, "plans")


def plan_path(state_dir: str, day: date) -> str:
    return os.path.join(plans_dir(state_dir), f"{day.isoformat()}.json")


def load_plan(state_dir: str, day: date) -> dict | None:
    p = plan_path(state_dir, day)
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def _write_plan(plan: dict, state_dir: str) -> str:
    d = plans_dir(state_dir)
    os.makedirs(d, exist_ok=True)
    p = plan_path(state_dir, date.fromisoformat(plan["date"]))
    with open(p, "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=1)
    return p


# ---------------------------------------------------------------- Hilfen

def _window_format(plan: dict | None, window_key: str) -> str | None:
    """Welches Format lief in diesem Fenster? (Plan v2 oder v1-Fallback)."""
    if not plan:
        return None
    for win in plan.get("windows", []):
        if win.get("key") == window_key:
            return win.get("format")
    # Alte Stunden-Plaene (Schema v1) haben kein Fenster-Konzept
    return None


def _week_counts(window_key: str, pool: list, history: list, day: date) -> dict:
    """Wie oft lief jedes Format in den letzten 7 Tagen (vor `day`)."""
    counts = {f: 0 for f in pool}
    for plan in history:
        if plan.get("version") != PLAN_VERSION:
            continue
        pdate = date.fromisoformat(plan["date"])
        if not (day - timedelta(days=7) <= pdate < day):
            continue
        for win in plan.get("windows", []):
            if win.get("key") == window_key and win.get("format") in counts:
                counts[win["format"]] += 1
    return counts


def _anchored_format(day: date, window_key: str, anchors: dict) -> str | None:
    """Wochenend-Anker: feste Formate, kein Zufall (SPEC 1.2)."""
    weekday = {5: "saturday", 6: "sunday"}.get(day.weekday())
    if not weekday:
        return None
    return (anchors or {}).get(weekday, {}).get(window_key)


# ---------------------------------------------------------------- Algorithmus

def choose_format(day: date, window: dict, cfg: dict, history: list,
                  yesterday: dict | None, rng: random.Random) -> tuple:
    """Waehlt das Format fuer ein Fenster. Rueckgabe: (format_key, anchored)."""
    key = window["key"]
    anchored = _anchored_format(day, key, cfg.get("anchors", {}))
    if anchored:
        return anchored, True

    pool = list(window["formats"])
    counts = _week_counts(key, pool, history, day)

    # Regel: nie dasselbe wie gestern im selben Fenster
    y_fmt = _window_format(yesterday, key)
    pool2 = [f for f in pool if f != y_fmt] or pool

    # Sonntag-Rettung: noch nie gespielte Formate gewinnen (Wochen-Quota)
    unplayed = [f for f in pool2 if counts.get(f, 0) == 0]
    if day.weekday() == 6 and unplayed:
        pool3 = unplayed
        weights = [1.0] * len(pool3)
    else:
        pool3 = pool2
        weights = []
        for f in pool3:
            w = 1.0
            if counts.get(f, 0) == 0:
                w *= 2.0   # Booster: Wochen-Quote noch offen
            weights.append(w)

    fmt = rng.choices(pool3, weights=weights, k=1)[0]
    return fmt, False


def plan_day(day: date, formats_cfg: dict, state_dir: str) -> dict:
    """Erzeugt (und speichert) den Tagesplan fuer `day`."""
    grid = sorted(formats_cfg["mood_grid"], key=lambda w: w["start_hour"])
    fmts = formats_cfg["formats"]
    rules = formats_cfg.get("planner", {})
    rng = random.Random(f"{rules.get('seed_prefix', 'radiomatically')}-{day.isoformat()}")

    history = []
    for back in range(1, 8):
        p = load_plan(state_dir, day - timedelta(days=back))
        if p:
            history.append(p)
    yesterday = load_plan(state_dir, day - timedelta(days=1))

    windows_out = []
    for win in grid:
        fmt_key, anchored = choose_format(day, win, formats_cfg, history,
                                          yesterday, rng)
        fmt = fmts.get(fmt_key, {})
        windows_out.append({
            "key": win["key"],
            "start_hour": win["start_hour"],
            "end_hour": win.get("end_hour", win["start_hour"]),
            "mood": win.get("mood", ""),
            "energy": win.get("energy", "medium"),
            "density": win.get("density", "medium"),
            "format": fmt_key,
            "format_name": fmt.get("name", fmt_key),
            "anchored": anchored,
        })

    plan = {"version": PLAN_VERSION, "date": day.isoformat(), "windows": windows_out}
    _write_plan(plan, state_dir)
    return plan


# ---------------------------------------------------------------- Ausgabe

def plan_schema() -> dict:
    """Beschreibung des Plan-JSON (fuer Doku/Validierung)."""
    return {
        "version": PLAN_VERSION,
        "date": "YYYY-MM-DD",
        "windows": [{
            "key": "mood-grid key, z. B. 'morning'",
            "start_hour": 6,
            "end_hour": 9,
            "mood": "...", "energy": "high|medium|low|minimal|epic",
            "density": "high|medium|low|minimal",
            "format": "format key", "format_name": "on-air Name",
            "anchored": False,
        }],
    }


def render_plan(plan: dict) -> str:
    """Menschenlesbare Ausgabe eines Plans (directorctl show/plan)."""
    lines = [f"Tagesplan {plan['date']} (Schema v{plan['version']}):"]
    for win in plan["windows"]:
        span = f"{win['start_hour']:02d}-{win['end_hour']:02d}"
        anchor = " [Anker]" if win.get("anchored") else ""
        lines.append(
            f"  {span}  {win['format_name']:<26} mood: {win['mood']}"
            f" | density: {win['density']}{anchor}"
        )
    return "\n".join(lines)

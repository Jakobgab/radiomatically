"""YAML-Konfiguration (SPEC 4.7).

Laedt die Config-Dateien aus config/. Bevorzugt PyYAML; als Fallback
(kein pip auf dem Host) enthaelt dieses Modul einen kleinen Parser fuer
den YAML-Subset, den unsere Configs verwenden:
  - Maps (verschachtelt), Listen, Listen von Maps
  - Skalare: str, int, float, bool, null, Inline-Listen [a, b, c]
  - Kommentare (#) und Quoted Strings
"""

import os

try:
    import yaml  # noqa: F401
    HAVE_PYYAML = True
except Exception:  # pragma: no cover - Umgebung ohne pyyaml
    HAVE_PYYAML = False


# ---------------------------------------------------------------- Mini-YAML

def _split_commas(s: str) -> list:
    out, cur, quote = [], "", None
    for ch in s:
        if quote:
            cur += ch
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            cur += ch
        elif ch == ",":
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out


def _scalar(s: str):
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        return s[1:-1]
    low = s.lower()
    if low in ("true", "yes"):
        return True
    if low in ("false", "no"):
        return False
    if low in ("null", "~", ""):
        return None
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        return [_scalar(p) for p in _split_commas(inner)] if inner else []
    try:
        return int(s)
    except ValueError:
        pass
    try:
        return float(s)
    except ValueError:
        pass
    return s


def _looks_like_key(text: str) -> bool:
    """True, wenn 'key: value' bzw. 'key:' (ausserhalb von Quotes)."""
    quote = None
    for i, ch in enumerate(text):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == ":" and (i + 1 == len(text) or text[i + 1] in " \t"):
            return True
    return False


def _split_key(text: str):
    k, _, v = text.partition(":")
    return k.strip(), v.strip()


def _strip_comment(line: str) -> str:
    quote = None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i]
    return line


def _parse_block(lines: list, pos: int, indent: int):
    """Parst den Block ab Zeile pos mit Einzug `indent`.

    lines: Liste von (einzug, text). Rueckgabe: (objekt, naechste_pos).
    """
    is_list = lines[pos][1].startswith("-")
    obj = [] if is_list else {}
    while pos < len(lines) and lines[pos][0] == indent:
        ind, text = lines[pos]
        if is_list and not text.startswith("-"):
            raise ValueError(f"Zeile {pos + 1}: Listenitem erwartet: {text!r}")
        if not is_list and not _looks_like_key(text):
            raise ValueError(f"Zeile {pos + 1}: 'key: value' erwartet: {text!r}")

        if is_list:
            body = text[1:].strip()
            pos += 1
            if body and _looks_like_key(body):
                item = {}
                k, v = _split_key(body)
                if v:
                    item[k] = _scalar(v)
                else:
                    item[k], pos = _parse_child(lines, pos, ind)
                while pos < len(lines) and lines[pos][0] > ind:
                    k2, v2 = _split_key(lines[pos][1])
                    if v2:
                        item[k2] = _scalar(v2)
                        pos += 1
                    else:
                        item[k2], pos = _parse_child(lines, pos + 1, lines[pos][0])
                obj.append(item)
            else:
                obj.append(_scalar(body))
        else:
            k, v = _split_key(text)
            pos += 1
            if v and v[0] in ">|":
                # Gefaltete (>) / literale (|) Skalare, optional mit
                # Chomp-Indikator (>- |- >+ |+): Der Wert sind alle
                # folgenden Zeilen mit groesserem Einzug (gefoldet:
                # Leerzeilen als Umbruch, sonst mit Leerzeichen
                # verbunden). Fund M0.5.10: Ohne das fielen
                # personality: >-Bloecke (station.yaml) im Sandbox-Parse
                # weg und rissen ALLE folgenden Keys mit ab - Produktion
                # hat PyYAML und war nie betroffen, aber Tests laufen
                # gegen den Mini-Parser.
                parts = []
                while pos < len(lines) and lines[pos][0] > indent:
                    parts.append(lines[pos][1])
                    pos += 1
                joiner = "\n" if v[0] == "|" else " "
                obj[k] = joiner.join(parts).strip()
            elif v:
                obj[k] = _scalar(v)
            else:
                obj[k], pos = _parse_child(lines, pos, ind)
    return obj, pos


def _parse_child(lines: list, pos: int, parent_indent: int):
    """Parst den Kind-Block nach 'key:' (naechste Zeile mit groesserem Einzug)."""
    if pos >= len(lines) or lines[pos][0] <= parent_indent:
        raise ValueError(f"Leerer Block ab Zeile {pos + 1}: Wert erwartet")
    return _parse_block(lines, pos, lines[pos][0])


def mini_load(text: str):
    lines = []
    for raw in text.splitlines():
        if not raw.strip():
            continue
        body = _strip_comment(raw).rstrip()
        if not body.strip():
            continue
        indent = len(body) - len(body.lstrip(" "))
        lines.append((indent, body.strip()))
    if not lines:
        return {}
    obj, _ = _parse_block(lines, 0, lines[0][0])
    return obj


# ---------------------------------------------------------------- Laden

def load_yaml(path: str):
    with open(path, encoding="utf-8") as f:
        text = f.read()
    if HAVE_PYYAML:
        import yaml
        return yaml.safe_load(text)
    return mini_load(text)


def load_configs(config_dir: str) -> dict:
    """Laedt station.yaml + formats.yaml zu einem Dict {station, formats}."""
    out = {}
    for name in ("station.yaml", "formats.yaml"):
        p = os.path.join(config_dir, name)
        if not os.path.exists(p):
            raise FileNotFoundError(f"Config fehlt: {p}")
        out[name.split(".")[0]] = load_yaml(p)
    return out
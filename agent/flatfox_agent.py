#!/usr/bin/env python3
"""Täglicher Flatfox-Wohnungsagent (nur Python-Standardbibliothek, kein LLM, kein Browser).

Modi:
  python agent/flatfox_agent.py run                 # täglicher Lauf (mit 07:00-Zeitprüfung)
  python agent/flatfox_agent.py run --force         # Lauf ohne Zeitprüfung
  python agent/flatfox_agent.py run --dry-run       # nichts senden, nichts speichern, E-Mail ausgeben
  python agent/flatfox_agent.py hide <id>           # Angebot dauerhaft ausblenden (ID = Zahl im Flatfox-Link)
  python agent/flatfox_agent.py unhide <id>         # Angebot wieder einblenden
"""
import json, math, os, re, smtplib, sys, time, urllib.parse, urllib.request
from datetime import date, datetime, timedelta
from email.mime.text import MIMEText
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = json.load(open(os.path.join(ROOT, "agent", "config.json"), encoding="utf-8"))
HIST_PATH = os.path.join(ROOT, "data", "history.json")
TZ = ZoneInfo("Europe/Zurich")
UA = {"User-Agent": "flatfox-wohnungsagent/1.0 (privater Suchagent, 1 Lauf/Tag)", "Accept": "application/json"}
FLATFOX = "https://flatfox.ch"
TRANSPORT = "https://transport.opendata.ch/v1"


class SearchFailed(Exception):
    pass


# ---------------------------------------------------------------- HTTP
def get_json(url, retries=2):
    last = None
    for i in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:  # noqa
            last = e
            time.sleep(2 * (i + 1))
    raise last


# ---------------------------------------------------------------- Flatfox
def fetch_pins(bbox, depth=0):
    """Alle Inserat-IDs im Rechteck; teilt das Rechteck, wenn Flatfox die Obergrenze erreicht."""
    s = CFG["search"]
    params = {
        "east": bbox["east"], "west": bbox["west"], "north": bbox["north"], "south": bbox["south"],
        "max_count": s["max_pins_per_request"], "offer_type": "RENT", "object_category": "APARTMENT",
        "max_price": s["max_rent_chf"], "min_rooms": s["min_rooms"], "is_furnished": "true",
    }
    data = get_json(f"{FLATFOX}/api/v1/pin/?" + urllib.parse.urlencode(params))
    pins = data.get("results", data) if isinstance(data, dict) else data
    if not isinstance(pins, list):
        raise SearchFailed("Unerwartete Antwort der Flatfox-Suche")
    if len(pins) >= s["max_pins_per_request"] and depth < 3:
        mid_lat = (bbox["north"] + bbox["south"]) / 2
        mid_lon = (bbox["east"] + bbox["west"]) / 2
        out = {}
        for n, so, e, w in [(bbox["north"], mid_lat, mid_lon, bbox["west"]), (bbox["north"], mid_lat, bbox["east"], mid_lon),
                            (mid_lat, bbox["south"], mid_lon, bbox["west"]), (mid_lat, bbox["south"], bbox["east"], mid_lon)]:
            for p in fetch_pins({"north": n, "south": so, "east": e, "west": w}, depth + 1):
                out[p["pk"]] = p
        return list(out.values())
    return pins


def fetch_details(pks):
    out = {}
    pks = list(pks)
    for i in range(0, len(pks), 50):
        chunk = pks[i:i + 50]
        q = "&".join(f"pk={pk}" for pk in chunk) + "&expand=documents&limit=50"
        data = get_json(f"{FLATFOX}/api/v1/public-listing/?{q}")
        for item in (data.get("results", []) if isinstance(data, dict) else data):
            out[str(item["pk"])] = item
    return out


# ---------------------------------------------------------------- Bewertung
DATE_RE = re.compile(r"\b(\d{1,2})\.\s?(\d{1,2})\.\s?(20\d{2})\b")
MONTHS = {"januar": 1, "january": 1, "janvier": 1, "jan": 1, "februar": 2, "february": 2, "février": 2, "feb": 2,
          "märz": 3, "maerz": 3, "march": 3, "mars": 3, "mär": 3, "mar": 3, "april": 4, "avril": 4, "apr": 4,
          "mai": 5, "may": 5, "juni": 6, "june": 6, "juin": 6, "jun": 6, "juli": 7, "july": 7, "juillet": 7, "jul": 7,
          "august": 8, "août": 8, "aug": 8, "september": 9, "septembre": 9, "sept": 9, "sep": 9,
          "oktober": 10, "october": 10, "octobre": 10, "okt": 10, "oct": 10, "november": 11, "novembre": 11, "nov": 11,
          "dezember": 12, "december": 12, "décembre": 12, "dez": 12, "dec": 12}
_MON = "(" + "|".join(sorted(MONTHS, key=len, reverse=True)) + r")\.?"
# 10. Januar 2027 / 10 January 2027 / 10th January 2027
MONTH_RE = re.compile(r"\b(\d{1,2})(?:\.|st|nd|rd|th)?\s*" + _MON + r",?\s*(20\d{2})\b", re.I)
# January 10, 2027
MONTH_US_RE = re.compile(r"\b" + _MON + r"\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(20\d{2})\b", re.I)
# Bereiche, bei denen das Jahr nur am Ende steht: «10 January to 17 February 2027», «10.01. – 17.02.2027», «1. Mai bis 30. Sept. 2027»
RANGE_RE = re.compile(r"\b(\d{1,2})(?:\.|st|nd|rd|th)?\s*(?:" + _MON + r"|(\d{1,2})\.)\s*(?:–|-|—|to|till|until|bis|au|jusqu'au)\s*"
                      r"(\d{1,2})(?:\.|st|nd|rd|th)?\s*(?:" + _MON + r"|(\d{1,2})\.)\s*(20\d{2})\b", re.I)
WM_POS = re.compile(
    r"(eigene[rn]?\s+(waschmaschine|waschturm|waschm)|waschturm|waschmaschine\s*(/|und|&|\+)?\s*(tumbler|trockner)?\s*(in|im)\s+(der\s+)?(wohnung|bad|badezimmer|küche|reduit|reduit)"
    r"|(in|im)\s+(der\s+)?(wohnung|bad|badezimmer|küche|reduit)\s+(eine?\s+)?(eigene\s+)?waschmaschine|\bwasher\b(?!\s*-?\s*dryer\s+in\s+the\s+basement)|washing machine in (the )?(unit|apartment|flat)"
    r"|own washing machine|private washing machine|lave-linge (privatif|dans l)|waschmaschine/tumbler|waschmaschine und tumbler|wm/tumbler|wm/tr)", re.I)
WM_SHARED = re.compile(r"(gemeinsame|geteilte|allgemeine)\s+waschküche|waschküche\s+(im|in)\s+(keller|untergeschoss|haus)|shared laundry|laundry room|buanderie|waschküche", re.I)
FURN_POS = re.compile(r"(?<!un)möbliert|(?<!un)furnished|meublé|vollmöbliert", re.I)
FURN_NEG = re.compile(r"unmöbliert|unfurnished|non meublé|nicht möbliert", re.I)
SUBLET = re.compile(r"untermiet|zwischenmiet|sublet|sub-let|sous-loc", re.I)
WG = re.compile(r"wg-zimmer|zimmer in (einer|unserer)?\s*wg|mitbewohner|flatmate|shared flat|wohngemeinschaft", re.I)


def text_of(l):
    parts = [l.get("description_title"), l.get("description"), l.get("public_title"), l.get("pitch_title"), l.get("short_title")]
    attrs = l.get("attributes") or []
    parts += [a.get("name", "") if isinstance(a, dict) else str(a) for a in attrs]
    return "\n".join(p for p in parts if p)


def _mk(y, m, d):
    try:
        return date(int(y), int(m), int(d))
    except (ValueError, TypeError):
        return None


def parse_dates(text):
    """Liste von (Datum, Originaltext) in Textreihenfolge. Bei Bereichen trägt das Startdatum den ganzen
    Bereichstext wörtlich, das Enddatum einen leeren Text."""
    found, spans = [], []
    for m in RANGE_RE.finditer(text):
        y = int(m.group(7))
        m1 = MONTHS.get((m.group(2) or "").lower().rstrip(".")) or (int(m.group(3)) if m.group(3) else None)
        m2 = MONTHS.get((m.group(5) or "").lower().rstrip(".")) or (int(m.group(6)) if m.group(6) else None)
        end = _mk(y, m2, m.group(4))
        start = _mk(y - 1 if (m1 and m2 and m1 > m2) else y, m1, m.group(1))
        if start and end:
            found += [(m.start(), start, m.group(0).strip()), (m.end(), end, "")]
            spans.append((m.start(), m.end()))
    inside = lambda pos: any(a <= pos < b for a, b in spans)
    for m in DATE_RE.finditer(text):
        d = _mk(m.group(3), m.group(2), m.group(1))
        if d and not inside(m.start()): found.append((m.start(), d, m.group(0)))
    for m in MONTH_RE.finditer(text):
        d = _mk(m.group(3), MONTHS[m.group(2).lower().rstrip(".")], m.group(1))
        if d and not inside(m.start()): found.append((m.start(), d, m.group(0)))
    for m in MONTH_US_RE.finditer(text):
        d = _mk(m.group(3), MONTHS[m.group(1).lower().rstrip(".")], m.group(2))
        if d and not inside(m.start()): found.append((m.start(), d, m.group(0)))
    found.sort(key=lambda x: x[0])
    return [(d, src) for _, d, src in found if date(2026, 6, 1) <= d <= date(2028, 12, 31)]


def dates_label(dates):
    first, last = dates[0], dates[-1]
    if not last[1]:          # Bereich: Originaltext steht beim Start
        return first[1] if len(dates) == 2 else f"{first[1]} … {dates[-2][1]}".strip(" …")
    return f"{first[1]} – {last[1]}"


def rent_of(l):
    gross, net = l.get("rent_gross"), l.get("rent_net")
    if gross:
        return int(gross), "brutto"
    if net:
        return int(net), "netto"
    if l.get("price_display"):
        return int(l["price_display"]), "unklar"
    return None, "nicht angegeben"


UNLIMITED = re.compile(r"unbefristet|unlimited|indefinite|permanent(?!\s*resident)|durée indéterminée|langfristig zu vermieten|long[- ]term", re.I)
TEMPORARY = re.compile(r"befristet|zeitlich beschränkt|zeitlich begrenzt|temporär|temporary|limited (time|period|amounts? of time)|fixed[- ]term"
                       r"|while (i'?m|i am|we'?re|we are) (abroad|away)|während (ich|wir) im ausland|untermiet|zwischenmiet|sublet|sous-loc|durée déterminée", re.I)


def period_of(l, text):
    """Liefert (Anzeige wörtlich, Stufe, Abweichungstext). Stufe: voll|leicht|unklar|aus.
    Unbefristete Angebote werden ausgeschlossen (Auftrag 21.12.2026)."""
    p = CFG["period"]
    want_s, want_e = date.fromisoformat(p["start"]), date.fromisoformat(p["end"])
    full, slight = timedelta(days=p["full_tolerance_days"]), timedelta(days=p["slight_tolerance_days"])
    dates = parse_dates(text)
    mdt, md = l.get("moving_date_type"), l.get("moving_date")
    md_date = date.fromisoformat(md[:10]) if md else None
    md_label = ("ab " + md_date.strftime("%d.%m.%Y")) if md_date else {"imm": "ab sofort", "agr": "nach Vereinbarung"}.get(mdt, "nicht angegeben")

    temporary = bool(l.get("is_temporary")) or bool(TEMPORARY.search(text))
    if UNLIMITED.search(text) and not l.get("is_temporary"):
        return "unbefristet", "aus", ""
    if not temporary:
        return md_label + " (unbefristet)", "aus", ""
    if len(dates) >= 2:
        start, end = dates[0][0], dates[-1][0]
        shown = dates_label(dates)
        if end <= start:
            return shown, "unklar", ""
        if end < want_s or start > want_e:
            return shown, "aus", ""
        late = start - want_s if start > want_s else timedelta(0)
        early_end = want_e - end if end < want_e else timedelta(0)
        if late <= full and early_end <= full:
            return shown, "voll", ""
        if late <= slight and early_end <= slight:
            dev = (["Beginn später"] if late > full else []) + (["Ende früher"] if early_end > full else [])
            return shown, "leicht", ", ".join(dev)
        return shown, "aus", ""
    if md_date:
        if md_date > want_s + slight or md_date < want_s - timedelta(days=120):
            return md_label + " (befristet, Ende nicht angegeben)", "aus", ""
        return md_label + " (befristet, Ende nicht angegeben)", "unklar", ""
    if len(dates) == 1:
        return f"{md_label}; Text: {dates[0][1]}", "unklar", ""
    return md_label + " (befristet, Daten nicht angegeben)", "unklar", ""


def haversine_km(a_lat, a_lon, b_lat, b_lon):
    r = 6371.0
    p1, p2 = math.radians(a_lat), math.radians(b_lat)
    dp, dl = p2 - p1, math.radians(b_lon - a_lon)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def next_weekday():
    d = datetime.now(TZ).date() + timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def travel_minutes(l, cache):
    """ÖV-Reisezeit inkl. Fussweg zur Haltestelle; Ergebnis pro Adresse im Verlauf gespeichert."""
    t = CFG["travel"]
    lat, lon = l.get("latitude"), l.get("longitude")
    street = (l.get("street") or "").strip()
    key = f"{street}|{l.get('zipcode')}" if street else f"{round(lat or 0, 4)},{round(lon or 0, 4)}"
    if key in cache:
        return cache[key]
    if lat is None or lon is None:
        res = {"minutes": None, "estimated": True, "note": "keine Koordinaten"}
        cache[key] = res
        return res
    crow = haversine_km(lat, lon, t["hb_lat"], t["hb_lon"])
    walk_hb = crow * 1000 * t["walk_detour_factor"] / t["walk_m_per_min"]
    estimated = not street  # ohne Strasse nur Quartier/ungefähre Lage bekannt
    if crow > t["max_crow_km"]:
        res = {"minutes": round(walk_hb / 3), "estimated": True, "note": "weit entfernt"}  # sicher > 10 Min.
        res["minutes"] = max(res["minutes"], 99)
        cache[key] = res
        return res
    best = walk_hb
    try:
        stations = get_json(f"{TRANSPORT}/locations?" + urllib.parse.urlencode({"x": lat, "y": lon, "type": "station"}))
        cands = [s for s in stations.get("stations", []) if s.get("id")][:3]
        d = next_weekday().isoformat()
        for s in cands:
            dist = s.get("distance")
            if dist is None and s.get("coordinate", {}).get("x"):
                dist = haversine_km(lat, lon, s["coordinate"]["x"], s["coordinate"]["y"]) * 1000
            walk = (dist or 0) * t["walk_detour_factor"] / t["walk_m_per_min"]
            if walk >= best:
                continue
            if str(s["id"]) == t["hb_station_id"]:
                best = min(best, walk)
                continue
            conns = get_json(f"{TRANSPORT}/connections?" + urllib.parse.urlencode(
                {"from": s["id"], "to": t["hb_station_id"], "date": d, "time": t["reference_time"], "limit": 4}))
            durs = []
            for c in conns.get("connections", []):
                m = re.match(r"(\d+)d(\d+):(\d+):(\d+)", c.get("duration") or "")
                if m:
                    durs.append(int(m.group(1)) * 1440 + int(m.group(2)) * 60 + int(m.group(3)))
            if durs:
                best = min(best, walk + min(durs))
            time.sleep(0.5)
    except Exception as e:  # Fahrplan nicht erreichbar -> geschätzt
        res = {"minutes": None, "estimated": True, "note": f"Fahrplan nicht abrufbar"}
        return res  # nicht cachen, nächster Lauf versucht erneut
    res = {"minutes": int(math.ceil(best)), "estimated": estimated, "note": ""}
    cache[key] = res
    return res


def evaluate(l, cache):
    """Gibt dict mit Kategorie passend|separat|aus und Anzeigefeldern zurück."""
    s = CFG["search"]
    text = text_of(l)
    missing, reasons = [], []
    # Wohnform
    if (l.get("object_category") or "").upper() == "SHARED_FLAT" or WG.search(text):
        reasons.append("WG")
    # Ort
    try:
        z = int(str(l.get("zipcode") or 0)[:4])
    except ValueError:
        z = 0
    if not (s["zip_min"] <= z <= s["zip_max"]) or "zürich" not in (l.get("city") or "zürich").lower():
        reasons.append("nicht Stadt Zürich")
    # Miete
    rent, rent_kind = rent_of(l)
    if rent is None:
        missing.append("Mietpreis")
    elif rent > s["max_rent_chf"]:
        reasons.append("zu teuer")
    elif rent_kind == "netto":
        missing.append("Bruttomiete (nur netto angegeben)")
    # Zimmer
    try:
        rooms = float(l.get("number_of_rooms") or 0)
    except ValueError:
        rooms = 0
    if rooms and rooms < s["min_rooms"]:
        reasons.append("zu wenig Zimmer")
    elif not rooms:
        missing.append("Zimmerzahl")
    # Möblierung
    obj_type = (l.get("object_type") or "").upper()
    if FURN_NEG.search(text) and not l.get("is_furnished"):
        reasons.append("unmöbliert")
    elif not (l.get("is_furnished") or "FURNISHED" in obj_type or FURN_POS.search(text)):
        reasons.append("nicht als möbliert ausgewiesen")
    # Waschmaschine
    attr_names = " ".join((a.get("name", "") if isinstance(a, dict) else str(a)) for a in (l.get("attributes") or [])).lower()
    wm_attr = any(k in attr_names for k in ("washing", "waschmaschine"))
    if wm_attr or WM_POS.search(text):
        pass
    elif WM_SHARED.search(text):
        reasons.append("nur Waschküche")
    else:
        missing.append("Angabe Waschmaschine")
    # Zeitraum
    period_text, level, deviation = period_of(l, text)
    if level == "aus":
        reasons.append("Zeitraum")
    elif level == "unklar":
        missing.append("Zeitraum")
    if reasons:
        return {"category": "aus", "reasons": reasons}
    # Lage (erst jetzt, damit Fahrplanabfragen nur für relevante Inserate anfallen)
    tr = travel_minutes(l, cache)
    if tr["minutes"] is None:
        missing.append("ÖV-Reisezeit")
    elif tr["minutes"] > CFG["travel"]["max_minutes"]:
        return {"category": "aus", "reasons": ["zu weit vom HB"]}
    elif tr["estimated"]:
        missing.append("genaue Adresse (Reisezeit geschätzt)")
    sublet = bool(SUBLET.search(text))
    return {
        "category": "separat" if missing else "passend",
        "missing": missing,
        "rent": rent, "rent_kind": rent_kind, "rooms": rooms,
        "type": "Untermiete" if sublet else "Wohnung",
        "period": period_text + (f" (Abweichung: {deviation})" if deviation else ""),
        "period_level": level,
        "minutes": tr["minutes"], "minutes_estimated": tr["estimated"],
    }


def fingerprint(l):
    rent, kind = rent_of(l)
    return f"{rent}|{kind}|{l.get('moving_date_type')}|{l.get('moving_date')}|{l.get('is_temporary')}"


def location_label(l):
    street = (l.get("street") or "").strip()
    city = f"{l.get('zipcode') or ''} {l.get('city') or ''}".strip()
    return f"{street}, {city}" if street else (l.get("public_address") or city or "Adresse nicht angegeben")


def listing_url(l):
    u = l.get("url") or ""
    if isinstance(u, dict):
        u = u.get("de") or next(iter(u.values()), "")
    if u.startswith("/"):
        u = FLATFOX + u
    return de_url(u or l.get("short_url") or f"{FLATFOX}/de/wohnung/{l['pk']}/")


def de_url(u):
    """Flatfox-Links immer auf Deutsch: /de/wohnung/… statt /en/flat/…, /fr/…, /it/…"""
    return re.sub(r"^(https?://(?:www\.)?flatfox\.ch)/(?:en|fr|it|de)/(?:flat|wohnung|appartement|appartamento)/", r"\1/de/wohnung/", u or "")


LEVEL_RANK = {"voll": 0, "leicht": 1, "unklar": 2}


def sort_key(r):
    return (0 if r["category"] == "passend" else 1, 0 if r["type"] == "Untermiete" else 1,
            LEVEL_RANK.get(r.get("period_level"), 9), r.get("minutes") if r.get("minutes") is not None else 99,
            r.get("rent") or 99999)


# ---------------------------------------------------------------- Ausgabe
def fmt_chf(v):
    return f"{v:,}".replace(",", "'") if isinstance(v, int) else "?"


def fmt_minutes(r):
    if r.get("minutes") is None:
        return "ÖV-Zeit unbekannt"
    return f"{'ca. ' if r.get('minutes_estimated') else ''}{r['minutes']} Min. ÖV bis HB{' (geschätzt)' if r.get('minutes_estimated') else ''}"


def fmt_rent(r):
    suffix = " netto" if r.get("rent_kind") == "netto" else ""
    return f"CHF {fmt_chf(r.get('rent'))}{suffix}"


def fmt_rooms(r):
    v = r.get("rooms")
    return f"{v:g} Zi." if v else "Zimmer ?"


def build_mail(new_ok, changed, new_check, today):
    lines = [f"Flatfox – neue Angebote, {today.strftime('%d.%m.%Y')}", ""]
    n = 0
    if new_ok:
        lines.append("PASSEND")
        for r in new_ok:
            n += 1
            lines.append(f"{n}. {r['location']} · {fmt_rent(r)} · {fmt_rooms(r)} · {r['type']} · {r['period']} · {fmt_minutes(r)} · {r['url']}")
        lines.append("")
    if changed:
        lines.append("GEÄNDERT")
        for r in changed:
            n += 1
            parts = [r["location"]]
            ch = r["last_change"]
            if "rent" in ch:
                parts.append(f"Miete neu CHF {fmt_chf(ch['rent'][1])} (vorher {fmt_chf(ch['rent'][0])})")
            else:
                parts.append(fmt_rent(r))
            parts.append(fmt_rooms(r))
            parts.append(r["type"])
            if "period" in ch:
                parts.append(f"Verfügbarkeit neu: {ch['period'][1]} (vorher {ch['period'][0]})")
            else:
                parts.append(r["period"])
            parts.append(fmt_minutes(r))
            if r["category"] == "separat":
                parts.append("fehlt: " + ", ".join(r["missing"]))
            parts.append(r["url"])
            lines.append(f"{n}. " + " · ".join(parts).replace(r['url'], de_url(r['url'])))
        lines.append("")
    if new_check:
        lines.append("SEPARAT PRÜFEN")
        for r in new_check:
            n += 1
            lines.append(f"{n}. {r['location']} · {fmt_rent(r)} · {fmt_rooms(r)} · fehlt: {', '.join(r['missing'])} · {r['url']}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def send_mail(subject, body):
    host, user, pw = os.environ.get("SMTP_HOST"), os.environ.get("SMTP_USER"), os.environ.get("SMTP_PASS")
    to = os.environ.get("MAIL_TO", "daniel.grau.ch@gmail.com")
    if not (host and user and pw):
        raise RuntimeError("SMTP-Zugang fehlt (SMTP_HOST/SMTP_USER/SMTP_PASS)")
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"], msg["From"], msg["To"] = subject, os.environ.get("MAIL_FROM", user), to
    port = int(os.environ.get("SMTP_PORT", "465"))
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=30) as s:
            s.login(user, pw); s.sendmail(msg["From"], [a.strip() for a in to.split(",")], msg.as_string())
    else:
        with smtplib.SMTP(host, port, timeout=30) as s:
            s.starttls(); s.login(user, pw); s.sendmail(msg["From"], [a.strip() for a in to.split(",")], msg.as_string())


# ---------------------------------------------------------------- Verlauf
def load_hist():
    h = json.load(open(HIST_PATH, encoding="utf-8"))
    for k in ("listings", "seen", "travel_cache"):
        h.setdefault(k, {})
    return h


def save(hist, today):
    with open(HIST_PATH, "w", encoding="utf-8") as f:
        json.dump(hist, f, ensure_ascii=False, indent=1, sort_keys=True)


def run(force=False, dry=False):
    now = datetime.now(TZ)
    today = now.date()
    hist = load_hist()
    if not force and not dry:
        # GitHub-Cron läuft in UTC: zwei Termine (Sommer/Winter); nur der erste Termin ab 07:00 Ortszeit zählt
        if now.hour < 7 or hist.get("last_run_date") == today.isoformat():
            print(f"Übersprungen ({now:%H:%M}, letzter Lauf {hist.get('last_run_date')})")
            return 0
    try:
        pins = fetch_pins(CFG["search"]["bbox"])
        pks = {str(p["pk"]) for p in pins if isinstance(p, dict) and p.get("pk")}
        details = fetch_details(pks) if pks else {}
    except Exception as e:
        msg = f"Flatfox-Suche vom {today:%d.%m.%Y} fehlgeschlagen: {type(e).__name__}: {e}\nEs konnte nicht gesucht werden – dies ist KEINE Meldung «keine Angebote»."
        print(msg, file=sys.stderr)
        if not dry:
            try:
                send_mail(f"Flatfox-Agent: Fehler {today:%d.%m.%Y}", msg)
            except Exception as me:
                print(f"Fehlermail nicht gesendet: {me}", file=sys.stderr)
        return 1

    new_ok, new_check, changed = [], [], []
    for pk, l in details.items():
        fp = fingerprint(l)
        known = hist["listings"].get(pk)
        if known is None and hist["seen"].get(pk) == fp:
            continue  # früher ausgeschlossen, unverändert
        if known and known.get("fingerprint") == fp and known.get("online", True):
            known["last_seen"] = today.isoformat()
            continue  # bekannt, unverändert
        if known and known.get("hidden"):
            known.update({"fingerprint": fp, "online": True, "last_seen": today.isoformat()})
            continue  # ausgeblendet bleibt ausgeblendet, keine Meldung
        ev = evaluate(l, hist["travel_cache"])
        if ev["category"] == "aus":
            hist["seen"][pk] = fp
            if known:
                known.update({"category": "aus", "fingerprint": fp, "online": True, "excluded_reason": ", ".join(ev["reasons"]),
                              "last_change": None, "last_seen": today.isoformat()})
            continue
        row = {"id": pk, "url": listing_url(l), "location": location_label(l), "fingerprint": fp,
               "online": True, "hidden": False, "last_seen": today.isoformat(), **ev}
        if known is None:
            row.update({"first_found": today.isoformat(), "changed_on": None, "last_change": None})
            hist["listings"][pk] = row
            (new_ok if ev["category"] == "passend" else new_check).append(row)
        else:
            ch = {}
            if known.get("rent") != row["rent"]:
                ch["rent"] = [known.get("rent"), row["rent"]]
            if known.get("period") != row["period"]:
                ch["period"] = [known.get("period"), row["period"]]
            row.update({"first_found": known.get("first_found"), "changed_on": known.get("changed_on"),
                        "last_change": known.get("last_change")})
            if ch:
                row.update({"changed_on": today.isoformat(), "last_change": ch})
            hist["listings"][pk] = row
            if ch:
                changed.append(row)
            elif known.get("category") == "aus":
                (new_ok if ev["category"] == "passend" else new_check).append(row)

    # nicht mehr online (nur sicher, wenn die Suche vollständig war)
    for pk, rec in hist["listings"].items():
        if pk not in details and rec.get("online", True):
            rec["online"] = False
            rec["offline_since"] = today.isoformat()
    for pk in list(hist["seen"]):
        if pk not in details:
            del hist["seen"][pk]

    for lst in (new_ok, changed, new_check):
        lst.sort(key=sort_key)
    hist["last_run_date"] = today.isoformat()
    hist["last_run"] = {"at": now.isoformat(timespec="minutes"), "pins": len(pks), "details": len(details),
                        "new_ok": len(new_ok), "changed": len(changed), "new_check": len(new_check)}
    body = build_mail(new_ok, changed, new_check, today) if (new_ok or changed or new_check) else None
    if dry:
        print(body or "(keine neuen oder geänderten Angebote – keine E-Mail)")
        print(json.dumps(hist["last_run"], ensure_ascii=False))
        return 0
    save(hist, today)  # zuerst speichern, damit ein Mailfehler keine Doppelmeldungen erzeugt
    if body:
        try:
            send_mail(f"{CFG['mail_subject']}, {today:%d.%m.%Y}", body)
        except Exception as e:
            print(f"E-Mail fehlgeschlagen: {e}", file=sys.stderr)
            return 1
    print(json.dumps(hist["last_run"], ensure_ascii=False))
    return 0


def toggle(pk, hide):
    if not re.fullmatch(r"\d{1,12}", str(pk)):
        print("Ungültige ID", file=sys.stderr)
        return 2
    hist = load_hist()
    rec = hist["listings"].get(str(pk))
    if not rec:
        print(f"Angebot {pk} nicht im Verlauf", file=sys.stderr)
        return 1
    rec["hidden"] = hide
    rec["hidden_on"] = date.today().isoformat() if hide else None
    save(hist, date.today())
    return 0


if __name__ == "__main__":
    a = sys.argv[1:]
    if not a or a[0] == "run":
        sys.exit(run(force="--force" in a, dry="--dry-run" in a))
    if a[0] in ("hide", "unhide") and len(a) > 1:
        sys.exit(toggle(a[1], a[0] == "hide"))
    print(__doc__)
    sys.exit(2)

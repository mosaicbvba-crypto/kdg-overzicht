"""Kern: Canvas + TimeEdit ophalen (gedeeld met de Windows-app).

Token en links worden alleen lokaal bewaard in %APPDATA%\\KdGOverzicht\\config.json.
"""
import html as htmllib
import json
import os
import queue
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, timedelta, timezone

APP = "KdGOverzicht"
DATA_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), APP)
CONFIG_FILE = os.path.join(DATA_DIR, "config.json")
STATE_FILE = os.path.join(DATA_DIR, "state.json")
DEFAULT_BASE = "https://canvas.kdg.be"
REFRESH_MS = 15 * 60 * 1000

DAYS = ["maandag", "dinsdag", "woensdag", "donderdag", "vrijdag", "zaterdag", "zondag"]
DAYS_SHORT = ["ma", "di", "wo", "do", "vr", "za", "zo"]
MONTHS = ["jan", "feb", "mrt", "apr", "mei", "jun", "jul", "aug", "sep", "okt", "nov", "dec"]

# kleuren
BG = "#f2f4f8"
CARD = "#ffffff"
LINE = "#e2e6ee"
INK = "#1b2333"
MUTED = "#6a7389"
RED = "#d64545"
ORANGE = "#e08a1e"
BLUE = "#2f6fdb"
GREEN = "#2e9e6b"
PURPLE = "#7a5bd6"
GREY = "#b4bac8"
SIDE = "#14213d"
SIDE_HOVER = "#1f305a"
SIDE_ACTIVE = "#2b4380"
SIDE_TEXT = "#c6cfe6"

F_TITLE = ("Segoe UI Semibold", 18)
F_H2 = ("Segoe UI Semibold", 12)
F_BODY = ("Segoe UI Semibold", 10)
F_SMALL = ("Segoe UI", 9)
F_TINY = ("Segoe UI", 8)


# ============================================================ opslag
def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, data):
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except Exception:
        pass


# ============================================================ netwerk
class NeedsLogin(Exception):
    pass


def http_get(url, token=None):
    headers = {"User-Agent": APP}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace"), r.headers.get("Link", "")


def api_get(cfg, path, params=None):
    url = cfg["base"].rstrip("/") + "/api/v1" + path
    if params:
        url += "?" + urllib.parse.urlencode(params, doseq=True)
    out = []
    while url:
        body, link = http_get(url, cfg["token"])
        data = json.loads(body)
        if not isinstance(data, list):
            return data
        out += data
        m = re.search(r'<([^>]+)>;\s*rel="next"', link)
        url = m.group(1) if m else None
    return out


def friendly(e, what):
    if isinstance(e, urllib.error.HTTPError):
        if e.code == 401:
            raise NeedsLogin()
        return f"{what}: server gaf fout {e.code}"
    if isinstance(e, urllib.error.URLError):
        return f"{what}: geen verbinding"
    return f"{what}: {e}"


# ============================================================ ICS
def ics_unescape(s):
    return (s.replace("\\n", "\n").replace("\\N", "\n").replace("\\,", ",")
             .replace("\\;", ";").replace("\\\\", "\\"))


def ics_date(val):
    val = val.strip()
    try:
        if len(val) == 8:
            return datetime.strptime(val, "%Y%m%d").astimezone(), True
        if val.endswith("Z"):
            return datetime.strptime(val, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc).astimezone(), False
        return datetime.strptime(val, "%Y%m%dT%H%M%S").astimezone(), False
    except Exception:
        return None, False


def parse_ics(text):
    text = re.sub(r"\r?\n[ \t]", "", text)
    events = []
    for blk in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", text, re.S):
        props = {}
        for line in blk.strip().splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                props[k.split(";")[0].upper()] = v
        if "DTSTART" not in props:
            continue
        start, allday = ics_date(props["DTSTART"])
        end, _ = ics_date(props["DTEND"]) if "DTEND" in props else (None, False)
        if not start:
            continue
        desc = ics_unescape(props.get("DESCRIPTION", ""))
        events.append({
            "start": start, "end": end or start, "allday": allday,
            "title": ics_unescape(props.get("SUMMARY", "(zonder titel)")),
            "location": ics_unescape(props.get("LOCATION", "")),
            "info": "academische kalender" in desc.lower(),
        })
    events.sort(key=lambda e: e["start"])
    return events


# ============================================================ helpers
def parse_iso(s):
    if not s:
        return None
    try:
        return datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).astimezone()
    except Exception:
        return None


def strip_html(s, n=None):
    s = re.sub(r"<(style|script)[^>]*>.*?</\1>", "", s or "", flags=re.S | re.I)
    s = re.sub(r"<link[^>]*>", "", s)
    s = re.sub(r"</(p|div|h[1-6]|tr)>|<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"<li[^>]*>", "\n• ", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = htmllib.unescape(s).replace("\xa0", " ")
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n\s*\n+", "\n\n", s).strip()
    if n and len(s) > n:
        s = s[:n].rstrip() + "…"
    return s


def one_line(s, n=150):
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= n else s[:n].rstrip() + "…"


def fmt_day(d):
    return f"{DAYS[d.weekday()]} {d.day} {MONTHS[d.month - 1]}"


def fmt_due(d, now):
    t = f"{d:%H:%M}"
    delta = (d.date() - now.date()).days
    if delta == 0:
        return f"Vandaag {t}"
    if delta == 1:
        return f"Morgen {t}"
    if delta == -1:
        return f"Gisteren {t}"
    return f"{DAYS_SHORT[d.weekday()]} {d.day} {MONTHS[d.month - 1]} {t}"


def rel_due(d, now):
    secs = int((d - now).total_seconds())
    late = secs < 0
    secs = abs(secs)
    days, hrs = secs // 86400, secs // 3600
    txt = f"{days} d" if days >= 1 else f"{max(hrs, 1)} u"
    return f"{txt} te laat" if late else f"over {txt}"


def abs_url(cfg, u):
    if not u:
        return cfg["base"]
    return u if u.startswith("http") else cfg["base"].rstrip("/") + u


# ============================================================ data ophalen
def fetch_all(cfg):
    now = datetime.now().astimezone()
    res = {"errors": [], "now": now, "login": False}

    def guard(what, fn, default):
        try:
            return fn()
        except NeedsLogin:
            res["login"] = True
            return default
        except Exception as e:
            try:
                msg = friendly(e, what)
            except NeedsLogin:
                res["login"] = True
                return default
            res["errors"].append(msg)
            return default

    prof = guard("Profiel", lambda: api_get(cfg, "/users/self/profile"), {})
    res["name"] = (prof or {}).get("short_name") or ""
    if res["login"]:
        return res

    courses, general = {}, set()
    for c in guard("Vakken", lambda: api_get(cfg, "/courses", {
            "enrollment_state": "active", "per_page": 100, "include[]": "term"}), []):
        if c.get("name"):
            courses[c["id"]] = c["name"]
            if (c.get("term") or {}).get("name", "").lower() == "permanent":
                general.add(c["name"])
    res["courses"], res["general"] = courses, general

    planner = guard("Planner", lambda: api_get(cfg, "/planner/items", {
        "start_date": (now - timedelta(days=30)).strftime("%Y-%m-%d"),
        "end_date": (now + timedelta(days=120)).strftime("%Y-%m-%d"),
        "per_page": 100}), [])
    todo, grades, events = [], [], []
    for it in planner:
        t = it.get("plannable_type")
        p = it.get("plannable") or {}
        sub = it.get("submissions")
        sub = sub if isinstance(sub, dict) else {}
        ov = it.get("planner_override") or {}
        cname = it.get("context_name") or ""
        url = abs_url(cfg, it.get("html_url"))
        title = p.get("title") or p.get("name") or "(zonder titel)"
        uid = f"{t}:{it.get('plannable_id')}"
        if t == "calendar_event":
            s = parse_iso(p.get("start_at"))
            if s:
                events.append({"title": title, "start": s, "end": parse_iso(p.get("end_at")) or s,
                               "course": cname, "url": url, "location": p.get("location_name") or ""})
            continue
        if t == "announcement":
            continue
        if sub.get("graded") and not ov.get("dismissed"):
            d = parse_iso(p.get("graded_at") or p.get("updated_at") or it.get("plannable_date"))
            if d and d > now - timedelta(days=30):
                grades.append({"title": title, "date": d, "course": cname, "url": url, "uid": "grade:" + uid})
        if ov.get("marked_complete") or ov.get("dismissed"):
            continue
        if sub.get("submitted") or sub.get("excused") or sub.get("graded"):
            continue
        due = parse_iso(p.get("due_at") or p.get("todo_date") or it.get("plannable_date"))
        if not due or due < now - timedelta(days=21):
            continue
        todo.append({"title": title, "due": due, "course": cname, "url": url, "uid": uid, "kind": t,
                     "points": p.get("points_possible")})
    seen, uniq = set(), []
    for t in sorted(todo, key=lambda x: x["due"]):
        key = (t["title"], t["due"], t["course"])
        if key not in seen:
            seen.add(key)
            uniq.append(t)
    grades.sort(key=lambda g: g["date"], reverse=True)
    res["todo"], res["grades"], res["events"] = uniq, grades, events

    anns = []
    if courses:
        def get_anns():
            return api_get(cfg, "/announcements", {
                "context_codes[]": [f"course_{c}" for c in courses],
                "start_date": (now - timedelta(days=200)).strftime("%Y-%m-%d"),
                "end_date": (now + timedelta(days=1)).strftime("%Y-%m-%d"),
                "active_only": "true", "per_page": 100})
        for a in guard("Aankondigingen", get_anns, []):
            m = re.match(r"course_(\d+)", a.get("context_code") or "")
            cid = int(m.group(1)) if m else None
            full = strip_html(a.get("message"), 3000)
            anns.append({"title": a.get("title") or "(zonder titel)",
                         "date": parse_iso(a.get("posted_at") or a.get("created_at")) or now,
                         "unread": a.get("read_state") == "unread", "full": full,
                         "preview": one_line(full), "course": courses.get(cid, ""),
                         "url": abs_url(cfg, a.get("html_url")), "uid": f"ann:{a.get('id')}"})
    anns.sort(key=lambda a: a["date"], reverse=True)
    res["anns"] = anns

    msgs = guard("Berichten", lambda: api_get(cfg, "/conversations", {"scope": "unread", "per_page": 50}), [])
    res["msgs"] = [{"subject": m.get("subject") or "(geen onderwerp)", "preview": one_line(m.get("last_message") or "", 120),
                    "date": parse_iso(m.get("last_message_at"))} for m in msgs]

    res["schedule"] = []
    if cfg.get("ics"):
        def get_ics():
            body, _ = http_get(cfg["ics"])
            return parse_ics(body)
        res["schedule"] = guard("Rooster", get_ics, [])
    return res



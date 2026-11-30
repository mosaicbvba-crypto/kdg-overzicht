"""Controleert Canvas + TimeEdit, versleutelt de gegevens voor de telefoonapp en stuurt meldingen via ntfy.

Geheimen komen uit omgevingsvariabelen (GitHub Actions secrets):
CANVAS_TOKEN, TIMEEDIT_ICS, DATA_PASSPHRASE, NTFY_TOPIC. Optioneel: CANVAS_BASE, NOTIFY_TITLES=0, SITE_URL
"""
import base64
import hashlib
import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kdg_core as k  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_FILE = os.path.join(ROOT, "docs", "data.enc")
META_FILE = os.path.join(ROOT, "docs", "meta.json")
ITER = 200_000
PASS = os.environ["DATA_PASSPHRASE"]
TOPIC = os.environ.get("NTFY_TOPIC", "")
TITLES = os.environ.get("NOTIFY_TITLES", "1") != "0"
SITE = os.environ.get("SITE_URL", "")


def b64(b):
    return base64.b64encode(b).decode()


def derive(salt):
    return PBKDF2HMAC(hashes.SHA256(), 32, salt, ITER).derive(PASS.encode())


def encrypt(obj):
    salt, iv = os.urandom(16), os.urandom(12)
    ct = AESGCM(derive(salt)).encrypt(iv, json.dumps(obj, ensure_ascii=False).encode(), None)
    return {"v": 1, "salt": b64(salt), "iv": b64(iv), "ct": b64(ct)}


def decrypt(blob):
    salt, iv, ct = (base64.b64decode(blob[x]) for x in ("salt", "iv", "ct"))
    return json.loads(AESGCM(derive(salt)).decrypt(iv, ct, None))


def iso(d):
    return d.isoformat() if d else None


def notify(title, message, click=None, priority=3):
    if not TOPIC:
        print("[geen NTFY_TOPIC]", title, "-", message)
        return
    body = {"topic": TOPIC, "title": title, "message": message, "priority": priority}
    if click:
        body["click"] = click
    req = urllib.request.Request("https://ntfy.sh/", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=20).read()
        print("melding verstuurd:", title)
    except Exception as e:
        print("melding mislukt:", e)


def main():
    cfg = {"base": os.environ.get("CANVAS_BASE", "https://canvas.kdg.be"),
           "token": os.environ["CANVAS_TOKEN"], "ics": os.environ.get("TIMEEDIT_ICS", "")}
    d = k.fetch_all(cfg)
    if d.get("login"):
        notify("KdG Overzicht: token verlopen",
               "Je Canvas-token werkt niet meer. Maak een nieuw token en update het GitHub-geheim CANVAS_TOKEN.", priority=4)
        sys.exit("Canvas-token ongeldig")
    if not d.get("courses"):
        sys.exit("Canvas niet bereikbaar: " + "; ".join(d["errors"]))

    now = d["now"]
    general = d["general"]

    # vorige toestand (zit versleuteld in het vorige gegevensbestand)
    state, first = {}, True
    try:
        with open(DATA_FILE, encoding="utf-8") as f:
            state = decrypt(json.load(f)).get("state", {})
        first = False
    except Exception:
        pass
    notified = set(state.get("notified", []))
    out = []

    def add(key, title, generic, detail, click=None, prio=3):
        if key in notified:
            return
        notified.add(key)
        if not first:
            out.append((title, detail if TITLES else generic, click, prio))

    for a in d["anns"]:
        if a["unread"] and a["course"] not in general and a["date"] > now - timedelta(days=7):
            add("ann:" + a["uid"], "📣 " + a["course"], "Nieuwe aankondiging", a["title"], a["url"])
    for t in d["todo"]:
        if now < t["due"] <= now + timedelta(hours=24):
            add("due:%s:%s" % (t["uid"], t["due"].isoformat()), "⏰ Deadline binnen 24 uur",
                "Deadline bij " + t["course"], "%s (%s) tot %s" % (t["title"], t["course"], t["due"].strftime("%H:%M")),
                t["url"], 4)
    for g in d["grades"]:
        add("grade:" + g["uid"], "🎓 Nieuw resultaat", "Nieuw resultaat bij " + g["course"],
            "%s (%s)" % (g["title"], g["course"]), g["url"])
    for m in d["msgs"]:
        add("msg:%s:%s" % (m["subject"], m["date"]), "✉️ Nieuw Canvas-bericht", "Nieuw bericht", m["subject"],
            cfg["base"] + "/conversations")

    # rooster: wijzigingen in de komende 7 dagen
    def sig(e):
        return "%s|%s|%s|%s" % (e["start"].isoformat(), e["end"].isoformat(), e["title"], e["location"])

    lessons = [e for e in d["schedule"] if not e["info"] and now - timedelta(days=1) < e["start"] < now + timedelta(days=14)]
    new_sig = sorted(sig(e) for e in lessons)
    lo = now.replace(hour=0, minute=0, second=0, microsecond=0)
    hi = lo + timedelta(days=7)

    def in_window(s):
        return lo <= datetime.fromisoformat(s.split("|")[0]) < hi

    if "sched" in state and d["schedule"] and not first:
        old = {s for s in state["sched"] if in_window(s)}
        cur = {s for s in new_sig if in_window(s)}
        added, removed = sorted(cur - old), sorted(old - cur)
        if added or removed:
            def line(s, sign):
                st, _, ti, lc = s.split("|")
                return "%s %s %s%s" % (sign, datetime.fromisoformat(st).strftime("%d/%m %H:%M"), ti, " (%s)" % lc if lc else "")
            lines = [line(s, "+") for s in added[:3]] + [line(s, "-") for s in removed[:3]]
            out.append(("📅 Roosterwijziging", "\n".join(lines) if TITLES else "Je rooster is gewijzigd.", SITE or None, 4))

    # ochtendoverzicht
    today = now.strftime("%Y-%m-%d")
    if 6 <= now.hour < 10 and state.get("digest") != today and not first:
        tl = sorted([e for e in lessons if e["start"].date() == now.date()], key=lambda e: e["start"])
        dues = [t for t in d["todo"] if t["due"].date() == now.date() and t["due"] >= now]
        unread = [a for a in d["anns"] if a["unread"] and a["course"] not in general]
        parts = []
        if tl:
            parts.append("%d les(sen), eerste om %s%s" % (len(tl), tl[0]["start"].strftime("%H:%M"),
                                                          " in " + tl[0]["location"] if tl[0]["location"] else ""))
        else:
            parts.append("geen lessen")
        if dues:
            parts.append("%d deadline(s) vandaag" % len(dues))
        if unread:
            parts.append("%d ongelezen aankondiging(en)" % len(unread))
        out.append(("☀️ Vandaag", " · ".join(parts), SITE or None, 3))
        state["digest"] = today

    for title, msg, click, prio in out:
        notify(title, msg, click, prio)

    payload = {
        "name": d["name"],
        "todo": [{**t, "due": iso(t["due"])} for t in d["todo"]],
        "grades": [{**g, "date": iso(g["date"])} for g in d["grades"]],
        "anns": [{**a, "date": iso(a["date"])} for a in d["anns"]],
        "msgs": [{**m, "date": iso(m["date"])} for m in d["msgs"]],
        "schedule": [{**e, "start": iso(e["start"]), "end": iso(e["end"])} for e in d["schedule"]
                     if now - timedelta(days=8) < e["start"] < now + timedelta(days=45)],
        "events": [{**e, "start": iso(e["start"]), "end": iso(e["end"])} for e in d["events"]],
        "general": sorted(general), "courses": sorted(d["courses"].values()),
        "errors": d["errors"],
    }
    content_hash = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    meta = {}
    try:
        meta = json.load(open(META_FILE, encoding="utf-8"))
    except Exception:
        pass
    state["notified"] = sorted(notified)[-2500:]
    state["sched"] = new_sig
    stale = True
    try:
        stale = now - datetime.fromisoformat(meta["t"]) > timedelta(days=4)
    except Exception:
        pass
    if meta.get("hash") == content_hash and not out and not first and not stale:
        print("geen wijzigingen; niets gepubliceerd")
        return
    payload["generated"] = now.isoformat()
    payload["state"] = state
    os.makedirs(os.path.dirname(DATA_FILE), exist_ok=True)
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(encrypt(payload), f)
    with open(META_FILE, "w", encoding="utf-8") as f:
        json.dump({"hash": content_hash, "t": now.isoformat()}, f)
    print("gepubliceerd: %d taken, %d aankondigingen, %d lessen" % (len(payload["todo"]), len(payload["anns"]), len(payload["schedule"])))


if __name__ == "__main__":
    main()

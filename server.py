"""Web UI backend: decide on open job postings blind, then run the cover-letter workflow for "bewerben".

Run:  uv run --project langchain-variante uvicorn server:app --host 127.0.0.1 --port 8000
DB path from env JOBSUCHE_DB (default ~/Bewerbungen/jobsuche/jobsuche.db); LLM settings from .env.
The UI is the built Vue app in frontend/dist (cd frontend && npm ci && npm run build).
"""
import functools
import json
import os
import re
import pathlib
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse, Response
from pydantic import BaseModel

import agent
import taskz
from agent import AUSSORTIERT_SQL, OFFEN_SQL

HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE / "langchain-variante"))
import anschreiben  # noqa: E402

agent.load_env()
DB_FILE = os.environ.get("JOBSUCHE_DB", str(pathlib.Path.home() / "Bewerbungen/jobsuche/jobsuche.db"))

app = FastAPI()


def db():
    con = sqlite3.connect(DB_FILE)
    con.row_factory = sqlite3.Row
    return con


class Entscheidung(BaseModel):
    entscheidung: Literal["bewerben", "vormerken", "nichts"]
    grund: str | None = None


# Rejections without a reason, to add one later: for them the agent's memory only sees "abgelehnt".
# (Reasons are optional for bewerben/vormerken, so those would never leave this list.)
OHNE_GRUND_SQL = """
SELECT id, firma, titel, ort, frist, url, anzeige_text, entscheidung FROM stellen
WHERE entscheidung = 'nichts' AND grund IS NULL AND duplikat_von IS NULL
ORDER BY firma, titel
"""
# Postings to apply to; those without a cover letter first.
BEWERBEN_SQL = """
SELECT id, firma, titel, ort, frist, url, anzeige_text, entscheidung, bewerbung_ordner, taskz_id, abgeschickt_am, quelle
FROM stellen WHERE entscheidung = 'bewerben' AND duplikat_von IS NULL
ORDER BY abgeschickt_am IS NOT NULL, bewerbung_ordner IS NOT NULL, firma, titel
"""
ANSICHTEN = {"offen": OFFEN_SQL, "aussortiert": AUSSORTIERT_SQL, "ohne_grund": OHNE_GRUND_SQL, "bewerben": BEWERBEN_SQL}

with sqlite3.connect(DB_FILE) as _con:
    anschreiben.spalte_anlegen(_con)
    if "abgeschickt_am" not in {r[1] for r in _con.execute("PRAGMA table_info(stellen)")}:
        _con.execute("ALTER TABLE stellen ADD COLUMN abgeschickt_am TEXT")  # ISO date the application was sent
    if "usd" not in {r[1] for r in _con.execute("PRAGMA table_info(bewertungen)")}:
        _con.execute("ALTER TABLE bewertungen ADD COLUMN usd REAL")  # cost of a rating, see agent.save


@app.get("/api/offen")
def offen(ansicht: Literal["offen", "aussortiert", "ohne_grund", "bewerben"] = "offen"):
    """Postings for one list: open, dropped by the /jobsuche pre-filter (spot check), or decided without reason."""
    with db() as con:
        zeilen = [dict(r) for r in con.execute(ANSICHTEN[ansicht])]
    if ansicht == "bewerben":
        for z in zeilen:
            schritt = anschreiben.zustand(graph(), z["id"])["schritt"]
            z["anschreiben"] = ("fertig" if schritt == "fertig" else "in Arbeit" if schritt != "keiner"
                                else "von Hand angelegt" if z["bewerbung_ordner"] else "noch kein Anschreiben")
    return zeilen


@app.get("/api/zaehler")
def zaehler():
    """Number of postings per view, plus applications not sent yet (marker on "Bewerben")."""
    with db() as con:
        z = {name: con.execute(f"SELECT COUNT(*) FROM ({sql})").fetchone()[0] for name, sql in ANSICHTEN.items()}
        z["bewerben_offen"] = con.execute(f"SELECT COUNT(*) FROM ({BEWERBEN_SQL}) WHERE abgeschickt_am IS NULL").fetchone()[0]
    return z


class Lauf(BaseModel):
    gesehen_am: str


@app.post("/api/aussortiert/abschliessen")
def lauf_abschliessen(l: Lauf):
    """Confirm every posting the pre-filter dropped in one run as rejected; the pre-filter's reason becomes the
    reason, marked "Vorfilter:" so it is not mistaken for the user's own (and the batch can be found again)."""
    with db() as con:
        ids = [r[0] for r in con.execute(f"SELECT id, gesehen_am FROM ({AUSSORTIERT_SQL})") if r[1] == l.gesehen_am]
        for sid in ids:
            grund = con.execute("SELECT begruendung FROM bewertungen WHERE stelle_id = ? AND bewerter = 'claude-jobsuche'"
                                " ORDER BY gelesen DESC, datum DESC, rowid DESC LIMIT 1", (sid,)).fetchone()
            con.execute("UPDATE stellen SET entscheidung = 'nichts', grund = ? WHERE id = ? OR duplikat_von = ?",
                        (f"Vorfilter: {(grund and grund[0]) or 'aussortiert'}", sid, sid))
        con.commit()
    return {"abgeschlossen": len(ids)}


@app.post("/api/stellen/{stelle_id:path}/entscheidung")
def entscheiden(stelle_id: str, e: Entscheidung):
    grund = (e.grund or "").strip() or None
    if e.entscheidung == "nichts" and not grund:
        raise HTTPException(422, "Ablehnen braucht einen Grund")  # reasons feed kriterien.md and later RAG
    with db() as con:
        # Same semantics as jobsuche/db.py decide(); duplicates of the posting get the same decision.
        cur = con.execute(
            "UPDATE stellen SET entscheidung = ?, grund = COALESCE(?, grund) WHERE id = ? OR duplikat_von = ?",
            (e.entscheidung, grund, stelle_id, stelle_id))
        if cur.rowcount == 0:
            raise HTTPException(404, "Unbekannte Stelle")
        con.commit()  # the decision must not wait for (or fail with) the Taskz call below
        return {"bewertungen": bewertungen(stelle_id, con), "hinweise": taskz_nach_entscheidung(con, stelle_id, e.entscheidung)}


def taskz_nach_entscheidung(con, stelle_id, entscheidung):
    """Create the Taskz task on "bewerben"; the decision is saved either way, so failures only become hints."""
    if not taskz.aktiv():
        return []
    stelle = dict(con.execute("SELECT * FROM stellen WHERE id = ?", (stelle_id,)).fetchone())
    if entscheidung != "bewerben":
        return [f"Taskz-Task #{stelle['taskz_id']} steht noch auf dem Board; bitte dort archivieren."] if stelle["taskz_id"] else []
    if stelle["taskz_id"]:
        return [f"Taskz-Task #{stelle['taskz_id']} gibt es schon."]
    try:
        with taskz.client() as c:
            task_id = taskz.anlegen(c, stelle)
            con.execute("UPDATE stellen SET taskz_id = ? WHERE id = ?", (task_id, stelle_id))
            con.commit()
            andere = [t for t in taskz.gleiche_firma(c, stelle["firma"]) if t["id"] != task_id]
    except Exception as e:  # no taskz_id stays set, so the /jobsuche skill creates the task as before
        return [f"Taskz-Task konnte nicht angelegt werden ({type(e).__name__}); der /jobsuche-Skill legt ihn bei „fertig“ an."]
    return [f"Taskz-Task #{task_id} in „Interessant“ angelegt."] + [
        f"Auf dem Board steht schon „{t['titel']}“ (#{t['id']}, Spalte {SPALTEN.get(t['spalte'], t['spalte'])})." for t in andere]


SPALTEN = {18: "Interessant", 19: "Abgeschickt", 20: "Interview", 21: "Absage"}


@app.post("/api/stellen/{stelle_id:path}/abgeschickt")
def abschicken(stelle_id: str):
    """Mark the application as sent and move its Taskz task to "Abgeschickt"."""
    with db() as con:
        cur = con.execute("UPDATE stellen SET abgeschickt_am = date('now', 'localtime') WHERE id = ? OR duplikat_von = ?",
                          (stelle_id, stelle_id))
        if cur.rowcount == 0:
            raise HTTPException(404, "Unbekannte Stelle")
        datum, task_id = con.execute("SELECT abgeschickt_am, taskz_id FROM stellen WHERE id = ?", (stelle_id,)).fetchone()
    if not taskz.aktiv():
        return {"abgeschickt_am": datum, "hinweise": []}
    if not task_id:
        return {"abgeschickt_am": datum, "hinweise": ["Kein Taskz-Task verknüpft; bitte dort von Hand verschieben."]}
    try:
        with taskz.client() as c:
            taskz.abgeschickt(c, task_id)
    except Exception as e:
        return {"abgeschickt_am": datum, "hinweise": [f"Taskz-Task #{task_id} nicht verschoben ({type(e).__name__}); bitte von Hand."]}
    return {"abgeschickt_am": datum, "hinweise": [f"Taskz-Task #{task_id} nach „Abgeschickt“ verschoben."]}


def bewertungen(stelle_id, con):
    """All raters' assessments, only after the user has decided (keeps the decision blind)."""
    return [dict(r) for r in con.execute(
        "SELECT bewerter, datum, einschaetzung, begruendung, gelesen, usd FROM bewertungen"
        " WHERE stelle_id = ? ORDER BY datum, rowid", (stelle_id,))]


# --- Cover-letter workflow (langchain-variante/anschreiben.py) ---

LOCK = threading.Lock()  # one workflow step at a time; steps take 10-60 s and share one DB connection
LAUFEND = set()  # stelle ids with a step in progress; the checkpoint alone looks like a failed step meanwhile


@functools.cache
def graph():
    """Built on first use: reads the CV PDF and the rules file."""
    return anschreiben.oeffnen(sqlite3.connect(DB_FILE, check_same_thread=False))


class Schritt(BaseModel):
    aktion: Literal["start", "antworten", "ueberarbeiten", "neu", "freigeben", "weiter", "zurueck"]
    text: str | None = None
    modell: str | None = None
    entwurf: anschreiben.Entwurf | None = None  # draft edited by hand (ueberarbeiten, freigeben)


@app.get("/api/anschreiben/{stelle_id:path}/pdf")
def anschreiben_pdf(stelle_id: str):
    pdf = anschreiben.zustand(graph(), stelle_id)["pdf"]
    if not pdf:
        raise HTTPException(404, "Noch kein PDF")
    return FileResponse(pdf, media_type="application/pdf")


@app.post("/api/vorschau")
def vorschau(entwurf: anschreiben.Entwurf):
    """Letter PDF for a draft (also one edited by hand), without approving or saving anything."""
    try:
        pdf, seiten = anschreiben.vorschau(anschreiben.bewerbungen_dir(), entwurf.model_dump())
    except subprocess.CalledProcessError:
        raise HTTPException(422, "LaTeX konnte den Entwurf nicht setzen")
    return Response(pdf, media_type="application/pdf", headers={"X-Seiten": str(seiten)})


@app.get("/api/anschreiben/{stelle_id:path}/datei/{name}")
def anschreiben_datei(stelle_id: str, name: str):
    """Only files the workflow created itself (never a path from the request)."""
    for d in anschreiben.zustand(graph(), stelle_id)["dateien"]:
        if pathlib.Path(d).name == name:
            return FileResponse(d, media_type="application/pdf", filename=name, content_disposition_type="inline")
    raise HTTPException(404, "Unbekannte Datei")


@app.get("/api/anschreiben/{stelle_id:path}")
def anschreiben_zustand(stelle_id: str):
    z = anschreiben.zustand(graph(), stelle_id)
    if stelle_id in LAUFEND:
        z["schritt"] = "laeuft"
    if z["mail"] and not z["mail"].get("an"):  # recipient for applications by e-mail: first address in the ad, if any
        with db() as con:
            text = con.execute("SELECT anzeige_text FROM stellen WHERE id = ?", (stelle_id,)).fetchone()[0] or ""
        an = re.search(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", text)
        z["mail"]["an"] = an.group(0) if an else ""
    return z


@app.post("/api/anschreiben/{stelle_id:path}")
def anschreiben_schritt(stelle_id: str, s: Schritt):
    if s.aktion in ("antworten", "ueberarbeiten") and not (s.text or "").strip():
        raise HTTPException(422, "Text fehlt")
    LAUFEND.add(stelle_id)
    try:
        with LOCK:
            anschreiben.ausfuehren(graph(), stelle_id, s.aktion, s.text, s.modell,
                                   s.entwurf.model_dump() if s.entwurf else None)
            z = anschreiben.zustand(graph(), stelle_id)
        if s.aktion == "freigeben" and z["schritt"] == "fertig":
            z["hinweise"] = taskz_unterlagen(stelle_id, z["dateien"])
        if s.aktion == "zurueck":
            z["hinweise"] = taskz_zurueck(stelle_id)
        return z
    except anschreiben.FalscherSchritt as e:
        raise HTTPException(409, str(e))
    except Exception as e:  # the step stays retryable via "weiter"; show the cause instead of a bare 500
        raise HTTPException(502, f"{type(e).__name__}: {str(e)[:300]}")
    finally:
        LAUFEND.discard(stelle_id)


@app.post("/api/adresse/{stelle_id:path}")
def adresse(stelle_id: str):
    """Employer's postal address from a web search, as a suggestion for the recipient field (nothing is stored)."""
    with db() as con:
        zeile = con.execute("SELECT firma, ort, anzeige_text FROM stellen WHERE id = ?", (stelle_id,)).fetchone()
    if not zeile:
        raise HTTPException(404, "Unbekannte Stelle")
    try:
        a, usd = anschreiben.adresse_suchen(*zeile, os.environ["LLM_MODEL"])  # the cheap model: it only extracts
    except Exception as e:
        raise HTTPException(502, f"{type(e).__name__}: {str(e)[:300]}")
    return {**a.model_dump(), "usd": usd}


class MailWunsch(BaseModel):
    aktion: Literal["schreiben", "freigeben"] = "schreiben"
    an: str = ""
    modell: str | None = None
    text: str | None = None  # change request
    bisher: anschreiben.Mail | None = None  # current mail, possibly edited by hand: base for the revision


@app.post("/api/mailtext/{stelle_id:path}")
def mailtext(stelle_id: str, w: MailWunsch):
    with db() as con:
        firma, titel, text = con.execute("SELECT firma, titel, anzeige_text FROM stellen WHERE id = ?", (stelle_id,)).fetchone()
    LAUFEND.add(stelle_id)
    try:
        with LOCK:
            if w.aktion == "freigeben":
                if not w.bisher:
                    raise HTTPException(422, "Mailtext fehlt")
                anschreiben.mail_freigeben(graph(), stelle_id, w.an, w.bisher.betreff, w.bisher.text)
            else:
                anschreiben.mail_schreiben(graph(), stelle_id, f"{firma} – {titel}\n{text or ''}", w.modell or anschreiben.standard_modell(),
                                           (w.text or "").strip() or None, w.bisher.model_dump() if w.bisher else None)
    except anschreiben.FalscherSchritt as e:
        raise HTTPException(409, str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"{type(e).__name__}: {str(e)[:300]}")
    finally:
        LAUFEND.discard(stelle_id)
    return anschreiben_zustand(stelle_id)  # only now: inside the try it would still report "laeuft"


def taskz_unterlagen(stelle_id, dateien):
    """Attach combined PDF and certificate to the Taskz task and tick its checklist (as done by hand before)."""
    if not taskz.aktiv():
        return []
    with db() as con:
        task_id = con.execute("SELECT taskz_id FROM stellen WHERE id = ?", (stelle_id,)).fetchone()[0]
    if not task_id:
        return ["Kein Taskz-Task verknüpft; Unterlagen bitte von Hand anhängen."]
    anhaengen = [d for d in dateien if pathlib.Path(d).name.startswith(("Bewerbungsmappe_", "Zeugnis_"))]
    try:
        with taskz.client() as c:
            taskz.unterlagen_fertig(c, task_id, anhaengen)
    except Exception as e:
        return [f"Taskz-Task #{task_id} nicht aktualisiert ({type(e).__name__}); Unterlagen bitte von Hand anhängen."]
    return [f"Mappe und Zeugnis an Taskz-Task #{task_id} gehängt, Checkliste abgehakt."]


def taskz_zurueck(stelle_id):
    """Reopened cover letter: the application is not sent anymore, and the Taskz task goes back to "Interessant"."""
    with db() as con:
        con.execute("UPDATE stellen SET abgeschickt_am = NULL WHERE id = ? OR duplikat_von = ?", (stelle_id, stelle_id))
        con.commit()
        task_id = con.execute("SELECT taskz_id FROM stellen WHERE id = ?", (stelle_id,)).fetchone()[0]
    if not taskz.aktiv() or not task_id:
        return []
    try:
        with taskz.client() as c:
            return taskz.zurueck(c, task_id)
    except Exception as e:
        return [f"Taskz-Task #{task_id} nicht zurückgesetzt ({type(e).__name__}); bitte von Hand nach „Interessant“."]


@app.get("/api/kosten")
def kosten():
    """Recorded LLM costs in USD: cover letters per application and per model, ratings per rater.
    Only what the API reported per call; costs before recording started (ratings: 2026-12-14) are missing."""
    with db() as con:
        stellen = [dict(r) for r in con.execute(BEWERBEN_SQL)]
        bewerter = [dict(r) for r in con.execute(
            "SELECT bewerter, COUNT(*) AS anzahl, COUNT(usd) AS mit_kosten, COALESCE(SUM(usd), 0) AS usd"
            " FROM bewertungen GROUP BY bewerter HAVING COUNT(usd) > 0 ORDER BY usd DESC")]
    bewerbungen, modelle = [], {}
    for s in stellen:
        eintraege = graph().get_state({"configurable": {"thread_id": s["id"]}}).values.get("kosten", [])
        if not eintraege:
            continue
        bewerbungen.append({"id": s["id"], "firma": s["firma"], "titel": s["titel"], "aufrufe": len(eintraege),
                            "usd": sum(e["usd"] or 0 for e in eintraege)})
        for e in eintraege:
            m = modelle.setdefault(e["modell"], {"modell": e["modell"], "aufrufe": 0, "usd": 0.0})
            m["aufrufe"] += 1
            m["usd"] += e["usd"] or 0
    return {"bewerbungen": sorted(bewerbungen, key=lambda b: -b["usd"]),
            "modelle": sorted(modelle.values(), key=lambda m: -m["usd"]), "bewerter": bewerter}


# Developers whose models the picker offers, with how far back (days) releases are listed: older ones are
# superseded and often pricier. Mistral releases less often, so its current Medium/Small are older.
# New labs stay out until someone has looked at them: the prompt holds the CV.
ENTWICKLER = {"anthropic": 120, "openai": 120, "google": 120, "mistralai": 300,
              "deepseek": 120, "qwen": 120, "z-ai": 120, "moonshotai": 120}
# Variants for other jobs or with worse data terms (contributor: cheaper because the provider trains on the input)
SONDERVARIANTE = re.compile(r"-(contributor|cyber|legal|vl|vision|omni)(-|$)")


@app.get("/api/modelle")
@functools.cache
def modelle():
    """Models for the picker: OpenRouter's tool-capable models with prices, else just the configured one."""
    standard = anschreiben.standard_modell()
    if "openrouter.ai" not in os.environ["LLM_BASE_URL"]:
        return {"standard": standard, "modelle": [{"id": standard, "preis": ""}]}
    def lesen(pfad):
        with urllib.request.urlopen(f"https://openrouter.ai/api/v1/{pfad}", timeout=20) as r:
            return json.load(r)["data"]
    daten = lesen("models?supported_parameters=tools")
    # Endpoints with a data commitment: ZDR (no storage) or Safety Retention (stored for abuse checks only, no training).
    # A model missing here has no commitment: the provider may store and train under its own terms.
    zusagen = {}
    for e in lesen("endpoints/zdr"):
        zusagen.setdefault(e["model_id"], {})[e["provider_name"]] = "Safety Retention" if e["safety_retention"] else "ZDR"
    def daten_stufe(mid):
        stufen = set(zusagen.get(mid, {}).values())
        return "ZDR" if stufen == {"ZDR"} else "ZDR/Safety" if len(stufen) == 2 else stufen.pop() if stufen else "keine Zusage"
    def passt(m):
        entwickler = m["id"].split("/")[0]
        tage = ENTWICKLER.get(entwickler)
        return (tage is not None and m.get("created", 0) > time.time() - tage * 86400
                and ":" not in m["id"]  # no :batch/:free variants
                and not SONDERVARIANTE.search(m["id"])
                and m.get("architecture", {}).get("output_modalities", ["text"]) == ["text"])  # no image generators
    aktuell = [m for m in daten if m["id"] == standard or passt(m)]
    return {"standard": standard, "modelle": sorted(
        ({"id": m["id"], "preis": f"{float(m['pricing']['prompt']) * 1e6:.2f} / {float(m['pricing']['completion']) * 1e6:.2f} $",
          "daten": daten_stufe(m["id"]), "hoster": zusagen.get(m["id"], {}), "offen": bool(m.get("is_open_weight"))}
         for m in aktuell), key=lambda m: m["id"])}


DIST = (HERE / "frontend/dist").resolve()


@app.get("/{pfad:path}", include_in_schema=False)
def frontend(pfad: str):
    """Built UI files; any other path (e.g. /bewerben/<id> after a reload) gets index.html, the router takes over.
    Registered last, so every /api route above wins."""
    if pfad.startswith("api/"):
        raise HTTPException(404, "Unbekannter API-Pfad")
    datei = (DIST / pfad).resolve()
    if pfad and datei.is_file() and DIST in datei.parents:  # no ../ out of dist
        return FileResponse(datei)
    if not (DIST / "index.html").exists():
        return PlainTextResponse("UI nicht gebaut: cd frontend && npm ci && npm run build", status_code=503)
    return FileResponse(DIST / "index.html")

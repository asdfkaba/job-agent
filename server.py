"""Web UI backend: decide on open job postings blind, then run the cover-letter workflow for "bewerben".

Run:  uv run --project langchain-variante uvicorn server:app --host 127.0.0.1 --port 8000
DB path from env JOBSUCHE_DB (default ~/Bewerbungen/jobsuche/jobsuche.db); LLM settings from .env.
"""
import functools
import json
import os
import pathlib
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

import agent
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


@app.get("/")
def index():
    return FileResponse(HERE / "static/index.html")


# Decided postings without a reason, to add one later (reasons feed the agent's memory).
OHNE_GRUND_SQL = """
SELECT id, firma, titel, ort, frist, url, anzeige_text, entscheidung FROM stellen
WHERE entscheidung IS NOT NULL AND grund IS NULL AND duplikat_von IS NULL
ORDER BY CASE entscheidung WHEN 'nichts' THEN 0 WHEN 'vormerken' THEN 1 ELSE 2 END, firma, titel  -- rejections first
"""
# Postings to apply to; those without a cover letter first.
BEWERBEN_SQL = """
SELECT id, firma, titel, ort, frist, url, anzeige_text, entscheidung, bewerbung_ordner FROM stellen
WHERE entscheidung = 'bewerben' AND duplikat_von IS NULL
ORDER BY bewerbung_ordner IS NOT NULL, firma, titel
"""
ANSICHTEN = {"offen": OFFEN_SQL, "aussortiert": AUSSORTIERT_SQL, "ohne_grund": OHNE_GRUND_SQL, "bewerben": BEWERBEN_SQL}

with sqlite3.connect(DB_FILE) as _con:
    anschreiben.spalte_anlegen(_con)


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
        return bewertungen(stelle_id, con)


def bewertungen(stelle_id, con):
    """All raters' assessments, only after the user has decided (keeps the decision blind)."""
    return [dict(r) for r in con.execute(
        "SELECT bewerter, datum, einschaetzung, begruendung, gelesen FROM bewertungen"
        " WHERE stelle_id = ? ORDER BY datum, rowid", (stelle_id,))]


# --- Cover-letter workflow (langchain-variante/anschreiben.py) ---

LOCK = threading.Lock()  # one workflow step at a time; steps take 10-60 s and share one DB connection
LAUFEND = set()  # stelle ids with a step in progress; the checkpoint alone looks like a failed step meanwhile


@functools.cache
def graph():
    """Built on first use: reads the CV PDF and the rules file."""
    return anschreiben.oeffnen(sqlite3.connect(DB_FILE, check_same_thread=False))


class Schritt(BaseModel):
    aktion: Literal["start", "antworten", "ueberarbeiten", "neu", "freigeben", "weiter"]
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
            return anschreiben.zustand(graph(), stelle_id)
    except anschreiben.FalscherSchritt as e:
        raise HTTPException(409, str(e))
    except Exception as e:  # the step stays retryable via "weiter"; show the cause instead of a bare 500
        raise HTTPException(502, f"{type(e).__name__}: {str(e)[:300]}")
    finally:
        LAUFEND.discard(stelle_id)


@app.get("/api/zeichenlimit")
def zeichenlimit():
    return anschreiben.ZEICHEN


@app.get("/api/modelle")
@functools.cache
def modelle():
    """Models for the picker: OpenRouter's tool-capable models with prices, else just the configured one."""
    standard = anschreiben.standard_modell()
    if "openrouter.ai" not in os.environ["LLM_BASE_URL"]:
        return {"standard": standard, "modelle": [{"id": standard, "preis": ""}]}
    # zdr=true: only models with a zero-data-retention endpoint (others fail with this account's privacy settings)
    with urllib.request.urlopen("https://openrouter.ai/api/v1/models?supported_parameters=tools&zdr=true", timeout=20) as r:
        daten = json.load(r)["data"]
    grenze = time.time() - 120 * 86400  # older releases are superseded and often pricier (e.g. Opus 4.1)
    aktuell = [m for m in daten if m["id"] == standard or (
        m.get("created", 0) > grenze and ":" not in m["id"] and not m["id"].startswith("~")  # no :batch/:free, no aliases
        and m.get("architecture", {}).get("output_modalities", ["text"]) == ["text"])]  # no image generators
    return {"standard": standard, "modelle": sorted(
        ({"id": m["id"], "preis": f"{float(m['pricing']['prompt']) * 1e6:.2f} / {float(m['pricing']['completion']) * 1e6:.2f} $"}
         for m in aktuell), key=lambda m: m["id"])}

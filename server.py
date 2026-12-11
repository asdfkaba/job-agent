"""Web UI backend: decide on open job postings before seeing any rater's assessment.

Run:  .venv/bin/uvicorn server:app --host 127.0.0.1 --port 8000
DB path from env JOBSUCHE_DB (default ~/Bewerbungen/jobsuche/jobsuche.db).
"""
import os
import pathlib
import sqlite3
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from agent import AUSSORTIERT_SQL, OFFEN_SQL

HERE = pathlib.Path(__file__).parent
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
ANSICHTEN = {"offen": OFFEN_SQL, "aussortiert": AUSSORTIERT_SQL, "ohne_grund": OHNE_GRUND_SQL}


@app.get("/api/offen")
def offen(ansicht: Literal["offen", "aussortiert", "ohne_grund"] = "offen"):
    """Postings for one list: open, dropped by the /jobsuche pre-filter (spot check), or decided without reason."""
    with db() as con:
        return [dict(r) for r in con.execute(ANSICHTEN[ansicht])]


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

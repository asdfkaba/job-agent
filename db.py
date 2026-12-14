#!/usr/bin/env python3
"""Creates jobsuche.db and imports postings into it: the way postings get into the job agent.

Usage:
  python3 db.py add < stellen.json     # list of postings with a first assessment (format: see add() and README)
  python3 db.py entscheidung <id> <bewerben|vormerken|nichts> [--grund TEXT] [--taskz N]
  python3 db.py stats
  python3 db.py selfcheck

DB path from env JOBSUCHE_DB (default ~/Bewerbungen/jobsuche/jobsuche.db), as in the rest of the project.
IDs are yours to choose but must be stable per posting, e.g. the job board's reference number or mail:<url>.
"""
import os
import argparse
import datetime
import json
import pathlib
import sqlite3
import sys

DB_FILE = os.environ.get("JOBSUCHE_DB", str(pathlib.Path.home() / "Bewerbungen/jobsuche/jobsuche.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS stellen (
  id            TEXT PRIMARY KEY,
  quelle        TEXT,              -- ba / linkedin / stepstone / indeed / interamt / firma
  url           TEXT,
  firma         TEXT,
  titel         TEXT,
  ort           TEXT,
  frist         TEXT,              -- ISO date or NULL
  gesehen_am    TEXT,
  anzeige_text  TEXT,              -- raw full text, NULL if never read
  entscheidung  TEXT CHECK (entscheidung IN ('bewerben', 'vormerken', 'nichts')),  -- NULL = never shown to the user
  grund         TEXT,
  taskz_id      INTEGER,
  ausgang       TEXT,              -- absage / interview / zusage, later from Taskz
  duplikat_von  TEXT REFERENCES stellen(id)  -- same posting seen via another source; evals skip duplicates
);
CREATE TABLE IF NOT EXISTS bewertungen (
  stelle_id     TEXT NOT NULL REFERENCES stellen(id),
  datum         TEXT NOT NULL,
  bewerter      TEXT NOT NULL,     -- 'claude-jobsuche', later 'agent-v1', ...
  einschaetzung TEXT NOT NULL CHECK (einschaetzung IN ('passt', 'quereinstieg', 'grenzfall', 'weg', 'ungelesen')),
  begruendung   TEXT,
  gelesen       INTEGER NOT NULL,  -- 0 = judged by title only
  usd           REAL               -- cost of this rating as reported by the LLM API; NULL = unknown
);
CREATE TABLE IF NOT EXISTS embeddings (
  stelle_id     TEXT NOT NULL REFERENCES stellen(id),
  modell        TEXT NOT NULL,
  darstellung   TEXT NOT NULL,     -- 'voll', 'anforderungen', 'normalisiert', ...
  vektor        BLOB NOT NULL,     -- float32 bytes
  PRIMARY KEY (stelle_id, modell, darstellung)
);
"""

FIELDS = ["quelle", "url", "firma", "titel", "ort", "frist", "anzeige_text", "duplikat_von"]


def connect(path=DB_FILE):
    con = sqlite3.connect(path)
    con.execute("PRAGMA foreign_keys = ON")
    con.executescript(SCHEMA)
    return con


def add(con, items, bewerter="claude-jobsuche", datum=None):
    """items: dicts with id, the FIELDS (all optional), einschaetzung, begruendung, gelesen,
    optional text_datei (path to read anzeige_text from), duplikat_von (id of the original) and entscheidung/grund/taskz_id.
    Existing postings keep known values: NULL never overwrites data."""
    datum = datum or datetime.date.today().isoformat()
    for it in items:
        if it.get("text_datei"):
            it["anzeige_text"] = pathlib.Path(it["text_datei"]).read_text(encoding="utf-8")
        con.execute("INSERT OR IGNORE INTO stellen (id, gesehen_am) VALUES (?, ?)", (it["id"], datum))
        for f in FIELDS + ["entscheidung", "grund", "taskz_id"]:
            if it.get(f) is not None:
                con.execute(f"UPDATE stellen SET {f} = ? WHERE id = ?", (it[f], it["id"]))
        con.execute(
            "INSERT INTO bewertungen (stelle_id, datum, bewerter, einschaetzung, begruendung, gelesen) VALUES (?, ?, ?, ?, ?, ?)",
            (it["id"], datum, bewerter, it["einschaetzung"], it.get("begruendung"), int(bool(it.get("gelesen")))),
        )
    con.commit()


def decide(con, sid, entscheidung, grund=None, taskz=None):
    cur = con.execute(
        "UPDATE stellen SET entscheidung = ?, grund = COALESCE(?, grund), taskz_id = COALESCE(?, taskz_id) WHERE id = ?",
        (entscheidung, grund, taskz, sid),
    )
    if cur.rowcount != 1:
        sys.exit(f"Unbekannte ID: {sid}")
    con.commit()


def stats(con):
    for q in [
        "SELECT COUNT(*) || ' Stellen, ' || COUNT(anzeige_text) || ' mit Text' FROM stellen",
        "SELECT COALESCE(entscheidung, '(nicht gezeigt)') || ': ' || COUNT(*) FROM stellen GROUP BY entscheidung",
        "SELECT einschaetzung || ': ' || COUNT(*) FROM bewertungen GROUP BY einschaetzung",
    ]:
        for (row,) in con.execute(q):
            print(row)


def selfcheck():
    con = connect(":memory:")
    add(con, [{"id": "x", "titel": "A", "anzeige_text": "t", "einschaetzung": "passt", "gelesen": True}])
    add(con, [{"id": "x", "titel": None, "einschaetzung": "grenzfall"}])
    add(con, [{"id": "y", "duplikat_von": "x", "einschaetzung": "passt"}])
    assert con.execute("SELECT duplikat_von FROM stellen WHERE id = 'y'").fetchone() == ("x",)
    assert con.execute("SELECT titel, anzeige_text FROM stellen").fetchone() == ("A", "t")
    assert con.execute("SELECT COUNT(*) FROM bewertungen WHERE stelle_id = 'x'").fetchone() == (2,)
    decide(con, "x", "bewerben", taskz=5)
    assert con.execute("SELECT entscheidung, taskz_id FROM stellen WHERE id = 'x'").fetchone() == ("bewerben", 5)


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("add")
    d = sub.add_parser("entscheidung")
    d.add_argument("id")
    d.add_argument("wert", choices=["bewerben", "vormerken", "nichts"])
    d.add_argument("--grund")
    d.add_argument("--taskz", type=int)
    sub.add_parser("stats")
    sub.add_parser("selfcheck")
    a = ap.parse_args()
    if a.cmd == "selfcheck":
        selfcheck()
        print("ok")
        return
    con = connect()
    if a.cmd == "add":
        add(con, json.load(sys.stdin))
    elif a.cmd == "entscheidung":
        decide(con, a.id, a.wert, a.grund, a.taskz)
    stats(con)


if __name__ == "__main__":
    main()

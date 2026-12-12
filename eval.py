#!/usr/bin/env python3
"""Evaluate a rater's assessments in jobsuche.db against the user's decisions.

Usage:
  python3 eval.py [bewerter]      # default: claude-jobsuche
  python3 eval.py --selfcheck

DB path from env JOBSUCHE_DB (default ~/Bewerbungen/jobsuche/jobsuche.db).
Binary task "would apply": user decision bewerben/vormerken vs. nichts (vormerken = fine, just not prioritized).
Reports precision and recall for it, plus how many of the actual applications (bewerben) the rater found.
Only postings with stored ad text count: without it no rater can judge, so it is not a rater error.
Duplicates (same posting via another source, stellen.duplikat_von set) count once, as their original.
"""
import os
import pathlib
import sqlite3
import sys

DB_FILE = os.environ.get("JOBSUCHE_DB", str(pathlib.Path.home() / "Bewerbungen/jobsuche/jobsuche.db"))

# Agent labels that mean "would apply"; grenzfall, weg and ungelesen count as no.
RATER_YES = {"passt", "quereinstieg"}
USER_YES = {"bewerben", "vormerken"}

# Per posting: latest assessment with gelesen = 1, else latest overall. Same-day rows are ordered by rowid.
QUERY = """
SELECT s.id, s.firma, s.titel, s.entscheidung,
       (SELECT b.einschaetzung FROM bewertungen b
         WHERE b.stelle_id = s.id AND b.bewerter = ?
         ORDER BY b.gelesen DESC, b.datum DESC, b.rowid DESC LIMIT 1)
FROM stellen s
WHERE s.entscheidung IS NOT NULL AND s.anzeige_text IS NOT NULL AND s.duplikat_von IS NULL
  AND s.quelle IS NOT 'vermittlungsvorschlag'  -- VVs are always applied to, no free decision
"""


def evaluate(con, bewerter):
    rows = con.execute(QUERY, (bewerter,)).fetchall()
    r = {"n": len(rows), "tp": 0, "fp": 0, "fn": 0, "ungelesen": 0, "fehlt": 0, "fehler": [],
         "bewerben": 0, "bewerben_gefunden": 0}
    for sid, firma, titel, truth, label in rows:
        if label is None:
            r["fehlt"] += 1
            continue
        if label == "ungelesen":
            r["ungelesen"] += 1
        pred = label in RATER_YES
        actual = truth in USER_YES
        if truth == "bewerben":
            r["bewerben"] += 1
            r["bewerben_gefunden"] += pred
        if pred and actual:
            r["tp"] += 1
        elif pred:
            r["fp"] += 1
        elif actual:
            r["fn"] += 1
        if pred != actual:
            r["fehler"].append((sid, firma, titel, truth, label))
    r["precision"] = r["tp"] / (r["tp"] + r["fp"]) if r["tp"] + r["fp"] else None
    r["recall"] = r["tp"] / (r["tp"] + r["fn"]) if r["tp"] + r["fn"] else None
    return r


def fmt(x):
    return "–" if x is None else f"{x:.0%}"


def report(r, bewerter):
    print(f"Bewerter: {bewerter}")
    print(f"Stellen mit Entscheidung und Text: {r['n']} (davon ohne Bewertung: {r['fehlt']}, ungelesen: {r['ungelesen']})")
    print(f"würde sich bewerben – TP {r['tp']}, FP {r['fp']}, FN {r['fn']}")
    print(f"Precision {fmt(r['precision'])}, Recall {fmt(r['recall'])}")
    print(f"Tatsächliche Bewerbungen gefunden: {r['bewerben_gefunden']} von {r['bewerben']}")
    if r["fehler"]:
        print("\nFehler (Entscheidung / Einschätzung):")
        for sid, firma, titel, truth, label in r["fehler"]:
            print(f"  {truth:9} / {label:12} {firma} – {titel}  [{sid}]")


def selfcheck():
    con = sqlite3.connect(":memory:")
    con.executescript("""
        CREATE TABLE stellen (id TEXT, firma TEXT, titel TEXT, entscheidung TEXT, anzeige_text TEXT, duplikat_von TEXT);
        CREATE TABLE bewertungen (stelle_id TEXT, datum TEXT, bewerter TEXT, einschaetzung TEXT, gelesen INT);
        INSERT INTO stellen VALUES ('a','F','T','bewerben','t',NULL), ('b','F','T','nichts','t',NULL),
                                   ('c','F','T','bewerben','t',NULL), ('d','F','T',NULL,'t',NULL), ('e','F','T','nichts','t',NULL),
                                   ('f','F','T','bewerben',NULL,NULL),  -- f: no text -> excluded
                                   ('g','F','T','bewerben','t','a'),    -- g: duplicate of a -> excluded
                                   ('h','F','T','vormerken','t',NULL),  -- h: vormerken counts as yes
                                   ('v','F','T','bewerben','t',NULL);   -- v: VV -> excluded
        ALTER TABLE stellen ADD COLUMN quelle TEXT;
        UPDATE stellen SET quelle = 'vermittlungsvorschlag' WHERE id = 'v';
        -- a: title-only 'weg' later overruled by read 'passt' -> TP
        INSERT INTO bewertungen VALUES ('a','2026-12-10','x','weg',0), ('a','2026-12-10','x','passt',1);
        INSERT INTO bewertungen VALUES ('b','2026-12-10','x','quereinstieg',1);  -- FP
        INSERT INTO bewertungen VALUES ('c','2026-12-10','x','ungelesen',0);     -- FN
        INSERT INTO bewertungen VALUES ('d','2026-12-10','x','passt',1);         -- no decision: ignored
        INSERT INTO bewertungen VALUES ('g','2026-12-10','x','passt',1);         -- duplicate: would be a second TP
        INSERT INTO bewertungen VALUES ('h','2026-12-10','x','quereinstieg',1);  -- TP, but not an application
    """)  # e: no assessment -> fehlt
    r = evaluate(con, "x")
    assert (r["n"], r["tp"], r["fp"], r["fn"], r["ungelesen"], r["fehlt"]) == (5, 2, 1, 1, 1, 1), r
    assert (r["bewerben"], r["bewerben_gefunden"]) == (2, 1)
    assert r["precision"] == 2 / 3 and r["recall"] == 2 / 3


def main():
    if sys.argv[1:] == ["--selfcheck"]:
        selfcheck()
        print("ok")
        return
    bewerter = sys.argv[1] if len(sys.argv) > 1 else "claude-jobsuche"
    con = sqlite3.connect(f"file:{DB_FILE}?mode=ro", uri=True)
    report(evaluate(con, bewerter), bewerter)


if __name__ == "__main__":
    main()

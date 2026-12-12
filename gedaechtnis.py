#!/usr/bin/env python3
"""Memory of past decisions for the job agent (RAG): embeds ad texts and finds the decided
postings most similar to a given one.

Embeddings come from an OpenAI-compatible /embeddings endpoint and are stored in table embeddings as float32 bytes:
  EMBED_MODELL     default baai/bge-m3
  EMBED_BASE_URL   default LLM_BASE_URL (e.g. OpenRouter); local Ollama: http://127.0.0.1:11434/v1 with EMBED_MODELL=bge-m3
  EMBED_API_KEY    default LLM_API_KEY
Vectors are stored per model name, so changing EMBED_MODELL re-embeds everything on the next run.
EMBED_DARSTELLUNG picks the representation: anforderungen (default, built here) or normalisiert
(LLM summaries, so far only from an experiment; this module cannot build them).

Usage:
  python3 gedaechtnis.py index        # embed all postings with text that have no vector yet
  python3 gedaechtnis.py <stelle_id>  # show the most similar decided postings
  python3 gedaechtnis.py --selfcheck
"""
import array
import json
import math
import os
import pathlib
import re
import sqlite3
import sys
import urllib.request

# Default: only tasks and profile; with the full text, same-company boilerplate dominated (one insurer's neighbours 0.81-0.89 vs 0.62).
DARSTELLUNG = os.environ.get("EMBED_DARSTELLUNG", "anforderungen")
_START = re.compile(r"(deine|ihre|your)?\s*aufgaben|was dich erwartet|deine rolle|tätigkeit|responsibilities|your role"
                    r"|(dein|ihr|your)\s*profil|was du mitbringst|das bringst du mit|anforderungen|qualifikation"
                    r"|requirements|what you bring", re.I)
_ENDE = re.compile(r"wir bieten|das bieten wir|was wir (dir |ihnen )?bieten|unser angebot|benefits|what we offer"
                   r"|über uns|about us|deine vorteile|ihre vorteile", re.I)
ENTSCHEIDUNG_TEXT = {"bewerben": "beworben", "vormerken": "okay, nur nicht priorisiert", "nichts": "abgelehnt"}


def modell():
    return os.environ.get("EMBED_MODELL", "baai/bge-m3")


def base_url():
    return (os.environ.get("EMBED_BASE_URL") or os.environ["LLM_BASE_URL"]).rstrip("/")


def api_key():
    return os.environ.get("EMBED_API_KEY") or os.environ.get("LLM_API_KEY", "")


def embed(texte):
    req = urllib.request.Request(base_url() + "/embeddings", data=json.dumps({"model": modell(), "input": texte}).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key()}"})
    with urllib.request.urlopen(req, timeout=600) as resp:
        return [d["embedding"] for d in sorted(json.load(resp)["data"], key=lambda d: d["index"])]


def text_fuer(titel, anzeige_text):
    """Title plus the ad from the first task/profile heading up to the offer/company part.
    shortcut: heading regex finds a start in ~45 of 64 ads; the rest falls back to the full text."""
    start = _START.search(anzeige_text)
    if not start:
        return f"{titel}\n\n{anzeige_text}"
    ende = _ENDE.search(anzeige_text, start.end())
    return f"{titel}\n\n{anzeige_text[start.start():ende.start() if ende else None]}"


def indexieren(con, embed=embed, batch=8):
    """Embed every posting with ad text that has no vector for the current model yet; returns the count."""
    if DARSTELLUNG == "normalisiert":
        return 0  # shortcut: summaries exist only from the experiment; build a pipeline if this variant wins the eval
    rows = con.execute(
        "SELECT id, titel, anzeige_text FROM stellen s WHERE anzeige_text IS NOT NULL AND NOT EXISTS ("
        " SELECT 1 FROM embeddings e WHERE e.stelle_id = s.id AND e.modell = ? AND e.darstellung = ?)",
        (modell(), DARSTELLUNG)).fetchall()
    for i in range(0, len(rows), batch):
        teil = rows[i:i + batch]
        for (sid, _, _), v in zip(teil, embed([text_fuer(t, a) for _, t, a in teil])):
            con.execute("INSERT INTO embeddings VALUES (?, ?, ?, ?)",
                        (sid, modell(), DARSTELLUNG, array.array("f", v).tobytes()))
        con.commit()
    return len(rows)


def _vektor(blob):
    v = array.array("f")
    v.frombytes(blob)
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def aehnliche(con, stelle_id, k=3):
    """The k decided postings most similar to stelle_id, as (score, firma, titel, entscheidung, grund).
    Never returns the posting itself or another copy of it (duplikat_von), so the eval cannot look up
    its own answer. shortcut: no time filter (no decision timestamps yet), so for old eval cases
    later decisions can be neighbours; new postings are assessed before any later decision exists."""
    q = con.execute("SELECT vektor FROM embeddings WHERE stelle_id = ? AND modell = ? AND darstellung = ?",
                    (stelle_id, modell(), DARSTELLUNG)).fetchone()
    if not q:
        return []
    (wurzel,) = con.execute("SELECT COALESCE(duplikat_von, id) FROM stellen WHERE id = ?", (stelle_id,)).fetchone()
    qv = _vektor(q[0])
    treffer = []
    for firma, titel, entscheidung, grund, blob in con.execute(
            "SELECT s.firma, s.titel, s.entscheidung, s.grund, e.vektor FROM stellen s"
            " JOIN embeddings e ON e.stelle_id = s.id AND e.modell = ? AND e.darstellung = ?"
            " WHERE s.entscheidung IS NOT NULL AND s.duplikat_von IS NULL AND s.id != ?"
            " AND s.quelle IS NOT 'vermittlungsvorschlag'",  # VVs are no free decision
            (modell(), DARSTELLUNG, wurzel)):
        score = sum(a * b for a, b in zip(qv, _vektor(blob)))
        treffer.append((score, firma, titel, entscheidung, grund))
    return sorted(treffer, reverse=True)[:k]


def als_text(treffer):
    if not treffer:
        return "Keine früheren Entscheidungen zu ähnlichen Stellen vorhanden."
    return "\n".join(
        f"- {firma} – {titel} (Ähnlichkeit {score:.2f}): {ENTSCHEIDUNG_TEXT.get(e, e)}"
        + (f", Grund: {grund}" if grund else "")
        for score, firma, titel, e, grund in treffer)


def selfcheck():
    con = sqlite3.connect(":memory:")
    con.executescript("""
        CREATE TABLE stellen (id TEXT, firma TEXT, titel TEXT, anzeige_text TEXT, entscheidung TEXT,
                              grund TEXT, duplikat_von TEXT);
        CREATE TABLE embeddings (stelle_id TEXT, modell TEXT, darstellung TEXT, vektor BLOB);
        INSERT INTO stellen VALUES
          ('q',   'A', 'Java Backend',  'java',     'bewerben', NULL, NULL),     -- query (decided: eval case)
          ('dup', 'A', 'Java Backend',  'java',     'bewerben', NULL, 'q'),      -- copy of q: never returned
          ('j',   'B', 'Java Dev',      'java2',    'vormerken', NULL, NULL),    -- closest real neighbour
          ('f',   'C', 'Angular',       'frontend', 'nichts', 'nur Frontend', NULL),
          ('o',   'D', 'Java offen',    'java3',    NULL, NULL, NULL),           -- undecided: not returned
          ('x',   'E', 'ohne Text',     NULL,       'nichts', 'x', NULL),        -- no text: no vector
          ('v',   'V', 'Java VV',       'java4',    'bewerben', NULL, NULL);     -- VV: closest, but no free decision
        ALTER TABLE stellen ADD COLUMN quelle TEXT;
        UPDATE stellen SET quelle = 'vermittlungsvorschlag' WHERE id = 'v';
    """)
    vecs = {"java": [1, 0], "java2": [0.9, 0.1], "java3": [1, 0], "java4": [1, 0], "frontend": [0, 1]}
    fake = lambda texte: [vecs[t.split("\n\n", 1)[1]] for t in texte]
    t = text_fuer("T", "Wir sind toll. Deine Aufgaben: Java. Dein Profil: Spring. Wir bieten: Obst.")
    assert t == "T\n\nDeine Aufgaben: Java. Dein Profil: Spring. ", t
    assert text_fuer("T", "nur Fließtext") == "T\n\nnur Fließtext"
    assert indexieren(con, embed=fake, batch=2) == 6
    assert indexieren(con, embed=fake) == 0  # idempotent
    t = aehnliche(con, "q")
    assert [x[1] for x in t] == ["B", "C"], t
    assert aehnliche(con, "dup")[0][1] == "B"  # a duplicate does not find its original either
    assert aehnliche(con, "x") == []
    assert "abgelehnt, Grund: nur Frontend" in als_text(t)


def main():
    if sys.argv[1:] == ["--selfcheck"]:
        selfcheck()
        print("ok")
        return
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    con = sqlite3.connect(os.environ.get("JOBSUCHE_DB", pathlib.Path.home() / "Bewerbungen/jobsuche/jobsuche.db"))
    if sys.argv[1] == "index":
        print(f"{indexieren(con)} Stellen eingebettet ({modell()}, {DARSTELLUNG})")
    else:
        print(als_text(aehnliche(con, sys.argv[1], k=5)))


if __name__ == "__main__":
    main()

"""Import placement offers (Vermittlungsvorschläge, VV) of the Bundesagentur für Arbeit from PDFs.

The user prints a VV page from the BA portal as PDF into ~/Bewerbungen/jobsuche/eingang/; a systemd path unit
(job-agent-vv.path) runs this script. VVs are always applied to, so each one is stored with entscheidung
'bewerben' and quelle 'vermittlungsvorschlag' (kept out of evals and the agent's memory: not a free decision),
gets a Taskz task (if TASKZ_URL is set) with the PDF attached and the label Vermittlungsvorschlag and the PDF moves to ~/Bewerbungen/. Other PDFs in eingang/ (e.g. Indeed
postings for the /jobsuche skill) are left alone.

Run:        uv run --project langchain-variante python vv.py
Self-check: uv run --project langchain-variante python vv.py --selfcheck
"""
import datetime
import os
import pathlib
import re
import sqlite3
import subprocess
import sys

import agent
import taskz

DB_FILE = pathlib.Path(os.environ.get("JOBSUCHE_DB", pathlib.Path.home() / "Bewerbungen/jobsuche/jobsuche.db"))
EINGANG = DB_FILE.parent / "eingang"
HAUPTORDNER = DB_FILE.parent.parent  # posting PDFs of applications live here (as before)
QUELLE = "vermittlungsvorschlag"

KOPF = re.compile(r"^\d\d\.\d\d\.\d\d, \d\d:\d\d\s+(.+?) - Bundesagentur für Arbeit\s*$")  # browser print header
VV_URL = re.compile(r"(https://web\.arbeitsagentur\.de/\S*vermittlungsvorschlaege\S*vv=(\S+-VV))")


def lesen(text):
    """Fields of a VV printout (pdftotext -layout), or None if the text is no VV."""
    text = re.sub(r"[\ue000-\uf8ff]", "", text)  # icon-font glyphs of the BA page (e.g. before each Arbeitsort)
    url = VV_URL.search(text)
    if not url:
        return None
    zeilen = text.splitlines()
    titel = next((m.group(1) for z in zeilen if (m := KOPF.match(z))), None)
    i = next((i for i, z in enumerate(zeilen) if z.strip() == "Informationen zur Bewerbung"), None)
    firma = zeilen[i + 1].strip() if i is not None and i + 1 < len(zeilen) else None
    orte = []
    j = next((j for j, z in enumerate(zeilen) if re.fullmatch(r"\s*Arbeitsorte?\s*", z)), None)
    if j is not None:
        for z in zeilen[j + 1:]:
            if not z.strip():
                break
            plz = re.search(r"\d{5} ([^,]+)", z)  # "Musterstraße 1, 90402 Nürnberg, Mittelfranken" -> Nürnberg
            orte.append(plz.group(1).strip() if plz else z.strip())
    ref = re.search(r"Referenz-Nr\.:\s*(\S+)", text)
    # Without the per-page header and footer, the text reads like any other posting for agent and cover letter.
    # The cover-letter analysis needs to know it is a VV (rule: don't mention the BA in the letter).
    anzeige = "Vermittlungsvorschlag der Bundesagentur für Arbeit\n\n" + "\n".join(
        z for z in zeilen if not KOPF.match(z) and not VV_URL.search(z)).strip()
    return {"id": ref.group(1) if ref else f"vv:{url.group(2)}", "url": url.group(1), "titel": titel,
            "firma": firma, "ort": "; ".join(orte) or None, "anzeige_text": anzeige}


def speichern(con, s):
    """Store the VV as decided 'bewerben' (also for a posting already known from the BA search); returns taskz_id."""
    con.execute("INSERT OR IGNORE INTO stellen (id, gesehen_am) VALUES (?, ?)", (s["id"], datetime.date.today().isoformat()))
    con.execute("UPDATE stellen SET quelle = ?, url = ?, firma = COALESCE(?, firma), titel = COALESCE(?, titel),"
                " ort = COALESCE(?, ort), anzeige_text = ? WHERE id = ?",
                (QUELLE, s["url"], s["firma"], s["titel"], s["ort"], s["anzeige_text"], s["id"]))
    con.execute("UPDATE stellen SET entscheidung = 'bewerben' WHERE id = ? OR duplikat_von = ?", (s["id"], s["id"]))
    con.commit()
    return con.execute("SELECT taskz_id FROM stellen WHERE id = ?", (s["id"],)).fetchone()[0]


def verarbeiten(pdf, con):
    text = subprocess.run(["pdftotext", "-layout", str(pdf), "-"], capture_output=True, text=True, check=True).stdout
    s = lesen(text)
    if not s:
        print(f"{pdf.name}: kein Vermittlungsvorschlag, bleibt liegen")
        return
    if not (s["titel"] and s["firma"]):
        print(f"{pdf.name}: Titel oder Firma nicht gefunden, bleibt liegen", file=sys.stderr)
        return
    ziel = HAUPTORDNER / pdf.name
    if ziel.exists():
        print(f"{pdf.name}: {ziel} gibt es schon, bleibt liegen", file=sys.stderr)
        return
    task_id = speichern(con, s)
    print(f"{pdf.name}: {s['id']} ({s['firma']} – {s['titel']}) als 'bewerben' gespeichert")
    if taskz.aktiv():
        try:
            with taskz.client() as c:
                if not task_id:
                    task_id = taskz.anlegen(c, {**s, "quelle": "Vermittlungsvorschlag der BA"})
                    con.execute("UPDATE stellen SET taskz_id = ? WHERE id = ?", (task_id, s["id"]))
                    con.commit()
                taskz.ausschreibung(c, task_id, pdf)
                taskz.label(c, task_id, taskz.VERMITTLUNGSVORSCHLAG)
            print(f"{pdf.name}: Taskz-Task #{task_id} mit PDF und Label")
        except Exception as e:  # without taskz_id the /jobsuche skill creates the task later, as for UI decisions
            print(f"{pdf.name}: Taskz fehlgeschlagen ({type(e).__name__})", file=sys.stderr)
    with (DB_FILE.parent / "gesehen.txt").open("a+") as f:
        f.seek(0)
        if s["id"] not in f.read().split():
            f.write(s["id"] + "\n")
    pdf.rename(ziel)


def selfcheck():
    text = """12.12.26, 19:43                              Softwareentwickler Java (m/w/d) - Bundesagentur für Arbeit

   Softwareentwickler Java
   Wir suchen Java.

   Arbeitsorte
    \uf14b Frankfurt am Main
    Musterstraße 1, 90402 Nürnberg, Mittelfranken

   Informationen zur Bewerbung
   Beispiel GmbH
   Referenz-Nr.: 10000-1234567890-S
https://web.arbeitsagentur.de/vermittlung/vras-ui/pd/vermittlungsvorschlaege-auflisten?vv=10000-123456789012-VV          1/3
"""
    s = lesen(text)
    assert s["id"] == "10000-1234567890-S" and s["firma"] == "Beispiel GmbH", s
    assert s["titel"] == "Softwareentwickler Java (m/w/d)" and s["ort"] == "Frankfurt am Main; Nürnberg", s
    assert s["url"].endswith("vv=10000-123456789012-VV") and s["anzeige_text"].count("Bundesagentur") == 1
    assert "vras-ui" not in s["anzeige_text"] and "Wir suchen Java." in s["anzeige_text"]
    assert lesen("Indeed-Anzeige ohne VV-Link") is None
    assert lesen(text.replace("Referenz-Nr.: 10000-1234567890-S", ""))["id"] == "vv:10000-123456789012-VV"

    con = sqlite3.connect(":memory:")
    con.executescript("""
        CREATE TABLE stellen (id TEXT PRIMARY KEY, quelle TEXT, url TEXT, firma TEXT, titel TEXT, ort TEXT,
                              gesehen_am TEXT, anzeige_text TEXT, entscheidung TEXT, taskz_id INT, duplikat_von TEXT);
        INSERT INTO stellen (id, quelle, firma, titel, ort, entscheidung, taskz_id) VALUES
            ('10000-1234567890-S', 'ba', 'Beispiel', 'Alt', 'Nürnberg', 'nichts', 5);
        INSERT INTO stellen (id, duplikat_von) VALUES ('mail:x', '10000-1234567890-S');
    """)
    assert speichern(con, s) == 5  # known posting: existing task is reused
    assert con.execute("SELECT quelle, entscheidung, titel FROM stellen WHERE id = ?", (s["id"],)).fetchone() == (
        QUELLE, "bewerben", s["titel"])
    assert con.execute("SELECT entscheidung FROM stellen WHERE id = 'mail:x'").fetchone() == ("bewerben",)
    neu = {**s, "id": "vv:1", "ort": None}
    assert speichern(con, neu) is None
    assert con.execute("SELECT quelle, entscheidung FROM stellen WHERE id = 'vv:1'").fetchone() == (QUELLE, "bewerben")


def main():
    if "--selfcheck" in sys.argv:
        selfcheck()
        print("ok")
        return
    agent.load_env()  # TASKZ_URL; the systemd unit passes no environment
    with sqlite3.connect(DB_FILE) as con:
        for pdf in sorted(EINGANG.glob("*.pdf")):
            try:
                verarbeiten(pdf, con)
            except Exception as e:  # one broken PDF must not block the others
                print(f"{pdf.name}: {type(e).__name__}: {e}", file=sys.stderr)


if __name__ == "__main__":
    main()

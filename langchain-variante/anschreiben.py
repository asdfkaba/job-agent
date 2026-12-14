"""Cover-letter workflow as a LangGraph graph with human-in-the-loop pauses.

copy template -> analyse -> [pause: your answers] -> draft -> [pause: feedback or approval] -> main.tex + build.sh
State is checkpointed in ../anschreiben.db (thread id = stelle id), so a run can pause for days.
Taskz (task, attachments, checklist, "Abgeschickt") is handled by server.py via ../taskz.py.

Terminal usage (from this folder):
  uv run python anschreiben.py start <stelle_id> [--modell M]
  uv run python anschreiben.py antworten <stelle_id> "<text>" [--modell M]
  uv run python anschreiben.py ueberarbeiten <stelle_id> "<wunsch>" [--modell M]
  uv run python anschreiben.py freigeben <stelle_id>
  uv run python anschreiben.py weiter <stelle_id> [--modell M]   # retry a step that failed (e.g. API error)
  uv run python anschreiben.py zeigen <stelle_id>
  uv run python anschreiben.py --selfcheck
Personal rules: ../anschreiben-regeln.md (see ../anschreiben-regeln.example.md).
Model: LLM_BASE_URL/LLM_API_KEY from ../.env (data retention per OpenRouter account settings);\nANSCHREIBEN_MODEL (else LLM_MODEL) is the default model.
"""
import argparse
import os
import pathlib
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from typing import Literal, TypedDict

from langchain_openai import ChatOpenAI
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import BaseModel, Field

HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
import agent as eigen  # noqa: E402  (env loading, CV text without personal data)

# Letter body that fits one page with the template (real drafts with 4 paragraphs: ~1500 chars still fit).
ZEICHEN = 1400

REGELN = """Du schreibst Anschreiben für einen Bewerber (Softwareentwickler).
Regeln:
- Nur Fakten aus dem Lebenslauf oder aus den Antworten des Bewerbers verwenden, nichts erfinden.
  Fehlt etwas Konkretes, setze ein sichtbares [TODO: ...] statt etwas zu erfinden.
- Ansprechpartner aus der Anzeige verwenden, sonst „Sehr geehrte Damen und Herren,“.
- Ist die Anzeige ein Vermittlungsvorschlag der Bundesagentur für Arbeit, die BA im Anschreiben nicht erwähnen.
- Kurz und konkret: 3-4 Absätze, Brieftext insgesamt 900-{ZEICHEN} Zeichen inklusive Leerzeichen (muss auf eine Seite
  passen; lieber ein Argument weniger als zu lang), keine Floskeln.
- Kein Lebenslauf in Fließtext: keine Aufzählungen von Technologien und keine Kenntnisstufen aus dem Lebenslauf
  („fundierte Kenntnisse in …“, „gute Kenntnisse in …“, „vertraut mit …“). Stattdessen 2-3 Erfahrungen auswählen,
  die zu den wichtigsten Anforderungen passen, und zeigen, was der Bewerber dort konkret gemacht hat; die Technik
  steckt dann im Satz („die REST-Schnittstelle mit Spring Boot gebaut und mit Tests abgesichert“).
- Nichts aufwerten: Formulierungen aus dem Lebenslauf nicht zuspitzen (aus „Code-Reviews“ wird nicht
  „Verantwortung für die Codequalität des Teams“), keine Verallgemeinerungen wie „stets“ oder „immer“, und aus einer
  Nebentätigkeit keinen Schwerpunkt machen.
- Behauptungen belegen: Statt „passt gut zu Ihrer Stelle“ oder „ich arbeite mich schnell ein“ das Beispiel nennen,
  das es zeigt. Lücken kurz und sachlich benennen und, wenn möglich, mit einem Beleg fürs Einarbeiten verbinden.
- Ein konkreter Bezug zur Firma oder ihrem Produkt aus der Anzeige, keine allgemeine Begeisterung.
- Keine Grußformel, keinen Namen und keine Unterschrift schreiben; die stehen in der Vorlage.
- Die Anrede endet mit Komma, daher beginnt der erste Absatz klein (z. B. „seit drei Jahren …“, „mit Interesse …“);
  groß bleiben nur Substantive und die Höflichkeitsform (Sie, Ihr). Alle weiteren Absätze beginnen normal groß.
- Nicht über den Lebenslauf sprechen („ist in meinem Lebenslauf nicht belegt“): Der Brief ist an die Firma
  gerichtet, eine Lücke heißt dort „damit habe ich noch nicht gearbeitet“.""".replace("{ZEICHEN}", str(ZEICHEN))


class Analyse(BaseModel):
    anforderungen: list[str] = Field(description="die wichtigsten Anforderungen der Anzeige")
    passt: list[str] = Field(description="was aus dem Lebenslauf dazu passt")
    luecken: list[str] = Field(description="Anforderungen ohne Beleg im Lebenslauf")
    vermittlungsvorschlag: bool = Field(description="Anzeige ist ein Vermittlungsvorschlag der BA")
    fragen: list[str] = Field(description="1-4 Fragen an den Bewerber, z. B. Motivation, konkrete Beispiele, Umgang mit Lücken, "
                                          "Du oder Sie; nur, was Lebenslauf und frühere Antworten nicht klären")


class Entwurf(BaseModel):
    empfaenger: list[str] = Field(description="Adresszeilen: Firma, ggf. Abteilung/Person, Straße, PLZ Ort. "
                                              "Steht die Adresse nicht in der Anzeige: [TODO: Straße] und [TODO: PLZ Ort] "
                                              "als eigene Zeilen, nie nur den Firmennamen")
    betreff: str
    anrede: str = Field(description="z. B. „Sehr geehrte Frau Müller,“")
    absaetze: list[str]
    anmerkung: str = Field("", description="An den Bewerber, nicht Teil des Briefs: kurz, was du geändert hast, "
                                           "Antworten auf seine Fragen, Bedenken. Leer, wenn es nichts zu sagen gibt.")


class Adresse(BaseModel):
    zeilen: list[str] = Field(description="Postanschrift für die Bewerbung: Firma, ggf. Abteilung, Straße Hausnummer, "
                                          "PLZ Ort; das Land nur bei Adressen außerhalb Deutschlands")
    quelle: str = Field(description="URL der Seite, auf der die Adresse steht (Impressum, Kontakt, Karriereseite)")
    hinweis: str = Field("", description="Unsicherheiten, z. B. nur die Zentrale gefunden statt des Standorts; sonst leer")


class Mail(BaseModel):
    betreff: str
    text: str = Field(description="von der Anrede bis einschließlich Grußformel, ohne Namen")


MAIL_REGELN = """Du schreibst die kurze E-Mail, mit der ein Bewerber seine Bewerbung verschickt.
- Anschreiben, Lebenslauf und Zeugnis hängen zusammen als eine PDF-Bewerbungsmappe an. Die Mail verweist darauf und
  wiederholt das Anschreiben nicht: 2-4 Sätze.
- Anrede und Form (Du/Sie) wie im Anschreiben, solange der Bewerber nichts anderes wünscht.
- Verlangt die Anzeige etwas für die Mail (Kennziffer im Betreff, Gehaltsvorstellung, Eintrittstermin), aufnehmen,
  wenn es im Anschreiben oder in den Antworten des Bewerbers steht; sonst sichtbar [TODO: ...] setzen.
- Ist die Anzeige ein Vermittlungsvorschlag der Bundesagentur für Arbeit, die BA nicht erwähnen.
- Mit einer Grußformel enden, ohne Namen; den Namen setzt das Programm darunter.
- Keine Floskeln wie „Ich hoffe, diese Mail erreicht Sie gut“, keine übertriebenen Formulierungen.
- Nichts wiederholen, was schon im Anschreiben steht (z. B. Verfügbarkeit oder Eintrittstermin), außer die Anzeige
  verlangt es ausdrücklich in der Mail.
- Keine typischen KI-Merkmale: keine Gedankenstriche (– oder —) als Satzzeichen, stattdessen Punkt, Komma oder
  Doppelpunkt; kein „nicht nur …, sondern auch …“, keine Wörter wie „Leidenschaft“, „spannend“, „begeistert“.
- Wünsche des Bewerbers haben Vorrang vor allen Regeln hier (z. B. Du statt Sie: dann auch Anrede und Gruß anpassen)."""


class Zustand(TypedDict, total=False):
    stelle_id: str
    ordner: str
    modell: str
    analyse: dict
    antworten: str
    entwuerfe: list[dict]  # every draft with the model that wrote it and its cost
    kosten: list[dict]  # every model call: schritt, modell, usd
    wunsch: str
    neu: bool  # next draft from scratch, without the previous one
    freigegeben: bool
    pdf: str
    dateien: list[str]  # single PDFs in <ordner>/einreichen/
    mail: dict  # cover mail for applications by e-mail (betreff, text, modell, usd); written after "fertig"


def llm(modell):
    # Data retention (ZDR) is set in the OpenRouter account's privacy settings, not per request: a request flag
    # could only tighten them, so models the user deliberately allowed there would still fail.
    # Without a cap the full context (131k) is reserved per request; OpenRouter checks credits against it.
    return ChatOpenAI(model=modell, api_key=os.environ["LLM_API_KEY"], base_url=os.environ["LLM_BASE_URL"],
                      max_tokens=8000)


def strukturiert(modell, schema, messages, extra_body=None):
    """Structured answer plus its cost in USD (OpenRouter reports it per request; 0 elsewhere)."""
    # tool_choice "auto": some models (e.g. Claude Opus 5.5) reject a forced tool call, so the prompt asks for it instead.
    (rolle, system), *rest = messages
    messages = [(rolle, f"{system}\n\nGib das Ergebnis ausschließlich über das Tool {schema.__name__} ab."), *rest]
    kwargs = {"extra_body": extra_body} if extra_body else {}  # e.g. OpenRouter's web search plugin
    raw = llm(modell).bind_tools([schema], tool_choice="auto", **kwargs).invoke(messages)
    aufrufe = [c for c in raw.tool_calls if c["name"] == schema.__name__]
    if not aufrufe:  # the model answered in plain text
        raise RuntimeError(f"{modell} hat kein strukturiertes Ergebnis geliefert; erneut versuchen oder anderes Modell wählen")
    usd = (raw.response_metadata.get("token_usage") or {}).get("cost") or 0.0
    return schema(**aufrufe[0]["args"]), usd


def tex(s):
    """Escape LaTeX special characters in model output."""
    s = s.replace("\\", "\0")  # placeholder, so the braces of \textbackslash{} are not escaped below
    s = re.sub(r"([&%$#_{}])", r"\\\1", s).replace("~", r"\textasciitilde{}").replace("^", r"\^{}")
    return s.replace("[", "{[}").replace("\0", r"\textbackslash{}")  # after "\\" a "[" would be read as a spacing argument like \\[2pt]


def main_tex(vorlage, e):
    """Fill subject, recipient, opening and body into the template letter; preamble, closing and PS stay."""
    s = re.sub(r"\\setkomavar\{subject\}\{.*?\}", lambda _: rf"\setkomavar{{subject}}{{{tex(e['betreff'])}}}", vorlage, count=1)
    s = re.sub(r"\\begin\{letter\}\{.*?\}\n", lambda _: "\\begin{letter}{\n" + "\\\\\n".join(map(tex, e["empfaenger"])) + "}\n",
               s, count=1, flags=re.S)
    body = f"\\opening{{{tex(e['anrede'])}}}\n\n" + "\n\n".join(map(tex, e["absaetze"])) + "\n\n\\closing"
    s, n = re.subn(r"\\opening\{.*?\}.*?\\closing", lambda _: body, s, count=1, flags=re.S)
    assert n == 1, "template main.tex has no \\opening ... \\closing"
    return s


def name_aus(mappe):
    """Applicant name from the combined PDF's file name, as build.sh writes it (bewerbungsmappe_vor_nach.pdf)."""
    return [w.capitalize() for w in pathlib.Path(mappe).stem.removeprefix("bewerbungsmappe_").split("_")]


def fruehere_antworten(saver, con, ausser):
    """(firma, fragen, antwort) of every other application whose questions were answered, newest first."""
    # shortcut: reads all checkpoints of all threads; fine for dozens of applications, index the answers if it gets slow.
    gesehen, paare = {ausser}, []
    for cp in saver.list(None):  # newest checkpoint first, so the first one per thread is its current state
        sid = cp.config["configurable"]["thread_id"]
        if sid in gesehen:
            continue
        gesehen.add(sid)
        v = cp.checkpoint["channel_values"]
        if v.get("analyse") and (v.get("antworten") or "").strip():
            firma = (con.execute("SELECT firma FROM stellen WHERE id = ?", (sid,)).fetchone() or ["?"])[0]
            paare.append((firma, v["analyse"]["fragen"], v["antworten"].strip()))
    return paare


def fruehere_text(paare):
    if not paare:
        return ""
    return ("Frühere Fragen und Antworten des Bewerbers aus anderen Bewerbungen. Allgemeine Fakten über ihn daraus "
            "nutzen, statt erneut zu fragen; Firmenspezifisches (z. B. Motivation für genau diese Firma) nicht übertragen.\n\n"
            + "\n\n".join(f"Bewerbung bei {firma}:\nFragen:\n" + "\n".join(f"- {f}" for f in fragen) + f"\nAntwort: {antwort}"
                          for firma, fragen, antwort in paare) + "\n\n")


def graph_bauen(con, bewerbungen, lebenslauf, regeln=REGELN, frueher=lambda stelle_id: ""):
    def stelle(sid):
        return con.execute("SELECT firma, titel, anzeige_text FROM stellen WHERE id = ?", (sid,)).fetchone()

    def ordner_anlegen(z: Zustand):
        firma, titel, _ = stelle(z["stelle_id"])
        slug = re.sub(r"[^a-z0-9]+", "-", f"{firma} {titel}".lower().translate(str.maketrans("äöüß", "aous")))
        ziel = bewerbungen / slug.strip("-")[:60].strip("-")
        shutil.copytree(bewerbungen / "template", ziel)  # fails if the folder exists: never overwrite a letter
        con.execute("UPDATE stellen SET bewerbung_ordner = ? WHERE id = ? OR duplikat_von = ?",
                    (ziel.name, z["stelle_id"], z["stelle_id"]))
        con.commit()
        return {"ordner": str(ziel)}

    def analysieren(z: Zustand):
        firma, titel, text = stelle(z["stelle_id"])
        a, usd = strukturiert(z["modell"], Analyse, [
            ("system", regeln),
            ("user", f"Lebenslauf:\n{lebenslauf}\n\n{frueher(z['stelle_id'])}Anzeige: {firma} – {titel}\n{text}\n\n"
                     "Analysiere die Passung und stelle die Fragen, die du für ein gutes Anschreiben noch brauchst. "
                     "Was Lebenslauf oder frühere Antworten schon beantworten, nicht erneut fragen.")])
        return {"analyse": a.model_dump(),
                "kosten": z.get("kosten", []) + [{"schritt": "analyse", "modell": z["modell"], "usd": usd}]}

    def fragen(z: Zustand):
        antwort = interrupt({"schritt": "fragen", "analyse": z["analyse"]})
        return {"antworten": antwort["text"], "modell": antwort.get("modell") or z["modell"]}

    def entwerfen(z: Zustand):
        firma, titel, text = stelle(z["stelle_id"])
        bisher = z.get("entwuerfe", [])
        brief = {k: v for k, v in bisher[-1]["entwurf"].items() if k != "anmerkung"} if bisher else None
        auftrag = (f"Bisheriger Entwurf:\n{brief}\n\nÄnderungswunsch oder Frage des Bewerbers: {z['wunsch']}\n"
                   "Ist es eine Frage, beantworte sie in anmerkung und ändere den Entwurf nur, wenn es nötig ist."
                   if bisher and not z.get("neu") else "Schreibe den Entwurf.")
        e, usd = strukturiert(z["modell"], Entwurf, [
            ("system", regeln),
            ("user", f"Lebenslauf:\n{lebenslauf}\n\n{frueher(z['stelle_id'])}Anzeige: {firma} – {titel}\n{text}\n\n"
                     f"Analyse: {z['analyse']}\n\nAntworten des Bewerbers: {z['antworten']}\n\n{auftrag}")])
        return {"entwuerfe": bisher + [{"modell": z["modell"], "usd": usd, "entwurf": e.model_dump()}],
                "kosten": z.get("kosten", []) + [{"schritt": "entwurf", "modell": z["modell"], "usd": usd}]}

    def pruefen(z: Zustand):
        antwort = interrupt({"schritt": "pruefen", "entwurf": z["entwuerfe"][-1]})
        neu = {}
        if antwort.get("entwurf"):  # edited by hand in the UI: becomes the latest draft
            # the UI sends the letter fields only; the model's note is no part of the letter
            von_hand = Entwurf(**{**antwort["entwurf"], "anmerkung": ""}).model_dump()
            if von_hand != {**z["entwuerfe"][-1]["entwurf"], "anmerkung": ""}:
                neu["entwuerfe"] = z["entwuerfe"] + [{"modell": "von Hand", "usd": 0.0, "entwurf": von_hand}]
        if antwort["aktion"] == "freigeben":
            return {**neu, "freigegeben": True}
        return {**neu, "freigegeben": False, "wunsch": antwort.get("text"), "neu": antwort["aktion"] == "neu",
                "modell": antwort.get("modell") or z["modell"]}

    def bauen(z: Zustand):
        ordner = pathlib.Path(z["ordner"])
        # Always fill the untouched template, so a retry after a failed build starts clean.
        vorlage = (bewerbungen / "template/anschreiben/main.tex").read_text(encoding="utf-8")
        (ordner / "anschreiben/main.tex").write_text(main_tex(vorlage, z["entwuerfe"][-1]["entwurf"]), encoding="utf-8")
        subprocess.run(["bash", "build.sh"], cwd=ordner, check=True, capture_output=True)
        mappe = next(ordner.glob("bewerbungsmappe_*.pdf"))
        # Single files for portals with separate uploads; names follow the combined PDF from build.sh.
        name = "_".join(name_aus(mappe))
        einreichen = ordner / "einreichen"
        einreichen.mkdir(exist_ok=True)
        dateien = []
        for quelle, art in [(mappe, "Bewerbungsmappe"), (ordner / "anschreiben/Anschreiben.pdf", "Anschreiben"),
                            (ordner / "ll/Lebenslauf.pdf", "Lebenslauf"), (ordner / "Abschlusszeugnis_de.pdf", "Zeugnis")]:
            ziel = einreichen / f"{art}_{name}.pdf"
            shutil.copyfile(quelle, ziel)
            dateien.append(str(ziel))
        return {"pdf": str(mappe), "dateien": dateien}

    g = StateGraph(Zustand)
    for name, f in [("ordner_anlegen", ordner_anlegen), ("analysieren", analysieren), ("fragen", fragen),
                    ("entwerfen", entwerfen), ("pruefen", pruefen), ("bauen", bauen)]:
        g.add_node(name, f)
    g.add_edge(START, "ordner_anlegen")
    g.add_edge("ordner_anlegen", "analysieren")
    g.add_edge("analysieren", "fragen")
    g.add_edge("fragen", "entwerfen")
    g.add_edge("entwerfen", "pruefen")
    g.add_conditional_edges("pruefen", lambda z: "bauen" if z["freigegeben"] else "entwerfen")
    g.add_edge("bauen", END)
    return g


def spalte_anlegen(con):
    if "bewerbung_ordner" not in {r[1] for r in con.execute("PRAGMA table_info(stellen)")}:
        con.execute("ALTER TABLE stellen ADD COLUMN bewerbung_ordner TEXT")  # folder under ~/Bewerbungen


def bewerbungen_dir():
    return pathlib.Path(os.environ.get("BEWERBUNGEN_DIR", pathlib.Path.home() / "Bewerbungen"))


def vorschau(bewerbungen, entwurf):
    """PDF of the letter alone and its page count, built in a temp copy of the template; nothing else changes."""
    with tempfile.TemporaryDirectory() as tmp:
        ordner = pathlib.Path(tmp) / "anschreiben"
        shutil.copytree(bewerbungen / "template/anschreiben", ordner)
        datei = ordner / "main.tex"
        datei.write_text(main_tex(datei.read_text(encoding="utf-8"), Entwurf(**entwurf).model_dump()), encoding="utf-8")
        subprocess.run(["lualatex", "-interaction=nonstopmode", "-halt-on-error", "--jobname=Anschreiben", "main.tex"],
                       cwd=ordner, check=True, capture_output=True, timeout=60)
        pdf = ordner / "Anschreiben.pdf"
        info = subprocess.run(["pdfinfo", str(pdf)], check=True, capture_output=True, text=True).stdout
        return pdf.read_bytes(), int(re.search(r"^Pages:\s+(\d+)", info, re.M).group(1))


def oeffnen(con):
    """Compiled graph with CV, personal rules and the persistent checkpointer (paths from ../.env or defaults)."""
    bewerbungen = bewerbungen_dir()
    lebenslauf = eigen.lebenslauf_text(bewerbungen / "template/ll/Lebenslauf.pdf")
    regeln = REGELN + "\n\n" + (HERE.parent / "anschreiben-regeln.md").read_text(encoding="utf-8")
    saver = SqliteSaver(sqlite3.connect(os.environ.get("ANSCHREIBEN_DB", str(HERE.parent / "anschreiben.db")),
                                        check_same_thread=False))
    frueher = lambda stelle_id: fruehere_text(fruehere_antworten(saver, con, stelle_id))  # noqa: E731
    return graph_bauen(con, bewerbungen, lebenslauf, regeln, frueher).compile(checkpointer=saver)


def standard_modell():
    return os.environ.get("ANSCHREIBEN_MODEL") or os.environ["LLM_MODEL"]


ERLAUBT = {"keiner": {"start"}, "fragen": {"antworten"}, "pruefen": {"ueberarbeiten", "neu", "freigeben"},
           "fehler": {"weiter"}, "fertig": {"zurueck"}}


class FalscherSchritt(ValueError):
    pass


def ausfuehren(graph, stelle_id, aktion, text=None, modell=None, entwurf=None):
    """One user action; the graph runs until its next pause (or raises, leaving the failed step to retry)."""
    cfg = {"configurable": {"thread_id": stelle_id}}
    schritt = zustand(graph, stelle_id)["schritt"]
    if aktion not in ERLAUBT[schritt]:  # e.g. a resume while a failed step waits would silently re-run that step
        raise FalscherSchritt(f"„{aktion}“ geht nicht im Schritt „{schritt}“")
    if aktion == "start":
        graph.invoke({"stelle_id": stelle_id, "modell": modell or standard_modell()}, cfg)
    elif aktion == "antworten":
        graph.invoke(Command(resume={"text": text, "modell": modell}), cfg)
    elif aktion == "ueberarbeiten":
        graph.invoke(Command(resume={"aktion": "ueberarbeiten", "text": text, "modell": modell, "entwurf": entwurf}), cfg)
    elif aktion == "neu":
        graph.invoke(Command(resume={"aktion": "neu", "modell": modell}), cfg)
    elif aktion == "freigeben":
        graph.invoke(Command(resume={"aktion": "freigeben", "entwurf": entwurf}), cfg)
    elif aktion == "zurueck":  # reopen the review of the last draft; approving again rebuilds and overwrites the PDFs
        graph.update_state(cfg, {"freigegeben": False}, as_node="entwerfen")
        graph.invoke(None, cfg)
    elif aktion == "weiter":
        if modell:
            graph.update_state(cfg, {"modell": modell})
        graph.invoke(None, cfg)  # re-runs the step that raised
    else:
        raise ValueError(aktion)


# OpenRouter web search with the Parallel engine, mode turbo: 0.1 US cent per search (Exa, the default: 0.7).
WEBSUCHE = {"plugins": [{"id": "web", "engine": "parallel", "mode": "turbo", "max_results": 5}]}


def adresse_suchen(firma, ort, anzeige, modell):
    """Postal address of the employer from a web search (the posting often has none); returns (Adresse, usd).
    shortcut: the cost is shown in the UI but not added to the run's kosten (update_state on a paused run could
    disturb the pending review); add it there if the dashboard must be exact."""
    return strukturiert(modell, Adresse, [
        ("system", "Du suchst die Postanschrift, an die eine schriftliche Bewerbung geht. Nimm die Adresse des "
                   "Standorts aus der Anzeige, wenn eine Quelle sie nennt; sonst die Anschrift aus dem Impressum der "
                   "Firma (Hauptsitz) und sag das im hinweis. Keine Zeile wie „Standort X“ ohne Straße. Erfinde "
                   "nichts: nur wenn auch das Impressum keine Anschrift liefert, [TODO: Straße] und [TODO: PLZ Ort]."),
        ("user", f"Gesucht: {firma} Impressum Anschrift (Standort {ort or 'unbekannt'})\n\n"
                 f"Anzeige (Auszug):\n{(anzeige or '')[:2000]}")],
        extra_body=WEBSUCHE)


def mail_schreiben(graph, stelle_id, anzeige, modell, wunsch=None, bisher=None):
    """Write (or, with wunsch and bisher, revise) the cover mail of a finished application and store it."""
    if zustand(graph, stelle_id)["schritt"] != "fertig":
        raise FalscherSchritt("Den Mailtext gibt es erst nach der Freigabe")
    cfg = {"configurable": {"thread_id": stelle_id}}
    v = graph.get_state(cfg).values
    name = " ".join(name_aus(v["pdf"]))  # added here: personal data stays out of the prompt
    if bisher:
        bisher = {**bisher, "text": bisher["text"].rstrip().removesuffix(name).rstrip()}
        auftrag = f"Bisherige Mail:\n{bisher}\n\nÄnderungswunsch des Bewerbers (unbedingt umsetzen): {wunsch or 'keiner, nur verbessern'}"
    else:
        auftrag = "Schreibe die Mail." + (f" Wunsch des Bewerbers: {wunsch}" if wunsch else "")
    m, usd = strukturiert(modell, Mail, [
        ("system", MAIL_REGELN),
        ("user", f"Anzeige:\n{anzeige}\n\nFreigegebenes Anschreiben: {v['entwuerfe'][-1]['entwurf']}\n\n"
                 f"Antworten des Bewerbers: {v.get('antworten', '')}\n\n{auftrag}")])
    mail = {"betreff": m.betreff, "text": f"{m.text.rstrip()}\n{name}", "modell": modell, "usd": usd}
    graph.update_state(cfg, {"mail": mail, "kosten": v.get("kosten", []) + [{"schritt": "mail", "modell": modell, "usd": usd}]})


def mail_freigeben(graph, stelle_id, an, betreff, text):
    """Store the mail as approved (with edits by hand) and write it to <ordner>/einreichen/mail.md."""
    if zustand(graph, stelle_id)["schritt"] != "fertig":
        raise FalscherSchritt("Den Mailtext gibt es erst nach der Freigabe")
    cfg = {"configurable": {"thread_id": stelle_id}}
    v = graph.get_state(cfg).values
    datei = pathlib.Path(v["ordner"]) / "einreichen/mail.md"
    datei.write_text(f"**An:** {an}\n**Betreff:** {betreff}\n\n{text.strip()}\n", encoding="utf-8")
    graph.update_state(cfg, {"mail": {**(v.get("mail") or {}), "an": an, "betreff": betreff, "text": text, "freigegeben": str(datei)}})


def zustand(graph, stelle_id):
    """Where the workflow stands: keiner, fragen, pruefen, fehler (a step raised; retry with weiter) or fertig."""
    s = graph.get_state({"configurable": {"thread_id": stelle_id}})
    v = s.values
    if not v:
        schritt = "keiner"
    elif s.interrupts:
        schritt = s.interrupts[0].value["schritt"]
    else:
        schritt = "fehler" if s.next else "fertig"
    return {"schritt": schritt, "modell": v.get("modell"), "analyse": v.get("analyse"),
            "entwuerfe": v.get("entwuerfe", []), "ordner": v.get("ordner"), "pdf": v.get("pdf"),
            "dateien": v.get("dateien", []),
            "mail": v.get("mail"),
            "kosten_usd": sum(k["usd"] for k in v.get("kosten", []))}


def ausgeben(z):
    if z["schritt"] == "fragen":
        for k in ("anforderungen", "passt", "luecken", "fragen"):
            print(f"\n{k.upper()}:\n" + "\n".join(f"- {x}" for x in z["analyse"][k]))
    elif z["schritt"] == "pruefen":
        e = z["entwuerfe"][-1]
        d = e["entwurf"]
        print(f"\n[{e['modell']}]\n" + "\n".join(d["empfaenger"]) + f"\n\nBetreff: {d['betreff']}\n\n{d['anrede']}\n\n"
              + "\n\n".join(d["absaetze"]))
    else:
        print(z["schritt"], z["pdf"] or "")


def selfcheck():
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage
    from langgraph.checkpoint.memory import InMemorySaver

    vorlage = "\\setkomavar{subject}{Alt}\n\\begin{letter}{\nA\\\\\nB}\n\n\\opening{Hallo,}\n\nText\n\n\\closing{Gruß}\n"
    neu = main_tex(vorlage, {"betreff": "Dev & Ops", "empfaenger": ["Firma 100%", "[TODO: Straße]"], "anrede": "Hallo,",
                             "absaetze": ["Erst", "C# mit $", "a\\b ~^_"]})
    assert "{Dev \\& Ops}" in neu and "Firma 100\\%\\\\\n{[}TODO: Straße]}" in neu and "C\\# mit \\$\n\n" in neu and "\\_\n\n\\closing{Gruß}" in neu, neu
    assert "a\\textbackslash{}b \\textasciitilde{}\\^{}\\_" in neu, neu
    assert "Text" not in neu and "Alt" not in neu

    analyse = {"anforderungen": ["Python"], "passt": ["Python"], "luecken": [], "vermittlungsvorschlag": False,
               "fragen": ["Warum?"]}
    entwurf = {"empfaenger": ["F GmbH"], "betreff": "Dev", "anrede": "Hallo,", "absaetze": ["Ich kann Python."]}

    def antwort(name, args):
        return AIMessage(content="", tool_calls=[{"name": name, "id": name, "args": args}])

    class Fake(GenericFakeChatModel):  # scripted answers; with_structured_output reads the tool call
        def bind_tools(self, tools, **kwargs):
            return self

    fake = Fake(messages=iter([antwort("Analyse", analyse), antwort("Entwurf", {**entwurf, "anmerkung": "Erster."}),
                               antwort("Entwurf", {**entwurf, "absaetze": ["Mittel."], "anmerkung": "Gekürzt."}),
                               antwort("Entwurf", {**entwurf, "absaetze": ["Kürzer."]}),
                               antwort("Mail", {"betreff": "Bewerbung", "text": "Hallo,\n\nanbei.\n\nGrüße"}),
                               antwort("Mail", {"betreff": "Bewerbung, Kennziffer 7", "text": "Hallo,\n\nanbei, Kennziffer 7.\n\nGrüße"})]))
    global llm
    llm_alt, llm = llm, lambda modell: fake
    try:
        with tempfile.TemporaryDirectory() as tmp:
            bew = pathlib.Path(tmp)
            (bew / "template/anschreiben").mkdir(parents=True)
            (bew / "template/anschreiben/main.tex").write_text(vorlage)
            (bew / "template/ll").mkdir()
            (bew / "template/Abschlusszeugnis_de.pdf").write_text("z")
            (bew / "template/build.sh").write_text("touch bewerbungsmappe_max_muster.pdf anschreiben/Anschreiben.pdf ll/Lebenslauf.pdf\n")
            con = sqlite3.connect(":memory:")
            con.execute("CREATE TABLE stellen (id TEXT, firma TEXT, titel TEXT, anzeige_text TEXT, duplikat_von TEXT)")
            con.execute("INSERT INTO stellen VALUES ('s1', 'Föo GmbH', 'Python Dev (m/w/d)', 'Python', NULL)")
            spalte_anlegen(con)
            saver = InMemorySaver()
            graph = graph_bauen(con, bew, "CV").compile(checkpointer=saver)
            assert zustand(graph, "s1")["schritt"] == "keiner"
            ausfuehren(graph, "s1", "start", modell="m1")
            assert zustand(graph, "s1")["schritt"] == "fragen"
            ausfuehren(graph, "s1", "antworten", "weil Python", "m2")
            assert zustand(graph, "s1")["schritt"] == "pruefen"
            assert zustand(graph, "s1")["entwuerfe"][-1]["entwurf"]["anmerkung"] == "Erster."
            ausfuehren(graph, "s1", "ueberarbeiten", "kürzer", entwurf=entwurf)  # unchanged letter, no note: no "von Hand"
            assert zustand(graph, "s1")["entwuerfe"][-1]["entwurf"]["anmerkung"] == "Gekürzt."
            ausfuehren(graph, "s1", "neu", modell="m3")
            von_hand = {**zustand(graph, "s1")["entwuerfe"][-1]["entwurf"], "absaetze": ["Kürzer.", "Von Hand."]}
            ausfuehren(graph, "s1", "freigeben", entwurf=von_hand)
            z = zustand(graph, "s1")
            assert z["schritt"] == "fertig" and z["pdf"].endswith(".pdf") and z["kosten_usd"] == 0.0
            assert [e["modell"] for e in z["entwuerfe"]] == ["m2", "m2", "m3", "von Hand"], z["entwuerfe"]
            ordner = bew / "foo-gmbh-python-dev-m-w-d"
            assert [pathlib.Path(d).name for d in z["dateien"]] == [
                "Bewerbungsmappe_Max_Muster.pdf", "Anschreiben_Max_Muster.pdf", "Lebenslauf_Max_Muster.pdf", "Zeugnis_Max_Muster.pdf"]
            assert all(pathlib.Path(d).exists() for d in z["dateien"])
            assert "Kürzer.\n\nVon Hand." in (ordner / "anschreiben/main.tex").read_text()
            assert (bew / "template/anschreiben/main.tex").read_text() == vorlage  # template untouched
            assert con.execute("SELECT bewerbung_ordner FROM stellen").fetchone()[0] == ordner.name
            assert z["mail"] is None
            assert fruehere_antworten(saver, con, "s1") == []  # own answers are in the prompt anyway
            assert fruehere_antworten(saver, con, "s2") == [("Föo GmbH", ["Warum?"], "weil Python")]
            assert "Bewerbung bei Föo GmbH:\nFragen:\n- Warum?\nAntwort: weil Python" in fruehere_text(fruehere_antworten(saver, con, "s2"))
            assert fruehere_text([]) == ""
            try:
                mail_schreiben(graph, "s9", "x", "m1")  # never started
                raise AssertionError("mail for an unfinished application")
            except FalscherSchritt:
                pass
            mail_schreiben(graph, "s1", "Python", "m4")
            z = zustand(graph, "s1")
            assert z["schritt"] == "fertig" and z["mail"]["text"] == "Hallo,\n\nanbei.\n\nGrüße\nMax Muster", z["mail"]
            mail_schreiben(graph, "s1", "Python", "m4", "Kennziffer 7 rein", {"betreff": "B", "text": z["mail"]["text"]})
            z = zustand(graph, "s1")
            assert z["mail"]["betreff"] == "Bewerbung, Kennziffer 7" and z["mail"]["text"].endswith("Grüße\nMax Muster")
            assert z["schritt"] == "fertig" and z["pdf"].endswith(".pdf")
            mail_freigeben(graph, "s1", "a@b.de", "Betreff von Hand", "Hallo,\n\nanbei.\n\nGrüße\nMax Muster\n")
            z = zustand(graph, "s1")
            assert (ordner / "einreichen/mail.md").read_text() == "**An:** a@b.de\n**Betreff:** Betreff von Hand\n\nHallo,\n\nanbei.\n\nGrüße\nMax Muster\n"
            assert z["mail"]["freigegeben"].endswith("mail.md") and z["mail"]["betreff"] == "Betreff von Hand" and z["mail"]["an"] == "a@b.de"
            assert [pathlib.Path(d).name for d in z["dateien"]][-1] == "Zeugnis_Max_Muster.pdf"  # upload list unchanged

            # Back from fertig to the review of the last draft; approving again rebuilds, the mail is kept.
            ausfuehren(graph, "s1", "zurueck")
            z = zustand(graph, "s1")
            assert z["schritt"] == "pruefen" and z["entwuerfe"][-1]["entwurf"]["absaetze"] == ["Kürzer.", "Von Hand."]
            ausfuehren(graph, "s1", "freigeben", entwurf={**von_hand, "absaetze": ["Kürzer.", "Ohne Umbruch."]})
            z = zustand(graph, "s1")
            assert z["schritt"] == "fertig" and z["mail"]["freigegeben"].endswith("mail.md")
            assert "Ohne Umbruch." in (ordner / "anschreiben/main.tex").read_text()

            # A failing model call leaves the run at that step, shown as "fehler" so the UI can offer a retry.
            con.execute("INSERT INTO stellen VALUES ('s2', 'Bar AG', 'Ops', 'Linux', NULL, NULL)")
            try:
                ausfuehren(graph, "s2", "start", modell="m1")  # the scripted answers are used up -> raises
            except Exception:
                pass
            assert zustand(graph, "s2")["schritt"] == "fehler"
            for falsch in ("freigeben", "start"):
                try:
                    ausfuehren(graph, "s2", falsch)
                    raise AssertionError(f"{falsch} accepted in step fehler")
                except FalscherSchritt:
                    pass
    finally:
        llm = llm_alt


def main():
    p = argparse.ArgumentParser()
    p.add_argument("aktion", nargs="?", choices=["start", "antworten", "ueberarbeiten", "freigeben", "weiter", "zeigen"])
    p.add_argument("stelle_id", nargs="?")
    p.add_argument("text", nargs="?")
    p.add_argument("--modell")
    p.add_argument("--selfcheck", action="store_true")
    a = p.parse_args()
    if a.selfcheck:
        selfcheck()
        print("ok")
        return
    eigen.load_env()
    con = sqlite3.connect(os.environ.get("JOBSUCHE_DB", pathlib.Path.home() / "Bewerbungen/jobsuche/jobsuche.db"),
                          check_same_thread=False)
    spalte_anlegen(con)
    graph = oeffnen(con)
    if a.aktion != "zeigen":
        ausfuehren(graph, a.stelle_id, a.aktion, a.text, a.modell)
    ausgeben(zustand(graph, a.stelle_id))

if __name__ == "__main__":
    main()

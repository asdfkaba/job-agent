"""Cover-letter workflow as a LangGraph graph with human-in-the-loop pauses.

copy template -> analyse -> [pause: your answers] -> draft -> [pause: feedback or approval] -> main.tex + build.sh
State is checkpointed in ../anschreiben.db (thread id = stelle id), so a run can pause for days.
Taskz is left to the /jobsuche skill, which already creates tasks for postings with decision "bewerben".

Terminal usage (from this folder):
  uv run python anschreiben.py start <stelle_id> [--modell M]
  uv run python anschreiben.py antworten <stelle_id> "<text>" [--modell M]
  uv run python anschreiben.py ueberarbeiten <stelle_id> "<wunsch>" [--modell M]
  uv run python anschreiben.py freigeben <stelle_id>
  uv run python anschreiben.py weiter <stelle_id> [--modell M]   # retry a step that failed (e.g. API error)
  uv run python anschreiben.py zeigen <stelle_id>
  uv run python anschreiben.py --selfcheck
Personal rules: ../anschreiben-regeln.md (see ../anschreiben-regeln.example.md).
Model: LLM_BASE_URL/LLM_API_KEY from ../.env (on OpenRouter with zero data retention enforced);\nANSCHREIBEN_MODEL (else LLM_MODEL) is the default model.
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

REGELN = """Du schreibst Anschreiben für einen Bewerber (Softwareentwickler).
Regeln:
- Nur Fakten aus dem Lebenslauf oder aus den Antworten des Bewerbers verwenden, nichts erfinden.
  Fehlt etwas Konkretes, setze ein sichtbares [TODO: ...] statt etwas zu erfinden.
- Ansprechpartner aus der Anzeige verwenden, sonst „Sehr geehrte Damen und Herren,“.
- Ist die Anzeige ein Vermittlungsvorschlag der Bundesagentur für Arbeit, die BA im Anschreiben nicht erwähnen.
- Kurz und konkret: 3-4 Absätze, keine Floskeln, keine Aufzählung aller Kenntnisse.
- Keine Grußformel, keinen Namen und keine Unterschrift schreiben; die stehen in der Vorlage."""


class Analyse(BaseModel):
    anforderungen: list[str] = Field(description="die wichtigsten Anforderungen der Anzeige")
    passt: list[str] = Field(description="was aus dem Lebenslauf dazu passt")
    luecken: list[str] = Field(description="Anforderungen ohne Beleg im Lebenslauf")
    vermittlungsvorschlag: bool = Field(description="Anzeige ist ein Vermittlungsvorschlag der BA")
    fragen: list[str] = Field(description="2-4 Fragen an den Bewerber, z. B. Motivation, konkrete Beispiele, Umgang mit Lücken, Du oder Sie")


class Entwurf(BaseModel):
    empfaenger: list[str] = Field(description="Adresszeilen: Firma, ggf. Abteilung/Person, Straße, PLZ Ort")
    betreff: str
    anrede: str = Field(description="z. B. „Sehr geehrte Frau Müller,“")
    absaetze: list[str]


class Zustand(TypedDict, total=False):
    stelle_id: str
    ordner: str
    modell: str
    analyse: dict
    antworten: str
    entwuerfe: list[dict]  # every draft with the model that wrote it
    wunsch: str
    freigegeben: bool
    pdf: str


def llm(modell):
    base_url = os.environ["LLM_BASE_URL"]
    # On OpenRouter, route only to providers with zero data retention.
    extra = {"provider": {"zdr": True}} if "openrouter.ai" in base_url else None
    # Without a cap the full context (131k) is reserved per request; OpenRouter checks credits against it.
    return ChatOpenAI(model=modell, api_key=os.environ["LLM_API_KEY"], base_url=base_url, extra_body=extra,
                      max_tokens=8000)


def tex(s):
    """Escape LaTeX special characters in model output."""
    return re.sub(r"([&%$#_{}])", r"\\\1", s).replace("~", r"\textasciitilde{}").replace("^", r"\^{}")


def main_tex(vorlage, e):
    """Fill subject, recipient, opening and body into the template letter; preamble, closing and PS stay."""
    s = re.sub(r"\\setkomavar\{subject\}\{.*?\}", lambda _: rf"\setkomavar{{subject}}{{{tex(e['betreff'])}}}", vorlage, count=1)
    s = re.sub(r"\\begin\{letter\}\{.*?\}\n", lambda _: "\\begin{letter}{\n" + "\\\\\n".join(map(tex, e["empfaenger"])) + "}\n",
               s, count=1, flags=re.S)
    body = f"\\opening{{{tex(e['anrede'])}}}\n\n" + "\n\n".join(map(tex, e["absaetze"])) + "\n\n\\closing"
    s, n = re.subn(r"\\opening\{.*?\}.*?\\closing", lambda _: body, s, count=1, flags=re.S)
    assert n == 1, "template main.tex has no \\opening ... \\closing"
    return s


def graph_bauen(con, bewerbungen, lebenslauf, regeln=REGELN):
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
        a = llm(z["modell"]).with_structured_output(Analyse, method="function_calling").invoke([
            ("system", regeln),
            ("user", f"Lebenslauf:\n{lebenslauf}\n\nAnzeige: {firma} – {titel}\n{text}\n\n"
                     "Analysiere die Passung und stelle die Fragen, die du für ein gutes Anschreiben brauchst.")])
        return {"analyse": a.model_dump()}

    def fragen(z: Zustand):
        antwort = interrupt({"schritt": "fragen", "analyse": z["analyse"]})
        return {"antworten": antwort["text"], "modell": antwort.get("modell") or z["modell"]}

    def entwerfen(z: Zustand):
        firma, titel, text = stelle(z["stelle_id"])
        bisher = z.get("entwuerfe", [])
        auftrag = (f"Bisheriger Entwurf:\n{bisher[-1]['entwurf']}\n\nÄnderungswunsch: {z['wunsch']}"
                   if bisher else "Schreibe den Entwurf.")
        e = llm(z["modell"]).with_structured_output(Entwurf, method="function_calling").invoke([
            ("system", regeln),
            ("user", f"Lebenslauf:\n{lebenslauf}\n\nAnzeige: {firma} – {titel}\n{text}\n\n"
                     f"Analyse: {z['analyse']}\n\nAntworten des Bewerbers: {z['antworten']}\n\n{auftrag}")])
        return {"entwuerfe": bisher + [{"modell": z["modell"], "entwurf": e.model_dump()}]}

    def pruefen(z: Zustand):
        antwort = interrupt({"schritt": "pruefen", "entwurf": z["entwuerfe"][-1]})
        if antwort["aktion"] == "freigeben":
            return {"freigegeben": True}
        return {"freigegeben": False, "wunsch": antwort["text"], "modell": antwort.get("modell") or z["modell"]}

    def bauen(z: Zustand):
        ordner = pathlib.Path(z["ordner"])
        datei = ordner / "anschreiben/main.tex"
        datei.write_text(main_tex(datei.read_text(encoding="utf-8"), z["entwuerfe"][-1]["entwurf"]), encoding="utf-8")
        subprocess.run(["bash", "build.sh"], cwd=ordner, check=True, capture_output=True)
        return {"pdf": str(ordner / "bewerbungsmappe_max_muster.pdf")}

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


def ausgeben(graph, cfg):
    s = graph.get_state(cfg)
    if not s.interrupts:
        print("fertig:", s.values.get("pdf", "(kein PDF)"))
        return
    w = s.interrupts[0].value
    if w["schritt"] == "fragen":
        for k in ("anforderungen", "passt", "luecken", "fragen"):
            print(f"\n{k.upper()}:\n" + "\n".join(f"- {x}" for x in w["analyse"][k]))
    else:
        e = w["entwurf"]["entwurf"]
        print(f"\n[{w['entwurf']['modell']}]\n" + "\n".join(e["empfaenger"]) + f"\n\nBetreff: {e['betreff']}\n\n{e['anrede']}\n\n"
              + "\n\n".join(e["absaetze"]))


def selfcheck():
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage
    from langgraph.checkpoint.memory import InMemorySaver

    vorlage = "\\setkomavar{subject}{Alt}\n\\begin{letter}{\nA\\\\\nB}\n\n\\opening{Hallo,}\n\nText\n\n\\closing{Gruß}\n"
    neu = main_tex(vorlage, {"betreff": "Dev & Ops", "empfaenger": ["Firma 100%", "Weg 1"], "anrede": "Hallo,",
                             "absaetze": ["Erst", "C# mit $"]})
    assert "{Dev \\& Ops}" in neu and "Firma 100\\%\\\\\nWeg 1}" in neu and "C\\# mit \\$\n\n\\closing{Gruß}" in neu, neu
    assert "Text" not in neu and "Alt" not in neu

    analyse = {"anforderungen": ["Python"], "passt": ["Python"], "luecken": [], "vermittlungsvorschlag": False,
               "fragen": ["Warum?"]}
    entwurf = {"empfaenger": ["F GmbH"], "betreff": "Dev", "anrede": "Hallo,", "absaetze": ["Ich kann Python."]}

    def antwort(name, args):
        return AIMessage(content="", tool_calls=[{"name": name, "id": name, "args": args}])

    class Fake(GenericFakeChatModel):  # scripted answers; with_structured_output reads the tool call
        def bind_tools(self, tools, **kwargs):
            return self

    fake = Fake(messages=iter([antwort("Analyse", analyse), antwort("Entwurf", entwurf),
                               antwort("Entwurf", {**entwurf, "absaetze": ["Kürzer."]})]))
    global llm
    llm_alt, llm = llm, lambda modell: fake
    try:
        with tempfile.TemporaryDirectory() as tmp:
            bew = pathlib.Path(tmp)
            (bew / "template/anschreiben").mkdir(parents=True)
            (bew / "template/anschreiben/main.tex").write_text(vorlage)
            (bew / "template/build.sh").write_text("touch bewerbungsmappe_max_muster.pdf\n")
            con = sqlite3.connect(":memory:")
            con.execute("CREATE TABLE stellen (id TEXT, firma TEXT, titel TEXT, anzeige_text TEXT, duplikat_von TEXT)")
            con.execute("INSERT INTO stellen VALUES ('s1', 'Föo GmbH', 'Python Dev (m/w/d)', 'Python', NULL)")
            spalte_anlegen(con)
            graph = graph_bauen(con, bew, "CV").compile(checkpointer=InMemorySaver())
            cfg = {"configurable": {"thread_id": "s1"}}
            graph.invoke({"stelle_id": "s1", "modell": "m1"}, cfg)
            assert graph.get_state(cfg).interrupts[0].value["schritt"] == "fragen"
            graph.invoke(Command(resume={"text": "weil Python", "modell": "m2"}), cfg)
            graph.invoke(Command(resume={"aktion": "ueberarbeiten", "text": "kürzer"}), cfg)
            graph.invoke(Command(resume={"aktion": "freigeben"}), cfg)
            z = graph.get_state(cfg).values
            assert [e["modell"] for e in z["entwuerfe"]] == ["m2", "m2"] and z["entwuerfe"][-1]["entwurf"]["absaetze"] == ["Kürzer."]
            ordner = bew / "foo-gmbh-python-dev-m-w-d"
            assert (ordner / "bewerbungsmappe_max_muster.pdf").exists()
            assert "Kürzer." in (ordner / "anschreiben/main.tex").read_text()
            assert (bew / "template/anschreiben/main.tex").read_text() == vorlage  # template untouched
            assert con.execute("SELECT bewerbung_ordner FROM stellen").fetchone()[0] == ordner.name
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
    home = pathlib.Path.home()
    con = sqlite3.connect(os.environ.get("JOBSUCHE_DB", home / "Bewerbungen/jobsuche/jobsuche.db"), check_same_thread=False)
    spalte_anlegen(con)
    bewerbungen = pathlib.Path(os.environ.get("BEWERBUNGEN_DIR", home / "Bewerbungen"))
    lebenslauf = eigen.lebenslauf_text(bewerbungen / "template/ll/Lebenslauf.pdf")
    regeln = REGELN + "\n\n" + (HERE.parent / "anschreiben-regeln.md").read_text(encoding="utf-8")
    modell = a.modell or os.environ.get("ANSCHREIBEN_MODEL") or os.environ["LLM_MODEL"]
    with SqliteSaver.from_conn_string(os.environ.get("ANSCHREIBEN_DB", str(HERE.parent / "anschreiben.db"))) as saver:
        graph = graph_bauen(con, bewerbungen, lebenslauf, regeln).compile(checkpointer=saver)
        cfg = {"configurable": {"thread_id": a.stelle_id}}
        if a.aktion == "start":
            graph.invoke({"stelle_id": a.stelle_id, "modell": modell}, cfg)
        elif a.aktion == "antworten":
            graph.invoke(Command(resume={"text": a.text, "modell": a.modell}), cfg)
        elif a.aktion == "ueberarbeiten":
            graph.invoke(Command(resume={"aktion": "ueberarbeiten", "text": a.text, "modell": a.modell}), cfg)
        elif a.aktion == "freigeben":
            graph.invoke(Command(resume={"aktion": "freigeben"}), cfg)
        elif a.aktion == "weiter":
            if a.modell:
                graph.update_state(cfg, {"modell": a.modell})
            graph.invoke(None, cfg)  # re-runs the step that raised
        ausgeben(graph, cfg)


if __name__ == "__main__":
    main()

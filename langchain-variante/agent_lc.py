"""The job agent rebuilt with LangChain/LangGraph, for comparison with the hand-written ../agent.py.

Same prompt, same tools, same memory representation and the same DB, so ../eval.py can compare both.
Reuses the framework-free helpers of the parent project (env, CV text, criteria, ad representation, save).

Usage (from this folder):
  uv run python agent_lc.py [--bewerter NAME] [--limit N] [stelle_id ...]   # default: the eval set
  uv run python agent_lc.py --offen      # open postings (as in the web UI) not yet assessed by this variant
  uv run python agent_lc.py --selfcheck
Results go to table bewertungen as agent-<VERSION>-langchain-<LLM_MODEL>; then: python3 ../eval.py <name>
"""
import argparse
import os
import pathlib
import sqlite3
import sys
from dataclasses import dataclass
from typing import Literal

from langchain.agents import create_agent
from langchain.agents.structured_output import ToolStrategy
from langchain.tools import ToolRuntime, tool
from langchain_classic.embeddings import CacheBackedEmbeddings
from langchain_classic.storage import LocalFileStore
from langchain_core.documents import Document
from langchain_core.vectorstores import InMemoryVectorStore
from langchain_openai import OpenAIEmbeddings
from pydantic import BaseModel, Field

HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
import agent as eigen  # noqa: E402  (hand-written agent: prompt, CV, save)
import gedaechtnis  # noqa: E402  (ad representation, decision wording)
import anschreiben  # noqa: E402  (llm(): OpenRouter chat model with cost reporting)

ABGABE_SATZ = "Gib dein Ergebnis ausschließlich über das Tool einschaetzung_abgeben ab."
assert ABGABE_SATZ in eigen.SYSTEM, "prompt of ../agent.py changed; adjust here"
# Same prompt as the hand-written agent; the result comes as structured output instead of a submit tool.
SYSTEM = eigen.SYSTEM.replace(ABGABE_SATZ, "Gib dein Ergebnis ausschließlich über das Tool Einschaetzung ab.")


class Einschaetzung(BaseModel):
    einschaetzung: Literal["passt", "quereinstieg", "grenzfall", "weg", "ungelesen"]
    begruendung: str = Field(description="2-4 Sätze")
    luecken: list[str] = Field(description="fehlende Anforderungen")
    gelesen: bool = Field(description="Anzeigentext wurde gelesen")


@dataclass
class Ctx:
    """Per-posting data the model must not supply (it mangled long IDs, see ../agent.py v4)."""
    stelle_id: str


def gedaechtnis_bauen(con, embeddings):
    """Vector store of decided postings (one per duplicate group), same representation as ../gedaechtnis.py."""
    store = InMemoryVectorStore(embedding=embeddings)
    docs = [Document(page_content=gedaechtnis.text_fuer(titel, text), id=sid,
                     metadata={"firma": firma, "titel": titel, "entscheidung": e, "grund": grund})
            for sid, firma, titel, text, e, grund in con.execute(
                "SELECT id, firma, titel, anzeige_text, entscheidung, grund FROM stellen"
                " WHERE entscheidung IS NOT NULL AND anzeige_text IS NOT NULL AND duplikat_von IS NULL"
                " AND quelle IS NOT 'vermittlungsvorschlag'")]
    if docs:
        store.add_documents(docs)
    return store


def tools_bauen(con, lebenslauf, kriterien, store, embeddings, laufende=eigen.laufende_taskz):
    @tool
    def lebenslauf_lesen() -> str:
        """Liefert den Lebenslauf des Bewerbers als Text."""
        return lebenslauf

    @tool
    def kriterien_lesen() -> str:
        """Liefert, welche Stellen der Bewerber sucht und welche nicht."""
        return kriterien

    @tool
    def anzeige_lesen(runtime: ToolRuntime[Ctx]) -> str:
        """Liefert Firma, Titel, Ort und den vollen Anzeigentext der zu bewertenden Stelle."""
        firma, titel, ort, text = con.execute(
            "SELECT firma, titel, ort, anzeige_text FROM stellen WHERE id = ?", (runtime.context.stelle_id,)).fetchone()
        return f"{firma} – {titel} ({ort})\n\n{text or '[Anzeigentext nicht verfügbar]'}"

    @tool
    def aehnliche_entscheidungen(runtime: ToolRuntime[Ctx]) -> str:
        """Liefert die früheren Stellen, die dieser am ähnlichsten sind, mit der Entscheidung des Bewerbers und Grund."""
        sid = runtime.context.stelle_id
        titel, text, wurzel = con.execute(
            "SELECT titel, anzeige_text, COALESCE(duplikat_von, id) FROM stellen WHERE id = ?", (sid,)).fetchone()
        if not text:
            return gedaechtnis.als_text([])
        # Document vectors are cached on disk; the query is an ad text, so embed it like a document to hit the cache.
        vektor = embeddings.embed_documents([gedaechtnis.text_fuer(titel, text)])[0]
        treffer = store.similarity_search_with_score_by_vector(
            vektor, k=3, filter=lambda d: d.id != wurzel)  # never the posting itself or its duplicates
        return gedaechtnis.als_text([(score, d.metadata["firma"], d.metadata["titel"], d.metadata["entscheidung"],
                                      d.metadata["grund"]) for d, score in treffer])

    @tool
    def laufende_bewerbungen(runtime: ToolRuntime[Ctx]) -> str:
        """Liefert die Bewerbungen des Bewerbers bei derselben Firma, die noch laufen (ohne Absagen)."""
        # same lookup as ../agent.py (DB decisions + Taskz board)
        return eigen.run_tool("laufende_bewerbungen", {},
                              {"con": con, "stelle_id": runtime.context.stelle_id, "laufende": laufende})

    return [lebenslauf_lesen, kriterien_lesen, anzeige_lesen, aehnliche_entscheidungen, laufende_bewerbungen]


def agent_bauen(model, tools):
    return create_agent(model=model, tools=tools, system_prompt=SYSTEM,
                        # auto-detected native JSON mode returned empty content with DeepSeek; a submit tool works
                        response_format=ToolStrategy(Einschaetzung),
                        context_schema=Ctx)


def bewerten(agent, stelle_id, con):
    firma, titel = con.execute("SELECT firma, titel FROM stellen WHERE id = ?", (stelle_id,)).fetchone()
    # recursion_limit counts graph steps (model + tools), ~2 per model call: 24 ≈ the 10 model calls of ../agent.py
    messages = [{"role": "user", "content": f"Bewerte die Stelle: {firma} – {titel}"}]
    for _ in range(3):
        r = agent.invoke({"messages": messages}, config={"recursion_limit": 24}, context=Ctx(stelle_id=stelle_id))
        if r["structured_response"] is not None:
            return r["structured_response"], r["messages"]
        # The graph ends when the model answers in plain text; nudge like ../agent.py does.
        messages = r["messages"] + [{"role": "user", "content": "Gib das Ergebnis über das Tool Einschaetzung ab."}]
    raise RuntimeError(f"keine Einschätzung für {stelle_id}")


def selfcheck():
    from langchain_core.embeddings import Embeddings
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage

    con = sqlite3.connect(":memory:")
    con.executescript("""
        CREATE TABLE stellen (id TEXT, firma TEXT, titel TEXT, ort TEXT, anzeige_text TEXT,
                              entscheidung TEXT, grund TEXT, duplikat_von TEXT, taskz_id INT);
        INSERT INTO stellen VALUES ('s1', 'F', 'Python-Dev', 'Nürnberg', 'Wir suchen Python.', 'bewerben', NULL, NULL, 9),
                                   ('s2', 'G', 'Java-Dev', 'Erlangen', 'Wir suchen Java.', 'nichts', 'zu weit', NULL, NULL);
        ALTER TABLE stellen ADD COLUMN quelle TEXT;
    """)
    class Fake(Embeddings):  # deterministic 2-d vectors; langchain's fake embeddings need numpy
        def embed_documents(self, texts):
            return [[1.0, float("Java" in t)] for t in texts]

        def embed_query(self, text):
            return self.embed_documents([text])[0]

    emb = Fake()
    store = gedaechtnis_bauen(con, emb)
    tools = {t.name: t for t in tools_bauen(con, "Python, Django", "Softwareentwicklung", store, emb,
                                            laufende=lambda firma, ohne: [f"{firma} – Alt (Spalte Abgeschickt, ohne Task {ohne})"])}
    assert set(tools) == {"lebenslauf_lesen", "kriterien_lesen", "anzeige_lesen", "aehnliche_entscheidungen",
                          "laufende_bewerbungen"}
    # The posting ID is injected, never part of the schema the model sees.
    assert "stelle_id" not in str(tools["anzeige_lesen"].tool_call_schema.model_json_schema())
    runtime = ToolRuntime(state={}, context=Ctx("s1"), config={}, stream_writer=None, tool_call_id="t", store=None)
    assert tools["anzeige_lesen"].func(runtime=runtime).startswith("F – Python-Dev")
    nachbarn = tools["aehnliche_entscheidungen"].func(runtime=runtime)
    assert "G – Java-Dev" in nachbarn and "F – Python-Dev" not in nachbarn and "Grund: zu weit" in nachbarn, nachbarn
    assert tools["laufende_bewerbungen"].func(runtime=runtime) == "F – Alt (Spalte Abgeschickt, ohne Task 9)"

    antwort = AIMessage(content="", tool_calls=[{"name": "Einschaetzung", "id": "c1", "args": {
        "einschaetzung": "passt", "begruendung": "Python passt.", "luecken": [], "gelesen": True}}])
    class Fake(GenericFakeChatModel):  # replays scripted answers; ignores the tools it is given
        def bind_tools(self, tools, **kwargs):
            return self

    fake = Fake(messages=iter([AIMessage(content="Passt gut."), antwort]))  # plain text first -> nudged
    r, _ = bewerten(agent_bauen(fake, list(tools.values())), "s1", con)
    assert r.einschaetzung == "passt" and r.gelesen


def main():
    p = argparse.ArgumentParser()
    p.add_argument("ids", nargs="*")
    p.add_argument("--limit", type=int)
    p.add_argument("--offen", action="store_true")
    p.add_argument("--bewerter")
    p.add_argument("--selfcheck", action="store_true")
    a = p.parse_args()
    if a.selfcheck:
        selfcheck()
        print("ok")
        return
    eigen.load_env()
    home = pathlib.Path.home()
    # LangGraph runs tools in worker threads; they only read, writes happen in the main thread after each run.
    con = sqlite3.connect(os.environ.get("JOBSUCHE_DB", home / "Bewerbungen/jobsuche/jobsuche.db"),
                          check_same_thread=False)
    model = anschreiben.llm(os.environ["LLM_MODEL"])
    embeddings = CacheBackedEmbeddings.from_bytes_store(
        # check_embedding_ctx_length=False: send text, not tiktoken ids (other providers than OpenAI expect text)
        OpenAIEmbeddings(model=gedaechtnis.modell(), base_url=gedaechtnis.base_url(), api_key=gedaechtnis.api_key(),
                         check_embedding_ctx_length=False),
        LocalFileStore(HERE / ".embedding-cache"), namespace=f"{gedaechtnis.modell()}-{gedaechtnis.DARSTELLUNG}",
        key_encoder="sha256")
    print("Gedächtnis wird aufgebaut (beim ersten Mal einige Minuten) …", flush=True)
    store = gedaechtnis_bauen(con, embeddings)
    lebenslauf = eigen.lebenslauf_text(os.environ.get("LEBENSLAUF_PDF", home / "Bewerbungen/template/ll/Lebenslauf.pdf"))
    kriterien = (HERE.parent / "kriterien.md").read_text(encoding="utf-8")
    agent = agent_bauen(model, tools_bauen(con, lebenslauf, kriterien, store, embeddings))

    bewerter = a.bewerter or f"agent-{eigen.VERSION}-langchain-{os.environ['LLM_MODEL']}"
    if a.offen:
        done = {r[0] for r in con.execute("SELECT stelle_id FROM bewertungen WHERE bewerter = ?", (bewerter,))}
        ids = [r[0] for r in con.execute(eigen.OFFEN_SQL) if r[6] and r[0] not in done]  # without text: nothing to judge
    else:
        ids = a.ids or [r[0] for r in con.execute("SELECT id FROM stellen WHERE entscheidung IS NOT NULL"
                                                  " AND anzeige_text IS NOT NULL AND duplikat_von IS NULL AND quelle IS NOT 'vermittlungsvorschlag'")]
    print(f"Bewerter: {bewerter}, {len(ids[:a.limit])} Stellen")
    tokens = {}
    for sid in ids[:a.limit]:
        r, messages = bewerten(agent, sid, con)
        kosten = [m.response_metadata["token_usage"]["cost"] for m in messages
                  if "cost" in ((getattr(m, "response_metadata", None) or {}).get("token_usage") or {})]
        eigen.save(con, sid, bewerter, r.model_dump(), sum(kosten) if kosten else None)
        print(f"{r.einschaetzung:12} {sid}")
        for m in messages:
            for k, v in (getattr(m, "usage_metadata", None) or {}).items():
                if isinstance(v, int):
                    tokens[k] = tokens.get(k, 0) + v
    print("Tokens:", ", ".join(f"{k} {v}" for k, v in tokens.items()) or "keine Angabe")


if __name__ == "__main__":
    main()

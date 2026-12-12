# Job-Agent

Assesses job postings against a CV and the applicant's criteria and measures it with an eval against the
applicant's real decisions. Two implementations of the same agent: `agent.py` with an own tool-use loop over plain
HTTP against any OpenAI-compatible `/chat/completions` endpoint (no SDK or framework), and
`langchain-variante/agent_lc.py` with LangChain, for comparison. The cover-letter workflow uses LangGraph.

- `agent.py`: tool-use loop (tools: CV, criteria, ad text; result via a submit tool as JSON).
- `gedaechtnis.py`: memory of past decisions (local embeddings, similarity search) as an agent tool.
- `eval.py`: precision/recall of a rater against the decisions in `jobsuche.db`.
- `taskz.py`: optional link to a [Taskz](https://github.com/asdfkaba/Taskz) board (one task per application).
- `server.py` + `static/index.html`: web UI (FastAPI, Vue) to decide on open postings *before*
  seeing any assessment, so new decisions are unbiased eval cases; for "bewerben" it runs the cover-letter workflow.
- `langchain-variante/anschreiben.py`: cover-letter workflow as a LangGraph graph that pauses for your answers and
  your approval (state in `anschreiben.db`), then fills the LaTeX template and builds the application PDF.

## Setup

```sh
cp .env.example .env                      # LLM_BASE_URL, LLM_API_KEY, LLM_MODEL, TASKZ_URL
cp kriterien.example.md kriterien.md      # what you want and don't want
cp anschreiben-regeln.example.md anschreiben-regeln.md   # personal rules for cover letters
```

Needs `uv`, `pdftotext` (poppler) for the CV, `lualatex` and `qpdf` for the application PDF.
Paths: `JOBSUCHE_DB`, `LEBENSLAUF_PDF`, `BEWERBUNGEN_DIR` (folder with `template/`).

## Use

```sh
python3 agent.py --offen                  # assess open postings (stored, hidden in the UI until you decide)
uv run --project langchain-variante uvicorn server:app --host 127.0.0.1 --port 8000   # http://127.0.0.1:8000
python3 eval.py agent-v5-anforderungen-deepseek-flash   # name = agent-<VERSION>-<EMBED_DARSTELLUNG>-<LLM_MODEL>, printed by agent.py
```

The UI runs on the host, not in Docker: the cover-letter step needs `~/Bewerbungen`, LaTeX and the CV.
As a systemd user service (`~/.config/systemd/user/job-agent.service`, ExecStart = the uvicorn line above):

```sh
systemctl --user enable --now job-agent      # starts at login
systemctl --user restart job-agent           # after code changes
```

Placement offers (Vermittlungsvorschläge) of the BA: print the VV page as PDF into `~/Bewerbungen/jobsuche/eingang/`;
the path unit `~/.config/systemd/user/job-agent-vv.path` runs `vv.py`, which stores it as "bewerben" (quelle
`vermittlungsvorschlag`, excluded from evals and memory), creates the Taskz task with the PDF and the label and moves the PDF to
`~/Bewerbungen/`. Log: `journalctl --user -u job-agent-vv`.

Memory of past decisions (RAG): `gedaechtnis.py` embeds ads via an OpenAI-compatible `/embeddings` endpoint,
by default the LLM endpoint with `baai/bge-m3`; `agent.py` embeds missing ones on start. Optional env:
`EMBED_MODELL`, `EMBED_BASE_URL`, `EMBED_API_KEY` (local Ollama: `EMBED_BASE_URL=http://127.0.0.1:11434/v1`,
`EMBED_MODELL=bge-m3`).

Self-checks: `uv run --project langchain-variante python vv.py --selfcheck`, `python3 agent.py --selfcheck`, `python3 eval.py --selfcheck`, `python3 gedaechtnis.py --selfcheck`,
`cd langchain-variante && uv run python anschreiben.py --selfcheck` (and `agent_lc.py --selfcheck`).
`uv run --project langchain-variante python taskz.py`.

Taskz (optional): [Taskz](https://github.com/asdfkaba/Taskz) is a small self-hosted kanban board; here it tracks
each application from "Interessant" to "Abgeschickt"/"Interview"/"Absage". Without `TASKZ_URL` in `.env` every Taskz
step is skipped and the rest works as before. The board, column and label ids in `taskz.py` (and the column names in
`agent.py`/`server.py`) are those of my instance; `GET <TASKZ_URL>/api/token` lists the ids of yours.
With Taskz: on "Bewerben" the UI creates a task in "Interessant" (taskz.py, token from `~/Bewerbungen/.taskz_token`),
attaches combined PDF and certificate and ticks the checklist when the letter is built, and moves the task to
"Abgeschickt" on the button of the same name (column `abgeschickt_am`). The token cannot archive: a withdrawn
decision leaves the task on the board with a hint.

## LangChain variant

`langchain-variante/` rebuilds the same agent with LangChain/LangGraph (own uv project) for comparison:

    cd langchain-variante && uv run python agent_lc.py && python3 ../eval.py agent-v6-langchain-deepseek-flash

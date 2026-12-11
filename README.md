# Job-Agent

Assesses job postings against a CV and the applicant's criteria with an own tool-use loop
against any OpenAI-compatible `/chat/completions` endpoint (no SDK), and measures it with an eval
against the applicant's real decisions.

- `agent.py`: tool-use loop (tools: CV, criteria, ad text; result via a submit tool as JSON).
- `gedaechtnis.py`: memory of past decisions (local embeddings, similarity search) as an agent tool.
- `eval.py`: precision/recall of a rater against the decisions in `jobsuche.db`.
- `server.py` + `static/index.html`: web UI (FastAPI, Vue) to decide on open postings *before*
  seeing any assessment, so new decisions are unbiased eval cases.

## Setup

```sh
cp .env.example .env                      # LLM_BASE_URL, LLM_API_KEY, LLM_MODEL
cp kriterien.example.md kriterien.md      # what you want and don't want
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

Needs `pdftotext` (poppler) for the CV. Paths: `JOBSUCHE_DB`, `LEBENSLAUF_PDF` (see `agent.py`).

## Use

```sh
python3 agent.py --offen                  # assess open postings (stored, hidden in the UI until you decide)
.venv/bin/uvicorn server:app --host 127.0.0.1 --port 8000   # decide at http://127.0.0.1:8000
python3 eval.py agent-v5-anforderungen-deepseek-flash   # name = agent-<VERSION>-<EMBED_DARSTELLUNG>-<LLM_MODEL>, printed by agent.py
```

Or the UI in Docker (mount the DB's folder, not the file, so SQLite's journal stays next to it):

```sh
docker build -t job-agent .
docker run -d --restart unless-stopped --name job-agent -p 127.0.0.1:8000:8000 \
  --user "$(id -u):$(id -g)" -v ~/Bewerbungen/jobsuche:/data job-agent   # stays up across reboots
docker build -t job-agent . && docker rm -f job-agent && <run command above>   # after code changes
```

Memory of past decisions (RAG): `gedaechtnis.py` embeds ads with `bge-m3` in a local Ollama
(`ollama pull bge-m3`); `agent.py` embeds missing ones on start.

Self-checks: `python3 agent.py --selfcheck`, `python3 eval.py --selfcheck`, `python3 gedaechtnis.py --selfcheck`.

## LangChain variant

`langchain-variante/` rebuilds the same agent with LangChain/LangGraph (own uv project) for comparison:

    cd langchain-variante && uv run python agent_lc.py && python3 ../eval.py agent-v6-langchain-deepseek-flash

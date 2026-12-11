# Web UI only; the agent runs on the host (needs pdftotext, CV and .env).
FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY agent.py gedaechtnis.py server.py ./
COPY static ./static
ENV JOBSUCHE_DB=/data/jobsuche.db
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8000"]

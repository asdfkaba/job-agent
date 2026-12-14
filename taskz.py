"""Taskz board "Bewerbungen" (server from env TASKZ_URL): one task per posting the user applies to.

The UI creates the task on "bewerben", attaches the documents and ticks the checklist when the cover letter is
built, and moves it to "Abgeschickt" when the user has sent the application. The /jobsuche skill later fills in
the details (application route, deadline, contact, posting PDF) for tasks that still carry MARKER.
Token: file TASKZ_TOKEN_FILE (default ~/Bewerbungen/.taskz_token); never logged. It cannot archive or delete tasks;
attachments:write also allows deleting attachments.

Self-check: uv run --project langchain-variante python taskz.py
"""
import os
import re
import pathlib

import httpx

BOARD = 5
INTERESSANT, ABGESCHICKT = 18, 19
VERMITTLUNGSVORSCHLAG = 2  # label id, from GET /api/token
MARKER = "Angelegt vom Job-Agent; Bewerbungsweg, Frist und Anzeigen-PDF ergänzt der /jobsuche-Skill."


def aktiv():
    """Taskz is optional: without TASKZ_URL every Taskz step is skipped silently."""
    return bool(os.environ.get("TASKZ_URL"))


def client():
    datei = pathlib.Path(os.environ.get("TASKZ_TOKEN_FILE", pathlib.Path.home() / "Bewerbungen/.taskz_token"))
    return httpx.Client(base_url=os.environ["TASKZ_URL"].rstrip("/") + "/api", timeout=30,
                        headers={"Authorization": f"Bearer {datei.read_text().strip()}"})


def gleiche_firma(c, firma):
    """Other tasks on the board for this company (earlier applications or rejections), as a hint for the user."""
    wort = firma.split()[0].lower()
    tasks = c.get(f"/boards/{BOARD}").raise_for_status().json()["tasks"]
    return [{"id": t["id"], "titel": t["title"], "spalte": t["columnId"]} for t in tasks
            if re.search(rf"\b{re.escape(wort)}\b", t["title"].lower())]


def abhaken(c, task_id, texte, checked=True):
    """Tick (or untick) the task's checklist items with these texts, if not already so."""
    for punkt in c.get(f"/tasks/{task_id}").raise_for_status().json()["checklist"]:
        if punkt["text"] in texte and punkt["checked"] != checked:
            c.patch(f"/tasks/{task_id}/checklist/{punkt['id']}", json={"checked": checked}).raise_for_status()


def anlegen(c, stelle):
    """New task in "Interessant" for a posting (dict with firma, titel, ort, url, quelle, frist); returns its id.
    "Ausschreibung als PDF sichern" is ticked right away: the posting text is already stored by the job search."""
    titel = f"{stelle['firma']} – {stelle['titel']}" + (f", {stelle['ort']}" if stelle.get("ort") else "")
    beschreibung = "\n".join(filter(None, [
        stelle.get("url"), f"Quelle: {stelle['quelle']}" if stelle.get("quelle") else None,
        f"Frist: {stelle['frist']}" if stelle.get("frist") else None, "", MARKER]))
    task_id = c.post("/tasks", json={"title": titel, "description": beschreibung, "columnId": INTERESSANT}).raise_for_status().json()["id"]
    abhaken(c, task_id, ["Ausschreibung als PDF sichern"])
    return task_id


def unterlagen_fertig(c, task_id, dateien):
    """Attach the built PDFs and tick "Anschreiben" and "Lebenslauf" on the task's checklist."""
    for d in map(pathlib.Path, dateien):
        with d.open("rb") as f:
            c.post(f"/tasks/{task_id}/attachments", files={"file": (d.name, f, "application/pdf")}).raise_for_status()
    abhaken(c, task_id, ["Anschreiben", "Lebenslauf"])


def ausschreibung(c, task_id, pdf):
    """Attach the posting PDF and tick "Ausschreibung als PDF sichern"."""
    pdf = pathlib.Path(pdf)
    with pdf.open("rb") as f:
        c.post(f"/tasks/{task_id}/attachments", files={"file": (pdf.name, f, "application/pdf")}).raise_for_status()
    abhaken(c, task_id, ["Ausschreibung als PDF sichern"])


def label(c, task_id, label_id):
    """Add a label; PUT needs title and description, which it keeps as they are."""
    t = c.get(f"/tasks/{task_id}").raise_for_status().json()
    if label_id not in t["labelIds"]:
        c.put(f"/tasks/{task_id}", json={"title": t["title"], "description": t["description"],
                                         "labelIds": t["labelIds"] + [label_id]}).raise_for_status()


def abgeschickt(c, task_id):
    """Move the task to the end of column "Abgeschickt"."""
    tasks = c.get(f"/boards/{BOARD}").raise_for_status().json()["tasks"]
    ende = sum(1 for t in tasks if t["columnId"] == ABGESCHICKT and t["id"] != task_id)
    c.patch(f"/tasks/{task_id}/move", json={"columnId": ABGESCHICKT, "position": ende}).raise_for_status()


def zurueck(c, task_id):
    """Undo unterlagen_fertig/abgeschickt when the user reopens the cover letter: task back to "Interessant",
    "Anschreiben"/"Lebenslauf" unticked, the built PDFs removed. Returns hints for what could not be done."""
    tasks = c.get(f"/boards/{BOARD}").raise_for_status().json()["tasks"]
    if next(t["columnId"] for t in tasks if t["id"] == task_id) != INTERESSANT:
        ende = sum(1 for t in tasks if t["columnId"] == INTERESSANT)
        c.patch(f"/tasks/{task_id}/move", json={"columnId": INTERESSANT, "position": ende}).raise_for_status()
    abhaken(c, task_id, ["Anschreiben", "Lebenslauf"], checked=False)
    alt = [a for a in c.get(f"/tasks/{task_id}/attachments").raise_for_status().json()
           if a["name"].startswith(("Bewerbungsmappe_", "Zeugnis_"))]
    for a in alt:
        r = c.delete(f"/attachments/{a['id']}")
        if r.status_code == 403:  # token without scope attachments:write
            return [f"Alte Mappe an Taskz-Task #{task_id} bitte von Hand löschen (Token darf keine Anhänge löschen)."]
        r.raise_for_status()
    return []


def selfcheck():
    import json
    import tempfile

    aufrufe = []
    board = {"tasks": [{"id": 1, "title": "Beispiel – Alt", "columnId": 21},
                       {"id": 2, "title": "Andere – X", "columnId": ABGESCHICKT},
                       {"id": 7, "title": "Beispiel – Neu", "columnId": INTERESSANT}]}
    task = {"title": "T", "description": "D", "labelIds": [], "checklist": [{"id": 10, "text": "Ausschreibung als PDF sichern", "checked": False},
                          {"id": 11, "text": "Anschreiben", "checked": False},
                          {"id": 12, "text": "Lebenslauf", "checked": False}]}

    def antwort(req):
        aufrufe.append((req.method, req.url.path, req.content))
        if req.url.path.endswith(f"/boards/{BOARD}"):
            return httpx.Response(200, json=board)
        if req.method == "POST" and req.url.path.endswith("/tasks"):
            return httpx.Response(200, json={"id": 7})
        return httpx.Response(200, json=task)

    c = httpx.Client(base_url="https://taskz.test/api", transport=httpx.MockTransport(antwort))
    assert [t["id"] for t in gleiche_firma(c, "Beispiel GmbH")] == [1, 7]
    assert anlegen(c, {"firma": "Beispiel GmbH", "titel": "DevSecOps", "ort": "Jena", "url": "https://x", "quelle": "ba"}) == 7
    neu = json.loads(next(b for m, p, b in aufrufe if m == "POST" and p.endswith("/tasks")))
    assert ("PATCH", "/api/tasks/7/checklist/10") in [(m, p) for m, p, _ in aufrufe]  # posting item ticked at once
    task["checklist"][0]["checked"] = True  # the mock does not store the PATCH
    assert neu["title"] == "Beispiel GmbH – DevSecOps, Jena" and neu["columnId"] == INTERESSANT and MARKER in neu["description"]
    with tempfile.NamedTemporaryFile(suffix=".pdf") as pdf:
        aufrufe.clear()
        unterlagen_fertig(c, 7, [pdf.name])
    assert [(m, p) for m, p, _ in aufrufe] == [("POST", "/api/tasks/7/attachments"), ("GET", "/api/tasks/7"),
                                                ("PATCH", "/api/tasks/7/checklist/11"), ("PATCH", "/api/tasks/7/checklist/12")]
    with tempfile.NamedTemporaryFile(suffix=".pdf") as pdf:
        aufrufe.clear()
        task["checklist"][0]["checked"] = False
        ausschreibung(c, 7, pdf.name)
    assert [(m, p) for m, p, _ in aufrufe] == [("POST", "/api/tasks/7/attachments"), ("GET", "/api/tasks/7"),
                                                ("PATCH", "/api/tasks/7/checklist/10")]
    aufrufe.clear()
    label(c, 7, VERMITTLUNGSVORSCHLAG)
    assert json.loads(aufrufe[-1][2]) == {"title": "T", "description": "D", "labelIds": [VERMITTLUNGSVORSCHLAG]}
    aufrufe.clear()
    task["labelIds"] = [VERMITTLUNGSVORSCHLAG]
    label(c, 7, VERMITTLUNGSVORSCHLAG)
    assert [m for m, _, _ in aufrufe] == ["GET"]  # already set: no PUT
    aufrufe.clear()
    abgeschickt(c, 7)
    assert json.loads(aufrufe[-1][2]) == {"columnId": ABGESCHICKT, "position": 1}  # behind the one task already there

    # zurueck: task 2 sits in Abgeschickt with both items ticked and an old Mappe attached
    task["checklist"][1]["checked"] = task["checklist"][2]["checked"] = True
    anhaenge = [{"id": "k1", "name": "Bewerbungsmappe_Max_Muster.pdf"}, {"id": "k2", "name": "Anzeige.pdf"}]
    verboten = False

    def antwort2(req):
        if req.url.path.endswith("/attachments") and req.method == "GET":
            aufrufe.append((req.method, req.url.path, req.content))
            return httpx.Response(200, json=anhaenge)
        if req.method == "DELETE":
            aufrufe.append((req.method, req.url.path, req.content))
            return httpx.Response(403 if verboten else 204)
        return antwort(req)  # records the call itself

    c2 = httpx.Client(base_url="https://taskz.test/api", transport=httpx.MockTransport(antwort2))
    aufrufe.clear()
    assert zurueck(c2, 2) == []
    assert [(m, p) for m, p, _ in aufrufe if m != "GET"] == [
        ("PATCH", "/api/tasks/2/move"), ("PATCH", "/api/tasks/2/checklist/11"), ("PATCH", "/api/tasks/2/checklist/12"),
        ("DELETE", "/api/attachments/k1")]  # the posting PDF stays
    assert json.loads(aufrufe[1][2]) == {"columnId": INTERESSANT, "position": 1}
    verboten = True
    task["checklist"][1]["checked"] = task["checklist"][2]["checked"] = False
    aufrufe.clear()
    assert "von Hand" in zurueck(c2, 7)[0]
    assert not any(p.endswith("/move") for _, p, _ in aufrufe)  # already in Interessant


if __name__ == "__main__":
    selfcheck()
    print("ok")

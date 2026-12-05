"""Scripted end-to-end check of Quill against a running stack (the Quill backend acceptance check).

Signs in through the test hook (AUTH_TEST_HOOK=true, ENV dev/test), uploads documents, waits for
`ready`, asks questions and checks every answer streams tokens and ends with a `done` event whose
citations point at the uploaded documents.

    uv run python infra/scripts/quill_e2e.py --base http://localhost:8000 --corpus data/corpus --questions 10
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

import httpx

TERMINAL = {"ready", "failed", "quarantined"}


def sse_events(lines: list[str]) -> list[tuple[str, Any]]:
    events: list[tuple[str, Any]] = []
    name, data = "message", []
    for line in lines:
        if line.startswith("event:"):
            name = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].strip())
        elif not line.strip() and data:
            events.append((name, json.loads("\n".join(data))))
            name, data = "message", []
    return events


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://localhost:8000")
    parser.add_argument("--corpus", default="data/corpus")
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--questions", type=int, default=10)
    parser.add_argument("--login", default="e2e-user")
    args = parser.parse_args()

    api = args.base.rstrip("/") + "/quill/api"
    client = httpx.Client(timeout=120)
    r = client.post(f"{api}/auth/test-login", json={"github_login": args.login})
    r.raise_for_status()
    csrf = client.cookies.get("quill_csrf") or ""
    headers = {"X-CSRF-Token": csrf}

    files = sorted(
        p for p in Path(args.corpus).iterdir() if p.suffix.lower() in {".md", ".txt", ".pdf", ".docx"}
    )
    files = files[: args.limit]
    existing = {d["title"] for d in client.get(f"{api}/documents").json()["items"]}
    ids: list[str] = []
    for path in files:
        if path.stem in existing:
            continue
        resp = client.post(
            f"{api}/documents", files={"file": (path.name, path.read_bytes())}, headers=headers
        )
        if resp.status_code != 201:
            print(f"upload failed {path.name}: {resp.status_code} {resp.text[:200]}")
            return 1
        ids.append(resp.json()["id"])
    print(f"uploaded {len(ids)} new documents")

    deadline = time.time() + 900
    while time.time() < deadline:
        docs = client.get(f"{api}/documents").json()["items"]
        statuses = {d["id"]: d["status"] for d in docs}
        pending = [i for i in ids if statuses.get(i) not in TERMINAL]
        if not pending:
            break
        print(f"waiting: {len(pending)} not ready")
        time.sleep(5)
    docs = client.get(f"{api}/documents").json()["items"]
    failed = [d["title"] for d in docs if d["status"] != "ready"]
    if failed:
        print(f"not ready: {failed}")
        return 1
    print(f"all {len(docs)} documents ready")

    conv = client.post(f"{api}/conversations", json={"scope_document_ids": []}, headers=headers).json()
    questions_file = Path(args.corpus) / "questions.txt"
    questions = (
        [q.strip() for q in questions_file.read_text(encoding="utf-8").splitlines() if q.strip()]
        if questions_file.exists()
        else ["What is this collection of documents about?"]
    )[: args.questions]
    doc_ids = {d["id"] for d in docs}
    ok = 0
    for question in questions:
        with client.stream(
            "POST", f"{api}/conversations/{conv['id']}/messages", json={"content": question}, headers=headers
        ) as resp:
            if resp.status_code != 200:
                print(f"chat failed: {resp.status_code} {resp.read()[:200]!r}")
                continue
            events = sse_events([*resp.iter_lines(), ""])
        tokens = [e for e in events if e[0] == "token"]
        done = [e[1] for e in events if e[0] == "done"]
        if not tokens or not done:
            print(f"FAIL {question!r}: events={[e[0] for e in events]}")
            continue
        cites = done[0]["citations"]
        valid = all(c["document_id"] in doc_ids for c in cites)
        answer = "".join(e[1]["text"] for e in tokens)
        print(
            f"{'OK ' if valid and cites else 'NOC'} ttft={done[0]['ttft_ms']}ms cites={len(cites)} {question!r} -> {answer[:90]!r}"
        )
        ok += 1 if valid and cites else 0
    print(f"{ok}/{len(questions)} answers with valid citations")
    return 0 if ok == len(questions) else 1


if __name__ == "__main__":
    sys.exit(main())

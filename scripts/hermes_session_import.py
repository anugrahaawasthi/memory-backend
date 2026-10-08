#!/usr/bin/env python3
"""Import Claude-export conversation notes into Hermes as real sessions.

Source: ~/Documents/Obsidian Vault/ai-chats/claude/*.md (redacted, normalized
by claude_dump_ingest.py). Destination: Hermes session store (state.db) via
the production SessionDB.import_sessions() API.

Incremental: ~/migrations/hermes_session_state.json maps source_id ->
{updated, version, session_id, messages}. A note is imported when it is new
or its `updated` date advanced; updated conversations get a NEW session id
(`claude-<uuid>-v2`, ...) because the importer skips existing IDs rather
than updating them.

Run with the Hermes venv python:
  /path/to/hermes/venv/bin/python \
      ~/migrations/hermes_session_import.py [--dry-run]

--dry-run builds the payload and validates it in an isolated throwaway DB
(imports the validator's procedure inline: temp HERMES_HOME + guarded
sqlite3.connect), touching nothing live.
"""

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timezone

HOME = os.path.expanduser("~")
HERMES_SRC = os.path.join(HOME, ".hermes", "hermes-agent")
CONV_DIR = os.path.join(HOME, "Documents", "Obsidian Vault", "ai-chats", "claude")
STATE_PATH = os.path.join(HOME, "migrations", "hermes_session_state.json")
PAYLOAD_PATH = os.path.join(HOME, "migrations", "hermes_session_payload.jsonl")

# Limits observed in the installed importer (skill reference, schema v22).
MAX_SESSIONS = 500
MAX_MESSAGES_PER_SESSION = 10_000
MAX_TOTAL_MESSAGES = 50_000

USER_MARK = "## 🧑 User"
ASST_MARK = "## 🤖 Claude"


def parse_note(path: str) -> dict | None:
    """Parse one conversation note into {source_id, title, created, updated, messages}."""
    with open(path, "r", encoding="utf-8") as f:
        raw = f.read()
    m = re.match(r"^---\n(.*?)\n---\n", raw, re.S)
    if not m:
        return None
    front = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, _, v = line.partition(":")
            front[k.strip()] = v.strip()
    if front.get("source") != "claude-ai-export":
        return None
    body = raw[m.end():]
    title_m = re.match(r"\s*# (.+)\n", body)
    title = title_m.group(1).strip() if title_m else "Untitled"

    # Split body on the role markers; everything between two markers is one message.
    idxs = []
    for mark, role in ((USER_MARK, "user"), (ASST_MARK, "assistant")):
        for mm in re.finditer(re.escape(mark) + r"\n", body):
            idxs.append((mm.start(), role))
    idxs.sort()
    messages = []
    for i, (start, role) in enumerate(idxs):
        end = idxs[i + 1][0] if i + 1 < len(idxs) else len(body)
        chunk = body[start + len(ASST_MARK) + 1:end]  # marker length is same for both
        # drop the trailing separator rule if present
        chunk = re.sub(r"\n-{3,}\s*$", "\n", chunk)
        text = chunk.strip()
        if text:
            messages.append({"role": role, "content": text})
    return {
        "source_id": front.get("source_id", ""),
        "title": title,
        "created": front.get("created", ""),
        "updated": front.get("updated", ""),
        "messages": messages,
    }


def date_to_epoch(d: str, fallback: float) -> float:
    try:
        return datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
    except Exception:
        return fallback


def build_payload() -> tuple[list[dict], dict]:
    state = {}
    if os.path.exists(STATE_PATH) and os.path.getsize(STATE_PATH):
        with open(STATE_PATH) as f:
            state = json.load(f)
    now = time.time()
    sessions, new_state = [], dict(state)
    for name in sorted(os.listdir(CONV_DIR)):
        if not name.endswith(".md"):
            continue
        note = parse_note(os.path.join(CONV_DIR, name))
        if not note or not note["source_id"] or not note["messages"]:
            continue
        sid = note["source_id"]
        prev = state.get(sid)
        if prev and prev.get("updated") == note["updated"]:
            continue  # unchanged since last import
        version = (prev.get("version", 1) + 1) if prev else 1
        session_id = f"claude-{sid}" if version == 1 else f"claude-{sid}-v{version}"
        started = date_to_epoch(note["created"], now)
        ended = date_to_epoch(note["updated"], None)
        sessions.append({
            "id": session_id,
            "title": f"{note['title'][:90]} [{sid[:8]}]",
            "started_at": started,
            "ended_at": ended,
            "messages": [
                {"role": msg["role"], "content": msg["content"], "timestamp": started + i}
                for i, msg in enumerate(note["messages"])
            ],
            "model_config": {
                "provenance": {
                    "source": "claude-ai-export",
                    "source_conversation_id": sid,
                    "updated": note["updated"],
                    "note": note_title_path(name),
                    "evidence_class": "raw-transcript",
                }
            },
        })
        new_state[sid] = {"updated": note["updated"], "version": version, "session_id": session_id,
                          "messages": len(note["messages"])}
    return sessions, new_state


def note_title_path(name: str) -> str:
    return f"ai-chats/claude/{name}"


def validate_isolated(payload: list[dict]) -> bool:
    """Run the production importer against a throwaway DB. No live writes."""
    import tempfile
    tmp = tempfile.mkdtemp(prefix="hermes-import-validate-")
    os.environ["HERMES_HOME"] = tmp
    if HERMES_SRC not in sys.path:
        sys.path.insert(0, HERMES_SRC)
    # hermes_yaml wants ruamel, which lives in the Hermes venv's site-packages.
    # The terminal tool re-executes scripts with an isolated interpreter (-I),
    # so venv site-packages may be missing from sys.path — locate and append it.
    try:
        import ruamel.yaml  # noqa: F401
    except ImportError:
        import glob as _glob
        for cand in _glob.glob(os.path.join(HOME, ".hermes", "installs", "*", "environments", "*", "venv", "lib", "python3.*", "site-packages")):
            if os.path.isdir(os.path.join(cand, "ruamel")) and cand not in sys.path:
                sys.path.append(cand)
                break
    import sqlite3
    import hermes_state
    import pathlib
    hermes_state.DEFAULT_DB_PATH = pathlib.Path(tmp) / "state.db"
    real_connect = sqlite3.Connection

    class GuardedConnection(real_connect):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            target = a[0] if a else kw.get("database", "")
            allowed = (":memory:",) or ()
            if target != ":memory:" and not os.path.realpath(str(target)).startswith(tmp):
                raise RuntimeError(f"blocked non-test db path: {target}")

    sqlite3.Connection = GuardedConnection
    sqlite3.connect = lambda *a, **kw: GuardedConnection(*a, **kw)
    from hermes_state import SessionDB
    db = SessionDB(db_path=hermes_state.DEFAULT_DB_PATH)
    result = db.import_sessions(payload)
    ok = result.get("ok", False) in (True, None) and not result.get("errors")
    print(f"[validate] isolated import: {json.dumps(result)[:300]}")
    # integrity + counts
    import sqlite3 as s3
    conn = s3.connect(os.path.join(tmp, "state.db"))
    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    fk = conn.execute("PRAGMA foreign_key_check").fetchall()
    n_sess = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
    conn.close()
    print(f"[validate] integrity={integrity} fk_violations={len(fk)} sessions={n_sess}/{len(payload)}")
    return ok and integrity == "ok" and not fk


def import_live(payload: list[dict]) -> None:
    if HERMES_SRC not in sys.path:
        sys.path.insert(0, HERMES_SRC)
    try:
        import ruamel.yaml  # noqa: F401
    except ImportError:
        import glob as _glob
        for cand in _glob.glob(os.path.join(HOME, ".hermes", "installs", "*", "environments", "*", "venv", "lib", "python3.*", "site-packages")):
            if os.path.isdir(os.path.join(cand, "ruamel")) and cand not in sys.path:
                sys.path.append(cand)
                break
    from hermes_state import SessionDB, DEFAULT_DB_PATH
    db = SessionDB(db_path=DEFAULT_DB_PATH)
    result = db.import_sessions(payload)
    print(f"[import] {json.dumps(result)[:400]}")
    if not result.get("ok", True) or result.get("errors"):
        print("[import] NOT marking state — fix errors and rerun", file=sys.stderr)
        sys.exit(1)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="validate in isolated DB, write nothing")
    args = ap.parse_args()

    sessions, new_state = build_payload()
    total_msgs = sum(len(s["messages"]) for s in sessions)
    print(f"payload: {len(sessions)} sessions, {total_msgs} messages")
    if not sessions:
        print("nothing new to import")
        return 0
    if len(sessions) > MAX_SESSIONS or total_msgs > MAX_TOTAL_MESSAGES:
        print(f"payload exceeds importer limits (sessions>{MAX_SESSIONS} or msgs>{MAX_TOTAL_MESSAGES})", file=sys.stderr)
        return 1
    for s in sessions:
        if len(s["messages"]) > MAX_MESSAGES_PER_SESSION:
            print(f"session {s['id']} exceeds per-session message cap", file=sys.stderr)
            return 1

    with open(PAYLOAD_PATH, "w") as f:
        for s in sessions:
            f.write(json.dumps(s, ensure_ascii=False) + "\n")
    print(f"payload written: {PAYLOAD_PATH}")

    if args.dry_run:
        ok = validate_isolated(sessions)
        print("dry-run:", "PASS" if ok else "FAIL")
        return 0 if ok else 1

    import_live(sessions)
    with open(STATE_PATH, "w") as f:
        json.dump(new_state, f, indent=1)
    print(f"state updated: {len(new_state)} conversations tracked")
    return 0


if __name__ == "__main__":
    sys.exit(main())

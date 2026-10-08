#!/usr/bin/env python3
"""
claude_dump_ingest.py — Claude data-export ingest for the Obsidian/QMD vault.

Two ways in:

1. ZIP drop: drop any Claude export ZIP in ~/migrations/inbox-claude/
   (legacy single-dump shape with conversations.json / memories.json, or the
   new category batches emitted by claude_manifest_fetch.py).

2. Manifest drop: drop the manifest.json (Claude's export manifest with
   one-time download URLs) in ~/migrations/inbox-claude/ — the watcher
   downloads each export_url once, saves the ZIPs, and ingests them.

Idempotent: deterministic IDs mean a re-run of the same data overwrites the
same output files with the same content. Processed archives move to
~/migrations/processed/, failures to ~/migrations/failed/ (with the manifest,
so one-time URLs are never burned silently: check failed/ before re-dropping).

Vault destinations by category:
  conversations → ai-chats/claude/        (transcript per conversation)
  memories      → memory/claude-imported/ (verbatim, assistant-curated evidence)
  projects      → memory/claude-imported/projects/
  feedback      → memory/claude-imported/feedback/
  light_metadata/other → memory/claude-imported/metadata/ (preserve-only)
"""
import hashlib
import json
import os
import re
import shutil
import sys
import time
import urllib.request
import zipfile

HOME = os.path.expanduser("~")
INBOX = os.path.join(HOME, "migrations", "inbox-claude")
PROCESSED = os.path.join(HOME, "migrations", "processed")
FAILED = os.path.join(HOME, "migrations", "failed")
VAULT = os.environ.get("OBSIDIAN_VAULT_PATH", os.path.join(HOME, "Documents", "Obsidian Vault"))
QMD = os.path.join(HOME, ".local", "bin", "qmd")

AI_CHATS = os.path.join(VAULT, "ai-chats", "claude")
MEM_DIR = os.path.join(VAULT, "memory", "claude-imported")
PROJECTS_DIR = os.path.join(MEM_DIR, "projects")
FEEDBACK_DIR = os.path.join(MEM_DIR, "feedback")
METADATA_DIR = os.path.join(MEM_DIR, "metadata")

for d in (INBOX, PROCESSED, FAILED, AI_CHATS, MEM_DIR, PROJECTS_DIR, FEEDBACK_DIR, METADATA_DIR):
    os.makedirs(d, exist_ok=True)

# ---------------------------------------------------------------- redaction
SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_\-]{16,}"),            # OpenAI-style keys
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{16,}"),        # Anthropic keys
    re.compile(r"AKIA[0-9A-Z]{16}"),                  # AWS
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),        # GitHub tokens
    re.compile(r"xox[baprs]-[A-Za-z0-9\-]{10,}"),     # Slack
    re.compile(r"Bearer\s+[A-Za-z0-9_\-.=]{20,}"),    # Bearer headers
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),  # JWTs
    re.compile(r"(?i)(api[_-]?key|secret|password|token)\s*[=:]\s*['\"]?[A-Za-z0-9_\-]{12,}"),
]


def redact(text: str) -> str:
    if not text:
        return ""
    for pat in SECRET_PATTERNS:
        text = pat.sub("[REDACTED]", text)
    return text


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def slugify(s: str, fallback: str) -> str:
    s = re.sub(r"[^\w\s-]", "", s or "").strip().lower()
    s = re.sub(r"[\s_]+", "-", s)[:60]
    return s or fallback


# Counters for idempotence reporting (per-process; reset per zip in process_zip).
NOTE_STATS = {"written": 0, "unchanged": 0}


def write_note(path: str, front: dict, body: str) -> bool:
    lines = ["---"]
    for k, v in front.items():
        lines.append(f"{k}: {v}")
    lines.append("---")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    content = "\n".join(lines) + "\n\n" + body + "\n"
    # Idempotence: if the note exists and only the volatile `imported` date
    # differs, leave the file untouched — mtime unchanged means qmd update
    # won't re-chunk it and qmd embed won't re-embed it.
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            existing = f.read()
        pat = re.compile(r"^imported: \S+$", re.M)
        if pat.sub("imported: X", content) == pat.sub("imported: X", existing):
            NOTE_STATS["unchanged"] += 1
            return False
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(content)
    os.replace(tmp, path)
    os.chmod(path, 0o600)
    NOTE_STATS["written"] += 1
    return True


# ---------------------------------------------------------------- conversations
def message_text(msg: dict) -> str:
    """Prefer structured text blocks; exclude thinking/tool payloads; top-level text as fallback."""
    parts = []
    content = msg.get("content")
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text" and block.get("text"):
                parts.append(block["text"])
    if not parts and isinstance(msg.get("text"), str) and msg["text"]:
        parts.append(msg["text"])
    return "\n\n".join(parts).strip()


def emit_conversation(conv: dict, dump_hash: str) -> tuple[str, int, int]:
    conv_uuid = conv.get("uuid") or sha256(json.dumps(conv.get("name", ""), sort_keys=True).encode())
    short_id = sha256(conv_uuid.encode())
    title = slugify(conv.get("name") or "untitled", short_id)
    created = (conv.get("created_at") or "")[:10]
    out_path = os.path.join(AI_CHATS, f"{created or 'undated'}-{title}-{short_id}.md")

    rendered, skipped = [], 0
    for msg in conv.get("chat_messages", []):
        text = message_text(msg)
        if not text:
            skipped += 1
            continue
        who = "## 🧑 User" if msg.get("sender") == "human" else "## 🤖 Claude"
        rendered.append(f"{who}\n\n{text}")

    body = redact("\n\n---\n\n".join(rendered))
    n_msgs = len(conv.get("chat_messages", []))
    front = {
        "source": "claude-ai-export",
        "source_id": conv_uuid,
        "dump": dump_hash,
        "created": created,
        "updated": (conv.get("updated_at") or "")[:10],
        "messages": n_msgs,
        "imported": time.strftime("%Y-%m-%d"),
        "evidence": "raw-transcript",
        "tags": "[ai-chat, claude]",
    }
    # No "Imported from Claude.ai" boilerplate in the body — provenance lives in frontmatter.
    write_note(out_path, front, body)
    return out_path, len(rendered), skipped


# ---------------------------------------------------------------- memories
def emit_memories(mem, dump_hash: str) -> int:
    if isinstance(mem, dict):
        items = mem.get("conversations_memory") or mem.get("memories") or []
        if isinstance(items, dict):
            items = [items]
    elif isinstance(mem, list):
        items = mem
    else:
        items = [mem]
    count = 0
    for i, item in enumerate(items):
        if isinstance(item, dict):
            text = item.get("text") if isinstance(item.get("text"), str) and item.get("text") else json.dumps(item, ensure_ascii=False)
        else:
            text = str(item)
        text = redact(text)
        short = sha256(text.encode())
        path = os.path.join(MEM_DIR, f"claude-memory-{i:02d}-{short}.md")
        front = {
            "source": "claude-memory-export",
            "source_id": f"claude-memory-{i}",
            "dump": dump_hash,
            "evidence": "assistant-curated",
            "imported": time.strftime("%Y-%m-%d"),
            "tags": "[claude-memory, verbatim]",
        }
        write_note(path, front, f"# Claude memory (verbatim import)\n\n{text}")
        count += 1
    return count


# ---------------------------------------------------------------- generic category JSON
def emit_generic(records, category: str, dump_hash: str, out_dir: str) -> int:
    """Verbatim-preserve JSON records from projects/feedback/metadata as notes."""
    if records is None:
        return 0
    if isinstance(records, (str, int, float, bool)):
        records = [records]
    if isinstance(records, dict):
        records = [records]
    count = 0
    for i, rec in enumerate(records):
        if isinstance(rec, dict) and isinstance(rec.get("text"), str) and rec.get("text"):
            text = rec["text"]
        else:
            text = json.dumps(rec, indent=2, ensure_ascii=False)
        text = redact(text)
        short = sha256(f"{category}:{i}:{text}".encode())
        name_hint = ""
        if isinstance(rec, dict):
            name_hint = slugify(str(rec.get("name") or rec.get("title") or rec.get("uuid") or ""), "")
        path = os.path.join(out_dir, f"{category}-{name_hint + '-' if name_hint else ''}{i:03d}-{short}.md")
        front = {
            "source": f"claude-export-{category}",
            "source_id": f"{category}-{i}",
            "dump": dump_hash,
            "evidence": "assistant-curated" if category in ("projects", "feedback", "memories") else "preserve-only",
            "imported": time.strftime("%Y-%m-%d"),
            "tags": f"[claude-export, {category}]",
        }
        write_note(path, front, f"# Claude export: {category} ({i})\n\n```json\n{text}\n```")
        count += 1
    return count


# ---------------------------------------------------------------- ZIP processing
JSON_MEMBER_MAP = {
    "conversations.json": "conversations",
    "memories.json": "memories",
    "projects.json": "projects",
    "feedback.json": "feedback",
    "light_metadata.json": "light_metadata",
}


def process_zip(zip_path: str, dump_hash: str | None = None) -> dict:
    name = os.path.basename(zip_path)
    if dump_hash is None:
        with open(zip_path, "rb") as f:
            dump_hash = sha256(f.read())
    NOTE_STATS["written"] = 0
    NOTE_STATS["unchanged"] = 0

    with zipfile.ZipFile(zip_path) as z:
        names = z.namelist()
        if any(n.startswith("/") or ".." in n or "\x00" in n for n in names):
            raise ValueError("unsafe zip member path")

        stats = {}
        for member, category in JSON_MEMBER_MAP.items():
            if member not in names:
                continue
            data = json.loads(z.read(member))
            if category == "conversations":
                stats["conversations"] = len(data)
                stats["messages"] = sum(emit_conversation(c, dump_hash)[1] for c in data)
            elif category == "memories":
                stats["memories"] = emit_memories(data, dump_hash)
            elif category == "projects":
                stats["projects"] = emit_generic(data, "projects", dump_hash, PROJECTS_DIR)
            elif category == "feedback":
                stats["feedback"] = emit_generic(data, "feedback", dump_hash, FEEDBACK_DIR)
            else:
                stats[category] = emit_generic(data, category, dump_hash, METADATA_DIR)

        # Per-item members (e.g. "memories/<uuid>.json", "projects/<uuid>.json",
        # "reflections/<uuid>.json") and unknown JSON members: preserve verbatim.
        CAT_DIRS = {"projects": PROJECTS_DIR, "feedback": FEEDBACK_DIR, "reflections": FEEDBACK_DIR}
        for member in names:
            if not member.endswith(".json") or member in JSON_MEMBER_MAP:
                continue
            if member.startswith("users") or "login" in member:
                continue
            try:
                data = json.loads(z.read(member))
            except Exception:
                continue
            seg = member.split("/", 1)[0] if "/" in member else member[:-5]
            if seg == "memories" and isinstance(data, dict):
                # memories/<uuid>.json: {conversations_memory, memory_files, account_uuid}
                stats["memories"] = stats.get("memories", 0) + emit_memories(data, dump_hash)
                if isinstance(data.get("memory_files"), list) and data["memory_files"]:
                    stats["memory_files"] = emit_generic(data["memory_files"], "memory_files", dump_hash, MEM_DIR)
            elif seg in CAT_DIRS and isinstance(data, dict):
                emitted = 0
                for key in ("reflections", "feedback", "projects"):
                    if isinstance(data.get(key), list) and data[key]:
                        emitted += emit_generic(data[key], key, dump_hash, CAT_DIRS[seg])
                if not emitted:
                    # Single project object: {uuid, name, description, prompt_template, ...}
                    emitted = emit_generic([data], seg, dump_hash, CAT_DIRS[seg])
                stats[seg] = stats.get(seg, 0) + emitted
            else:
                stats[f"other:{seg}"] = emit_generic(data, seg, dump_hash, METADATA_DIR)

    stats["notes_written"] = NOTE_STATS["written"]
    stats["notes_unchanged"] = NOTE_STATS["unchanged"]
    print(f"[{name}] dump={dump_hash[:16]} -> {stats}", flush=True)
    return stats


# ---------------------------------------------------------------- manifest handling
def fetch_manifest(manifest_path: str) -> list[str]:
    """Download each export_url once. Returns paths of downloaded ZIPs (ingested next)."""
    with open(manifest_path, "rb") as f:
        manifest_raw = f.read()
    manifest = json.loads(manifest_raw)
    dump_hash = sha256(manifest_raw)
    downloaded = []
    errors = []
    for entry in manifest.get("data_files", []):
        url = (entry.get("export_url") or "").strip()
        # The chat surface may wrap URLs as @url:`...` — unwrap before validation.
        m = re.match(r"^@url:`(.+)`$", url)
        if m:
            url = m.group(1)
        entry["export_url"] = url
        filename = entry.get("filename") or f"export-{entry.get('batch_index', 0)}.zip"
        category = entry.get("category", "unknown")
        _allowed = ("https://claude.ai/export/", os.environ.get("CLAUDE_EXPORT_URL_PREFIX", "https://claude.ai/export/"))
        if not url.startswith(_allowed):
            errors.append(f"{filename}: non-claude.ai URL skipped")
            continue
        dest = os.path.join(INBOX, filename)
        if os.path.exists(dest):
            # already downloaded in a previous pass — don't burn a one-time URL
            downloaded.append(dest)
            continue
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "claude-vault-ingest/1.0"})
            with urllib.request.urlopen(req, timeout=300) as resp:
                data = resp.read()
            if len(data) < 100 or data[:2] != b"PK":
                raise ValueError(f"not a ZIP ({len(data)} bytes: {data[:60]!r})")
            with open(dest + ".part", "wb") as f:
                f.write(data)
            os.replace(dest + ".part", dest)
            downloaded.append(dest)
            print(f"[manifest {dump_hash}] downloaded {filename} ({category}, {len(data)} bytes)", flush=True)
        except Exception as e:
            errors.append(f"{filename}: {e}")
    if errors:
        print(f"[manifest {dump_hash}] ERRORS: " + "; ".join(errors), file=sys.stderr, flush=True)
    return downloaded


def subprocess_run_qmd() -> None:
    import subprocess
    if os.path.exists(QMD):
        subprocess.run([QMD, "update"], capture_output=True, timeout=1800)
        subprocess.run([QMD, "embed"], capture_output=True, timeout=1800)


def main() -> int:
    entries = sorted(os.listdir(INBOX))
    zips = [os.path.join(INBOX, f) for f in entries if f.lower().endswith("zip")]
    if not zips:
        return 0

    # ZIP-only pipeline: manifests are no longer processed (export URLs proved
    # un-fetchable from a server — Cloudflare bot wall, account-bound links).
    # ZIPs are expected to be downloaded by the user and dropped in directly.

    for zp in zips:
        dest_dir = FAILED
        try:
            process_zip(zp)
            dest_dir = PROCESSED
        except Exception as e:
            print(f"[{os.path.basename(zp)}] FAILED: {e}", file=sys.stderr, flush=True)
        finally:
            stamp = time.strftime("%Y%m%d-%H%M%S")
            try:
                shutil.move(zp, os.path.join(dest_dir, f"{stamp}-{os.path.basename(zp)}"))
            except Exception:
                pass

    subprocess_run_qmd()
    return 0


if __name__ == "__main__":
    sys.exit(main())

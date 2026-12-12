"""Filament adapter: reads Filament's local request log (read-only).

Filament (https://filamentdev.com) is a desktop app and local gateway. It writes one JSON record per
request to requests.jsonl. Only these fields are taken from a record: id, ts, status, tokens, cost, model,
route, upstream, upstreamModel, clientSession and the url prefix. Everything else on the line (the user's
email and plan, file paths, prompt and command text) is dropped as soon as the line is parsed and is never
stored, logged or shown. Lines can be long, so the file is read line by line.

Filament's own agent loop writes a second record (upstream "agent-loop") for every real upstream call, with
the same token counts, so those are skipped. Requests made by a coding agent that Filament drives (opencode,
Codex, Claude Code, Cursor ...) are skipped too: that agent's own reader counts them. A request made by
another harness pointed at Filament's local endpoint is skipped when its user agent names that harness.
"""

import json
import os
import re

from collector import labels, providers, util
from collector.effort import normalise_effort
from collector.schema import UsageRecord

PLATFORM = providers.OTHER
DAYS = 30
OFFSET_KEY = "filament:offset"
SESSION_SPLIT_KEY = "filament:session_split"
LOG_NAME = "requests.jsonl"
RUNS_DIR = "runs"
SPACES_DIR = "spaces"
MAX_LINE = 32 * 1024 * 1024
# Filament's upstream id -> the provider id the dashboard uses. jjs and jjs-ai are the same gateway.
PROVIDER_ALIASES = {"jjs": "jjs-ai", "jjs-ai": "jjs-ai"}
# Filament can drive these coding agents; their own readers already count the requests.
CODING_AGENTS = (
    "opencode",
    "codex",
    "claude-code",
    "claude-agent",
    "cursor",
    "cursor-acp",
    "gemini",
    "gemini-cli",
    "qoder",
    "antigravity",
    "devin",
    "pi",
    "aider",
    "goose",
)
SKIP_UPSTREAM = ("agent-loop",)
# A user agent naming a harness Token Burn already reads means that harness's own reader counts the request.
OTHER_HARNESS_UA = (
    "opencode",
    "ai-sdk",
    "claude-cli",
    "claude-code",
    "codex",
    "cursor",
    "pi-coding-agent",
)
COUNT_STATUSES = ("ok", "error", "aborted")


def _s(v):
    return v if isinstance(v, str) else ""


def _int(v):
    return (
        int(v)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0
        else 0
    )


def _off():
    return (
        1
        if os.environ.get("TOKEN_BURN_FILAMENT", "").strip().lower()
        in ("0", "off", "false", "no")
        else 0
    )


def installed():
    """Filament is present once it has made its data folder (TOKEN_BURN_FILAMENT=0 turns the reader off)."""
    return not _off() and util.filament_dir().is_dir()


def split_model_effort(model, upstream_model):
    """(base model, effort suffix) from the asked name and the bare upstream model.

    'jjs/jjs-agent-xhigh' + 'jjs-agent' -> ('jjs-agent', 'xhigh'). The suffix is taken only when it follows
    the upstream model and a hyphen, so a real model name ending in '-max' is never read as an effort.
    """
    name = _s(model).strip()
    if name.startswith("agent:"):
        name = name.split(":", 1)[1].strip()
    if "/" in name:
        name = name.split("/", 1)[1].strip() or name
    base = _s(upstream_model).strip().split("/")[-1]
    return labels.split_suffix(name, base)


def _title_from_log_text(text):
    """The chat title Filament records in a space log line such as “My chat” finished a turn."""
    if not isinstance(text, str):
        return ""
    m = re.match(r"^[\u201c\"']?(.*?)[\u201d\"']\s+finished\b", text, re.S)
    if m:
        return m.group(1).strip()
    return text.split(" finished", 1)[0].strip(" \u201c\u201d\"'")


def _chain_titles(root):
    """{chain id: chat title} from Filament's space logs, newest title per chain."""
    out = {}
    for path in sorted((root / SPACES_DIR).glob("*.json")):
        try:
            with open(path, "r", encoding="utf-8") as f:
                doc = json.load(f)
        except (OSError, ValueError):
            continue
        log = doc.get("log") if isinstance(doc, dict) else None
        for entry in log if isinstance(log, list) else []:
            if not isinstance(entry, dict):
                continue
            key, text, at = entry.get("key"), entry.get("text"), entry.get("at") or 0
            if not (
                isinstance(key, str)
                and key.startswith("finished:")
                and isinstance(text, str)
            ):
                continue
            title = _title_from_log_text(text)
            chain = key.split(":", 1)[1].strip()
            if title and (chain not in out or at >= out[chain][1]):
                out[chain] = (title, at)
    return {chain: value[0] for chain, value in out.items()}


def _run_info(root, run_id, cache):
    """The first line (run-start) of runs/<run_id>.jsonl: kind, parent, title, chain and project root."""
    if run_id in cache:
        return cache[run_id]
    info = None
    path = root / RUNS_DIR / (run_id + ".jsonl")
    if run_id and path.is_file():
        try:
            with open(path, "r", encoding="utf-8") as f:
                entry = json.loads(f.readline())
            if isinstance(entry, dict):
                meta = entry.get("meta") if isinstance(entry.get("meta"), dict) else {}
                info = {
                    "kind": _s(entry.get("kind")),
                    "parent": _s(entry.get("parentId")),
                    "title": _s(entry.get("title")),
                    "chain": _s(meta.get("chain")),
                    "root": _s(meta.get("root")),
                }
        except (OSError, ValueError):
            info = None
    cache[run_id] = info
    return info


def _session_name(root, agent_of, chains, cache):
    """(session id, title, title source) for one agent run.

    A subagent's usage is filed under its parent chat, so one chat is one session. The title is the chat
    title Filament keeps in its space log, the subagent's own name, or the project folder it ran in.
    """
    if not agent_of:
        return "", "", ""
    info = _run_info(root, agent_of, cache)
    sid = agent_of
    subagent_title = ""
    if info and info["kind"] == "subagent":
        subagent_title = info["title"]
        parent = _run_info(root, info["parent"], cache) if info["parent"] else None
        if parent:
            info, sid = parent, info["parent"]
    if not info:
        return sid, "", ""
    if info["chain"] in chains:
        return sid, chains[info["chain"]], "app"
    if info["root"]:
        return sid, os.path.basename(info["root"].rstrip("\\/")), "project"
    if subagent_title:
        return sid, subagent_title, "app"
    return sid, "", ""


def _session_split(store):
    """Once: rows stored before sessions were named are dropped and re-read under their run ids."""
    if store.kv_get(SESSION_SPLIT_KEY):
        return
    store.drop_model_prefix(PLATFORM, "filament/")
    store.drop_seen_prefix(PLATFORM, "fil|")
    store.kv_set(OFFSET_KEY, 0)
    store.kv_set(SESSION_SPLIT_KEY, 1)
    store.commit()


def _record(rec, now):
    """A UsageRecord for one parsed line, or None when the line is not a request this reader counts."""
    if not isinstance(rec, dict):
        return None
    status = _s(rec.get("status")).strip().lower()
    if status and status not in COUNT_STATUSES:
        return None
    tok = rec.get("tokens") if isinstance(rec.get("tokens"), dict) else {}
    i, o = _int(tok.get("input")), _int(tok.get("output"))
    cr, cw = _int(tok.get("cacheRead")), _int(tok.get("cacheWrite"))
    if i + o + cr + cw <= 0:
        return None
    upstream = _s(rec.get("upstream")).strip().lower()
    if not upstream or upstream in SKIP_UPSTREAM or upstream in CODING_AGENTS:
        return None
    if _s(rec.get("url")).strip().lower().startswith("acp://"):
        return None
    ua = _s(rec.get("ua")).strip().lower()
    if any(n in ua for n in OTHER_HARNESS_UA):
        return None
    ts = util.parse_ts(rec.get("ts"))
    if ts is None or ts < now - DAYS * 86400 or ts > now + 300:
        return None
    provider = PROVIDER_ALIASES.get(upstream, upstream)
    plat = providers.platform_of_provider(provider) or PLATFORM
    model, effort = split_model_effort(rec.get("model"), rec.get("upstreamModel"))
    model = model or "unknown"
    if plat == PLATFORM:
        label = labels.harness_label("filament", provider, model, effort)
        effort_field = ""
    else:
        label = model
        effort_field = normalise_effort(effort)
        if effort_field == "default":
            effort_field = ""
    rid = _s(rec.get("id")).strip()
    client_session = _s(rec.get("clientSession")).strip()
    agent_of = _s(rec.get("agentOf")).strip()
    return {
        "platform": plat,
        "key": "fil|%s" % (rid or "%s|%s|%.3f" % (provider, model, ts)),
        "session": client_session or agent_of,
        "client_session": client_session,
        "agent_of": agent_of,
        "model": label,
        "effort": effort_field,
        "input": i,
        "output": o,
        "cache_read": cr,
        "cache_write": cw,
        "cost": float(rec.get("cost"))
        if isinstance(rec.get("cost"), (int, float))
        else 0.0,
        "ts": ts,
    }


def _lines(path, start):
    """Yield (end offset, complete line bytes) from start. A half-written last line is left for the next pass."""
    pos = start
    with open(path, "rb") as f:
        f.seek(pos)
        while True:
            line = f.readline(MAX_LINE + 1)
            if not line:
                return
            if len(line) > MAX_LINE:
                while line and not line.endswith(b"\n"):
                    line = f.readline(MAX_LINE)
                pos = f.tell()
                continue
            if not line.endswith(b"\n"):
                return
            pos += len(line)
            yield pos, line


def collect(store, now, log, backfill=False):
    if _off():
        return {"status": "off", "meta": {}}
    path = util.filament_dir() / LOG_NAME
    if not path.is_file():
        return {"status": "Filament request log not found", "meta": {}}
    try:
        _session_split(store)
        root = util.filament_dir()
        chains = _chain_titles(root)
        run_cache = {}
        size = path.stat().st_size
        off = 0 if backfill else int(store.kv_get(OFFSET_KEY) or 0)
        if (
            size < off
        ):  # truncated or rotated: read it again (seen keys stop any double count)
            off = 0
        requests = 0
        for end, line in _lines(path, off):
            try:
                rec = _record(json.loads(line), now)
            except (ValueError, UnicodeDecodeError):
                rec = None
            if rec is not None:
                if rec["agent_of"] and not rec["client_session"]:
                    sid, title, source = _session_name(
                        root, rec["agent_of"], chains, run_cache
                    )
                    rec["session"] = sid
                    if sid and title:
                        store.upsert_session_title(
                            rec["platform"], sid, title, source, rec["ts"]
                        )
                if store.seen_add(rec["platform"], rec["key"], int(rec["ts"] // 60)):
                    store.add_usage(
                        UsageRecord(
                            platform=rec["platform"],
                            agent_kind="primary",
                            agent_id="",
                            session_id=rec["session"],
                            model=rec["model"],
                            effort_level=rec["effort"],
                            input_tokens=rec["input"],
                            output_tokens=rec["output"],
                            cache_read_tokens=rec["cache_read"],
                            cache_write_tokens=rec["cache_write"],
                            cost_usd=rec["cost"],
                            timestamp=rec["ts"],
                            requests=1,
                        )
                    )
                    requests += 1
            off = end
        store.kv_set(OFFSET_KEY, off)
        store.commit()
        return {"status": "ok", "meta": {"requests": requests}}
    except OSError as e:
        if log:
            log.warning("filament adapter: %s", type(e).__name__)
        return {"status": "Filament request log unreadable", "meta": {}}
    except Exception as e:  # never raise into the scheduler
        if log:
            log.error("filament adapter failed: %s", type(e).__name__)
        return {
            "status": "Filament collection failed (%s)" % type(e).__name__,
            "meta": {},
        }

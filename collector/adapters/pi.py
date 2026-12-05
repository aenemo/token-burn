"""Pi adapter: reads Pi's local session files (read-only).

Pi (https://docs.pi.dev) keeps one JSONL file per session under sessions/--<path>--/<time>_<session>.jsonl.
A file is read once and then only from where the last pass stopped; if it shrank it is read again (the seen
keys stop any double count). Message text is never stored or logged.

Counted: an assistant message's usage (reasoning is already inside output, so it is not added again), a
toolResult's nested usage for work the tool did, a usage entry written by an extension, and the optional
usage of a compaction or branch_summary entry. Provider and model come from the assistant message itself,
never from model_change, because a virtual model's change entry names a different model from the one that
answered.
"""

import json
import os
from pathlib import Path

from collector import labels, providers, util
from collector.effort import normalise_effort
from collector.schema import UsageRecord

PLATFORM = providers.OTHER
DAYS = 30
STATE_KEY = "pi:state"
MAX_LINE = 32 * 1024 * 1024
RECENT = 20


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
        if os.environ.get("TOKEN_BURN_PI", "").strip().lower()
        in ("0", "off", "false", "no")
        else 0
    )


def installed():
    """Pi is present once it has made its sessions folder (TOKEN_BURN_PI=0 turns the reader off)."""
    return not _off() and util.pi_sessions_dir().is_dir()


def _usage(u):
    """(input, output, cache_read, cache_write, cost) or None. reasoning is inside output; never added."""
    if not isinstance(u, dict):
        return None
    i, o = _int(u.get("input")), _int(u.get("output"))
    cr, cw = _int(u.get("cacheRead")), _int(u.get("cacheWrite"))
    if i + o + cr + cw <= 0:
        return None
    cost = u.get("cost")
    total = cost.get("total") if isinstance(cost, dict) else 0
    return i, o, cr, cw, float(total) if isinstance(total, (int, float)) else 0.0


def _ts(entry, message=None):
    if isinstance(message, dict):
        t = util.parse_ts(message.get("timestamp"))
        if t is not None:
            return t
    return util.parse_ts(entry.get("timestamp"))


def _target(provider, model, effort):
    """(platform, model label, effort field). Other rows carry harness/provider/model-effort in the label."""
    provider = _s(provider).strip()
    plat = providers.platform_of_provider(provider) or PLATFORM
    model = _s(model).strip() or "unknown"
    e = normalise_effort(effort)
    if e == "default":
        e = ""
    if plat == PLATFORM:
        return plat, labels.harness_label("pi", provider or "unknown", model, e), ""
    return plat, model, e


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


def _sid_from_stem(path):
    stem = Path(path).stem
    return stem.split("_", 1)[-1] if "_" in stem else stem


def collect(store, now, log, backfill=False):
    if _off():
        return {"status": "off", "meta": {}}
    root = util.pi_sessions_dir()
    if not root.is_dir():
        return {"status": "Pi sessions folder not found", "meta": {}}
    try:
        states = store.kv_get(STATE_KEY)
        states = dict(states) if isinstance(states, dict) else {}
        cutoff = now - DAYS * 86400
        requests = 0
        for path in sorted(root.glob("*/*.jsonl")):
            key = str(path)
            st = states.get(key) if isinstance(states.get(key), dict) else {}
            try:
                size = path.stat().st_size
            except OSError:
                continue
            off = 0 if backfill else int(st.get("off") or 0)
            if (
                size < off
            ):  # truncated or replaced: read it again (seen keys stop double counting)
                off = 0
            if off == size:
                continue
            sid = _s(st.get("sid")) or _sid_from_stem(path)
            provider, model = _s(st.get("provider")), _s(st.get("model"))
            mc_provider = _s(st.get("mc_provider")) or provider
            mc_model = _s(st.get("mc_model")) or model
            name, cwd = _s(st.get("name")), _s(st.get("cwd"))
            recent = [
                r for r in st.get("recent") or [] if isinstance(r, list) and len(r) == 3
            ][-RECENT:]
            plats = set()

            def emit(plat, label, effort, usage, ts, ident):
                nonlocal requests
                u = _usage(usage)
                if u is None or ts is None or ts < cutoff or ts > now + 300:
                    return
                if not store.seen_add(plat, "pi|%s|%s" % (sid, ident), int(ts // 60)):
                    return
                store.add_usage(
                    UsageRecord(
                        platform=plat,
                        agent_kind="primary",
                        agent_id="",
                        session_id=sid,
                        model=label,
                        effort_level=effort,
                        input_tokens=u[0],
                        output_tokens=u[1],
                        cache_read_tokens=u[2],
                        cache_write_tokens=u[3],
                        cost_usd=u[4],
                        timestamp=ts,
                        requests=1,
                    )
                )
                plats.add(plat)
                requests += 1

            for end, line in _lines(path, off):
                try:
                    entry = json.loads(line)
                except (ValueError, UnicodeDecodeError):
                    entry = None
                if isinstance(entry, dict):
                    typ = _s(entry.get("type"))
                    msg = (
                        entry.get("message")
                        if isinstance(entry.get("message"), dict)
                        else None
                    )
                    ident = _s(entry.get("id")) or "line|%s" % end
                    if typ == "session":
                        sid = _s(entry.get("id")) or sid
                        cwd = _s(entry.get("cwd")) or cwd
                    elif typ == "session_info":
                        name = _s(entry.get("name")) or name
                    elif typ == "model_change":
                        provider = _s(entry.get("provider")) or provider
                        model = (
                            _s(entry.get("modelId")) or _s(entry.get("model")) or model
                        )
                        mc_provider, mc_model = provider, model
                    elif typ == "message" and msg is not None:
                        role = _s(msg.get("role"))
                        if role == "assistant":
                            provider = _s(msg.get("provider")) or provider
                            model = (
                                _s(msg.get("model"))
                                or _s(msg.get("responseModel"))
                                or model
                            )
                            recent.append([ident, provider, model])
                            recent = recent[-RECENT:]
                            plat, label, effort = _target(
                                provider, model, msg.get("thinkingLevel")
                            )
                            emit(
                                plat,
                                label,
                                effort,
                                msg.get("usage"),
                                _ts(entry, msg),
                                ident,
                            )
                        elif role == "toolResult":
                            u = msg.get("usage")
                            if isinstance(u, dict) and _usage(u):
                                parent = _s(entry.get("parentId"))
                                src = next(
                                    (r for r in reversed(recent) if r[0] == parent),
                                    None,
                                )
                                p_prov = src[1] if src else provider
                                p_model = src[2] if src else model
                                plat, label, eff = _target(p_prov, p_model, "")
                                emit(
                                    plat,
                                    label,
                                    eff,
                                    u,
                                    _ts(entry, msg),
                                    ident + "|tool",
                                )
                    elif typ == "usage":
                        p = _s(entry.get("provider")) or provider
                        m = _s(entry.get("model")) or model
                        plat, label, effort = _target(p, m, "")
                        emit(plat, label, effort, entry.get("usage"), _ts(entry), ident)
                    elif typ in ("compaction", "branch_summary"):
                        u = entry.get("usage")
                        if isinstance(u, dict) and _usage(u):
                            plat, label, effort = _target(mc_provider, mc_model, "")
                            emit(plat, label, effort, u, _ts(entry), ident)
                off = end

            if sid and (cwd or name):
                for plat in plats:
                    if cwd:
                        store.upsert_session_title(
                            plat, sid, Path(cwd).name, "project", now
                        )
                    if name:
                        store.upsert_session_title(plat, sid, name, "app", now)
            states[key] = {
                "off": off,
                "sid": sid,
                "provider": provider,
                "model": model,
                "mc_provider": mc_provider,
                "mc_model": mc_model,
                "name": name,
                "cwd": cwd,
                "recent": recent[-RECENT:],
            }
        store.kv_set(STATE_KEY, states)
        store.commit()
        return {"status": "ok", "meta": {"requests": requests}}
    except OSError as e:
        if log:
            log.warning("pi adapter: %s", type(e).__name__)
        return {"status": "Pi sessions unreadable", "meta": {}}
    except Exception as e:  # never raise into the scheduler
        if log:
            log.error("pi adapter failed: %s", type(e).__name__)
        return {"status": "Pi collection failed (%s)" % type(e).__name__, "meta": {}}

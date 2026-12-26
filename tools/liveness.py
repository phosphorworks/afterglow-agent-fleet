# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Ground-truth agent liveness classification for Agent Fleet.

Classifies coding agents into four ground-truth states:
    works  - live process with recent activity / working report
    waits  - live process waiting on user input, approval or error recovery
    quiet  - live process that is idle, done at its prompt, or silent past active_window
    gone   - exited, crashed, zombie ('Z'), PID reused, or stale with no live process

Modes:
    liveness.py check --socket SOCK --panes 1,2,3 [--state-dir DIR] [--proc-root DIR]
"""

import argparse
import hashlib
import json
import math
import os
import stat
import sys
import time

LIVENESS_STATES = ("works", "waits", "quiet", "gone")
ACTIVE_LOG_WINDOW = 120.0
QUIET_LOG_WINDOW = 600.0
STATE_MAX_AGE = 24 * 3600

# Shell and launcher wrappers skipped when walking from a hook up to the agent process.
_SHELL_WRAPPERS = frozenset({"sh", "dash", "bash", "zsh", "fish", "ksh", "ash", "env", "timeout", "nice", "nohup"})
_DEAD_PROC_STATES = frozenset({"Z", "X", "x"})
_WAIT_REPORTED = frozenset(
    {"blocked", "waiting", "waits", "input", "attention", "approval", "needs_input", "permission", "question", "error", "failed", "fail"}
)
_WORK_REPORTED = frozenset({"working", "running", "busy", "thinking", "active", "works"})
_QUIET_REPORTED = frozenset({"done", "finished", "complete", "completed", "ready", "idle", "quiet"})
_GONE_REPORTED = frozenset({"gone", "ended", "exited", "crashed", "stopped"})


def _valid_pid(pid):
    return isinstance(pid, int) and not isinstance(pid, bool) and pid > 0


def read_proc_stat(pid, proc_root="/proc"):
    """Reads /proc/<pid>/stat and returns {pid, comm, state, ppid, starttime}, or None."""
    if not _valid_pid(pid):
        return None
    stat_path = os.path.join(proc_root, str(pid), "stat")
    try:
        with open(stat_path, "r", encoding="utf-8", errors="replace") as fh:
            raw = fh.read(4096)
    except OSError:
        return None
    lparen = raw.find("(")
    rparen = raw.rfind(")")
    if lparen < 0 or rparen <= lparen:
        return None
    comm = raw[lparen + 1 : rparen]
    fields = raw[rparen + 2 :].split()
    # Field 3 is state (index 0), field 4 is ppid (index 1), field 22 is starttime (index 19).
    if len(fields) < 20:
        return None
    try:
        ppid = int(fields[1])
        starttime = int(fields[19])
    except ValueError:
        return None
    return {
        "pid": pid,
        "comm": comm,
        "state": fields[0],
        "ppid": ppid,
        "starttime": starttime,
    }


def is_pid_alive(pid, expected_starttime=None, expected_comm=None, proc_root="/proc"):
    """Checks /proc/<pid>/stat for liveness, rejecting zombies and PID reuse.

    Returns (alive: bool, reason: str).
    """
    info = read_proc_stat(pid, proc_root=proc_root)
    if info is None:
        return False, "missing"
    if info["state"] in _DEAD_PROC_STATES:
        return False, "zombie"
    if expected_starttime is not None and not isinstance(expected_starttime, bool):
        try:
            exp_st = int(expected_starttime)
        except (TypeError, ValueError, OverflowError):
            exp_st = None
        if exp_st is not None and exp_st > 0 and info["starttime"] != exp_st:
            return False, "pid_reused"
    if isinstance(expected_comm, str) and expected_comm:
        # Linux TASK_COMM_LEN truncates /proc/<pid>/stat comm to 15 UTF-8 bytes.
        actual = info["comm"]
        trunc = expected_comm.encode("utf-8")[:15].decode("utf-8", "ignore")
        if actual != expected_comm and actual != trunc:
            return False, "comm_mismatch"
    return True, "alive"


def find_agent_process(start_pid=None, proc_root="/proc", max_hops=4):
    """Finds the invoking agent process by walking up from start_pid past shell wrappers."""
    cur = os.getppid() if start_pid is None else start_pid
    first = read_proc_stat(cur, proc_root=proc_root)
    if first is None or first["state"] in _DEAD_PROC_STATES:
        return None
    info = first
    for _ in range(max_hops):
        if info["comm"] not in _SHELL_WRAPPERS:
            return info
        parent_pid = info["ppid"]
        if parent_pid <= 1 or parent_pid == info["pid"]:
            break
        parent = read_proc_stat(parent_pid, proc_root=proc_root)
        if parent is None or parent["state"] in _DEAD_PROC_STATES:
            break
        info = parent
    return None if info["comm"] in _SHELL_WRAPPERS else info


def find_host_process(start_pid=None, proc_root="/proc", max_hops=16):
    """Finds the enclosing Afterglow host process by walking ancestors, or None."""
    cur = os.getpid() if start_pid is None else start_pid
    info = read_proc_stat(cur, proc_root=proc_root)
    for _ in range(max_hops):
        if info is None or info["state"] in _DEAD_PROC_STATES:
            return None
        if info["comm"] == "afterglow":
            return {"pid": info["pid"], "starttime": info["starttime"]}
        parent_pid = info["ppid"]
        if parent_pid <= 1 or parent_pid == info["pid"]:
            return None
        info = read_proc_stat(parent_pid, proc_root=proc_root)
    return None


def session_log_age(session_log, now=None):
    """Returns age in seconds since session_log was last modified, or None if unavailable."""
    if not isinstance(session_log, str) or not session_log:
        return None
    try:
        st = os.stat(session_log)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    ts = time.time() if now is None else float(now)
    return max(0.0, ts - st.st_mtime)


def classify_liveness(
    pid=None,
    expected_starttime=None,
    expected_comm=None,
    session_log=None,
    reported_state="",
    ended=False,
    updated_at=None,
    now=None,
    active_window=ACTIVE_LOG_WINDOW,
    quiet_window=QUIET_LOG_WINDOW,
    proc_root="/proc",
):
    """Classifies an agent into 'works', 'waits', 'quiet', or 'gone'."""
    ts = time.time() if now is None else float(now)
    state = str(reported_state or "").strip().lower()
    if ended or state in _GONE_REPORTED:
        return "gone"

    log_age = session_log_age(session_log, now=ts)
    update_age = None
    if isinstance(updated_at, (int, float)) and not isinstance(updated_at, bool) and math.isfinite(updated_at) and updated_at > 0:
        update_age = max(0.0, ts - float(updated_at))

    if _valid_pid(pid):
        alive, _ = is_pid_alive(
            pid,
            expected_starttime=expected_starttime,
            expected_comm=expected_comm,
            proc_root=proc_root,
        )
        if not alive:
            return "gone"
        if state in _WAIT_REPORTED:
            return "waits"
        if state in _QUIET_REPORTED:
            return "quiet"
        if log_age is not None:
            return "works" if log_age <= active_window else "quiet"
        if state in _WORK_REPORTED:
            if update_age is not None and update_age > quiet_window:
                return "quiet"
            return "works"
        return "quiet"

    # No tracked PID: use session log mtime and reported state.
    if state in _WAIT_REPORTED:
        if log_age is not None and log_age > quiet_window:
            return "gone"
        if log_age is None and update_age is not None and update_age > quiet_window:
            return "gone"
        return "waits"
    if log_age is not None:
        if log_age <= active_window:
            return "quiet" if state in _QUIET_REPORTED else "works"
        if log_age <= quiet_window:
            return "quiet"
        return "gone"
    if state in ("done", "finished", "complete", "completed", "ready"):
        return "gone"
    if update_age is not None and update_age > quiet_window:
        return "gone"
    if state in _WORK_REPORTED:
        return "works"
    if state in ("idle", "quiet"):
        return "quiet"
    return "gone"


def classify_agent_record(record, now=None, proc_root="/proc"):
    """Classifies a dict representing a tracked agent record.

    Returns None when the record has no liveness metadata at all (e.g., a live
    Afterglow pane entry that did not come from an external/PID tracker).
    """
    if not isinstance(record, dict):
        return "gone"
    if record.get("ended") is True:
        return "gone"
    explicit = str(record.get("liveness") or "").strip().lower()
    if explicit == "gone":
        return "gone"
    state = str(record.get("state") or "").strip().lower()
    if state in _GONE_REPORTED:
        return "gone"

    raw_pid = record.get("pid")
    pid = raw_pid if _valid_pid(raw_pid) else None
    session_log = record.get("session_log") or record.get("transcript_path") or record.get("transcriptPath")
    has_ground_truth = pid is not None or (isinstance(session_log, str) and bool(session_log))
    if not has_ground_truth:
        return explicit if explicit in LIVENESS_STATES else None

    return classify_liveness(
        pid=pid,
        expected_starttime=record.get("starttime") if "starttime" in record else record.get("pid_starttime"),
        expected_comm=record.get("comm") if "comm" in record else record.get("pid_comm"),
        session_log=session_log,
        reported_state=state,
        ended=bool(record.get("ended")),
        updated_at=record.get("updated_at"),
        now=now,
        proc_root=proc_root,
    )


def prune_agents(agents, now=None, proc_root="/proc"):
    """Filters out 'gone' agents while keeping 'works', 'waits', 'quiet', and untracked live entries."""
    kept = []
    for agent in agents or []:
        if not isinstance(agent, dict):
            continue
        if classify_agent_record(agent, now=now, proc_root=proc_root) == "gone":
            continue
        kept.append(agent)
    return kept


def default_state_dir():
    base = os.environ.get("XDG_RUNTIME_DIR", "")
    if not base or not os.path.isabs(base):
        return None
    path = os.path.join(base, "afterglow-agent-fleet")
    try:
        info = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        return None
    return path


def pane_liveness_path(state_dir, socket, pane_id):
    source = "{}\0{}".format(socket or "", pane_id)
    key = hashlib.sha256(source.encode("utf-8")).hexdigest()[:24]
    return os.path.join(state_dir, "live-" + key + ".json")


def _safe_float(value, default=0.0):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return default


def _record_belongs_to_instance(data, effective_socket, effective_host):
    """Returns True when a liveness record belongs to this Afterglow instance."""
    rec_sock = str(data.get("socket") or "")
    if effective_socket:
        return rec_sock == effective_socket
    rec_host_pid = data.get("host_pid")
    rec_host_st = data.get("host_starttime")
    if effective_host is not None:
        if _valid_pid(rec_host_pid):
            if rec_host_pid != effective_host["pid"]:
                return False
            if isinstance(rec_host_st, int) and not isinstance(rec_host_st, bool) and rec_host_st > 0:
                if rec_host_st != effective_host["starttime"]:
                    return False
            return True
        if rec_sock and os.path.exists(rec_sock):
            return False
        return True
    if rec_sock and os.path.exists(rec_sock):
        return False
    return True


def probe_runtime_dir(state_dir, socket, pane_ids, now=None, proc_root="/proc", host_proc=None):
    """Checks per-pane liveness files in state_dir for pane_ids and removes gone/expired files."""
    ts = time.time() if now is None else float(now)
    result = {}
    if not state_dir or not os.path.isdir(state_dir):
        return {"panes": result}

    effective_socket = socket or os.environ.get("AFTERGLOW_SOCKET", "")
    effective_host = host_proc if host_proc is not None else (None if effective_socket else find_host_process(proc_root=proc_root))
    wanted = {str(p).strip() for p in pane_ids if str(p).strip()}
    matched_files = set()

    # Build a lookup from live-*.json files. When effective_socket is known,
    # require an exact socket match. Otherwise scope to the enclosing Afterglow host.
    candidates = {}
    try:
        names = os.listdir(state_dir)
    except OSError:
        names = []
    for name in names:
        if not (name.startswith("live-") and name.endswith(".json")):
            continue
        full = os.path.join(state_dir, name)
        try:
            with open(full, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        rec_pane = str(data.get("pane_id") or "").strip()
        if rec_pane and rec_pane in wanted:
            if not _record_belongs_to_instance(data, effective_socket, effective_host):
                continue
            prev = candidates.get(rec_pane)
            cur_ts = _safe_float(data.get("updated_at"), 0.0)
            prev_ts = _safe_float(prev[1].get("updated_at"), 0.0) if prev is not None else -1.0
            if prev is None or cur_ts >= prev_ts:
                candidates[rec_pane] = (full, data)

    # Also check deterministic hashed paths directly for backwards compatibility.
    for key_id in wanted:
        if key_id in candidates:
            continue
        path = pane_liveness_path(state_dir, effective_socket, key_id)
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and _record_belongs_to_instance(data, effective_socket, effective_host):
                candidates[key_id] = (path, data)

    for key_id, (path, data) in candidates.items():
        matched_files.add(os.path.basename(path))
        lv = classify_liveness(
            pid=data.get("pid"),
            expected_starttime=data.get("starttime"),
            expected_comm=data.get("comm"),
            session_log=data.get("transcript_path") or data.get("session_log"),
            reported_state=data.get("state") or "",
            ended=bool(data.get("ended")),
            updated_at=data.get("updated_at"),
            now=ts,
            proc_root=proc_root,
        )
        result[key_id] = {
            "liveness": lv,
            "pid": data.get("pid") if _valid_pid(data.get("pid")) else 0,
            "alive": lv != "gone",
        }
        if lv == "gone":
            try:
                os.unlink(path)
            except OSError:
                pass

    # Clean up stale live-*.json files for closed panes or old sessions,
    # never touching files that belong to another live instance or live PID.
    for name in names:
        if not (name.startswith("live-") and name.endswith(".json")):
            continue
        if name in matched_files:
            continue
        full = os.path.join(state_dir, name)
        try:
            info = os.lstat(full)
            if not (stat.S_ISREG(info.st_mode) and ts - info.st_mtime > STATE_MAX_AGE):
                continue
            keep = False
            try:
                with open(full, "r", encoding="utf-8") as fh:
                    stale_data = json.load(fh)
            except (OSError, ValueError):
                stale_data = None
            if isinstance(stale_data, dict):
                rec_sock = str(stale_data.get("socket") or "")
                if rec_sock and rec_sock != effective_socket and os.path.exists(rec_sock):
                    keep = True
                if not keep and (not effective_socket or rec_sock != effective_socket) and _valid_pid(stale_data.get("host_pid")):
                    h_alive, _ = is_pid_alive(
                        stale_data.get("host_pid"),
                        expected_starttime=stale_data.get("host_starttime"),
                        proc_root=proc_root,
                    )
                    if h_alive and (effective_host is None or stale_data.get("host_pid") != effective_host["pid"]):
                        keep = True
                if not keep and _valid_pid(stale_data.get("pid")):
                    p_alive, _ = is_pid_alive(
                        stale_data.get("pid"),
                        expected_starttime=stale_data.get("starttime"),
                        expected_comm=stale_data.get("comm"),
                        proc_root=proc_root,
                    )
                    if p_alive:
                        keep = True
            if not keep:
                os.unlink(full)
        except OSError:
            pass

    return {"panes": result}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Ground-truth agent liveness probe for Agent Fleet")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_check = sub.add_parser("check")
    p_check.add_argument("--socket", default="")
    p_check.add_argument("--panes", default="")
    p_check.add_argument("--state-dir", default="")
    p_check.add_argument("--proc-root", default="/proc")
    args = parser.parse_args(argv)

    if args.cmd == "check":
        sdir = args.state_dir or default_state_dir() or ""
        panes = [p.strip() for p in args.panes.split(",") if p.strip()]
        out = probe_runtime_dir(sdir, args.socket, panes, proc_root=args.proc_root)
        print(json.dumps(out))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

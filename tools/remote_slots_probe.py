#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only SSH build-slot occupancy probe for registered remote systems.

CLI:
    remote_slots_probe.py --systems <json> [--timeout <secs>] [--remote-script <path>]

Queries eligible SSH-capable hosts in parallel using non-interactive `ssh` and a
piped read-only `bash` script, then prints a single JSON object on stdout.
"""

import argparse
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time

_MAX_SYSTEMS = 8
_DEFAULT_TIMEOUT = 7.0
_MAX_TOTAL_TIMEOUT = 7.0
_MIN_TOTAL_TIMEOUT = 0.5
_MAX_PER_HOST_TIMEOUT = 4.0
_MAX_SLOTS = 64
_MAX_SLOT_NUM = 1024
_MAX_COUNT = 10000
_MAX_TIMESTAMP = 10**11
_MAX_WAITERS = 32
_MAX_CMD_ARGS = 12
_MAX_OUTPUT_BYTES = 56000

_HOST_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:-]{0,252}\Z")
_REMOTE_SCRIPT_RE = re.compile(r"\A(?:/|~/)[A-Za-z0-9_./+-]{1,511}\Z")
_ELIGIBLE_KINDS = frozenset({"gpu-builder", "server", "desktop", "laptop"})

_ANSI_ESC = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
_CONTROLS = re.compile("[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\u2028\u2029]+")


def clean_text(value, limit=120):
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, float) and not math.isfinite(value):
        return ""
    if not isinstance(value, (str, int, float)):
        return ""
    raw = _ANSI_ESC.sub("", str(value))
    out = _CONTROLS.sub(" ", raw).strip()
    if limit > 0 and len(out) > limit:
        out = out[: limit - 1] + "…"
    return out


def safe_nonneg_int(value, default=0, max_value=_MAX_TIMESTAMP):
    if isinstance(value, bool) or value is None:
        return default
    try:
        num = float(value)
        if not math.isfinite(num):
            return default
        if num < 0:
            return default
        if num > max_value:
            return max_value
        return int(round(num))
    except (TypeError, ValueError, OverflowError):
        return default


def parse_slots_count(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        num = float(value)
        if not math.isfinite(num) or int(num) != num:
            return None
        ival = int(num)
        return ival if 1 <= ival <= _MAX_SLOTS else None
    except (TypeError, ValueError, OverflowError):
        return None


def is_valid_host(host):
    return isinstance(host, str) and bool(_HOST_RE.fullmatch(host))


def validate_remote_script(path):
    if path is None or path == "":
        return ""
    if not isinstance(path, str) or not _REMOTE_SCRIPT_RE.fullmatch(path):
        raise ValueError("invalid --remote-script path")
    if ".." in path.split("/"):
        raise ValueError("invalid --remote-script path")
    return path


def normalize_tags(raw_tags):
    tags = []
    if isinstance(raw_tags, list):
        for item in raw_tags[:64]:
            tag = clean_text(item, 64).lower()
            if tag:
                tags.append(tag)
    elif isinstance(raw_tags, str):
        for part in raw_tags.split(",")[:64]:
            tag = clean_text(part, 64).lower()
            if tag:
                tags.append(tag)
    return tags


def select_eligible_systems(raw_systems, max_systems=_MAX_SYSTEMS):
    if not isinstance(raw_systems, list):
        return []
    eligible = []
    seen_names = set()
    for entry in raw_systems:
        if len(eligible) >= max_systems:
            break
        if not isinstance(entry, dict):
            continue
        host = entry.get("host")
        if not is_valid_host(host):
            continue
        status = clean_text(entry.get("status"), 32).lower()
        if status == "offline":
            continue
        tags = normalize_tags(entry.get("tags"))
        if "console" in tags:
            continue
        kind = clean_text(entry.get("kind"), 32).lower()
        if kind not in _ELIGIBLE_KINDS and "ssh" not in tags:
            continue
        name = clean_text(entry.get("name"), 128) or host
        if name in seen_names:
            continue
        seen_names.add(name)
        eligible.append(
            {
                "name": name,
                "host": host,
                "kind": kind,
                "slots": parse_slots_count(entry.get("slots")),
                "tags": tags,
                "status": status,
            }
        )
    return eligible


def build_remote_script(slots=None, remote_script=""):
    validated = validate_remote_script(remote_script)
    lines = ["set -u"]
    valid_slots = parse_slots_count(slots)
    if valid_slots is not None:
        lines.append(f"export PHOSPHOR_BUILD_SLOTS={valid_slots}")
    lines.append("rs=''")
    if validated:
        if validated.startswith("~/"):
            lines.append(f"cand=\"$HOME/\"'{validated[2:]}'")
        else:
            lines.append(f"cand='{validated}'")
        lines.append('if [ -r "$cand" ] && [ -f "$cand" ]; then rs="$cand"; fi')
    lines.extend(
        [
            'if [ -z "$rs" ]; then',
            '  cand="$(command -v run-slot 2>/dev/null || true)"',
            '  if [ -n "$cand" ] && [ -r "$cand" ] && [ -f "$cand" ]; then rs="$cand"; fi',
            "fi",
            'if [ -z "$rs" ] && [ -r "$HOME/Projects/phosphor-works/workspace/tools/run-slot" ] && [ -f "$HOME/Projects/phosphor-works/workspace/tools/run-slot" ]; then',
            '  rs="$HOME/Projects/phosphor-works/workspace/tools/run-slot"',
            "fi",
            'if [ -z "$rs" ] && [ -r "$HOME/workspace/tools/run-slot" ] && [ -f "$HOME/workspace/tools/run-slot" ]; then',
            '  rs="$HOME/workspace/tools/run-slot"',
            "fi",
            'if [ -z "$rs" ]; then',
            "  shopt -s nullglob",
            '  for cand in "$HOME"/*/.jobs/run-slot; do',
            '    if [ -r "$cand" ] && [ -f "$cand" ]; then rs="$cand"; break; fi',
            "  done",
            "fi",
            'if [ -z "$rs" ]; then',
            """  printf '{"missing": true}\\n'""",
            "  exit 0",
            "fi",
            'exec python3 -I "$rs" --status --json',
        ]
    )
    return "\n".join(lines) + "\n"


def build_ssh_argv(host, connect_timeout=3, ssh_bin="ssh"):
    if not is_valid_host(host):
        raise ValueError("invalid host")
    ct = max(1, min(3, int(connect_timeout)))
    return [
        ssh_bin,
        "-o",
        "BatchMode=yes",
        "-o",
        f"ConnectTimeout={ct}",
        "-o",
        "ServerAliveInterval=3",
        "-o",
        "ServerAliveCountMax=1",
        "-o",
        "ClearAllForwardings=yes",
        "-o",
        "ForwardAgent=no",
        "-o",
        "RequestTTY=no",
        "-o",
        "ControlMaster=no",
        "-o",
        "ControlPath=none",
        "-o",
        "ControlPersist=no",
        "-T",
        "--",
        host,
        "bash",
        "-s",
    ]


def _kill_process_group(proc):
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=0.5)
    except (OSError, subprocess.SubprocessError):
        pass


def default_ssh_runner(host, script, timeout, active_procs=None, procs_lock=None, budget_expired=None):
    if budget_expired is not None and budget_expired.is_set():
        return -1, "", "timeout", True
    ssh_bin = shutil.which("ssh")
    if ssh_bin is None:
        return -2, "", "ssh not installed", False
    connect_timeout = min(3, max(1, int(math.ceil(timeout))))
    argv = build_ssh_argv(host, connect_timeout=connect_timeout, ssh_bin=ssh_bin)
    proc = None
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
        )
    except OSError as exc:
        return -1, "", clean_text(str(exc), 120), False

    try:
        if active_procs is not None and procs_lock is not None:
            with procs_lock:
                if budget_expired is not None and budget_expired.is_set():
                    _kill_process_group(proc)
                    return -1, "", "timeout", True
                active_procs.add(proc)
        stdout, stderr = proc.communicate(input=script, timeout=timeout)
        if proc.returncode != 0 and budget_expired is not None and budget_expired.is_set():
            return -1, "", "timeout", True
        return proc.returncode, stdout, stderr, False
    except subprocess.TimeoutExpired:
        _kill_process_group(proc)
        return -1, "", "timeout", True
    except OSError as exc:
        _kill_process_group(proc)
        if budget_expired is not None and budget_expired.is_set():
            return -1, "", "timeout", True
        return -1, "", clean_text(str(exc), 120), False
    finally:
        if active_procs is not None and procs_lock is not None:
            with procs_lock:
                active_procs.discard(proc)
        if proc.poll() is None:
            _kill_process_group(proc)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass


def _classify_ssh_error(returncode, stderr, timed_out):
    if timed_out:
        return "timeout"
    if returncode == -2:
        return "ssh not installed"
    low = clean_text(stderr, 200).lower()
    if "timed out" in low or "timeout" in low:
        return "timeout"
    if "permission denied" in low or "publickey" in low or "authentication" in low:
        return "auth failed"
    return "unreachable"


def _sanitize_command(raw_cmd, arg_limit=80):
    if isinstance(raw_cmd, list):
        out = []
        for item in raw_cmd[:_MAX_CMD_ARGS]:
            part = clean_text(item, arg_limit)
            if part:
                out.append(part)
        return out
    if isinstance(raw_cmd, str):
        part = clean_text(raw_cmd, arg_limit)
        return [part] if part else []
    return []


def parse_remote_output(returncode, stdout, stderr, timed_out, checked_at):
    ts = safe_nonneg_int(checked_at, int(time.time()), max_value=_MAX_TIMESTAMP)
    if timed_out or returncode != 0:
        return {
            "reachable": False,
            "error": _classify_ssh_error(returncode, stderr, timed_out),
            "checked_at": ts,
        }

    text = str(stdout or "").strip()
    if not text:
        return {"reachable": False, "error": "invalid json", "checked_at": ts}
    try:
        payload = json.loads(text)
    except (ValueError, TypeError):
        return {"reachable": False, "error": "invalid json", "checked_at": ts}
    if not isinstance(payload, dict):
        return {"reachable": False, "error": "invalid json", "checked_at": ts}

    if payload.get("missing") is True:
        return {
            "reachable": True,
            "missing_tool": True,
            "slots": [],
            "waiters": [],
            "held": 0,
            "total": 0,
            "waiting": 0,
            "checked_at": ts,
            "error": "",
        }

    raw_slots = payload.get("slots")
    if not isinstance(raw_slots, list):
        return {"reachable": False, "error": "invalid json", "checked_at": ts}

    slots = []
    for idx, entry in enumerate(raw_slots[:_MAX_SLOTS], start=1):
        if not isinstance(entry, dict):
            continue
        raw_slot_num = safe_nonneg_int(entry.get("slot"), 0, max_value=_MAX_SLOT_NUM + 1)
        slot_num = raw_slot_num if 1 <= raw_slot_num <= _MAX_SLOT_NUM else idx
        raw_state = clean_text(entry.get("state"), 16).lower()
        if raw_state not in ("free", "held", "unknown"):
            raw_state = "held" if bool(entry.get("held")) else "free"
        if raw_state == "free":
            slots.append({"slot": slot_num, "state": "free"})
        else:
            slots.append(
                {
                    "slot": slot_num,
                    "state": raw_state,
                    "holder": clean_text(entry.get("holder"), 120),
                    "since": safe_nonneg_int(entry.get("since"), 0, max_value=_MAX_TIMESTAMP),
                    "command": _sanitize_command(entry.get("command")),
                    "cwd": clean_text(entry.get("cwd"), 180),
                }
            )

    raw_waiters = payload.get("waiters")
    waiters = []
    if isinstance(raw_waiters, list):
        for entry in raw_waiters[:_MAX_WAITERS]:
            if not isinstance(entry, dict):
                continue
            waiters.append(
                {
                    "holder": clean_text(entry.get("holder"), 120),
                    "since": safe_nonneg_int(entry.get("since"), 0, max_value=_MAX_TIMESTAMP),
                    "command": _sanitize_command(entry.get("command")),
                }
            )

    held = min(_MAX_COUNT, sum(1 for item in slots if item["state"] != "free"))
    total = min(_MAX_COUNT, len(slots))
    waiting = min(_MAX_COUNT, len(waiters))
    return {
        "reachable": True,
        "missing_tool": False,
        "slots": slots,
        "waiters": waiters,
        "held": held,
        "total": total,
        "waiting": waiting,
        "checked_at": ts,
        "error": "",
    }


def _encoded_len(obj):
    return len(json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def _cap_payload_size(result, max_bytes=_MAX_OUTPUT_BYTES):
    if _encoded_len(result) <= max_bytes:
        return result
    systems = result.get("systems")
    if not isinstance(systems, dict):
        return result
    # Pass 1: drop cwd and trim command arguments.
    for info in systems.values():
        if not isinstance(info, dict):
            continue
        for sl in info.get("slots") or []:
            if "cwd" in sl:
                sl["cwd"] = ""
            if "command" in sl:
                sl["command"] = [clean_text(a, 32) for a in sl["command"][:4]]
        for w in info.get("waiters") or []:
            if "command" in w:
                w["command"] = [clean_text(a, 32) for a in w["command"][:3]]
    if _encoded_len(result) <= max_bytes:
        return result
    # Pass 2: trim waiters and command lists completely.
    for info in systems.values():
        if not isinstance(info, dict):
            continue
        for sl in info.get("slots") or []:
            if "command" in sl:
                sl["command"] = []
        if "waiters" in info:
            info["waiters"] = info["waiters"][:6]
            for w in info["waiters"]:
                w["command"] = []
    if _encoded_len(result) <= max_bytes:
        return result
    # Pass 3: keep summary counts and minimal slot records.
    for info in systems.values():
        if not isinstance(info, dict):
            continue
        if "slots" in info:
            info["slots"] = [
                {"slot": sl.get("slot", i), "state": sl.get("state", "free")}
                for i, sl in enumerate(info["slots"][:16], start=1)
            ]
        if "waiters" in info:
            info["waiters"] = []
    if _encoded_len(result) <= max_bytes:
        return result
    # Pass 4: clear slots, trim error strings, and drop trailing system entries if still over cap.
    for info in systems.values():
        if not isinstance(info, dict):
            continue
        if "slots" in info:
            info["slots"] = []
        if "error" in info:
            info["error"] = clean_text(info.get("error"), 32)
    keys = list(systems.keys())
    while keys and _encoded_len(result) > max_bytes:
        systems.pop(keys.pop(), None)
    return result


def probe_systems(raw_systems, timeout=_DEFAULT_TIMEOUT, remote_script="", runner=None, now=None):
    validated_script = validate_remote_script(remote_script)
    eligible = select_eligible_systems(raw_systems, max_systems=_MAX_SYSTEMS)
    if not eligible:
        return {"systems": {}}

    try:
        req_timeout = float(timeout)
        if not math.isfinite(req_timeout):
            req_timeout = _DEFAULT_TIMEOUT
    except (TypeError, ValueError):
        req_timeout = _DEFAULT_TIMEOUT
    total_budget = max(_MIN_TOTAL_TIMEOUT, min(_MAX_TOTAL_TIMEOUT, req_timeout))
    per_host_timeout = min(_MAX_PER_HOST_TIMEOUT, total_budget)

    active_procs = set()
    procs_lock = threading.Lock()
    budget_expired = threading.Event()
    if runner is None:
        def exec_runner(host, script, host_timeout):
            return default_ssh_runner(
                host,
                script,
                host_timeout,
                active_procs=active_procs,
                procs_lock=procs_lock,
                budget_expired=budget_expired,
            )
    else:
        exec_runner = runner

    checked_at = safe_nonneg_int(now, int(time.time()), max_value=_MAX_TIMESTAMP) if now is not None else int(time.time())
    results_by_name = {}
    results_lock = threading.Lock()

    def _worker(entry):
        script = build_remote_script(slots=entry["slots"], remote_script=validated_script)
        try:
            rc, out, err, timed_out = exec_runner(entry["host"], script, per_host_timeout)
            parsed = parse_remote_output(rc, out, err, timed_out, checked_at)
        except Exception as exc:
            parsed = {"reachable": False, "error": clean_text(str(exc), 120) or "unreachable", "checked_at": checked_at}
        with results_lock:
            results_by_name[entry["name"]] = parsed

    deadline = time.monotonic() + total_budget
    threads = []
    for entry in eligible:
        thread = threading.Thread(target=_worker, args=(entry,), daemon=True)
        thread.start()
        threads.append(thread)

    for thread in threads:
        remaining = max(0.0, deadline - time.monotonic())
        thread.join(timeout=remaining)

    # Snapshot completed results before killing any remaining ssh process groups.
    with results_lock:
        snapshot = dict(results_by_name)
    with procs_lock:
        budget_expired.set()
        leftover = list(active_procs)
    for proc in leftover:
        _kill_process_group(proc)

    ordered = {}
    for entry in eligible:
        name = entry["name"]
        ordered[name] = snapshot.get(name, {"reachable": False, "error": "timeout", "checked_at": checked_at})
    return _cap_payload_size({"systems": ordered})


def main(argv=None):
    parser = argparse.ArgumentParser(description="Read-only SSH build-slot occupancy probe")
    parser.add_argument("--systems", required=True, help="JSON array of registered system objects")
    parser.add_argument("--timeout", type=float, default=_DEFAULT_TIMEOUT, help="Total probe budget in seconds (<= 7)")
    parser.add_argument("--remote-script", default="", help="Optional explicit path to remote run-slot script")
    args = parser.parse_args(argv)

    try:
        remote_script = validate_remote_script(args.remote_script)
    except ValueError as exc:
        sys.stderr.write(f"{exc}\n")
        return 2

    try:
        parsed = json.loads(args.systems)
    except (ValueError, TypeError):
        sys.stderr.write("invalid --systems json\n")
        print(json.dumps({"systems": {}}, separators=(",", ":")))
        return 1
    if not isinstance(parsed, list):
        sys.stderr.write("--systems must be a JSON array\n")
        print(json.dumps({"systems": {}}, separators=(",", ":")))
        return 1

    payload = probe_systems(parsed, timeout=args.timeout, remote_script=remote_script)
    print(json.dumps(payload, separators=(",", ":"), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

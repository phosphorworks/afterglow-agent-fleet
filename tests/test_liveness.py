#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Isolated unit tests for ground-truth agent liveness classification and pruning."""

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "tools"


def load_liveness():
    path = TOOLS_DIR / "liveness.py"
    spec = importlib.util.spec_from_file_location("agent_fleet_liveness_test", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


liveness = load_liveness()


def write_fake_proc(proc_root, pid, comm, state, ppid=1, starttime=12345):
    """Creates a synthetic <proc_root>/<pid>/stat entry matching Linux procfs format."""
    pdir = Path(proc_root) / str(pid)
    pdir.mkdir(parents=True, exist_ok=True)
    # Fields after ')': 0=state, 1=ppid, ..., 19=starttime (field 22 overall).
    fields = [state, str(ppid)] + ["0"] * 17 + [str(starttime), "0", "0"]
    (pdir / "stat").write_text(f"{pid} ({comm}) " + " ".join(fields) + "\n", encoding="utf-8")


class LivenessProcTests(unittest.TestCase):
    def test_read_proc_stat_handles_spaces_and_parens_in_comm(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_fake_proc(tmp, 4242, "agy (worker 1)", "S", ppid=100, starttime=987654)
            info = liveness.read_proc_stat(4242, proc_root=tmp)
            self.assertEqual(
                info,
                {"pid": 4242, "comm": "agy (worker 1)", "state": "S", "ppid": 100, "starttime": 987654},
            )
            self.assertIsNone(liveness.read_proc_stat(9999, proc_root=tmp))
            self.assertIsNone(liveness.read_proc_stat(True, proc_root=tmp))
            self.assertIsNone(liveness.read_proc_stat(0, proc_root=tmp))

    def test_is_pid_alive_rejects_missing_zombie_and_reused_pid(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_fake_proc(tmp, 1001, "claude", "S", starttime=5000)
            write_fake_proc(tmp, 1002, "claude", "Z", starttime=5001)
            write_fake_proc(tmp, 1003, "claude", "X", starttime=5002)
            write_fake_proc(tmp, 1004, "python3", "S", starttime=9999)
            write_fake_proc(tmp, 1005, "antigravity-age", "S", starttime=6000)

            self.assertEqual(liveness.is_pid_alive(1001, 5000, "claude", proc_root=tmp), (True, "alive"))
            self.assertEqual(liveness.is_pid_alive(9999, 5000, "claude", proc_root=tmp), (False, "missing"))
            self.assertEqual(liveness.is_pid_alive(1002, 5001, "claude", proc_root=tmp), (False, "zombie"))
            self.assertEqual(liveness.is_pid_alive(1003, 5002, "claude", proc_root=tmp), (False, "zombie"))
            # Same PID, different starttime -> PID reuse detected.
            self.assertEqual(liveness.is_pid_alive(1004, 5000, "python3", proc_root=tmp), (False, "pid_reused"))
            # Same PID and starttime, different comm -> mismatch detected.
            self.assertEqual(liveness.is_pid_alive(1004, 9999, "claude", proc_root=tmp), (False, "comm_mismatch"))
            # Linux 15-byte comm truncation still matches full command name.
            self.assertEqual(
                liveness.is_pid_alive(1005, 6000, "antigravity-agent-cli", proc_root=tmp),
                (True, "alive"),
            )

    def test_find_agent_process_walks_past_shell_wrappers(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_fake_proc(tmp, 200, "claude", "S", ppid=1, starttime=100)
            write_fake_proc(tmp, 201, "sh", "S", ppid=200, starttime=101)
            write_fake_proc(tmp, 202, "env", "S", ppid=201, starttime=102)
            found = liveness.find_agent_process(start_pid=202, proc_root=tmp)
            self.assertIsNotNone(found)
            self.assertEqual(found["pid"], 200)
            self.assertEqual(found["comm"], "claude")


class LivenessClassificationTests(unittest.TestCase):
    def test_classify_liveness_with_proc_and_session_log_mtime(self):
        now = 1_700_000_000.0
        with tempfile.TemporaryDirectory() as tmp:
            proc_root = Path(tmp) / "proc"
            log_fresh = Path(tmp) / "fresh.jsonl"
            log_quiet = Path(tmp) / "quiet.jsonl"
            log_stale = Path(tmp) / "stale.jsonl"
            for p, age in ((log_fresh, 15), (log_quiet, 300), (log_stale, 1200)):
                p.write_text("{}\n", encoding="utf-8")
                os.utime(p, (now - age, now - age))

            write_fake_proc(proc_root, 3001, "claude", "S", starttime=400)
            write_fake_proc(proc_root, 3002, "claude", "Z", starttime=401)
            write_fake_proc(proc_root, 3003, "sleep", "S", starttime=999)

            # Live PID + fresh log + working -> works
            self.assertEqual(
                liveness.classify_liveness(
                    pid=3001, expected_starttime=400, expected_comm="claude",
                    session_log=str(log_fresh), reported_state="working", now=now, proc_root=str(proc_root),
                ),
                "works",
            )
            # Live PID + blocked -> waits
            self.assertEqual(
                liveness.classify_liveness(
                    pid=3001, expected_starttime=400, expected_comm="claude",
                    session_log=str(log_fresh), reported_state="blocked", now=now, proc_root=str(proc_root),
                ),
                "waits",
            )
            # Live PID + done at prompt -> quiet (alive, not gone)
            self.assertEqual(
                liveness.classify_liveness(
                    pid=3001, expected_starttime=400, expected_comm="claude",
                    session_log=str(log_fresh), reported_state="done", now=now, proc_root=str(proc_root),
                ),
                "quiet",
            )
            # Live PID + silent log past active_window -> quiet
            self.assertEqual(
                liveness.classify_liveness(
                    pid=3001, expected_starttime=400, expected_comm="claude",
                    session_log=str(log_quiet), reported_state="working", now=now, proc_root=str(proc_root),
                ),
                "quiet",
            )
            # Dead PID (missing) -> gone even if reported_state is working
            self.assertEqual(
                liveness.classify_liveness(
                    pid=9999, expected_starttime=400, expected_comm="claude",
                    session_log=str(log_fresh), reported_state="working", now=now, proc_root=str(proc_root),
                ),
                "gone",
            )
            # Zombie PID ('Z') -> gone
            self.assertEqual(
                liveness.classify_liveness(
                    pid=3002, expected_starttime=401, expected_comm="claude",
                    session_log=str(log_fresh), reported_state="working", now=now, proc_root=str(proc_root),
                ),
                "gone",
            )
            # PID reused -> gone
            self.assertEqual(
                liveness.classify_liveness(
                    pid=3003, expected_starttime=400, expected_comm="claude",
                    session_log=str(log_fresh), reported_state="working", now=now, proc_root=str(proc_root),
                ),
                "gone",
            )
            # Explicit ended=True -> gone even if PID still alive
            self.assertEqual(
                liveness.classify_liveness(
                    pid=3001, expected_starttime=400, expected_comm="claude",
                    session_log=str(log_fresh), reported_state="working", ended=True, now=now, proc_root=str(proc_root),
                ),
                "gone",
            )
            # External agent with no PID: log mtime drives works / quiet / gone
            self.assertEqual(
                liveness.classify_liveness(session_log=str(log_fresh), reported_state="working", now=now),
                "works",
            )
            self.assertEqual(
                liveness.classify_liveness(session_log=str(log_quiet), reported_state="working", now=now),
                "quiet",
            )
            self.assertEqual(
                liveness.classify_liveness(session_log=str(log_stale), reported_state="working", now=now),
                "gone",
            )
            # External done agent with no PID and no log -> gone
            self.assertEqual(
                liveness.classify_liveness(reported_state="done", now=now),
                "gone",
            )

    def test_probe_runtime_dir_and_cli_prune_gone_panes_and_keep_live(self):
        now = 1_700_000_000.0
        with tempfile.TemporaryDirectory() as tmp:
            proc_root = Path(tmp) / "proc"
            state_dir = Path(tmp) / "state"
            state_dir.mkdir(mode=0o700)
            log_file = Path(tmp) / "sess.jsonl"
            log_file.write_text("{}\n", encoding="utf-8")
            os.utime(log_file, (now - 10, now - 10))

            write_fake_proc(proc_root, 5001, "claude", "S", starttime=700)
            write_fake_proc(proc_root, 5002, "agy", "Z", starttime=701)

            sock = "/tmp/test-aglow.sock"
            # Pane 1: alive and working
            p1 = Path(liveness.pane_liveness_path(str(state_dir), sock, "1"))
            p1.write_text(
                json.dumps(
                    {
                        "pane_id": "1",
                        "socket": sock,
                        "pid": 5001,
                        "starttime": 700,
                        "comm": "claude",
                        "transcript_path": str(log_file),
                        "state": "working",
                        "ended": False,
                        "updated_at": now - 5,
                    }
                ),
                encoding="utf-8",
            )
            # Pane 2: zombie (crashed)
            p2 = Path(liveness.pane_liveness_path(str(state_dir), sock, "2"))
            p2.write_text(
                json.dumps(
                    {
                        "pane_id": "2",
                        "socket": sock,
                        "pid": 5002,
                        "starttime": 701,
                        "comm": "agy",
                        "state": "working",
                        "ended": False,
                        "updated_at": now - 5,
                    }
                ),
                encoding="utf-8",
            )
            # Pane 3: missing PID (exited without SessionEnd)
            p3 = Path(liveness.pane_liveness_path(str(state_dir), sock, "3"))
            p3.write_text(
                json.dumps(
                    {
                        "pane_id": "3",
                        "socket": sock,
                        "pid": 99999,
                        "starttime": 702,
                        "comm": "claude",
                        "state": "done",
                        "ended": False,
                        "updated_at": now - 5,
                    }
                ),
                encoding="utf-8",
            )

            res = liveness.probe_runtime_dir(str(state_dir), sock, ["1", "2", "3"], now=now, proc_root=str(proc_root))
            self.assertEqual(res["panes"]["1"]["liveness"], "works")
            self.assertTrue(res["panes"]["1"]["alive"])
            self.assertEqual(res["panes"]["2"]["liveness"], "gone")
            self.assertFalse(res["panes"]["2"]["alive"])
            self.assertEqual(res["panes"]["3"]["liveness"], "gone")
            # Live pane files stay, while gone pane files are pruned automatically.
            self.assertTrue(p1.exists())
            self.assertFalse(p2.exists())
            self.assertFalse(p3.exists())

            # A file belonging to another live instance (existing socket or live host_pid)
            # is never matched or unlinked, even when older than STATE_MAX_AGE.
            other_sock = Path(tmp) / "other-afterglow.sock"
            other_sock.write_text("", encoding="utf-8")
            other_file = liveness.pane_liveness_path(str(state_dir), str(other_sock), "1")
            Path(other_file).write_text(
                json.dumps(
                    {
                        "pane_id": 1,
                        "socket": str(other_sock),
                        "pid": 5999,
                        "comm": "claude",
                        "starttime": 99999,
                        "state": "working",
                        "ended": False,
                        "updated_at": now - liveness.STATE_MAX_AGE - 100,
                    }
                ),
                encoding="utf-8",
            )
            old_ts = now - liveness.STATE_MAX_AGE - 100
            os.utime(other_file, (old_ts, old_ts))
            res_other = liveness.probe_runtime_dir(str(state_dir), sock, ["1"], now=now, proc_root=str(proc_root))
            self.assertEqual(res_other["panes"]["1"]["pid"], 5001)
            self.assertTrue(Path(other_file).exists())

            # find_agent_process returns None for zombie start PID or shell-only wrapper chain.
            write_fake_proc(proc_root, 7001, "bash", "S", 1, 70001)
            write_fake_proc(proc_root, 7002, "sh", "S", 7001, 70002)
            write_fake_proc(proc_root, 7003, "claude", "Z", 1, 70003)
            self.assertIsNone(liveness.find_agent_process(7002, proc_root=str(proc_root)))
            self.assertIsNone(liveness.find_agent_process(7003, proc_root=str(proc_root)))

            # CLI invocation in isolated mode (-I) with isolated environment
            cli_env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "HOME": tmp,
                "XDG_RUNTIME_DIR": tmp,
            }
            proc = subprocess.run(
                [
                    sys.executable, "-I", str(TOOLS_DIR / "liveness.py"),
                    "check", "--socket", sock, "--panes", "1",
                    "--state-dir", str(state_dir), "--proc-root", str(proc_root),
                ],
                env=cli_env,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            cli_out = json.loads(proc.stdout)
            self.assertEqual(cli_out["panes"]["1"]["pid"], 5001)
            self.assertTrue(cli_out["panes"]["1"]["alive"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

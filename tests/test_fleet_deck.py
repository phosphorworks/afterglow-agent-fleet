#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit and contract tests for Fleet Deck overlay and hook wrapper installer."""

import importlib.util
import json
import fcntl
import os
import pty
import re
import select
import signal
from pathlib import Path
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "tools"
HOOKS_DIR = ROOT / "hooks"


def load_fleet_deck():
    path = TOOLS_DIR / "fleet_deck.py"
    spec = importlib.util.spec_from_file_location("agent_fleet_deck", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


fleet_deck = load_fleet_deck()


def nocti_panel_snapshot():
    """Exact JSON schema emitted by `nocti fleet panel` (phosphor-bots/nocti/src/Rows.cpp)."""
    return {
        "panel": {
            "usage_stop": 95,
            "bot_session_age": "3h",
            "waiting": 1,
            "counts": {
                "active": 2,
                "open": 1,
                "done_today": 4,
            },
            "settings": {
                "auto-spawn": "on",
                "max-workers": "3",
            },
            "slots": [
                {"slot": 1, "state": "held", "holder": "worker-T-3", "pid": 4201, "idle_minutes": 0, "free": False},
                {"slot": 2, "state": "free", "holder": "", "pid": 0, "idle_minutes": 0, "free": True},
            ],
            "tabs": {
                "pr_waits": {
                    "count": "1",
                    "rows": [
                        {
                            "text": "phosphorworks/Afterglow #288 · Nocti · 3/4 passed",
                            "state": "working",
                            "cells": [
                                [{"text": "phosphorworks/Afterglow #288", "tone": "accent"}],
                                [{"text": "Nocti"}],
                                [{"text": "3/4 passed"}],
                            ],
                            "url": "https://github.com/phosphorworks/Afterglow/pull/288",
                        }
                    ],
                }
            },
            "bots": [
                {
                    "name": "nocti",
                    "account": "nocti",
                    "session": True,
                    "cooling_down": False,
                    "roles": "dev",
                    "five_hour": 42,
                    "seven_day": -1,
                    "tasks": ["T-3", "T-9"],
                },
                {
                    "name": "aster",
                    "account": "aster",
                    "session": False,
                    "cooling_down": False,
                    "roles": "ops",
                    "five_hour": -1,
                    "seven_day": 18,
                    "tasks": [],
                },
            ],
            "tasks": [
                {
                    "id": "T-8",
                    "state": "open",
                    "state_words": "open",
                    "umbrella": "example-org",
                    "bot": "",
                    "request": "Fix login retry backoff",
                    "directory": "/tmp/example-org/web",
                    "spawn_state": "pending",
                    "worker_pane": 0,
                },
                {
                    "id": "T-3",
                    "state": "working",
                    "state_words": "working",
                    "umbrella": "phosphor-works",
                    "bot": "nocti",
                    "request": "Agent Fleet UX overhaul",
                    "directory": "/tmp/phosphor-works/.worktrees/ws136/workspace",
                    "worker_pane": 14,
                    "spawn_state": "running",
                },
            ],
        },
        "needs": [
            {
                "kind": "permission",
                "handle": 7,
                "pane_id": 14,
                "pane_label": "nocti · T-3",
                "tool": "Bash",
                "title": "Run git push",
                "detail": "git push origin ws136 --force-with-lease && gh pr view 291 --json state,mergeable",
            }
        ],
        "git": {
            "is_repo": True,
            "label": "ws136-fleet-overhaul",
            "stat": "+120 -18",
            "files": [{"status": "M", "path": "sidebar.luau"}],
        },
        "pr": {"number": 291, "state": "OPEN"},
        "mux_sessions": [
            {"name": "bg-worker", "attached": False, "panes": 2, "working": 1, "blocked": 0, "done": 0}
        ],
        "auto_spawn": True,
        "auto_spawn_open": "tab",
    }


def fleet_snapshot():
    """The agents of the snapshot, with every field that agentEntry of deck.luau writes."""
    snap = nocti_panel_snapshot()
    snap["agents"] = [
        {
            "pane_id": 21,
            "name": "search-index",
            "state": "working",
            "step": "Write the schema migration",
            "text": "Edit crates/index/src/schema.rs",
            "progress": "3/6",
            "context": 38,
            "pr": "",
            "port": "7700",
            "age": "38s",
            "unread": False,
            "host": "",
            "subagents": [{"name": "Explore", "state": "working", "text": "Find the callers of IndexWriter"}],
            "git": {"repo": "example-app", "branch": "feat/search-index", "ins": 88, "dels": 12, "file_count": 0, "files": {}},
        },
        {
            "pane_id": 14,
            "name": "auth-refactor",
            "state": "blocked",
            "step": "Rebase onto main and push",
            "text": "Waiting for permission: Bash",
            "progress": "5/7",
            "context": 71,
            "pr": "",
            "port": "",
            "age": "4m",
            "unread": False,
            "host": "",
            "subagents": {},
            "git": {
                "repo": "example-app",
                "branch": "feat/auth-refactor",
                "ins": 214,
                "dels": 61,
                "file_count": 11,
                "files": [{"status": "M", "path": "crates/auth/src/session.rs", "ins": 96, "dels": 31}],
            },
            "pr_info": {
                "number": 412,
                "state": "OPEN",
                "draft": True,
                "review": "",
                "pass": 6,
                "fail": 0,
                "pending": 2,
                "checks": [{"bucket": "pending", "name": "integration"}],
            },
            "request": {
                "handle": 7,
                "kind": "permission",
                "tool": "Bash",
                "text": "git push origin feat/auth-refactor --force-with-lease",
                "left": "0:52",
                "questions": {},
            },
        },
        {
            "pane_id": 30,
            "name": "docs-quickstart",
            "state": "done",
            "step": "",
            "text": "Opened PR #415",
            "progress": "",
            "context": -1,
            "pr": "#415",
            "port": "",
            "age": "7m",
            "unread": True,
            "host": "build-box",
            "subagents": {},
        },
        {
            "pane_id": 33,
            "name": "billing-webhooks",
            "state": "blocked",
            "step": "Design the retry policy",
            "text": "Question: which retry policy?",
            "progress": "2/6",
            "context": 44,
            "pr": "",
            "port": "",
            "age": "2m",
            "unread": False,
            "host": "",
            "subagents": {},
            "request": {
                "handle": 8,
                "kind": "question",
                "tool": "",
                "text": "",
                "left": "3:10",
                "questions": [{"question": "Which retry policy?", "options": ["Exponential", "Fixed 30 s"]}],
            },
        },
    ]
    snap["theme"] = None
    return snap


def isolated_env(extra=None):
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    if extra:
        env.update(extra)
    return env


class FleetDeckTest(unittest.TestCase):
    def test_nocti_panel_contract_tasks_tab(self):
        state = fleet_deck.DeckState(nocti_panel_snapshot(), initial_tab="tasks")
        tasks = state.tasks_list()
        self.assertEqual([t["id"] for t in tasks], ["T-8", "T-3"])
        lines = fleet_deck.render_lines(state, 120, 28, ansi=False)
        self.assertEqual(len(lines), 28)
        rendered = "\n".join(lines)
        self.assertIn("T-8", rendered)
        self.assertIn("example-org", rendered)
        self.assertIn("Fix login retry backoff", rendered)
        self.assertIn("Auto-spawn: ON", rendered)

    def test_nocti_panel_contract_bots_omits_unknown_int_quotas_and_lists_all_tasks(self):
        state = fleet_deck.DeckState(nocti_panel_snapshot(), initial_tab="bots")
        lines = fleet_deck.render_lines(state, 120, 28, ansi=False)
        rendered = "\n".join(lines)
        self.assertIn("nocti", rendered)
        self.assertIn("5h", rendered)
        self.assertIn("42%", rendered)
        self.assertNotIn("unknown", rendered.lower())
        self.assertIn("T-3", rendered)
        self.assertIn("T-9", rendered)
        self.assertIn("aster", rendered)
        self.assertIn("18%", rendered)

    def test_nocti_panel_contract_ops_slots_array_waiting_and_pr_waits(self):
        state = fleet_deck.DeckState(nocti_panel_snapshot(), initial_tab="ops")
        lines = fleet_deck.render_lines(state, 120, 24, ansi=False)
        rendered = "\n".join(lines)
        self.assertIn("Build Slot 1", rendered)
        self.assertIn("worker-T-3", rendered)
        self.assertIn("1 waiting", rendered)
        self.assertIn("Afterglow #288", rendered)
        self.assertIn("Nocti · 3/4 passed", rendered)
        self.assertNotIn("[{'text'", rendered)
        self.assertIn("mux:bg-worker", rendered)

        # Unavailable pr_waits (count == "?") must not render stale/error rows as live PR waits.
        unavail = nocti_panel_snapshot()
        unavail["panel"]["tabs"]["pr_waits"] = {
            "count": "?",
            "rows": [{"text": "pr-wait unavailable", "state": "error"}],
        }
        state_u = fleet_deck.DeckState(unavail, initial_tab="ops")
        rendered_u = "\n".join(fleet_deck.render_lines(state_u, 120, 24, ansi=False))
        self.assertNotIn("pr-wait unavailable", rendered_u)

    def test_needs_tab_wraps_full_permission_call_and_supports_allow_deny(self):
        state = fleet_deck.DeckState(nocti_panel_snapshot(), initial_tab="needs")
        lines = fleet_deck.render_lines(state, 72, 24, ansi=False)
        rendered = "\n".join(lines)
        self.assertIn("Bash", rendered)
        self.assertIn("--force-with-lease", rendered)
        self.assertIn("mergeable", rendered)

        self.assertTrue(state.handle_key("a"))
        self.assertEqual(state.result_action, {"action": "allow_request", "handle": 7})

        state2 = fleet_deck.DeckState(nocti_panel_snapshot(), initial_tab="needs")
        self.assertTrue(state2.handle_key("d"))
        self.assertEqual(state2.result_action, {"action": "deny_request", "handle": 7})

    def test_filter_and_actions_across_tabs(self):
        state = fleet_deck.DeckState(nocti_panel_snapshot(), initial_tab="tasks")
        state.filter_text = "nocti"
        tasks = state.tasks_list()
        self.assertEqual([t["id"] for t in tasks], ["T-3"])
        self.assertTrue(state.handle_key("\r"))
        self.assertEqual(state.result_action, {"action": "focus_pane", "pane_id": 14})

        # Changes tab diff action
        state4 = fleet_deck.DeckState(nocti_panel_snapshot(), initial_tab="changes")
        self.assertTrue(state4.handle_key("\r"))
        self.assertEqual(state4.result_action, {"action": "open_diff", "file": "sidebar.luau"})

        # Ops tab toggle auto-spawn
        state5 = fleet_deck.DeckState(nocti_panel_snapshot(), initial_tab="ops")
        self.assertTrue(state5.handle_key("t"))
        self.assertEqual(state5.result_action, {"action": "toggle_auto_spawn"})

    def test_malformed_values_and_narrow_width_do_not_crash_or_overflow(self):
        bad = {
            "panel": {
                "usage_stop": float("nan"),
                "waiting": "not-an-int",
                "slots": ["not-a-dict", {"slot": 1, "state": "held", "holder": "x" * 90, "pid": "bad"}],
                "bots": [
                    "bad",
                    {
                        "name": "bot-with-nan",
                        "five_hour": float("nan"),
                        "seven_day": float("inf"),
                        "tasks": ["T-1", {"id": "T-2"}],
                    },
                ],
                "tasks": [
                    "bad",
                    {"id": "T-1", "state": "open", "request": "A" * 120, "umbrella": "phosphor-works"},
                ],
            },
            "needs": ["bad"],
            "git": "bad",
            "mux_sessions": ["bad"],
        }
        for tab in ("tasks", "bots", "needs", "changes", "ops"):
            state = fleet_deck.DeckState(bad, initial_tab=tab)
            lines = fleet_deck.render_lines(state, 50, 14, ansi=False)
            self.assertEqual(len(lines), 14)
            for line in lines:
                self.assertLessEqual(len(line), 50)

    def test_dump_tab_cli_runs_cleanly(self):
        env = isolated_env({"AFTERGLOW_DECK_SNAPSHOT": json.dumps(nocti_panel_snapshot())})
        proc = subprocess.run(
            [sys.executable, "-I", str(TOOLS_DIR / "fleet_deck.py"), "--dump-tab", "ops", "--cols", "100", "--rows", "20"],
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Build Slot 1", proc.stdout)
        self.assertIn("worker-T-3", proc.stdout)
        self.assertIn("mux:bg-worker", proc.stdout)

    def test_deck_luau_compact_panel_forwards_systems_waiters_and_bots(self):
        source = (ROOT / "deck.luau").read_text(encoding="utf-8")
        compact = source[source.index("local function compactPanel") : source.index("local function timeLeft")]
        for field in ("slots = panel.slots", "waiting = panel.waiting", "waiters = panel.waiters", "systems = panel.systems", "bots = panel.bots"):
            self.assertIn(field, compact)

    def test_ops_renders_remote_systems_across_widths_with_status_tones(self):
        snap = {
            "panel": {
                "slots": [
                    {"slot": 1, "state": "held", "holder": "build-job", "bot": "worker-a", "since": 1700000000},
                    {"slot": 2, "state": "unknown", "holder": "", "bot": "", "since": 0},
                ],
                "waiters": [
                    {"holder": "worker-b: ctest", "bot": "worker-b", "since": 1700000010},
                ],
                "systems": [
                    {
                        "name": "rtx2080",
                        "host": "192.168.1.147",
                        "kind": "gpu-builder",
                        "arch": "x86_64",
                        "gpu": "NVIDIA RTX 2080",
                        "slots": 2,
                        "tags": ["linux", "nvidia", "cuda"],
                        "status": "online",
                        "notes": "Primary remote GPU build and shader test node",
                        "updated": 1700000000,
                    },
                    {
                        "name": "arm-box",
                        "host": "192.168.1.150",
                        "kind": "cpu-builder",
                        "arch": "aarch64",
                        "gpu": "",
                        "slots": 1,
                        "tags": ["linux", "arm64"],
                        "status": "busy",
                        "notes": "Compiling release package",
                        "updated": 1700000001,
                    },
                    {
                        "name": "spare-node",
                        "host": "10.0.0.42",
                        "kind": "test-runner",
                        "arch": "x86_64",
                        "gpu": "",
                        "slots": 0,
                        "tags": [],
                        "status": "offline",
                        "notes": "Powered down for maintenance",
                        "updated": 1700000002,
                    },
                ],
            },
            "auto_spawn": True,
            "auto_spawn_open": "tab",
        }
        for cols in (56, 100, 200):
            state = fleet_deck.DeckState(snap, initial_tab="ops")
            lines = fleet_deck.render_lines(state, cols, 28, ansi=False)
            self.assertEqual(len(lines), 28, cols)
            for line in lines:
                self.assertEqual(fleet_deck.display_width(line), cols, (cols, line))
            rendered = "\n".join(lines)
            for expected in (
                "Build Slot 1",
                "Waiting: worker-b",
                "Remote Systems (3)",
                "rtx2080",
                "gpu-builder",
                "2 slots",
                "x86_64",
                "NVIDIA RTX 2080",
                "192.168.1.147",
                "#linux",
                "#nvidia",
                "[online]",
                "arm-box",
                "1 slot",
                "aarch64",
                "[busy]",
                "spare-node",
                "[offline]",
            ):
                self.assertIn(expected, rendered, (cols, expected))
            if cols >= 100:
                self.assertIn("worker-a", rendered)
                self.assertIn("Waiting: worker-b: ctest", rendered)
                self.assertIn("Primary remote GPU build and shader test node", rendered)
                self.assertIn("Compiling release package", rendered)
                self.assertIn("Powered down for maintenance", rendered)
            else:
                self.assertIn("Primary remote GPU build", rendered)

        # Verify ANSI status tones for online (green), busy (amber), offline (red/muted).
        ansi_text = "\n".join(fleet_deck.render_lines(fleet_deck.DeckState(snap, initial_tab="ops"), 120, 28, ansi=True))
        self.assertIn(fleet_deck.FG_GREEN + fleet_deck.C_BOLD + "[online] ", ansi_text)
        self.assertIn(fleet_deck.FG_AMBER + fleet_deck.C_BOLD + "[busy] ", ansi_text)
        self.assertIn(fleet_deck.FG_RED + fleet_deck.C_BOLD + "[offline] ", ansi_text)

    def test_ops_filters_remote_systems_across_all_fields(self):
        snap = {
            "panel": {
                "slots": [{"slot": 1, "state": "free", "holder": ""}],
                "systems": [
                    {
                        "name": "rtx2080",
                        "host": "192.168.1.147",
                        "kind": "gpu-builder",
                        "arch": "x86_64",
                        "gpu": "NVIDIA RTX 2080",
                        "slots": 2,
                        "tags": ["linux", "nvidia"],
                        "status": "online",
                        "notes": "Shader lab host",
                    },
                    {
                        "name": "arm-box",
                        "host": "192.168.1.150",
                        "kind": "cpu-builder",
                        "arch": "aarch64",
                        "gpu": "",
                        "slots": 1,
                        "tags": ["arm64"],
                        "status": "offline",
                        "notes": "Nightly tarball builder",
                    },
                ],
            }
        }
        for query, expected_name in (
            ("rtx2080", "rtx2080"),
            ("gpu-builder", "rtx2080"),
            ("192.168.1.147", "rtx2080"),
            ("x86_64", "rtx2080"),
            ("NVIDIA", "rtx2080"),
            ("nvidia", "rtx2080"),
            ("#linux", "rtx2080"),
            ("online", "rtx2080"),
            ("shader lab", "rtx2080"),
            ("aarch64 offline", "arm-box"),
            ("tarball", "arm-box"),
        ):
            state = fleet_deck.DeckState(snap, initial_tab="ops")
            state.handle_key("/")
            for ch in query:
                state.handle_key(ch)
            state.handle_key("\r")
            sys_items = [it for it in state.ops_items() if it["kind"] == "system"]
            self.assertEqual([it["name"] for it in sys_items], [expected_name], query)
            rendered = "\n".join(fleet_deck.render_lines(state, 100, 20, ansi=False))
            self.assertIn("Remote Systems (1)", rendered, query)
            self.assertIn(expected_name, rendered, query)

    def test_ops_handles_missing_empty_and_malformed_systems_safely(self):
        # Missing or empty systems list omits the Remote Systems header entirely.
        for missing_val in (None, [], "not-a-list", 42, ["bad", 123, None]):
            snap = {"panel": {"slots": [{"slot": 1, "state": "free", "holder": ""}]}}
            if missing_val is not None:
                snap["panel"]["systems"] = missing_val
            state = fleet_deck.DeckState(snap, initial_tab="ops")
            rendered = "\n".join(fleet_deck.render_lines(state, 100, 20, ansi=False))
            self.assertNotIn("Remote Systems", rendered, repr(missing_val))

        # Huge / malformed fields, 10**400 integers, and ANSI/control sequences never crash or leak.
        huge_int = 10**400
        self.assertEqual(fleet_deck.safe_int(huge_int, -1), -1)
        self.assertIsNone(fleet_deck.safe_float(huge_int))
        bad_snap = {
            "panel": {
                "waiting": huge_int,
                "slots": [{"slot": huge_int, "state": "weird", "holder": "H" * 200, "pid": huge_int, "bot": ["bad"]}],
                "waiters": ["bad", {"holder": "W" * 200, "bot": {"bad": 1}, "pid": huge_int, "since": "nan"}],
                "systems": [
                    "not-a-dict",
                    123,
                    {},
                    {
                        "name": "ansi-box",
                        "host": "ansi-box",
                        "kind": "builder",
                        "arch": "x86_64",
                        "slots": huge_int,
                        "status": "online",
                        "notes": "clean \x1b[31mred\x1b[0m\x1b]0;osc\x07\x00tail",
                    },
                    {
                        "name": "N" * 200,
                        "host": "H" * 200,
                        "kind": "K" * 120,
                        "arch": {"bad": True},
                        "gpu": "G" * 250,
                        "slots": float("nan"),
                        "tags": ["T" * 80] * 100,
                        "status": "S" * 100,
                        "notes": "X" * 500 + "\x1b[31m\t\n\x00",
                    },
                    {
                        "name": "",
                        "host": "10.0.0.99",
                        "slots": True,
                        "tags": "alpha, beta",
                        "status": None,
                        "notes": ["bad"],
                    },
                ],
            }
        }
        for cols in (56, 100, 200):
            state = fleet_deck.DeckState(bad_snap, initial_tab="ops")
            for _ in range(7):
                lines = fleet_deck.render_lines(state, cols, 16, ansi=False)
                self.assertEqual(len(lines), 16, cols)
                for line in lines:
                    self.assertEqual(fleet_deck.display_width(line), cols, (cols, line))
                joined = "\n".join(lines)
                self.assertNotIn("\x1b", joined)
                self.assertNotIn("[31m", joined)
                self.assertNotIn("\x00", joined)
                state.handle_key("j")

        # Identical host and name is deduplicated on the hardware row, and ANSI notes are sanitized.
        ansi_only = {"panel": {"systems": [bad_snap["panel"]["systems"][3]]}}
        rendered_ansi = "\n".join(fleet_deck.render_lines(fleet_deck.DeckState(ansi_only, initial_tab="ops"), 100, 16, ansi=False))
        self.assertIn("clean red tail", rendered_ansi)
        self.assertNotIn("\x1b", rendered_ansi)
        self.assertNotIn("[31m", rendered_ansi)
        self.assertNotIn("\x00", rendered_ansi)
        self.assertEqual(rendered_ansi.count("ansi-box"), 1)

        # Dict slots with integer waiting fallback renders the waiting count.
        dict_slots = {
            "panel": {
                "slots": {
                    "slots": [{"slot": 1, "state": "held", "holder": "job-1"}],
                    "waiting": 3,
                }
            }
        }
        rendered_wait = "\n".join(fleet_deck.render_lines(fleet_deck.DeckState(dict_slots, initial_tab="ops"), 100, 16, ansi=False))
        self.assertIn("3 waiting", rendered_wait)

    def test_ops_scroll_and_actions_on_systems_and_mux_in_short_frame(self):
        snap = {
            "panel": {
                "slots": [
                    {"slot": 1, "state": "held", "holder": "job-1"},
                    {"slot": 2, "state": "free", "holder": ""},
                ],
                "systems": [
                    {
                        "name": "node-1",
                        "host": "10.0.0.1",
                        "kind": "gpu-builder",
                        "arch": "x86_64",
                        "gpu": "GPU A",
                        "slots": 2,
                        "tags": ["linux"],
                        "status": "online",
                        "notes": "First remote node",
                    },
                    {
                        "name": "node-2",
                        "host": "10.0.0.2",
                        "kind": "cpu-builder",
                        "arch": "aarch64",
                        "slots": 1,
                        "tags": ["arm64"],
                        "status": "busy",
                        "notes": "Second remote node",
                    },
                    {
                        "name": "node-3",
                        "host": "10.0.0.3",
                        "kind": "test-runner",
                        "arch": "x86_64",
                        "slots": 1,
                        "status": "offline",
                        "notes": "Third remote node",
                    },
                ],
                "tabs": {
                    "pr_waits": {
                        "count": "1",
                        "rows": [
                            {
                                "text": "example-org/app #42 · worker-a · 2/3 passed",
                                "state": "working",
                                "cells": [
                                    [{"text": "example-org/app #42"}],
                                    [{"text": "worker-a"}],
                                    [{"text": "2/3 passed"}],
                                ],
                            }
                        ],
                    }
                },
            },
            "mux_sessions": [
                {"name": "bg-worker", "attached": False, "panes": 2, "working": 1, "blocked": 0},
            ],
        }
        # A 12-row frame leaves 7 scrollable rows, which forces scrolling across systems and mux.
        state = fleet_deck.DeckState(snap, initial_tab="ops")
        # Order is slots (0, 1), remote systems (2, 3, 4), PR waits (5), then mux session (6).
        # Move down to the last system (node-3), verify it scrolls into view and Enter does nothing.
        state.handle_key("j")  # slot 2
        state.handle_key("j")  # node-1
        state.handle_key("j")  # node-2
        state.handle_key("j")  # node-3
        lines_bottom = fleet_deck.render_lines(state, 80, 12, ansi=False)
        self.assertEqual(len(lines_bottom), 12)
        for line in lines_bottom:
            self.assertEqual(fleet_deck.display_width(line), 80, line)
        text_bottom = "\n".join(lines_bottom)
        self.assertIn("node-3", text_bottom)
        self.assertIn("Third remote node", text_bottom)
        self.assertFalse(state.handle_key("\r"))
        self.assertIsNone(state.result_action)

        # Move to PR wait (index 5) and verify it scrolls into view and Enter does nothing.
        state.handle_key("j")  # example-org/app #42
        lines_pr = fleet_deck.render_lines(state, 80, 12, ansi=False)
        self.assertIn("example-org/app #42", "\n".join(lines_pr))
        self.assertFalse(state.handle_key("\r"))
        self.assertIsNone(state.result_action)

        # Move to mux session (index 6) and press Enter -> attach_mux.
        state.handle_key("j")  # mux:bg-worker
        lines_mux = fleet_deck.render_lines(state, 80, 12, ansi=False)
        self.assertIn("mux:bg-worker", "\n".join(lines_mux))
        self.assertTrue(state.handle_key("\r"))
        self.assertEqual(state.result_action, {"action": "attach_mux", "session": "bg-worker"})

        # Scroll back up to first system (node-1) and verify Remote Systems (3) header scrolls back into view.
        state.result_action = None
        state.handle_key("k")  # example-org/app #42
        state.handle_key("k")  # node-3
        state.handle_key("k")  # node-2
        state.handle_key("k")  # node-1
        lines_first_sys = fleet_deck.render_lines(state, 80, 12, ansi=False)
        text_first_sys = "\n".join(lines_first_sys)
        self.assertIn("Remote Systems (3)", text_first_sys)
        self.assertIn("node-1", text_first_sys)

        # Scroll all the way back up to Build Slot 1.
        state.handle_key("k")  # slot 2
        state.handle_key("k")  # slot 1
        lines_top = fleet_deck.render_lines(state, 80, 12, ansi=False)
        self.assertIn("Build Slot 1", "\n".join(lines_top))

    def test_double_width_unicode_never_underfills_or_emits_double_ellipsis(self):
        snap = {
            "panel": {
                "slots": [
                    {"slot": 1, "state": "held", "holder": "漢字ビルド🚀" * 10, "bot": "作業員"},
                ],
                "waiters": [
                    {"holder": "待機中ビルド🔥" * 10, "bot": "待機員"},
                ],
                "systems": [
                    {
                        "name": "東京ノード🖥️" * 6,
                        "host": "192.168.1.200",
                        "kind": "ビルド機" * 6,
                        "arch": "x86_64",
                        "gpu": "描画装置⚡" * 8,
                        "slots": 2,
                        "tags": ["日本語", "高速🚀"],
                        "status": "online",
                        "notes": "詳細メモテスト🔧" * 10,
                    },
                ],
                "bots": [
                    {
                        "name": "ボット名前🤖" * 6,
                        "account": "bot-cjk",
                        "session": True,
                        "roles": "開発担当" * 6,
                        "five_hour": 80,
                        "seven_day": 40,
                        "pacing": {"level": "slow", "max_subagents": 1, "reason": "使用量が高いです⚠️" * 6},
                        "tasks": [],
                    },
                ],
            }
        }
        for tab in ("ops", "bots"):
            for cols in (50, 56, 57, 100, 200):
                state = fleet_deck.DeckState(snap, initial_tab=tab)
                lines = fleet_deck.render_lines(state, cols, 20, ansi=False)
                self.assertEqual(len(lines), 20, (tab, cols))
                for line in lines:
                    self.assertEqual(fleet_deck.display_width(line), cols, (tab, cols, line))
                    self.assertNotIn("……", line, (tab, cols, line))

    def test_bots_tab_renders_non_normal_pacing_and_ignores_normal_or_malformed(self):
        snap = {
            "panel": {
                "usage_stop": 95,
                "bots": [
                    {
                        "name": "worker-a",
                        "account": "worker-a",
                        "session": True,
                        "roles": "dev",
                        "five_hour": 30,
                        "seven_day": 20,
                        "pacing": {"level": "normal", "max_subagents": 3, "reason": "ok"},
                        "tasks": [],
                    },
                    {
                        "name": "worker-b",
                        "account": "worker-b",
                        "session": True,
                        "roles": "build",
                        "five_hour": 84,
                        "seven_day": 50,
                        "pacing": {"level": "slow", "max_subagents": 1, "reason": "5h usage high"},
                        "tasks": [],
                    },
                    {
                        "name": "worker-c",
                        "account": "worker-c",
                        "session": False,
                        "roles": "ops",
                        "five_hour": 96,
                        "seven_day": 70,
                        "pacing": {"level": "pause", "max_subagents": 0, "reason": "quota ceiling reached"},
                        "tasks": [],
                    },
                    {
                        "name": "worker-d",
                        "account": "worker-d",
                        "session": False,
                        "roles": "qa",
                        "five_hour": -1,
                        "seven_day": -1,
                        "pacing": "malformed",
                        "tasks": [],
                    },
                    {
                        "name": "worker-e",
                        "account": "worker-e",
                        "session": False,
                        "roles": "docs",
                        "five_hour": -1,
                        "seven_day": -1,
                        "pacing": {"level": "slow", "max_subagents": float("nan"), "reason": "R" * 200},
                        "tasks": [],
                    },
                    {
                        "name": "worker-f",
                        "account": "worker-f",
                        "session": False,
                        "roles": "release",
                        "five_hour": -1,
                        "seven_day": -1,
                        "pacing": {"level": "slow", "max_subagents": True, "reason": "bool subagents"},
                        "tasks": [],
                    },
                    {
                        "name": "worker-g",
                        "account": "worker-g",
                        "session": False,
                        "roles": "triage",
                        "five_hour": -1,
                        "seven_day": -1,
                        "pacing": {"level": "pause", "max_subagents": False, "reason": ""},
                        "tasks": [],
                    },
                    {
                        "name": "worker-h",
                        "account": "worker-h",
                        "session": False,
                        "roles": "ci",
                        "five_hour": -1,
                        "seven_day": -1,
                        "pacing": {"level": "turbo", "max_subagents": 9, "reason": "unknown level"},
                        "tasks": [],
                    },
                    {
                        "name": "worker-long-roles",
                        "account": "worker-long-roles",
                        "session": True,
                        "roles": "builder, release, shader-qa, integration, ops",
                        "five_hour": -1,
                        "seven_day": -1,
                        "pacing": {"level": "slow", "max_subagents": 1, "reason": "narrow check"},
                        "tasks": [],
                    },
                ],
                "tasks": [],
            }
        }
        for cols in (50, 56, 100, 200):
            state = fleet_deck.DeckState(snap, initial_tab="bots")
            lines = fleet_deck.render_lines(state, cols, 40, ansi=False)
            self.assertEqual(len(lines), 40, cols)
            for line in lines:
                self.assertEqual(fleet_deck.display_width(line), cols, (cols, line))
            rendered = "\n".join(lines)
            line_a = next(ln for ln in lines if "worker-a" in ln)
            line_b = next(ln for ln in lines if "worker-b" in ln)
            line_c = next(ln for ln in lines if "worker-c" in ln)
            line_d = next(ln for ln in lines if "worker-d" in ln)
            line_e = next(ln for ln in lines if "worker-e" in ln)
            line_f = next(ln for ln in lines if "worker-f" in ln)
            line_g = next(ln for ln in lines if "worker-g" in ln)
            line_h = next(ln for ln in lines if "worker-h" in ln)
            line_long = next(ln for ln in lines if "worker-long-roles" in ln)
            self.assertNotIn("pacing:", line_a)
            self.assertIn("pacing: slow (1)", line_b)
            self.assertIn("pacing: pause", line_c)
            self.assertNotIn("pacing: pause (0)", line_c)
            self.assertNotIn("pacing:", line_d)
            self.assertIn("pacing: slow", line_e)
            self.assertIn("pacing: slow", line_f)
            self.assertNotIn("pacing: slow (1)", line_f)
            self.assertIn("pacing: pause", line_g)
            self.assertNotIn("pacing: pause (0)", line_g)
            self.assertNotIn("pacing:", line_h)
            self.assertIn("pacing: slow (1)", line_long, cols)
            if cols >= 100:
                self.assertIn("5h usage high", line_b)
                self.assertIn("quota ceiling reached", line_c)
            self.assertIn("worker-b", rendered)

        # Verify ANSI pacing badge colors (amber for slow, red for pause).
        ansi_bots = "\n".join(fleet_deck.render_lines(fleet_deck.DeckState(snap, initial_tab="bots"), 120, 40, ansi=True))
        self.assertIn(fleet_deck.FG_AMBER + fleet_deck.C_BOLD + "  pacing: slow (1)", ansi_bots)
        self.assertIn(fleet_deck.FG_RED + fleet_deck.C_BOLD + "  pacing: pause", ansi_bots)

        # Verify filtering bots by /pacing, level, and reason works and excludes normal/unknown bots.
        state_f = fleet_deck.DeckState(snap, initial_tab="bots")
        state_f.filter_text = "pacing"
        self.assertEqual(
            [b["name"] for b in state_f.bots_list()],
            ["worker-b", "worker-c", "worker-e", "worker-f", "worker-g", "worker-long-roles"],
        )
        state_f.filter_text = "pause"
        self.assertEqual([b["name"] for b in state_f.bots_list()], ["worker-c", "worker-g"])
        state_f.filter_text = "5h usage"
        self.assertEqual([b["name"] for b in state_f.bots_list()], ["worker-b"])


class FleetDashboardTest(unittest.TestCase):
    def rendered(self, cols, rows=40, view="grid", snapshot=None):
        state = fleet_deck.DeckState(snapshot or fleet_snapshot(), initial_tab="fleet", view=view)
        return state, fleet_deck.render_lines(state, cols, rows, ansi=False)

    def test_agents_snapshot_contract_matches_deck_luau(self):
        # Each field of the fixture is a field that agentEntry of deck.luau writes.
        source = (ROOT / "deck.luau").read_text(encoding="utf-8")
        entry = source[source.index("local function agentEntry") : source.index("local function agentsSnapshot")]
        blocked = fleet_snapshot()["agents"][1]
        keys = set(blocked) | set(blocked["git"]) | set(blocked["pr_info"]) | set(blocked["request"])
        keys |= set(blocked["git"]["files"][0]) | set(blocked["pr_info"]["checks"][0])
        keys |= {"name", "state", "text", "question", "options"}
        for key in sorted(keys):
            self.assertRegex(entry, r"\b%s = " % key, f"deck.luau does not write the field {key}")
        self.assertIn("agents = agentsSnapshot(", source)

    def test_fleet_tab_lists_agents_attention_first_with_all_fields(self):
        state, lines = self.rendered(200)
        self.assertEqual(
            [it["raw"].get("name") or it["id"] for it in state.fleet_items()],
            ["auth-refactor", "billing-webhooks", "search-index", "bg-worker", "docs-quickstart", "T-8"],
        )
        self.assertEqual(state.fleet_counts(), {"all": 5, "needs": 2, "working": 2, "done": 1, "idle": 0})
        text = "\n".join(lines)
        for expected in (
            "0 Fleet (5)",
            "Needs you 2",
            "Rebase onto main and push",
            "5/7",
            "71%",
            "feat/auth-refactor",
            "+214 -61",
            "#412 draft",
            "git push origin feat/auth-refactor",
            "--force-with-lease",
            "a Allow",
            "passes in 0:52",
            "Which retry policy?",
            "1 Exponential",
            ":7700",
            "Explore",
            "@build-box",
            "crates/auth/src/session.rs",
            "+ 10 more files",
            "integration",
            "Fix login retry backoff",
        ):
            self.assertIn(expected, text)

    def test_fleet_tab_fills_each_width_exactly(self):
        for view in ("grid", "table"):
            for cols in (56, 100, 200):
                state, lines = self.rendered(cols, rows=30, view=view)
                self.assertEqual(len(lines), 30, (view, cols))
                for line in lines:
                    self.assertEqual(fleet_deck.display_width(line), cols, (view, cols, line))
                text = "\n".join(lines)
                self.assertIn("auth-refactor", text)
                # The drawer shows from 150 columns, and the grid has whole cards from 76.
                self.assertEqual("PULL REQUEST" in text, cols >= 150, (view, cols))
                if view == "grid":
                    self.assertEqual(state.fleet_cols, {56: 1, 100: 2, 200: 3}[cols])

    def test_fleet_tab_scrolls_to_the_selected_card_in_a_short_frame(self):
        state = fleet_deck.DeckState(fleet_snapshot(), initial_tab="fleet")
        fleet_deck.render_lines(state, 56, 14, ansi=False)
        for _ in range(4):
            state.handle_key("j")
        text = "\n".join(fleet_deck.render_lines(state, 56, 14, ansi=False))
        self.assertIn("docs-quickstart", text)
        self.assertNotIn("auth-refactor", text)

    def test_fleet_keys_answer_in_place_and_name_the_pane(self):
        state = fleet_deck.DeckState(fleet_snapshot(), initial_tab="fleet")
        self.assertTrue(state.handle_key("a"))
        self.assertEqual(state.result_action["action"], "allow_request")
        self.assertEqual(state.result_action["handle"], 7)
        self.assertTrue(state.result_action["reopen"])
        self.assertEqual(
            state.result_action["resume"],
            {"tab": "fleet", "view": "grid", "chip": "all", "filter": "", "key": ["agent", "14"]},
        )

        state = fleet_deck.DeckState(fleet_snapshot(), initial_tab="fleet")
        self.assertTrue(state.handle_key("d"))
        self.assertEqual(state.result_action["action"], "deny_request")

        # A question has no answer key: the pane answers it.
        state = fleet_deck.DeckState(fleet_snapshot(), initial_tab="fleet")
        state.handle_key("l")
        self.assertFalse(state.handle_key("a"))
        self.assertIsNone(state.result_action)
        self.assertTrue(state.handle_key("\r"))
        self.assertEqual(state.result_action, {"action": "focus_pane", "pane_id": 33})

        state = fleet_deck.DeckState(fleet_snapshot(), initial_tab="fleet")
        self.assertTrue(state.handle_key("v"))
        self.assertEqual(state.result_action, {"action": "open_diff", "pane_id": 14, "file": ""})

        state = fleet_deck.DeckState(fleet_snapshot(), initial_tab="fleet")
        state.cursor["fleet"] = 3
        self.assertTrue(state.handle_key("\r"))
        self.assertEqual(state.result_action, {"action": "attach_mux", "session": "bg-worker"})

    def test_agent_with_a_request_needs_the_user_before_its_pane_reports_blocked(self):
        snap = fleet_snapshot()
        snap["agents"][1]["state"] = "working"
        state = fleet_deck.DeckState(snap, initial_tab="fleet")
        self.assertEqual(state.fleet_items()[0]["state"], "blocked")
        self.assertEqual(state.fleet_counts()["needs"], 2)
        self.assertIn(" input ", "\n".join(fleet_deck.render_lines(state, 100, 30, ansi=False)))

    def test_fleet_keys_move_filter_and_change_the_view(self):
        state = fleet_deck.DeckState(fleet_snapshot(), initial_tab="fleet")
        fleet_deck.render_lines(state, 200, 40, ansi=False)
        state.handle_key("j")
        self.assertEqual(state.cursor["fleet"], 3)
        state.handle_key("n")
        self.assertEqual(state.cursor["fleet"], 0)
        state.handle_key("n")
        self.assertEqual(state.cursor["fleet"], 1)
        state.handle_key("t")
        self.assertEqual(state.view, "table")
        state.handle_key("c")
        self.assertEqual(state.chip, "needs")
        self.assertEqual([it["id"] for it in state.fleet_items()], ["14", "33"])
        state.handle_key("1")
        self.assertEqual(state.tab, "tasks")
        state.handle_key("0")
        self.assertEqual(state.tab, "fleet")

    def test_fleet_pointer_selects_filters_and_opens(self):
        state = fleet_deck.DeckState(fleet_snapshot(), initial_tab="fleet")
        fleet_deck.render_lines(state, 200, 40, ansi=False)
        item_hits = {target[1]: (row, first) for row, first, _, target in state.hits if target[0] == "item"}
        row, col = item_hits[2]
        self.assertFalse(state.handle_key(f"MOUSE:0:{col + 2}:{row}"))
        self.assertEqual(state.cursor["fleet"], 2)
        # A press on the selected card goes to its pane.
        fleet_deck.render_lines(state, 200, 40, ansi=False)
        self.assertTrue(state.handle_key(f"MOUSE:0:{col + 2}:{row}"))
        self.assertEqual(state.result_action, {"action": "focus_pane", "pane_id": 21})

        state = fleet_deck.DeckState(fleet_snapshot(), initial_tab="fleet")
        fleet_deck.render_lines(state, 200, 40, ansi=False)
        chip_row, chip_col = next((row, first) for row, first, _, target in state.hits if target == ("chip", "done"))
        state.handle_key(f"MOUSE:0:{chip_col}:{chip_row}")
        self.assertEqual(state.chip, "done")
        tab_col = next(first for _, first, _, target in state.hits if target == ("tab", "needs"))
        state.handle_key(f"MOUSE:0:{tab_col}:0")
        self.assertEqual(state.tab, "needs")

    def test_resume_restores_the_view_after_an_answer(self):
        resume = {"tab": "fleet", "view": "table", "chip": "needs", "filter": "", "key": ["agent", "33"]}
        state = fleet_deck.DeckState(fleet_snapshot(), initial_tab="tasks", resume=resume)
        self.assertEqual((state.tab, state.view, state.chip), ("fleet", "table", "needs"))
        self.assertEqual(state.clamp_cursor()["id"], "33")
        # A resume of another shape changes nothing.
        state = fleet_deck.DeckState(fleet_snapshot(), initial_tab="fleet", resume={"tab": 3, "view": "x", "key": "bad"})
        self.assertEqual((state.tab, state.view, state.chip), ("fleet", "grid", "all"))

    def test_live_snapshot_replaces_the_agents_and_keeps_the_cursor(self):
        fresh = fleet_snapshot()
        fresh["agents"] = [a for a in fresh["agents"] if a["pane_id"] != 14]
        cmd = [sys.executable, "-I", "-c", "import sys; sys.stdout.write(sys.argv[1])", json.dumps(fresh)]
        state = fleet_deck.DeckState(fleet_snapshot(), initial_tab="fleet", snapshot_cmd=cmd)
        state.handle_key("l")
        state.handle_key("l")
        self.assertEqual(state.clamp_cursor()["id"], "21")
        self.assertTrue(state.refresh_snapshot())
        self.assertEqual(state.fleet_counts()["needs"], 1)
        self.assertEqual(state.clamp_cursor()["id"], "21")
        self.assertFalse(state.refresh_snapshot())
        # A command that fails leaves the snapshot as it is.
        state.snapshot_cmd = [sys.executable, "-I", "-c", "raise SystemExit(2)"]
        self.assertFalse(state.refresh_snapshot())
        self.assertEqual(state.fleet_counts()["all"], 4)

    def test_live_snapshot_keeps_the_card_that_the_pointer_chose(self):
        fresh = fleet_snapshot()
        fresh["agents"][0]["text"] = "A new report"
        cmd = [sys.executable, "-I", "-c", "import sys; sys.stdout.write(sys.argv[1])", json.dumps(fresh)]
        state = fleet_deck.DeckState(fleet_snapshot(), initial_tab="fleet", snapshot_cmd=cmd)
        fleet_deck.render_lines(state, 100, 40, ansi=False)
        row, first, _, target = next(hit for hit in state.hits if hit[3] == ("item", 2))
        self.assertFalse(state.handle_key(f"MOUSE:0:{first + 2}:{row}"))
        chosen = state.clamp_cursor()["id"]
        self.assertEqual(state.cursor["fleet"], 2)
        self.assertTrue(state.refresh_snapshot())
        self.assertEqual(state.clamp_cursor()["id"], chosen)
        self.assertEqual(state.cursor["fleet"], 2)

    def test_theme_roles_replace_the_default_colors(self):
        names = ("FG_ACCENT", "BG_MAIN", "FG_AMBER", "FG_TEXT")
        saved = {name: getattr(fleet_deck, name) for name in names}
        try:
            fleet_deck.apply_theme(
                {
                    "roles": {"accent": "#102030", "sidebar_bg": "#0a0b0c", "text": "not-a-color"},
                    "states": {"blocked": {"text": "#ffaa00"}, "error": "bad"},
                }
            )
            self.assertEqual(fleet_deck.FG_ACCENT, "\x1b[38;2;16;32;48m")
            self.assertEqual(fleet_deck.BG_MAIN, "\x1b[48;2;10;11;12m")
            self.assertEqual(fleet_deck.FG_AMBER, "\x1b[38;2;255;170;0m")
            self.assertEqual(fleet_deck.FG_TEXT, saved["FG_TEXT"])
            fleet_deck.apply_theme("bad")
        finally:
            for name, value in saved.items():
                setattr(fleet_deck, name, value)

    def test_malformed_agents_do_not_crash_or_overflow(self):
        bad = {
            "agents": [
                "bad",
                {"pane_id": "x", "state": "unknown", "name": "A" * 300, "context": float("nan"), "progress": "9/0"},
                {
                    "pane_id": 2,
                    "state": "blocked",
                    "subagents": ["bad", {"state": "working"}],
                    "git": "bad",
                    "pr_info": {"number": "nan", "checks": "bad"},
                    "request": {"kind": "permission", "handle": None, "text": "B" * 900},
                },
                {"pane_id": 3, "state": "blocked", "request": {"kind": "question", "questions": ["bad", {"options": "bad"}]}},
            ],
            "mux_sessions": [{"name": "s" * 200, "panes": "bad"}],
            "panel": {"tasks": [{"id": "T-1", "state": "open", "request": "C" * 300}]},
        }
        for view in ("grid", "table"):
            for cols in (40, 56, 160):
                state = fleet_deck.DeckState(bad, initial_tab="fleet", view=view)
                for _ in range(6):
                    lines = fleet_deck.render_lines(state, cols, 16, ansi=False)
                    self.assertEqual(len(lines), 16)
                    for line in lines:
                        self.assertEqual(fleet_deck.display_width(line), cols, (view, cols, line))
                    state.handle_key("a")
                    state.handle_key("j")
                self.assertIsNone(state.result_action)

    def test_dump_fleet_tab_cli_fits_56_100_and_200_columns(self):
        env = isolated_env({"AFTERGLOW_DECK_SNAPSHOT": json.dumps(fleet_snapshot())})
        for view in ("grid", "table"):
            for cols in (56, 100, 200):
                proc = subprocess.run(
                    [
                        sys.executable, "-I", str(TOOLS_DIR / "fleet_deck.py"),
                        "--dump-tab", "fleet", "--view", view, "--cols", str(cols), "--rows", "30",
                    ],
                    capture_output=True,
                    text=True,
                    env=env,
                    timeout=30,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                lines = proc.stdout.splitlines()
                self.assertEqual(len(lines), 30, (view, cols))
                for line in lines:
                    self.assertLessEqual(fleet_deck.display_width(line), cols, (view, cols, line))
                self.assertIn("auth-refactor", proc.stdout)
                self.assertIn("Needs you 2", proc.stdout)
                self.assertIn("q Close", lines[-1], (view, cols))

    def test_view_commands_send_the_token_of_the_view(self):
        # The snapshot command prints what it reads, as the theme of the snapshot.
        echo = "import json, sys; print(json.dumps({'agents': [], 'theme': json.load(sys.stdin)}))"
        state = fleet_deck.DeckState({}, initial_tab="fleet", snapshot_cmd=[sys.executable, "-I", "-c", echo], token="tok-1")
        self.assertTrue(state.refresh_snapshot())
        self.assertEqual(state.snapshot["theme"], {"token": "tok-1"})
        self.assertEqual(state.snapshot_misses, 0)
        state.snapshot_cmd = [sys.executable, "-I", "-c", "raise SystemExit(2)"]
        self.assertFalse(state.refresh_snapshot())
        self.assertFalse(state.refresh_snapshot())
        self.assertEqual(state.snapshot_misses, 2)

    def test_a_tab_view_acts_with_its_command_and_stays_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            sent = Path(tmp) / "sent.json"
            save = "import sys; open(sys.argv[1], 'w').write(sys.stdin.read())"
            state = fleet_deck.DeckState(
                fleet_snapshot(), initial_tab="fleet", act_cmd=[sys.executable, "-I", "-c", save, str(sent)], token="tok-2"
            )
            # In a tab, the answer has no view to show again, and Escape does not close the view.
            self.assertTrue(state.handle_key("a"))
            self.assertEqual(state.result_action, {"action": "allow_request", "handle": 7})
            state.send_action(state.result_action)
            state.acts[0].wait(timeout=30)
            self.assertFalse(state.reap_actions())
            self.assertEqual(state.acts, [])
            self.assertEqual(
                json.loads(sent.read_text()), {"token": "tok-2", "action": {"action": "allow_request", "handle": 7}}
            )
            state.chip = "needs"
            state.filter_text = "auth"
            self.assertFalse(state.handle_key("\x1b"))
            self.assertEqual((state.chip, state.filter_text), ("all", ""))
            self.assertTrue(state.handle_key("q"))
            # An action that fails shows its problem in the status line.
            state.act_cmd = [sys.executable, "-I", "-c", "import sys; sys.stderr.write('act: refused'); sys.exit(2)"]
            state.send_action({"action": "dispatch"})
            state.acts[0].wait(timeout=30)
            self.assertTrue(state.reap_actions())
            self.assertIn("act: refused", state.status_msg)

    def set_size(self, fd, cols, rows):
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def frame_after(self, fd, *marks, deadline=20.0, each=None):
        """Reads the output of the view until its last frame shows each of MARKS, and returns its plain rows.
        Calls EACH between the reads."""
        data = b""
        end = time.monotonic() + deadline
        while time.monotonic() < end:
            if each:
                each()
            ready, _, _ = select.select([fd], [], [], 0.05)
            if ready:
                try:
                    data += os.read(fd, 65536)
                except OSError:
                    break
            last = data.decode("utf-8", errors="replace").rpartition("\x1b[H")[2]
            rows = re.sub(r"\x1b\[[0-9;?<]*[A-Za-z]", "", last).split("\r\n")
            if all(any(mark in row for row in rows) for mark in marks):
                return rows
        self.fail(f"the view did not show {marks!r}")

    def view_in_terminal(self, args, env, cols=100, rows=30):
        """Starts the Fleet Deck in a terminal of its own. Returns its process and the descriptor of the terminal."""
        master, slave = pty.openpty()
        self.set_size(slave, cols, rows)
        proc = subprocess.Popen(
            [sys.executable, "-I", str(TOOLS_DIR / "fleet_deck.py"), *args],
            stdin=slave, stdout=slave, stderr=subprocess.PIPE, start_new_session=True,
            env=isolated_env(env),
            preexec_fn=lambda: fcntl.ioctl(0, termios.TIOCSCTTY, 0),
        )
        os.close(slave)

        def stop():
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stderr.close()
            os.close(master)

        self.addCleanup(stop)
        return proc, master

    def close_view(self, proc, master):
        """Closes the view with `q`. Reads its output on, so the view does not wait for room in its terminal."""
        os.write(master, b"q")
        end = time.monotonic() + 20
        while proc.poll() is None and time.monotonic() < end:
            ready, _, _ = select.select([master], [], [], 0.05)
            if ready:
                try:
                    os.read(master, 65536)
                except OSError:
                    break
        self.assertEqual(proc.wait(timeout=5), 0, proc.stderr.read())

    def test_tab_view_follows_the_size_of_its_terminal_and_stays_open_after_an_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            sent = Path(tmp) / "sent.json"
            save = "import sys; open(sys.argv[1], 'w').write(sys.stdin.read())"
            proc, master = self.view_in_terminal(
                ["--tab", "fleet", "--act-cmd", json.dumps([sys.executable, "-I", "-c", save, str(sent)])],
                {"AFTERGLOW_DECK_SNAPSHOT": json.dumps(fleet_snapshot()), "AFTERGLOW_DECK_TOKEN": "tok-3"},
            )
            self.frame_after(master, "q Close")
            # The terminal gets a new size: the view draws again at that size.
            self.set_size(master, 56, 24)
            os.kill(proc.pid, signal.SIGWINCH)
            os.write(master, b"t")
            narrow = self.frame_after(master, "AGENT", "q Close")
            self.assertEqual(len(narrow), 24)
            for row in narrow:
                self.assertEqual(fleet_deck.display_width(row), 56, row)
            # An answer goes to the act command, and the view shows on.
            os.write(master, b"a")
            end = time.monotonic() + 20
            while not (sent.exists() and sent.read_text()) and time.monotonic() < end:
                time.sleep(0.05)
            self.assertEqual(json.loads(sent.read_text())["action"]["action"], "allow_request")
            self.assertEqual(json.loads(sent.read_text())["token"], "tok-3")
            self.assertIsNone(proc.poll())
            self.close_view(proc, master)

    def test_view_reads_the_live_snapshot_while_keys_come(self):
        fresh = fleet_snapshot()
        fresh["agents"][0]["name"] = "renamed-agent"
        cmd = [sys.executable, "-I", "-c", "import sys; sys.stdout.write(sys.argv[1])", json.dumps(fresh)]
        proc, master = self.view_in_terminal(
            ["--tab", "fleet", "--snapshot-cmd", json.dumps(cmd), "--refresh", "0.5"],
            {"AFTERGLOW_DECK_SNAPSHOT": json.dumps(fleet_snapshot())},
        )
        # A key each 50 ms, as a key that repeats: the view still reads the snapshot.
        self.frame_after(master, "renamed-agent", each=lambda: os.write(master, b"g"))
        self.close_view(proc, master)

    def test_dashboard_options_and_commands_match_init_luau(self):
        manifest = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
        config = manifest["config"]
        self.assertEqual((config["dashboard"], config["dashboard_view"], config["sidebar"]), ("tab", "grid", "auto"))
        self.assertNotIn("dashboard_size", config)
        source = (ROOT / "init.luau").read_text(encoding="utf-8")
        self.assertIn("dashboard = { tab = true, overlay = true, off = true }", source)
        self.assertIn("dashboard_view = { grid = true, table = true }", source)
        self.assertIn('dashboard = "tab"', source)
        for command in ("dashboard", "snapshot", "act", "deck"):
            self.assertIn(command, manifest["commands"])
            self.assertIn(f'command == "{command}"', source)
        # A view sends its token on its standard input.
        for command in ("snapshot", "act"):
            self.assertTrue(manifest["commands"][command].get("stdin"), command)
            self.assertNotIn("palette", manifest["commands"][command])
        deck = (ROOT / "deck.luau").read_text(encoding="utf-8")
        for flag in ("--snapshot-cmd", "--act-cmd", "--refresh", "--view", "--tab"):
            self.assertIn(f'"{flag}"', deck)
        self.assertIn("AFTERGLOW_DECK_TOKEN", deck)

    def test_fleet_all_prunes_gone_agents_and_zero_pane_sessions(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc_root = Path(tmp) / "proc"
            proc_root.mkdir()
            # Synthetic live sleeping PID 1001 and zombie PID 1002. PID 1003 does not exist.
            for pid, comm, state, stime in (
                (1001, "claude", "S", 11111),
                (1002, "claude", "Z", 22222),
            ):
                pdir = proc_root / str(pid)
                pdir.mkdir()
                fields = [state, "1", "1", "1", "0", "-1", "0", "0", "0", "0", "0", "0", "0", "0", "0", "20", "0", "1", "0", str(stime)]
                (pdir / "stat").write_text(f"{pid} ({comm}) " + " ".join(fields) + "\n", encoding="utf-8")

            log_fresh = Path(tmp) / "fresh.jsonl"
            log_fresh.write_text("{}\n", encoding="utf-8")
            now = 2_000_000_000.0
            os.utime(log_fresh, (now - 5, now - 5))

            snap = {
                "agents": [
                    {"pane_id": 1, "name": "live-works", "state": "working", "pid": 1001, "comm": "claude", "starttime": 11111, "transcript_path": str(log_fresh)},
                    {"pane_id": 2, "name": "live-untracked", "state": "working"},
                    {"pane_id": 3, "name": "zombie-crashed", "state": "working", "pid": 1002, "comm": "claude", "starttime": 22222},
                    {"pane_id": 4, "name": "dead-pid", "state": "done", "pid": 1003, "comm": "claude", "starttime": 33333},
                    {"pane_id": 5, "name": "explicit-gone", "state": "done", "liveness": "gone"},
                    {"pane_id": 6, "name": "explicit-ended", "state": "done", "ended": True},
                ],
                "mux_sessions": [
                    {"name": "live-mux", "attached": False, "panes": 2, "working": 1, "blocked": 0, "done": 0},
                    {"name": "empty-mux", "attached": False, "panes": 0, "working": 0, "blocked": 0, "done": 0},
                ],
                "panel": {"tasks": []},
            }
            state = fleet_deck.DeckState(snap, initial_tab="fleet")
            items = state.fleet_all(now=now, proc_root=str(proc_root))
            names = [it["raw"].get("name") for it in items]
            self.assertEqual(names, ["live-works", "live-untracked", "live-mux"])

    def test_bots_tab_marks_gone_bot_inactive(self):
        snap = nocti_panel_snapshot()
        snap["panel"]["bots"][0]["liveness"] = "gone"
        state = fleet_deck.DeckState(snap, initial_tab="bots")
        rendered = "\n".join(fleet_deck.render_lines(state, 120, 28, ansi=False))
        # nocti has session=True but liveness="gone", so its indicator must be inactive ○.
        nocti_line = next(ln for ln in rendered.splitlines() if "nocti" in ln and "dev" in ln)
        self.assertIn("○", nocti_line)
        self.assertNotIn("●", nocti_line)

    def test_luau_invariants_locals_encompassing_and_deck_tracking(self):
        # init.luau must stay well below Luau's 200 top-level local chunk limit.
        init_src = (ROOT / "init.luau").read_text(encoding="utf-8")
        top_locals = [ln for ln in init_src.splitlines() if re.match(r"^local\b", ln)]
        self.assertLess(len(top_locals), 180, f"init.luau has {len(top_locals)} top-level locals")

        manifest = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["assets"].get("liveness_probe"), "tools/liveness.py")
        self.assertTrue((ROOT / "tools" / "liveness.py").is_file())

        # Verify encompassing, grouping, liveness, batching, and deck-tab fixes are wired.
        self.assertIn("st.clearAgent", init_src)
        self.assertIn("deckMod.syncDashboardTabs", init_src)
        self.assertIn("deckMod.dashboardIds", init_src)
        self.assertIn("liveness-probe", init_src)
        self.assertIn("gh-batch", init_src)
        wt_src = (ROOT / "worktree.luau").read_text(encoding="utf-8")
        self.assertIn("function M.normalizePath", wt_src)
        self.assertIn("function M.enclosingWorktree", wt_src)
        git_src = (ROOT / "git.luau").read_text(encoding="utf-8")
        self.assertIn("function M.lookupByCwd", git_src)
        self.assertIn("function M.ghBatchStatusEffect", git_src)
        sidebar_src = (ROOT / "sidebar.luau").read_text(encoding="utf-8")
        self.assertIn("occupied_pane", sidebar_src)
        self.assertIn("seenPane", sidebar_src)
        deck_src = (ROOT / "deck.luau").read_text(encoding="utf-8")
        self.assertIn("function M.syncDashboardTabs", deck_src)
        self.assertIn("function M.dashboardIds", deck_src)

    def test_ops_renders_live_remote_slots_occupancy_waiters_and_filter_across_widths(self):
        snap = {
            "panel": {
                "slots": [{"slot": 1, "state": "free", "holder": ""}],
                "systems": [
                    {
                        "name": "gpu-node",
                        "host": "192.0.2.10",
                        "kind": "gpu-builder",
                        "arch": "x86_64",
                        "gpu": "RTX GPU",
                        "slots": 2,
                        "tags": ["linux", "cuda"],
                        "status": "online",
                        "notes": "Remote GPU builder",
                    },
                    {
                        "name": "idle-box",
                        "host": "192.0.2.11",
                        "kind": "server",
                        "arch": "x86_64",
                        "slots": 2,
                        "tags": ["linux"],
                        "status": "online",
                    },
                    {
                        "name": "down-box",
                        "host": "192.0.2.12",
                        "kind": "desktop",
                        "arch": "x86_64",
                        "slots": 1,
                        "tags": ["linux"],
                        "status": "online",
                    },
                    {
                        "name": "notool-box",
                        "host": "192.0.2.13",
                        "kind": "laptop",
                        "arch": "aarch64",
                        "slots": 1,
                        "tags": ["linux"],
                        "status": "online",
                    },
                ],
            },
            "remote_slots": {
                "gpu-node": {
                    "reachable": True,
                    "missing_tool": False,
                    "slots": [
                        {
                            "slot": 1,
                            "state": "held",
                            "holder": "worker-alpha \x1b[31m東京\x1b[0m",
                            "since": 1700000000,
                            "command": ["cmake", "--build", "--preset", "dev", "-j8"],
                            "cwd": "/work/repo",
                        },
                        {"slot": 2, "state": "free"},
                    ],
                    "waiters": [
                        {"holder": "worker-beta", "since": 1700000010, "command": ["ctest", "--test-dir", "build"]},
                    ],
                    "held": 1,
                    "total": 2,
                    "waiting": 1,
                    "checked_at": 1700000020,
                    "error": "",
                },
                "idle-box": {
                    "reachable": True,
                    "missing_tool": False,
                    "slots": [
                        {"slot": 1, "state": "free"},
                        {"slot": 2, "state": "free"},
                    ],
                    "waiters": [],
                    "held": 0,
                    "total": 2,
                    "waiting": 0,
                    "checked_at": 1700000020,
                    "error": "",
                },
                "down-box": {
                    "reachable": False,
                    "error": "timeout",
                    "checked_at": 1700000020,
                },
                "notool-box": {
                    "reachable": True,
                    "missing_tool": True,
                    "slots": [],
                    "waiters": [],
                    "held": 0,
                    "total": 0,
                    "waiting": 0,
                    "checked_at": 1700000020,
                    "error": "",
                },
            },
        }
        for cols in (56, 100, 200):
            state = fleet_deck.DeckState(snap, initial_tab="ops")
            lines = fleet_deck.render_lines(state, cols, 36, ansi=False)
            self.assertEqual(len(lines), 36, cols)
            for line in lines:
                self.assertEqual(fleet_deck.display_width(line), cols, (cols, line))
                self.assertNotIn("\x1b", line)
                self.assertNotIn("[31m", line)
            rendered = "\n".join(lines)
            for expected in (
                "1/2 busy",
                "+1 wait",
                "[1] ● worker-alpha",
                "[2] ○ free",
                "waiters: 1 (worker-beta)",
                "0/2 free",
                "unreachable",
                "no run-slot",
            ):
                self.assertIn(expected, rendered, (cols, expected))
            if cols >= 100:
                self.assertIn("cmake --build --preset dev -j8", rendered)

        # Verify ANSI badge colors: amber for busy/wait, green for free, red for unreachable, muted for missing_tool.
        ansi_out = "\n".join(fleet_deck.render_lines(fleet_deck.DeckState(snap, initial_tab="ops"), 120, 36, ansi=True))
        self.assertIn(fleet_deck.FG_AMBER + fleet_deck.C_BOLD + "1/2 busy", ansi_out)
        self.assertIn(fleet_deck.FG_AMBER + fleet_deck.C_BOLD + " +1 wait", ansi_out)
        self.assertIn(fleet_deck.FG_GREEN + fleet_deck.C_BOLD + "0/2 free", ansi_out)
        self.assertIn(fleet_deck.FG_RED + "unreachable ", ansi_out)
        self.assertIn(fleet_deck.FG_MUTED + "no run-slot ", ansi_out)

        # Fallback to panel.remote_slots when snapshot.remote_slots is absent.
        panel_only = {"panel": dict(snap["panel"], remote_slots=snap["remote_slots"])}
        panel_rendered = "\n".join(fleet_deck.render_lines(fleet_deck.DeckState(panel_only, initial_tab="ops"), 100, 36, ansi=False))
        self.assertIn("1/2 busy", panel_rendered)
        self.assertIn("worker-alpha", panel_rendered)

        # `/` filter matches remote slot holder, command, waiter holder, unreachable, and no run-slot.
        for query, expected_name in (
            ("worker-alpha", "gpu-node"),
            ("cmake --build", "gpu-node"),
            ("worker-beta", "gpu-node"),
            ("ctest", "gpu-node"),
            ("unreachable", "down-box"),
            ("no run-slot", "notool-box"),
        ):
            st = fleet_deck.DeckState(snap, initial_tab="ops")
            st.filter_text = query
            matched = [it["name"] for it in st.ops_items() if it["kind"] == "system"]
            self.assertEqual(matched, [expected_name], query)

    def test_remote_slots_luau_contract_and_local_limits(self):
        manifest = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["assets"].get("remote_slots_probe"), "tools/remote_slots_probe.py")
        self.assertTrue((ROOT / "tools" / "remote_slots_probe.py").is_file())
        self.assertEqual(manifest["config"].get("remote_slots_poll_seconds"), 20)

        deck_src = (ROOT / "deck.luau").read_text(encoding="utf-8")
        init_src = (ROOT / "init.luau").read_text(encoding="utf-8")
        deck_locals = [ln for ln in deck_src.splitlines() if re.match(r"^local\b", ln)]
        init_locals = [ln for ln in init_src.splitlines() if re.match(r"^local\b", ln)]
        self.assertLess(len(deck_locals), 180, f"deck.luau has {len(deck_locals)} top-level locals")
        self.assertLess(len(init_locals), 180, f"init.luau has {len(init_locals)} top-level locals")

        self.assertIn("MaxArgBytes = 3800", deck_src)
        self.assertIn("MinPollSeconds = 5", deck_src)
        self.assertIn("function RemoteSlots.cleanTrim(", deck_src)
        self.assertIn("function RemoteSlots.eligibleNames(", deck_src)
        self.assertIn('afterglow.cancel("remote-slots-probe")', deck_src)
        self.assertIn("remote_slots_backoff_until", deck_src)
        self.assertIn("function M.maybeRunRemoteSlotsProbe(", deck_src)
        self.assertIn("function M.handleRemoteSlotsOutput(", deck_src)
        self.assertIn('"remote-slots-probe"', deck_src)
        self.assertIn("timeout_ms = 8000", deck_src)
        self.assertIn("max_bytes = 65536", deck_src)
        self.assertIn("remote_slots = ds.remote_slots", deck_src)
        self.assertIn("remote_slots = panel.remote_slots", deck_src)

        self.assertIn("remote_slots_poll_seconds = 20", init_src)
        self.assertIn("remote_slots_poll_seconds = { 0, 300 }", init_src)
        self.assertIn("if out.remote_slots_poll_seconds > 0 and out.remote_slots_poll_seconds < 5 then", init_src)
        self.assertIn("deckMod.maybeRunRemoteSlotsProbe(", init_src)
        self.assertIn('elseif id == "remote-slots-probe" then', init_src)
        self.assertIn("deckMod.handleRemoteSlotsOutput(ds, ev, config, tick)\n        return nil", init_src)

    def test_ops_malformed_remote_slots_and_tall_system_header_visibility(self):
        # Malformed remote_slots entries (missing bool reachable, string "false", non-dict, huge/NaN/Inf/negative ints).
        self.assertIsNone(fleet_deck._parse_remote_slots(None))
        self.assertIsNone(fleet_deck._parse_remote_slots("bad"))
        self.assertIsNone(fleet_deck._parse_remote_slots({}))
        self.assertIsNone(fleet_deck._parse_remote_slots({"reachable": "false"}))
        self.assertIsNone(fleet_deck._parse_remote_slots({"reachable": 1}))

        huge = 10**400
        parsed_bad = fleet_deck._parse_remote_slots(
            {
                "reachable": True,
                "missing_tool": "true",  # non-bool string must NOT be treated as True
                "slots": [
                    "not-a-dict",
                    {"slot": True, "state": "held", "holder": "h1", "since": float("nan")},
                    {"slot": huge, "state": "free"},
                    {"slot": -5, "state": "held", "holder": "h3", "command": ["cmd", 42]},
                ],
                "waiters": ["bad", {"holder": "w1", "since": float("inf")}],
                "held": True,
                "total": huge,
                "waiting": -9,
            }
        )
        self.assertIsNotNone(parsed_bad)
        self.assertFalse(parsed_bad["missing_tool"])
        self.assertEqual([s["slot"] for s in parsed_bad["slots"]], [2, 3, 4])
        self.assertEqual(parsed_bad["held"], 2)
        self.assertEqual(parsed_bad["total"], 3)
        self.assertEqual(parsed_bad["waiting"], 0)

        # Short frame (rows=12 -> 7 scrollable rows) with a tall system (6 live slots + metadata = 9 rows):
        # selecting that system must keep its header/name row visible at the top of the viewport.
        tall_snap = {
            "panel": {
                "slots": [{"slot": 1, "state": "free", "holder": ""}],
                "systems": [
                    {
                        "name": "small-node",
                        "host": "192.0.2.10",
                        "kind": "server",
                        "slots": 1,
                        "status": "online",
                    },
                    {
                        "name": "tall-gpu-node",
                        "host": "192.0.2.20",
                        "kind": "gpu-builder",
                        "arch": "x86_64",
                        "gpu": "RTX GPU",
                        "slots": 6,
                        "tags": ["linux", "cuda"],
                        "status": "online",
                        "notes": "Six-slot remote builder",
                    },
                ],
            },
            "remote_slots": {
                "small-node": {"reachable": "false"},  # ignored because reachable is not bool
                "tall-gpu-node": {
                    "reachable": True,
                    "missing_tool": False,
                    "slots": [
                        {"slot": i, "state": "held", "holder": f"job-{i}", "command": ["ninja", f"t{i}"]}
                        for i in range(1, 7)
                    ],
                    "waiters": [{"holder": "wait-1"}],
                    "held": 6,
                    "total": 6,
                    "waiting": 1,
                },
            },
        }
        state = fleet_deck.DeckState(tall_snap, initial_tab="ops")
        # Move cursor: slot 1 -> small-node -> tall-gpu-node.
        state.handle_key("j")
        state.handle_key("j")
        lines = fleet_deck.render_lines(state, 80, 12, ansi=False)
        self.assertEqual(len(lines), 12)
        for line in lines:
            self.assertEqual(fleet_deck.display_width(line), 80, line)
        rendered = "\n".join(lines)
        self.assertIn("tall-gpu-node", rendered)
        self.assertIn("6/6 busy", rendered)
        self.assertNotIn("unreachable", rendered)

    def test_adaptive_tab_bar_keeps_all_six_tabs_visible_and_clickable_across_widths(self):
        snap = {
            "agents": [{"pane_id": i, "name": f"agent-{i}", "state": "working"} for i in range(1, 15)],
            "panel": {
                "settings": {"auto-spawn": "on"},
                "tasks": [{"id": f"T-{i}", "state": "open", "request": f"Task {i}"} for i in range(1, 12)],
                "bots": [{"name": f"worker-{i}", "account": f"worker-{i}", "session": True} for i in range(1, 6)],
                "slots": [{"slot": 1, "state": "free", "holder": ""}],
            },
            "needs": [],
            "git": {"is_repo": True, "files": []},
            "mux_sessions": [],
            "auto_spawn": True,
        }
        expected_tabs = ["fleet", "tasks", "bots", "needs", "changes", "ops"]

        for cols in (40, 56, 80, 90, 100, 140):
            state = fleet_deck.DeckState(snap, initial_tab="fleet")
            ansi_lines = fleet_deck.render_lines(state, cols, 24, ansi=True)
            self.assertEqual(fleet_deck.display_width(fleet_deck._ANSI_ESC.sub("", ansi_lines[0])), cols, cols)
            lines = fleet_deck.render_lines(state, cols, 24, ansi=False)
            self.assertEqual(len(lines), 24, cols)
            for line in lines:
                self.assertEqual(fleet_deck.display_width(line), cols, (cols, line))

            tab_hits = [(first, last, target[1]) for row, first, last, target in state.hits if row == 0 and target[0] == "tab"]
            self.assertEqual([tid for _, _, tid in tab_hits], expected_tabs, cols)
            prev_last = -1
            for idx, (first, last, tid) in enumerate(tab_hits):
                num = fleet_deck.TABS[idx][1]
                self.assertGreaterEqual(first, 0, (cols, tid))
                self.assertGreater(last, first, (cols, tid))
                self.assertLessEqual(last, cols, (cols, tid))
                self.assertGreater(first, prev_last, (cols, tid))
                span = lines[0][first:last]
                self.assertTrue(span.startswith(f" {num}"), (cols, tid, span))
                self.assertTrue(span.endswith(" "), (cols, tid, span))
                if idx < len(tab_hits) - 1:
                    self.assertEqual(lines[0][last], " ", (cols, tid))
                prev_last = last

            # Clicking a separator column leaves the active tab unchanged.
            self.assertFalse(state.handle_key(f"MOUSE:0:{tab_hits[0][1]}:0"))
            self.assertEqual(state.tab, "fleet", cols)

            # Clicking tab 5 switches to "ops".
            ops_first, ops_last, _ = tab_hits[-1]
            self.assertFalse(state.handle_key(f"MOUSE:0:{ops_first}:0"))
            self.assertEqual(state.tab, "ops", cols)
            state.tab = "fleet"
            self.assertFalse(state.handle_key(f"MOUSE:0:{ops_last - 1}:0"))
            self.assertEqual(state.tab, "ops", cols)

            if cols == 140:
                for label in ("0 Fleet (14)", "1 Tasks (11)", "2 Bots & Quotas (5)", "3 Needs You", "4 Changes & PR", "5 Slots & Ops", "Auto-spawn: ON"):
                    self.assertIn(label, lines[0])
            elif cols == 56:
                for label in ("0 Fleet", "1 Tasks", "2 Bots", "3 Needs", "4 PRs", "5 Slots"):
                    self.assertIn(label, lines[0])

        # At 90 columns with active state.tab == "ops", render_lines shows and highlights tab 5 ("5 Slots").
        state_ops = fleet_deck.DeckState(snap, initial_tab="ops")
        plain_90 = fleet_deck.render_lines(state_ops, 90, 24, ansi=False)
        self.assertEqual(fleet_deck.display_width(plain_90[0]), 90)
        self.assertIn(" 5 Slots ", plain_90[0])
        ansi_90 = fleet_deck.render_lines(state_ops, 90, 24, ansi=True)
        self.assertIn(fleet_deck.BG_ACCENT + fleet_deck.FG_DARK + fleet_deck.C_BOLD + " 5 Slots ", ansi_90[0])

        # Even at 40 columns on ops, active tab shows "5 Slots" and all 6 tabs remain clickable.
        plain_40 = fleet_deck.render_lines(state_ops, 40, 24, ansi=False)
        self.assertEqual(fleet_deck.display_width(plain_40[0]), 40)
        self.assertIn(" 5 Slots ", plain_40[0])
        self.assertEqual(
            [target[1] for row, _, _, target in state_ops.hits if row == 0 and target[0] == "tab"],
            expected_tabs,
        )

        # All 6 tabs with non-zero counts still fit and remain clickable at 90 columns.
        busy_snap = dict(snap)
        busy_snap["needs"] = [{"kind": "permission", "handle": 1, "tool": "Bash", "title": "Check"}]
        busy_snap["git"] = {"is_repo": True, "files": [{"status": "M", "path": "a.py"}, {"status": "M", "path": "b.py"}]}
        busy_snap["panel"] = dict(snap["panel"], tabs={"pr_waits": {"count": "1", "rows": [{"text": "example-org/app #1"}]}})
        state_busy = fleet_deck.DeckState(busy_snap, initial_tab="fleet")
        busy_90 = fleet_deck.render_lines(state_busy, 90, 24, ansi=False)
        self.assertEqual(fleet_deck.display_width(busy_90[0]), 90)
        self.assertEqual(
            [target[1] for row, _, _, target in state_busy.hits if row == 0 and target[0] == "tab"],
            expected_tabs,
        )

        # Large (999) counts with auto-spawn OFF keep all 6 tabs clickable and keep the badge at 80-90 columns.
        class HighCountState(fleet_deck.DeckState):
            def tab_counts(self):
                return {tid: 999 for tid, _, _ in fleet_deck.TABS}

        off_snap = dict(snap, auto_spawn=False, panel=dict(snap["panel"], settings={"auto-spawn": "off"}))
        for cols in (40, 56, 80, 90, 100, 140):
            state_999 = HighCountState(off_snap, initial_tab="ops")
            ansi_999 = fleet_deck.render_lines(state_999, cols, 24, ansi=True)
            self.assertEqual(fleet_deck.display_width(fleet_deck._ANSI_ESC.sub("", ansi_999[0])), cols, cols)
            plain_999 = fleet_deck.render_lines(state_999, cols, 24, ansi=False)
            self.assertEqual(fleet_deck.display_width(plain_999[0]), cols, cols)
            self.assertEqual(
                [target[1] for row, _, _, target in state_999.hits if row == 0 and target[0] == "tab"],
                expected_tabs,
                cols,
            )
            if cols in (80, 90):
                self.assertIn("Auto-spawn: OFF", plain_999[0], cols)
                self.assertIn(" 5 Slots ", plain_999[0], cols)

        # Direct _layout_tabs checks at tiny widths below render_lines's 40-column minimum.
        counts_999 = {tid: 999 for tid, _, _ in fleet_deck.TABS}
        pills_24, badge_24, lead_24 = fleet_deck._layout_tabs(fleet_deck.TABS, counts_999, "ops", 24, False)
        self.assertEqual(pills_24, [(tid, f" {num} ") for tid, num, _ in fleet_deck.TABS])
        self.assertEqual((badge_24, lead_24), ("", 1))

        pills_10, badge_10, lead_10 = fleet_deck._layout_tabs(fleet_deck.TABS, counts_999, "ops", 10, False)
        self.assertEqual(pills_10, [(tid, f"{num}") for tid, num, _ in fleet_deck.TABS])
        self.assertEqual((badge_10, lead_10), ("", 0))

    def test_ops_places_remote_systems_below_local_slots_and_before_pr_waits_and_mux(self):
        snap = {
            "panel": {
                "slots": [
                    {"slot": 1, "state": "held", "holder": "worker-a: build"},
                    {"slot": 2, "state": "free", "holder": ""},
                ],
                "waiters": [
                    {"holder": "worker-b: ctest", "bot": "worker-b"},
                ],
                "tabs": {
                    "pr_waits": {
                        "count": "1",
                        "rows": [
                            {
                                "text": "example-org/app #42 · worker-a · 3/4 passed",
                                "state": "working",
                                "cells": [
                                    [{"text": "example-org/app #42"}],
                                    [{"text": "worker-a"}],
                                    [{"text": "3/4 passed"}],
                                ],
                            }
                        ],
                    }
                },
                "systems": [
                    {
                        "name": "gpu-node",
                        "host": "192.0.2.10",
                        "kind": "gpu-builder",
                        "arch": "x86_64",
                        "slots": 2,
                        "status": "online",
                    },
                    {
                        "name": "arm-box",
                        "host": "192.0.2.11",
                        "kind": "cpu-builder",
                        "arch": "aarch64",
                        "slots": 1,
                        "status": "busy",
                    },
                ],
            },
            "mux_sessions": [
                {"name": "bg-worker", "attached": False, "panes": 2, "working": 1, "blocked": 0},
            ],
            "auto_spawn": True,
        }
        state = fleet_deck.DeckState(snap, initial_tab="ops")
        self.assertEqual(
            [it["kind"] for it in state.ops_items()],
            ["slot", "slot", "slot_wait", "system", "system", "pr_wait", "mux"],
        )

        lines = fleet_deck.render_lines(state, 90, 28, ansi=False)
        self.assertEqual(len(lines), 28)
        for line in lines:
            self.assertEqual(fleet_deck.display_width(line), 90, line)

        def row_of(needle):
            for idx, ln in enumerate(lines):
                if needle in ln:
                    return idx
            self.fail(f"missing {needle!r} in rendered ops tab")

        slot1_row = row_of("Build Slot 1")
        slot2_row = row_of("Build Slot 2")
        waiter_row = row_of("Waiting: worker-b")
        sys_hdr_row = row_of("Remote Systems (2)")
        gpu_row = row_of("gpu-node")
        arm_row = row_of("arm-box")
        pr_row = row_of("example-org/app #42")
        mux_row = row_of("mux:bg-worker")

        self.assertLess(slot1_row, slot2_row)
        self.assertLess(slot2_row, waiter_row)
        self.assertEqual(sys_hdr_row, waiter_row + 1)
        self.assertLess(sys_hdr_row, gpu_row)
        self.assertLess(gpu_row, arm_row)
        self.assertLess(arm_row, pr_row)
        self.assertLess(pr_row, mux_row)


class InstallHooksTest(unittest.TestCase):
    def test_install_and_uninstall_wrappers(self):
        script = HOOKS_DIR / "install-hooks.sh"
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = Path(tmp) / "bin"
            res = subprocess.run(
                ["sh", str(script), "--bin-dir", str(bin_dir)],
                capture_output=True,
                text=True,
                env=isolated_env({"HOME": tmp}),
                timeout=30,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            for name in ("aglow-agent-hook", "aglow-session-start"):
                wrapper = bin_dir / name
                self.assertTrue(wrapper.is_file(), f"missing {wrapper}")
                mode = wrapper.stat().st_mode
                self.assertTrue(bool(mode & stat.S_IXUSR), f"{wrapper} is not executable")
                text = wrapper.read_text(encoding="utf-8")
                self.assertIn(str(HOOKS_DIR), text)

            res2 = subprocess.run(
                ["sh", str(script), "--bin-dir", str(bin_dir), "--uninstall"],
                capture_output=True,
                text=True,
                env=isolated_env({"HOME": tmp}),
                timeout=30,
                check=False,
            )
            self.assertEqual(res2.returncode, 0, res2.stderr)
            self.assertFalse((bin_dir / "aglow-agent-hook").exists())
            self.assertFalse((bin_dir / "aglow-session-start").exists())

    def test_install_hooks_quotes_special_chars_and_replaces_symlinks_atomically(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # Copy hooks/ into a directory containing spaces and a single quote.
            weird_hooks = tmp_path / "pkg with 'quote' and space" / "hooks"
            shutil.copytree(HOOKS_DIR, weird_hooks)
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            sentinel = tmp_path / "sentinel.txt"
            sentinel.write_text("KEEP ME\n", encoding="utf-8")
            (bin_dir / "aglow-agent-hook").symlink_to(sentinel)

            res = subprocess.run(
                ["sh", str(weird_hooks / "install-hooks.sh"), "--bin-dir", str(bin_dir)],
                capture_output=True,
                text=True,
                env=isolated_env({"HOME": tmp}),
                timeout=30,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            # Symlink was replaced atomically, not followed.
            wrapper = bin_dir / "aglow-agent-hook"
            self.assertFalse(wrapper.is_symlink())
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "KEEP ME\n")

            # Generated wrapper executes cleanly with no AFTERGLOW_PANE (exits 0).
            run_wrap = subprocess.run(
                [str(wrapper)],
                input="{}",
                capture_output=True,
                text=True,
                env=isolated_env({"HOME": tmp}),
                timeout=30,
                check=False,
            )
            self.assertEqual(run_wrap.returncode, 0, run_wrap.stderr)


if __name__ == "__main__":
    unittest.main()

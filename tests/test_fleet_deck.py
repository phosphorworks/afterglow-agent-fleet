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

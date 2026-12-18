#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit and contract tests for Fleet Deck overlay and hook wrapper installer."""

import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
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
                    "umbrella": "ScarletNX",
                    "bot": "",
                    "request": "Fix login retry backoff",
                    "directory": "/home/user/Projects/ScarletNX/web",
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
                    "directory": "/home/user/Projects/phosphor-works/.worktrees/ws136/workspace",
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
        self.assertIn("ScarletNX", rendered)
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

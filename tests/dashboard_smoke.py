#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Opens the fleet dashboard of Agent Fleet in a nested KWin and answers a permission request in it.

The run checks these items:
- The `snapshot` command answers only for a pane that shows the Fleet Deck.
- The `allow` command refuses a program in a pane, so only the user answers a request.
- The dashboard reads the live snapshot, which lists the agent and its request.
- The key `a` in the dashboard allows the request, and the dashboard shows again without it.
- The key `q` closes the dashboard.

The run has private runtime, state, configuration, data and home directories, so it reaches no session and no window
of the user. Requires the nested_desktop dependencies, Bash and the aglow of the build next to afterglow.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

PERMISSIONS = ["terminal.read", "terminal.input", "process", "files.read", "open_url", "mux", "mux.agent", "remote"]

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("binary", type=Path)
parser.add_argument("--afterglow-tests", type=Path, default=None,
                    help="Path to Afterglow's afterglow/tests directory containing nested_desktop.py")
parser.add_argument("--artifacts", type=Path, default=None, help="Directory for screenshots of the dashboard")
parser.add_argument("--size", default="1600x1000", help="Size of the nested output (default: 1600x1000)")
parser.add_argument("--timeout", type=float, default=180, help="Seconds for the whole run (default: 180)")
parser.add_argument("--private-bus", action="store_true", help=argparse.SUPPRESS)
options = parser.parse_args()
package = Path(__file__).resolve().parents[1]
tests_dir = options.afterglow_tests
if tests_dir is None:
    sibling = package.parent / "Afterglow" / "afterglow" / "tests"
    if sibling.is_dir():
        tests_dir = sibling
if tests_dir is not None and str(tests_dir.resolve()) not in sys.path:
    sys.path.insert(0, str(tests_dir.resolve()))
try:
    from nested_desktop import (HeadlessDesktop, Session, check, exit_on_sigterm, private_root, require_private_mux,
                                run_on_private_bus)
except ImportError as exc:
    sys.exit(
        f"dashboard_smoke.py: cannot import nested_desktop ({exc}). "
        "Pass --afterglow-tests /path/to/Afterglow/afterglow/tests or add it to PYTHONPATH."
    )

binary = str(options.binary.resolve())
if not options.private_bus:
    cmd = [sys.executable, __file__, binary, "--private-bus", "--size", options.size]
    if tests_dir is not None:
        cmd.extend(["--afterglow-tests", str(tests_dir.resolve())])
    if options.artifacts is not None:
        cmd.extend(["--artifacts", str(options.artifacts.resolve())])
    # At the time limit, the whole run stops: KWin and Afterglow too (run_on_private_bus).
    sys.exit(run_on_private_bus(cmd, options.timeout))
exit_on_sigterm()
width, height = (int(part) for part in options.size.split("x"))
root = private_root()
home = os.environ["HOME"]
(Path(home) / ".bashrc").write_text("PS1='FLEET> '\n")
conf = root / "phosphor-works/afterglow"
conf.mkdir(parents=True)
# The dashboard runs `aglow run agent-fleet snapshot`: the aglow of this build comes first in the PATH of the panes.
pane_path = str(Path(binary).parent) + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin")
(conf / "config.json").write_text(json.dumps({
    "Terminal": {"shell": "/bin/bash", "env": {"HOME": home, "PATH": pane_path}, "confirmClose": False},
    "Control": {"allowReadText": True}, "QuickTerminal": {"shortcut": ""}, "Audio": {"enabled": False},
    "Animation": {"cursor": False, "scroll": False, "splits": False},
    "Scripts": {"packages": {"agent-fleet": {"enabled": True, "permissions": PERMISSIONS}},
                "config": {"agent-fleet": {"git": False, "ports": False, "pr_status": False, "subagent_scan": False,
                                           "dashboard_size": "pane", "dashboard_refresh_seconds": 1}}}}))
with HeadlessDesktop(root, width=width, height=height) as desktop:
    env = dict(desktop.env, QT_FORCE_STDERR_LOGGING="1", QT_LOGGING_TO_CONSOLE="1")
    require_private_mux(env, root)
    packages = Path(env["XDG_DATA_HOME"]) / "phosphor-works/afterglow/packages"
    packages.mkdir(parents=True)
    shutil.copytree(
        package,
        packages / "agent-fleet",
        ignore=shutil.ignore_patterns(".git", ".github", "tests", "__pycache__", ".claude", ".agents"),
    )
    s = Session(binary, env, root / "application.log")
    ctl, panes, screen, wait = s.ctl, s.panes, s.screen, s.wait

    def shot(name):
        if options.artifacts is not None:
            options.artifacts.mkdir(parents=True, exist_ok=True)
            desktop.screenshot(options.artifacts / f"{name}.png")

    def snapshot(pane):
        """The live snapshot for PANE, or None while the pane does not show the Fleet Deck."""
        result = s.run("--pane", pane, "agent-fleet", "snapshot", check_status=False)
        return json.loads(result.stdout) if result.returncode == 0 else None

    def agent_of(snap, pane):
        return next((a for a in (snap or {}).get("agents", []) if a.get("pane_id") == pane), None)

    request = dashboard = None
    try:
        s.start("fleet-dashboard")
        first = wait(panes)[0]["id"]
        wait(lambda: "FLEET>" in screen(first))
        wait(lambda: (s.script("agent-fleet") or {}).get("status") == "active")
        desktop.activate()

        # An agent in a tab of its own: it reports its work, then asks for a permission. The request run stays
        # open until its answer.
        agent = int(ctl("new-tab", "--pane", first))
        wait(lambda: "FLEET>" in screen(agent))
        s.run("--pane", agent, "agent-fleet", "report", "working", "Edit src/main.rs")
        request = subprocess.Popen([s.aglow, "run", "--pane", str(agent), "agent-fleet", "request"], env=env,
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        request.stdin.write(json.dumps({"kind": "permission", "tool": "Bash", "text": "git push origin feat/demo"}))
        request.stdin.close()

        # No pane shows the Fleet Deck: the snapshot, which holds the call of the request, goes to nobody.
        refused = s.run("--pane", first, "agent-fleet", "snapshot", check_status=False)
        check(refused.returncode == 2 and "does not show the Fleet Deck" in refused.stderr, refused)
        # A program in a pane cannot answer the request.
        denied = s.run("--pane", agent, "agent-fleet", "allow", check_status=False)
        check(denied.returncode != 0 and request.poll() is None, denied)

        dashboard = subprocess.Popen([s.aglow, "run", "--pane", str(first), "agent-fleet", "dashboard"], env=env,
                                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     text=True)
        entry = wait(lambda: agent_of(snapshot(first), agent))
        check(entry["state"] == "working" and entry["request"]["kind"] == "permission", entry)
        check(entry["request"]["text"] == "git push origin feat/demo" and entry["request"]["tool"] == "Bash", entry)
        check(entry["text"] != "" and entry["age"] != "", entry)
        shot("dashboard-request")

        # The cursor is on the agent that needs the user. `a` allows its request in the dashboard.
        desktop.text("a")
        out, err = request.communicate(timeout=15)
        check(request.returncode == 0 and "allow" in out, (request.returncode, out, err))
        # The dashboard shows again, and its agent has no request.
        again = wait(lambda: (lambda e: e if e and "request" not in e else None)(agent_of(snapshot(first), agent)))
        check(again["state"] == "working" and again["text"] == "Approved", again)
        check(dashboard.poll() is None, "the dashboard closed after the answer")
        shot("dashboard-answered")

        desktop.text("t")
        shot("dashboard-table")
        desktop.text("q")
        check(dashboard.wait(timeout=15) == 0, dashboard.stderr.read())
        wait(lambda: snapshot(first) is None)
        print("PASS: the dashboard lists the agent and its request from the live snapshot, `a` allows the request "
              "and the dashboard shows again, and `q` closes it. A program in a pane gets no snapshot without the "
              "dashboard and cannot allow a request.")
    except Exception:
        print(s.log_text(5000), file=sys.stderr)
        raise
    finally:
        for process in (request, dashboard):
            if process is not None and process.poll() is None:
                process.kill()
        s.close()

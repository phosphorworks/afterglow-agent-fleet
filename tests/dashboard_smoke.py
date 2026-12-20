#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Opens the fleet dashboard tab of Agent Fleet in a nested KWin and answers a permission request in it.

The run checks these items:
- The `snapshot` and `act` commands answer only a view of the Fleet Deck, which sends its token.
- The `allow` command refuses a program in a pane, so only the user answers a request.
- The `dashboard` command opens the dashboard in a tab, first in the window, and a second run opens no second tab.
- The tab reads the live snapshot, which lists the agents and the request.
- The key `a` in the tab allows the request, and the tab stays open and shows the agent without the request.
- The cards show the name, the step, the progress, the context and the Git branch that each agent has.
- A press of the pointer on a chip filters the agents, and a press on a selected card goes to the pane of its agent.
- The key `t` shows the table, and no line of a view is longer than the tab.
- The key `q` closes the tab, and a press on the pinned `◆ Fleet` place of the top bar opens it and shows it again.
- The `deck fleet` command still opens the overlay, and the key `a` in it allows a request.

The run has private runtime, state, configuration, data and home directories, so it reaches no session and no window
of the user. Requires the nested_desktop dependencies, Bash and the aglow of the build next to afterglow.
"""
import argparse
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

PERMISSIONS = ["terminal.read", "terminal.input", "process", "files.read", "open_url", "mux", "mux.agent", "remote"]

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("binary", type=Path)
parser.add_argument("--afterglow-tests", type=Path, default=None,
                    help="Path to Afterglow's afterglow/tests directory containing nested_desktop.py")
parser.add_argument("--artifacts", type=Path, default=None, help="Directory for screenshots of the dashboard")
parser.add_argument("--size", default="1600x1000", help="Size of the nested output (default: 1600x1000)")
parser.add_argument("--columns", type=int, default=0,
                    help="Columns of a window that does not fill the output, for a narrow dashboard. The run then "
                         "sends no pointer press, because it does not know where the window is")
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
    cmd = [sys.executable, __file__, binary, "--private-bus", "--size", options.size, "--columns",
           str(options.columns)]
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
# The agents work in a repository with one change that is not committed.
repo = Path(home) / "demo-app"
repo.mkdir()
git_env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
for argv in (["init", "-q", "-b", "feat/demo"], ["-c", "user.name=Fleet", "-c", "user.email=fleet@example.invalid",
                                                 "commit", "-q", "--allow-empty", "-m", "start"]):
    subprocess.run(["git", "-C", str(repo), *argv], check=True, env=git_env)
(repo / "main.rs").write_text("fn main() {}\n")
conf = root / "phosphor-works/afterglow"
conf.mkdir(parents=True)
# The dashboard runs `aglow run agent-fleet snapshot`: the aglow of this build comes first in the PATH of the panes.
pane_path = str(Path(binary).parent) + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin")
(conf / "config.json").write_text(json.dumps({
    "Terminal": {"shell": "/bin/bash", "env": {"HOME": home, "PATH": pane_path}, "confirmClose": False},
    # A window with no title bar: the rows of the tab start below the one row of the top bar.
    "Window": ({"startMode": "normal", "initialColumns": options.columns, "initialRows": 50} if options.columns
               else {"startMode": "fullscreen"}),
    "Control": {"allowReadText": True}, "QuickTerminal": {"shortcut": ""}, "Audio": {"enabled": False},
    "Animation": {"cursor": False, "scroll": False, "splits": False},
    "Scripts": {"packages": {"agent-fleet": {"enabled": True, "permissions": PERMISSIONS}},
                "config": {"agent-fleet": {"git_refresh_seconds": 5, "ports": False, "pr_status": False,
                                           "subagent_scan": False, "dashboard_refresh_seconds": 1}}}}))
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
            # The change of a tab has an animation: the screenshot waits for its end.
            time.sleep(1.0)
            options.artifacts.mkdir(parents=True, exist_ok=True)
            desktop.screenshot(options.artifacts / f"{name}.png")

    def refused(*args):
        """Runs a command of a view with no token. The fleet must refuse it."""
        result = subprocess.run([s.aglow, "run", "--pane", str(first), "agent-fleet", *args], env=env, text=True,
                                input=json.dumps({"token": "", "action": {"action": "dispatch"}}),
                                capture_output=True, timeout=20)
        check(result.returncode == 2 and "only" in result.stderr, args, result)

    def too_long(pane):
        """The lines of the screen of PANE that are longer than the pane."""
        cols = next(p["cols"] for p in panes() if p["id"] == pane)
        return [line for line in screen(pane).splitlines() if len(line) > cols]

    def start_agent(name, report, text, **fields):
        """An agent NAME in a tab of its own, in the repository. It reports REPORT with TEXT, and FIELDS as the
        user variables agent_<field>. Returns its pane. `ctl send-text` reads the escapes of its text, so the
        backslashes that printf must get are doubled."""
        pane = int(ctl("new-tab", "--pane", first))
        wait(lambda: "FLEET>" in screen(pane))
        sets = "".join("\\\\033]1337;SetUserVar=agent_%s=%s\\\\007" % (key, base64.b64encode(value.encode()).decode())
                       for key, value in dict(fields, name=name).items())
        ctl("send-text", "--pane", pane, f"cd {repo} && printf '{sets}' && clear\n")
        wait(lambda: any(p["id"] == pane and p.get("cwd") == str(repo) for p in panes()))
        s.run("--pane", pane, "agent-fleet", "report", report, text)
        return pane

    def click(pane, needle):
        """Presses the pointer on the middle of the first NEEDLE of the screen of PANE, the dashboard tab. The tab
        has the whole width of the window, and one row of the top bar above it and one row of the footer below."""
        info = next(p for p in panes() if p["id"] == pane)
        row, line = next((i, line) for i, line in enumerate(screen(pane).splitlines()) if needle in line)
        px = (line.index(needle) + len(needle) / 2) * width / info["cols"]
        py = (row + 1.5) * height / (info["rows"] + 2)
        desktop.pointer(6, px, py)
        time.sleep(0.1)
        desktop.pointer(4, px, py)
        time.sleep(0.1)
        desktop.pointer(5, px, py)
        time.sleep(0.3)

    def ask(pane, call):
        """A permission request of the agent in PANE. Its run stays open until its answer."""
        run = subprocess.Popen([s.aglow, "run", "--pane", str(pane), "agent-fleet", "request"], env=env,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        run.stdin.write(json.dumps({"kind": "permission", "tool": "Bash", "text": call}))
        run.stdin.close()
        return run

    request = second = deck = None
    try:
        s.start("fleet-dashboard")
        first = wait(panes)[0]["id"]
        wait(lambda: "FLEET>" in screen(first))
        wait(lambda: (s.script("agent-fleet") or {}).get("status") == "active")
        desktop.activate()

        # Three agents. The first one asks for a permission.
        agent = start_agent("auth-refactor", "working", "Edit src/main.rs", step="Rebase onto main", progress="5/7",
                            context="62")
        reviewer = start_agent("docs-quickstart", "done", "Tests pass. Ready for review", context="31")
        start_agent("search-index", "error", "cargo build failed", step="Build the index", progress="2/6")
        request = ask(agent, "git push origin feat/demo")

        # A program in a pane has no token: it gets no snapshot, runs no action and cannot answer the request.
        refused("snapshot")
        refused("act")
        denied = s.run("--pane", agent, "agent-fleet", "allow", check_status=False)
        check(denied.returncode != 0 and request.poll() is None, denied)

        # The dashboard opens in a tab, first in the window. A second run shows the same tab.
        before = {p["id"] for p in panes()}
        s.run("--pane", first, "agent-fleet", "dashboard")
        dash = wait(lambda: next((p["id"] for p in panes() if p["id"] not in before), None))
        wait(lambda: "git push origin feat/demo" in screen(dash), timeout=20)
        # A card of a narrow tab has no row for the branch.
        wait(lambda: options.columns or "feat/demo" in screen(dash).replace("git push origin feat/demo", ""),
             timeout=40)
        text = screen(dash)
        check("search-index" in text and "docs-quickstart" in text and "Ready for review" in text, text)
        check("auth-refactor" in text and "Rebase onto main" in text and "5/7" in text and "62%" in text, text)
        # A card of a narrow tab shows the step of its agent, and not its last report too.
        check(options.columns or "cargo build failed" in text, text)
        print(json.dumps(next(p for p in panes() if p["id"] == dash)), file=sys.stderr)
        s.run("--pane", agent, "agent-fleet", "dashboard")
        check({p["id"] for p in panes()} == before | {dash}, panes())
        refused("snapshot")
        refused("act")
        check(not too_long(dash), too_long(dash))
        shot("tab-grid-request")

        # The cursor is on the agent that needs the user. `a` allows its request, and the tab stays open.
        wait(lambda: next(p for p in panes() if p["id"] == dash).get("focused"))
        desktop.text("a")
        out, err = request.communicate(timeout=15)
        check(request.returncode == 0 and "allow" in out, (request.returncode, out, err))
        wait(lambda: (options.columns or "Approved" in screen(dash))
             and "git push origin feat/demo" not in screen(dash))
        check(dash in {p["id"] for p in panes()}, "the dashboard tab closed after the answer")
        shot("tab-grid-answered")

        # The pointer: a chip filters the agents, a first press on a card selects it and a second one goes to its
        # pane. The tab stays open, and the `dashboard` command shows it again.
        if options.columns:
            # No pointer: the key `n` goes to no agent now, so the cursor moves to the last card with `l`.
            desktop.text("ll")
            desktop.key("Return")
        else:
            click(dash, "Done 1")
            wait(lambda: "auth-refactor" not in screen(dash) and "docs-quickstart" in screen(dash))
            click(dash, "All 3")
            wait(lambda: "auth-refactor" in screen(dash))
            click(dash, "docs-quickstart")
            # The tab reads a live snapshot between the two presses: the cursor stays on the card.
            time.sleep(1.5)
            click(dash, "docs-quickstart")
        wait(lambda: next(p for p in panes() if p["id"] == reviewer).get("focused"))
        s.run("--pane", reviewer, "agent-fleet", "dashboard")
        wait(lambda: next(p for p in panes() if p["id"] == dash).get("focused"))
        check({p["id"] for p in panes()} == before | {dash}, panes())

        desktop.text("t")
        wait(lambda: "AGENT" in screen(dash))
        check(not too_long(dash), too_long(dash))
        shot("tab-table")
        desktop.text("t")
        wait(lambda: "AGENT" not in screen(dash))

        desktop.text("q")
        wait(lambda: dash not in {p["id"] for p in panes()})
        refused("snapshot")

        if not options.columns:
            # The pinned place of the tab in the top bar opens the tab again, and shows it from another tab.
            def press_pin():
                info = next(p for p in panes() if p["id"] == first)
                px, py = 9 * width / (info["cols"] + 2), 0.5 * height / (info["rows"] + 3)
                for kind, pause in ((6, 0.1), (4, 0.1), (5, 0.3)):
                    desktop.pointer(kind, px, py)
                    time.sleep(pause)

            press_pin()
            again = wait(lambda: next((p["id"] for p in panes() if p["id"] not in before), None))
            wait(lambda: "auth-refactor" in screen(again), timeout=20)
            ctl("focus", "--pane", first)
            wait(lambda: next(p for p in panes() if p["id"] == first).get("focused"))
            press_pin()
            wait(lambda: next(p for p in panes() if p["id"] == again).get("focused"))
            check({p["id"] for p in panes()} == before | {again}, panes())
            desktop.text("q")
            wait(lambda: again not in {p["id"] for p in panes()})

        # The Deck overlay stays for a quick look: `a` in its Fleet tab allows the request of the second agent.
        ctl("focus", "--pane", first)
        wait(lambda: next(p for p in panes() if p["id"] == first).get("focused"))
        second = ask(reviewer, "gh pr create --fill")
        # The fleet has the request before the overlay opens, so the cursor of the overlay is on its card.
        time.sleep(2.0)
        deck = subprocess.Popen([s.aglow, "run", "--pane", str(first), "agent-fleet", "deck", "fleet"], env=env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        def allowed():
            desktop.text("a")
            time.sleep(0.5)
            return second.poll() is not None
        wait(allowed, timeout=30)
        check(second.returncode == 0 and "allow" in second.stdout.read(), second.returncode)
        check(deck.poll() is None, "the Deck overlay closed after the answer")
        shot("overlay-answered")
        wait(lambda: desktop.text("q") or deck.poll() is not None, timeout=30)
        check(deck.returncode == 0, deck.stderr.read())
        print("PASS: the dashboard tab lists the agents and the request from the live snapshot, `a` allows the "
              "request and the tab stays open, `t` shows the table, and `q` closes the tab. The Deck overlay "
              "allows a request too. A program in a pane gets no snapshot, runs no action and cannot allow a "
              "request.")
    except Exception:
        shot("failure")
        print(s.log_text(5000), file=sys.stderr)
        raise
    finally:
        for process in (request, second, deck):
            if process is not None and process.poll() is None:
                process.kill()
        s.close()

#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Hides tabs of a mux session in a nested KWin: `afterglow ctl detach-tab background` and the `hide-tab` command of
Agent Fleet. After each hide, the program of the tab keeps its process ID, `afterglow mux ls` lists its session, and
no window shows it.

The run has a mux daemon of its own. Its runtime, state, configuration, data and home directories are private, so
it reaches no session and no window of the user. Requires the nested_desktop dependencies, Bash, dbus-run-session and
the aglow and aglow-mux of the build next to afterglow.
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
parser.add_argument("--timeout", type=float, default=300, help="Seconds for the whole run (default: 300)")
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
                                run_on_private_bus, wait_for)
except ImportError as exc:
    sys.exit(
        f"hide_tab_smoke.py: cannot import nested_desktop ({exc}). "
        "Pass --afterglow-tests /path/to/Afterglow/afterglow/tests or add it to PYTHONPATH."
    )

binary = str(options.binary.resolve())
if not options.private_bus:
    cmd = [sys.executable, __file__, binary, "--private-bus"]
    if tests_dir is not None:
        cmd.extend(["--afterglow-tests", str(tests_dir.resolve())])
    # At the time limit, the whole run stops: KWin, Afterglow and the mux daemon too (run_on_private_bus).
    sys.exit(run_on_private_bus(cmd, options.timeout))
exit_on_sigterm()
# The private directory of run_on_private_bus: the nested KWin, Afterglow and the mux daemon make their sockets in
# its runtime directory, not beside the user's.
root = private_root()
home = os.environ["HOME"]
(Path(home) / ".bashrc").write_text("PS1='HIDE> '\n")
conf = root / "phosphor-works/afterglow"
conf.mkdir(parents=True)
(conf / "config.json").write_text(json.dumps({
    "Terminal": {"shell": "/bin/bash", "env": {"HOME": home}, "confirmClose": False},
    "Control": {"allowReadText": True}, "QuickTerminal": {"shortcut": ""}, "Audio": {"enabled": False},
    "Animation": {"cursor": False, "scroll": False, "splits": False},
    "Scripts": {"allowAgentSessions": True,
                "packages": {"agent-fleet": {"enabled": True, "permissions": PERMISSIONS}},
                "config": {"agent-fleet": {"git": False, "ports": False, "pr_status": False}}}}))
with HeadlessDesktop(root) as desktop:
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

    def mux(*args):
        result = subprocess.run([binary, "mux", *args], env=env, capture_output=True, text=True, timeout=20)
        check(result.returncode == 0, f"mux {args} exited {result.returncode}: {result.stderr}")
        return result.stdout.strip()

    def sessions():
        return {entry["name"]: entry for entry in json.loads(mux("ls", "--json"))}

    def alive(pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True

    made = 0

    def new_tab(first):
        """A tab whose program writes its process ID to a file: the pane, and the ID."""
        global made
        made += 1
        pid_file = root / f"pid-{made}"
        pane = int(ctl("new-tab", "--pane", first, "--", "/bin/sh", "-c", f"echo $$ > '{pid_file}'; exec sleep 600"))
        wait(lambda: pid_file.exists() and pid_file.read_text().endswith("\n"))
        return pane, int(pid_file.read_text())

    def hidden(name, pid, shown):
        """Session NAME runs the program PID in one pane, and no window shows it. SHOWN still has its window."""
        listed = wait(lambda: sessions().get(name))
        check(not listed["attached"] and listed["panes"] == 1 and listed["agent"], listed)
        check(alive(pid), f"the program {pid} of session {name} ended")
        check(all(p.get("session") != name for p in panes()), panes())
        check(len({p["window"] for p in panes()}) == 1, panes())
        check(sessions()[shown]["attached"], sessions())

    def finished(path):
        """The output of a hide-tab run in a pane, once the shell wrote "status N" after it: the lines before
        that one, and N. A session name can be a number, so a bare status would look like one."""
        lines = path.read_text().splitlines() if path.exists() else []
        return (lines[:-1], lines[-1].split()[1]) if lines and lines[-1].startswith("status ") else None

    programs = []
    try:
        check(mux("new", "--detach", "--agent", "--name", "front") == "front")
        # The window of the session, in the main process of the nested display.
        s.app = subprocess.Popen([binary, "mux", "attach", "front"], env=env, stdout=s.log,
                                 stderr=subprocess.STDOUT)
        first = wait(panes)[0]["id"]
        wait(lambda: "HIDE>" in screen(first))
        wait(lambda: (s.script("agent-fleet") or {}).get("status") == "active")

        # afterglow ctl detach-tab background prints the name of the new session.
        pane, pid = new_tab(first)
        programs.append(pid)
        name = ctl("detach-tab", "background", "--pane", pane)
        check(name and name != "front", name)
        wait(lambda: len(panes()) == 1)
        hidden(name, pid, "front")

        # hide-tab of Agent Fleet, from outside the pane, does the same.
        pane, pid = new_tab(first)
        programs.append(pid)
        run = s.run("--pane", pane, "agent-fleet", "hide-tab")
        other = run.stdout.strip()
        check(other and other not in ("front", name), run)
        wait(lambda: len(panes()) == 1)
        hidden(other, pid, "front")

        # From the shell of the tab that leaves: the answer comes after its pane left the window.
        pane = int(ctl("new-tab", "--pane", first))
        wait(lambda: "HIDE>" in screen(pane))
        pid = int(s.identity(pane))
        programs.append(pid)
        own = root / "own.out"
        ctl("send-text", "--pane", pane, f"'{s.aglow}' run agent-fleet hide-tab > '{own}' 2>&1; echo status $? >> '{own}'\\n")
        printed, status = wait(lambda: finished(own))
        check(status == "0" and len(printed) == 1 and printed[0] not in ("front", name, other), own.read_text())
        third = printed[0]
        wait(lambda: len(panes()) == 1)
        hidden(third, pid, "front")

        # The last tab, from its own shell: the session leaves its window, and both keep running. The command
        # prints the name of the session before the window closes.
        # This is the third hide-tab of the run, and a script gets 3 structural effects each 10 seconds: a
        # fourth one here needs a wait before it.
        shell = int(s.identity(first))
        out = root / "last.out"
        ctl("send-text", "--pane", first, f"'{s.aglow}' run agent-fleet hide-tab > '{out}' 2>&1; echo status $? >> '{out}'\\n")
        # The process of the window can end with its last window: no wait here asks it.
        check(wait_for(lambda: finished(out)) == (["front"], "0"), out.read_text())
        wait_for(lambda: not sessions()["front"]["attached"])
        check(alive(shell), "the shell of the last tab ended")
        check(sessions()["front"]["panes"] == 1 and set(sessions()) == {"front", name, other, third}, sessions())
        check(all(alive(pid) for pid in programs), programs)
        print("PASS: ctl detach-tab background and agent-fleet hide-tab keep the programs running in sessions "
              "that no window shows. The last tab detaches its session.")
    except Exception:
        print(s.log_text(5000), file=sys.stderr)
        raise
    finally:
        try:
            # Ends the sessions and their programs, and with the last one the daemon of the run. What does not
            # answer in time ends with the sweep of the runner.
            subprocess.run([binary, "mux", "kill", "--all", "--force"], env=env, capture_output=True, timeout=5)
        except subprocess.TimeoutExpired:
            pass
        finally:
            s.close()

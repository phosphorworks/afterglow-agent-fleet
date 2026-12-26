#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for tools/remote_slots_probe.py. Runs isolated and never invokes real ssh."""

import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "tools"


def load_probe():
    path = TOOLS_DIR / "remote_slots_probe.py"
    spec = importlib.util.spec_from_file_location("agent_fleet_remote_slots_probe", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


probe = load_probe()


class RemoteSlotsProbeTests(unittest.TestCase):
    def test_generic_jobs_lookup_has_no_hardcoded_subdir(self):
        src = (TOOLS_DIR / "remote_slots_probe.py").read_text(encoding="utf-8")
        # Lookup under $HOME/*/.jobs/run-slot must use a wildcard, never a hardcoded agent subdir.
        self.assertIn('"$HOME"/*/.jobs/run-slot', src)
        self.assertNotRegex(src, re.compile(r"\$HOME/[A-Za-z0-9_-]+/\.jobs/run-slot"))

    def test_eligibility_filtering_and_cap(self):
        systems = [
            {"name": "gpu-1", "host": "192.0.2.10", "kind": "gpu-builder", "slots": 2, "tags": ["linux", "cuda"], "status": "online"},
            {"name": "srv-1", "host": "build.example", "kind": "server", "slots": 4, "tags": [], "status": "busy"},
            {"name": "desk-1", "host": "desk_01", "kind": "desktop", "slots": 3, "tags": {}, "status": "online"},
            {"name": "lap-1", "host": "fe80::1", "kind": "laptop", "slots": 1, "tags": "linux", "status": "online"},
            {"name": "tagged-ssh", "host": "198.51.100.5", "kind": "sbc", "slots": 1, "tags": ["arm64", "SSH"], "status": "online"},
            # Excluded entries:
            {"name": "offline-gpu", "host": "192.0.2.11", "kind": "gpu-builder", "slots": 2, "tags": ["ssh"], "status": "offline"},
            {"name": "console-box", "host": "192.0.2.12", "kind": "gpu-builder", "slots": 2, "tags": ["console", "ssh"], "status": "online"},
            {"name": "no-ssh-sbc", "host": "192.0.2.13", "kind": "sbc", "slots": 1, "tags": ["arm64"], "status": "online"},
            {"name": "empty-host", "host": "", "kind": "server", "slots": 2, "tags": ["ssh"], "status": "online"},
            {"name": "dup", "host": "192.0.2.14", "kind": "server", "slots": 2, "tags": [], "status": "online"},
            {"name": "dup", "host": "192.0.2.15", "kind": "server", "slots": 2, "tags": [], "status": "online"},
        ]
        selected = probe.select_eligible_systems(systems)
        self.assertEqual([s["name"] for s in selected], ["gpu-1", "srv-1", "desk-1", "lap-1", "tagged-ssh", "dup"])
        self.assertEqual(selected[-1]["host"], "192.0.2.14")

        # Cap at 8 systems.
        many = [
            {"name": f"node-{i}", "host": f"192.0.2.{10 + i}", "kind": "server", "slots": 2, "status": "online"}
            for i in range(12)
        ]
        capped = probe.select_eligible_systems(many)
        self.assertEqual(len(capped), 8)
        self.assertEqual([s["name"] for s in capped], [f"node-{i}" for i in range(8)])

    def test_hostname_injection_rejected_and_ssh_multiplexing_disabled(self):
        bad_hosts = [
            "",
            "-oProxyCommand=id",
            "-Jjump",
            "host; rm -rf /",
            "host\nfoo",
            "host\n",
            "host with spaces",
            "host\tfoo",
            "user@host",
            "host$(id)",
            "host`id`",
            "host|cat",
            "host/path",
            "a" * 254,
            None,
            123,
        ]
        for bad in bad_hosts:
            self.assertFalse(probe.is_valid_host(bad), repr(bad))
            with self.assertRaises(ValueError, msg=repr(bad)):
                probe.build_ssh_argv(bad)

        raw = [{"name": f"bad-{i}", "host": h, "kind": "server", "status": "online"} for i, h in enumerate(bad_hosts)]
        self.assertEqual(probe.select_eligible_systems(raw), [])

        # Valid hosts produce hardened ssh argv with multiplexing disabled, `--` terminator, and `bash -s`.
        argv = probe.build_ssh_argv("gpu-node.example", connect_timeout=3, ssh_bin="/usr/bin/ssh")
        self.assertEqual(
            argv,
            [
                "/usr/bin/ssh",
                "-o", "BatchMode=yes",
                "-o", "ConnectTimeout=3",
                "-o", "ServerAliveInterval=3",
                "-o", "ServerAliveCountMax=1",
                "-o", "ClearAllForwardings=yes",
                "-o", "ForwardAgent=no",
                "-o", "RequestTTY=no",
                "-o", "ControlMaster=no",
                "-o", "ControlPath=none",
                "-o", "ControlPersist=no",
                "-T",
                "--",
                "gpu-node.example",
                "bash",
                "-s",
            ],
        )

    def test_remote_script_validation_and_bash_lookup_chain(self):
        self.assertEqual(probe.validate_remote_script(""), "")
        self.assertEqual(probe.validate_remote_script("/opt/tools/run-slot"), "/opt/tools/run-slot")
        self.assertEqual(probe.validate_remote_script("~/bin/run-slot"), "~/bin/run-slot")
        for bad in (
            "; rm -rf /",
            "$(whoami)",
            "/tmp/has space/run-slot",
            "/tmp/../etc/passwd",
            "-oProxyCommand=x",
            "relative/run-slot",
            "/tmp/a'b/run-slot",
            "/tmp/a\nb",
        ):
            with self.assertRaises(ValueError, msg=repr(bad)):
                probe.validate_remote_script(bad)

        script_with_slots = probe.build_remote_script(slots=2, remote_script="~/custom/run-slot")
        self.assertIn("export PHOSPHOR_BUILD_SLOTS=2", script_with_slots)
        self.assertIn("cand=\"$HOME/\"'custom/run-slot'", script_with_slots)
        self.assertIn("command -v run-slot", script_with_slots)
        self.assertIn("$HOME/Projects/phosphor-works/workspace/tools/run-slot", script_with_slots)
        self.assertIn("$HOME/workspace/tools/run-slot", script_with_slots)
        self.assertIn("shopt -s nullglob", script_with_slots)
        self.assertIn('"$HOME"/*/.jobs/run-slot', script_with_slots)
        self.assertIn('exec python3 -I "$rs" --status --json', script_with_slots)

        script_no_slots = probe.build_remote_script(slots=0)
        self.assertNotIn("PHOSPHOR_BUILD_SLOTS", script_no_slots)
        script_bool_slots = probe.build_remote_script(slots=True)
        self.assertNotIn("PHOSPHOR_BUILD_SLOTS", script_bool_slots)

        # Execute the generated bash script locally (no ssh) in an isolated temp PATH + HOME.
        bash_bin = shutil.which("bash")
        if bash_bin:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                bin_dir = tmp_path / "bin"
                bin_dir.mkdir()
                (bin_dir / "python3").symlink_to(Path(sys.executable))
                clean_env = {"PATH": str(bin_dir), "HOME": str(tmp_path)}

                # 1. Missing tool -> prints {"missing": true} and exits 0.
                res_missing = subprocess.run(
                    [bash_bin, "-s"],
                    input=probe.build_remote_script(slots=2),
                    env=clean_env,
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                self.assertEqual(res_missing.returncode, 0, res_missing.stderr)
                self.assertEqual(json.loads(res_missing.stdout), {"missing": True})

                # 2. Discovers $HOME/*/.jobs/run-slot generically and forwards PHOSPHOR_BUILD_SLOTS.
                jobs_script = tmp_path / "agent-home" / ".jobs" / "run-slot"
                jobs_script.parent.mkdir(parents=True)
                jobs_script.write_text(
                    "import json, os\n"
                    "print(json.dumps({'slots': [{'slot': 1, 'state': 'free'}], 'waiters': [], 'env_slots': os.environ.get('PHOSPHOR_BUILD_SLOTS')}))\n",
                    encoding="utf-8",
                )
                jobs_script.chmod(0o755)
                res_jobs = subprocess.run(
                    [bash_bin, "-s"],
                    input=probe.build_remote_script(slots=4),
                    env=clean_env,
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                self.assertEqual(res_jobs.returncode, 0, res_jobs.stderr)
                parsed = json.loads(res_jobs.stdout)
                self.assertEqual(parsed["env_slots"], "4")
                self.assertEqual(parsed["slots"], [{"slot": 1, "state": "free"}])

                # 3. Explicit --remote-script takes precedence over fallback paths.
                explicit = tmp_path / "custom" / "my-run-slot"
                explicit.parent.mkdir(parents=True)
                explicit.write_text(
                    "import json\nprint(json.dumps({'slots': [{'slot': 1, 'state': 'held', 'holder': 'explicit'}], 'waiters': []}))\n",
                    encoding="utf-8",
                )
                explicit.chmod(0o755)
                res_exp = subprocess.run(
                    [bash_bin, "-s"],
                    input=probe.build_remote_script(slots=2, remote_script=str(explicit)),
                    env=clean_env,
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                self.assertEqual(res_exp.returncode, 0, res_exp.stderr)
                self.assertEqual(json.loads(res_exp.stdout)["slots"][0]["holder"], "explicit")

    def test_parse_valid_clamped_missing_timeout_unreachable_and_malformed(self):
        ts = 1700000000
        valid_json = json.dumps(
            {
                "slots": [
                    {
                        "slot": 1,
                        "state": "held",
                        "holder": "worker-1 \x1b[31mred\x1b[0m\nline2",
                        "since": 1700000000.4,
                        "command": ["cmake", "--build", "--preset", "dev", "-j8"],
                        "cwd": "/work/repo\x00dir",
                    },
                    {"slot": 2, "state": "free"},
                    {"slot": 1e300, "state": "unknown", "since": 1e300, "pid": 999},
                ],
                "waiters": [
                    {
                        "holder": "worker-2",
                        "since": 1e300,
                        "command": ["ctest", "--test-dir", "build"],
                    }
                ],
                "held_back": None,
            }
        )
        ok = probe.parse_remote_output(0, valid_json, "", False, ts)
        self.assertTrue(ok["reachable"])
        self.assertFalse(ok["missing_tool"])
        self.assertEqual(ok["held"], 2)
        self.assertEqual(ok["total"], 3)
        self.assertEqual(ok["waiting"], 1)
        self.assertEqual(ok["checked_at"], ts)
        self.assertEqual(ok["error"], "")
        self.assertEqual(ok["slots"][0]["holder"], "worker-1 red line2")
        self.assertEqual(ok["slots"][0]["cwd"], "/work/repo dir")
        self.assertEqual(ok["slots"][0]["command"], ["cmake", "--build", "--preset", "dev", "-j8"])
        self.assertEqual(ok["slots"][1], {"slot": 2, "state": "free"})
        # Out-of-range 1e300 slot falls back to index 3 and huge timestamps clamp safely.
        self.assertEqual(ok["slots"][2]["slot"], 3)
        self.assertLessEqual(ok["slots"][2]["since"], 10**11)
        self.assertLessEqual(ok["waiters"][0]["since"], 10**11)

        missing = probe.parse_remote_output(0, '{"missing": true}\n', "", False, ts)
        self.assertTrue(missing["reachable"])
        self.assertTrue(missing["missing_tool"])
        self.assertEqual((missing["held"], missing["total"], missing["waiting"]), (0, 0, 0))

        timed = probe.parse_remote_output(-1, "", "timeout", True, ts)
        self.assertEqual(timed, {"reachable": False, "error": "timeout", "checked_at": ts})

        auth = probe.parse_remote_output(255, "", "Permission denied (publickey).", False, ts)
        self.assertEqual(auth, {"reachable": False, "error": "auth failed", "checked_at": ts})

        unreach = probe.parse_remote_output(255, "", "ssh: connect to host 192.0.2.10 port 22: No route to host", False, ts)
        self.assertEqual(unreach, {"reachable": False, "error": "unreachable", "checked_at": ts})

        for bad_out in ("", "not-json", "[]", '{"slots": "nope"}', "{}"):
            bad = probe.parse_remote_output(0, bad_out, "", False, ts)
            self.assertEqual(bad, {"reachable": False, "error": "invalid json", "checked_at": ts}, repr(bad_out))

    def test_cap_payload_size_guarantees_valid_json_under_limit(self):
        # Construct an oversized > 56 KiB payload across 8 systems.
        systems_map = {}
        for s_idx in range(8):
            slots = [
                {
                    "slot": i,
                    "state": "held",
                    "holder": f"worker-{s_idx}-{i}-" + ("x" * 90),
                    "since": 1700000000,
                    "command": ["arg-" + ("y" * 70) for _ in range(10)],
                    "cwd": "/work/" + ("z" * 160),
                }
                for i in range(1, 33)
            ]
            waiters = [
                {"holder": f"waiter-{s_idx}-{i}-" + ("w" * 90), "since": 1700000010, "command": ["cmd-" + ("q" * 70)] * 6}
                for i in range(12)
            ]
            systems_map[f"node-{s_idx}-" + ("n" * 60)] = {
                "reachable": True,
                "missing_tool": False,
                "slots": slots,
                "waiters": waiters,
                "held": len(slots),
                "total": len(slots),
                "waiting": len(waiters),
                "checked_at": 1700000020,
                "error": "",
            }
        big = {"systems": systems_map}
        self.assertGreater(probe._encoded_len(big), probe._MAX_OUTPUT_BYTES)
        capped = probe._cap_payload_size(big, max_bytes=probe._MAX_OUTPUT_BYTES)
        self.assertLessEqual(probe._encoded_len(capped), probe._MAX_OUTPUT_BYTES)
        json.loads(json.dumps(capped, separators=(",", ":")))

        # Extreme cap forces Pass 4 (clearing slots and dropping trailing systems) without exceeding max_bytes.
        tiny_cap = 512
        tight = probe._cap_payload_size(capped, max_bytes=tiny_cap)
        self.assertLessEqual(probe._encoded_len(tight), tiny_cap)
        self.assertIsInstance(tight["systems"], dict)

    def test_parallel_probe_ordering_budget_and_script_forwarding(self):
        systems = [
            {"name": "gpu-node", "host": "192.0.2.10", "kind": "gpu-builder", "slots": 2, "status": "online"},
            {"name": "missing-node", "host": "192.0.2.20", "kind": "server", "slots": 4, "status": "online"},
            {"name": "down-node", "host": "192.0.2.30", "kind": "desktop", "slots": 1, "status": "online"},
            {"name": "offline-node", "host": "192.0.2.40", "kind": "server", "slots": 2, "status": "offline"},
        ]
        seen_scripts = {}
        lock = threading.Lock()

        def fake_runner(host, script, timeout):
            with lock:
                seen_scripts[host] = (script, timeout)
            if host == "192.0.2.10":
                return (
                    0,
                    json.dumps(
                        {
                            "slots": [
                                {"slot": 1, "state": "held", "holder": "worker-1", "since": 1700000001, "command": ["ninja"], "cwd": "/src"},
                                {"slot": 2, "state": "free"},
                            ],
                            "waiters": [{"holder": "worker-2", "since": 1700000005, "command": ["ctest"]}],
                        }
                    ),
                    "",
                    False,
                )
            if host == "192.0.2.20":
                return 0, '{"missing": true}\n', "", False
            return 255, "", "Connection refused", False

        result = probe.probe_systems(systems, timeout=6.0, runner=fake_runner, now=1700000100)
        self.assertEqual(list(result["systems"].keys()), ["gpu-node", "missing-node", "down-node"])
        self.assertIn("export PHOSPHOR_BUILD_SLOTS=2", seen_scripts["192.0.2.10"][0])
        self.assertIn("export PHOSPHOR_BUILD_SLOTS=4", seen_scripts["192.0.2.20"][0])
        self.assertLessEqual(seen_scripts["192.0.2.10"][1], 4.0)
        self.assertEqual(result["systems"]["gpu-node"]["held"], 1)
        self.assertEqual(result["systems"]["gpu-node"]["total"], 2)
        self.assertEqual(result["systems"]["gpu-node"]["waiting"], 1)
        self.assertTrue(result["systems"]["missing-node"]["missing_tool"])
        self.assertFalse(result["systems"]["down-node"]["reachable"])
        self.assertEqual(result["systems"]["down-node"]["error"], "unreachable")

        # Total budget cap: stalled mock host times out cleanly without blocking past budget.
        release = threading.Event()
        self.addCleanup(release.set)

        def slow_runner(host, script, timeout):
            if host == "192.0.2.10":
                release.wait(3.0)
            return 0, '{"slots": [{"slot": 1, "state": "free"}], "waiters": []}', "", False

        start = time.monotonic()
        budget_res = probe.probe_systems(
            [
                {"name": "slow-one", "host": "192.0.2.10", "kind": "server", "status": "online"},
                {"name": "fast-one", "host": "192.0.2.20", "kind": "server", "status": "online"},
            ],
            timeout=0.5,
            runner=slow_runner,
            now=1700000200,
        )
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 2.0)
        self.assertEqual(budget_res["systems"]["slow-one"], {"reachable": False, "error": "timeout", "checked_at": 1700000200})
        self.assertTrue(budget_res["systems"]["fast-one"]["reachable"])

    def test_cli_stalling_ssh_exits_within_budget_and_handles_non_utf8(self):
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = Path(tmp) / "bin"
            bin_dir.mkdir()
            fake_ssh = bin_dir / "ssh"
            fake_ssh.write_text(
                f"""#!{sys.executable}
import sys, time
args = sys.argv[1:]
host = args[args.index("--") + 1] if "--" in args else ""
if host == "192.0.2.99":
    time.sleep(15)
    sys.exit(0)
if host == "192.0.2.98":
    sys.stdout.buffer.write(b'{{"slots":[{{"slot":1,"state":"held","holder":"bad-\\xff\\xfe-utf8"}}],"waiters":[]}}\\n')
    sys.stderr.buffer.write(b'warn \\xff\\xfe\\n')
    sys.exit(0)
sys.stderr.buffer.write(b'error \\xff\\xfe connection refused\\n')
sys.exit(255)
""",
                encoding="utf-8",
            )
            fake_ssh.chmod(0o755)
            systems = [
                {"name": "staller", "host": "192.0.2.99", "kind": "server", "status": "online"},
                {"name": "nonutf8-ok", "host": "192.0.2.98", "kind": "server", "status": "online"},
                {"name": "nonutf8-err", "host": "192.0.2.97", "kind": "server", "status": "online"},
            ]
            start = time.monotonic()
            res = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    str(TOOLS_DIR / "remote_slots_probe.py"),
                    "--systems",
                    json.dumps(systems),
                    "--timeout",
                    "0.7",
                ],
                env={"PATH": str(bin_dir)},
                capture_output=True,
                text=True,
                timeout=6,
                check=False,
            )
            elapsed = time.monotonic() - start
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertLess(elapsed, 3.0)
            out = json.loads(res.stdout)["systems"]
            self.assertEqual(out["staller"]["reachable"], False)
            self.assertEqual(out["staller"]["error"], "timeout")
            self.assertEqual(out["nonutf8-ok"]["reachable"], True)
            self.assertIn("bad-", out["nonutf8-ok"]["slots"][0]["holder"])
            self.assertEqual(out["nonutf8-err"]["reachable"], False)
            self.assertEqual(out["nonutf8-err"]["error"], "unreachable")

    def test_cli_validation_and_empty_eligible_does_not_call_ssh(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"PATH": tmp}
            # Empty eligible systems returns {"systems": {}} with rc 0 and no ssh needed.
            res = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    str(TOOLS_DIR / "remote_slots_probe.py"),
                    "--systems",
                    json.dumps([{"name": "off", "host": "192.0.2.10", "kind": "server", "status": "offline"}]),
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(json.loads(res.stdout), {"systems": {}})

            # Invalid --remote-script exits 2.
            bad_script = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    str(TOOLS_DIR / "remote_slots_probe.py"),
                    "--systems",
                    "[]",
                    "--remote-script",
                    "/tmp/a;id",
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(bad_script.returncode, 2)

            # Invalid --systems JSON exits 1 with valid empty JSON on stdout.
            bad_json = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    str(TOOLS_DIR / "remote_slots_probe.py"),
                    "--systems",
                    "{not-json",
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(bad_json.returncode, 1)
            self.assertEqual(json.loads(bad_json.stdout), {"systems": {}})


if __name__ == "__main__":
    unittest.main()

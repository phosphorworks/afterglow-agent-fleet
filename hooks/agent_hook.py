# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""The hooks of Agent Fleet for coding agents (Claude Code, Antigravity and others).

aglow-agent-hook.sh and aglow-session-start.sh run this file with python3 -I:

    agent_hook.py report STATE [MESSAGE]   report a state: working, blocked, done, error or idle
    agent_hook.py hook [--wait]            a Claude Code hook event on stdin
    agent_hook.py agy [--wait]             an Antigravity hook event on stdin
    agent_hook.py session-start MODE       the card of SessionStart: MODE is auto, --claude or --agy
    agent_hook.py statusline [-- COMMAND...]
                                           the status line JSON of Claude Code on stdin

A state goes to Afterglow as an OSC 7501 report on the agent's terminal when the
hook can write to it, else through `aglow run agent-fleet report`. Subagents go
through `aglow run agent-fleet subagent`. Outside a pane of Afterglow nothing goes.
A hook event never fails the agent's action: the hook exits 0.

With --wait, a permission request and a question of Claude Code (both come as
PermissionRequest) also go to `aglow run agent-fleet request`, with the full
call. The dialog of the terminal shows at the same time, and the first answer
counts. The hook returns the answer of the "Needs you" tab as its decision.
With no answer there, it returns no decision. A
call that matches a secret pattern does not go to Afterglow, and neither does
a call over 1,000 bytes: the pane shows why, and the user answers in the terminal.

With --wait, a PreToolUse event of Antigravity goes to the same command. The
hook of Antigravity runs before its own check of the call, so the request
holds that check back: it waits a short time only. Allow once returns
auto_approve, Deny returns deny, and every other end returns no decision,
so that the check of Antigravity decides.

statusline sets the user variables agent_context and agent_limits from the
JSON, then gives the JSON to COMMAND and prints what COMMAND prints.
"""

import base64
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
import re
import select
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

STATES = ("working", "blocked", "done", "error", "idle")
# The longest message of a report, in characters. The terminal takes at most 2048 bytes.
MAX_MESSAGE = 400
# The most of a hook event that the hook reads, in bytes.
MAX_PAYLOAD = 4 * 1024 * 1024
# The state of an Antigravity pane older than this is from another session.
STATE_MAX_AGE = 24 * 3600
# The longest call that a request shows, in UTF-8 bytes. The hook sends a call
# whole or not at all: the user never allows a part that the tab does not show.
MAX_CALL = 1000
# The longest name of a tool that a request shows, in UTF-8 bytes.
MAX_TOOL = 64
# The seconds that the `request` run has to say that it waits.
REQUEST_START = 10
# The seconds past the wait of Agent Fleet that the hook waits for the decision line.
# The installed hook has 30 seconds past request_wait_seconds. The start, this time,
# the blocked report (REPORT_TIME) and the end of the run (RUN_EXIT and RUN_STOP)
# stay under them.
REQUEST_GRACE = 10
REPORT_TIME = 2
# The seconds that the run has to end after its decision line, and to stop after a signal.
RUN_EXIT = 5
RUN_STOP = 2
# The same limits for a request that holds the dialog of its agent back (Antigravity).
# The installed hook has 10 seconds past held_request_wait_seconds.
HELD_START = 3
HELD_GRACE = 2
HELD_EXIT = 1
HELD_STOP = 1
# The longest wait for an answer that the hook accepts from Agent Fleet, in seconds.
# It is the upper limit of request_wait_seconds.
MAX_REQUEST_WAIT = 540
# The tasks of a session that the hook keeps for agent_progress.
MAX_TASKS = 256

# The controls, the format characters (the bidirectional controls among them), the
# characters with no width or with no ink, and the surrogates. A text shows one
# space in their place. So a call never shows in another order than it runs, no
# character of it is hidden, and no run of blank characters moves a part of it
# out of sight.
_CONTROLS = re.compile(
    "[\x00-\x1f\x7f-\xa0\xad\u034f\u0600-\u0605\u061c\u06dd\u070f\u0890\u0891\u08e2\u115f\u1160\u1680"
    "\u17b4\u17b5\u180b-\u180f\u2000-\u200f\u2028-\u202f\u205f-\u206f\u2800\u3000\u3164\ud800-\udfff\ufe00-\ufe0f"
    "\ufeff\uffa0\ufff0-\ufffb\U000110bd\U000110cd\U00013430-\U0001343f\U0001bca0-\U0001bca3"
    "\U0001d173-\U0001d17a\U000e0000-\U000e0fff]+"
)


# What a question and its options must not have: the controls, the bidirectional
# controls and the surrogates. A question is not a call, so its other characters
# stay. The answer names its question by the exact text.
_QUESTION_CONTROLS = re.compile("[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ud800-\udfff]")


def clean(text, limit=MAX_MESSAGE):
    """Text as a report gives it: no controls, no bidirectional controls, one line, at most limit characters."""
    out = _CONTROLS.sub(" ", str(text or "")).strip()
    out = re.sub(r" {2,}", " ", out)
    if len(out) > limit:
        out = out[: limit - 1] + "…"
    return out


def in_afterglow():
    return bool(
        os.environ.get("AFTERGLOW_PANE_ID")
        or os.environ.get("AFTERGLOW_SOCKET")
        or os.environ.get("TERM_PROGRAM") == "afterglow"
        or "afterglow" in os.environ.get("TERM", "").lower()
        or os.environ.get("AFTERGLOW_FORCE_OSC") == "1"
    )


def write_tty(data):
    """Writes to the controlling terminal. Returns False when there is none."""
    try:
        fd = os.open("/dev/tty", os.O_WRONLY | os.O_NOCTTY | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            view = view[written:]
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def run_quiet(argv, timeout=None):
    timeout = REPORT_TIME if timeout is None else timeout
    try:
        subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def can_run_aglow():
    return bool(os.environ.get("AFTERGLOW_PANE_ID")) and shutil.which("aglow") is not None


def b64(text):
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


# The characters past the cut of a text that the secret check still reads.
SECRET_MARGIN = 256


def public(text, limit=MAX_MESSAGE):
    """A text that leaves the hook, cut to limit: the status of a pane, a user
    variable, an argument of a program. Other programs of the user can read
    these. A text that matches a secret pattern goes as "withheld". The check
    reads the part that shows and SECRET_MARGIN characters past it, because a
    cut can keep the start of a token. It does not read the rest. Else a long
    message would be withheld for a word that never shows. The check reads the
    text as it is and as it shows, because blank runs before a token go away."""
    if not text:
        return clean(text, limit)
    window = limit + SECRET_MARGIN
    if is_secret(str(text)[:window]) or is_secret(clean(text, window)):
        return "withheld"
    return clean(text, limit)


def emit_status(state, message="", kind=""):
    """Reports the state of the agent: one OSC 7501 report, else one aglow run.
    kind tells why a blocked agent waits: permission or question."""
    if state not in STATES or not in_afterglow():
        return
    msg = public(message)
    body = "state=" + state
    if state == "blocked" and kind in ("permission", "question"):
        body += ":kind=" + kind
    if msg:
        body += ":msg=" + b64(msg)
    if write_tty(("\x1b]7501;" + body + "\x07").encode("ascii")):
        return
    if can_run_aglow():
        run_quiet(["aglow", "run", "agent-fleet", "report", state] + ([msg] if msg else []))


def set_user_vars(pairs, clear=()):
    """Sets user variables of the pane: OSC 1337 SetUserVar, else afterglow ctl.
    A variable with no value is left as it is, unless clear names it: then it gets an empty value."""
    pairs = {k: public(v, 64) for k, v in pairs.items() if v or k in clear}
    if not pairs or not in_afterglow():
        return
    data = "".join("\x1b]1337;SetUserVar={}={}\x07".format(k, b64(v)) for k, v in pairs.items())
    if write_tty(data.encode("ascii")):
        return
    if os.environ.get("AFTERGLOW_PANE_ID") and shutil.which("afterglow"):
        run_quiet(["afterglow", "ctl", "set-user-var"] + ["{}={}".format(k, v) for k, v in pairs.items()])


def emit_subagent(args, wait=True):
    """Runs `aglow run agent-fleet subagent ARGS`. Without wait, the hook does not
    wait for the end of the run: a hook that must answer in a short time has none to give."""
    if not (in_afterglow() and can_run_aglow()):
        return
    argv = ["aglow", "run", "agent-fleet", "subagent"] + [public(str(a), 4096) for a in args]
    if wait:
        run_quiet(argv)
        return
    try:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except (OSError, subprocess.SubprocessError):
        pass


def agent_name_var():
    name = os.environ.get("AFTERGLOW_AGENT_NAME", "")
    return {"agent_name": name} if name else {}


def short_path(p):
    return os.path.basename(p.rstrip("/")) or p if p else ""


# --- The call of a request, and the calls that stay out of Afterglow -----------

WITHHELD = "withheld, answer in the terminal"
TOO_LONG = "too long to show, answer in the terminal"
# After the path of a tool that writes a file: the request shows the tool and the path only.
CONTENT_NOTE = "(the terminal shows the content)"
# The same for a request that holds the dialog of its agent back: after Allow once, no dialog comes.
CONTENT_NOTE_HELD = "(the request does not show the content)"
# A line break of a call, in the one line that a request shows.
LINE_BREAK = " ⏎ "

# A call that matches one of these patterns can hold a secret. The hook then
# sends no part of it: the user answers in the terminal, which shows the call.
# The patterns do not find every secret. Each pattern reads a text in a time that
# grows with its length, never with its square: a hook must not hold the agent.
# "TOKEN" in a name, but not a count of tokens: the word "tokens" alone, or after max or num (max_tokens=5).
_TOKEN_NAME = (
    r"(?!(?<=MAX_|MAX-|NUM_|NUM-)TOKENS(?![A-Z0-9_-]))(?!(?<![A-Z0-9_-])TOKENS(?![A-Z0-9_-]))TOKEN"
)
# The start of a token: not in the middle of a word, so a long word is read once.
_WORD_START = r"(?<![A-Za-z0-9_-])"
# After the name of a file.
_FILE_END = r"(?![A-Za-z0-9_.-])"
# Before the name of a file.
_FILE_START = r"(?<![A-Za-z0-9_.-])"

_SECRET_PATTERNS = [
    # Private keys.
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY"),
    re.compile(r"AGE-SECRET-KEY-1"),
    # Tokens with a known form: GitHub, GitLab, Slack, AWS, OpenAI and Anthropic style keys, JWTs, Discord bots,
    # Hugging Face, PyPI, Shopify, Google OAuth, Docker, Vault and SendGrid.
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bglpat-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bxox[abceprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\b[sr]k_(?:live|test)_[A-Za-z0-9]{10,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"),
    re.compile(r"\bnpm_[A-Za-z0-9]{30,}"),
    re.compile(r"\bhf_[A-Za-z0-9]{30,}"),
    re.compile(r"\bpypi-[A-Za-z0-9_-]{30,}"),
    re.compile(r"\bshp(?:at|ca|pa|ss)_[A-Za-z0-9]{20,}"),
    re.compile(r"\bya29\.[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bdckr_pat_[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bdop_v1_[A-Za-z0-9]{30,}"),
    re.compile(r"\bhvs\.[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bSG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}"),
    re.compile(_WORD_START + r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}"),
    re.compile(_WORD_START + r"[MNO][A-Za-z0-9_-]{23,}\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{27,}"),
    # Secret values: an authorization header, a credential in a URL (user:password@, or a long token as the
    # user), an option whose name tells that its value is a secret.
    re.compile(r"(?i)\bauthorization\s*[:=]"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}"),
    re.compile(r"://[^/\s:@]+:[^/\s@]+@"),
    re.compile(r"://[A-Za-z0-9_.~%+-]{16,}@"),
    re.compile(
        r"(?i)(?<![A-Za-z0-9_-])--?(?:[a-z0-9]+[-_])*(?:password|passwd|passphrase|pass|pwd|token|secret|bearer"
        r"|(?:api|access|secret|private|signing|encryption)[-_]?key)(?:[= ]|$)"
    ),
    re.compile(r"(?i)(?:^|\s)-pass(?:in|out)?\s+\S"),
    re.compile(r"(?i)\baws_(?:secret_access_key|session_token)\b"),
    # Programs that take a password in an option, or that take or print secrets.
    re.compile(r"(?:^|[\s;&|(])(?:security\s+find-(?:generic|internet)-password)(?:$|[\s;&|)])"),
    re.compile(r"(?:^|\s)(?:print|get)-(?:access|session|identity)-token(?:$|[\s;&|)])"),
    re.compile(
        r"(?:^|[\s;&|(])(?:sshpass|printenv|gh\s+auth\s+token|gh\s+auth\s+status\s+(?:-t|--show-token)|docker\s+login"
        r"|pass\s+show)(?:$|[\s;&|)])"
    ),
    re.compile(r"(?:^|[;&|(\n])[ \t]*env[ \t]*(?:$|[|>;&)\n])"),
    # Env lines and files: an env file, a key file or a credentials file by name.
    re.compile(_FILE_START + r"\.env(?:rc|\.[A-Za-z0-9_.-]+)?" + _FILE_END),
    re.compile(_FILE_START + r"(?!process\.env|import\.meta\.env)[A-Za-z0-9_.-]{1,64}\.env" + _FILE_END),
    re.compile(
        r"(?i)" + _FILE_START + r"(?:id_(?:rsa|dsa|ecdsa|ed25519)|\.netrc|\.pgpass|\.npmrc|\.pypirc|\.htpasswd"
        r"|\.git-credentials|credentials(?:\.json|\.toml)?|secrets?\.(?:ya?ml|json|toml)"
        r"|terraform\.tfvars)" + _FILE_END
    ),
    re.compile(r"(?i)\.(?:pem|p12|pfx|jks|keystore|tfstate)" + _FILE_END),
    # A key file by its usual names. ".key" alone is also a field of code (event.key).
    re.compile(
        r"(?i)(?<![A-Za-z0-9])(?:private|priv|server|client|ssl|tls|master|signing|secret)[A-Za-z0-9_-]{0,32}\.key"
        + _FILE_END
    ),
    re.compile(r"(?i)(?:\.kube/config|\.docker/config\.json|gh/hosts\.yml|/etc/shadow|service[-_]account[A-Za-z0-9_.-]{0,64}\.json)" + _FILE_END),
]

# A name with "=" or ":" after it: an assignment, a key of JSON or YAML, a header.
_NAMED_VALUE = re.compile(_WORD_START + r"([A-Za-z0-9_-]{1,128})[\"']?\s*([=:])(?=\s*\S)")
# The names that tell that their value is a secret (API_KEY=, X-Api-Key:, password:).
_SECRET_NAME = re.compile(
    r"(?i)(?:" + _TOKEN_NAME + r"|SECRET|PASSWORD|PASSWD|PASSPHRASE|[A-Z0-9][_-]PWD|[A-Z0-9][_-]PASS(?![A-Z])"
    r"|(?:API|ACCESS|PRIVATE|SIGNING|ENCRYPTION|MASTER|AUTH|SSH)[_-]?KEY|CREDENTIALS?|COOKIE"
    r"|(?<![A-Z0-9])JWT(?![A-Z0-9_-]))"
)
# An HTTP client, and its option with a user and a password (curl -u user:pass).
_HTTP_CLIENTS = (
    (re.compile(r"(?:^|[\s;&|(/\"'`])(?:curl|wget)(?=\s|$)"), re.compile(r"\s(?:-u|--user|--proxy-user)[= ]?[^\s:]+:\S")),
    (re.compile(r"(?:^|[\s;&|(/\"'`])(?:http|https|xh)(?=\s|$)"), re.compile(r"\s(?:-a|--auth)[= ]?[^\s:]+:\S")),
)
# A text over this size, in characters, is not read. It counts as a secret, and its call stays in the terminal.
MAX_SECRET_SCAN = 65536


def _named_secret(text):
    """Whether a name of the text tells that its value is a secret."""
    for match in _NAMED_VALUE.finditer(text):
        name = match.group(1)
        if match.group(2) == "=":
            # An option is not an assignment: of --max-token-count=5, the name is "count".
            # The last parts "key", "pass" and "pwd" take the part before them. Of X-Api-Key=, the name is "Api-Key".
            parts = name.rsplit("-", 2)
            name = "-".join(parts[-2:]) if parts[-1].lower() in ("key", "pass", "pwd") else parts[-1]
        if _SECRET_NAME.search(name):
            return True
    return False


# A database client, and its option with a password in it (mysql -pPASSWORD, redis-cli -a PASSWORD).
_DB_CLIENTS = (
    (re.compile(r"(?:^|[\s;&|(/\"'`])(?:mysql|mysqldump|mysqladmin|mariadb|mariadb-dump)(?=\s)"), re.compile(r"\s-p[^\s-]")),
    (re.compile(r"(?:^|[\s;&|(/\"'`])redis-cli(?=\s)"), re.compile(r"\s-a\s+\S")),
)


def _option_after_client(text, clients):
    """Whether a line has one of the clients and, after it, the option of that client."""
    for line in re.sub(r"\\\r?\n", " ", text).splitlines():
        for client, option in clients:
            found = client.search(line)
            if found and option.search(line, found.end() - 1):
                return True
    return False


def is_secret(text):
    """Whether a text matches a secret pattern."""
    text = str(text or "")
    if len(text) > MAX_SECRET_SCAN:
        return True
    return (
        any(p.search(text) for p in _SECRET_PATTERNS)
        or _named_secret(text)
        or _option_after_client(text, _HTTP_CLIENTS)
        or _option_after_client(text, _DB_CLIENTS)
    )


# The tools that act on one file, of Claude Code and of Antigravity, and the names of their path.
_FILE_TOOLS = (
    "edit", "write", "read", "multiedit", "notebookedit", "edit_file", "write_file", "read_file",
    "replace_file_content", "multi_replace_file_content",
)
_PATH_KEYS = ("file_path", "notebook_path", "Path", "TargetFile", "path")


def file_path_of(tool_input):
    """The path of a file tool's input, or ""."""
    return next((str(tool_input[k]) for k in _PATH_KEYS if tool_input.get(k)), "")


def input_is_secret(name, tool_input):
    """Whether the input of a tool call matches a secret pattern. Each text of
    the input is checked as it is, with its line breaks, and each name with its
    value. For a file tool with one path only the path counts: its request
    shows no content. A file tool with no path or with two shows whole, so all of it is checked."""
    paths = [key for key in _PATH_KEYS if tool_input.get(key)] if isinstance(tool_input, dict) else []
    if name.lower() in _FILE_TOOLS and len(paths) == 1:
        return is_secret(str(tool_input[paths[0]]))
    left = [200]  # the most values that the check reads

    def walk(value, depth):
        left[0] -= 1
        if left[0] < 0 or depth > 8:
            return True
        if isinstance(value, str):
            return is_secret(value)
        if isinstance(value, dict):
            for key, item in value.items():
                if isinstance(item, (str, int, float)) and not isinstance(item, bool) and is_secret("{}={}".format(key, item)):
                    return True
                if walk(item, depth + 1):
                    return True
            return False
        if isinstance(value, (list, tuple)):
            return any(walk(item, depth + 1) for item in value)
        return False

    return walk(tool_input, 0)


def one_line(text):
    """A text of several lines as one line, with a mark at each line break:
    the user sees that a call has more than one command."""
    lines = [clean(line, MAX_CALL + 8) for line in str(text or "").splitlines()]
    return LINE_BREAK.join(line for line in lines if line)


# The fields of a shell call that do not change what the command does. A call with
# another field (dangerouslyDisableSandbox) shows whole, as JSON: the user never
# allows a field that the request does not show.
# Each shell tool has its own field for the command. A call that also has the field of
# the other tool shows whole too: the request must show the command that runs.
_SHELL_TOOLS = {
    "bash": ("command", ("description", "timeout", "run_in_background")),
    "run_command": ("CommandLine", ("toolSummary", "WaitMsBeforeAsync", "NotificationTimeoutSeconds")),
}


def call_text(name, tool_input, held=False):
    """The full call of a tool as a request shows it: the command of a shell
    tool, the file of a file tool, else the tool and its input as JSON. A shell
    call with a field that changes how the command runs also shows as JSON. None
    for a call over MAX_CALL bytes: a request shows a call whole or not at all."""
    text = ""
    low = name.lower()
    if not isinstance(tool_input, dict):
        # An input of another form shows whole, as JSON, as the input of a tool with no shell.
        try:
            body = json.dumps(tool_input, ensure_ascii=False)
        except (TypeError, ValueError):
            return None
        text = one_line("{} {}".format(name, body) if tool_input not in (None, "") else name)
    elif low in _SHELL_TOOLS and not any(
        value not in (None, False, "")
        for key, value in tool_input.items()
        if key != _SHELL_TOOLS[low][0] and key not in _SHELL_TOOLS[low][1]
    ):
        text = one_line(tool_input.get(_SHELL_TOOLS[low][0]) or "")
    elif low in _FILE_TOOLS and sum(1 for key in _PATH_KEYS if tool_input.get(key)) <= 1:
        # With two paths the request cannot tell which one the tool takes: such a call shows whole.
        path = file_path_of(tool_input)
        # A request has no room for the content that a tool writes, and it says so.
        note = "" if low in ("read", "read_file") else " " + (CONTENT_NOTE_HELD if held else CONTENT_NOTE)
        text = one_line("{} {}{}".format(name, path, note)) if path else ""
    if not text and isinstance(tool_input, dict):
        try:
            body = json.dumps(tool_input, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            body = ""
        text = one_line("{} {}".format(name, body) if body not in ("", "{}") else name)
    return text if len(text.encode("utf-8")) <= MAX_CALL else None


def _die_with_parent():
    """Runs in the child before exec: the child gets SIGTERM when the hook ends."""
    try:
        import ctypes

        ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG
    except (OSError, AttributeError, ImportError):
        pass


class _Lines:
    """The lines of a pipe, each as a dict."""

    def __init__(self, stream):
        self.fd = stream.fileno()
        self.data = b""

    def read(self, seconds):
        """The next line, or None: no line in time, the end of the pipe, or no JSON object."""
        end = time.monotonic() + seconds
        while b"\n" not in self.data:
            if len(self.data) >= 256 * 1024:
                # No line of the run is this long: a part of a line is never read as a line.
                return None
            left = end - time.monotonic()
            if left <= 0:
                return None
            try:
                ready, _, _ = select.select([self.fd], [], [], left)
                chunk = os.read(self.fd, 65536) if ready else b""
            except OSError:
                return None
            if ready and not chunk:
                return None
            self.data += chunk
        line, _, self.data = self.data.partition(b"\n")
        try:
            parsed = json.loads(line.decode("utf-8", "replace"))
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None


def run_request(request, on_waiting, held=False):
    """Sends a request to Agent Fleet and waits for its answer.

    Runs `aglow run agent-fleet request` with the request on its stdin. The run
    prints one line when the request waits: on_waiting then reports the pane
    blocked, so that the reports from before the request never end it. The run
    prints the decision at its end. Returns the decision line as a dict, or None
    for no decision: no aglow, no window that shows the pane, a run that failed
    or gave no line in time. Any exit status but 0 is no decision. With held,
    the request holds the dialog of its agent back, and the short limits apply.
    """
    start, grace = (HELD_START, HELD_GRACE) if held else (REQUEST_START, REQUEST_GRACE)
    run_exit, run_stop = (HELD_EXIT, HELD_STOP) if held else (RUN_EXIT, RUN_STOP)
    if not (in_afterglow() and can_run_aglow()):
        return None
    try:
        proc = subprocess.Popen(
            ["aglow", "run", "agent-fleet", "request"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            preexec_fn=_die_with_parent,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    decision = None
    try:
        try:
            proc.stdin.write(json.dumps(request).encode("utf-8"))
            proc.stdin.close()
        except OSError:
            return None
        lines = _Lines(proc.stdout)
        first = lines.read(start)
        if first and first.get("waiting") is True:
            on_waiting()
            wait = first.get("wait_seconds")
            wait = wait if isinstance(wait, (int, float)) and 0 < wait <= MAX_REQUEST_WAIT else 30
            decision = lines.read(wait + grace)
        elif first and "decision" in first:
            decision = first
        if decision is not None:
            try:
                if proc.wait(timeout=run_exit) != 0:
                    decision = None
            except subprocess.TimeoutExpired:
                # A run that gave its line and does not end in time. A deny of a request that holds the
                # dialog stays: without it the agent would run a call that the user denied. An allow goes.
                if not (held and decision.get("decision") == "deny"):
                    decision = None
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=run_stop)
            except subprocess.TimeoutExpired:
                proc.kill()
        proc.stdout.close()
    return decision


def summarize_tool(name, tool_input):
    """A short text of a tool call for the status of the pane, which other
    programs can read: a summary that matches a secret pattern is withheld."""
    # Each text that the summary can show is checked whole: the cut of a summary can keep the start of a token.
    if isinstance(tool_input, dict) and any(is_secret(tool_input.get(key)) for key in _SUMMARY_KEYS):
        return "{}: withheld".format(clean(name, 24))
    return _summarize_tool(name, tool_input)


# The fields of a tool input that a summary shows a part of.
_SUMMARY_KEYS = (
    "toolSummary", "description", "command", "CommandLine", "pattern", "query", "Role", "subagent_type", "TypeName",
) + _PATH_KEYS


def _summarize_tool(name, tool_input):
    if not isinstance(tool_input, dict):
        return clean(name, 48)
    low = name.lower()
    if low in ("bash", "run_command"):
        summary = str(tool_input.get("toolSummary") or tool_input.get("description") or "").strip()
        if summary:
            return clean(summary, 48)
        cmd = str(tool_input.get(_SHELL_TOOLS[low][0]) or "").strip()
        if cmd:
            return "Bash: " + clean(cmd.splitlines()[0], 40)
    if low in (
        "edit", "write", "read", "multiedit", "edit_file", "write_file", "read_file",
        "replace_file_content", "multi_replace_file_content",
    ):
        path = str(
            tool_input.get("file_path") or tool_input.get("Path") or tool_input.get("TargetFile") or tool_input.get("path") or ""
        )
        if path:
            return "{}: {}".format(name, clean(short_path(path), 40))
    if low.startswith("mcp__afterglow__"):
        return "Afterglow: " + clean(name[len("mcp__afterglow__"):], 32)
    if low in ("grep", "glob", "search_web"):
        pat = str(tool_input.get("pattern") or tool_input.get("query") or "")
        if pat:
            return "{}: {}".format(name, clean(pat, 36))
    if low in ("agent", "task", "invoke_subagent"):
        desc = str(
            tool_input.get("Role") or tool_input.get("description") or tool_input.get("subagent_type") or tool_input.get("TypeName") or ""
        )
        if desc:
            return "Subagent: " + clean(desc, 36)
    return clean(name, 48)


# A pull request that a command made or showed, and a server that listens.
_PR_COMMAND = re.compile(r"\b(gh\s+pr\s+(create|view)|glab\s+mr\s+(create|view))\b")
_PR_URL = re.compile(r"https://(?:github\.com/[^/\s]+/[^/\s]+/pull|gitlab\.[^/\s]+/\S+/-/merge_requests)/(\d+)\b")
_PORT_URL = re.compile(r"https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1?\]):(\d{2,5})\b", re.IGNORECASE)
_PORT_LISTEN = re.compile(
    r"listening on\s+(?:port\s+(\d{2,5})\b|(?:https?://)?(?:\[[0-9A-Fa-f:]*\]|[A-Za-z0-9.\-]*):(\d{2,5})\b)",
    re.IGNORECASE,
)


def extract_enrichments(command, output):
    """The user variables agent_pr and agent_port from a command and its output."""
    found = {}
    if not output:
        return found
    if command and _PR_COMMAND.search(command):
        m = _PR_URL.search(output)
        if m:
            found["agent_pr"] = "#" + m.group(1)
    m = _PORT_URL.search(output) or _PORT_LISTEN.search(output)
    if m:
        port = int(next(g for g in m.groups() if g))
        if 80 <= port <= 65535:
            found["agent_port"] = str(port)
    return found


# --- The state of an Antigravity pane, for its subagents ---------------------


def state_dir():
    """$XDG_RUNTIME_DIR/afterglow-agent-fleet, private to the user, else None."""
    base = os.environ.get("XDG_RUNTIME_DIR", "")
    if not base or not os.path.isabs(base):
        return None
    path = os.path.join(base, "afterglow-agent-fleet")
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    except OSError:
        return None
    try:
        info = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        return None
    return path


def state_paths(prefix="agy-", name=None):
    """The state file and its lock file of this pane, else (None, None). With
    name, the files of that name (a session of Claude Code) in place of the pane's."""
    pane = os.environ.get("AFTERGLOW_PANE_ID", "")
    directory = state_dir() if (pane or name) else None
    if not directory:
        return None, None
    # Pane IDs start again in each Afterglow process: its socket names the process.
    source = name if name else os.environ.get("AFTERGLOW_SOCKET", "") + "\0" + pane
    key = hashlib.sha256(source.encode()).hexdigest()[:24]
    return os.path.join(directory, prefix + key + ".json"), os.path.join(directory, prefix + key + ".lock")


class PaneState:
    """The state of the pane, locked from open to close so that two hooks do not lose a change."""

    def __init__(self, prefix="agy-", name=None):
        self.path, lock_path = state_paths(prefix, name)
        self.prefix = prefix
        self.lock = None
        self.data = {}
        if not self.path:
            return
        try:
            self.lock = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            fcntl.flock(self.lock, fcntl.LOCK_EX)
        except OSError:
            self.close()
            self.path = None
            return
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            return
        with os.fdopen(fd, "rb") as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or time.time() - info.st_mtime > STATE_MAX_AGE:
                return
            try:
                data = json.loads(f.read(256 * 1024))
            except ValueError:
                return
            if isinstance(data, dict):
                self.data = data

    def save(self):
        if not self.path or self.lock is None:
            return
        directory = os.path.dirname(self.path)
        try:
            fd, tmp = tempfile.mkstemp(dir=directory, prefix="." + self.prefix, suffix=".tmp")
        except OSError:
            return
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(self.data, f)
            os.replace(tmp, self.path)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    def close(self):
        if self.lock is not None:
            os.close(self.lock)
            self.lock = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _read_proc_stat(pid, proc_root="/proc"):
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    try:
        with open(os.path.join(proc_root, str(pid), "stat"), "r", encoding="utf-8", errors="replace") as fh:
            raw = fh.read(4096)
    except OSError:
        return None
    lparen = raw.find("(")
    rparen = raw.rfind(")")
    if lparen < 0 or rparen <= lparen:
        return None
    comm = raw[lparen + 1 : rparen]
    fields = raw[rparen + 2 :].split()
    if len(fields) < 20:
        return None
    try:
        return {"pid": pid, "comm": comm, "state": fields[0], "ppid": int(fields[1]), "starttime": int(fields[19])}
    except ValueError:
        return None


_SHELL_WRAPPERS = frozenset({"sh", "dash", "bash", "zsh", "fish", "ksh", "ash", "env", "timeout", "nice", "nohup"})


def _agent_process_info(proc_root="/proc"):
    info = _read_proc_stat(os.getppid(), proc_root=proc_root)
    if info is None or info["state"] in ("Z", "X", "x"):
        return {}
    for _ in range(4):
        if info["comm"] not in _SHELL_WRAPPERS:
            break
        ppid = info["ppid"]
        if ppid <= 1 or ppid == info["pid"]:
            break
        parent = _read_proc_stat(ppid, proc_root=proc_root)
        if parent is None or parent["state"] in ("Z", "X", "x"):
            break
        info = parent
    if info["comm"] in _SHELL_WRAPPERS:
        return {}
    return {"pid": info["pid"], "comm": info["comm"], "starttime": info["starttime"]}


def _afterglow_host_info(proc_root="/proc"):
    info = _read_proc_stat(os.getppid(), proc_root=proc_root)
    for _ in range(16):
        if info is None or info["state"] in ("Z", "X", "x"):
            return {}
        if info["comm"] == "afterglow":
            return {"host_pid": info["pid"], "host_starttime": info["starttime"]}
        ppid = info["ppid"]
        if ppid <= 1 or ppid == info["pid"]:
            return {}
        info = _read_proc_stat(ppid, proc_root=proc_root)
    return {}


def record_liveness(payload, state="", ended=False, proc_root="/proc"):
    """Records ground-truth process identity and session log path for this pane."""
    if not (in_afterglow() and os.environ.get("AFTERGLOW_PANE_ID")):
        return
    transcript = ""
    if isinstance(payload, dict):
        raw_t = payload.get("transcript_path") or payload.get("transcriptPath") or ""
        if isinstance(raw_t, str) and os.path.isabs(raw_t) and "\0" not in raw_t:
            transcript = raw_t
    proc = _agent_process_info(proc_root=proc_root)
    host = _afterglow_host_info(proc_root=proc_root)
    with PaneState("live-") as live:
        if not live.path:
            return
        if not ended:
            prev_pid = live.data.get("pid")
            prev_st = live.data.get("starttime")
            new_session = live.data.get("ended") is True or (
                bool(proc)
                and prev_pid is not None
                and (prev_pid != proc["pid"] or (prev_st is not None and prev_st != proc["starttime"]))
            )
            if new_session:
                live.data.clear()
        raw_pane = os.environ.get("AFTERGLOW_PANE_ID", "")
        live.data["pane_id"] = int(raw_pane) if raw_pane.isdigit() else raw_pane
        live.data["socket"] = os.environ.get("AFTERGLOW_SOCKET", "")
        if host:
            live.data["host_pid"] = host["host_pid"]
            live.data["host_starttime"] = host["host_starttime"]
        if proc:
            live.data["pid"] = proc["pid"]
            live.data["comm"] = proc["comm"]
            live.data["starttime"] = proc["starttime"]
        if transcript:
            live.data["transcript_path"] = transcript
        if state:
            live.data["state"] = state
        live.data["ended"] = bool(ended)
        live.data["updated_at"] = time.time()
        live.save()


def clear_session_vars():
    """Clears transient agent user variables when a session ends."""
    keys = ("agent_name", "agent_step", "agent_progress", "agent_context", "agent_pr", "agent_port")
    set_user_vars({k: "" for k in keys}, clear=keys)


def agy_env_root():
    raw = os.environ.get("ANTIGRAVITY_SOURCE_METADATA", "")
    if not raw:
        return ""
    try:
        meta = json.loads(raw)
    except ValueError:
        return ""
    return str(meta.get("rootConversationId") or "").strip() if isinstance(meta, dict) else ""


def agy_is_subagent(payload, conv_id, state):
    if payload.get("parentConversationId"):
        return True
    # Antigravity gives each event the root of its conversation (CLI 1.5.22 and later).
    event_root = str(payload.get("rootConversationId") or "").strip()
    if event_root and conv_id:
        return conv_id != event_root
    env_root = agy_env_root()
    if env_root and conv_id and conv_id != env_root:
        return True
    root = str(state.data.get("root_id") or "").strip()
    return bool(root and conv_id and conv_id != root)


def agy_request(payload, sub_id="", sub_name=""):
    """A PreToolUse event of Antigravity with --wait: sends the call to Agent
    Fleet as a request and returns the answer as the decision of the hook.
    Antigravity runs this hook before its own check of the call, and tells no
    hook whether it would ask. So each call that the matcher of the user names
    waits here, and the request says that it holds the dialog back.

    Returns {"decision": "auto_approve"} only when the user pressed Allow once
    for this call, {"decision": "deny", ...} for Deny, and {} in every other
    case: Antigravity then goes on with its own check."""
    call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    name = str(call.get("name") or "")
    args = call.get("args")
    if not name:
        return {}
    text = call_text(name, args, held=True)
    if (
        text is None
        or len(name.encode("utf-8", "replace")) > MAX_TOOL
        or _CONTROLS.search(name)
        or input_is_secret(name, args)
        or is_secret(text)
    ):
        # A call that cannot show whole, or that can hold a secret, stays with Antigravity.
        return {}
    request = {"v": 1, "kind": "permission", "tool": name, "text": text, "holds_dialog": True}
    if sub_id:
        request.update({"agent": sub_id, "agent_name": sub_name})
    summary = summarize_tool(name, args)

    def report_blocked():
        if sub_id:
            emit_subagent(["update", sub_id, "blocked", "--name", sub_name, "Allow " + summary])
        else:
            record_liveness(payload, state="blocked")
            emit_status("blocked", "Allow " + summary, kind="permission")

    # After an answer the hook reports nothing more: Agent Fleet marks the pane itself, and the
    # decision must reach Antigravity inside the time of the hook. After an end with no decision
    # the pane stays blocked. Antigravity then makes its own check, and can ask in the pane. Its
    # next event (PostToolUse) reports that the agent goes on.
    decision = run_request(request, report_blocked, held=True)
    behavior = decision.get("decision") if isinstance(decision, dict) else None
    if behavior == "allow":
        return {"decision": "auto_approve"}
    if behavior == "deny":
        return {"decision": "deny", "reason": "The user denied this call in Afterglow."}
    return {}


def handle_agy(payload, wait=False):
    ev = str(payload.get("hookEventName") or "")
    conv_id = str(payload.get("conversationId") or "").strip()
    with PaneState() as state:
        is_sub = agy_is_subagent(payload, conv_id, state)
        if is_sub:
            return handle_agy_subagent(payload, ev, conv_id, state, wait)
        # The first conversation of a pane is its root, until a SessionStart names another.
        if conv_id and not state.data.get("root_id"):
            state.data["root_id"] = conv_id
            state.save()

    if ev == "PreToolUse":
        record_liveness(payload, state="working")
        # Without --wait the hook gives no decision: Antigravity reads the output of this event as one.
        return agy_request(payload) if wait else {}
    if ev == "PreInvocation":
        inv = payload.get("invocationNum")
        if inv is None or (not isinstance(inv, bool) and inv == 0):
            emit_subagent(["clear-finished"])
            set_user_vars(agent_name_var())
            emit_status("working", "Thinking…")
        record_liveness(payload, state="working")
        return {}
    if ev == "PostToolUse":
        tc = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
        tname = str(tc.get("name") or "")
        targs = tc.get("args") if isinstance(tc.get("args"), dict) else {}
        if tname == "invoke_subagent":
            role = public(targs.get("Role") or targs.get("TypeName") or "Subagent", 36)
            sub_type = public(targs.get("TypeName") or "subagent", 24)
            sid = str(tc.get("id") or "sub:" + role)
            with PaneState() as state:
                pending = state.data.get("pending_roles") if isinstance(state.data.get("pending_roles"), list) else []
                pending.append({"sid": sid, "role": role})
                state.data["pending_roles"] = pending[-16:]
                state.save()
            emit_subagent(["start", sid, role, "Running ({})".format(sub_type)])
            emit_status("working", "Subagent: " + role)
        elif tname == "manage_subagents":
            act = str(targs.get("Action") or targs.get("action") or "")
            if act == "kill_all":
                emit_subagent(["finish-all", "idle"])
            elif act == "kill":
                cids = targs.get("ConversationIds") if "ConversationIds" in targs else targs.get("conversationIds")
                if isinstance(cids, list):
                    for cid in cids[:16]:
                        emit_subagent(["stop", str(cid), "idle"])
        elif tname == "swarm":
            # One entry for the whole swarm: a run of aglow for each worker
            # would hold the agent for seconds.
            act = str(targs.get("Action") or targs.get("action") or "")
            sname = public(targs.get("name") or "", 32)
            if act == "add" and sname:
                tasks = targs.get("tasks")
                n = targs.get("n")
                count = (
                    len(tasks)
                    if isinstance(tasks, list)
                    else (n if (not isinstance(n, bool) and isinstance(n, int) and n > 0) else 1)
                )
                brief = public(targs.get("brief") or "Swarm worker", 40)
                emit_subagent(["start", "swarm:" + sname, sname, "{} workers: {}".format(count, brief)])
            elif act == "kill" and sname:
                emit_subagent(["stop", "swarm:" + sname, "idle"])
        elif tname == "run_workflow":
            wdesc = public(targs.get("Description") or "Workflow", 36)
            emit_subagent(["start", str(tc.get("id") or "workflow"), wdesc, "Running the workflow"])
            emit_status("working", "Workflow: " + wdesc)
        elif tname:
            emit_status("working", summarize_tool(tname, targs))
        if tname == "run_command":
            raw_out = payload.get("output") or payload.get("toolResult") or tc.get("result") or ""
            if isinstance(raw_out, dict):
                output = "\n".join(str(raw_out.get(k) or "") for k in ("stdout", "stderr", "content", "output"))
            else:
                output = raw_out if isinstance(raw_out, str) else ""
            set_user_vars(extract_enrichments(str(targs.get("CommandLine") or ""), output[:256 * 1024]))
        record_liveness(payload, state="working")
        return {}
    if ev == "Stop":
        reason = str(payload.get("terminationReason") or "")
        err = str(payload.get("error") or "")
        if reason == "ERROR" or err:
            emit_status("error", err or "The agent stopped with an error")
            record_liveness(payload, state="error")
        elif reason == "USER_CANCELED":
            emit_subagent(["finish-all", "idle"])
            emit_status("idle")
            record_liveness(payload, state="idle")
        elif payload.get("fullyIdle") is False:
            emit_status("working", "Waiting for subagents")
            record_liveness(payload, state="working")
        else:
            emit_subagent(["finish-all", "done", "Done"])
            emit_status("done", "Ready for review")
            record_liveness(payload, state="done")
        return {}
    if ev == "SessionEnd":
        emit_subagent(["clear"])
        clear_session_vars()
        emit_status("idle")
        record_liveness(payload, state="idle", ended=True)
        return {}
    return {}


def handle_agy_subagent(payload, ev, conv_id, state, wait=False):
    sub_id = conv_id or "subagent"
    roles = state.data.get("roles") if isinstance(state.data.get("roles"), dict) else {}
    sub_name = roles.get(sub_id) or ""
    # Sent after the lock goes: aglow run can take seconds, and the other
    # hooks of the pane wait for the lock.
    stopped = None
    if not sub_name:
        # The role that the root gave with invoke_subagent, in the order of the calls.
        pending = state.data.get("pending_roles") if isinstance(state.data.get("pending_roles"), list) else []
        if pending:
            claimed = pending.pop(0)
            if isinstance(claimed, dict):
                sub_name = str(claimed.get("role") or "")
                old_sid = str(claimed.get("sid") or "")
                if old_sid and old_sid != sub_id:
                    stopped = old_sid
            if sub_name:
                roles[sub_id] = sub_name
                state.data["roles"] = dict(list(roles.items())[-64:])
            state.data["pending_roles"] = pending
            state.save()
    state.close()
    if stopped:
        # A request has its time for the answer only: the stop of the old entry does not take from it.
        emit_subagent(["stop", stopped, "idle"], wait=not (wait and ev == "PreToolUse"))
    sub_name = public(sub_name or payload.get("role") or payload.get("agentName") or "sub-" + sub_id[:6], 36)
    if ev == "PreToolUse":
        return agy_request(payload, sub_id, sub_name) if wait else {}
    if ev == "PreInvocation":
        emit_subagent(["update", sub_id, "working", "--name", sub_name, "Thinking…"])
        return {}
    if ev == "PostToolUse":
        tc = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
        tname = str(tc.get("name") or "")
        if tname:
            emit_subagent(["update", sub_id, "working", "--name", sub_name, summarize_tool(tname, tc.get("args"))])
        return {}
    if ev == "Stop":
        reason = str(payload.get("terminationReason") or "")
        err = str(payload.get("error") or "")
        if reason == "ERROR" or err:
            emit_subagent(["stop", sub_id, "error", public(err or "Subagent error", 80)])
        elif reason == "USER_CANCELED":
            emit_subagent(["stop", sub_id, "idle"])
        else:
            emit_subagent(["stop", sub_id, "done", "Done"])
        return {}
    if ev == "SessionEnd":
        emit_subagent(["stop", sub_id, "idle"])
        return {}
    return {}


# --- Claude Code ---------------------------------------------------------------


def claude_subagent_name(payload, aid, atype):
    direct = public(payload.get("description") or "", 48)
    if direct:
        return direct
    candidates = []
    for key in ("agent_transcript_path", "transcript_path"):
        tp = str(payload.get(key) or "").strip()
        if tp.endswith(".jsonl") and os.path.isabs(tp):
            stem = tp[:-6]
            if aid and stem.endswith("/agent-" + aid):
                candidates.append(stem + ".meta.json")
            elif aid:
                candidates.append(stem + "/subagents/agent-" + aid + ".meta.json")
    for meta_path in candidates:
        try:
            with open(meta_path, "rb") as f:
                meta = json.loads(f.read(64 * 1024))
        except (OSError, ValueError):
            continue
        if isinstance(meta, dict):
            desc = public(meta.get("description") or "", 48)
            if desc:
                return desc
    return atype or aid or "subagent"


def remove_old_states(directory):
    """Removes the task files of sessions that ended long ago. Their lock files
    stay: a hook of a long session can hold one, and a lock that goes would
    let two hooks of that session write at once."""
    now = time.time()
    try:
        names = os.listdir(directory)
    except OSError:
        return
    for name in names:
        if not (name.startswith("tasks-") and name.endswith(".json")):
            continue
        path = os.path.join(directory, name)
        try:
            info = os.lstat(path)
            if stat.S_ISREG(info.st_mode) and now - info.st_mtime > STATE_MAX_AGE:
                os.unlink(path)
        except OSError:
            pass


def claude_tasks(payload, completed):
    """TaskCreated and TaskCompleted: keeps the tasks of the session, and sets
    agent_progress (done/total) and agent_step (the subject of the oldest open task)."""
    session = str(payload.get("session_id") or "").strip()
    task_id = str(payload.get("task_id") or "").strip()
    if not session or not task_id or not in_afterglow():
        return
    subject = public(payload.get("task_subject") or "", 64)
    with PaneState("tasks-", "claude-session\0" + session) as state:
        if not state.path:
            return
        new_session = not os.path.exists(state.path)
        saved = state.data.get("tasks")
        tasks = [t for t in (saved if isinstance(saved, list) else []) if isinstance(t, dict) and t.get("id")]
        known = next((t for t in tasks if t["id"] == task_id), None)
        if not completed and known is None and tasks and all(t.get("done") for t in tasks):
            # Every task of the last list is done: this task starts a new list.
            tasks = []
        if known is None:
            known = {"id": task_id, "subject": subject, "done": False}
            tasks.append(known)
            if len(tasks) > MAX_TASKS:
                tasks = tasks[-MAX_TASKS:]
        elif subject:
            known["subject"] = subject
        if completed:
            known["done"] = True
        state.data = {"tasks": tasks}
        state.save()
        if new_session:
            remove_old_states(os.path.dirname(state.path))
        done = sum(1 for t in tasks if t.get("done"))
        step = next((str(t.get("subject") or "") for t in tasks if not t.get("done")), "")
        # Under the lock: two task events at once set the variables in the order of their saves.
        set_user_vars({"agent_progress": "{}/{}".format(done, len(tasks)), "agent_step": step}, clear=("agent_step",))


def question_request(tool_input):
    """The questions of an AskUserQuestion call as a request gives them, or None
    for an input of another form or one that matches a secret pattern."""
    raw = tool_input.get("questions") if isinstance(tool_input, dict) else None
    if not isinstance(raw, list) or not 1 <= len(raw) <= 4:
        return None
    questions = []
    for item in raw:
        if not isinstance(item, dict):
            return None
        question = item.get("question")
        options = item.get("options")
        if not isinstance(question, str) or not question or not isinstance(options, list) or len(options) > 8:
            return None
        if _QUESTION_CONTROLS.search(question) or len(question.encode("utf-8")) > 512:
            return None
        labels = []
        for opt in options:
            label = opt.get("label") if isinstance(opt, dict) else None
            if not isinstance(label, str) or not label or _QUESTION_CONTROLS.search(label) or len(label.encode("utf-8")) > 128:
                return None
            labels.append({"label": label, "description": clean(opt.get("description") or "", 200)})
        questions.append({
            "question": question,
            "header": clean(item.get("header") or "", 32),
            "multi": item.get("multiSelect") is True,
            "options": labels,
        })
    if input_is_secret("AskUserQuestion", questions):
        return None
    return questions


def claude_question(tool_input, agent_id, label, report):
    """A question of Claude Code with --wait: the PermissionRequest of an
    AskUserQuestion call. The dialog of the terminal shows beside the request,
    and the first answer counts. Returns the answers as Claude Code takes them
    ({question text: answer}), or None for no answer from Afterglow.
    report(text) reports the pane blocked when the request waits."""
    questions = question_request(tool_input)
    if questions is None:
        return None
    request = {"v": 1, "kind": "question", "tool": "AskUserQuestion", "questions": questions}
    if agent_id:
        request.update({"agent": agent_id, "agent_name": label})
    decision = run_request(request, report)
    answers = decision.get("answers") if isinstance(decision, dict) and decision.get("decision") == "allow" else None
    asked = [q["question"] for q in questions]
    if isinstance(answers, dict) and all(isinstance(answers.get(q), str) and answers.get(q) for q in asked):
        return {q: answers[q] for q in asked}
    return None


def handle_claude(payload, wait=False):
    event = str(payload.get("hook_event_name") or "")
    agent_id = str(payload.get("agent_id") or "").strip()
    agent_type = clean(payload.get("agent_type") or "", 36)
    label = claude_subagent_name(payload, agent_id, agent_type) if agent_id else ""
    tool_name = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input")

    def subagent_update(state, text):
        cmd = ["update", agent_id, state]
        if label:
            cmd += ["--name", label]
        emit_subagent(cmd + [text])

    if event == "SubagentStart":
        emit_subagent(["start", agent_id or "subagent", label or "subagent", "Starting…"])
    elif event == "SubagentStop":
        summary = public(payload.get("last_assistant_message") or "", 48) or "Done"
        emit_subagent(["stop", agent_id or "subagent", "done", summary])
    elif event == "UserPromptSubmit":
        emit_subagent(["clear-finished"])
        set_user_vars(agent_name_var())
        emit_status("working", "Thinking…")
        record_liveness(payload, state="working")
    elif event == "PreToolUse" and tool_name:
        if agent_id:
            subagent_update("working", summarize_tool(tool_name, tool_input))
        else:
            emit_status("working", summarize_tool(tool_name, tool_input))
            record_liveness(payload, state="working")
    elif event == "PermissionRequest":
        is_question = tool_name == "AskUserQuestion"
        # Only a permission request shows the call. A question has its own form, and a plan stays in the terminal.
        shows_call = bool(tool_name) and not is_question and tool_name != "ExitPlanMode"
        call = call_text(tool_name, tool_input) if shows_call else ""
        if shows_call and (len(tool_name.encode("utf-8", "replace")) > MAX_TOOL or _CONTROLS.search(tool_name)):
            # A request shows the name of its tool whole or not at all, as its call.
            call = None
        secret = input_is_secret(tool_name, tool_input) or is_secret(call or "")
        if secret:
            detail = "Allow {}: {}".format(clean(tool_name, 32), WITHHELD)
        elif call is None:
            detail = "Allow {}: {}".format(clean(tool_name, 32), TOO_LONG)
        elif is_question:
            questions = tool_input.get("questions") if isinstance(tool_input, dict) else None
            first = questions[0] if isinstance(questions, list) and questions and isinstance(questions[0], dict) else {}
            detail = clean(first.get("question") or "Has a question", 80)
        else:
            detail = "Allow " + summarize_tool(tool_name, tool_input) if tool_name else "Needs approval"
        reported = []

        def report_blocked():
            reported.append(True)
            if agent_id:
                # Agent Fleet saves the text of a running subagent of a session pane: a question stays out of it.
                subagent_update("blocked", "Has a question" if is_question and not secret else detail)
            else:
                record_liveness(payload, state="blocked")
                emit_status("blocked", detail, kind="question" if is_question else "permission")

        decision = None
        answers = None
        if wait and tool_name and not secret and call is not None:
            if is_question:
                answers = claude_question(tool_input, agent_id, label, report_blocked)
            elif shows_call:
                request = {"v": 1, "kind": "permission", "tool": tool_name, "text": call}
                if agent_id:
                    request.update({"agent": agent_id, "agent_name": label})
                decision = run_request(request, report_blocked)
        if not reported:
            report_blocked()
        behavior = decision.get("decision") if isinstance(decision, dict) else None
        if not agent_id and (answers is not None or behavior in ("allow", "deny")):
            record_liveness(payload, state="working")
        if answers is not None:
            # The whole input goes back with the answers: updatedInput replaces the input.
            updated = dict(tool_input)
            updated["answers"] = answers
            print(json.dumps({
                "hookSpecificOutput": {
                    "hookEventName": "PermissionRequest",
                    "decision": {"behavior": "allow", "updatedInput": updated},
                }
            }))
        elif behavior == "allow":
            print(json.dumps({
                "hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}
            }))
        elif behavior == "deny":
            print(json.dumps({
                "hookSpecificOutput": {
                    "hookEventName": "PermissionRequest",
                    "decision": {"behavior": "deny", "message": "The user denied this call in Afterglow."},
                }
            }))
    elif event in ("PostToolUseFailure", "PermissionDenied") and tool_name:
        # The call failed, or Claude Code denied it: the agent goes on.
        if agent_id:
            subagent_update("working", summarize_tool(tool_name, tool_input))
        else:
            emit_status("working", summarize_tool(tool_name, tool_input))
            record_liveness(payload, state="working")
    elif event == "PostToolUse" and tool_name:
        # After an approval the agent works again: the pane leaves blocked.
        if agent_id:
            subagent_update("working", summarize_tool(tool_name, tool_input))
        else:
            emit_status("working", summarize_tool(tool_name, tool_input))
            record_liveness(payload, state="working")
        if tool_name in ("Bash", "mcp__afterglow__run", "mcp__afterglow__wait"):
            resp = payload.get("tool_response")
            if isinstance(resp, dict):
                output = "\n".join(str(resp.get(k) or "") for k in ("stdout", "stderr", "content"))
            else:
                output = resp if isinstance(resp, str) else ""
            command = str(tool_input.get("command") or "") if isinstance(tool_input, dict) else ""
            set_user_vars(extract_enrichments(command, output[:256 * 1024]))
    elif event == "Notification":
        # idle_prompt comes a while after Stop: the done state of Stop stays.
        ntype = str(payload.get("notification_type") or "")
        if ntype in ("permission_prompt", "elicitation_dialog"):
            if not agent_id:
                record_liveness(payload, state="blocked")
            emit_status(
                "blocked",
                payload.get("message") or payload.get("title") or "Needs input",
                kind="permission" if ntype == "permission_prompt" else "question",
            )
    elif event == "TaskCreated":
        claude_tasks(payload, False)
    elif event == "TaskCompleted":
        claude_tasks(payload, True)
    elif event == "Stop":
        if agent_id:
            emit_subagent(["stop", agent_id, "done", "Done"])
        else:
            emit_status("done", "Ready for review")
            record_liveness(payload, state="done")
    elif event == "SessionEnd":
        if agent_id:
            emit_subagent(["stop", agent_id, "idle"])
        else:
            emit_subagent(["clear"])
            clear_session_vars()
            emit_status("idle")
            record_liveness(payload, state="idle", ended=True)


# --- The status line of Claude Code and Antigravity -----------------------------


def _percent(value):
    """A percentage from 0 to 100 as an integer text, or "" for another value."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or not 0 <= value <= 100:
        return ""
    return str(int(round(value)))


def _usage_number(entry):
    """Extracts a finite used percentage (0..100) from a usage/quota entry dict, or None."""
    if not isinstance(entry, dict):
        return None
    for key in ("used_percentage", "used"):
        val = entry.get(key)
        if not isinstance(val, bool) and isinstance(val, (int, float)) and val == val and 0 <= val <= 100:
            return float(val)
    rem = entry.get("remaining_fraction")
    if not isinstance(rem, bool) and isinstance(rem, (int, float)) and rem == rem and 0.0 <= rem <= 1.0:
        return max(0.0, min(100.0, (1.0 - float(rem)) * 100.0))
    return None


def _reset_epoch(entry):
    """Parses resets_at / reset_time as Unix seconds text, or ""."""
    if not isinstance(entry, dict):
        return ""
    raw = entry.get("resets_at")
    if raw is None or raw == "":
        raw = entry.get("reset_time")
    if isinstance(raw, bool) or raw is None:
        return ""
    if isinstance(raw, (int, float)):
        if raw != raw or raw <= 0 or raw > 1e15:
            return ""
        return str(int(raw // 1000 if raw > 1e11 else raw))
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return ""
        try:
            iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            sec = int(dt.timestamp())
            return str(sec) if 0 < sec < 1e11 else ""
        except (ValueError, OverflowError, OSError):
            return ""
    return ""


def _record_quota_entry(entry, buckets, take_max=False, default_name=""):
    if not isinstance(entry, dict):
        return
    used = _usage_number(entry)
    if used is None:
        return
    name = ""
    for key in ("window", "name", "id"):
        val = entry.get(key)
        if isinstance(val, str) and val.strip():
            name = val.strip().lower()
            break
    if not name and isinstance(default_name, str):
        name = default_name.strip().lower()
    if "hour" in name or "5h" in name:
        slot = "5h"
    elif "day" in name or "week" in name or "7d" in name:
        slot = "7d"
    else:
        return
    reset = _reset_epoch(entry)
    prev = buckets.get(slot)
    if (
        not take_max
        or prev is None
        or used > prev[0]
        or (used == prev[0] and not prev[1] and bool(reset))
    ):
        buckets[slot] = (used, reset)


def statusline_vars(data):
    """The user variables of a status line or usage JSON (Claude Code, agy usage --json, nocti usage).

    agent_context is the used part of the context window in percent.
    agent_limits has one part for each usage window that the JSON gives:
    "5h:PERCENT:RESET" and "7d:PERCENT:RESET", with the reset time in seconds
    since the epoch. A field that the JSON does not give leaves its variable out.
    """
    if not isinstance(data, dict):
        return {}
    found = {}
    for ctx_key in ("context_window", "context"):
        window = data.get(ctx_key)
        used = _usage_number(window)
        if used is not None:
            found["agent_context"] = str(int(round(used)))
            break
    if "agent_context" not in found:
        direct_ctx = _percent(data.get("context_used_percentage"))
        if direct_ctx:
            found["agent_context"] = direct_ctx

    buckets = {}
    limits = data.get("rate_limits")
    sources = [limits] if isinstance(limits, dict) else []
    sources.append(data)
    for src in sources:
        for key, slot in (("five_hour", "5h"), ("seven_day", "7d")):
            if slot in buckets:
                continue
            entry = src.get(key) if isinstance(src, dict) else None
            used = _usage_number(entry)
            if used is not None:
                buckets[slot] = (used, _reset_epoch(entry))

    for list_key in ("quotas", "limits", "windows"):
        entries = data.get(list_key)
        if isinstance(entries, list):
            for entry in entries:
                _record_quota_entry(entry, buckets, take_max=False)
        elif isinstance(entries, dict):
            for key, entry in entries.items():
                _record_quota_entry(entry, buckets, take_max=False, default_name=key)

    groups = data.get("groups") if isinstance(data.get("groups"), list) else None
    if groups is None:
        cmd = data.get("command")
        cmd_data = cmd.get("data") if isinstance(cmd, dict) else None
        if isinstance(cmd_data, dict) and isinstance(cmd_data.get("groups"), list):
            groups = cmd_data.get("groups")
    if groups is not None:
        grouped = {}
        for group in groups:
            if not isinstance(group, dict):
                continue
            group_buckets = group.get("buckets")
            if isinstance(group_buckets, list):
                for bucket in group_buckets:
                    _record_quota_entry(bucket, grouped, take_max=True)
        for slot, val in grouped.items():
            buckets[slot] = val

    parts = []
    for slot in ("5h", "7d"):
        if slot in buckets:
            used, reset = buckets[slot]
            parts.append("{}:{}:{}".format(slot, int(round(used)), reset))
    if parts:
        found["agent_limits"] = ",".join(parts)
    return found


def statusline(argv):
    """Reads the status line JSON, sets the variables, and gives the same JSON to the next command."""
    raw = b""
    if sys.stdin is not None and not sys.stdin.isatty():
        try:
            raw = sys.stdin.buffer.read(MAX_PAYLOAD)
        except OSError:
            raw = b""
    try:
        data = json.loads(raw.decode("utf-8", "replace")) if raw.strip() else {}
    except ValueError:
        data = {}
    try:
        if isinstance(data, dict):
            set_user_vars(statusline_vars(data))
    except Exception:  # noqa: BLE001 - the status line of the user still shows
        pass
    command = argv[1:] if argv[:1] == ["--"] else argv
    if not command:
        return 0
    try:
        done = subprocess.run(command, input=raw, check=False, preexec_fn=_die_with_parent)
    except OSError as error:
        sys.stderr.write("aglow-agent-hook: cannot run {}: {}\n".format(command[0], error))
        return 127
    return done.returncode if done.returncode >= 0 else 1


# --- SessionStart --------------------------------------------------------------

CARD_MAIN = """{header}
Use Afterglow (the `afterglow` MCP tools, `afterglow ctl` or `aglow`) instead of one-shot shell commands when it helps:
- Interactive programs (gdb, lldb, REPLs, psql, ssh, TUIs): MCP `open_pane`, `send`, `wait` and `read`, or `afterglow ctl split`, `send-text`, `wait` and `get-text`.
- Dev servers, build watchers and emulators: start them in their own pane and `wait` until they are ready. The logs stay, and the user can attach with `afterglow mux attach NAME`.
- Errors in other panes: `afterglow ctl ls` and `afterglow ctl get-text --pane N --last-output`.
- Screenshots and previews: MCP `screenshot`, `afterglow ctl screenshot FILE`, or `aglow run agent-fleet render-preview PATH_OR_URL`.
- Status for the Agent Fleet sidebar: `aglow run agent-fleet report STATE "MESSAGE"` (working, blocked, done or error), `afterglow ctl set-user-var agent_progress=2/5 agent_pr=#N agent_port=PORT`, and `aglow run agent-fleet subagent start|update|stop`.
Load the `afterglow-terminal` skill for terminal work with several steps."""

CARD_SUBAGENT = """{header}
You are a subagent in an Afterglow workspace that you share with other agents:
- With the `afterglow` MCP tools, open a tab of your own (`open_pane` with `where="tab"`), and do not write into panes that you did not open. Close only your own panes, and never pass `end_session=true`.
- Do not run `aglow run agent-fleet notify-done` or `report done`: they change the state of the parent's pane. The hooks report your state."""


def session_start(mode, payload):
    is_agy = mode == "--agy" or (mode == "auto" and "hookEventName" in payload)
    is_subagent = bool(payload.get("agent_id"))
    if is_agy and not is_subagent:
        conv_id = str(payload.get("conversationId") or "").strip()
        env_root = agy_env_root()
        # The event itself says whether a subagent starts. The stored root does
        # not: it can be the root of the session before this one.
        event_root = str(payload.get("rootConversationId") or "").strip()
        is_subagent = (
            bool(payload.get("parentConversationId"))
            or bool(event_root and conv_id and conv_id != event_root)
            or bool(env_root and conv_id and conv_id != env_root)
        )
        if not is_subagent and conv_id:
            with PaneState() as state:
                # A new root conversation starts a new state. The same root keeps its roles.
                if state.data.get("root_id") != conv_id:
                    state.data = {"root_id": conv_id}
                    state.save()
    if not is_subagent:
        record_liveness(payload, state="idle", ended=False)

    parts = []
    if os.environ.get("AFTERGLOW_PANE_ID"):
        parts.append("pane=" + clean(os.environ["AFTERGLOW_PANE_ID"], 16))
    if os.environ.get("AFTERGLOW_SESSION"):
        parts.append("mux_session=" + clean(os.environ["AFTERGLOW_SESSION"], 64))
    if shutil.which("aglow"):
        parts.append("aglow=available")
    kind = "subagent" if is_subagent else "terminal"
    header = "Afterglow {} integration is active{}.".format(kind, " (" + ", ".join(parts) + ")" if parts else "")
    msg = (CARD_SUBAGENT if is_subagent else CARD_MAIN).format(header=header)
    if is_agy:
        print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}))
    else:
        print(msg)


def read_payload():
    if sys.stdin is None or sys.stdin.isatty():
        return {}
    try:
        raw = sys.stdin.buffer.read(MAX_PAYLOAD)
        parsed = json.loads(raw.decode("utf-8", "replace")) if raw.strip() else {}
    except (OSError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def main(argv):
    command = argv[1] if len(argv) > 1 else "hook"
    if command == "report":
        state = argv[2] if len(argv) > 2 else ""
        if state not in STATES:
            sys.stderr.write("usage: aglow-agent-hook.sh <working|blocked|done|error|idle> [MESSAGE...]\n")
            return 1
        set_user_vars(agent_name_var())
        emit_status(state, " ".join(argv[3:]))
        return 0
    if command == "session-start":
        mode = argv[2] if len(argv) > 2 else "auto"
        payload = read_payload()
        if not in_afterglow():
            if mode == "--agy" or (mode == "auto" and "hookEventName" in payload):
                print("{}")
            return 0
        session_start(mode, payload)
        return 0
    if command == "statusline":
        return statusline(argv[2:])
    payload = read_payload()
    if command == "agy" or "hookEventName" in payload:
        out = handle_agy(payload, wait="--wait" in argv[2:])
        print(json.dumps(out if out is not None else {}))
        return 0
    handle_claude(payload, wait="--wait" in argv[2:])
    return 0


def _flush_stdout():
    """Writes what the hook printed. When the agent has closed the pipe, nothing is
    left to write: the interpreter must not end with status 120 for it."""
    if sys.stdout is None:
        return
    try:
        sys.stdout.flush()
    except (OSError, ValueError):
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except (OSError, ValueError):
            pass


if __name__ == "__main__":
    try:
        status = main(sys.argv)
    except Exception:  # noqa: BLE001 - a hook must never fail the agent's action
        if len(sys.argv) > 1 and sys.argv[1] == "agy":
            print("{}")
        status = 0
    _flush_stdout()
    sys.exit(status)

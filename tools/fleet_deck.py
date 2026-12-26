# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Interactive Mission Control Fleet Deck TUI overlay for Agent Fleet.

Runs inside an Afterglow overlay (a popup or the whole pane, capture="file"
via $AFTERGLOW_RESULT). Displays the fleet dashboard and five full-width views:
  0. Fleet         - One card or table row for each agent, attention first, with a detail drawer
  1. Tasks         - Open queue, active & review table, selected task details
  2. Bots & Quotas - Bot cards, 5h/7d quota meters (omitting unknown), all active tasks
  3. Needs You     - Pending permission requests (full wrapped calls), questions, provider alerts
  4. Changes & PR  - Focused pane git changes, PR status/checks, and worktrees
  5. Slots & Ops   - Build slots, waiters, remote systems, PR waits, auto-spawn controls, mux sessions
"""

import argparse
import importlib.util
import json
import math
import os
import re
import select
import signal
import subprocess
import sys
import termios
import time
import tty
import unicodedata


def _load_liveness():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "liveness.py")
    if not os.path.isfile(path):
        return None
    spec = importlib.util.spec_from_file_location("_agent_fleet_liveness", path)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_LIVENESS = _load_liveness()

# Palette matching Afterglow dark theme roles.
C_RESET = "\x1b[0m"
C_BOLD = "\x1b[1m"
C_ITALIC = "\x1b[3m"

FG_TEXT = "\x1b[38;2;216;224;238m"
FG_STRONG = "\x1b[38;2;248;250;252m"
FG_MUTED = "\x1b[38;2;139;150;174m"
FG_SUBTLE = "\x1b[38;2;94;105;130m"
FG_ACCENT = "\x1b[38;2;56;189;248m"
FG_GREEN = "\x1b[38;2;52;211;153m"
FG_RED = "\x1b[38;2;251;113;133m"
FG_AMBER = "\x1b[38;2;251;191;36m"
FG_PURPLE = "\x1b[38;2;192;132;252m"
FG_DARK = "\x1b[38;2;17;20;29m"
FG_BORDER = "\x1b[38;2;45;55;78m"

BG_MAIN = "\x1b[48;2;16;19;28m"
BG_BAR = "\x1b[48;2;17;20;29m"
BG_SURFACE = "\x1b[48;2;27;33;49m"
BG_CURSOR = "\x1b[48;2;34;45;70m"
BG_ACCENT = "\x1b[48;2;56;189;248m"
BG_GREEN_SOFT = "\x1b[48;2;18;46;37m"
BG_AMBER = "\x1b[48;2;251;191;36m"
BG_RED = "\x1b[48;2;251;113;133m"
BG_PURPLE_SOFT = "\x1b[48;2;42;32;64m"
BG_ACCENT_SOFT = "\x1b[48;2;17;48;63m"
# The text on the solid badges of the states that need the user.
FG_ON_AMBER = "\x1b[38;2;26;20;5m"
FG_ON_RED = "\x1b[38;2;34;7;13m"

_HEX = re.compile(r"#([0-9a-fA-F]{6})")


def _ansi_color(value, layer):
    """The SGR sequence of a "#rrggbb" color for the foreground (38) or the background (48), or None."""
    m = _HEX.fullmatch(str(value or ""))
    if not m:
        return None
    raw = m.group(1)
    return "\x1b[%d;2;%d;%d;%dm" % (layer, int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16))


def apply_theme(theme):
    """Takes the colors from the roles and the states of the window theme (Window.theme).

    A role that the theme does not give keeps its default color.
    """
    theme = theme if isinstance(theme, dict) else {}
    roles = theme.get("roles") if isinstance(theme.get("roles"), dict) else {}
    states = theme.get("states") if isinstance(theme.get("states"), dict) else {}

    def state(name, field):
        entry = states.get(name)
        return entry.get(field) if isinstance(entry, dict) else None

    wanted = {
        "FG_TEXT": (roles.get("text"), 38),
        "FG_STRONG": (roles.get("text_strong"), 38),
        "FG_MUTED": (roles.get("text_muted"), 38),
        "FG_SUBTLE": (roles.get("text_subtle"), 38),
        "FG_ACCENT": (roles.get("accent"), 38),
        "FG_DARK": (roles.get("accent_ink"), 38),
        "FG_BORDER": (roles.get("border"), 38),
        "FG_PURPLE": (roles.get("violet"), 38),
        "FG_GREEN": (state("done", "text"), 38),
        "FG_RED": (state("error", "text"), 38),
        "FG_AMBER": (state("blocked", "text"), 38),
        "BG_MAIN": (roles.get("sidebar_bg"), 48),
        "BG_BAR": (roles.get("bar_bg"), 48),
        "BG_SURFACE": (roles.get("surface"), 48),
        "BG_CURSOR": (roles.get("focused_bg"), 48),
        "BG_ACCENT": (roles.get("accent"), 48),
        "BG_ACCENT_SOFT": (roles.get("accent_bg"), 48),
        "BG_PURPLE_SOFT": (roles.get("mux_bg"), 48),
        "BG_GREEN_SOFT": (state("done", "bg"), 48),
        "BG_AMBER": (state("blocked", "solid_bg"), 48),
        "BG_RED": (state("error", "solid_bg"), 48),
        "FG_ON_AMBER": (state("blocked", "solid_fg"), 38),
        "FG_ON_RED": (state("error", "solid_fg"), 38),
    }
    for name, (value, layer) in wanted.items():
        code = _ansi_color(value, layer)
        if code:
            globals()[name] = code


_ANSI_ESC = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])"
)
_CONTROLS = re.compile(
    "[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\u2028\u2029]+"
)

TABS = [
    ("fleet", "0", "Fleet"),
    ("tasks", "1", "Tasks"),
    ("bots", "2", "Bots & Quotas"),
    ("needs", "3", "Needs You"),
    ("changes", "4", "Changes & PR"),
    ("ops", "5", "Slots & Ops"),
]

TAB_SHORT_LABELS = {
    "fleet": "Fleet",
    "tasks": "Tasks",
    "bots": "Bots",
    "needs": "Needs",
    "changes": "PRs",
    "ops": "Slots",
}

# The Fleet tab. The states and their order are those of state.luau (ICON and PRIORITY).
STATE_ICON = {"blocked": "▲", "error": "✕", "working": "●", "done": "✓", "idle": "○", "queued": "◌"}
STATE_PRIORITY = {"blocked": 4, "error": 3, "working": 2, "done": 1, "idle": 0}
FLEET_VIEWS = ["grid", "table"]
FLEET_CHIPS = [
    ("all", "", "All"),
    ("needs", "▲ ", "Needs you"),
    ("working", "● ", "Working"),
    ("done", "✓ ", "Done"),
    ("idle", "○ ", "Idle"),
]
# The narrowest card of the grid, and the widths from which the grid shows whole cards and the drawer.
FLEET_HINTS = [
    "hjkl Move",
    "Enter Go to pane",
    "a Allow",
    "d Deny",
    "n Next ▲",
    "t Grid/Table",
    "c State",
    "/ Filter",
    "v Diff",
    "o PR",
    "s Spawn task",
    "q Close",
]
FLEET_CARD_COLS = 40
FLEET_WIDE_COLS = 76
FLEET_DRAWER_COLS = 150
FLEET_DRAWER_WIDTH = 52
# A tab closes after this many reads of the snapshot in a row that the fleet refused.
MAX_SNAPSHOT_MISSES = 5
# The seconds from an action of a tab to the read of the snapshot that shows its result.
ACT_REFRESH_DELAY = 0.3


def chip_of(state):
    """The chip that counts @p state: blocked and error both need the user."""
    return "needs" if state in ("blocked", "error") else state


def state_fg(state):
    return {"blocked": FG_AMBER, "error": FG_RED, "working": FG_ACCENT, "done": FG_GREEN}.get(state, FG_MUTED)


def safe_dict(val):
    return val if isinstance(val, dict) else {}


def safe_list(val):
    return val if isinstance(val, list) else []


def safe_int(val, default=0):
    if isinstance(val, bool) or val is None:
        return default
    try:
        f = float(val)
        if not math.isfinite(f):
            return default
        return int(round(f))
    except (TypeError, ValueError, OverflowError):
        return default


def safe_float(val):
    if isinstance(val, bool) or val is None:
        return None
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError, OverflowError):
        return None


def sanitize(text):
    raw = str(text if text is not None else "").replace("\t", "    ")
    raw = _ANSI_ESC.sub("", raw)
    return _CONTROLS.sub(" ", raw)


def _clean_str(val):
    if not isinstance(val, (str, int, float)) or isinstance(val, bool):
        return ""
    if isinstance(val, float) and not math.isfinite(val):
        return ""
    try:
        return sanitize(val).strip()
    except ValueError:
        return ""


def _bot_pacing(bot):
    """Returns (level, badge, reason, color) for non-normal bot pacing, or None."""
    pacing = safe_dict(bot.get("pacing"))
    level = _clean_str(pacing.get("level")).lower()
    if level not in ("slow", "pause"):
        return None
    max_sub = safe_int(pacing.get("max_subagents"), -1)
    reason = _clean_str(pacing.get("reason"))
    if level == "slow":
        badge = f"pacing: slow ({max_sub})" if max_sub >= 0 else "pacing: slow"
        color = FG_AMBER
    else:
        badge = f"pacing: pause ({max_sub})" if max_sub > 0 else "pacing: pause"
        color = FG_RED
    return level, badge, reason, color


def _parse_remote_slots(raw):
    if not isinstance(raw, dict) or not isinstance(raw.get("reachable"), bool):
        return None
    reachable = raw["reachable"]
    missing_tool = raw.get("missing_tool") is True
    error = _clean_str(raw.get("error"))
    slots = []
    for idx, sl in enumerate(safe_list(raw.get("slots"))[:64], start=1):
        if not isinstance(sl, dict):
            continue
        raw_slot_num = safe_int(sl.get("slot"), 0)
        slot_num = raw_slot_num if 1 <= raw_slot_num <= 1024 else idx
        raw_state = _clean_str(sl.get("state")).lower()
        if raw_state not in ("free", "held", "unknown"):
            raw_state = "held" if bool(sl.get("held")) else "free"
        raw_cmd = sl.get("command")
        if isinstance(raw_cmd, list):
            cmd = " ".join(p for p in (_clean_str(a) for a in raw_cmd[:12]) if p)
        else:
            cmd = _clean_str(raw_cmd)
        slots.append(
            {
                "slot": slot_num,
                "state": raw_state,
                "holder": _clean_str(sl.get("holder")),
                "command": cmd,
                "cwd": _clean_str(sl.get("cwd")),
                "since": max(0, safe_int(sl.get("since"), 0)),
            }
        )
    waiters = []
    for w in safe_list(raw.get("waiters"))[:32]:
        if not isinstance(w, dict):
            continue
        raw_cmd = w.get("command")
        if isinstance(raw_cmd, list):
            cmd = " ".join(p for p in (_clean_str(a) for a in raw_cmd[:12]) if p)
        else:
            cmd = _clean_str(raw_cmd)
        waiters.append(
            {
                "holder": _clean_str(w.get("holder")),
                "command": cmd,
                "since": max(0, safe_int(w.get("since"), 0)),
            }
        )
    held = max(0, min(10000, safe_int(raw.get("held"), sum(1 for s in slots if s["state"] != "free"))))
    waiting = max(0, min(10000, safe_int(raw.get("waiting"), len(waiters))))
    total = max(held, len(slots), max(0, min(10000, safe_int(raw.get("total"), len(slots)))))
    return {
        "reachable": reachable,
        "missing_tool": missing_tool,
        "error": error,
        "slots": slots,
        "waiters": waiters,
        "held": held,
        "total": total,
        "waiting": waiting,
    }


def _parse_system(raw):
    if not isinstance(raw, dict):
        return None
    host = _clean_str(raw.get("host"))
    name = _clean_str(raw.get("name")) or host or "unnamed"
    kind = _clean_str(raw.get("kind"))
    arch = _clean_str(raw.get("arch"))
    gpu = _clean_str(raw.get("gpu"))
    notes = _clean_str(raw.get("notes"))
    raw_status = _clean_str(raw.get("status")).lower()
    status = raw_status if raw_status else "unknown"
    raw_slots = raw.get("slots")
    slots_n = safe_int(raw_slots, -1)
    if slots_n > 0:
        slots_text = "1 slot" if slots_n == 1 else f"{slots_n} slots"
    elif slots_n == 0 and raw_slots is not None and not isinstance(raw_slots, bool):
        slots_text = "0 slots"
    else:
        slots_text = ""
    raw_tags = raw.get("tags")
    if isinstance(raw_tags, list):
        tags = [t for t in (_clean_str(x) for x in raw_tags[:64]) if t]
    elif isinstance(raw_tags, str):
        tags = [t.strip() for t in sanitize(raw_tags).split(",") if t.strip()][:64]
    else:
        tags = []
    return {
        "kind": "system",
        "title": name,
        "state": status,
        "detail": " · ".join(p for p in (kind, slots_text, arch, gpu, host) if p),
        "name": name,
        "sys_kind": kind,
        "host": host,
        "arch": arch,
        "gpu": gpu,
        "slots_text": slots_text,
        "tags": tags,
        "notes": notes,
        "raw": raw,
    }


def char_width(ch):
    code = ord(ch)
    if code < 32 or (0x7F <= code < 0xA0):
        return 0
    if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    eaw = unicodedata.east_asian_width(ch)
    return 2 if eaw in ("W", "F") else 1


def display_width(text):
    return sum(char_width(ch) for ch in text)


def truncate(text, max_cols, ellipsis="…"):
    text = sanitize(text)
    if max_cols <= 0:
        return ""
    if display_width(text) <= max_cols:
        return text
    if max_cols == 1:
        return ellipsis if display_width(ellipsis) <= 1 else " "
    ew = display_width(ellipsis)
    limit = max(0, max_cols - ew)
    out = []
    w = 0
    for ch in text:
        cw = char_width(ch)
        if w + cw > limit:
            break
        out.append(ch)
        w += cw
    return "".join(out) + ellipsis


def wrap_text(text, max_cols, max_lines=6):
    """Wraps text across lines by display width without dropping permission calls."""
    clean = sanitize(text)
    if max_cols <= 4 or not clean:
        return [truncate(clean, max(1, max_cols))] if clean else []
    out = []
    rest = clean
    while rest and len(out) < max_lines:
        if display_width(rest) <= max_cols:
            out.append(rest)
            rest = ""
            break
        if len(out) == max_lines - 1:
            out.append(truncate(rest, max_cols))
            break
        cut = 0
        last_space = -1
        w = 0
        for idx, ch in enumerate(rest):
            cw = char_width(ch)
            if w + cw > max_cols:
                break
            w += cw
            cut = idx + 1
            if ch == " ":
                last_space = idx
        if last_space > 0:
            out.append(rest[:last_space].rstrip())
            rest = rest[last_space + 1 :].lstrip()
        else:
            step = max(1, cut)
            out.append(rest[:step])
            rest = rest[step:]
    return out


def pad_right(text, cols):
    text = sanitize(text)
    if cols <= 0:
        return ""
    if display_width(text) > cols:
        text = truncate(text, cols)
    w = display_width(text)
    return text + (" " * max(0, cols - w))


def meter_bar(pct, cells=10):
    p = max(0, min(100, safe_int(pct, 0)))
    filled = int(round((p * cells) / 100.0))
    return ("█" * filled) + ("░" * (cells - filled))


def quota_color(pct, stop=95):
    p = safe_float(pct)
    if p is None:
        return FG_MUTED
    if p >= stop:
        return FG_RED
    if p >= 70:
        return FG_AMBER
    return FG_GREEN


def format_quota(label, window_val, stop=95, cells=8):
    """Formats a quota window. Supports both `nocti` int (-1 = unknown, 0..100) and dict objects."""
    if isinstance(window_val, dict):
        if window_val.get("unknown") or window_val.get("percent") is None:
            return None
        pct_f = safe_float(window_val.get("percent"))
        if pct_f is None or pct_f < 0:
            return None
        pct = max(0, min(100, int(round(pct_f))))
        reset = sanitize(window_val.get("resets_in") or window_val.get("reset") or "").strip()
        suffix = f" ({reset})" if reset else ""
        return (label, pct, meter_bar(pct, cells), suffix, quota_color(pct, stop))
    pct_f = safe_float(window_val)
    if pct_f is None or pct_f < 0:
        return None
    pct = max(0, min(100, int(round(pct_f))))
    return (label, pct, meter_bar(pct, cells), "", quota_color(pct, stop))


def parse_json_safe(raw, fallback=None):
    if not raw or not isinstance(raw, str):
        return fallback
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return fallback


def valid_argv(argv):
    return isinstance(argv, list) and bool(argv) and all(isinstance(a, str) and a for a in argv)


def run_panel_cmd(argv, timeout=5.0, payload=None):
    """Runs @p argv and returns the JSON object that it prints, or None. @p payload goes to its standard input as JSON."""
    if not valid_argv(argv):
        return None
    try:
        proc = subprocess.run(
            argv,
            input=json.dumps(payload) if payload is not None else None,
            stdin=subprocess.DEVNULL if payload is None else None,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout:
            data = parse_json_safe(proc.stdout)
            if isinstance(data, dict):
                return data
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def filter_match(query, *fields):
    if not query:
        return True
    q = query.lower().strip()
    if not q:
        return True
    hay = " ".join(sanitize(f).lower() for f in fields if f)
    return all(tok in hay for tok in q.split())


def task_title(t):
    return sanitize(t.get("request") or t.get("title") or "")


def task_status(t):
    return sanitize(t.get("state") or t.get("status") or "open")


class DeckState:
    def __init__(
        self,
        snapshot,
        panel_cmd=None,
        initial_tab="tasks",
        snapshot_cmd=None,
        view="grid",
        resume=None,
        act_cmd=None,
        token="",
    ):
        self.snapshot = safe_dict(snapshot)
        self.panel_cmd = panel_cmd if isinstance(panel_cmd, list) and panel_cmd else None
        self.snapshot_cmd = snapshot_cmd if isinstance(snapshot_cmd, list) and snapshot_cmd else None
        # A view in a tab acts with act_cmd and stays open. A view in an overlay ends with its action.
        self.act_cmd = act_cmd if valid_argv(act_cmd) else None
        # The token that the fleet gave this view. The commands of the view send it.
        self.token = token if isinstance(token, str) else ""
        self.acts = []
        self.snapshot_misses = 0
        # The Fleet tab: its view, its state chip, the item that the cursor is on, the columns
        # of the grid and the click targets of the last frame.
        self.view = view if view in FLEET_VIEWS else "grid"
        self.chip = "all"
        self.fleet_key = None
        self.fleet_cols = 1
        self.hits = []
        self.panel = safe_dict(self.snapshot.get("panel"))
        if not self.panel and self.panel_cmd:
            self.refresh_panel()
        tab_ids = [t[0] for t in TABS]
        self.tab = initial_tab if initial_tab in tab_ids else "tasks"
        self.cursor = {t[0]: 0 for t in TABS}
        self.scroll = {t[0]: 0 for t in TABS}
        self.filter_text = ""
        self.filtering = False
        self.status_msg = ""
        self.result_action = None
        self.restore(resume)

    def restore(self, resume):
        """Takes the tab, the view, the chip, the filter and the cursor of the frame before a reopen."""
        resume = safe_dict(resume)
        if resume.get("tab") in [t[0] for t in TABS]:
            self.tab = resume["tab"]
        if resume.get("view") in FLEET_VIEWS:
            self.view = resume["view"]
        if resume.get("chip") in [c[0] for c in FLEET_CHIPS]:
            self.chip = resume["chip"]
        if isinstance(resume.get("filter"), str):
            self.filter_text = sanitize(resume["filter"])[:64]
        key = resume.get("key")
        if isinstance(key, list) and len(key) == 2:
            self.fleet_key = (str(key[0]), str(key[1]))
            self._follow_fleet_key()

    def resume(self):
        return {
            "tab": self.tab,
            "view": self.view,
            "chip": self.chip,
            "filter": self.filter_text,
            "key": list(self.fleet_key) if self.fleet_key else None,
        }

    def refresh_snapshot(self):
        """Reads the live snapshot from snapshot_cmd. Returns whether the snapshot changed."""
        if not self.snapshot_cmd:
            return False
        fresh = run_panel_cmd(self.snapshot_cmd, timeout=3.0, payload={"token": self.token})
        if fresh is None:
            self.snapshot_misses += 1
            return False
        self.snapshot_misses = 0
        if fresh == self.snapshot:
            return False
        if fresh.get("theme") != self.snapshot.get("theme"):
            apply_theme(fresh.get("theme"))
        self.snapshot = fresh
        panel = safe_dict(fresh.get("panel"))
        if panel:
            self.panel = panel
        self._follow_fleet_key()
        return True

    def send_action(self, action):
        """Sends @p action to the fleet with act_cmd. The view does not wait for its end: an action can show a dialog."""
        try:
            proc = subprocess.Popen(
                self.act_cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            proc.stdin.write(json.dumps({"token": self.token, "action": action}))
            proc.stdin.close()
        except OSError as exc:
            self.status_msg = " The action did not start: %s" % sanitize(str(exc))
            return
        self.acts.append(proc)

    def reap_actions(self):
        """Takes the actions that ended. Returns whether one of them failed, with its problem in the status line."""
        failed = False
        for proc in list(self.acts):
            if proc.poll() is None:
                continue
            self.acts.remove(proc)
            problem = sanitize(proc.stderr.read()).strip()
            proc.stderr.close()
            if proc.returncode != 0:
                self.status_msg = " " + (problem or "The action failed.")
                failed = True
        return failed

    # ---- Fleet tab ---------------------------------------------------------

    def fleet_all(self, now=None, proc_root="/proc"):
        """Every live item of the Fleet tab: agent panes, detached sessions and open tasks, attention first.

        Agents classified as 'gone' (exited, crashed, zombie PID, or stale with no live PID)
        are automatically pruned, while 'works', 'waits', and 'quiet' agents remain intact.
        """
        items = []
        for a in safe_list(self.snapshot.get("agents")):
            if not isinstance(a, dict):
                continue
            if _LIVENESS is not None:
                lv = _LIVENESS.classify_agent_record(a, now=now, proc_root=proc_root)
                if lv == "gone":
                    continue
            elif a.get("ended") is True or str(a.get("liveness") or "").lower() == "gone" or str(a.get("state") or "").lower() == "gone":
                continue
            state = a.get("state") if a.get("state") in STATE_PRIORITY else "idle"
            # An agent with a request waits for the user, also before its pane reports blocked.
            if safe_dict(a.get("request")).get("kind") and state != "error":
                state = "blocked"
            items.append({"kind": "agent", "id": str(safe_int(a.get("pane_id"), 0)), "state": state, "raw": a})
        for sess in safe_list(self.snapshot.get("mux_sessions")):
            if not isinstance(sess, dict) or sess.get("attached") or not sess.get("name"):
                continue
            if "panes" in sess and safe_int(sess.get("panes"), -1) == 0:
                continue
            state = "idle"
            for name in ("blocked", "error", "working", "done"):
                if safe_int(sess.get(name), 0) > 0:
                    state = name
                    break
            items.append({"kind": "session", "id": sanitize(sess.get("name")), "state": state, "raw": sess})
        # A stable sort: the snapshot gives the agents of one state in the order of their panes.
        items.sort(key=lambda it: -STATE_PRIORITY[it["state"]])
        for t in safe_list(self.panel.get("tasks")):
            if isinstance(t, dict) and t.get("id") and task_status(t) == "open":
                items.append({"kind": "task", "id": sanitize(t.get("id")), "state": "queued", "raw": t})
        return items

    def fleet_counts(self):
        counts = {c[0]: 0 for c in FLEET_CHIPS}
        for it in self.fleet_all():
            if it["kind"] == "task":
                continue
            counts["all"] += 1
            counts[chip_of(it["state"])] += 1
        return counts

    def fleet_items(self):
        out = []
        for it in self.fleet_all():
            raw = it["raw"]
            if self.chip != "all" and (it["kind"] == "task" or chip_of(it["state"]) != self.chip):
                continue
            git = safe_dict(raw.get("git"))
            if filter_match(
                self.filter_text,
                it["id"],
                raw.get("name"),
                raw.get("step"),
                raw.get("text"),
                raw.get("host"),
                git.get("branch"),
                git.get("repo"),
                task_title(raw) if it["kind"] == "task" else "",
                raw.get("umbrella"),
            ):
                out.append(it)
        return out

    def _follow_fleet_key(self):
        """Puts the cursor of the Fleet tab on the item of fleet_key again, after the items changed."""
        if not self.fleet_key:
            return
        for idx, it in enumerate(self.fleet_items()):
            if (it["kind"], it["id"]) == self.fleet_key:
                self.cursor["fleet"] = idx
                return

    def _note_fleet_key(self):
        if self.tab != "fleet":
            return
        items = self.fleet_items()
        idx = self.cursor["fleet"]
        self.fleet_key = (items[idx]["kind"], items[idx]["id"]) if 0 <= idx < len(items) else None

    def _fleet_action(self, action, reopen=False):
        """Ends the frame with @p action. With reopen, the fleet shows the dashboard again after it."""
        self._note_fleet_key()
        if reopen and not self.act_cmd:
            action = dict(action, reopen=True, resume=self.resume())
        self.result_action = action
        return True

    def _fleet_key_press(self, key):
        """A key of the Fleet tab. Returns None for a key that the tab does not take."""
        items = self.fleet_items()
        sel = self.clamp_cursor()
        raw = sel["raw"] if sel else {}
        step = self.fleet_cols if self.view == "grid" else 1
        if key in ("j", "DOWN"):
            if self.cursor["fleet"] + step < len(items):
                self.move_cursor(step)
            return False
        if key in ("k", "UP"):
            if self.cursor["fleet"] - step >= 0:
                self.move_cursor(-step)
            return False
        if key in ("l", "RIGHT"):
            self.move_cursor(1)
            return False
        if key in ("h", "LEFT"):
            self.move_cursor(-1)
            return False
        if key == "t":
            self.view = FLEET_VIEWS[(FLEET_VIEWS.index(self.view) + 1) % len(FLEET_VIEWS)]
            return False
        if key == "c":
            ids = [c[0] for c in FLEET_CHIPS]
            self.chip = ids[(ids.index(self.chip) + 1) % len(ids)]
            self.cursor["fleet"] = 0
            return False
        if key == "n":
            # The next item that needs the user, after the cursor, then from the start.
            order = list(range(self.cursor["fleet"] + 1, len(items))) + list(range(0, self.cursor["fleet"] + 1))
            for idx in order:
                if chip_of(items[idx]["state"]) == "needs":
                    self.cursor["fleet"] = idx
                    break
            return False
        if key in ("a", "d"):
            req = safe_dict(raw.get("request"))
            if sel and sel["kind"] == "agent" and req.get("kind") == "permission" and req.get("handle") is not None:
                name = "allow_request" if key == "a" else "deny_request"
                return self._fleet_action({"action": name, "handle": safe_int(req["handle"])}, reopen=True)
            self.status_msg = " The selected agent has no permission request."
            return False
        if key in ("v", "o") and sel and sel["kind"] == "agent":
            name = "open_diff" if key == "v" else "open_pr"
            return self._fleet_action({"action": name, "pane_id": safe_int(raw.get("pane_id"), 0), "file": ""})
        if key == "s" and sel and sel["kind"] == "task":
            return self._fleet_action({"action": "spawn_task", "task_id": sel["id"]}, reopen=True)
        if key == "g":
            self.cursor["fleet"] = 0
            return False
        return None

    def handle_mouse(self, button, col, row):
        """A press of the pointer at @p col and @p row, from 0. Returns whether the frame ends."""
        if button in (64, 65):
            if self.tab == "fleet":
                return bool(self._fleet_key_press("k" if button == 64 else "j"))
            self.move_cursor(-1 if button == 64 else 1)
            return False
        if button != 0:
            return False
        for hit_row, first, last, target in self.hits:
            if hit_row != row or not first <= col < last:
                continue
            kind, value = target
            if kind == "tab":
                self.tab = value
                self.clamp_cursor()
            elif kind == "chip":
                self.chip = value
                self.cursor["fleet"] = 0
            elif kind == "item":
                if self.cursor["fleet"] == value:
                    return self.trigger_primary()
                self.cursor["fleet"] = value
            return False
        return False

    def refresh_panel(self):
        if self.panel_cmd:
            fresh = run_panel_cmd(self.panel_cmd)
            if fresh is not None:
                self.panel = fresh
                self.status_msg = "Refreshed fleet status"
                return True
            self.status_msg = "Refresh failed"
        return False

    def _task_by_id(self):
        out = {}
        for t in safe_list(self.panel.get("tasks")):
            if isinstance(t, dict) and t.get("id"):
                out[str(t["id"])] = t
        return out

    def tasks_list(self):
        out = []
        for t in safe_list(self.panel.get("tasks")):
            if not isinstance(t, dict):
                continue
            if filter_match(
                self.filter_text,
                t.get("id"),
                task_title(t),
                task_status(t),
                t.get("bot"),
                t.get("umbrella"),
                t.get("directory"),
                t.get("spawn_state"),
            ):
                out.append(t)
        order = {"open": 0, "working": 1, "claimed": 2, "review": 3, "done": 4, "failed": 5}
        out.sort(key=lambda t: (order.get(task_status(t), 9), str(t.get("id", ""))))
        return out

    def bots_list(self):
        by_id = self._task_by_id()
        out = []
        for b in safe_list(self.panel.get("bots")):
            if not isinstance(b, dict):
                continue
            task_parts = []
            for tk in safe_list(b.get("tasks")):
                if isinstance(tk, dict):
                    task_parts.append(f"{tk.get('id', '')} {tk.get('title') or tk.get('request') or ''}")
                elif isinstance(tk, str):
                    matched = by_id.get(tk)
                    task_parts.append(f"{tk} {task_title(matched) if matched else ''}")
            pacing = _bot_pacing(b)
            pacing_filter = f"{pacing[1]} {pacing[2]}" if pacing else ""
            if filter_match(
                self.filter_text,
                b.get("bot"),
                b.get("name"),
                b.get("account"),
                b.get("status"),
                b.get("roles"),
                " ".join(task_parts),
                pacing_filter,
            ):
                out.append(b)
        return out

    def needs_list(self):
        out = []
        for n in safe_list(self.snapshot.get("needs")):
            if not isinstance(n, dict):
                continue
            if filter_match(
                self.filter_text,
                n.get("title"),
                n.get("text"),
                n.get("detail"),
                n.get("tool"),
                n.get("pane_label"),
                n.get("kind"),
            ):
                out.append(n)
        return out

    def changes_list(self):
        git = safe_dict(self.snapshot.get("git"))
        out = []
        for f in safe_list(git.get("files")):
            if not isinstance(f, dict):
                continue
            if filter_match(self.filter_text, f.get("path"), f.get("status")):
                out.append(f)
        return out

    def _pr_waits(self):
        tabs = safe_dict(self.panel.get("tabs"))
        pr_tab = safe_dict(tabs.get("pr_waits"))
        if pr_tab:
            if pr_tab.get("count") == "?":
                return []
            if isinstance(pr_tab.get("rows"), list):
                return pr_tab["rows"]
        return safe_list(self.panel.get("waits"))

    def ops_items(self):
        items = []
        raw_slots = self.panel.get("slots")
        if isinstance(raw_slots, dict):
            slot_list = safe_list(raw_slots.get("slots"))
            raw_slots_waiting = raw_slots.get("waiting")
            raw_waiting = raw_slots_waiting
            if not isinstance(raw_waiting, list):
                raw_waiting = raw_slots.get("waiters")
            if not isinstance(raw_waiting, list):
                raw_waiting = self.panel.get("waiters")
            waiting_list = [w for w in safe_list(raw_waiting) if isinstance(w, dict)]
            waiting_count = (
                len(waiting_list)
                if waiting_list
                else safe_int(self.panel.get("waiting"), safe_int(raw_slots_waiting, 0))
            )
        else:
            slot_list = safe_list(raw_slots)
            raw_waiters = self.panel.get("waiters")
            raw_waiting = self.panel.get("waiting")
            if isinstance(raw_waiters, list):
                waiting_list = [w for w in raw_waiters if isinstance(w, dict)]
            elif isinstance(raw_waiting, list):
                waiting_list = [w for w in raw_waiting if isinstance(w, dict)]
            else:
                waiting_list = []
            waiting_count = len(waiting_list) if waiting_list else safe_int(raw_waiting, 0)

        for idx, sl in enumerate(slot_list, start=1):
            if not isinstance(sl, dict):
                continue
            raw_state = _clean_str(sl.get("state")).lower()
            if raw_state in ("held", "free", "unknown"):
                slot_state = raw_state
            else:
                slot_state = "held" if bool(sl.get("held")) else "free"
            slot_num = safe_int(sl.get("slot"), idx)
            holder = _clean_str(sl.get("holder")) or ("free" if slot_state == "free" else slot_state)
            bot = _clean_str(sl.get("bot"))
            pid = safe_int(sl.get("pid"), 0)
            detail = f"holder: {holder}"
            if bot and bot.lower() not in holder.lower():
                detail += f" ({bot})"
            if pid > 0:
                detail += f" (pid {pid})"
            entry = {
                "kind": "slot",
                "title": f"Build Slot {slot_num}",
                "state": slot_state,
                "detail": detail,
                "raw": sl,
            }
            if filter_match(self.filter_text, entry["title"], entry["detail"], slot_state, bot):
                items.append(entry)

        for w in waiting_list:
            holder = _clean_str(w.get("holder")) or "unknown"
            bot = _clean_str(w.get("bot"))
            pid = safe_int(w.get("pid"), 0)
            detail_parts = []
            if bot and bot.lower() not in holder.lower():
                detail_parts.append(f"bot: {bot}")
            if pid > 0:
                detail_parts.append(f"pid {pid}")
            detail = " · ".join(detail_parts) if detail_parts else "queued for build slot"
            entry = {
                "kind": "slot_wait",
                "title": f"Waiting: {holder}",
                "state": "waiting",
                "detail": detail,
                "raw": w,
            }
            if filter_match(self.filter_text, entry["title"], entry["detail"], bot):
                items.append(entry)
        if not waiting_list and waiting_count > 0:
            entry = {
                "kind": "slot_wait",
                "title": "Build slot queue",
                "state": "waiting",
                "detail": f"{waiting_count} waiting",
                "raw": {},
            }
            if filter_match(self.filter_text, entry["title"], entry["detail"]):
                items.append(entry)

        remote_slots_map = dict(safe_dict(self.panel.get("remote_slots")))
        remote_slots_map.update(safe_dict(self.snapshot.get("remote_slots")))

        for raw_sys in safe_list(self.panel.get("systems")):
            entry = _parse_system(raw_sys)
            if entry is None:
                continue
            live = _parse_remote_slots(remote_slots_map.get(entry["name"]))
            entry["remote_slots"] = live
            live_fields = []
            if live is not None:
                if not live["reachable"]:
                    live_fields.extend(["unreachable", live["error"]])
                elif live["missing_tool"]:
                    live_fields.append("no run-slot")
                else:
                    for sl in live["slots"]:
                        live_fields.extend([sl["holder"], sl["command"], sl["state"]])
                    for w in live["waiters"]:
                        live_fields.extend([w["holder"], w["command"]])
            if filter_match(
                self.filter_text,
                entry["name"],
                entry["sys_kind"],
                entry["host"],
                entry["arch"],
                entry["gpu"],
                " ".join(f"#{t}" for t in entry["tags"]),
                entry["state"],
                entry["notes"],
                *live_fields,
            ):
                items.append(entry)

        def _cell_text(cell):
            if isinstance(cell, str):
                return sanitize(cell)
            if isinstance(cell, dict):
                return sanitize(cell.get("text") or "")
            if isinstance(cell, list):
                parts = []
                for span in cell:
                    if isinstance(span, dict):
                        txt = sanitize(span.get("text") or "")
                        if txt:
                            parts.append(txt)
                    elif isinstance(span, str):
                        txt = sanitize(span)
                        if txt:
                            parts.append(txt)
                return "".join(parts)
            return ""

        for pw in self._pr_waits():
            if not isinstance(pw, dict):
                continue
            cells = [t for t in (_cell_text(c) for c in safe_list(pw.get("cells"))) if t]
            if cells:
                title = cells[0]
                detail = " · ".join(cells[1:]) if len(cells) > 1 else sanitize(pw.get("url") or pw.get("subtitle") or "")
            else:
                title = sanitize(pw.get("text") or pw.get("title") or pw.get("repo") or pw.get("pr") or "PR wait")
                detail = sanitize(
                    pw.get("subtitle")
                    or pw.get("summary")
                    or pw.get("url")
                    or " · ".join(str(x) for x in safe_list(pw.get("lines")))
                )
            entry = {
                "kind": "pr_wait",
                "title": title,
                "state": sanitize(pw.get("state") or "running"),
                "detail": detail,
                "raw": pw,
            }
            if filter_match(self.filter_text, entry["title"], entry["detail"]):
                items.append(entry)

        for sess in safe_list(self.snapshot.get("mux_sessions")):
            if not isinstance(sess, dict):
                continue
            entry = {
                "kind": "mux",
                "title": f"mux:{sanitize(sess.get('name'))}",
                "state": "attached" if sess.get("attached") else "detached",
                "detail": f"{safe_int(sess.get('panes'))} panes · {safe_int(sess.get('working'))} working · {safe_int(sess.get('blocked'))} blocked",
                "raw": sess,
            }
            if filter_match(self.filter_text, entry["title"], entry["detail"]):
                items.append(entry)
        return items

    def active_items(self):
        if self.tab == "fleet":
            return self.fleet_items()
        if self.tab == "tasks":
            return self.tasks_list()
        if self.tab == "bots":
            return self.bots_list()
        if self.tab == "needs":
            return self.needs_list()
        if self.tab == "changes":
            return self.changes_list()
        return self.ops_items()

    def clamp_cursor(self):
        items = self.active_items()
        if not items:
            self.cursor[self.tab] = 0
            return None
        idx = max(0, min(len(items) - 1, self.cursor[self.tab]))
        self.cursor[self.tab] = idx
        return items[idx]

    def move_cursor(self, delta):
        items = self.active_items()
        if not items:
            self.cursor[self.tab] = 0
            return
        self.cursor[self.tab] = max(0, min(len(items) - 1, self.cursor[self.tab] + delta))

    def tab_counts(self):
        counts = safe_dict(self.panel.get("counts"))
        tasks_n = len(safe_list(self.panel.get("tasks")))
        bots_n = safe_int(counts.get("bots_total"), len(safe_list(self.panel.get("bots"))))
        needs_n = len(safe_list(self.snapshot.get("needs")))
        git = safe_dict(self.snapshot.get("git"))
        changes_n = len(safe_list(git.get("files")))
        ops_n = len(self._pr_waits())
        return {
            "fleet": self.fleet_counts()["all"],
            "tasks": tasks_n,
            "bots": bots_n,
            "needs": needs_n,
            "changes": changes_n,
            "ops": ops_n,
        }

    def trigger_primary(self):
        sel = self.clamp_cursor()
        if not sel:
            return False
        if self.tab == "fleet":
            raw = sel["raw"]
            if sel["kind"] == "agent" and safe_int(raw.get("pane_id"), 0) > 0:
                return self._fleet_action({"action": "focus_pane", "pane_id": safe_int(raw.get("pane_id"))})
            if sel["kind"] == "session":
                return self._fleet_action({"action": "attach_mux", "session": sel["id"]})
            if sel["kind"] == "task":
                return self._fleet_action({"action": "spawn_task", "task_id": sel["id"]}, reopen=True)
            return False
        if self.tab == "tasks":
            pane_id = safe_int(sel.get("worker_pane"), 0)
            if pane_id > 0:
                self.result_action = {"action": "focus_pane", "pane_id": pane_id}
                return True
            if sel.get("bot"):
                self.result_action = {"action": "focus_var", "name": "agent_x_account", "value": str(sel["bot"])}
                return True
            if task_status(sel) == "open":
                self.result_action = {"action": "spawn_task", "task_id": str(sel.get("id", ""))}
                return True
            return False
        if self.tab == "bots":
            acc = sel.get("account") or sel.get("bot") or sel.get("name")
            if acc:
                self.result_action = {"action": "focus_var", "name": "agent_x_account", "value": str(acc)}
                return True
            return False
        if self.tab == "needs":
            pane_id = safe_int(sel.get("pane_id"), 0)
            if pane_id > 0:
                self.result_action = {"action": "focus_pane", "pane_id": pane_id}
                return True
            pv = safe_dict(sel.get("pane_var"))
            if pv.get("name") and pv.get("value"):
                self.result_action = {
                    "action": "focus_var",
                    "name": str(pv["name"]),
                    "value": str(pv["value"]),
                }
                return True
            return False
        if self.tab == "changes":
            self.result_action = {"action": "open_diff", "file": str(sel.get("path", ""))}
            return True
        if self.tab == "ops":
            if sel.get("kind") == "mux":
                name = safe_dict(sel.get("raw")).get("name")
                if name:
                    self.result_action = {"action": "attach_mux", "session": str(name)}
                    return True
        return False

    def handle_key(self, key):
        if self.filtering:
            if key in ("\r", "\n", "\x1b"):
                self.filtering = False
                if key == "\x1b":
                    self.filter_text = ""
                self.clamp_cursor()
                return False
            if key in ("\x7f", "\b"):
                self.filter_text = self.filter_text[:-1]
                self.clamp_cursor()
                return False
            if len(key) == 1 and key.isprintable():
                self.filter_text += key
                self.clamp_cursor()
            return False

        self.status_msg = ""
        if key.startswith("MOUSE:"):
            _, button, col, row = key.split(":")
            ended = self.handle_mouse(int(button), int(col), int(row))
            # The next live snapshot keeps the cursor on the item that the pointer chose.
            self._note_fleet_key()
            return ended
        if key == "\x1b" and self.act_cmd:
            # A tab stays: Escape takes the filter and the chip off, and only `q` closes the tab.
            self.filter_text = ""
            self.chip = "all"
            self.clamp_cursor()
            return False
        if key in ("q", "\x1b"):
            return True
        if key == "/":
            self.filtering = True
            return False
        if key in [t[1] for t in TABS]:
            self.tab = next(t[0] for t in TABS if t[1] == key)
            self.clamp_cursor()
            return False
        if self.tab == "fleet":
            handled = self._fleet_key_press(key)
            if handled is not None:
                self._note_fleet_key()
                return handled
        if key == "\t":
            idx = [t[0] for t in TABS].index(self.tab)
            self.tab = TABS[(idx + 1) % len(TABS)][0]
            self.clamp_cursor()
            return False
        if key == "SHIFT_TAB":
            idx = [t[0] for t in TABS].index(self.tab)
            self.tab = TABS[(idx - 1) % len(TABS)][0]
            self.clamp_cursor()
            return False
        if key in ("j", "DOWN"):
            self.move_cursor(1)
            return False
        if key in ("k", "UP"):
            self.move_cursor(-1)
            return False
        if key == "g":
            if self.tab == "tasks":
                sel = self.clamp_cursor()
                if sel and sel.get("id"):
                    self.result_action = {"action": "give_task", "task_id": str(sel["id"])}
                    return True
            else:
                self.cursor[self.tab] = 0
            return False
        if key == "G":
            items = self.active_items()
            if items:
                self.cursor[self.tab] = len(items) - 1
            return False
        if key in ("\r", "\n", "f"):
            return self.trigger_primary()
        if key == "r":
            self.refresh_panel()
            if self.refresh_snapshot():
                self.status_msg = "Refreshed fleet status"
            return False
        if self.tab == "tasks":
            sel = self.clamp_cursor()
            if key == "s":
                if sel and sel.get("id"):
                    self.result_action = {"action": "spawn_task", "task_id": str(sel["id"])}
                    return True
                self.result_action = {"action": "dispatch"}
                return True
            if key == "n":
                self.result_action = {"action": "new_task"}
                return True
            if key == "x" and sel and sel.get("id"):
                self.result_action = {"action": "cancel_task", "task_id": str(sel["id"])}
                return True
        elif self.tab == "needs":
            sel = self.clamp_cursor()
            if key == "a" and sel:
                if sel.get("kind") == "permission" and sel.get("handle") is not None:
                    self.result_action = {"action": "allow_request", "handle": safe_int(sel["handle"])}
                    return True
                if sel.get("kind") == "external" and sel.get("has_action"):
                    self.result_action = {
                        "action": "exec_need",
                        "generation": safe_int(sel.get("generation")),
                        "row": safe_int(sel.get("row_index")),
                        "action_index": 1,
                    }
                    return True
            if key == "d" and sel and sel.get("kind") == "permission" and sel.get("handle") is not None:
                self.result_action = {"action": "deny_request", "handle": safe_int(sel["handle"])}
                return True
        elif self.tab == "changes":
            if key == "v":
                sel = self.clamp_cursor()
                self.result_action = {
                    "action": "open_diff",
                    "file": str(sel.get("path", "")) if sel else "",
                }
                return True
            if key == "o":
                self.result_action = {"action": "open_pr"}
                return True
        elif self.tab == "ops":
            if key == "t":
                self.result_action = {"action": "toggle_auto_spawn"}
                return True
            if key == "p":
                self.result_action = {"action": "dispatch"}
                return True
        return False


def _tab_bar_fit(pills, badge, cols):
    """Returns leading spaces (1 or 0) if all @p pills and @p badge fit in @p cols, else None."""
    n = len(pills)
    pills_w = sum(display_width(txt) for _, txt in pills) + max(0, n - 1)
    badge_w = display_width(badge)
    gap = 1 if (badge_w and n) else 0
    if 1 + pills_w + gap + badge_w <= cols:
        return 1
    if pills_w + gap + badge_w <= cols:
        return 0
    return None


def _layout_tabs(tabs, counts, active_tab, cols, auto_on):
    """Picks the widest tab-bar tier where all tabs fit in @p cols.

    Returns (pills, badge, lead) where pills is [(tid, text), ...], badge is "" when omitted,
    and lead is 1 or 0 leading spaces.
    """
    full_badge = " Auto-spawn: ON " if auto_on else " Auto-spawn: OFF "
    short_badge = " Auto:ON " if auto_on else " Auto:OFF "

    def count_suffix(tid):
        n = safe_int(counts.get(tid, 0), 0)
        return f" ({n})" if n > 0 else ""

    def short_of(tid, label):
        return TAB_SHORT_LABELS.get(tid, label)

    full_pills = [(tid, f" {num} {label}{count_suffix(tid)} ") for tid, num, label in tabs]
    compact_pills = [(tid, f" {num} {short_of(tid, label)}{count_suffix(tid)} ") for tid, num, label in tabs]
    tight_pills = [(tid, f" {num} {short_of(tid, label)} ") for tid, num, label in tabs]
    active_short_pills = [
        (tid, f" {num} {short_of(tid, label)} " if tid == active_tab else f" {num} ")
        for tid, num, label in tabs
    ]
    num_pills = [(tid, f" {num} ") for tid, num, _ in tabs]

    tiers = (
        (full_pills, full_badge),
        (compact_pills, full_badge),
        (compact_pills, short_badge),
        (compact_pills, ""),
        (tight_pills, full_badge),
        (tight_pills, short_badge),
        (tight_pills, ""),
        (active_short_pills, ""),
        (num_pills, ""),
    )
    for pills, badge in tiers:
        lead = _tab_bar_fit(pills, badge, cols)
        if lead is not None:
            return pills, badge, lead
    return [(tid, f"{num}") for tid, num, _ in tabs], "", 0


def render_lines(state, cols, rows, ansi=True):
    """Renders the full Fleet Deck frame as a list of exactly `rows` lines."""
    cols = max(40, safe_int(cols, 100))
    rows = max(12, safe_int(rows, 28))

    def sty(code, text):
        return f"{code}{text}{C_RESET}" if ansi else text

    def bg_line(content, bg=BG_MAIN):
        if not ansi:
            return pad_right(content, cols)
        return f"{bg}{content}{C_RESET}"

    counts = state.tab_counts()
    lines = []
    state.hits = []

    # Row 1: Tab bar
    settings = safe_dict(state.panel.get("settings"))
    auto_on = (
        settings["auto-spawn"] != "off"
        if isinstance(settings.get("auto-spawn"), str)
        else bool(state.snapshot.get("auto_spawn", True))
    )
    pills, auto_badge, lead = _layout_tabs(TABS, counts, state.tab, cols, auto_on)
    badge_w = display_width(auto_badge)

    tab_parts = []
    used = 0
    if lead:
        tab_parts.append(sty(BG_BAR, " " * lead))
        used += lead
    for idx, (tid, pill_txt) in enumerate(pills):
        pw = display_width(pill_txt)
        sep = 1 if idx < len(pills) - 1 else 0
        if used + pw + sep + badge_w > cols:
            break
        state.hits.append((0, used, used + pw, ("tab", tid)))
        if tid == state.tab:
            tab_parts.append(sty(BG_ACCENT + FG_DARK + C_BOLD, pill_txt))
        else:
            tab_parts.append(sty(BG_SURFACE + FG_MUTED, pill_txt))
        used += pw
        if sep:
            tab_parts.append(sty(BG_BAR, " "))
            used += 1
    rem = max(0, cols - used - badge_w)
    if rem:
        tab_parts.append(sty(BG_BAR, " " * rem))
    if auto_badge:
        if auto_on:
            tab_parts.append(sty(BG_GREEN_SOFT + FG_GREEN + C_BOLD, auto_badge))
        else:
            tab_parts.append(sty(BG_SURFACE + FG_MUTED, auto_badge))
    lines.append(bg_line("".join(tab_parts), BG_BAR))

    # Row 2: Rule / Filter bar
    if state.filtering or state.filter_text:
        flt = f" / {state.filter_text}" + ("▏" if state.filtering else "")
        lines.append(bg_line(sty(BG_SURFACE + FG_ACCENT, pad_right(flt, cols)), BG_SURFACE))
    else:
        lines.append(bg_line(sty(FG_BORDER, "─" * cols), BG_MAIN))

    body_budget = max(4, rows - 4)
    if state.tab == "fleet":
        body = _render_fleet(state, cols, body_budget, sty)
    elif state.tab == "tasks":
        body = _render_tasks(state, cols, body_budget, sty)
    elif state.tab == "bots":
        body = _render_bots(state, cols, body_budget, sty)
    elif state.tab == "needs":
        body = _render_needs(state, cols, body_budget, sty)
    elif state.tab == "changes":
        body = _render_changes(state, cols, body_budget, sty)
    else:
        body = _render_ops(state, cols, body_budget, sty)

    while len(body) < body_budget:
        body.append(sty(BG_MAIN, " " * cols))
    lines.extend(body[:body_budget])

    # Bottom rule
    lines.append(bg_line(sty(FG_BORDER, "─" * cols), BG_MAIN))

    # Footer help bar. The Fleet tab shows the hints that fit, the first ones first, and always the last one.
    fleet_hints = FLEET_HINTS[:-1]
    while fleet_hints and display_width(" " + " · ".join(fleet_hints + FLEET_HINTS[-1:])) > cols:
        fleet_hints = fleet_hints[:-1]
    hints_by_tab = {
        "fleet": " " + " · ".join(fleet_hints + FLEET_HINTS[-1:]),
        "tasks": " j/k Move · Enter Focus · s Spawn · n New · g Give · x Cancel · / Filter · r Refresh · q Close",
        "bots": " j/k Move · Enter Focus Bot Pane · / Filter · r Refresh · 1-5 Tabs · q Close",
        "needs": " j/k Move · a Allow · d Deny · Enter Focus Pane · / Filter · q Close",
        "changes": " j/k Move · v/Enter Open Diff · o Open PR · / Filter · q Close",
        "ops": " j/k Move · t Toggle Auto-spawn · p Dispatch Now · Enter Attach Mux · r Refresh · q Close",
    }
    foot = state.status_msg if state.status_msg else hints_by_tab.get(state.tab, "")
    lines.append(bg_line(sty(BG_BAR + FG_MUTED, pad_right(foot, cols)), BG_BAR))
    return lines


def _render_tasks(state, cols, budget, sty):
    tasks = state.tasks_list()
    sel = state.clamp_cursor()
    cur = state.cursor["tasks"]
    detail_h = min(7, max(4, budget // 3)) if sel else 0
    list_h = max(2, budget - detail_h - (1 if detail_h else 0))

    rows_out = []
    if not tasks:
        rows_out.append(sty(FG_MUTED + C_ITALIC, pad_right("  No tasks match the current filter.", cols)))
    else:
        id_w = 7
        st_w = 10
        umb_w = 15 if cols >= 72 else 0
        bot_w = 10 if cols >= 56 else 0
        prefix_w = 2 + id_w + st_w + umb_w + bot_w
        title_w = max(8, cols - prefix_w)

        hdr = "  " + pad_right("ID", id_w) + pad_right("STATUS", st_w)
        if umb_w:
            hdr += pad_right("UMBRELLA", umb_w)
        if bot_w:
            hdr += pad_right("BOT", bot_w)
        hdr += "TASK"
        rows_out.append(sty(BG_SURFACE + FG_MUTED + C_BOLD, pad_right(hdr, cols)))

        avail = max(1, list_h - 1)
        start = max(0, min(cur - avail + 1, len(tasks) - avail))
        if cur < state.scroll["tasks"]:
            start = cur
        state.scroll["tasks"] = start

        for i in range(start, min(len(tasks), start + avail)):
            t = tasks[i]
            is_sel = i == cur
            tid = sanitize(t.get("id") or "")
            status = sanitize(t.get("state_words") or task_status(t))
            umbrella = sanitize(t.get("umbrella") or "-")
            bot = sanitize(t.get("bot") or "-")
            title = truncate(task_title(t), title_w)
            raw_st = task_status(t)
            st_color = (
                FG_AMBER if raw_st == "open"
                else (FG_ACCENT if raw_st in ("working", "claimed") else (FG_PURPLE if raw_st == "review" else (FG_RED if raw_st == "failed" else FG_GREEN)))
            )
            bg = BG_CURSOR if is_sel else BG_MAIN
            mark = "▎ " if is_sel else "  "
            line = (
                sty(bg + (FG_ACCENT if is_sel else FG_SUBTLE), mark)
                + sty(bg + FG_STRONG + C_BOLD, pad_right(tid, id_w))
                + sty(bg + st_color, pad_right(status, st_w))
            )
            if umb_w:
                line += sty(bg + FG_PURPLE, pad_right(truncate(umbrella, umb_w - 1), umb_w))
            if bot_w:
                line += sty(bg + FG_TEXT, pad_right(truncate(bot, bot_w - 1), bot_w))
            line += sty(bg + (FG_STRONG if is_sel else FG_TEXT), pad_right(title, title_w))
            rows_out.append(line)

    while len(rows_out) < list_h:
        rows_out.append(sty(BG_MAIN, " " * cols))

    if sel and detail_h > 0:
        rows_out.append(sty(FG_BORDER, "─" * cols))
        tid = sanitize(sel.get("id") or "")
        rows_out.append(sty(BG_SURFACE + FG_STRONG + C_BOLD, pad_right(f"  {tid} — {task_title(sel)}", cols)))
        directory = sanitize(sel.get("directory") or "(no directory)")
        umbrella = sanitize(sel.get("umbrella") or "default")
        spawn_state = sanitize(sel.get("spawn_state") or "idle")
        pane_id = safe_int(sel.get("worker_pane"), 0)
        pane_txt = f"pane #{pane_id}" if pane_id > 0 else "no worker pane"
        rows_out.append(sty(BG_MAIN + FG_MUTED, pad_right(f"  Dir: {directory}   Umbrella: {umbrella}", cols)))
        rows_out.append(sty(BG_MAIN + FG_ACCENT, pad_right(f"  Worker: {pane_txt}   Spawn: {spawn_state}", cols)))
        extra = sanitize(sel.get("progress") or sel.get("reason") or sel.get("question") or sel.get("goal") or "")
        if extra and detail_h >= 5:
            rows_out.append(sty(BG_MAIN + FG_TEXT, pad_right(f"  Note: {extra}", cols)))
    return rows_out


def _render_bots(state, cols, budget, sty):
    bots = state.bots_list()
    by_id = state._task_by_id()
    state.clamp_cursor()
    cur = state.cursor["bots"]
    stop = safe_int(state.panel.get("usage_stop"), 95)
    rows_out = []
    if not bots:
        rows_out.append(sty(FG_MUTED + C_ITALIC, pad_right("  No bots reported by panel command.", cols)))
        return rows_out

    for idx, b in enumerate(bots):
        if len(rows_out) >= budget:
            break
        is_sel = idx == cur
        bg = BG_CURSOR if is_sel else BG_MAIN
        cooling = bool(b.get("cooling_down"))
        if _LIVENESS is not None:
            bot_rec = dict(b)
            if "state" not in bot_rec and "status" in bot_rec:
                bot_rec["state"] = bot_rec.get("status")
            gone_bot = _LIVENESS.classify_agent_record(bot_rec) == "gone"
        else:
            gone_bot = str(b.get("liveness") or "").strip().lower() == "gone" or b.get("ended") is True
        active_sess = (not gone_bot) and (bool(b.get("session")) or str(b.get("status", "")) in ("working", "running", "busy"))
        icon = "✕" if (cooling or b.get("status") == "error") else ("●" if active_sess else "○")
        st_col = FG_RED if icon == "✕" else (FG_ACCENT if icon == "●" else FG_MUTED)
        name = sanitize(b.get("name") or b.get("bot") or b.get("account") or "bot")
        roles = sanitize(b.get("roles") or "")
        head = f"{'▎ ' if is_sel else '  '}{icon} {name}"
        if roles:
            head += f"  [{roles}]"
        pacing = _bot_pacing(b)
        if pacing:
            _, badge, reason, p_col = pacing
            badge_w = display_width(badge)
            if display_width(head) + 2 + badge_w > cols:
                head = truncate(head, max(12, cols - badge_w - 2))
            head_parts = [(st_col + C_BOLD, head), (p_col + C_BOLD, f"  {badge}")]
            if reason:
                rem = cols - display_width(head) - 2 - badge_w - 3
                if rem >= 8:
                    head_parts.append((FG_MUTED, f" · {reason}"))
            rows_out.append(_row(sty, bg, head_parts, [], cols))
        else:
            rows_out.append(sty(bg + st_col + C_BOLD, pad_right(head, cols)))

        # Quota line (omit unknown / -1 windows cleanly)
        q_items = []
        for label, key in (("5h", "five_hour"), ("7d", "seven_day")):
            q = format_quota(label, b.get(key), stop=stop, cells=8)
            if q:
                q_items.append(q)
        if q_items and len(rows_out) < budget:
            plain_parts = [f"{lbl} {bar} {pct}%{suffix}" for lbl, pct, bar, suffix, _ in q_items]
            plain_full = "    " + "   ".join(plain_parts)
            if display_width(plain_full) <= cols:
                styled_parts = [
                    sty(bg + FG_MUTED, f"{lbl} ") + sty(bg + col, f"{bar} {pct}%{suffix}")
                    for lbl, pct, bar, suffix, col in q_items
                ]
                pad = " " * max(0, cols - display_width(plain_full))
                rows_out.append(sty(bg, "    ") + sty(bg + FG_SUBTLE, "   ").join(styled_parts) + sty(bg, pad))
            else:
                rows_out.append(sty(bg + FG_TEXT, pad_right(plain_full, cols)))

        # Active tasks (supports both string IDs from `nocti fleet panel` and dict objects)
        for tk in safe_list(b.get("tasks")):
            if len(rows_out) >= budget:
                break
            if isinstance(tk, dict):
                tk_line = f"    ▸ {sanitize(tk.get('id'))} {sanitize(tk.get('title') or tk.get('request') or '')}"
            elif isinstance(tk, str):
                matched = by_id.get(tk)
                tk_line = f"    ▸ {sanitize(tk)}" + (f" {task_title(matched)}" if matched else "")
            else:
                continue
            rows_out.append(sty(bg + FG_TEXT, pad_right(tk_line, cols)))
        if len(rows_out) < budget:
            rows_out.append(sty(BG_MAIN, " " * cols))
    return rows_out


def _render_needs(state, cols, budget, sty):
    needs = state.needs_list()
    state.clamp_cursor()
    cur = state.cursor["needs"]
    rows_out = []
    if not needs:
        rows_out.append(sty(FG_GREEN, pad_right("  ✓ Nothing waiting on you right now.", cols)))
        return rows_out
    for idx, n in enumerate(needs):
        if len(rows_out) >= budget:
            break
        is_sel = idx == cur
        bg = BG_CURSOR if is_sel else BG_MAIN
        tool = sanitize(n.get("tool") or "")
        title = sanitize(n.get("title") or "Request")
        pane_lbl = sanitize(n.get("pane_label") or "")
        head = f"{'▎ ' if is_sel else '  '}▲ " + (f"[{tool}] " if tool else "") + title + (f"  ({pane_lbl})" if pane_lbl else "")
        rows_out.append(sty(bg + FG_AMBER + C_BOLD, pad_right(head, cols)))
        full_call = sanitize(n.get("text") or n.get("detail") or "")
        if full_call:
            for wrapped in wrap_text(full_call, max(8, cols - 4), max_lines=6):
                if len(rows_out) >= budget:
                    break
                rows_out.append(sty(bg + FG_TEXT, pad_right("    " + wrapped, cols)))
    return rows_out


def _render_changes(state, cols, budget, sty):
    git = safe_dict(state.snapshot.get("git"))
    pr = safe_dict(state.snapshot.get("pr"))
    rows_out = []
    if not git.get("is_repo"):
        rows_out.append(sty(FG_MUTED + C_ITALIC, pad_right("  Focused pane is not inside a Git repository.", cols)))
        return rows_out

    branch = sanitize(git.get("label") or "(detached)")
    stat = sanitize(git.get("stat") or "clean")
    pr_num = safe_int(pr.get("number"), 0)
    pr_txt = f"   PR #{pr_num} ({sanitize(pr.get('state') or '')})" if pr_num > 0 else ""
    rows_out.append(sty(BG_SURFACE + FG_ACCENT + C_BOLD, pad_right(f"  ⎇ {branch}   {stat}{pr_txt}", cols)))
    files = state.changes_list()
    state.clamp_cursor()
    cur = state.cursor["changes"]
    if not files:
        rows_out.append(sty(FG_GREEN, pad_right("  ✓ Working tree is clean.", cols)))
        return rows_out
    for idx, f in enumerate(files):
        if len(rows_out) >= budget:
            break
        is_sel = idx == cur
        bg = BG_CURSOR if is_sel else BG_MAIN
        st_code = sanitize(f.get("status") or "M")
        path = sanitize(f.get("path") or "")
        rows_out.append(
            sty(bg + (FG_STRONG if is_sel else FG_TEXT), pad_right(f"{'▎ ' if is_sel else '  '}{st_code:<3} {path}", cols))
        )
    return rows_out


def _system_status_style(status):
    if status == "online":
        return "●", FG_GREEN
    if status == "busy":
        return "●", FG_AMBER
    if status == "offline":
        return "○", FG_RED
    return "○", FG_MUTED


def _render_system_rows(item, is_sel, cols, sty):
    bg = BG_CURSOR if is_sel else BG_MAIN
    mark = "▎ " if is_sel else "  "
    indent = "▎   " if is_sel else "    "
    mark_col = FG_ACCENT if is_sel else FG_SUBTLE
    status = item["state"]
    icon, st_col = _system_status_style(status)
    offline = status == "offline"
    name_col = (FG_MUTED if offline else FG_STRONG) + C_BOLD
    badge_text = f"[{truncate(status, 12)}] "

    specs = [p for p in (item["sys_kind"], item["slots_text"], item["arch"]) if p]
    left1 = [(mark_col, mark), (st_col + C_BOLD, f"{icon} "), (name_col, item["name"])]
    if specs:
        left1.append((FG_MUTED, "  " + " · ".join(specs)))
    right1 = []
    live = item.get("remote_slots")
    if isinstance(live, dict):
        if not live["reachable"]:
            right1.append((FG_RED, "unreachable "))
        elif live["missing_tool"]:
            right1.append((FG_MUTED, "no run-slot "))
        else:
            held = live["held"]
            total = live["total"]
            waiting = live["waiting"]
            if held > 0:
                right1.append((FG_AMBER + C_BOLD, f"{held}/{total} busy"))
            else:
                right1.append((FG_GREEN + C_BOLD, f"0/{total} free"))
            if waiting > 0:
                right1.append((FG_AMBER + C_BOLD, f" +{waiting} wait"))
            right1.append((FG_SUBTLE, " "))
    right1.append((st_col + C_BOLD, badge_text))
    out = [_row(sty, bg, left1, right1, cols)]

    hw_parts = []
    if item["gpu"]:
        hw_parts.append((FG_MUTED if offline else FG_ACCENT, item["gpu"]))
    if item["host"] and item["host"] != item["name"]:
        hw_parts.append((FG_MUTED if offline else FG_TEXT, item["host"]))
    if item["tags"]:
        tag_str = " ".join(f"#{t}" for t in item["tags"][:16])
        hw_parts.append((FG_MUTED if offline else FG_PURPLE, tag_str))
    if hw_parts:
        left2 = [(mark_col, indent)]
        for idx, part in enumerate(hw_parts):
            if idx > 0:
                left2.append((FG_SUBTLE, " · "))
            left2.append(part)
        out.append(_row(sty, bg, left2, [], cols))

    if item["notes"]:
        note_col = FG_MUTED + C_ITALIC if offline else FG_MUTED
        out.append(_row(sty, bg, [(mark_col, indent), (note_col, item["notes"])], [], cols))

    if isinstance(live, dict) and live["reachable"] and not live["missing_tool"]:
        for sl in live["slots"]:
            slot_num = sl["slot"]
            if sl["state"] == "free":
                slot_parts = [
                    (mark_col, indent),
                    (FG_SUBTLE, f"[{slot_num}] "),
                    (FG_GREEN, "○ "),
                    (FG_MUTED, "free"),
                ]
            else:
                holder = sl["holder"] or ("unknown" if sl["state"] == "unknown" else "held")
                slot_parts = [
                    (mark_col, indent),
                    (FG_SUBTLE, f"[{slot_num}] "),
                    (FG_AMBER + C_BOLD, "● "),
                    (FG_TEXT, holder),
                ]
                if sl["command"]:
                    slot_parts.append((FG_SUBTLE, " · "))
                    slot_parts.append((FG_MUTED, sl["command"]))
            out.append(_row(sty, bg, slot_parts, [], cols))
        if live["waiters"] or live["waiting"] > 0:
            holders = [w["holder"] or "unknown" for w in live["waiters"]]
            if holders:
                shown = ", ".join(holders[:6])
                extra = f", +{len(holders) - 6}" if len(holders) > 6 else ""
                wait_text = f"waiters: {live['waiting']} ({shown}{extra})"
            else:
                wait_text = f"waiters: {live['waiting']}"
            out.append(_row(sty, bg, [(mark_col, indent), (FG_AMBER, wait_text)], [], cols))

    return out


def _render_ops(state, cols, budget, sty):
    items = state.ops_items()
    state.clamp_cursor()
    cur = state.cursor["ops"]
    rows_out = []
    settings = safe_dict(state.panel.get("settings"))
    auto_on = (
        settings["auto-spawn"] != "off"
        if isinstance(settings.get("auto-spawn"), str)
        else bool(state.snapshot.get("auto_spawn", True))
    )
    open_mode = sanitize(state.snapshot.get("auto_spawn_open") or "tab")
    rows_out.append(
        sty(
            BG_SURFACE + FG_TEXT + C_BOLD,
            pad_right(f"  Auto-spawn: {'ON' if auto_on else 'OFF'}   Placement: {open_mode}   (t toggle, p dispatch)", cols),
        )
    )
    if not items:
        empty_msg = (
            "  No ops items match the current filter."
            if state.filter_text
            else "  No active build slots, remote systems, PR waits, or mux sessions."
        )
        rows_out.append(sty(FG_MUTED + C_ITALIC, pad_right(empty_msg, cols)))
        return rows_out

    sys_count = sum(1 for it in items if it["kind"] == "system")
    blocks = []
    spans = []
    sys_hdr_row = None
    first_sys_idx = None
    for idx, item in enumerate(items):
        if item["kind"] == "system":
            if sys_hdr_row is None:
                sys_hdr_row = len(blocks)
                first_sys_idx = idx
                blocks.append(
                    _row(
                        sty,
                        BG_SURFACE,
                        [(FG_MUTED + C_BOLD, f"  Remote Systems ({sys_count})")],
                        [],
                        cols,
                    )
                )
            top = len(blocks)
            blocks.extend(_render_system_rows(item, idx == cur, cols, sty))
            spans.append((top, len(blocks)))
        else:
            top = len(blocks)
            is_sel = idx == cur
            bg = BG_CURSOR if is_sel else BG_MAIN
            st_name = item["state"]
            col = FG_AMBER if st_name in ("held", "waiting") else (FG_ACCENT if st_name in ("running", "attached") else FG_MUTED)
            title_w = min(34, max(16, cols // 3))
            line = f"{'▎ ' if is_sel else '  '}{pad_right(truncate(item['title'], title_w), title_w)} [{pad_right(truncate(st_name, 8), 8)}]  {item['detail']}"
            blocks.append(sty(bg + col, pad_right(line, cols)))
            spans.append((top, len(blocks)))

    room = max(1, budget - len(rows_out))
    top, bottom = spans[cur]
    if first_sys_idx is not None and cur == first_sys_idx and sys_hdr_row is not None:
        top = sys_hdr_row
    scroll = max(0, min(state.scroll["ops"], max(0, len(blocks) - room)))
    if bottom > scroll + room:
        scroll = bottom - room
    if top < scroll:
        scroll = top
    state.scroll["ops"] = scroll
    rows_out.extend(blocks[scroll : scroll + room])
    return rows_out


# ---- Fleet tab: cards, table and drawer -------------------------------------
#
# A line is a list of (SGR code, text) parts. _row() cuts the left parts, keeps the right
# parts at the right edge and fills the line to its width on one ground.


def _parts_width(parts):
    return sum(display_width(text) for _, text in parts)


def _cut_parts(parts, width):
    out = []
    used = 0
    for code, text in parts:
        room = width - used
        if room <= 0:
            break
        text = sanitize(text)
        clipped = display_width(text) > room
        if clipped:
            text = truncate(text, room)
        if text:
            out.append((code, text))
            used += display_width(text)
        if clipped:
            break
    return out, used


def _row(sty, bg, left, right, width):
    right, right_w = _cut_parts(right, width)
    left, left_w = _cut_parts(left, max(0, width - right_w - (1 if right_w else 0)))
    pad = max(0, width - left_w - right_w)
    return (
        "".join(sty(bg + code, text) for code, text in left)
        + sty(bg, " " * pad)
        + "".join(sty(bg + code, text) for code, text in right)
    )


def _cell(parts, width):
    """@p parts cut and filled to @p width, with one space after them."""
    cut, used = _cut_parts(parts, max(0, width - 1))
    return cut + [("", " " * (width - used))]


def _bar(pct, cells, color):
    fill = max(0, min(cells, int(round(max(0, min(100, pct)) * cells / 100.0))))
    return [(color, "━" * fill), (FG_BORDER, "━" * (cells - fill))]


def _progress_parts(raw, cells):
    text = sanitize(raw.get("progress") or "").strip()
    m = re.fullmatch(r"(\d{1,6})\s*/\s*(\d{1,6})", text)
    if m and int(m.group(2)) > 0:
        pct = min(100, 100 * int(m.group(1)) // int(m.group(2)))
        return _bar(pct, cells, FG_GREEN) + [(FG_MUTED, f" {m.group(1)}/{m.group(2)}")]
    return [(FG_MUTED, text)] if text else []


def _context_parts(raw, cells, label=True):
    pct = safe_int(raw.get("context"), -1)
    if pct < 0:
        return []
    pct = min(100, pct)
    color = FG_RED if pct >= 90 else (FG_AMBER if pct >= 70 else FG_ACCENT)
    head = [(FG_SUBTLE, "ctx ")] if label else []
    return head + _bar(pct, cells, color) + [(color if pct >= 70 else FG_MUTED, f" {pct}%")]


def _diff_parts(git):
    ins = safe_int(git.get("ins"), 0)
    dels = safe_int(git.get("dels"), 0)
    if ins <= 0 and dels <= 0:
        return []
    return [(FG_GREEN, f"+{ins}"), (FG_RED, f" -{dels}")]


def _pr_parts(raw):
    pr = safe_dict(raw.get("pr_info"))
    number = safe_int(pr.get("number"), 0)
    if number <= 0:
        text = sanitize(raw.get("pr") or "").strip()
        return [(FG_GREEN, text)] if text else []
    parts = [(FG_ACCENT, f"#{number}")]
    review = sanitize(pr.get("review") or "").upper()
    if sanitize(pr.get("state") or "").upper() == "MERGED":
        parts.append((FG_GREEN, " merged"))
    elif pr.get("draft"):
        parts.append((FG_MUTED, " draft"))
    elif review == "APPROVED":
        parts.append((FG_GREEN, " approved"))
    elif review == "CHANGES_REQUESTED":
        parts.append((FG_RED, " changes"))
    elif review == "REVIEW_REQUIRED":
        parts.append((FG_PURPLE, " review"))
    for key, icon, color in (("pass", "✓", FG_GREEN), ("fail", "✕", FG_RED), ("pending", "◌", FG_AMBER)):
        count = safe_int(pr.get(key), 0)
        if count > 0:
            parts.append((color, f" {icon}{count}"))
    return parts


def _active_subagents(raw):
    return [
        sub
        for sub in safe_list(raw.get("subagents"))
        if isinstance(sub, dict) and sub.get("state") in ("working", "blocked")
    ]


def _badge(item):
    raw = item["raw"]
    if item["state"] == "blocked":
        ask = safe_dict(raw.get("request")).get("kind") == "question"
        return (BG_AMBER + FG_ON_AMBER + C_BOLD, " ask " if ask else " input ")
    if item["state"] == "error":
        return (BG_RED + FG_ON_RED + C_BOLD, " err ")
    subs = _active_subagents(raw)
    if subs:
        return (BG_PURPLE_SOFT + FG_PURPLE + C_BOLD, f" ↳{len(subs)} ")
    if raw.get("unread"):
        return (BG_GREEN_SOFT + FG_GREEN + C_BOLD, " new ")
    return None


def _request_rows(raw, width, max_lines):
    """The request of an agent that waits for the user: the call or the question, then the keys."""
    req = safe_dict(raw.get("request"))
    rows = []
    if req.get("kind") == "permission":
        tool = sanitize(req.get("tool") or "").strip()
        head = f"{tool} " if tool else ""
        text_lines = wrap_text(head + sanitize(req.get("text") or ""), max(8, width), max_lines) or [head]
        for idx, line in enumerate(text_lines):
            if idx == 0 and head and line.startswith(head):
                rows.append(([(FG_AMBER + C_BOLD, head), (FG_STRONG, line[len(head) :])], []))
            else:
                rows.append(([(FG_STRONG, line)], []))
        wait = sanitize(req.get("left") or "")
        rows.append(
            (
                [(BG_GREEN_SOFT + FG_GREEN + C_BOLD, " a Allow "), ("", " "), (BG_MAIN + FG_RED, " d Deny ")],
                [(FG_SUBTLE, f"passes in {wait} ")] if wait else [],
            )
        )
    elif req.get("kind") == "question":
        for q in safe_list(req.get("questions"))[:2]:
            if not isinstance(q, dict):
                continue
            for idx, line in enumerate(wrap_text(sanitize(q.get("question") or ""), max(8, width - 2), max_lines)):
                rows.append(([(FG_AMBER + C_BOLD, "? " if idx == 0 else "  "), (FG_STRONG, line)], []))
            for num, label in enumerate(safe_list(q.get("options"))[:4], start=1):
                rows.append(([(FG_ACCENT + C_BOLD, f"  {num} "), (FG_TEXT, sanitize(label))], []))
        rows.append(([(FG_SUBTLE, "Enter: answer in the pane")], []))
    return rows


def _card(item, width, compact):
    """The lines of one card: (left parts, right parts) pairs, without the rail."""
    raw = item["raw"]
    kind = item["kind"]
    color = state_fg(item["state"])
    icon = (color + C_BOLD, STATE_ICON.get(item["state"], "○") + " ")
    if kind == "task":
        rows = [
            ([icon, (FG_STRONG + C_BOLD, item["id"]), (FG_MUTED, " " + sanitize(raw.get("umbrella") or ""))], [(FG_SUBTLE, "queued ")]),
            ([("", "  "), (FG_TEXT, task_title(raw))], []),
            (
                [("", "  "), (FG_SUBTLE, sanitize(raw.get("spawn_state") or "waits for a worker"))],
                [(BG_MAIN + FG_ACCENT + C_BOLD, " s Spawn "), ("", " ")],
            ),
        ]
        return rows
    if kind == "session":
        rows = [
            ([icon, (FG_STRONG + C_BOLD, item["id"]), (FG_PURPLE, "  detached")], []),
            (
                [
                    ("", "  "),
                    (
                        FG_MUTED,
                        f"{safe_int(raw.get('panes'))} panes · {safe_int(raw.get('working'))} working · "
                        f"{safe_int(raw.get('blocked'))} blocked",
                    ),
                ],
                [],
            ),
        ]
        note = sanitize(raw.get("attention_text") or "").strip()
        if note:
            rows.append(([("", "  "), (FG_TEXT, note)], []))
        return rows

    git = safe_dict(raw.get("git"))
    name = sanitize(raw.get("name") or f"pane {item['id']}")
    head = [icon, (FG_STRONG + C_BOLD, name)]
    host = sanitize(raw.get("host") or "").strip()
    if host:
        head.append((FG_PURPLE, f" @{host}"))
    elif git.get("repo") and not compact:
        head.append((FG_SUBTLE, " " + sanitize(git.get("repo"))))
    right = []
    age = sanitize(raw.get("age") or "").strip()
    if age:
        right.append((FG_SUBTLE, age + " "))
    badge = _badge(item)
    if badge:
        right.append(badge)
    rows = [(head, right)]

    step = sanitize(raw.get("step") or "").strip()
    text = sanitize(raw.get("text") or "").strip()
    rows.append(([("", "  "), (FG_TEXT, step or text or "No report yet")], []))
    if not compact:
        rows.append(([("", "  "), (FG_MUTED, text if step else "")], []))
    rows.append(([("", "  ")] + _progress_parts(raw, 8), _context_parts(raw, 8) + [("", " ")]))
    if not compact:
        branch = sanitize(git.get("branch") or "").strip()
        left = [("", "  ")]
        if branch:
            left += [(FG_SUBTLE, "⎇ "), (FG_MUTED, branch + " ")] + _diff_parts(git)
        port = sanitize(raw.get("port") or "").strip()
        meta = _pr_parts(raw) + ([(FG_ACCENT, f" :{port}")] if port else [])
        rows.append((left, meta + [("", " ")] if meta else []))
        for sub in _active_subagents(raw)[:3]:
            rows.append(
                (
                    [
                        (FG_SUBTLE, "  ↳ "),
                        (FG_PURPLE, sanitize(sub.get("name") or "subagent") + " "),
                        (FG_MUTED, sanitize(sub.get("text") or "")),
                    ],
                    [],
                )
            )
    for left, rightp in _request_rows(raw, width - 5, 2):
        rows.append(([("", "  ")] + left, rightp))
    return rows


def _fleet_blocks(state, items, width, sty):
    """The cards of the grid as lines, with the lines and the columns of each card."""
    compact = width < FLEET_WIDE_COLS
    per_row = 1 if compact else max(1, width // FLEET_CARD_COLS)
    card_w = (width - (per_row - 1)) // per_row
    state.fleet_cols = per_row
    cur = state.cursor["fleet"]
    lines = []
    spans = []
    for first in range(0, len(items), per_row):
        group = items[first : first + per_row]
        cards = [_card(it, card_w - 1, compact) for it in group]
        height = max(len(rows) for rows in cards)
        top = len(lines)
        for y in range(height):
            parts = []
            for offset, (it, rows) in enumerate(zip(group, cards)):
                bg = BG_CURSOR if first + offset == cur else BG_SURFACE
                rail_color = FG_SUBTLE if it["kind"] == "task" else state_fg(it["state"])
                left, right = rows[y] if y < len(rows) else ([], [])
                parts.append(sty(bg + rail_color, "▌") + _row(sty, bg, left, right, card_w - 1))
            used = len(group) * card_w + (len(group) - 1)
            lines.append(sty(BG_MAIN, " ").join(parts) + sty(BG_MAIN, " " * (width - used)))
        for offset in range(len(group)):
            x = offset * (card_w + 1)
            spans.append((top, top + height, x, x + card_w))
        lines.append(sty(BG_MAIN, " " * width))
    return lines, spans


def _table_layout(width):
    wide = width >= 100
    full = width >= 130
    return {
        "name": 16 if width < FLEET_WIDE_COLS else 20,
        "progress": 15 if wide else 0,
        "context": 12 if wide else 0,
        "branch": 34 if full else 0,
        "pr": 20 if full else 0,
        "right": 13,
    }


def _table_blocks(state, items, width, sty):
    """The table view: one line for each item, under a header."""
    lay = _table_layout(width)
    step_w = max(6, width - 2 - lay["name"] - lay["progress"] - lay["context"] - lay["branch"] - lay["pr"] - lay["right"])
    state.fleet_cols = 1
    cur = state.cursor["fleet"]

    def line(bg, icon, name, step, progress, context, branch, pr, right):
        left = [icon] + _cell(name, lay["name"]) + _cell(step, step_w)
        for parts, key in ((progress, "progress"), (context, "context"), (branch, "branch"), (pr, "pr")):
            if lay[key]:
                left += _cell(parts, lay[key])
        return _row(sty, bg, left, right, width)

    head = FG_MUTED + C_BOLD
    lines = [
        line(
            BG_SURFACE,
            (head, "  "),
            [(head, "AGENT")],
            [(head, "STEP")],
            [(head, "PROGRESS")],
            [(head, "CONTEXT")],
            [(head, "BRANCH · DIFF")],
            [(head, "PR · CI")],
            [(head, "AGE ")],
        )
    ]
    spans = []
    for idx, it in enumerate(items):
        raw = it["raw"]
        bg = BG_CURSOR if idx == cur else BG_MAIN
        icon = (state_fg(it["state"]) + C_BOLD, STATE_ICON.get(it["state"], "○") + " ")
        if it["kind"] == "task":
            cells = ([(FG_STRONG + C_BOLD, it["id"])], [(FG_TEXT, task_title(raw))], [], [], [(FG_MUTED, sanitize(raw.get("umbrella") or ""))], [])
            right = [(FG_SUBTLE, "queued ")]
        elif it["kind"] == "session":
            note = f"{safe_int(raw.get('panes'))} panes · {safe_int(raw.get('working'))} working · {safe_int(raw.get('blocked'))} blocked"
            cells = ([(FG_STRONG + C_BOLD, it["id"])], [(FG_MUTED, note)], [], [], [(FG_PURPLE, "detached")], [])
            right = []
        else:
            git = safe_dict(raw.get("git"))
            name = [(FG_STRONG + C_BOLD, sanitize(raw.get("name") or f"pane {it['id']}"))]
            host = sanitize(raw.get("host") or "").strip()
            if host:
                name.append((FG_PURPLE, f" @{host}"))
            step = sanitize(raw.get("step") or "").strip() or sanitize(raw.get("text") or "").strip()
            branch = sanitize(git.get("branch") or "").strip()
            cells = (
                name,
                [(FG_TEXT, step)],
                _progress_parts(raw, 6),
                _context_parts(raw, 6, label=False),
                ([(FG_MUTED, truncate(branch, 20) + " ")] + _diff_parts(git)) if branch else [],
                _pr_parts(raw),
            )
            badge = _badge(it)
            age = sanitize(raw.get("age") or "").strip()
            right = ([badge, ("", " ")] if badge else []) + [(FG_SUBTLE, age + " ")]
        spans.append((len(lines), len(lines) + 1, 0, width))
        lines.append(line(bg, icon, *cells, right))
    return lines, spans


def _drawer(item, width, height, sty):
    """The detail of the selected item, at the right of the grid or the table."""
    rows = []

    def section(title, right=None):
        if rows:
            rows.append(([], []))
        rows.append(([(FG_MUTED + C_BOLD, title)], right or []))
        # A row keeps one column between its left part and its right part.
        rows.append(([(FG_BORDER, "─" * (width - 1))], []))

    raw = item["raw"]
    color = state_fg(item["state"])
    icon = (color + C_BOLD, STATE_ICON.get(item["state"], "○") + " ")
    if item["kind"] == "task":
        rows.append(([icon, (FG_STRONG + C_BOLD, item["id"])], [(FG_SUBTLE, "queued task")]))
        for line in wrap_text(task_title(raw), width, 4):
            rows.append(([(FG_TEXT, line)], []))
        rows.append(([(FG_MUTED, "Dir: " + sanitize(raw.get("directory") or "(no directory)"))], []))
        section("KEYS")
        rows.append(([(FG_TEXT, "s or Enter  Spawn a worker")], []))
    elif item["kind"] == "session":
        rows.append(([icon, (FG_STRONG + C_BOLD, item["id"])], [(FG_PURPLE, "detached session")]))
        rows.append(([(FG_MUTED, f"{safe_int(raw.get('panes'))} panes · {safe_int(raw.get('working'))} working · {safe_int(raw.get('blocked'))} blocked")], []))
        section("KEYS")
        rows.append(([(FG_TEXT, "Enter  Attach the session")], []))
    else:
        git = safe_dict(raw.get("git"))
        badge = _badge(item)
        head = [icon, (FG_STRONG + C_BOLD, sanitize(raw.get("name") or f"pane {item['id']}")), ("", " ")]
        rows.append((head + ([badge] if badge else []), [(FG_SUBTLE, f"pane #{item['id']}")]))
        where = [sanitize(x) for x in (git.get("repo"), raw.get("host") and "@" + str(raw.get("host"))) if x]
        if where:
            rows.append(([(FG_MUTED, " · ".join(where))], []))
        req_rows = _request_rows(raw, width, 6)
        if req_rows:
            section("NEEDS YOU", [(FG_SUBTLE, "waits " + sanitize(raw.get("age") or ""))])
            rows.extend(req_rows)
        section("STEP")
        step = sanitize(raw.get("step") or "").strip()
        text = sanitize(raw.get("text") or "").strip()
        for line in wrap_text(step or "No step reported", width, 2):
            rows.append(([(FG_STRONG + C_BOLD if step else FG_MUTED, line)], []))
        for line in wrap_text(text, width, 3):
            rows.append(([(FG_MUTED, line)], []))
        progress = _progress_parts(raw, 16)
        context = _context_parts(raw, 8)
        if progress or context:
            rows.append((progress, context))
        subs = [s for s in safe_list(raw.get("subagents")) if isinstance(s, dict)]
        if subs:
            section("SUBAGENTS", [(FG_MUTED, str(len(subs)))])
            for sub in subs[:6]:
                sub_state = sub.get("state") if sub.get("state") in STATE_PRIORITY else "idle"
                rows.append(
                    (
                        [
                            (state_fg(sub_state), STATE_ICON[sub_state] + " "),
                            (FG_PURPLE, sanitize(sub.get("name") or "subagent") + " "),
                            (FG_MUTED, sanitize(sub.get("text") or "")),
                        ],
                        [],
                    )
                )
        if git.get("branch"):
            section("CHANGES", [(FG_MUTED, "⎇ " + truncate(sanitize(git.get("branch")), 26) + " ")] + _diff_parts(git))
            files = [f for f in safe_list(git.get("files")) if isinstance(f, dict)]
            for f in files[:8]:
                rows.append(
                    (
                        [(FG_AMBER, sanitize(f.get("status") or "M")[:1] + " "), (FG_TEXT, sanitize(f.get("path") or ""))],
                        _diff_parts(f),
                    )
                )
            more = safe_int(git.get("file_count"), len(files)) - min(8, len(files))
            if more > 0:
                rows.append(([(FG_SUBTLE, f"+ {more} more files")], []))
            if not files:
                rows.append(([(FG_SUBTLE, "No changed file")], []))
        pr = safe_dict(raw.get("pr_info"))
        if safe_int(pr.get("number"), 0) > 0:
            section("PULL REQUEST", _pr_parts(raw))
            marks = {"pass": ("✓", FG_GREEN), "fail": ("✕", FG_RED), "pending": ("◌", FG_AMBER), "skip": ("-", FG_SUBTLE)}
            for check in [c for c in safe_list(pr.get("checks")) if isinstance(c, dict)][:8]:
                mark, mark_color = marks.get(check.get("bucket"), ("·", FG_SUBTLE))
                rows.append(([(mark_color, mark + " "), (FG_TEXT, sanitize(check.get("name") or ""))], []))
        section("KEYS")
        rows.append(([(FG_TEXT, "Enter Go to pane · v Diff · o Open PR")], []))
    out = [_row(sty, BG_BAR, [("", " ")] + left, right + [("", " ")], width + 2) for left, right in rows[:height]]
    while len(out) < height:
        out.append(sty(BG_BAR, " " * (width + 2)))
    return out


def _render_fleet(state, cols, budget, sty):
    counts = state.fleet_counts()
    items = state.fleet_items()
    state.clamp_cursor()
    cur = state.cursor["fleet"]

    # The chips: the counts of the states, and the filter of the state.
    chip_parts = [("", " ")]
    used = 1
    for chip_id, icon, label in FLEET_CHIPS:
        text = f" {icon}{label} {counts[chip_id]} "
        if used + display_width(text) + 1 > cols:
            break
        active = chip_id == state.chip
        code = (BG_ACCENT + FG_DARK + C_BOLD) if active else (BG_SURFACE + FG_MUTED)
        state.hits.append((2, used, used + display_width(text), ("chip", chip_id)))
        chip_parts += [(code, text), ("", " ")]
        used += display_width(text) + 1
    hint = [(FG_SUBTLE, f"{state.view} · t "), (FG_SUBTLE, "/ " + (state.filter_text or "filter") + " ")]
    out = [_row(sty, BG_MAIN, chip_parts, hint if cols >= 100 else [], cols), sty(BG_MAIN, " " * cols)]
    height = max(1, budget - len(out))

    if not items:
        message = (
            "  No agent matches the filter."
            if counts["all"] or state.filter_text
            else "  No agent reports yet. Run hooks/install-hooks.sh, then start an agent in a pane."
        )
        out.append(sty(BG_MAIN + FG_MUTED + C_ITALIC, pad_right(message, cols)))
        return out

    drawer_w = FLEET_DRAWER_WIDTH if cols >= FLEET_DRAWER_COLS else 0
    grid_w = cols - (drawer_w + 3 if drawer_w else 0)
    if state.view == "table":
        lines, spans = _table_blocks(state, items, grid_w, sty)
        fixed = 1
    else:
        lines, spans = _fleet_blocks(state, items, grid_w, sty)
        fixed = 0

    # Scroll so that the selected item shows whole. The header of the table stays.
    top, bottom = spans[cur][0], spans[cur][1]
    room = max(1, height - fixed)
    scroll = max(0, min(state.scroll["fleet"], max(0, len(lines) - fixed - room)))
    if top - fixed < scroll:
        scroll = top - fixed
    if bottom - fixed > scroll + room:
        scroll = bottom - fixed - room
    state.scroll["fleet"] = scroll
    shown = lines[:fixed] + lines[fixed + scroll : fixed + scroll + room]
    for idx, (y0, y1, x0, x1) in enumerate(spans):
        for y in range(y0, y1):
            row = y - scroll if y >= fixed else y
            if fixed <= row < fixed + room:
                state.hits.append((2 + len(out) + row, x0, x1, ("item", idx)))
    while len(shown) < height:
        shown.append(sty(BG_MAIN, " " * grid_w))

    if drawer_w:
        drawer = _drawer(items[cur], drawer_w, height, sty)
        shown = [left + sty(BG_BAR + FG_BORDER, "│") + right for left, right in zip(shown, drawer)]
    out.extend(shown)
    return out


def read_key(fd):
    r, _, _ = select.select([fd], [], [], 0.2)
    if not r:
        return None
    b = os.read(fd, 1)
    if not b:
        return "q"
    if b == b"\x1b":
        r2, _, _ = select.select([fd], [], [], 0.03)
        if not r2:
            return "\x1b"
        seq = os.read(fd, 16)
        if seq.startswith(b"[A"):
            return "UP"
        if seq.startswith(b"[B"):
            return "DOWN"
        if seq.startswith(b"[C"):
            return "RIGHT"
        if seq.startswith(b"[D"):
            return "LEFT"
        if seq.startswith(b"[Z"):
            return "SHIFT_TAB"
        if seq.startswith(b"[<"):
            # An SGR pointer report. It can come in two reads.
            while not re.search(rb"[Mm]", seq) and len(seq) < 32:
                more, _, _ = select.select([fd], [], [], 0.02)
                if not more:
                    break
                seq += os.read(fd, 16)
            m = re.match(rb"\[<(\d+);(\d+);(\d+)M", seq)
            if m:
                return "MOUSE:%d:%d:%d" % (int(m.group(1)), int(m.group(2)) - 1, int(m.group(3)) - 1)
            return None
        return "\x1b"
    # Read full multi-byte UTF-8 sequence when leading byte has high bit set.
    lead = b[0]
    if lead >= 0xC0:
        need = 1 if lead < 0xE0 else (2 if lead < 0xF0 else 3)
        buf = bytearray(b)
        for _ in range(need):
            r_utf, _, _ = select.select([fd], [], [], 0.02)
            if not r_utf:
                break
            nxt = os.read(fd, 1)
            if not nxt:
                break
            buf.extend(nxt)
        return buf.decode("utf-8", errors="ignore")
    return b.decode("utf-8", errors="ignore")


def write_result(action):
    dest = os.environ.get("AFTERGLOW_RESULT")
    if dest and action:
        with open(dest, "w", encoding="utf-8") as fh:
            json.dump(action, fh)


def run_tui(state, refresh_seconds=0.0):
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    resized = [True]

    def on_winch(_sig, _frame):
        resized[0] = True

    signal.signal(signal.SIGWINCH, on_winch)
    dirty = True
    try:
        tty.setraw(fd)
        sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[?1000h\x1b[?1006h")
        sys.stdout.flush()
        # A view with no snapshot in its environment reads it at once.
        last_refresh = time.monotonic() if state.snapshot else float("-inf")
        while True:
            if dirty or resized[0]:
                ts = os.get_terminal_size(fd)
                frame = render_lines(state, ts.columns, ts.lines, ansi=True)
                sys.stdout.write("\x1b[H" + "\r\n".join(frame))
                sys.stdout.flush()
                dirty = False
                resized[0] = False
            key = read_key(fd)
            if key is not None:
                if state.handle_key(key):
                    if not (state.act_cmd and state.result_action):
                        break
                    # A tab stays open: the fleet runs the action, and the next snapshot shows its result.
                    state.send_action(state.result_action)
                    state.result_action = None
                    last_refresh = time.monotonic() - refresh_seconds + ACT_REFRESH_DELAY
                dirty = True
            elif state.reap_actions():
                dirty = True
            # The live snapshot, also while keys come: keys that repeat do not hold the view on old data.
            if refresh_seconds > 0 and not state.filtering and time.monotonic() - last_refresh >= refresh_seconds:
                dirty = state.refresh_snapshot() or dirty
                last_refresh = time.monotonic()
                if state.act_cmd and state.snapshot_misses >= MAX_SNAPSHOT_MISSES:
                    # The fleet does not know this tab: its script loaded again. The tab closes.
                    break
    finally:
        sys.stdout.write("\x1b[?1006l\x1b[?1000l\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()
        termios.tcsetattr(fd, termios.TCSADRAIN, old)

    if state.result_action:
        write_result(state.result_action)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Agent Fleet Mission Control Deck")
    parser.add_argument("--tab", default="tasks", help="Initial tab (fleet|tasks|bots|needs|changes|ops)")
    parser.add_argument("--view", default="grid", help="View of the Fleet tab (grid|table)")
    parser.add_argument("--panel-cmd", default="", help="JSON argv list for panel refresh")
    parser.add_argument("--snapshot-cmd", default="", help="JSON argv list that prints the live snapshot")
    parser.add_argument("--act-cmd", default="", help="JSON argv list that runs an action, for a view that stays open")
    parser.add_argument("--refresh", type=float, default=0.0, help="Seconds between reads of the live snapshot")
    parser.add_argument("--dump-tab", default="", help="Render one plain frame and exit (for tests)")
    parser.add_argument("--cols", type=int, default=120)
    parser.add_argument("--rows", type=int, default=32)
    args = parser.parse_args(argv)

    snapshot = parse_json_safe(os.environ.get("AFTERGLOW_DECK_SNAPSHOT", ""), fallback={})
    panel_cmd = parse_json_safe(args.panel_cmd, fallback=None)
    apply_theme(safe_dict(snapshot).get("theme"))
    state = DeckState(
        snapshot,
        panel_cmd=panel_cmd,
        initial_tab=args.dump_tab or args.tab,
        snapshot_cmd=parse_json_safe(args.snapshot_cmd, fallback=None),
        view=args.view,
        resume=parse_json_safe(os.environ.get("AFTERGLOW_DECK_RESUME", ""), fallback=None),
        act_cmd=parse_json_safe(args.act_cmd, fallback=None),
        token=os.environ.get("AFTERGLOW_DECK_TOKEN", ""),
    )

    if args.dump_tab:
        for line in render_lines(state, args.cols, args.rows, ansi=False):
            print(line)
        return 0

    run_tui(state, refresh_seconds=max(0.0, safe_float(args.refresh) or 0.0))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Interactive Mission Control Fleet Deck TUI overlay for Agent Fleet.

Runs inside an Afterglow popup overlay (width="88%", height="84%", capture="file"
via $AFTERGLOW_RESULT). Displays five full-width, zero-truncation views:
  1. Tasks         - Open queue, active & review table, selected task details
  2. Bots & Quotas - Bot cards, 5h/7d quota meters (omitting unknown), all active tasks
  3. Needs You     - Pending permission requests (full wrapped calls), questions, provider alerts
  4. Changes & PR  - Focused pane git changes, PR status/checks, and worktrees
  5. Slots & Ops   - Build slots, PR waits, auto-spawn controls, mux sessions
"""

import argparse
import json
import math
import os
import re
import select
import signal
import subprocess
import sys
import termios
import tty
import unicodedata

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

_CONTROLS = re.compile(
    "[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\u2028\u2029]+"
)

TABS = [
    ("tasks", "1", "Tasks"),
    ("bots", "2", "Bots & Quotas"),
    ("needs", "3", "Needs You"),
    ("changes", "4", "Changes & PR"),
    ("ops", "5", "Slots & Ops"),
]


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
    except (TypeError, ValueError):
        return default


def safe_float(val):
    if isinstance(val, bool) or val is None:
        return None
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def sanitize(text):
    return _CONTROLS.sub(" ", str(text if text is not None else "").replace("\t", "    "))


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
    w = display_width(text)
    if w >= cols:
        return truncate(text, cols)
    return text + (" " * (cols - w))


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


def run_panel_cmd(argv, timeout=5.0):
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
        return None
    try:
        proc = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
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
    def __init__(self, snapshot, panel_cmd=None, initial_tab="tasks"):
        self.snapshot = safe_dict(snapshot)
        self.panel_cmd = panel_cmd if isinstance(panel_cmd, list) and panel_cmd else None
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
            if filter_match(
                self.filter_text,
                b.get("bot"),
                b.get("name"),
                b.get("account"),
                b.get("status"),
                b.get("roles"),
                " ".join(task_parts),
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
            waiting_list = safe_list(raw_slots.get("waiting"))
            waiting_count = len(waiting_list)
        else:
            slot_list = safe_list(raw_slots)
            waiting_list = []
            waiting_count = safe_int(self.panel.get("waiting"), 0)

        for idx, sl in enumerate(slot_list, start=1):
            if not isinstance(sl, dict):
                continue
            held = sl.get("state") == "held" or bool(sl.get("held"))
            slot_num = safe_int(sl.get("slot"), idx)
            holder = sanitize(sl.get("holder") or "free")
            pid = safe_int(sl.get("pid"), 0)
            entry = {
                "kind": "slot",
                "title": f"Build Slot {slot_num}",
                "state": "held" if held else "free",
                "detail": f"holder: {holder}" + (f" (pid {pid})" if pid > 0 else ""),
                "raw": sl,
            }
            if filter_match(self.filter_text, entry["title"], entry["detail"]):
                items.append(entry)

        for w in waiting_list:
            if not isinstance(w, dict):
                continue
            entry = {
                "kind": "slot_wait",
                "title": f"Waiting: {sanitize(w.get('holder') or 'unknown')}",
                "state": "waiting",
                "detail": f"pid {safe_int(w.get('pid'), 0)}",
                "raw": w,
            }
            if filter_match(self.filter_text, entry["title"], entry["detail"]):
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

        if key in ("q", "\x1b"):
            return True
        if key == "/":
            self.filtering = True
            return False
        if key in ("1", "2", "3", "4", "5"):
            self.tab = TABS[int(key) - 1][0]
            self.clamp_cursor()
            return False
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

    # Row 1: Tab bar
    settings = safe_dict(state.panel.get("settings"))
    auto_on = (
        settings["auto-spawn"] != "off"
        if isinstance(settings.get("auto-spawn"), str)
        else bool(state.snapshot.get("auto_spawn", True))
    )
    auto_badge = " Auto-spawn: ON " if auto_on else " Auto-spawn: OFF "
    show_badge = cols >= 58
    badge_w = display_width(auto_badge) if show_badge else 0

    tab_parts = [" "]
    used = 1
    for tid, num, label in TABS:
        n = counts.get(tid, 0)
        pill_txt = f" {num} {label}" + (f" ({n})" if n else "") + " "
        w = display_width(pill_txt) + 1
        if used + w > cols - badge_w:
            break
        if tid == state.tab:
            tab_parts.append(sty(BG_ACCENT + FG_DARK + C_BOLD, pill_txt))
        else:
            tab_parts.append(sty(BG_SURFACE + FG_MUTED, pill_txt))
        tab_parts.append(sty(BG_BAR, " "))
        used += w
    rem = max(0, cols - used - badge_w)
    tab_parts.append(sty(BG_BAR, " " * rem))
    if show_badge:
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
    if state.tab == "tasks":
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

    # Footer help bar
    hints_by_tab = {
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
        active_sess = bool(b.get("session")) or str(b.get("status", "")) in ("working", "running", "busy")
        icon = "✕" if (cooling or b.get("status") == "error") else ("●" if active_sess else "○")
        st_col = FG_RED if icon == "✕" else (FG_ACCENT if icon == "●" else FG_MUTED)
        name = sanitize(b.get("name") or b.get("bot") or b.get("account") or "bot")
        roles = sanitize(b.get("roles") or "")
        head = f"{'▎ ' if is_sel else '  '}{icon} {name}"
        if roles:
            head += f"  [{roles}]"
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
        rows_out.append(sty(FG_MUTED + C_ITALIC, pad_right("  No active build slots, PR waits, or mux sessions.", cols)))
        return rows_out
    for idx, item in enumerate(items):
        if len(rows_out) >= budget:
            break
        is_sel = idx == cur
        bg = BG_CURSOR if is_sel else BG_MAIN
        st_name = item["state"]
        col = FG_AMBER if st_name in ("held", "waiting") else (FG_ACCENT if st_name in ("running", "attached") else FG_MUTED)
        title_w = min(34, max(16, cols // 3))
        line = f"{'▎ ' if is_sel else '  '}{pad_right(truncate(item['title'], title_w), title_w)} [{pad_right(truncate(st_name, 8), 8)}]  {item['detail']}"
        rows_out.append(sty(bg + col, pad_right(line, cols)))
    return rows_out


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
        if seq.startswith(b"[Z"):
            return "SHIFT_TAB"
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


def run_tui(state):
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    resized = [True]

    def on_winch(_sig, _frame):
        resized[0] = True

    signal.signal(signal.SIGWINCH, on_winch)
    dirty = True
    try:
        tty.setraw(fd)
        sys.stdout.write("\x1b[?1049h\x1b[?25l")
        sys.stdout.flush()
        while True:
            if dirty or resized[0]:
                ts = os.get_terminal_size(fd)
                frame = render_lines(state, ts.columns, ts.lines, ansi=True)
                sys.stdout.write("\x1b[H" + "\r\n".join(frame))
                sys.stdout.flush()
                dirty = False
                resized[0] = False
            key = read_key(fd)
            if key is None:
                continue
            if state.handle_key(key):
                break
            dirty = True
    finally:
        sys.stdout.write("\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()
        termios.tcsetattr(fd, termios.TCSADRAIN, old)

    if state.result_action:
        write_result(state.result_action)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Agent Fleet Mission Control Deck")
    parser.add_argument("--tab", default="tasks", help="Initial tab (tasks|bots|needs|changes|ops)")
    parser.add_argument("--panel-cmd", default="", help="JSON argv list for panel refresh")
    parser.add_argument("--dump-tab", default="", help="Render one plain frame and exit (for tests)")
    parser.add_argument("--cols", type=int, default=120)
    parser.add_argument("--rows", type=int, default=32)
    args = parser.parse_args(argv)

    snapshot = parse_json_safe(os.environ.get("AFTERGLOW_DECK_SNAPSHOT", ""), fallback={})
    panel_cmd = parse_json_safe(args.panel_cmd, fallback=None)
    state = DeckState(snapshot, panel_cmd=panel_cmd, initial_tab=args.dump_tab or args.tab)

    if args.dump_tab:
        for line in render_lines(state, args.cols, args.rows, ansi=False):
            print(line)
        return 0

    run_tui(state)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

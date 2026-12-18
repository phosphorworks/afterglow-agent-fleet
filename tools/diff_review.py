# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Interactive split-pane Git diff viewer and inline code-review TUI for Agent Fleet.

Runs inside an Afterglow overlay (with capture="file" via $AFTERGLOW_RESULT):
  - Lazy per-file diffs so repositories with 100+ changed files open instantly
  - Working Tree, Staged, and Branch-vs-Base diff modes
  - Unified and Side-by-Side diff views with intra-line word-diff emphasis
  - File filter, diff search, hunk jumping, SGR mouse click and wheel scrolling
  - Stage/unstage/discard/commit/push actions
  - Orca-style inline line/range/file review comments sent straight back to the agent pane
"""

import argparse
from dataclasses import dataclass, field
import difflib
import os
import re
import select
import signal
import subprocess
import sys
import termios
import tty
import unicodedata

# Palette matching Afterglow Agent Fleet dark theme.
C_RESET = "\x1b[0m"
C_BOLD = "\x1b[1m"
C_ITALIC = "\x1b[3m"
C_DIM = "\x1b[2m"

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
FG_BORDER = "\x1b[38;2;36;44;64m"

BG_MAIN = "\x1b[48;2;16;19;28m"
BG_BAR = "\x1b[48;2;17;20;29m"
BG_SURFACE = "\x1b[48;2;27;33;49m"
BG_SURFACE_HI = "\x1b[48;2;35;43;62m"
BG_FOCUSED = "\x1b[48;2;27;36;56m"
BG_CURSOR = "\x1b[48;2;34;45;70m"
BG_VISUAL = "\x1b[48;2;45;55;88m"
BG_ACCENT = "\x1b[48;2;56;189;248m"
BG_ACCENT_SOFT = "\x1b[48;2;21;40;56m"
BG_ADD = "\x1b[48;2;18;43;34m"
BG_ADD_WORD = "\x1b[48;2;30;82;58m"
BG_DEL = "\x1b[48;2;52;22;32m"
BG_DEL_WORD = "\x1b[48;2;96;34;50m"
BG_HUNK = "\x1b[48;2;22;31;48m"
BG_COMMENT = "\x1b[48;2;46;36;18m"
BG_AMBER_SOLID = "\x1b[48;2;245;158;11m"
BG_RED_SOFT = "\x1b[48;2;54;22;34m"
BG_GREEN_SOFT = "\x1b[48;2;18;46;37m"

_CONTROLS = re.compile("[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\u2028\u2029]+")
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")
_MAX_DIFF_BYTES = 1536 * 1024
_MAX_DIFF_LINES = 30000
_MAX_UNTRACKED_BYTES = 512 * 1024
_SPLIT_THRESHOLD = 96


def sanitize(text):
    return _CONTROLS.sub(" ", str(text or "").replace("\t", "    "))


def char_width(ch):
    code = ord(ch)
    if code < 32 or (0x7F <= code < 0xA0):
        return 0
    if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    eaw = unicodedata.east_asian_width(ch)
    return 2 if eaw in ("W", "F") else 1


def display_width(text):
    w = 0
    for ch in text:
        w += char_width(ch)
    return w


def truncate(text, max_cols, ellipsis="…"):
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


def slice_cols(text, start_col, max_cols):
    """Slices text horizontally by terminal display columns."""
    if max_cols <= 0:
        return ""
    out = []
    col = 0
    taken = 0
    for ch in text:
        cw = char_width(ch)
        if col + cw <= start_col:
            col += cw
            continue
        if col < start_col:
            # Wide char straddling start_col: pad with space.
            pad = col + cw - start_col
            if taken + pad > max_cols:
                break
            out.append(" " * pad)
            taken += pad
            col += cw
            continue
        if taken + cw > max_cols:
            break
        out.append(ch)
        taken += cw
        col += cw
    return "".join(out)


def pad_cols(text, cols):
    w = display_width(text)
    if w >= cols:
        return truncate(text, cols, ellipsis="")
    return text + (" " * (cols - w))


@dataclass
class FileItem:
    path: str
    status: str  # M, A, D, R, U, ?
    stage: str   # S (staged), U (unstaged), ? (untracked), B (branch)
    ins: int = 0
    dels: int = 0

    @property
    def key(self):
        return (self.stage, self.path)


@dataclass
class DiffLine:
    old_no: int | None
    new_no: int | None
    kind: str  # hunk, ctx, add, del, meta
    text: str
    spans: list = field(default_factory=list)  # [(start_char, end_char)]

    @property
    def anchor_side(self):
        if self.kind == "del":
            return "old"
        return "new"

    @property
    def anchor_line(self):
        if self.kind == "del":
            return self.old_no
        return self.new_no or self.old_no


@dataclass
class SideRow:
    left_no: int | None
    left_kind: str
    left_text: str
    left_spans: list
    right_no: int | None
    right_kind: str
    right_text: str
    right_spans: list
    comment_side: str
    comment_line: int | None
    snippet: str


@dataclass
class ReviewComment:
    file_path: str
    start_line: int  # 0 means file-level comment
    end_line: int
    side: str        # "new", "old", or "file"
    snippet: str
    body: str

    @property
    def key(self):
        return (self.file_path, self.side, self.start_line, self.end_line)

    def location_label(self):
        if self.start_line <= 0 or self.side == "file":
            return f"{self.file_path} (file)"
        prefix = "old:" if self.side == "old" else ""
        if self.end_line > self.start_line:
            return f"{self.file_path}:{prefix}{self.start_line}-{self.end_line}"
        return f"{self.file_path}:{prefix}{self.start_line}"


def run_git(cwd, args, timeout=6.0):
    cmd = ["git", "-c", "core.fsmonitor=false", "--no-optional-locks", "-C", cwd] + list(args)
    try:
        res = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
        return res.returncode, res.stdout, res.stderr
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, b"", str(exc).encode("utf-8", "replace")


def detect_repo_info(cwd, explicit_base=""):
    code, out_b, _ = run_git(cwd, ["rev-parse", "--show-toplevel", "--abbrev-ref", "HEAD"])
    if code != 0:
        return None
    lines = [ln.strip() for ln in out_b.decode("utf-8", "replace").splitlines() if ln.strip()]
    if len(lines) < 2:
        return None
    wt_root = os.path.realpath(lines[0])
    branch = lines[1]
    if branch == "HEAD":
        c2, sha_b, _ = run_git(wt_root, ["rev-parse", "--short", "HEAD"])
        short = sha_b.decode("utf-8", "replace").strip() if c2 == 0 else ""
        branch = f"(detached:{short})" if short else "(detached)"

    base = ""
    if explicit_base:
        c, _, _ = run_git(wt_root, ["rev-parse", "--verify", "--quiet", explicit_base + "^{commit}"])
        if c == 0:
            base = explicit_base
    if not base:
        c, sym_b, _ = run_git(wt_root, ["symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"])
        cands = []
        if c == 0 and sym_b.strip():
            cands.append(sym_b.decode("utf-8", "replace").strip())
        for name in ("origin/main", "main", "origin/master", "master"):
            if name not in cands:
                cands.append(name)
        for cand in cands:
            c2, _, _ = run_git(wt_root, ["rev-parse", "--verify", "--quiet", cand + "^{commit}"])
            if c2 == 0:
                base = cand
                break
    return {"root": wt_root, "name": os.path.basename(wt_root.rstrip("/")) or "repo", "branch": branch, "base": base}


def parse_numstat_z(raw):
    out = {}
    if not raw:
        return out
    parts = raw.split(b"\x00")
    i = 0
    n = len(parts)
    while i < n:
        entry = parts[i]
        i += 1
        if not entry:
            continue
        fields = entry.split(b"\t", 2)
        if len(fields) < 3:
            continue
        ins_b, del_b, path_b = fields
        if path_b == b"":
            if i + 1 < n:
                path_b = parts[i + 1]
                i += 2
            else:
                break
        path = path_b.decode("utf-8", "replace")
        try:
            ins = int(ins_b) if ins_b != b"-" else 0
            dels = int(del_b) if del_b != b"-" else 0
        except ValueError:
            ins, dels = 0, 0
        out[path] = (ins, dels)
    return out


def parse_name_status_z(raw):
    out = []
    if not raw:
        return out
    parts = raw.split(b"\x00")
    i = 0
    n = len(parts)
    while i < n:
        code_b = parts[i]
        i += 1
        if not code_b:
            continue
        code = code_b.decode("utf-8", "replace")
        kind = code[0] if code else "M"
        if kind in ("R", "C"):
            if i + 1 < n:
                out.append((kind, parts[i + 1].decode("utf-8", "replace")))
                i += 2
            else:
                break
        else:
            if i < n:
                out.append((kind, parts[i].decode("utf-8", "replace")))
                i += 1
            else:
                break
    return out


def count_untracked_lines(wt_root, rel_path):
    full = os.path.join(wt_root, rel_path)
    try:
        st = os.lstat(full)
        if not os.path.isfile(full) or os.path.islink(full) or st.st_size == 0 or st.st_size > _MAX_UNTRACKED_BYTES:
            return 0
        with open(full, "rb") as f:
            chunk = f.read(_MAX_UNTRACKED_BYTES)
        if b"\x00" in chunk[:8192]:
            return 0
        return chunk.count(b"\n") + (0 if chunk.endswith(b"\n") else 1)
    except OSError:
        return 0


def list_files_for_modes(wt_root, base):
    """Returns dict: {working: [FileItem], staged: [FileItem], branch: [FileItem], merge_base: str}."""
    _, status_raw, _ = run_git(wt_root, ["status", "--porcelain=v2", "-z"])
    staged_list = []
    unstaged_list = []
    untracked_list = []

    parts = status_raw.split(b"\x00")
    i = 0
    n = len(parts)
    while i < n:
        rec = parts[i]
        i += 1
        if not rec:
            continue
        line = rec.decode("utf-8", "replace")
        if line.startswith("1 "):
            fields = line.split(" ", 8)
            if len(fields) == 9 and len(fields[1]) >= 2:
                xy, path = fields[1], fields[8]
                if xy[0] != ".":
                    staged_list.append((xy[0], path))
                if xy[1] != ".":
                    unstaged_list.append((xy[1], path))
        elif line.startswith("2 "):
            fields = line.split(" ", 9)
            if len(fields) == 10 and len(fields[1]) >= 2:
                xy, path = fields[1], fields[9]
                if xy[0] != ".":
                    staged_list.append((xy[0], path))
                if xy[1] != ".":
                    unstaged_list.append((xy[1], path))
            i += 1
        elif line.startswith("u "):
            fields = line.split(" ", 10)
            if len(fields) == 11:
                unstaged_list.append(("U", fields[10]))
        elif line.startswith("? "):
            untracked_list.append(("?", line[2:]))

    _, u_ns, _ = run_git(wt_root, ["diff", "--no-ext-diff", "--no-textconv", "--numstat", "-z"])
    _, s_ns, _ = run_git(wt_root, ["diff", "--cached", "--no-ext-diff", "--no-textconv", "--numstat", "-z"])
    u_stats = parse_numstat_z(u_ns)
    s_stats = parse_numstat_z(s_ns)

    staged_items = [
        FileItem(path=p, status=st, stage="S", ins=s_stats.get(p, (0, 0))[0], dels=s_stats.get(p, (0, 0))[1])
        for st, p in staged_list
    ]
    unstaged_items = [
        FileItem(path=p, status=st, stage="U", ins=u_stats.get(p, (0, 0))[0], dels=u_stats.get(p, (0, 0))[1])
        for st, p in unstaged_list
    ]
    untracked_items = [
        FileItem(path=p, status="?", stage="?", ins=count_untracked_lines(wt_root, p), dels=0)
        for _, p in untracked_list
    ]
    working_items = staged_items + unstaged_items + untracked_items

    branch_items = []
    merge_base = ""
    if base:
        c_mb, mb_b, _ = run_git(wt_root, ["merge-base", base, "HEAD"])
        if c_mb == 0 and mb_b.strip():
            merge_base = mb_b.decode("utf-8", "replace").strip()
            _, br_ns, _ = run_git(wt_root, ["diff", "--no-ext-diff", "--no-textconv", "--numstat", "-z", merge_base])
            _, br_st, _ = run_git(wt_root, ["diff", "--no-ext-diff", "--no-textconv", "--name-status", "-z", merge_base])
            b_stats = parse_numstat_z(br_ns)
            seen = set()
            for st, p in parse_name_status_z(br_st):
                seen.add(p)
                ins, dels = b_stats.get(p, (0, 0))
                branch_items.append(FileItem(path=p, status=st, stage="B", ins=ins, dels=dels))
            for item in untracked_items:
                if item.path not in seen:
                    branch_items.append(FileItem(path=item.path, status="?", stage="?", ins=item.ins, dels=0))

    return {
        "working": working_items,
        "staged": staged_items,
        "branch": branch_items,
        "merge_base": merge_base,
    }


def compute_word_spans(old_text, new_text):
    """Computes character ranges that differ between a paired removed and added line."""
    if len(old_text) > 400 or len(new_text) > 400:
        return [], []
    sm = difflib.SequenceMatcher(None, old_text, new_text, autojunk=False)
    if sm.ratio() < 0.35:
        return [], []
    old_spans = []
    new_spans = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag in ("replace", "delete") and i2 > i1:
            old_spans.append((i1, i2))
        if tag in ("replace", "insert") and j2 > j1:
            new_spans.append((j1, j2))
    return old_spans, new_spans


def parse_unified_diff(raw_text):
    """Parses unified diff text into DiffLine objects with intra-line word spans."""
    rows = []
    old_no = 0
    new_no = 0
    in_hunk = False
    truncated = False

    lines = raw_text.splitlines()
    if len(lines) > _MAX_DIFF_LINES:
        lines = lines[:_MAX_DIFF_LINES]
        truncated = True

    for ln in lines:
        m = _HUNK_RE.match(ln)
        if m:
            old_no = int(m.group(1))
            new_no = int(m.group(3))
            in_hunk = True
            rows.append(DiffLine(None, None, "hunk", sanitize(ln)))
            continue
        if not in_hunk:
            if ln.startswith("Binary files ") or ln.startswith("GIT binary patch"):
                rows.append(DiffLine(None, None, "meta", sanitize(ln)))
            elif ln.startswith("rename from ") or ln.startswith("rename to "):
                rows.append(DiffLine(None, None, "meta", sanitize(ln)))
            continue
        if ln.startswith("+"):
            rows.append(DiffLine(None, new_no, "add", sanitize(ln[1:])))
            new_no += 1
        elif ln.startswith("-"):
            rows.append(DiffLine(old_no, None, "del", sanitize(ln[1:])))
            old_no += 1
        elif ln.startswith(" "):
            rows.append(DiffLine(old_no, new_no, "ctx", sanitize(ln[1:])))
            old_no += 1
            new_no += 1
        elif ln.startswith("\\"):
            rows.append(DiffLine(None, None, "meta", sanitize(ln)))

    if truncated:
        rows.append(DiffLine(None, None, "meta", f"… Diff truncated at {_MAX_DIFF_LINES} lines"))

    # Pair contiguous del/add blocks for intra-line word highlighting.
    i = 0
    n = len(rows)
    while i < n:
        if rows[i].kind == "del":
            d_start = i
            while i < n and rows[i].kind == "del":
                i += 1
            a_start = i
            while i < n and rows[i].kind == "add":
                i += 1
            d_cnt = a_start - d_start
            a_cnt = i - a_start
            pair_cnt = min(d_cnt, a_cnt)
            for k in range(pair_cnt):
                os_, ns_ = compute_word_spans(rows[d_start + k].text, rows[a_start + k].text)
                rows[d_start + k].spans = os_
                rows[a_start + k].spans = ns_
        else:
            i += 1

    return rows


def load_file_diff(wt_root, item, mode, merge_base=""):
    """Loads DiffLine list for one FileItem."""
    if item.stage == "?":
        full = os.path.join(wt_root, item.path)
        if os.path.isdir(full):
            return [DiffLine(None, None, "meta", f"Untracked directory: {item.path}")]
        try:
            st = os.lstat(full)
            if os.path.islink(full):
                target = os.readlink(full)
                return [DiffLine(None, 1, "add", sanitize(f"symlink -> {target}"))]
            if st.st_size > _MAX_UNTRACKED_BYTES:
                return [DiffLine(None, None, "meta", f"Untracked file ({st.st_size // 1024} KiB), too large for inline preview")]
            with open(full, "rb") as f:
                data = f.read(_MAX_UNTRACKED_BYTES)
            if b"\x00" in data[:8192]:
                return [DiffLine(None, None, "meta", f"Binary untracked file ({st.st_size} bytes)")]
            text = data.decode("utf-8", "replace")
            file_lines = text.splitlines()
            if not file_lines:
                return [DiffLine(None, None, "meta", "Empty new file")]
            rows = [DiffLine(None, None, "hunk", f"@@ -0,0 +1,{len(file_lines)} @@ (untracked file)")]
            for idx, ln in enumerate(file_lines[:_MAX_DIFF_LINES], start=1):
                rows.append(DiffLine(None, idx, "add", sanitize(ln)))
            return rows
        except OSError as exc:
            return [DiffLine(None, None, "meta", f"Cannot read file: {exc}")]

    args = ["diff", "--no-ext-diff", "--no-textconv", "--unified=3"]
    if mode == "staged" or item.stage == "S":
        args.append("--cached")
    elif mode == "branch" and merge_base:
        args.append(merge_base)
    args += ["--", item.path]

    code, out_b, err_b = run_git(wt_root, args, timeout=6.0)
    if code != 0 and not out_b:
        msg = sanitize(err_b.decode("utf-8", "replace").strip()) or "Could not load diff"
        return [DiffLine(None, None, "meta", msg)]
    if len(out_b) > _MAX_DIFF_BYTES:
        out_b = out_b[:_MAX_DIFF_BYTES]
    text = out_b.decode("utf-8", "replace")
    rows = parse_unified_diff(text)
    if not rows:
        return [DiffLine(None, None, "meta", "No textual diff (mode change or empty file)")]
    return rows


def build_side_by_side(diff_lines):
    """Aligns unified DiffLine entries into SideRow pairs."""
    out = []
    i = 0
    n = len(diff_lines)
    while i < n:
        r = diff_lines[i]
        if r.kind in ("hunk", "meta"):
            out.append(SideRow(None, r.kind, r.text, [], None, r.kind, "", [], "new", None, r.text))
            i += 1
        elif r.kind == "ctx":
            out.append(SideRow(r.old_no, "ctx", r.text, [], r.new_no, "ctx", r.text, [], "new", r.new_no, r.text))
            i += 1
        elif r.kind == "del":
            dels = []
            while i < n and diff_lines[i].kind == "del":
                dels.append(diff_lines[i])
                i += 1
            adds = []
            while i < n and diff_lines[i].kind == "add":
                adds.append(diff_lines[i])
                i += 1
            count = max(len(dels), len(adds))
            for k in range(count):
                dl = dels[k] if k < len(dels) else None
                al = adds[k] if k < len(adds) else None
                if al is not None:
                    c_side, c_line, snip = "new", al.new_no, al.text
                else:
                    c_side, c_line, snip = "old", dl.old_no, dl.text
                out.append(
                    SideRow(
                        dl.old_no if dl else None,
                        "del" if dl else "empty",
                        dl.text if dl else "",
                        dl.spans if dl else [],
                        al.new_no if al else None,
                        "add" if al else "empty",
                        al.text if al else "",
                        al.spans if al else [],
                        c_side,
                        c_line,
                        snip,
                    )
                )
        elif r.kind == "add":
            out.append(SideRow(None, "empty", "", [], r.new_no, "add", r.text, r.spans, "new", r.new_no, r.text))
            i += 1
        else:
            i += 1
    return out


def format_review_prompt(comments, branch="", mode="working"):
    """Formats inline review comments as a clean Markdown prompt for an agent."""
    if not comments:
        return ""
    header = "Please address these code review comments"
    if branch:
        header += f" on branch `{branch}`"
    header += ":\n"
    lines = [header]
    for idx, c in enumerate(comments, start=1):
        loc = c.location_label()
        snip = sanitize(c.snippet).strip()
        if snip and c.start_line > 0:
            if len(snip) > 72:
                snip = snip[:71] + "…"
            lines.append(f"{idx}. `{loc}` (`{snip}`):")
        else:
            lines.append(f"{idx}. `{loc}`:")
        lines.append(f"   {c.body.strip()}")
    return "\n".join(lines) + "\n"


def filter_files(items, query):
    q = (query or "").strip().lower()
    if not q:
        return list(items)
    tokens = q.split()
    out = []
    for item in items:
        hay = item.path.lower()
        if all(tok in hay for tok in tokens):
            out.append(item)
    return out


def render_spans(text, spans, base_fg, base_bg, hi_bg, start_col, max_cols):
    """Renders horizontally sliced text with optional intra-line highlight spans."""
    if max_cols <= 0:
        return ""
    if not spans:
        vis = slice_cols(text, start_col, max_cols)
        return base_fg + base_bg + pad_cols(vis, max_cols)

    # Build character-level highlight mask.
    hi = [False] * len(text)
    for s, e in spans:
        for idx in range(max(0, s), min(len(text), e)):
            hi[idx] = True

    parts = []
    col = 0
    taken = 0
    cur_hi = None
    for idx, ch in enumerate(text):
        cw = char_width(ch)
        if col + cw <= start_col:
            col += cw
            continue
        if col < start_col:
            pad = col + cw - start_col
            if taken + pad > max_cols:
                break
            if cur_hi is not False:
                parts.append(base_fg + base_bg)
                cur_hi = False
            parts.append(" " * pad)
            taken += pad
            col += cw
            continue
        if taken + cw > max_cols:
            break
        want_hi = hi[idx]
        if want_hi != cur_hi:
            parts.append(base_fg + (hi_bg if want_hi else base_bg))
            cur_hi = want_hi
        parts.append(ch)
        taken += cw
        col += cw
    if taken < max_cols:
        if cur_hi is not False:
            parts.append(base_fg + base_bg)
        parts.append(" " * (max_cols - taken))
    return "".join(parts)


class DiffReviewApp:
    """Interactive terminal UI for diff navigation, Git actions and inline review comments."""

    def __init__(
        self,
        cwd,
        initial_mode="working",
        initial_file="",
        base="",
        side_by_side=False,
        submit_mode="ask",
        pane_label="",
    ):
        self.cwd = cwd
        self.repo = detect_repo_info(cwd, explicit_base=base)
        self.wt_root = self.repo["root"] if self.repo else cwd
        self.branch = self.repo["branch"] if self.repo else ""
        self.base = self.repo["base"] if self.repo else ""
        self.repo_name = self.repo["name"] if self.repo else os.path.basename(cwd.rstrip("/"))
        self.pane_label = pane_label or self.repo_name

        self.mode = initial_mode if initial_mode in ("working", "staged", "branch") else "working"
        self.side_by_side = side_by_side
        self.submit_mode = submit_mode if submit_mode in ("ask", "submit", "paste") else "ask"
        self.initial_file = initial_file

        self.mode_files = {"working": [], "staged": [], "branch": []}
        self.merge_base = ""
        self.diff_cache = {}
        self.comments: list[ReviewComment] = []

        self.focus = "files"  # "files" or "diff"
        self.show_sidebar = True
        self.file_filter = ""
        self.diff_search = ""
        self.file_idx = 0
        self.file_scroll = 0
        self.diff_cursor = 0
        self.diff_scroll = 0
        self.diff_hscroll = 0
        self.visual_anchor: int | None = None

        self.overlay_mode = None  # None, "input", "confirm", "comments", "help"
        self.input_kind = ""
        self.input_prompt = ""
        self.input_buf = ""
        self.input_pos = 0
        self.input_ctx = None
        self.confirm_prompt = ""
        self.confirm_kind = ""
        self.confirm_ctx = None
        self.comments_idx = 0

        self.status_msg = ""
        self.status_kind = "info"  # info, ok, warn, err
        self.result_payload = None
        self.running = True

        self.cols = 100
        self.rows = 30
        self.hit_regions = []  # [(row, x1, x2, action, arg)]

        self.reload_git(select_path=initial_file, first_load=True)

    def set_status(self, msg, kind="info"):
        self.status_msg = sanitize(msg)
        self.status_kind = kind

    def current_files(self):
        return filter_files(self.mode_files.get(self.mode, []), self.file_filter)

    def current_file(self):
        files = self.current_files()
        if not files:
            return None
        self.file_idx = max(0, min(self.file_idx, len(files) - 1))
        return files[self.file_idx]

    def reload_git(self, select_path="", first_load=False):
        prev = self.current_file()
        want_path = select_path or (prev.path if prev else "")
        want_stage = prev.stage if (prev and not select_path) else ""
        self.diff_cache.clear()
        if not self.repo:
            return
        data = list_files_for_modes(self.wt_root, self.base)
        self.mode_files["working"] = data["working"]
        self.mode_files["staged"] = data["staged"]
        self.mode_files["branch"] = data["branch"]
        self.merge_base = data["merge_base"]

        if select_path and not any(it.path == select_path for it in self.mode_files[self.mode]):
            for alt in ("working", "branch", "staged"):
                if any(it.path == select_path for it in self.mode_files[alt]):
                    self.mode = alt
                    break
        elif first_load and not self.mode_files[self.mode] and self.mode == "working" and self.mode_files["branch"]:
            self.mode = "branch"

        files = self.current_files()
        self.file_idx = 0
        if want_path and files:
            for idx, it in enumerate(files):
                if it.path == want_path and (not want_stage or it.stage == want_stage):
                    self.file_idx = idx
                    break
            else:
                for idx, it in enumerate(files):
                    if it.path == want_path:
                        self.file_idx = idx
                        break
        if select_path and files:
            self.focus = "diff"
        self.diff_cursor = 0
        self.diff_scroll = 0
        self.diff_hscroll = 0
        self.visual_anchor = None

    def get_diff_lines(self, item):
        if item is None:
            return []
        key = (self.mode, item.stage, item.path)
        if key not in self.diff_cache:
            self.diff_cache[key] = load_file_diff(self.wt_root, item, self.mode, self.merge_base)
        return self.diff_cache[key]

    def get_view_rows(self, item):
        lines = self.get_diff_lines(item)
        if self.side_by_side and self.diff_width() >= 76:
            return build_side_by_side(lines), True
        return lines, False

    def sidebar_visible(self):
        if self.cols >= _SPLIT_THRESHOLD:
            return self.show_sidebar
        return self.focus == "files"

    def diff_visible(self):
        if self.cols >= _SPLIT_THRESHOLD:
            return True
        return self.focus == "diff"

    def sidebar_width(self):
        if not self.sidebar_visible():
            return 0
        if self.cols < _SPLIT_THRESHOLD:
            return self.cols
        return max(24, min(36, self.cols // 3))

    def diff_width(self):
        if not self.diff_visible():
            return 0
        sw = self.sidebar_width()
        return self.cols - (sw + 1 if sw > 0 and self.cols >= _SPLIT_THRESHOLD else 0)

    def comments_for_file(self, path):
        return [c for c in self.comments if c.file_path == path]

    def comments_on_anchor(self, path, side, line_no):
        if line_no is None:
            return []
        return [c for c in self.comments if c.file_path == path and c.side == side and c.end_line == line_no]

    def file_level_comments(self, path):
        return [c for c in self.comments if c.file_path == path and (c.start_line <= 0 or c.side == "file")]

    def current_anchor(self):
        item = self.current_file()
        if not item:
            return None
        rows, is_sbs = self.get_view_rows(item)
        if not rows:
            return None
        idx = max(0, min(self.diff_cursor, len(rows) - 1))
        if self.visual_anchor is not None:
            lo = min(self.visual_anchor, idx)
            hi = max(self.visual_anchor, idx)
            nums = []
            side = "new"
            snippet = ""
            for k in range(lo, hi + 1):
                r = rows[k]
                if is_sbs:
                    ln = r.comment_line
                    sd = r.comment_side
                    txt = r.snippet
                else:
                    ln = r.anchor_line
                    sd = r.anchor_side
                    txt = r.text
                if ln is not None:
                    if not nums:
                        side = sd
                        snippet = txt
                    nums.append(ln)
            if nums:
                return (item.path, side, min(nums), max(nums), snippet)
        r = rows[idx]
        if is_sbs:
            if r.comment_line is not None:
                return (item.path, r.comment_side, r.comment_line, r.comment_line, r.snippet)
            return (item.path, "file", 0, 0, "")
        if r.anchor_line is not None:
            return (item.path, r.anchor_side, r.anchor_line, r.anchor_line, r.text)
        return (item.path, "file", 0, 0, "")

    def upsert_comment(self, path, side, start_line, end_line, snippet, body):
        body = body.strip()
        for idx, existing in enumerate(self.comments):
            if existing.key == (path, side, start_line, end_line):
                if not body:
                    self.comments.pop(idx)
                    self.set_status("Removed comment", "info")
                else:
                    existing.body = body
                    self.set_status(f"Updated comment at {existing.location_label()}", "ok")
                return
        if body:
            c = ReviewComment(path, start_line, end_line, side, snippet, body)
            self.comments.append(c)
            self.set_status(f"Added comment at {c.location_label()}", "ok")

    def open_input(self, kind, prompt, initial="", ctx=None):
        self.overlay_mode = "input"
        self.input_kind = kind
        self.input_prompt = prompt
        self.input_buf = initial
        self.input_pos = len(initial)
        self.input_ctx = ctx

    def open_confirm(self, kind, prompt, ctx=None):
        self.overlay_mode = "confirm"
        self.confirm_kind = kind
        self.confirm_prompt = prompt
        self.confirm_ctx = ctx

    def start_send_review(self):
        if not self.comments:
            self.set_status("No review comments yet. Press 'c' on a line to comment.", "warn")
            return
        if self.submit_mode == "submit":
            self.finish_send_review(submit=True)
        elif self.submit_mode == "paste":
            self.finish_send_review(submit=False)
        else:
            self.open_confirm(
                "send_review",
                f"Send {len(self.comments)} comment(s) to {self.pane_label}?  [Enter] Send & submit   [p] Paste only   [Esc] Cancel",
            )

    def finish_send_review(self, submit=True):
        prompt = format_review_prompt(self.comments, branch=self.branch, mode=self.mode)
        self.result_payload = {
            "action": "send_review",
            "submit": bool(submit),
            "count": len(self.comments),
            "prompt": prompt,
        }
        self.running = False

    def stage_or_unstage_current(self):
        item = self.current_file()
        if not item:
            return
        if item.stage == "S" or self.mode == "staged":
            code, _, err = run_git(self.wt_root, ["reset", "HEAD", "--", item.path])
            if code == 0:
                self.set_status(f"Unstaged {item.path}", "ok")
                self.reload_git(select_path=item.path)
            else:
                self.set_status(f"Unstage failed: {err.decode('utf-8', 'replace').strip()}", "err")
        elif item.stage in ("U", "?"):
            code, _, err = run_git(self.wt_root, ["add", "--", item.path])
            if code == 0:
                self.set_status(f"Staged {item.path}", "ok")
                self.reload_git(select_path=item.path)
            else:
                self.set_status(f"Stage failed: {err.decode('utf-8', 'replace').strip()}", "err")
        else:
            self.set_status("Switch to Working or Staged mode (1/2) to stage files", "warn")

    def stage_all(self):
        code, _, err = run_git(self.wt_root, ["add", "-A"])
        if code == 0:
            self.set_status("Staged all changes", "ok")
            self.reload_git()
        else:
            self.set_status(f"Stage all failed: {err.decode('utf-8', 'replace').strip()}", "err")

    def unstage_all(self):
        code, _, err = run_git(self.wt_root, ["reset", "HEAD"])
        if code == 0:
            self.set_status("Unstaged all changes", "ok")
            self.reload_git()
        else:
            self.set_status(f"Unstage all failed: {err.decode('utf-8', 'replace').strip()}", "err")

    def discard_current(self):
        item = self.current_file()
        if not item:
            return
        if item.stage == "U":
            self.open_confirm("discard", f"Discard unstaged changes to {item.path}? [y/N]", ctx=item)
        elif item.stage == "?":
            self.open_confirm("delete_untracked", f"Delete untracked file {item.path}? [y/N]", ctx=item)
        else:
            self.set_status("Only unstaged or untracked files can be discarded", "warn")

    def do_commit(self, msg):
        msg = msg.strip()
        if not msg:
            self.set_status("Commit canceled (empty message)", "warn")
            return
        code, out, err = run_git(self.wt_root, ["commit", "-m", msg], timeout=15.0)
        if code == 0:
            first = sanitize(out.decode("utf-8", "replace").splitlines()[0] if out else "Committed")
            self.set_status(first, "ok")
            self.reload_git()
        else:
            detail = sanitize((err or out).decode("utf-8", "replace").splitlines()[0] if (err or out) else "Commit failed")
            self.set_status(detail, "err")

    def do_push(self):
        self.set_status("Pushing branch…", "info")
        code, out, err = run_git(self.wt_root, ["push", "-u", "origin", "HEAD"], timeout=30.0)
        if code == 0:
            self.set_status("Pushed to origin", "ok")
            self.reload_git()
        else:
            detail = sanitize((err or out).decode("utf-8", "replace").splitlines()[0] if (err or out) else "Push failed")
            self.set_status(f"Push failed: {detail}", "err")

    def select_file_index(self, new_idx):
        files = self.current_files()
        if not files:
            self.file_idx = 0
            return
        new_idx = max(0, min(new_idx, len(files) - 1))
        if new_idx != self.file_idx:
            self.file_idx = new_idx
            self.diff_cursor = 0
            self.diff_scroll = 0
            self.diff_hscroll = 0
            self.visual_anchor = None

    def jump_hunk(self, direction):
        item = self.current_file()
        if not item:
            return
        rows, is_sbs = self.get_view_rows(item)
        if not rows:
            return
        rng = range(self.diff_cursor + 1, len(rows)) if direction > 0 else range(self.diff_cursor - 1, -1, -1)
        for idx in rng:
            kind = rows[idx].left_kind if is_sbs else rows[idx].kind
            if kind == "hunk":
                self.diff_cursor = idx
                self.diff_scroll = max(0, idx - 2)
                return
        self.set_status("No more hunks in this file", "info")

    def jump_search(self, direction):
        if not self.diff_search:
            return
        item = self.current_file()
        if not item:
            return
        rows, is_sbs = self.get_view_rows(item)
        if not rows:
            return
        q = self.diff_search.lower()
        n = len(rows)
        for step in range(1, n + 1):
            idx = (self.diff_cursor + direction * step) % n
            r = rows[idx]
            hay = (r.left_text + " " + r.right_text).lower() if is_sbs else r.text.lower()
            if q in hay:
                self.diff_cursor = idx
                self.diff_scroll = max(0, idx - 4)
                return
        self.set_status(f"Pattern not found: {self.diff_search}", "warn")

    def handle_key(self, ev):
        if ev[0] == "mouse":
            self.handle_mouse(ev[1], ev[2], ev[3])
            return
        key = ev[1]

        if self.overlay_mode == "help":
            if key in ("Escape", "q", "?", "Enter", " "):
                self.overlay_mode = None
            return

        if self.overlay_mode == "comments":
            if key in ("Escape", "q", "L"):
                self.overlay_mode = None
            elif key in ("j", "Down"):
                if self.comments:
                    self.comments_idx = min(len(self.comments) - 1, self.comments_idx + 1)
            elif key in ("k", "Up"):
                if self.comments:
                    self.comments_idx = max(0, self.comments_idx - 1)
            elif key == "d" and self.comments:
                self.comments.pop(self.comments_idx)
                self.comments_idx = max(0, min(self.comments_idx, len(self.comments) - 1))
                if not self.comments:
                    self.overlay_mode = None
            elif key == "Enter" and self.comments:
                c = self.comments[self.comments_idx]
                self.overlay_mode = None
                self.jump_to_comment(c)
            elif key in ("S", "Ctrl+S"):
                self.overlay_mode = None
                self.start_send_review()
            return

        if self.overlay_mode == "confirm":
            if self.confirm_kind == "send_review":
                if key == "Enter":
                    self.overlay_mode = None
                    self.finish_send_review(submit=True)
                elif key in ("p", "P"):
                    self.overlay_mode = None
                    self.finish_send_review(submit=False)
                elif key in ("Escape", "q", "n", "N"):
                    self.overlay_mode = None
            elif self.confirm_kind == "quit_comments":
                if key in ("y", "Y"):
                    self.running = False
                elif key in ("s", "S"):
                    self.overlay_mode = None
                    self.start_send_review()
                elif key in ("Escape", "n", "N"):
                    self.overlay_mode = None
            elif self.confirm_kind == "discard":
                item = self.confirm_ctx
                self.overlay_mode = None
                if key in ("y", "Y") and item:
                    code, _, err = run_git(self.wt_root, ["checkout", "--", item.path])
                    if code == 0:
                        self.set_status(f"Discarded changes to {item.path}", "ok")
                        self.reload_git()
                    else:
                        self.set_status(f"Discard failed: {err.decode('utf-8', 'replace').strip()}", "err")
            elif self.confirm_kind == "delete_untracked":
                item = self.confirm_ctx
                self.overlay_mode = None
                if key in ("y", "Y") and item:
                    full = os.path.realpath(os.path.join(self.wt_root, item.path))
                    if full.startswith(self.wt_root + os.sep) and os.path.isfile(full):
                        try:
                            os.unlink(full)
                            self.set_status(f"Deleted {item.path}", "ok")
                            self.reload_git()
                        except OSError as exc:
                            self.set_status(f"Delete failed: {exc}", "err")
            return

        if self.overlay_mode == "input":
            if key == "Escape":
                self.overlay_mode = None
            elif key == "Enter":
                val = self.input_buf
                kind = self.input_kind
                ctx = self.input_ctx
                self.overlay_mode = None
                if kind == "comment" and ctx:
                    path, side, s_ln, e_ln, snip = ctx
                    self.upsert_comment(path, side, s_ln, e_ln, snip, val)
                    self.visual_anchor = None
                elif kind == "filter":
                    self.file_filter = val.strip()
                    self.file_idx = 0
                    self.file_scroll = 0
                    self.diff_cursor = 0
                    self.diff_scroll = 0
                elif kind == "search":
                    self.diff_search = val.strip()
                    if self.diff_search:
                        self.jump_search(1)
                elif kind == "commit":
                    self.do_commit(val)
            elif key == "Backspace":
                if self.input_pos > 0:
                    self.input_buf = self.input_buf[: self.input_pos - 1] + self.input_buf[self.input_pos :]
                    self.input_pos -= 1
            elif key == "Delete":
                if self.input_pos < len(self.input_buf):
                    self.input_buf = self.input_buf[: self.input_pos] + self.input_buf[self.input_pos + 1 :]
            elif key == "Left":
                self.input_pos = max(0, self.input_pos - 1)
            elif key == "Right":
                self.input_pos = min(len(self.input_buf), self.input_pos + 1)
            elif key in ("Home", "Ctrl+A"):
                self.input_pos = 0
            elif key in ("End", "Ctrl+E"):
                self.input_pos = len(self.input_buf)
            elif key == "Ctrl+U":
                self.input_buf = self.input_buf[self.input_pos :]
                self.input_pos = 0
            elif len(key) == 1 and ord(key) >= 32:
                self.input_buf = self.input_buf[: self.input_pos] + key + self.input_buf[self.input_pos :]
                self.input_pos += 1
            return

        # Normal mode keybindings.
        if key in ("q", "Ctrl+C"):
            if self.comments:
                self.open_confirm(
                    "quit_comments",
                    f"{len(self.comments)} unsent comment(s):  [s] Send to agent   [y] Discard & quit   [Esc] Stay",
                )
            else:
                self.running = False
            return
        if key == "Escape":
            if self.visual_anchor is not None:
                self.visual_anchor = None
                return
            if self.cols < _SPLIT_THRESHOLD and self.focus == "diff":
                self.focus = "files"
                return
            if self.file_filter:
                self.file_filter = ""
                self.file_idx = 0
                return
            if self.comments:
                self.open_confirm(
                    "quit_comments",
                    f"{len(self.comments)} unsent comment(s):  [s] Send to agent   [y] Discard & quit   [Esc] Stay",
                )
            else:
                self.running = False
            return

        if key == "?":
            self.overlay_mode = "help"
            return
        if key == "1":
            self.switch_mode("working")
            return
        if key == "2":
            self.switch_mode("staged")
            return
        if key == "3":
            self.switch_mode("branch")
            return
        if key == "Tab":
            self.focus = "diff" if self.focus == "files" else "files"
            return
        if key == "f":
            if self.cols >= _SPLIT_THRESHOLD:
                self.show_sidebar = not self.show_sidebar
                if not self.show_sidebar:
                    self.focus = "diff"
            else:
                self.focus = "diff" if self.focus == "files" else "files"
            return
        if key == "v":
            self.side_by_side = not self.side_by_side
            self.diff_hscroll = 0
            self.diff_cursor = 0
            self.diff_scroll = 0
            self.visual_anchor = None
            self.set_status("Side-by-side view" if self.side_by_side else "Unified view", "info")
            return
        if key == "r":
            self.reload_git()
            self.set_status("Refreshed Git state", "info")
            return
        if key == "]":
            self.select_file_index(self.file_idx + 1)
            return
        if key == "[":
            self.select_file_index(self.file_idx - 1)
            return
        if key in ("S", "Ctrl+S"):
            self.start_send_review()
            return
        if key == "L":
            if not self.comments:
                self.set_status("No review comments yet", "info")
            else:
                self.comments_idx = min(self.comments_idx, len(self.comments) - 1)
                self.overlay_mode = "comments"
            return
        if key == "s":
            self.stage_or_unstage_current()
            return
        if key == "a":
            self.stage_all()
            return
        if key == "u":
            self.unstage_all()
            return
        if key == "x":
            self.discard_current()
            return
        if key == "K":
            if not self.mode_files.get("staged"):
                self.set_status("Nothing staged to commit. Press 's' or 'a' to stage first.", "warn")
            else:
                self.open_input("commit", "Commit message: ")
            return
        if key == "P":
            self.do_push()
            return
        if key == "R":
            self.result_payload = {"action": "open_pr"}
            self.running = False
            return

        if key == "/":
            if self.focus == "files":
                self.open_input("filter", "Filter files: ", initial=self.file_filter)
            else:
                self.open_input("search", "Search diff: ", initial=self.diff_search)
            return

        if self.focus == "files":
            if key in ("j", "Down"):
                self.select_file_index(self.file_idx + 1)
            elif key in ("k", "Up"):
                self.select_file_index(self.file_idx - 1)
            elif key in ("Enter", "l", "Right"):
                if self.current_file():
                    self.focus = "diff"
            elif key == "g":
                self.select_file_index(0)
            elif key == "G":
                self.select_file_index(max(0, len(self.current_files()) - 1))
            elif key in ("PageDown", "Ctrl+D"):
                self.select_file_index(self.file_idx + max(5, self.rows // 2))
            elif key in ("PageUp", "Ctrl+U"):
                self.select_file_index(self.file_idx - max(5, self.rows // 2))
            elif key == "C":
                item = self.current_file()
                if item:
                    existing = next((c.body for c in self.comments if c.key == (item.path, "file", 0, 0)), "")
                    self.open_input("comment", f"File comment ({item.path}): ", initial=existing, ctx=(item.path, "file", 0, 0, ""))
            return

        # Diff pane navigation and commenting.
        item = self.current_file()
        rows, _ = self.get_view_rows(item) if item else ([], False)
        max_row = max(0, len(rows) - 1)
        page = max(5, (self.rows - 4) // 2)

        if key in ("j", "Down"):
            self.diff_cursor = min(max_row, self.diff_cursor + 1)
        elif key in ("k", "Up"):
            self.diff_cursor = max(0, self.diff_cursor - 1)
        elif key in ("PageDown", "Ctrl+D"):
            self.diff_cursor = min(max_row, self.diff_cursor + page)
        elif key in ("PageUp", "Ctrl+U"):
            self.diff_cursor = max(0, self.diff_cursor - page)
        elif key == "g":
            self.diff_cursor = 0
            self.diff_scroll = 0
        elif key == "G":
            self.diff_cursor = max_row
        elif key in ("l", "Right"):
            self.diff_hscroll += 8
        elif key in ("h", "Left"):
            self.diff_hscroll = max(0, self.diff_hscroll - 8)
        elif key == "0":
            self.diff_hscroll = 0
        elif key == "}":
            self.jump_hunk(1)
        elif key == "{":
            self.jump_hunk(-1)
        elif key == "n":
            if self.diff_search:
                self.jump_search(1)
            else:
                self.jump_hunk(1)
        elif key in ("N", "p"):
            if self.diff_search and key == "N":
                self.jump_search(-1)
            else:
                self.jump_hunk(-1)
        elif key == "V":
            self.visual_anchor = None if self.visual_anchor is not None else self.diff_cursor
        elif key == "c" and item:
            anc = self.current_anchor()
            if anc:
                path, side, s_ln, e_ln, snip = anc
                existing = next((c.body for c in self.comments if c.key == (path, side, s_ln, e_ln)), "")
                loc = f"{path}:{s_ln}" + (f"-{e_ln}" if e_ln > s_ln else "") if s_ln > 0 else f"{path} (file)"
                self.open_input("comment", f"Comment {loc}: ", initial=existing, ctx=anc)
        elif key == "C" and item:
            existing = next((c.body for c in self.comments if c.key == (item.path, "file", 0, 0)), "")
            self.open_input("comment", f"File comment ({item.path}): ", initial=existing, ctx=(item.path, "file", 0, 0, ""))
        elif key == "d" and item:
            anc = self.current_anchor()
            if anc:
                path, side, s_ln, e_ln, _ = anc
                before = len(self.comments)
                self.comments = [
                    c for c in self.comments
                    if not (c.file_path == path and c.side == side and c.start_line <= e_ln and c.end_line >= s_ln)
                ]
                if len(self.comments) < before:
                    self.set_status("Removed comment", "info")

    def switch_mode(self, mode):
        if mode == self.mode:
            return
        self.mode = mode
        self.file_idx = 0
        self.file_scroll = 0
        self.diff_cursor = 0
        self.diff_scroll = 0
        self.diff_hscroll = 0
        self.visual_anchor = None

    def jump_to_comment(self, comment):
        files = self.current_files()
        for idx, it in enumerate(files):
            if it.path == comment.file_path:
                self.file_idx = idx
                self.focus = "diff"
                rows, is_sbs = self.get_view_rows(it)
                for r_idx, r in enumerate(rows):
                    ln = r.comment_line if is_sbs else r.anchor_line
                    sd = r.comment_side if is_sbs else r.anchor_side
                    if ln == comment.start_line and sd == comment.side:
                        self.diff_cursor = r_idx
                        self.diff_scroll = max(0, r_idx - 3)
                        return
                return

    def handle_mouse(self, btn, col, row):
        # Wheel events (64 = wheel up, 65 = wheel down).
        sw = self.sidebar_width()
        in_sidebar = self.sidebar_visible() and col <= sw
        if btn == 64:
            if in_sidebar:
                self.select_file_index(self.file_idx - 3)
            else:
                self.diff_cursor = max(0, self.diff_cursor - 4)
            return
        if btn == 65:
            if in_sidebar:
                self.select_file_index(self.file_idx + 3)
            else:
                item = self.current_file()
                rows, _ = self.get_view_rows(item) if item else ([], False)
                self.diff_cursor = min(max(0, len(rows) - 1), self.diff_cursor + 4)
            return
        if btn != 0:
            return
        for r, x1, x2, action, arg in self.hit_regions:
            if r == row and x1 <= col <= x2:
                if action == "mode":
                    self.switch_mode(arg)
                elif action == "toggle_sbs":
                    self.side_by_side = not self.side_by_side
                elif action == "send_review":
                    self.start_send_review()
                elif action == "file":
                    self.select_file_index(arg)
                    if self.cols < _SPLIT_THRESHOLD:
                        self.focus = "diff"
                elif action == "diff_line":
                    self.focus = "diff"
                    self.diff_cursor = arg
                elif action == "stage_current":
                    self.stage_or_unstage_current()
                elif action == "discard_current":
                    self.discard_current()
                return

    def render(self):
        self.hit_regions = []
        cols = max(20, self.cols)
        rows = max(8, self.rows)
        body_h = rows - 2
        buf = ["\x1b[?2026h\x1b[?25l\x1b[H"]

        # --- Row 1: Top bar ---
        buf.append(self.render_topbar(cols))

        # --- Body rows (rows 2 .. rows-1) ---
        sw = self.sidebar_width()
        dw = self.diff_width()
        sb_lines = self.render_sidebar(sw, body_h) if sw > 0 else []
        df_lines = self.render_diff(dw, body_h, x_offset=(sw + 2 if sw > 0 and cols >= _SPLIT_THRESHOLD else 1)) if dw > 0 else []

        for r_idx in range(body_h):
            buf.append(f"\x1b[{r_idx + 2};1H")
            if sw > 0 and dw > 0:
                sep_fg = FG_ACCENT if self.focus == "diff" else FG_BORDER
                buf.append(sb_lines[r_idx] + sep_fg + BG_MAIN + "│" + df_lines[r_idx])
            elif sw > 0:
                buf.append(sb_lines[r_idx])
            else:
                buf.append(df_lines[r_idx])

        # --- Modal overlays (help or comments list) ---
        if self.overlay_mode == "help":
            buf.append(self.render_help_modal(cols, rows))
        elif self.overlay_mode == "comments":
            buf.append(self.render_comments_modal(cols, rows))

        # --- Bottom row: Status / prompt / key hints ---
        buf.append(f"\x1b[{rows};1H")
        buf.append(self.render_bottombar(cols))
        buf.append(C_RESET + "\x1b[?2026l")
        return "".join(buf)

    def render_topbar(self, cols):
        parts = []
        x = 1

        def push(text, style, action=None, arg=None):
            nonlocal x
            w = display_width(text)
            if x + w - 1 > cols:
                text = truncate(text, max(0, cols - x + 1), ellipsis="")
                w = display_width(text)
            if w <= 0:
                return
            if action:
                self.hit_regions.append((1, x, x + w - 1, action, arg))
            parts.append(style + text)
            x += w

        push(" ⚡ Diff ", C_BOLD + FG_ACCENT + BG_ACCENT_SOFT)
        if self.branch:
            push(" " + truncate(self.branch, 22) + " ", FG_TEXT + BG_BAR)

        w_n = len(self.mode_files["working"])
        s_n = len(self.mode_files["staged"])
        b_n = len(self.mode_files["branch"])
        base_lbl = self.base or "base"
        tabs = [
            ("working", f" 1:Work({w_n}) "),
            ("staged", f" 2:Staged({s_n}) "),
            ("branch", f" 3:{truncate(base_lbl, 12)}({b_n}) "),
        ]
        for tid, lbl in tabs:
            active = tid == self.mode
            style = (C_BOLD + FG_STRONG + BG_SURFACE_HI) if active else (FG_MUTED + BG_BAR)
            push(lbl, style, "mode", tid)

        # Right side pills.
        right_pills = []
        view_lbl = " Split " if self.side_by_side else " Unified "
        right_pills.append((view_lbl, FG_MUTED + BG_SURFACE, "toggle_sbs", None))
        if self.comments:
            c_lbl = f" ✦ {len(self.comments)} Send(S) "
            right_pills.append((c_lbl, C_BOLD + FG_DARK + BG_AMBER_SOLID, "send_review", None))

        right_w = sum(display_width(t) + 1 for t, _, _, _ in right_pills)
        gap = max(0, cols - x + 1 - right_w)
        if gap > 0:
            parts.append(BG_BAR + (" " * gap))
            x += gap
        for text, style, act, arg in right_pills:
            push(" ", BG_BAR)
            push(text, style, act, arg)
        if x <= cols:
            parts.append(BG_BAR + (" " * (cols - x + 1)))
        return "".join(parts)

    def render_sidebar(self, width, height):
        lines = []
        files = self.current_files()
        # Header line inside sidebar.
        hdr_bg = BG_FOCUSED if self.focus == "files" else BG_BAR
        hdr_fg = FG_ACCENT if self.focus == "files" else FG_MUTED
        title = f" FILES ({len(files)})"
        if self.file_filter:
            title += f" /{self.file_filter}"
        lines.append(C_BOLD + hdr_fg + hdr_bg + pad_cols(truncate(title, width), width))

        list_h = max(1, height - 1)
        if not files:
            empty_msg = " No matching files" if self.file_filter else " Working tree clean"
            if self.mode == "branch" and not self.base:
                empty_msg = " No base branch found"
            lines.append(FG_SUBTLE + BG_MAIN + pad_cols(empty_msg, width))
            while len(lines) < height:
                lines.append(BG_MAIN + (" " * width))
            return lines

        # Build visual rows including group section headers.
        vrows = []
        file_to_vrow = {}
        last_group = None
        for idx, item in enumerate(files):
            grp = None
            if self.mode == "working":
                grp = "STAGED" if item.stage == "S" else ("UNTRACKED" if item.stage == "?" else "CHANGES")
            if grp and grp != last_group:
                vrows.append(("hdr", grp))
                last_group = grp
            file_to_vrow[idx] = len(vrows)
            vrows.append(("file", idx, item))

        sel_vrow = file_to_vrow.get(self.file_idx, 0)
        if sel_vrow < self.file_scroll:
            self.file_scroll = max(0, sel_vrow - 1)
        elif sel_vrow >= self.file_scroll + list_h:
            self.file_scroll = sel_vrow - list_h + 1
        max_scroll = max(0, len(vrows) - list_h)
        self.file_scroll = max(0, min(self.file_scroll, max_scroll))

        st_colors = {"M": FG_AMBER, "A": FG_GREEN, "D": FG_RED, "R": FG_ACCENT, "U": FG_RED, "?": FG_PURPLE}
        for screen_i in range(list_h):
            vr_i = self.file_scroll + screen_i
            screen_row = screen_i + 3
            if vr_i >= len(vrows):
                lines.append(BG_MAIN + (" " * width))
                continue
            entry = vrows[vr_i]
            if entry[0] == "hdr":
                label = " " + entry[1]
                lines.append(C_BOLD + FG_SUBTLE + BG_MAIN + pad_cols(truncate(label, width), width))
                continue
            _, idx, item = entry
            selected = idx == self.file_idx
            bg = BG_CURSOR if (selected and self.focus == "files") else (BG_FOCUSED if selected else BG_MAIN)
            rail = (FG_ACCENT + "▎") if selected else (FG_SUBTLE + " ")
            sc = st_colors.get(item.status, FG_TEXT)

            # Right badges: comment count + line stats.
            c_cnt = len(self.comments_for_file(item.path))
            stat_parts = []
            if c_cnt > 0:
                stat_parts.append((f"✦{c_cnt}", FG_AMBER))
            if item.ins > 0:
                stat_parts.append((f"+{item.ins}", FG_GREEN))
            if item.dels > 0:
                stat_parts.append((f"-{item.dels}", FG_RED))
            right_w = sum(display_width(t) + 1 for t, _ in stat_parts)

            name_avail = max(4, width - 4 - right_w - 1)
            base_name = os.path.basename(item.path)
            dir_name = os.path.dirname(item.path)
            shown_name = base_name
            if dir_name and display_width(base_name) + 4 < name_avail:
                rem = name_avail - display_width(base_name) - 1
                shown_name = truncate(dir_name, rem) + "/" + base_name
            shown_name = truncate(shown_name, name_avail)

            row_parts = [
                rail + bg,
                C_BOLD + sc + bg + item.status + " ",
                (C_BOLD + FG_STRONG if selected else FG_TEXT) + bg + shown_name,
            ]
            used = 3 + display_width(shown_name)
            pad = max(1, width - used - right_w)
            row_parts.append(bg + (" " * pad))
            for t, fg in stat_parts:
                row_parts.append(fg + bg + t + " ")
            self.hit_regions.append((screen_row, 1, width, "file", idx))
            lines.append("".join(row_parts))

        return lines

    def render_diff(self, width, height, x_offset=1):
        lines = []
        item = self.current_file()
        if not item:
            hdr = " No file selected"
            lines.append(FG_MUTED + BG_BAR + pad_cols(hdr, width))
            hint = " Switch tabs (1:Work 2:Staged 3:Branch) or press 'r' to refresh"
            lines.append(FG_SUBTLE + BG_MAIN + pad_cols(truncate(hint, width), width))
            while len(lines) < height:
                lines.append(BG_MAIN + (" " * width))
            return lines

        # File header bar inside diff pane.
        stage_lbl = " Unstage(s) " if (item.stage == "S" or self.mode == "staged") else (" Stage(s) " if item.stage in ("U", "?") else "")
        disc_lbl = " Discard(x) " if item.stage in ("U", "?") else ""
        stat_str = f"+{item.ins} -{item.dels}"
        right_w = display_width(stat_str) + 2 + (display_width(stage_lbl) + 1 if stage_lbl else 0) + (display_width(disc_lbl) + 1 if disc_lbl else 0)
        path_avail = max(8, width - right_w - 3)
        hdr_bg = BG_FOCUSED if self.focus == "diff" else BG_BAR
        hdr_parts = [C_BOLD + FG_STRONG + hdr_bg + " " + truncate(item.path, path_avail)]
        used = 1 + display_width(truncate(item.path, path_avail))
        gap = max(1, width - used - right_w)
        hdr_parts.append(hdr_bg + (" " * gap))
        hdr_parts.append(FG_GREEN + hdr_bg + f"+{item.ins} " + FG_RED + hdr_bg + f"-{item.dels} ")
        cur_x = x_offset + used + gap + display_width(stat_str) + 1
        if stage_lbl:
            w_s = display_width(stage_lbl)
            self.hit_regions.append((2, cur_x, cur_x + w_s - 1, "stage_current", None))
            hdr_parts.append(FG_ACCENT + BG_SURFACE + stage_lbl + hdr_bg + " ")
            cur_x += w_s + 1
        if disc_lbl:
            w_d = display_width(disc_lbl)
            self.hit_regions.append((2, cur_x, cur_x + w_d - 1, "discard_current", None))
            hdr_parts.append(FG_RED + BG_RED_SOFT + disc_lbl + hdr_bg + " ")
        lines.append("".join(hdr_parts))

        rows, is_sbs = self.get_view_rows(item)
        if rows:
            self.diff_cursor = max(0, min(self.diff_cursor, len(rows) - 1))
        else:
            self.diff_cursor = 0

        # Build visual display entries (diff rows + inline comment cards).
        vis_entries = []
        for fc in self.file_level_comments(item.path):
            vis_entries.append(("comment", fc, None))

        cursor_vis_idx = 0
        vis_lo = min(self.visual_anchor, self.diff_cursor) if self.visual_anchor is not None else -1
        vis_hi = max(self.visual_anchor, self.diff_cursor) if self.visual_anchor is not None else -1

        for idx, r in enumerate(rows):
            if idx == self.diff_cursor:
                cursor_vis_idx = len(vis_entries)
            vis_entries.append(("row", r, idx))
            c_side = r.comment_side if is_sbs else r.anchor_side
            c_line = r.comment_line if is_sbs else r.anchor_line
            for c in self.comments_on_anchor(item.path, c_side, c_line):
                vis_entries.append(("comment", c, idx))

        view_h = max(1, height - 1)
        if cursor_vis_idx < self.diff_scroll:
            self.diff_scroll = max(0, cursor_vis_idx - 2)
        elif cursor_vis_idx >= self.diff_scroll + view_h:
            self.diff_scroll = cursor_vis_idx - view_h + 3
        max_sc = max(0, len(vis_entries) - view_h)
        self.diff_scroll = max(0, min(self.diff_scroll, max_sc))

        for s_i in range(view_h):
            v_i = self.diff_scroll + s_i
            screen_row = s_i + 3
            if v_i >= len(vis_entries):
                lines.append(BG_MAIN + (" " * width))
                continue
            kind, obj, r_idx = vis_entries[v_i]
            if kind == "comment":
                tag = obj.location_label().split(":", 1)[-1] if ":" in obj.location_label() else "file"
                text = f" ✦ [{tag}] {obj.body}"
                lines.append(C_BOLD + FG_AMBER + BG_COMMENT + pad_cols(truncate(text, width), width))
                continue

            is_cur = (r_idx == self.diff_cursor) and (self.focus == "diff")
            in_vis = vis_lo <= r_idx <= vis_hi if self.visual_anchor is not None else False
            self.hit_regions.append((screen_row, x_offset, x_offset + width - 1, "diff_line", r_idx))
            if is_sbs:
                lines.append(self.render_sbs_row(obj, width, is_cur, in_vis))
            else:
                lines.append(self.render_unified_row(obj, width, is_cur, in_vis))

        return lines

    def render_unified_row(self, r, width, is_cur, in_vis):
        if r.kind == "hunk":
            bg = BG_CURSOR if is_cur else BG_HUNK
            return C_BOLD + FG_ACCENT + bg + pad_cols(truncate(" " + r.text, width), width)
        if r.kind == "meta":
            bg = BG_CURSOR if is_cur else BG_MAIN
            return C_ITALIC + FG_MUTED + bg + pad_cols(truncate(" " + r.text, width), width)

        old_s = f"{r.old_no:4d}" if r.old_no is not None else "    "
        new_s = f"{r.new_no:4d}" if r.new_no is not None else "    "
        sign = "+" if r.kind == "add" else ("-" if r.kind == "del" else " ")
        rail = (FG_ACCENT + "▎") if is_cur else (FG_AMBER + "▎" if in_vis else FG_SUBTLE + " ")

        if in_vis:
            bg, hi_bg = BG_VISUAL, BG_VISUAL
        elif is_cur:
            bg = BG_CURSOR
            hi_bg = BG_ADD_WORD if r.kind == "add" else (BG_DEL_WORD if r.kind == "del" else BG_CURSOR)
        elif r.kind == "add":
            bg, hi_bg = BG_ADD, BG_ADD_WORD
        elif r.kind == "del":
            bg, hi_bg = BG_DEL, BG_DEL_WORD
        else:
            bg, hi_bg = BG_MAIN, BG_MAIN

        fg = FG_GREEN if r.kind == "add" else (FG_RED if r.kind == "del" else FG_TEXT)
        gutter_fg = FG_STRONG if is_cur else FG_SUBTLE
        gutter = f"{rail}{gutter_fg}{bg}{old_s} {new_s} {fg}{sign}"
        code_w = max(1, width - 12)
        code = render_spans(r.text, r.spans, fg, bg, hi_bg, self.diff_hscroll, code_w)
        return gutter + code

    def render_sbs_row(self, r, width, is_cur, in_vis):
        if r.left_kind in ("hunk", "meta"):
            bg = BG_CURSOR if is_cur else (BG_HUNK if r.left_kind == "hunk" else BG_MAIN)
            fg = FG_ACCENT if r.left_kind == "hunk" else FG_MUTED
            return fg + bg + pad_cols(truncate(" " + r.left_text, width), width)

        half = max(10, (width - 1) // 2)
        right_w = width - half - 1

        def side_cell(no, kind, text, spans, w, with_rail):
            num = f"{no:4d} " if no is not None else "     "
            rail = (FG_ACCENT + "▎") if (with_rail and is_cur) else (FG_AMBER + "▎" if (with_rail and in_vis) else (FG_SUBTLE + " " if with_rail else ""))
            rail_w = 1 if with_rail else 0
            if in_vis:
                bg, hi_bg = BG_VISUAL, BG_VISUAL
            elif is_cur:
                bg = BG_CURSOR
                hi_bg = BG_ADD_WORD if kind == "add" else (BG_DEL_WORD if kind == "del" else BG_CURSOR)
            elif kind == "add":
                bg, hi_bg = BG_ADD, BG_ADD_WORD
            elif kind == "del":
                bg, hi_bg = BG_DEL, BG_DEL_WORD
            else:
                bg, hi_bg = BG_MAIN, BG_MAIN
            fg = FG_GREEN if kind == "add" else (FG_RED if kind == "del" else (FG_SUBTLE if kind == "empty" else FG_TEXT))
            cw = max(1, w - 5 - rail_w)
            return rail + FG_SUBTLE + bg + num + render_spans(text, spans, fg, bg, hi_bg, self.diff_hscroll, cw)

        left = side_cell(r.left_no, r.left_kind, r.left_text, r.left_spans, half, True)
        right = side_cell(r.right_no, r.right_kind, r.right_text, r.right_spans, right_w, False)
        return left + FG_BORDER + BG_MAIN + "│" + right

    def render_bottombar(self, cols):
        if self.overlay_mode == "input":
            prefix = " " + self.input_prompt
            avail = max(4, cols - display_width(prefix) - 2)
            shown = self.input_buf
            if display_width(shown) > avail:
                shown = shown[-avail:]
            return C_BOLD + FG_ACCENT + BG_SURFACE_HI + prefix + FG_STRONG + shown + "_" + pad_cols("", max(0, cols - display_width(prefix) - display_width(shown) - 1))

        if self.overlay_mode == "confirm":
            return C_BOLD + FG_DARK + BG_AMBER_SOLID + pad_cols(" " + truncate(self.confirm_prompt, cols - 1), cols)

        if self.status_msg:
            fg = FG_GREEN if self.status_kind == "ok" else (FG_RED if self.status_kind == "err" else (FG_AMBER if self.status_kind == "warn" else FG_ACCENT))
            msg = " " + self.status_msg
            self.status_msg = ""
            return C_BOLD + fg + BG_BAR + pad_cols(truncate(msg, cols), cols)

        if self.visual_anchor is not None:
            hint = " VISUAL RANGE · j/k extend · c comment range · Esc cancel"
            return C_BOLD + FG_AMBER + BG_BAR + pad_cols(truncate(hint, cols), cols)

        if self.focus == "files":
            hint = " j/k File · Enter Diff · / Filter · s Stage · a All · x Discard · K Commit · P Push · S Send Review · ? Help · q Quit"
        else:
            hint = " j/k Line · c Comment · V Range · C File note · {/} Hunk · / Search · v Split · s Stage · S Send Review · L Notes · Tab Files · ? Help"
        return FG_MUTED + BG_BAR + pad_cols(truncate(hint, cols), cols)

    def render_box(self, cols, rows, title, body_lines):
        bw = min(cols - 4, max(44, max((display_width(ln) for ln in body_lines), default=40) + 4))
        bh = min(rows - 4, len(body_lines) + 2)
        x = max(1, (cols - bw) // 2 + 1)
        y = max(2, (rows - bh) // 2 + 1)
        inner = bw - 2
        out = []
        top = "╭─ " + truncate(title, max(4, inner - 4)) + " "
        top += "─" * max(0, inner - display_width(top) + 1) + "╮"
        out.append(f"\x1b[{y};{x}H" + C_BOLD + FG_ACCENT + BG_SURFACE + top)
        for i in range(bh - 2):
            ln = body_lines[i] if i < len(body_lines) else ""
            out.append(f"\x1b[{y + 1 + i};{x}H" + FG_ACCENT + BG_SURFACE + "│" + FG_TEXT + BG_SURFACE + pad_cols(" " + truncate(ln, inner - 2), inner) + FG_ACCENT + BG_SURFACE + "│")
        bot = "╰" + ("─" * inner) + "╯"
        out.append(f"\x1b[{y + bh - 1};{x}H" + FG_ACCENT + BG_SURFACE + bot)
        return "".join(out)

    def render_help_modal(self, cols, rows):
        body = [
            "1 / 2 / 3        Working Tree / Staged / Branch vs Base",
            "Tab / f          Switch Files <-> Diff / Toggle file panel",
            "j/k, ↑/↓, ]/[    Move cursor / Next or previous file",
            "{ / }            Previous / Next hunk",
            "/  and  n / N    Filter files (in list) or search diff",
            "v                Toggle Unified / Side-by-Side view",
            "c / C / V / d    Line comment / File note / Visual range / Delete",
            "L  and  S        List all comments / Send review to agent",
            "s / a / u / x    Stage-unstage / Stage all / Unstage all / Discard",
            "K / P / R        Commit staged / Push branch / Open or create PR",
            "r / q            Refresh Git state / Quit",
        ]
        return self.render_box(cols, rows, "Diff Review Help (Esc to close)", body)

    def render_comments_modal(self, cols, rows):
        body = []
        for idx, c in enumerate(self.comments):
            marker = "▸ " if idx == self.comments_idx else "  "
            body.append(f"{marker}{c.location_label()}: {c.body}")
        if not body:
            body = ["No comments."]
        body.append("")
        body.append("Enter Jump · d Delete · S Send to agent · Esc Close")
        return self.render_box(cols, rows, f"Review Comments ({len(self.comments)})", body)


def read_event(fd):
    """Reads one decoded key or SGR mouse event from raw tty fd."""
    b = os.read(fd, 1)
    if not b:
        return ("key", "q")
    ch = b[0]
    if ch == 0x1B:
        # Check for escape sequence within 25ms.
        r, _, _ = select.select([fd], [], [], 0.025)
        if not r:
            return ("key", "Escape")
        seq = os.read(fd, 32)
        if not seq:
            return ("key", "Escape")
        s = seq.decode("latin1")
        if s.startswith("[<"):
            # SGR mouse: [<btn;col;rowM or m
            while not (s.endswith("M") or s.endswith("m")) and len(s) < 32:
                r2, _, _ = select.select([fd], [], [], 0.01)
                if not r2:
                    break
                s += os.read(fd, 16).decode("latin1")
            m = re.match(r"^\[<(\d+);(\d+);(\d+)([Mm])$", s)
            if m and m.group(4) == "M":
                return ("mouse", int(m.group(1)), int(m.group(2)), int(m.group(3)))
            return ("key", "")
        mapping = {
            "[A": "Up",
            "[B": "Down",
            "[C": "Right",
            "[D": "Left",
            "[H": "Home",
            "[F": "End",
            "[1~": "Home",
            "[4~": "End",
            "[3~": "Delete",
            "[5~": "PageUp",
            "[6~": "PageDown",
            "[Z": "Shift+Tab",
            "OA": "Up",
            "OB": "Down",
            "OC": "Right",
            "OD": "Left",
        }
        return ("key", mapping.get(s, ""))

    if ch in (10, 13):
        return ("key", "Enter")
    if ch == 9:
        return ("key", "Tab")
    if ch in (8, 127):
        return ("key", "Backspace")
    if ch == 1:
        return ("key", "Ctrl+A")
    if ch == 3:
        return ("key", "Ctrl+C")
    if ch == 4:
        return ("key", "Ctrl+D")
    if ch == 5:
        return ("key", "Ctrl+E")
    if ch == 19:
        return ("key", "Ctrl+S")
    if ch == 21:
        return ("key", "Ctrl+U")
    if ch < 32:
        return ("key", "")

    # Decode multi-byte UTF-8 character if needed.
    raw = bytes([ch])
    if ch >= 0xC0:
        need = 1 if ch < 0xE0 else (2 if ch < 0xF0 else 3)
        raw += os.read(fd, need)
    return ("key", raw.decode("utf-8", "replace"))


def encode_result(payload):
    """Encodes a TUI action payload in a header/body wire format for Luau."""
    if not payload:
        return ""
    action = str(payload.get("action") or "")
    lines = [f"ACTION:{action}"]
    if "submit" in payload:
        lines.append("SUBMIT:" + ("1" if payload.get("submit") else "0"))
    if "count" in payload:
        lines.append(f"COUNT:{int(payload.get('count') or 0)}")
    body = str(payload.get("prompt") or "")
    if body:
        lines.append("---")
        lines.append(body)
    return "\n".join(lines)


def write_result(payload):
    result_path = os.environ.get("AFTERGLOW_RESULT", "")
    if not payload or not result_path:
        return
    try:
        with open(result_path, "w", encoding="utf-8") as f:
            f.write(encode_result(payload))
    except OSError:
        pass


def run_tui(app):
    own_fd = True
    try:
        tty_fd = os.open("/dev/tty", os.O_RDWR)
    except OSError:
        tty_fd = sys.stdin.fileno()
        own_fd = False
    old_attrs = termios.tcgetattr(tty_fd)
    resized = [True]

    def on_winch(_signum, _frame):
        resized[0] = True

    def on_term(_signum, _frame):
        app.running = False

    prev_winch = signal.signal(signal.SIGWINCH, on_winch)
    prev_term = signal.signal(signal.SIGTERM, on_term)
    prev_hup = signal.signal(signal.SIGHUP, on_term)

    try:
        tty.setraw(tty_fd)
        os.write(tty_fd, b"\x1b[?1049h\x1b[?25l\x1b[?1000h\x1b[?1006h")
        while app.running:
            if resized[0]:
                try:
                    sz = os.get_terminal_size(tty_fd)
                    app.cols, app.rows = sz.columns, sz.lines
                except OSError:
                    pass
                resized[0] = False
            frame = app.render().encode("utf-8", "replace")
            view = memoryview(frame)
            while view:
                written = os.write(tty_fd, view)
                view = view[written:]
            try:
                r, _, _ = select.select([tty_fd], [], [], 0.25)
            except InterruptedError:
                continue
            if not r:
                continue
            try:
                ev = read_event(tty_fd)
            except OSError:
                break
            if ev[0] == "key" and ev[1] == "":
                continue
            app.handle_key(ev)
    finally:
        try:
            os.write(tty_fd, b"\x1b[?1006l\x1b[?1000l\x1b[?25h\x1b[?1049l\x1b[0m")
        except OSError:
            pass
        try:
            termios.tcsetattr(tty_fd, termios.TCSADRAIN, old_attrs)
        except OSError:
            pass
        if own_fd:
            os.close(tty_fd)
        signal.signal(signal.SIGWINCH, prev_winch)
        signal.signal(signal.SIGTERM, prev_term)
        signal.signal(signal.SIGHUP, prev_hup)

    if app.result_payload:
        write_result(app.result_payload)


def main(argv):
    parser = argparse.ArgumentParser(description="Interactive diff and review TUI for Agent Fleet")
    parser.add_argument("--cwd", default=os.getcwd())
    parser.add_argument("--mode", default="working", choices=("working", "staged", "branch"))
    parser.add_argument("--file", default="")
    parser.add_argument("--base", default="")
    parser.add_argument("--side-by-side", action="store_true")
    parser.add_argument("--submit-mode", default="ask", choices=("ask", "submit", "paste"))
    parser.add_argument("--pane-label", default="")
    args = parser.parse_args(argv)

    app = DiffReviewApp(
        cwd=args.cwd,
        initial_mode=args.mode,
        initial_file=args.file,
        base=args.base,
        side_by_side=args.side_by_side,
        submit_mode=args.submit_mode,
        pane_label=args.pane_label,
    )
    if not app.repo:
        sys.stderr.write("Not inside a Git repository.\n")
        return 1
    run_tui(app)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

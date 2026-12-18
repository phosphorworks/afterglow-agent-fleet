# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Batched local Git, worktree and diff-stat probe for Agent Fleet.

Runs a small, fixed set of local read-only git commands (no network, no
optional locks, no external diff or textconv) and prints compact tab-delimited
records for Luau to parse within its event-handler CPU budget:

    REPO\t<repo_root>\t<repo_name>\t<worktree_root>
    BRANCH\t<branch>\t<base>\t<ahead>\t<behind>\t<upstream>\t<ahead_base>
    STAT\t<ins>\t<del>\t<staged>\t<unstaged>\t<untracked>\t<branch_files>\t<branch_ins>\t<branch_del>
    FILE\t<W|B>\t<S|U|?|B>\t<status>\t<ins>\t<del>\t<path>
    WT\t<path>\t<branch>\t<is_main>\t<is_current>\t<head_short>\t<bare>

Outside a Git repository it prints NOREPO and exits 0.
"""

import argparse
import os
import re
import subprocess
import sys

_CONTROLS = re.compile("[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\u2028\u2029]+")
_MAX_UNTRACKED_BYTES = 512 * 1024
_MAX_FILES_DEFAULT = 150
_MAX_WORKTREES = 64


def clean(text, limit=512):
    out = _CONTROLS.sub(" ", str(text or "")).strip()
    if len(out) > limit:
        out = out[: limit - 1] + "…"
    return out


def run_git(cwd, args, timeout=3.0):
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
    except (OSError, subprocess.SubprocessError):
        return -1, b"", b""


def run_git_text(cwd, args, timeout=3.0):
    code, out, err = run_git(cwd, args, timeout=timeout)
    return code, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def detect_base(cwd, explicit_base):
    if explicit_base:
        code, _, _ = run_git(cwd, ["rev-parse", "--verify", "--quiet", explicit_base + "^{commit}"])
        if code == 0:
            return explicit_base
    code, sym, _ = run_git_text(cwd, ["symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"])
    candidates = []
    if code == 0 and sym.strip():
        candidates.append(sym.strip())
    for name in ("origin/main", "main", "origin/master", "master"):
        if name not in candidates:
            candidates.append(name)
    for cand in candidates:
        c, _, _ = run_git(cwd, ["rev-parse", "--verify", "--quiet", cand + "^{commit}"])
        if c == 0:
            return cand
    return ""


def parse_numstat_z(raw):
    """Parses `git diff --numstat -z` output into {path: (ins, del)}."""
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
            # Rename record with -z: ins\tdel\t\0old\0new\0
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
    """Parses `git diff --name-status -z` into [(status_char, path)]."""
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
                new_path = parts[i + 1].decode("utf-8", "replace")
                out.append((kind, new_path))
                i += 2
            else:
                break
        else:
            if i < n:
                path = parts[i].decode("utf-8", "replace")
                out.append((kind, path))
                i += 1
            else:
                break
    return out


def count_untracked_lines(wt_root, rel_path):
    full = os.path.join(wt_root, rel_path)
    try:
        st = os.lstat(full)
        if not os.path.isfile(full) or os.path.islink(full):
            return 0
        if st.st_size == 0 or st.st_size > _MAX_UNTRACKED_BYTES:
            return 0
        with open(full, "rb") as f:
            chunk = f.read(_MAX_UNTRACKED_BYTES)
        if b"\x00" in chunk[:8192]:
            return 0
        return chunk.count(b"\n") + (0 if chunk.endswith(b"\n") else 1)
    except OSError:
        return 0


def parse_status_v2_z(raw):
    """Parses `git status --porcelain=v2 --branch -z`."""
    meta = {"upstream": "", "ahead": 0, "behind": 0}
    staged = []
    unstaged = []
    untracked = []
    parts = raw.split(b"\x00")
    i = 0
    n = len(parts)
    while i < n:
        rec = parts[i]
        i += 1
        if not rec:
            continue
        line = rec.decode("utf-8", "replace")
        if line.startswith("# "):
            if line.startswith("# branch.upstream "):
                meta["upstream"] = line[len("# branch.upstream ") :].strip()
            elif line.startswith("# branch.ab "):
                m = re.match(r"# branch\.ab \+(\d+) -(\d+)", line)
                if m:
                    meta["ahead"] = int(m.group(1))
                    meta["behind"] = int(m.group(2))
        elif line.startswith("1 "):
            fields = line.split(" ", 8)
            if len(fields) == 9:
                xy = fields[1]
                path = fields[8]
                if len(xy) >= 2:
                    if xy[0] != ".":
                        staged.append((xy[0], path))
                    if xy[1] != ".":
                        unstaged.append((xy[1], path))
        elif line.startswith("2 "):
            fields = line.split(" ", 9)
            if len(fields) == 10:
                xy = fields[1]
                path = fields[9]
                if len(xy) >= 2:
                    if xy[0] != ".":
                        staged.append((xy[0], path))
                    if xy[1] != ".":
                        unstaged.append((xy[1], path))
            # Rename record carries an extra NUL-terminated origPath entry.
            i += 1
        elif line.startswith("u "):
            fields = line.split(" ", 10)
            if len(fields) == 11:
                unstaged.append(("U", fields[10]))
        elif line.startswith("? "):
            untracked.append(("?", line[2:]))
    return meta, staged, unstaged, untracked


def parse_worktrees(raw_text, repo_root, wt_root):
    entries = []
    cur = {}

    def flush():
        if not cur.get("path"):
            return
        p = os.path.realpath(cur["path"])
        branch = cur.get("branch", "")
        if branch.startswith("refs/heads/"):
            branch = branch[len("refs/heads/") :]
        elif cur.get("bare"):
            branch = "(bare)"
        elif cur.get("detached") or not branch:
            short = cur.get("head", "")[:7]
            branch = f"(detached:{short})" if short else "(detached)"
        entries.append(
            {
                "path": cur["path"],
                "real": p,
                "branch": branch,
                "head": cur.get("head", "")[:7],
                "bare": bool(cur.get("bare")),
            }
        )

    for line in raw_text.splitlines():
        if not line.strip():
            flush()
            cur = {}
            continue
        if line.startswith("worktree "):
            cur["path"] = line[len("worktree ") :].strip()
        elif line.startswith("HEAD "):
            cur["head"] = line[len("HEAD ") :].strip()
        elif line.startswith("branch "):
            cur["branch"] = line[len("branch ") :].strip()
        elif line == "bare":
            cur["bare"] = True
        elif line == "detached":
            cur["detached"] = True
    flush()

    real_repo = os.path.realpath(repo_root)
    real_wt = os.path.realpath(wt_root)
    first_non_bare = next((idx for idx, e in enumerate(entries) if not e["bare"]), 0)
    out = []
    for idx, e in enumerate(entries[:_MAX_WORKTREES]):
        is_main = 1 if (e["real"] == real_repo or idx == first_non_bare) else 0
        is_current = 1 if e["real"] == real_wt else 0
        out.append((e["path"], e["branch"], is_main, is_current, e["head"], 1 if e["bare"] else 0))
    return out


def probe(cwd, explicit_base="", max_files=_MAX_FILES_DEFAULT):
    if not cwd or not os.path.isdir(cwd):
        return ["NOREPO"]

    code, top_out, _ = run_git_text(cwd, ["rev-parse", "--show-toplevel", "--git-common-dir", "--abbrev-ref", "HEAD"])
    if code != 0:
        return ["NOREPO"]
    lines = [ln.strip() for ln in top_out.splitlines() if ln.strip()]
    if len(lines) < 3:
        return ["NOREPO"]
    wt_root = os.path.realpath(lines[0])
    common_raw = lines[1]
    common_dir = os.path.realpath(common_raw if os.path.isabs(common_raw) else os.path.join(cwd, common_raw))
    branch = lines[2]

    if os.path.basename(common_dir) == ".git":
        repo_root = os.path.dirname(common_dir)
    else:
        repo_root = common_dir
    repo_name = os.path.basename(repo_root.rstrip("/"))
    if repo_name.endswith(".git") and len(repo_name) > 4:
        repo_name = repo_name[:-4]
    if not repo_name:
        repo_name = os.path.basename(wt_root.rstrip("/")) or "repo"

    if branch == "HEAD":
        c_short, short_out, _ = run_git_text(wt_root, ["rev-parse", "--short", "HEAD"])
        short_sha = short_out.strip() if c_short == 0 else ""
        branch = f"(detached:{short_sha})" if short_sha else "(detached)"

    base = detect_base(wt_root, explicit_base)

    _, status_raw, _ = run_git(wt_root, ["status", "--porcelain=v2", "--branch", "-z"])
    meta, staged, unstaged, untracked = parse_status_v2_z(status_raw)

    _, unstaged_ns_raw, _ = run_git(wt_root, ["diff", "--no-ext-diff", "--no-textconv", "--numstat", "-z"])
    _, staged_ns_raw, _ = run_git(wt_root, ["diff", "--cached", "--no-ext-diff", "--no-textconv", "--numstat", "-z"])
    unstaged_stats = parse_numstat_z(unstaged_ns_raw)
    staged_stats = parse_numstat_z(staged_ns_raw)

    working_rows = []
    total_ins = 0
    total_del = 0

    for status_ch, path in staged:
        ins, dels = staged_stats.get(path, (0, 0))
        total_ins += ins
        total_del += dels
        working_rows.append(("W", "S", status_ch, ins, dels, path))

    for status_ch, path in unstaged:
        ins, dels = unstaged_stats.get(path, (0, 0))
        total_ins += ins
        total_del += dels
        working_rows.append(("W", "U", status_ch, ins, dels, path))

    for _, path in untracked:
        ins = count_untracked_lines(wt_root, path)
        total_ins += ins
        working_rows.append(("W", "?", "?", ins, 0, path))

    # Branch diff against merge-base(base, HEAD), including current working changes.
    branch_rows = []
    branch_ins = 0
    branch_del = 0
    ahead_base = 0
    if base:
        c_cnt, cnt_out, _ = run_git_text(wt_root, ["rev-list", "--count", f"{base}..HEAD"])
        if c_cnt == 0:
            try:
                ahead_base = int(cnt_out.strip())
            except ValueError:
                ahead_base = 0
        c_mb, mb_out, _ = run_git_text(wt_root, ["merge-base", base, "HEAD"])
        if c_mb == 0 and mb_out.strip():
            mb = mb_out.strip()
            _, br_ns_raw, _ = run_git(wt_root, ["diff", "--no-ext-diff", "--no-textconv", "--numstat", "-z", mb])
            _, br_st_raw, _ = run_git(wt_root, ["diff", "--no-ext-diff", "--no-textconv", "--name-status", "-z", mb])
            br_stats = parse_numstat_z(br_ns_raw)
            seen_branch = set()
            for status_ch, path in parse_name_status_z(br_st_raw):
                seen_branch.add(path)
                ins, dels = br_stats.get(path, (0, 0))
                branch_ins += ins
                branch_del += dels
                branch_rows.append(("B", "B", status_ch, ins, dels, path))
            for _, path in untracked:
                if path not in seen_branch:
                    ins = count_untracked_lines(wt_root, path)
                    branch_ins += ins
                    branch_rows.append(("B", "?", "?", ins, 0, path))

    _, wt_text, _ = run_git_text(wt_root, ["worktree", "list", "--porcelain"])
    worktrees = parse_worktrees(wt_text, repo_root, wt_root)

    out = [
        "\t".join(["REPO", clean(repo_root, 1024), clean(repo_name, 128), clean(wt_root, 1024)]),
        "\t".join(
            [
                "BRANCH",
                clean(branch, 128),
                clean(base, 128),
                str(meta["ahead"]),
                str(meta["behind"]),
                clean(meta["upstream"], 128),
                str(ahead_base),
            ]
        ),
        "\t".join(
            [
                "STAT",
                str(total_ins),
                str(total_del),
                str(len(staged)),
                str(len(unstaged)),
                str(len(untracked)),
                str(len(branch_rows)),
                str(branch_ins),
                str(branch_del),
            ]
        ),
    ]
    for scope, stage, status_ch, ins, dels, path in working_rows[:max_files]:
        out.append("\t".join(["FILE", scope, stage, clean(status_ch, 4), str(ins), str(dels), clean(path, 512)]))
    for scope, stage, status_ch, ins, dels, path in branch_rows[:max_files]:
        out.append("\t".join(["FILE", scope, stage, clean(status_ch, 4), str(ins), str(dels), clean(path, 512)]))
    for path, wt_branch, is_main, is_cur, head_short, bare in worktrees:
        out.append(
            "\t".join(
                [
                    "WT",
                    clean(path, 1024),
                    clean(wt_branch, 128),
                    str(is_main),
                    str(is_cur),
                    clean(head_short, 16),
                    str(bare),
                ]
            )
        )
    return out


def main(argv):
    parser = argparse.ArgumentParser(description="Batched Git probe for Agent Fleet")
    parser.add_argument("cwd", help="Directory to inspect")
    parser.add_argument("--base", default="", help="Base branch for branch diff")
    parser.add_argument("--max-files", type=int, default=_MAX_FILES_DEFAULT)
    args = parser.parse_args(argv)
    lines = probe(args.cwd, explicit_base=args.base, max_files=max(1, min(500, args.max_files)))
    sys.stdout.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

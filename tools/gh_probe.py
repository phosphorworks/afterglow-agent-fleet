# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""GitHub PR, CI check status and review feedback helper for Agent Fleet.

Modes:
    gh_probe.py status <cwd> [branch]
    gh_probe.py failed-logs <cwd> [branch] [--check NAME]
    gh_probe.py pr-comments <cwd> [branch]

Uses the user's installed `gh` CLI without touching tokens or running a shell.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys

_CONTROLS = re.compile("[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\u2028\u2029]+")
_RUN_JOB_RE = re.compile(r"/actions/runs/(\d+)(?:/job/(\d+))?")
_MAX_CHECKS = 40
_MAX_PROMPT_CHARS = 7500


def clean(text, limit=256):
    out = _CONTROLS.sub(" ", str(text or "")).strip()
    if len(out) > limit:
        out = out[: limit - 1] + "…"
    return out


def run_gh(cwd, args, timeout=12.0):
    if shutil.which("gh") is None:
        return -2, "", "gh not installed"
    try:
        res = subprocess.run(
            ["gh"] + list(args),
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
        return res.returncode, res.stdout.decode("utf-8", "replace"), res.stderr.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        return -1, "", "gh timed out"
    except OSError as exc:
        return -1, "", str(exc)


def check_bucket(item):
    raw = str(item.get("conclusion") or item.get("state") or item.get("status") or "").upper()
    if raw in ("SUCCESS", "NEUTRAL"):
        return "pass"
    if raw == "SKIPPED":
        return "skip"
    if raw in ("", "QUEUED", "IN_PROGRESS", "PENDING", "EXPECTED", "WAITING", "REQUESTED"):
        return "pending"
    return "fail"


def check_name(item):
    return str(item.get("name") or item.get("context") or "check")


def check_url(item):
    return str(item.get("detailsUrl") or item.get("targetUrl") or "")


def fetch_pr(cwd, branch):
    fields = "number,title,url,state,isDraft,reviewDecision,mergeable,statusCheckRollup,reviews,comments"
    args = ["pr", "view"]
    if branch and not branch.startswith("(") and not branch.startswith("-"):
        args.append(branch)
    args += ["--json", fields]
    code, out, err = run_gh(cwd, args, timeout=12.0)
    if code == -2:
        return None, "NOGH", ""
    if code != 0:
        low = err.lower()
        if "no pull requests found" in low or "could not resolve to a pullrequest" in low:
            return None, "NOPR", ""
        return None, "UNAVAILABLE", clean(err.splitlines()[0] if err else "gh failed", 160)
    try:
        data = json.loads(out)
    except ValueError:
        return None, "UNAVAILABLE", "invalid gh json"
    if not isinstance(data, dict) or not data.get("number"):
        return None, "NOPR", ""
    return data, "OK", ""


def cmd_status(cwd, branch):
    pr, state, reason = fetch_pr(cwd, branch)
    if state != "OK":
        if reason:
            print(f"{state}\t{reason}")
        else:
            print(state)
        return 0

    number = pr.get("number")
    pr_state = str(pr.get("state") or "OPEN").upper()
    draft = 1 if pr.get("isDraft") else 0
    review = str(pr.get("reviewDecision") or "")
    mergeable = str(pr.get("mergeable") or "")
    url = str(pr.get("url") or "")
    title = str(pr.get("title") or "")

    print(
        "\t".join(
            [
                "PR",
                str(number),
                clean(pr_state, 32),
                str(draft),
                clean(review, 32),
                clean(mergeable, 32),
                clean(url, 512),
                clean(title, 200),
            ]
        )
    )

    rollup = pr.get("statusCheckRollup") or []
    counts = {"pass": 0, "fail": 0, "pending": 0, "skip": 0}
    parsed = []
    for item in rollup:
        if not isinstance(item, dict):
            continue
        bucket = check_bucket(item)
        counts[bucket] += 1
        parsed.append((bucket, check_name(item), check_url(item), str(item.get("workflowName") or "")))

    order = {"fail": 0, "pending": 1, "pass": 2, "skip": 3}
    parsed.sort(key=lambda x: (order.get(x[0], 9), x[1].lower()))

    reviews = [r for r in (pr.get("reviews") or []) if isinstance(r, dict) and str(r.get("body") or "").strip()]
    comments = [c for c in (pr.get("comments") or []) if isinstance(c, dict) and str(c.get("body") or "").strip()]
    print(
        "\t".join(
            [
                "COUNTS",
                str(counts["pass"]),
                str(counts["fail"]),
                str(counts["pending"]),
                str(counts["skip"]),
                str(len(reviews)),
                str(len(comments)),
            ]
        )
    )

    for bucket, name, curl, wf in parsed[:_MAX_CHECKS]:
        print("\t".join(["CHK", bucket, clean(name, 128), clean(curl, 512), clean(wf, 64)]))
    return 0


def trim_log_tail(raw_log, max_lines=45, max_chars=2400):
    lines = [ln.rstrip() for ln in raw_log.splitlines() if ln.strip()]
    if not lines:
        return ""
    tail = lines[-max_lines:]
    text = "\n".join(tail)
    if len(text) > max_chars:
        text = "…\n" + text[-max_chars:]
    return text


def cmd_failed_logs(cwd, branch, target_check=""):
    pr, state, reason = fetch_pr(cwd, branch)
    if state != "OK":
        sys.stderr.write((reason or state) + "\n")
        return 1

    rollup = pr.get("statusCheckRollup") or []
    failed = []
    for item in rollup:
        if not isinstance(item, dict):
            continue
        if check_bucket(item) != "fail":
            continue
        name = check_name(item)
        if target_check and name != target_check:
            continue
        failed.append((name, check_url(item), str(item.get("workflowName") or "")))

    if not failed:
        sys.stderr.write("No failing CI checks found on this pull request.\n")
        return 1

    number = pr.get("number")
    title = clean(pr.get("title") or "", 160)
    parts = [f"Please investigate and fix the failing CI check(s) on PR #{number} ({title}):\n"]
    total = len(parts[0])
    fetched_jobs = 0

    for name, url, wf in failed:
        header = f"### Check: {name}" + (f" ({wf})" if wf else "")
        if url:
            header += f"\nURL: {url}"
        block = header + "\n"

        m = _RUN_JOB_RE.search(url)
        if m and fetched_jobs < 3:
            run_id, job_id = m.group(1), m.group(2)
            gh_args = ["run", "view", run_id, "--log-failed"]
            if job_id:
                gh_args = ["run", "view", "--job", job_id, "--log-failed"]
            code, out, _ = run_gh(cwd, gh_args, timeout=20.0)
            if code == 0 and out.strip():
                excerpt = trim_log_tail(out)
                if excerpt:
                    block += "```\n" + excerpt + "\n```\n"
                    fetched_jobs += 1

        if total + len(block) > _MAX_PROMPT_CHARS:
            parts.append("… (additional check output truncated)\n")
            break
        parts.append(block)
        total += len(block)

    sys.stdout.write("\n".join(parts).strip() + "\n")
    return 0


def fetch_unresolved_threads(cwd, number):
    """Fetches unresolved inline review threads via GitHub GraphQL API."""
    code, slug_out, _ = run_gh(cwd, ["repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"], timeout=8.0)
    if code != 0 or "/" not in slug_out.strip():
        return []
    owner, repo = slug_out.strip().split("/", 1)
    query = """
    query($owner: String!, $repo: String!, $number: Int!) {
      repository(owner: $owner, name: $repo) {
        pullRequest(number: $number) {
          reviewThreads(first: 40) {
            nodes {
              isResolved
              isOutdated
              path
              line
              originalLine
              comments(first: 6) {
                nodes {
                  author { login }
                  body
                }
              }
            }
          }
        }
      }
    }
    """
    code, out, _ = run_gh(
        cwd,
        [
            "api",
            "graphql",
            "-f",
            f"query={query}",
            "-f",
            f"owner={owner}",
            "-f",
            f"repo={repo}",
            "-F",
            f"number={int(number)}",
        ],
        timeout=15.0,
    )
    if code != 0:
        return []
    try:
        data = json.loads(out)
        nodes = (
            data.get("data", {})
            .get("repository", {})
            .get("pullRequest", {})
            .get("reviewThreads", {})
            .get("nodes", [])
        )
    except (ValueError, AttributeError):
        return []

    threads = []
    for node in nodes or []:
        if not isinstance(node, dict) or node.get("isResolved"):
            continue
        comments = []
        for c in (node.get("comments", {}) or {}).get("nodes", []) or []:
            if not isinstance(c, dict):
                continue
            body = str(c.get("body") or "").strip()
            if not body:
                continue
            author = str((c.get("author") or {}).get("login") or "reviewer")
            comments.append((author, body))
        if comments:
            threads.append(
                {
                    "path": str(node.get("path") or ""),
                    "line": node.get("line") or node.get("originalLine"),
                    "outdated": bool(node.get("isOutdated")),
                    "comments": comments,
                }
            )
    return threads


def cmd_pr_comments(cwd, branch):
    pr, state, reason = fetch_pr(cwd, branch)
    if state != "OK":
        sys.stderr.write((reason or state) + "\n")
        return 1

    number = pr.get("number")
    title = clean(pr.get("title") or "", 160)
    threads = fetch_unresolved_threads(cwd, number)

    reviews = []
    for r in pr.get("reviews") or []:
        if not isinstance(r, dict):
            continue
        body = str(r.get("body") or "").strip()
        rstate = str(r.get("state") or "")
        if body and rstate in ("CHANGES_REQUESTED", "COMMENTED"):
            author = str((r.get("author") or {}).get("login") or "reviewer")
            reviews.append((author, rstate, body))

    issue_comments = []
    for c in pr.get("comments") or []:
        if not isinstance(c, dict):
            continue
        body = str(c.get("body") or "").strip()
        if body:
            author = str((c.get("author") or {}).get("login") or "reviewer")
            issue_comments.append((author, body))

    if not threads and not reviews and not issue_comments:
        sys.stderr.write("No unresolved PR review comments found.\n")
        return 1

    parts = [f"Please address the following pull request feedback on PR #{number} ({title}):\n"]
    total = len(parts[0])

    for th in threads:
        loc = th["path"]
        if th["line"]:
            loc += f":{th['line']}"
        if th["outdated"]:
            loc += " (outdated)"
        block_lines = [f"- `{loc}`:"]
        for author, body in th["comments"]:
            snippet = body[:800] + ("…" if len(body) > 800 else "")
            block_lines.append(f"  - @{author}: {snippet}")
        block = "\n".join(block_lines) + "\n"
        if total + len(block) > _MAX_PROMPT_CHARS:
            parts.append("… (additional comments truncated)\n")
            break
        parts.append(block)
        total += len(block)

    for author, rstate, body in reviews[-6:]:
        snippet = body[:800] + ("…" if len(body) > 800 else "")
        block = f"- Review ({rstate}) by @{author}: {snippet}\n"
        if total + len(block) > _MAX_PROMPT_CHARS:
            break
        parts.append(block)
        total += len(block)

    if not threads and not reviews:
        for author, body in issue_comments[-6:]:
            snippet = body[:800] + ("…" if len(body) > 800 else "")
            block = f"- Comment by @{author}: {snippet}\n"
            if total + len(block) > _MAX_PROMPT_CHARS:
                break
            parts.append(block)
            total += len(block)

    sys.stdout.write("\n".join(parts).strip() + "\n")
    return 0


def main(argv):
    parser = argparse.ArgumentParser(description="GitHub PR/CI probe for Agent Fleet")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_status = sub.add_parser("status")
    p_status.add_argument("cwd")
    p_status.add_argument("branch", nargs="?", default="")

    p_logs = sub.add_parser("failed-logs")
    p_logs.add_argument("cwd")
    p_logs.add_argument("branch", nargs="?", default="")
    p_logs.add_argument("--check", default="")

    p_comments = sub.add_parser("pr-comments")
    p_comments.add_argument("cwd")
    p_comments.add_argument("branch", nargs="?", default="")

    args = parser.parse_args(argv)
    if not os.path.isdir(args.cwd):
        print("UNAVAILABLE\tdirectory not found")
        return 0 if args.cmd == "status" else 1

    if args.cmd == "status":
        return cmd_status(args.cwd, args.branch)
    if args.cmd == "failed-logs":
        return cmd_failed_logs(args.cwd, args.branch, args.check)
    if args.cmd == "pr-comments":
        return cmd_pr_comments(args.cwd, args.branch)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

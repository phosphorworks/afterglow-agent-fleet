# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""GitHub PR, CI check status and review feedback helper for Agent Fleet.

Modes:
    gh_probe.py status <cwd> [branch]
    gh_probe.py batch-status --targets <json>
    gh_probe.py failed-logs <cwd> [branch] [--check NAME]
    gh_probe.py pr-comments <cwd> [branch]

Uses the user's installed `gh` CLI without touching tokens or running a shell.
Batches PR status queries via `gh api graphql` with safe fallback to `gh pr view`,
and falls back to a headless `GH_CONFIG_DIR` when no live `plasmashell` D-Bus
desktop session is available so keyring prompts never hang.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time

_CONTROLS = re.compile("[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\u2028\u2029]+")
_RUN_JOB_RE = re.compile(r"/actions/runs/(\d+)(?:/job/(\d+))?")
_GH_HTTPS_RE = re.compile(r"^https?://(?:[^/@\s]+@)?github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$")
_GH_SSH_RE = re.compile(r"^(?:ssh://)?git@github\.com[:/]([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$")
_MAX_CHECKS = 40
_MAX_PROMPT_CHARS = 7500
_MAX_BATCH_TARGETS = 32
_GRAPHQL_CHUNK_SIZE = 12
_BATCH_BUDGET_SECONDS = 16.0
_DBUS_PROBE_TIMEOUT = 1.5

_GLOBAL_ERROR_MARKERS = (
    "authentication",
    "bad credentials",
    "not logged",
    "gh auth login",
    "rate limit",
    "abuse detection",
    "timed out",
    "timeout",
    "could not resolve host",
    "no such host",
    "network is unreachable",
    "connection refused",
    "connection reset",
    "tls handshake",
)

_KEYRING_ERROR_MARKERS = (
    "keyring",
    "kwallet",
    "org.freedesktop.secrets",
    "secret service",
    "cannot autolaunch d-bus",
    "failed to unlock",
)

_PLASMASHELL_CACHE = {}


def clean(text, limit=256):
    out = _CONTROLS.sub(" ", str(text or "")).strip()
    if len(out) > limit:
        out = out[: limit - 1] + "…"
    return out


def has_live_plasmashell(env=None):
    """Returns True when a live KDE Plasma session (org.kde.plasmashell) owns D-Bus.

    Uses a read-only NameHasOwner query with a strict timeout and never hangs
    in headless or non-desktop sessions.
    """
    e = os.environ if env is None else env
    override = str(e.get("AFTERGLOW_GH_HEADLESS") or "").strip().lower()
    if override in ("1", "true", "yes"):
        return False
    if override in ("0", "false", "no"):
        return True

    dbus_addr = str(e.get("DBUS_SESSION_BUS_ADDRESS") or "").strip()
    display = str(e.get("WAYLAND_DISPLAY") or e.get("DISPLAY") or "").strip()
    if not dbus_addr or not display:
        return False

    cache_key = (dbus_addr, display, str(e.get("PATH") or ""))
    if cache_key in _PLASMASHELL_CACHE:
        return _PLASMASHELL_CACHE[cache_key]

    path_env = e.get("PATH")
    probe_cmd = None
    busctl_bin = shutil.which("busctl", path=path_env)
    dbus_send_bin = None if busctl_bin else shutil.which("dbus-send", path=path_env)
    gdbus_bin = None if (busctl_bin or dbus_send_bin) else shutil.which("gdbus", path=path_env)
    if busctl_bin:
        probe_cmd = [
            busctl_bin,
            "--user",
            "--timeout=1",
            "call",
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "NameHasOwner",
            "s",
            "org.kde.plasmashell",
        ]
    elif dbus_send_bin:
        probe_cmd = [
            dbus_send_bin,
            "--session",
            "--print-reply",
            "--reply-timeout=1000",
            "--dest=org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus.NameHasOwner",
            "string:org.kde.plasmashell",
        ]
    elif gdbus_bin:
        probe_cmd = [
            gdbus_bin,
            "call",
            "--session",
            "--timeout=1",
            "--dest",
            "org.freedesktop.DBus",
            "--object-path",
            "/org/freedesktop/DBus",
            "--method",
            "org.freedesktop.DBus.NameHasOwner",
            "org.kde.plasmashell",
        ]

    live = False
    if probe_cmd is not None:
        try:
            res = subprocess.run(
                probe_cmd,
                env=dict(e),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=_DBUS_PROBE_TIMEOUT,
                check=False,
            )
            if res.returncode == 0:
                out = res.stdout.decode("utf-8", "replace").lower()
                live = "true" in out
        except (OSError, subprocess.SubprocessError):
            live = False

    _PLASMASHELL_CACHE[cache_key] = live
    return live


def find_headless_gh_config_dir(env=None):
    """Finds an existing headless gh config directory, or ''."""
    e = os.environ if env is None else env
    candidates = []
    explicit = str(e.get("GH_HEADLESS_CONFIG_DIR") or "").strip()
    if explicit:
        candidates.append(explicit)
    xdg_cfg = str(e.get("XDG_CONFIG_HOME") or "").strip()
    if xdg_cfg:
        candidates.append(os.path.join(xdg_cfg, "gh-headless"))
    home = str(e.get("HOME") or "").strip()
    if home:
        candidates.append(os.path.join(home, ".config", "gh-headless"))
    for cand in candidates:
        if os.path.isdir(cand):
            return cand
    return ""


def build_gh_env(env=None, force_headless=False):
    """Builds a non-interactive environment for `gh` with headless GH_CONFIG_DIR fallback."""
    base = dict(os.environ if env is None else env)
    base["GH_PROMPT_DISABLED"] = "1"
    base["GH_NO_UPDATE_NOTIFIER"] = "1"

    has_explicit_auth = bool(base.get("GH_CONFIG_DIR") or base.get("GH_TOKEN") or base.get("GITHUB_TOKEN"))
    if not force_headless and has_explicit_auth:
        return base

    if force_headless or not has_live_plasmashell(base):
        headless_dir = find_headless_gh_config_dir(base)
        if headless_dir:
            base["GH_CONFIG_DIR"] = headless_dir
        # Avoid blocking on an absent/locked KWallet or Secret Service D-Bus backend.
        base.pop("DBUS_SESSION_BUS_ADDRESS", None)
    return base


def _is_keyring_error(stderr):
    low = str(stderr or "").lower()
    return any(marker in low for marker in _KEYRING_ERROR_MARKERS)


def _exec_gh(cwd, args, gh_env, timeout):
    gh_bin = shutil.which("gh", path=gh_env.get("PATH"))
    if gh_bin is None:
        return -2, "", "gh not installed"
    try:
        res = subprocess.run(
            [gh_bin] + list(args),
            cwd=cwd,
            env=gh_env,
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


def run_gh(cwd, args, timeout=12.0, env=None):
    gh_env = build_gh_env(env=env, force_headless=False)
    code, out, err = _exec_gh(cwd, args, gh_env, timeout)
    if code != 0 and _is_keyring_error(err) and not gh_env.get("GH_CONFIG_DIR"):
        if find_headless_gh_config_dir(env):
            retry_env = build_gh_env(env=env, force_headless=True)
            return _exec_gh(cwd, args, retry_env, timeout)
    return code, out, err


def run_local_git(cwd, args, timeout=2.0):
    try:
        res = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "--no-optional-locks", "-C", cwd] + list(args),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
        if res.returncode != 0:
            return ""
        return res.stdout.decode("utf-8", "replace").strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def parse_github_remote(url):
    """Parses a GitHub remote URL into (owner, repo), or None."""
    raw = str(url or "").strip()
    if not raw:
        return None
    m = _GH_HTTPS_RE.match(raw) or _GH_SSH_RE.match(raw)
    if not m:
        return None
    return m.group(1), m.group(2)


def resolve_repo_and_branch(cwd, branch=""):
    """Resolves (owner, repo, branch) locally using git without network calls."""
    if not cwd or not os.path.isdir(cwd):
        return None, None, branch
    slug = None
    remotes = []
    remote_list = run_local_git(cwd, ["remote"])
    if remote_list:
        for rname in remote_list.splitlines():
            rname = rname.strip()
            if not rname:
                continue
            resolved_cfg = run_local_git(cwd, ["config", "--get", f"remote.{rname}.gh-resolved"])
            if resolved_cfg.strip().lower() == "base":
                remotes.insert(0, rname)
    for fallback in ("origin", "upstream"):
        if fallback not in remotes:
            remotes.append(fallback)
    for remote in remotes:
        url = run_local_git(cwd, ["remote", "get-url", remote])
        slug = parse_github_remote(url)
        if slug:
            break
    resolved_branch = str(branch or "").strip()
    if not resolved_branch:
        head = run_local_git(cwd, ["rev-parse", "--abbrev-ref", "HEAD"])
        if head and head != "HEAD":
            resolved_branch = head
    if not slug:
        return None, None, resolved_branch
    return slug[0], slug[1], resolved_branch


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


def _pick_pr_node(nodes):
    valid = [n for n in (nodes or []) if isinstance(n, dict) and n.get("number")]
    if not valid:
        return None
    for node in valid:
        if str(node.get("state") or "").upper() == "OPEN":
            return node
    return valid[0]


def normalize_graphql_pr(node):
    """Converts a GitHub GraphQL pullRequest node into `gh pr view --json` shape."""
    commits = ((node.get("commits") or {}).get("nodes") or [])
    rollup_ctx = []
    if commits and isinstance(commits[0], dict):
        commit = commits[0].get("commit") or {}
        rollup = commit.get("statusCheckRollup") or {}
        rollup_ctx = (rollup.get("contexts") or {}).get("nodes") or []

    checks = []
    for ctx in rollup_ctx:
        if not isinstance(ctx, dict):
            continue
        if "context" in ctx and "name" not in ctx:
            checks.append(
                {
                    "context": ctx.get("context") or "check",
                    "state": ctx.get("state") or "",
                    "targetUrl": ctx.get("targetUrl") or "",
                }
            )
        elif ctx.get("__typename") == "CheckRun" or "name" in ctx:
            suite = ctx.get("checkSuite") or {}
            wf_run = suite.get("workflowRun") or {}
            wf = wf_run.get("workflow") or {}
            checks.append(
                {
                    "name": ctx.get("name") or "check",
                    "status": ctx.get("status") or "",
                    "conclusion": ctx.get("conclusion") or "",
                    "detailsUrl": ctx.get("detailsUrl") or "",
                    "workflowName": wf.get("name") or "",
                }
            )

    reviews = [r for r in ((node.get("reviews") or {}).get("nodes") or []) if isinstance(r, dict)]
    comments = [c for c in ((node.get("comments") or {}).get("nodes") or []) if isinstance(c, dict)]
    out = {
        "number": node.get("number"),
        "title": node.get("title") or "",
        "url": node.get("url") or "",
        "state": node.get("state") or "OPEN",
        "isDraft": bool(node.get("isDraft")),
        "reviewDecision": node.get("reviewDecision") or "",
        "mergeable": node.get("mergeable") or "",
        "statusCheckRollup": checks,
        "reviews": reviews,
        "comments": comments,
    }
    raw_threads = node.get("reviewThreads")
    if isinstance(raw_threads, dict) and isinstance(raw_threads.get("nodes"), list):
        out["reviewThreads"] = raw_threads["nodes"]
    return out


_PR_FIELDS_GQL = """
  number
  title
  url
  state
  isDraft
  reviewDecision
  mergeable
  reviews(last: 20) {
    nodes {
      state
      body
      author { login }
    }
  }
  comments(last: 20) {
    nodes {
      body
      author { login }
    }
  }
  commits(last: 1) {
    nodes {
      commit {
        statusCheckRollup {
          contexts(first: 100) {
            nodes {
              __typename
              ... on CheckRun {
                name
                status
                conclusion
                detailsUrl
                checkSuite { workflowRun { workflow { name } } }
              }
              ... on StatusContext {
                context
                state
                targetUrl
              }
            }
          }
        }
      }
    }
  }
"""

_THREADS_GQL = """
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
"""


def _is_global_error(text):
    low = str(text or "").lower()
    return any(marker in low for marker in _GLOBAL_ERROR_MARKERS)


def fetch_prs_graphql(targets, cwd=None, include_threads=False, timeout=15.0, env=None, meta_out=None):
    """Fetches PR status for multiple (owner, repo, branch) targets in one GraphQL call.

    Returns a dict {key: (pr_dict_or_None, state, reason)} for every target resolved
    cleanly by GraphQL. Any target whose alias failed or returned null is omitted
    so callers can fall back safely without losing the rest of the batch.
    """
    if not targets:
        return {}
    by_repo = {}
    repo_order = []
    for item in targets:
        rk = (item["owner"], item["repo"])
        if rk not in by_repo:
            by_repo[rk] = []
            repo_order.append(rk)
        by_repo[rk].append(item)

    var_decls = []
    gh_args = ["api", "graphql"]
    repo_blocks = []
    alias_map = {}

    pr_fields = _PR_FIELDS_GQL + (_THREADS_GQL if include_threads else "")
    p_idx = 0
    for r_idx, (owner, repo) in enumerate(repo_order):
        r_alias = f"r{r_idx}"
        o_var = f"o{r_idx}"
        r_var = f"r{r_idx}"
        var_decls.extend([f"${o_var}: String!", f"${r_var}: String!"])
        gh_args.extend(["-f", f"{o_var}={owner}", "-f", f"{r_var}={repo}"])
        pr_blocks = []
        for item in by_repo[(owner, repo)]:
            p_alias = f"p{p_idx}"
            b_var = f"b{p_idx}"
            p_idx += 1
            var_decls.append(f"${b_var}: String!")
            gh_args.extend(["-f", f"{b_var}={item['branch']}"])
            alias_map[(r_alias, p_alias)] = item["key"]
            pr_blocks.append(
                f"{p_alias}: pullRequests(headRefName: ${b_var}, first: 5, "
                f"orderBy: {{field: UPDATED_AT, direction: DESC}}) {{ nodes {{ {pr_fields} }} }}"
            )
        repo_blocks.append(f"{r_alias}: repository(owner: ${o_var}, name: ${r_var}) {{\n" + "\n".join(pr_blocks) + "\n}")

    query = "query(" + ", ".join(var_decls) + ") {\n" + "\n".join(repo_blocks) + "\n}"
    gh_args.extend(["-f", f"query={query}"])

    run_cwd = cwd or targets[0].get("cwd") or "."
    code, out, err = run_gh(run_cwd, gh_args, timeout=timeout, env=env)
    if code == -2:
        return {item["key"]: (None, "NOGH", "") for item in targets}
    if code == -1 or (code != 0 and _is_global_error(err)):
        if isinstance(meta_out, dict):
            first_line = err.splitlines()[0] if err else "gh timed out"
            meta_out["global_error"] = clean(first_line, 160)
        return {}
    if not out.strip():
        return {}
    try:
        payload = json.loads(out)
    except ValueError:
        return {}
    if not isinstance(payload, dict):
        return {}
    gql_errors = payload.get("errors") if isinstance(payload.get("errors"), list) else []
    if not isinstance(payload.get("data"), dict):
        if gql_errors and isinstance(meta_out, dict):
            msg = " ".join(str(e.get("message") or "") for e in gql_errors if isinstance(e, dict))
            if _is_global_error(msg):
                meta_out["global_error"] = clean(msg, 160)
        return {}

    errored_repos = set()
    errored_aliases = set()
    for err_item in gql_errors:
        if not isinstance(err_item, dict):
            continue
        path = err_item.get("path")
        if isinstance(path, list) and path:
            first = str(path[0])
            if len(path) == 1:
                errored_repos.add(first)
            else:
                errored_aliases.add((first, str(path[1])))

    data = payload["data"]
    resolved = {}
    for (r_alias, p_alias), key in alias_map.items():
        if r_alias in errored_repos or (r_alias, p_alias) in errored_aliases:
            continue
        repo_obj = data.get(r_alias)
        if not isinstance(repo_obj, dict):
            continue
        pr_conn = repo_obj.get(p_alias)
        if not isinstance(pr_conn, dict) or not isinstance(pr_conn.get("nodes"), list):
            continue
        picked = _pick_pr_node(pr_conn["nodes"])
        if picked is None:
            resolved[key] = (None, "NOPR", "")
        else:
            resolved[key] = (normalize_graphql_pr(picked), "OK", "")
    return resolved


def fetch_pr_view(cwd, branch, env=None, timeout=12.0):
    fields = "number,title,url,state,isDraft,reviewDecision,mergeable,statusCheckRollup,reviews,comments"
    args = ["pr", "view"]
    if branch and not branch.startswith("(") and not branch.startswith("-"):
        args.append(branch)
    args += ["--json", fields]
    code, out, err = run_gh(cwd, args, timeout=timeout, env=env)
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


def fetch_pr(cwd, branch, include_threads=False, env=None):
    owner, repo, resolved_branch = resolve_repo_and_branch(cwd, branch)
    if owner and repo and resolved_branch and not resolved_branch.startswith("(") and not resolved_branch.startswith("-"):
        gql = fetch_prs_graphql(
            [{"key": "single", "cwd": cwd, "owner": owner, "repo": repo, "branch": resolved_branch}],
            cwd=cwd,
            include_threads=include_threads,
            env=env,
        )
        if "single" in gql:
            return gql["single"]
    return fetch_pr_view(cwd, branch, env=env)


def format_status_lines(pr, state, reason):
    if state != "OK":
        return [f"{state}\t{reason}" if reason else state]

    number = pr.get("number")
    pr_state = str(pr.get("state") or "OPEN").upper()
    draft = 1 if pr.get("isDraft") else 0
    review = str(pr.get("reviewDecision") or "")
    mergeable = str(pr.get("mergeable") or "")
    url = str(pr.get("url") or "")
    title = str(pr.get("title") or "")

    lines = [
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
    ]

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
    lines.append(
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
        lines.append("\t".join(["CHK", bucket, clean(name, 128), clean(curl, 512), clean(wf, 64)]))
    return lines


def cmd_status(cwd, branch):
    pr, state, reason = fetch_pr(cwd, branch)
    for line in format_status_lines(pr, state, reason):
        print(line)
    return 0


def cmd_batch_status(raw_targets, env=None):
    try:
        parsed = json.loads(raw_targets) if isinstance(raw_targets, str) else raw_targets
    except ValueError:
        print("UNAVAILABLE\tinvalid targets json")
        return 1
    if not isinstance(parsed, list):
        print("UNAVAILABLE\ttargets must be a JSON list")
        return 1

    items = []
    seen_keys = set()
    for entry in parsed[:_MAX_BATCH_TARGETS]:
        if not isinstance(entry, dict):
            continue
        key = clean(entry.get("key") or "", 512)
        cwd = str(entry.get("cwd") or "")
        branch = str(entry.get("branch") or "").strip()
        if not key or key in seen_keys:
            continue
        seen_keys.add(key)
        items.append({"key": key, "cwd": cwd, "branch": branch})

    results = {}
    gql_targets = []
    for item in items:
        if not item["cwd"] or not os.path.isdir(item["cwd"]):
            results[item["key"]] = (None, "UNAVAILABLE", "directory not found")
            continue
        owner, repo, resolved_branch = resolve_repo_and_branch(item["cwd"], item["branch"])
        if owner and repo and resolved_branch and not resolved_branch.startswith("(") and not resolved_branch.startswith("-"):
            gql_targets.append(
                {
                    "key": item["key"],
                    "cwd": item["cwd"],
                    "branch": resolved_branch,
                    "owner": owner,
                    "repo": repo,
                }
            )

    deadline = time.monotonic() + _BATCH_BUDGET_SECONDS
    nogh = False
    global_error = ""
    for idx in range(0, len(gql_targets), _GRAPHQL_CHUNK_SIZE):
        remaining = deadline - time.monotonic()
        if remaining <= 0.5:
            global_error = "gh batch timed out"
            break
        chunk = gql_targets[idx : idx + _GRAPHQL_CHUNK_SIZE]
        meta = {}
        batch_res = fetch_prs_graphql(
            chunk,
            cwd=chunk[0]["cwd"],
            timeout=min(15.0, remaining),
            env=env,
            meta_out=meta,
        )
        results.update(batch_res)
        if any(st == "NOGH" for _, st, _ in batch_res.values()):
            nogh = True
            break
        if meta.get("global_error"):
            global_error = meta["global_error"]
            break

    # Safe per-item fallback for targets without a GitHub remote or that errored in GraphQL.
    for item in items:
        key = item["key"]
        if key in results:
            continue
        if nogh:
            results[key] = (None, "NOGH", "")
            continue
        if global_error:
            results[key] = (None, "UNAVAILABLE", global_error)
            continue
        remaining = deadline - time.monotonic()
        if remaining <= 0.5:
            results[key] = (None, "UNAVAILABLE", "gh batch timed out")
            continue
        pr, state, reason = fetch_pr_view(item["cwd"], item["branch"], env=env, timeout=min(12.0, remaining))
        results[key] = (pr, state, reason)
        if state == "NOGH":
            nogh = True
        elif state == "UNAVAILABLE" and _is_global_error(reason):
            global_error = reason

    for item in items:
        key = item["key"]
        pr, state, reason = results.get(key, (None, "UNAVAILABLE", "no result"))
        print(f"ITEM\t{key}")
        for line in format_status_lines(pr, state, reason):
            print(line)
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


def _extract_unresolved_threads(nodes):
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


def fetch_unresolved_threads(cwd, number):
    """Fetches unresolved inline review threads via GitHub GraphQL API."""
    owner, repo, _ = resolve_repo_and_branch(cwd)
    if not (owner and repo):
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
    try:
        pr_number = int(number)
    except (TypeError, ValueError):
        return []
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
            f"number={pr_number}",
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
    return _extract_unresolved_threads(nodes)


def cmd_pr_comments(cwd, branch):
    pr, state, reason = fetch_pr(cwd, branch, include_threads=True)
    if state != "OK":
        sys.stderr.write((reason or state) + "\n")
        return 1

    number = pr.get("number")
    title = clean(pr.get("title") or "", 160)
    if "reviewThreads" in pr:
        threads = _extract_unresolved_threads(pr.get("reviewThreads"))
    else:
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

    p_batch = sub.add_parser("batch-status")
    p_batch.add_argument("--targets", required=True, help="JSON list of {key, cwd, branch} objects")

    p_logs = sub.add_parser("failed-logs")
    p_logs.add_argument("cwd")
    p_logs.add_argument("branch", nargs="?", default="")
    p_logs.add_argument("--check", default="")

    p_comments = sub.add_parser("pr-comments")
    p_comments.add_argument("cwd")
    p_comments.add_argument("branch", nargs="?", default="")

    args = parser.parse_args(argv)
    if args.cmd == "batch-status":
        return cmd_batch_status(args.targets)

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

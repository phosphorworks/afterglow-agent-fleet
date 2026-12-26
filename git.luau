-- SPDX-FileCopyrightText: 2026 Phosphor Works Team
-- SPDX-License-Identifier: GPL-3.0-or-later

-- Git, worktree, diff-result and GitHub PR/CI state parsing and actions.
local st = require("state")
local json = require("json")

local M = {}

export type FileEntry = {
    scope: string, -- "W" (working) or "B" (branch vs base)
    stage: string, -- "S" (staged), "U" (unstaged), "?" (untracked), "B" (branch)
    status: string, -- M, A, D, R, U, ?
    ins: number,
    dels: number,
    path: string,
}

export type WorktreeEntry = {
    path: string,
    branch: string,
    is_main: boolean,
    is_current: boolean,
    head: string,
    bare: boolean,
}

export type GitInfo = {
    is_repo: boolean,
    repo_root: string,
    repo_name: string,
    wt_root: string,
    label: string, -- current branch label (compatible with legacy gitCache.label)
    base: string,
    ahead: number,
    behind: number,
    upstream: string,
    ahead_base: number,
    stat: string, -- "+N -M" working stat (compatible with legacy gitCache.stat)
    ins: number,
    dels: number,
    staged: number,
    unstaged: number,
    untracked: number,
    branch_files_count: number,
    branch_ins: number,
    branch_del: number,
    files: { FileEntry },
    branch_files: { FileEntry },
    worktrees: { WorktreeEntry },
    tick: number,
}

export type CheckEntry = {
    bucket: string, -- "fail" | "pending" | "pass" | "skip"
    name: string,
    url: string,
    workflow: string,
}

export type PrInfo = {
    status: string, -- "ok" | "nopr" | "nogh" | "unavailable"
    number: number?,
    state: string,
    draft: boolean,
    review: string,
    mergeable: string,
    url: string,
    title: string,
    pass: number,
    fail: number,
    pending: number,
    skip: number,
    reviews: number,
    comments: number,
    checks: { CheckEntry },
    reason: string,
    tick: number,
}

export type DiffActionResult = {
    action: string,
    submit: boolean,
    count: number,
    prompt: string,
}

local function splitTabs(line: string): { string }
    local fields: { string } = {}
    local start = 1
    local len = #line
    while true do
        local tab = string.find(line, "\t", start, true)
        if not tab then
            table.insert(fields, string.sub(line, start))
            break
        end
        table.insert(fields, string.sub(line, start, tab - 1))
        start = tab + 1
        if start > len + 1 then
            break
        end
    end
    return fields
end

local function num(raw: string?): number
    local n = tonumber(raw or "")
    if not n or n ~= n or n < 0 then
        return 0
    end
    return math.floor(n)
end

function M.formatStat(ins: number, dels: number): string
    if ins > 0 and dels > 0 then
        return "+" .. tostring(ins) .. " -" .. tostring(dels)
    elseif ins > 0 then
        return "+" .. tostring(ins)
    elseif dels > 0 then
        return "-" .. tostring(dels)
    end
    return ""
end

local function cleanPath(p: string?): string
    if type(p) ~= "string" or p == "" then
        return ""
    end
    if p == "/" then
        return "/"
    end
    return (string.gsub(p, "/+$", ""))
end

-- Looks up GitInfo for @p cwd, matching exact cache keys first and then the
-- deepest encompassing worktree root on a directory boundary so subdirectory
-- panes group cleanly and nested worktrees take precedence over parent repos.
function M.lookupByCwd(gitCache: { [string]: GitInfo }?, cwd: string?): GitInfo?
    if not gitCache or type(cwd) ~= "string" or cwd == "" then
        return nil
    end
    local direct = gitCache[cwd]
    if direct then
        return direct
    end
    local cleanCwd = cleanPath(cwd)
    if cleanCwd ~= cwd and gitCache[cleanCwd] then
        return gitCache[cleanCwd]
    end
    local best: GitInfo? = nil
    local bestLen = -1
    for _, info in pairs(gitCache) do
        if info and info.is_repo and info.wt_root ~= "" then
            local wt = cleanPath(info.wt_root)
            local matched = false
            if wt == "/" then
                matched = string.sub(cleanCwd, 1, 1) == "/"
            elseif wt ~= "" then
                matched = cleanCwd == wt or string.sub(cleanCwd, 1, #wt + 1) == wt .. "/"
            end
            if matched then
                if #wt > bestLen or (#wt == bestLen and best ~= nil and (info.tick or 0) > (best.tick or 0)) then
                    best = info
                    bestLen = #wt
                end
            end
        end
    end
    return best
end

function M.emptyGitInfo(tick: number): GitInfo
    return {
        is_repo = false,
        repo_root = "",
        repo_name = "",
        wt_root = "",
        label = "",
        base = "",
        ahead = 0,
        behind = 0,
        upstream = "",
        ahead_base = 0,
        stat = "",
        ins = 0,
        dels = 0,
        staged = 0,
        unstaged = 0,
        untracked = 0,
        branch_files_count = 0,
        branch_ins = 0,
        branch_del = 0,
        files = {},
        branch_files = {},
        worktrees = {},
        tick = tick,
    }
end

function M.parseGitProbe(stdout: string?, tick: number): GitInfo
    local info = M.emptyGitInfo(tick)
    if type(stdout) ~= "string" or stdout == "" then
        return info
    end
    for line in string.gmatch(stdout, "[^\r\n]+") do
        if line == "NOREPO" then
            return M.emptyGitInfo(tick)
        end
        local f = splitTabs(line)
        local tag = f[1]
        if tag == "REPO" then
            info.is_repo = true
            info.repo_root = f[2] or ""
            info.repo_name = st.cleanText(f[3] or "", 64)
            info.wt_root = f[4] or ""
        elseif tag == "BRANCH" then
            info.label = st.cleanText(f[2] or "", 128)
            info.base = st.cleanText(f[3] or "", 128)
            info.ahead = num(f[4])
            info.behind = num(f[5])
            info.upstream = st.cleanText(f[6] or "", 128)
            info.ahead_base = num(f[7])
        elseif tag == "STAT" then
            info.ins = num(f[2])
            info.dels = num(f[3])
            info.staged = num(f[4])
            info.unstaged = num(f[5])
            info.untracked = num(f[6])
            info.branch_files_count = num(f[7])
            info.branch_ins = num(f[8])
            info.branch_del = num(f[9])
            info.stat = M.formatStat(info.ins, info.dels)
        elseif tag == "FILE" and #f >= 7 then
            local entry: FileEntry = {
                scope = f[2],
                stage = f[3],
                status = f[4],
                ins = num(f[5]),
                dels = num(f[6]),
                path = f[7],
            }
            if entry.scope == "B" then
                table.insert(info.branch_files, entry)
            else
                table.insert(info.files, entry)
            end
        elseif tag == "WT" and #f >= 7 then
            table.insert(info.worktrees, {
                path = f[2],
                branch = st.cleanText(f[3], 128),
                is_main = f[4] == "1",
                is_current = f[5] == "1",
                head = st.cleanText(f[6], 16),
                bare = f[7] == "1",
            })
        end
    end
    return info
end

local function emptyPrInfo(tick: number): PrInfo
    return {
        status = "unavailable",
        number = nil,
        state = "",
        draft = false,
        review = "",
        mergeable = "",
        url = "",
        title = "",
        pass = 0,
        fail = 0,
        pending = 0,
        skip = 0,
        reviews = 0,
        comments = 0,
        checks = {},
        reason = "",
        tick = tick,
    }
end

local function applyGhLine(info: PrInfo, line: string): boolean
    local f = splitTabs(line)
    local tag = f[1]
    if tag == "NOGH" then
        info.status = "nogh"
        info.reason = "gh CLI not installed"
        return true
    elseif tag == "NOPR" then
        info.status = "nopr"
        return true
    elseif tag == "UNAVAILABLE" then
        info.status = "unavailable"
        info.reason = st.cleanText(f[2] or "gh unavailable", 128)
        return true
    elseif tag == "PR" then
        info.status = "ok"
        info.number = tonumber(f[2] or "")
        info.state = st.cleanText(f[3] or "OPEN", 24)
        info.draft = f[4] == "1"
        info.review = st.cleanText(f[5] or "", 32)
        info.mergeable = st.cleanText(f[6] or "", 32)
        info.url = f[7] or ""
        info.title = st.cleanText(f[8] or "", 160)
    elseif tag == "COUNTS" then
        info.pass = num(f[2])
        info.fail = num(f[3])
        info.pending = num(f[4])
        info.skip = num(f[5])
        info.reviews = num(f[6])
        info.comments = num(f[7])
    elseif tag == "CHK" and #f >= 4 then
        table.insert(info.checks, {
            bucket = f[2],
            name = st.cleanText(f[3], 96),
            url = f[4] or "",
            workflow = st.cleanText(f[5] or "", 48),
        })
    end
    return false
end

function M.parseGhProbe(stdout: string?, tick: number): PrInfo
    local info = emptyPrInfo(tick)
    if type(stdout) ~= "string" or stdout == "" then
        return info
    end
    for line in string.gmatch(stdout, "[^\r\n]+") do
        if applyGhLine(info, line) then
            return info
        end
    end
    return info
end

-- Parses the multi-item output of `gh_probe.py batch-status`: each item starts
-- with `ITEM\t<key>` followed by standard PR/COUNTS/CHK/NOPR/NOGH/UNAVAILABLE lines.
function M.parseGhBatchProbe(stdout: string?, tick: number): { [string]: PrInfo }
    local out: { [string]: PrInfo } = {}
    if type(stdout) ~= "string" or stdout == "" then
        return out
    end
    local curKey: string? = nil
    local curInfo: PrInfo? = nil
    local curDone = false
    for line in string.gmatch(stdout, "[^\r\n]+") do
        local f = splitTabs(line)
        if f[1] == "ITEM" and f[2] and f[2] ~= "" then
            curKey = f[2]
            curInfo = emptyPrInfo(tick)
            out[curKey] = curInfo
            curDone = false
        elseif curInfo and not curDone then
            curDone = applyGhLine(curInfo, line)
        end
    end
    return out
end

function M.parseDiffResult(raw: string?): DiffActionResult?
    if type(raw) ~= "string" or raw == "" then
        return nil
    end
    local sep = string.find(raw, "\n---\n", 1, true)
    local header = sep and string.sub(raw, 1, sep - 1) or raw
    local body = sep and string.sub(raw, sep + 5) or ""
    body = string.gsub(body, "[\r\n]+$", "")
    local action = string.match(header, "ACTION:([^\r\n]+)")
    if not action or action == "" then
        return nil
    end
    local submit = string.match(header, "SUBMIT:([01])") == "1"
    local count = tonumber(string.match(header, "COUNT:(%d+)") or "") or 0
    return {
        action = action,
        submit = submit,
        count = count,
        prompt = body,
    }
end

function M.gitCommand(cwd: string, args: { string }): { string }
    local command = { "git", "-c", "core.fsmonitor=false", "--no-optional-locks", "-C", cwd }
    for _, a in ipairs(args) do
        table.insert(command, a)
    end
    return command
end

function M.probeEffect(gitProbeScript: string?, cwd: string, diffBase: string?): any
    if gitProbeScript and gitProbeScript ~= "" then
        local argv = { "python3", "-I", gitProbeScript, cwd }
        if diffBase and diffBase ~= "" then
            table.insert(argv, "--base")
            table.insert(argv, diffBase)
        end
        return afterglow.exec("git-probe", argv, { timeout_ms = 4000, max_bytes = 65536 })
    end
    return afterglow.exec("git-branch", M.gitCommand(cwd, { "rev-parse", "--abbrev-ref", "HEAD" }), {
        timeout_ms = 1500,
        max_bytes = 4096,
    })
end

function M.ghStatusEffect(ghProbeScript: string, cwd: string, branch: string?): any
    local argv = { "python3", "-I", ghProbeScript, "status", cwd }
    if branch and branch ~= "" and string.sub(branch, 1, 1) ~= "(" and string.sub(branch, 1, 1) ~= "-" then
        table.insert(argv, branch)
    end
    return afterglow.exec("gh-status", argv, { timeout_ms = 15000, max_bytes = 32768 })
end

function M.ghBatchStatusEffect(
    ghProbeScript: string,
    targets: { { key: string, cwd: string, branch: string } }
): any
    local argv = { "python3", "-I", ghProbeScript, "batch-status", "--targets", json.encode(targets) }
    return afterglow.exec("gh-batch", argv, { timeout_ms = 20000, max_bytes = 262144 })
end

local function execMessage(err: any?, res: any?, fallback: string): string
    local stderr = res and res.data and res.data.stderr
    if type(stderr) == "string" then
        local first = string.match(stderr, "^%s*([^\r\n]+)")
        if first and first ~= "" then
            return st.cleanText(first, 240)
        end
    end
    local stdout = res and res.data and res.data.stdout
    if type(stdout) == "string" then
        local first = string.match(stdout, "^%s*([^\r\n]+)")
        if first and first ~= "" then
            return st.cleanText(first, 240)
        end
    end
    return (err and err.message) or fallback
end

function M.runGitAction(cwd: string, name: string, args: { string }, timeoutMs: number?): (boolean, string)
    local data, err, res = afterglow.await(afterglow.exec(name, M.gitCommand(cwd, args), {
        timeout_ms = timeoutMs or 15000,
        max_bytes = 16384,
    }))
    if err or not data then
        return false, execMessage(err, res, "git command failed")
    end
    local first = string.match(data.stdout or "", "^%s*([^\r\n]+)")
    return true, st.cleanText(first or "ok", 200)
end

function M.stageFile(cwd: string, path: string): (boolean, string)
    return M.runGitAction(cwd, "git-stage", { "add", "--", path }, 8000)
end

function M.unstageFile(cwd: string, path: string): (boolean, string)
    return M.runGitAction(cwd, "git-unstage", { "reset", "HEAD", "--", path }, 8000)
end

function M.stageAll(cwd: string): (boolean, string)
    return M.runGitAction(cwd, "git-stage-all", { "add", "-A" }, 10000)
end

function M.unstageAll(cwd: string): (boolean, string)
    return M.runGitAction(cwd, "git-unstage-all", { "reset", "HEAD" }, 10000)
end

function M.discardFile(pane: any, cwd: string, path: string, isUntracked: boolean): (boolean, string?)
    local verb = isUntracked and "Delete untracked file " or "Discard unstaged changes to "
    local choice = afterglow.await(afterglow.select(pane, verb .. st.truncate(path, 56) .. "?", {
        { id = "yes", title = isUntracked and "Delete file" or "Discard changes" },
        { id = "no", title = "Cancel" },
    }))
    if not choice or choice.id ~= "yes" then
        return false, nil
    end
    if isUntracked then
        return M.runGitAction(cwd, "git-clean-file", { "clean", "-f", "--", path }, 8000)
    end
    return M.runGitAction(cwd, "git-discard", { "checkout", "--", path }, 8000)
end

function M.commitPrompt(pane: any, cwd: string): (boolean, string?)
    local answer = afterglow.await(afterglow.prompt(pane, "Commit message (staged changes)", ""))
    local msg = answer and type(answer.text) == "string" and (string.match(answer.text, "^%s*(.-)%s*$") or "") or ""
    if msg == "" then
        return false, nil
    end
    return M.runGitAction(cwd, "git-commit", { "commit", "-m", msg }, 15000)
end

function M.pushBranch(cwd: string): (boolean, string)
    return M.runGitAction(cwd, "git-push", { "push", "-u", "origin", "HEAD" }, 30000)
end

function M.openOrCreatePr(pane: any, cwd: string, prInfo: PrInfo?): ({ any }, boolean)
    if prInfo and prInfo.status == "ok" and prInfo.url ~= "" then
        return { afterglow.open_url(prInfo.url) }, false
    end
    local titleRes = afterglow.await(afterglow.prompt(pane, "Pull request title (leave blank for git fill)", ""))
    if not titleRes then
        return {}, false
    end
    local title = type(titleRes.text) == "string" and (string.match(titleRes.text, "^%s*(.-)%s*$") or "") or ""
    local argv = { "gh", "pr", "create" }
    if title ~= "" then
        table.insert(argv, "--title")
        table.insert(argv, title)
        table.insert(argv, "--fill-verbose")
    else
        table.insert(argv, "--fill")
    end
    local data, err, res = afterglow.await(afterglow.exec("gh-pr-create", argv, {
        cwd = cwd,
        timeout_ms = 30000,
        max_bytes = 16384,
    }))
    if err or not data then
        return { afterglow.notify("Agent Fleet", "Could not create PR: " .. execMessage(err, res, "gh pr create failed"), pane) }, false
    end
    local url = string.match(data.stdout or "", "https://%S+")
    if url then
        return {
            afterglow.notify("Agent Fleet", "Created PR: " .. url, pane),
            afterglow.open_url(url),
        }, true
    end
    return { afterglow.notify("Agent Fleet", "Created pull request", pane) }, true
end

-- Runs gh_probe.py failed-logs or pr-comments and delivers the formatted prompt
-- straight into @p pane (asking whether to submit or paste only).
function M.sendGhFeedbackToPane(
    pane: any,
    ghProbeScript: string?,
    kind: string, -- "failed-logs" | "pr-comments"
    cwd: string,
    branch: string?,
    checkName: string?,
    submitMode: string?
): ({ any }, string?)
    if not ghProbeScript or ghProbeScript == "" then
        return {}, "GitHub helper script is not available"
    end
    local argv = { "python3", "-I", ghProbeScript, kind, cwd }
    if branch and branch ~= "" and string.sub(branch, 1, 1) ~= "(" and string.sub(branch, 1, 1) ~= "-" then
        table.insert(argv, branch)
    end
    if kind == "failed-logs" and checkName and checkName ~= "" then
        table.insert(argv, "--check")
        table.insert(argv, checkName)
    end
    local data, err, res = afterglow.await(afterglow.exec("gh-feedback", argv, {
        timeout_ms = 25000,
        max_bytes = 32768,
    }))
    if err or not data or (data.stdout or "") == "" then
        return {}, execMessage(err, res, kind == "failed-logs" and "No failing CI logs found" or "No PR comments found")
    end
    local promptText = string.gsub(data.stdout, "[\r\n]+$", "")
    local submit = true
    if submitMode == "paste" then
        submit = false
    elseif submitMode ~= "submit" then
        local title = kind == "failed-logs" and "Send failing CI logs to agent?" or "Send PR review comments to agent?"
        local choice = afterglow.await(afterglow.select(pane, title, {
            { id = "submit", title = "Send & submit (Enter)" },
            { id = "paste", title = "Paste into input only" },
            { id = "cancel", title = "Cancel" },
        }))
        if not choice or choice.id == "cancel" then
            return {}, nil
        end
        submit = choice.id == "submit"
    end
    local fresh = (res and res.terminal) or nil
    if fresh and not afterglow.panes(fresh, "pane", pane)[1] then
        return {}, "The target pane closed"
    end
    local payload = submit and (promptText .. "\n") or promptText
    return {
        afterglow.focus(pane),
        afterglow.send_text(pane, payload),
        afterglow.notify(
            "Agent Fleet",
            kind == "failed-logs" and "Sent failing CI logs to agent" or "Sent PR comments to agent",
            pane
        ),
    }, nil
end

function M.prBadge(pr: PrInfo?): (string, string)
    if not pr or pr.status ~= "ok" or not pr.number then
        return "", ""
    end
    local tag = "#" .. tostring(pr.number)
    if pr.fail > 0 then
        return tag .. " ✕" .. tostring(pr.fail), "error"
    elseif pr.pending > 0 then
        return tag .. " ●", "working"
    elseif pr.mergeable == "CONFLICTING" then
        return tag .. " !", "blocked"
    elseif pr.state == "MERGED" then
        return tag .. " merged", "done"
    elseif pr.pass > 0 then
        return tag .. " ✓", "done"
    elseif pr.draft then
        return tag .. " draft", "idle"
    end
    return tag, "done"
end

return M

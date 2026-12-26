-- SPDX-FileCopyrightText: 2026 Phosphor Works Team
-- SPDX-License-Identifier: GPL-3.0-or-later

-- Git worktree lifecycle management: list, create from base branch, reuse
-- existing worktrees, run optional setup commands, and safely remove worktrees.
local st = require("state")
local gitMod = require("git")

local M = {}

function M.sanitizeBranchPath(raw: string): string
    local clean = string.gsub(raw, "[^A-Za-z0-9_%-]+", "-")
    clean = string.gsub(clean, "^%-+", "")
    clean = string.gsub(clean, "%-+$", "")
    if clean == "" then
        return "worktree"
    end
    return string.sub(clean, 1, 48)
end

local function trim(s: string?): string
    return string.match(s or "", "^%s*(.-)%s*$") or ""
end

-- Resolves "." and ".." path segments and removes trailing slashes.
function M.normalizePath(path: string?): string
    if type(path) ~= "string" or path == "" then
        return ""
    end
    local isAbs = string.sub(path, 1, 1) == "/"
    local parts: { string } = {}
    for seg in string.gmatch(path, "[^/]+") do
        if seg == "." then
            -- skip
        elseif seg == ".." then
            if #parts > 0 and parts[#parts] ~= ".." then
                table.remove(parts)
            elseif not isAbs then
                table.insert(parts, "..")
            end
        else
            table.insert(parts, seg)
        end
    end
    local joined = table.concat(parts, "/")
    if isAbs then
        return "/" .. joined
    end
    return joined
end

-- Whether @p candidate equals @p root or lies inside @p root on a directory boundary.
function M.pathContains(root: string, candidate: string): boolean
    local cleanRoot = M.normalizePath(root)
    local cleanCand = M.normalizePath(candidate)
    if cleanRoot == "" or cleanCand == "" then
        return false
    end
    if cleanCand == cleanRoot then
        return true
    end
    if cleanRoot == "/" then
        return string.sub(cleanCand, 1, 1) == "/"
    end
    local prefix = cleanRoot .. "/"
    return string.sub(cleanCand, 1, #prefix) == prefix
end

-- Returns the deepest (most specific) non-bare worktree whose path encompasses @p cwd.
-- Nested worktrees (such as repo/.worktrees/feat) always take precedence over the main checkout.
function M.enclosingWorktree(cwd: string?, worktrees: { gitMod.WorktreeEntry }?): gitMod.WorktreeEntry?
    local cleanCwd = M.normalizePath(cwd)
    if cleanCwd == "" or type(worktrees) ~= "table" then
        return nil
    end
    local best: gitMod.WorktreeEntry? = nil
    local bestLen = -1
    for _, wt in ipairs(worktrees) do
        if not wt.bare and type(wt.path) == "string" and wt.path ~= "" then
            local cleanWt = M.normalizePath(wt.path)
            if M.pathContains(cleanWt, cleanCwd) and #cleanWt > bestLen then
                best = wt
                bestLen = #cleanWt
            end
        end
    end
    return best
end

local function gitError(err: any?, res: any?): string
    local stderr = res and res.data and res.data.stderr
    if type(stderr) == "string" then
        local line = trim(stderr)
        if line ~= "" then
            return st.cleanText(line, 400)
        end
    end
    return (err and err.message) or "git failed"
end

local function runGit(name: string, cwd: string, args: { string }, timeoutMs: number?): (any?, string?)
    local data, err, res = afterglow.await(afterglow.exec(name, gitMod.gitCommand(cwd, args), {
        timeout_ms = timeoutMs or 5000,
        max_bytes = 32768,
    }))
    if err or not data then
        return nil, gitError(err, res)
    end
    return data, nil
end

-- Resolves the main repository root (even when @p cwd is inside a linked
-- worktree) so new worktrees are created as siblings instead of nested.
function M.repoRoot(cwd: string): (string?, string?)
    local data, err = runGit("wt-root", cwd, { "rev-parse", "--show-toplevel", "--git-common-dir" }, 3000)
    if not data then
        return nil, err
    end
    local lines = {}
    for ln in string.gmatch(data.stdout or "", "[^\r\n]+") do
        local t = trim(ln)
        if t ~= "" then
            table.insert(lines, t)
        end
    end
    local top = lines[1] and M.normalizePath(lines[1]) or nil
    local common = lines[2]
    if not top or top == "" then
        return nil, "Not inside a Git repository"
    end
    if not common or common == "" or common == ".git" then
        return top, nil
    end
    -- Resolve relative common dir (such as "../.git" from a subdirectory) and strip trailing /.git.
    local absCommon = common
    if string.sub(absCommon, 1, 1) ~= "/" then
        absCommon = cwd .. "/" .. absCommon
    end
    absCommon = M.normalizePath(absCommon)
    local stripped = string.match(absCommon, "^(.-)/%.git/?$")
    if stripped and stripped ~= "" then
        return stripped, nil
    end
    return top, nil
end

-- Resolves the parent folder where new worktrees live.
function M.worktreeBaseDir(repoRoot: string, configuredDir: string?, homeDir: string?): string
    local dir = trim(configuredDir)
    if dir == "" then
        dir = ".worktrees"
    end
    if string.sub(dir, 1, 2) == "~/" and homeDir and homeDir ~= "" then
        dir = homeDir .. string.sub(dir, 2)
    elseif dir == "~" and homeDir and homeDir ~= "" then
        dir = homeDir
    elseif string.sub(dir, 1, 1) ~= "/" then
        dir = repoRoot .. "/" .. dir
    end
    return (string.gsub(dir, "/+$", ""))
end

-- Lists branches to offer as base branches when creating a worktree.
function M.listBaseBranches(cwd: string): { string }
    local out = { "HEAD" }
    local seen: { [string]: boolean } = { HEAD = true }
    local data = runGit(
        "wt-branches",
        cwd,
        { "for-each-ref", "--sort=-committerdate", "--format=%(refname:short)", "refs/heads", "refs/remotes/origin" },
        3000
    )
    if not data or type(data.stdout) ~= "string" then
        return out
    end
    local raw = {}
    for ln in string.gmatch(data.stdout, "[^\r\n]+") do
        local b = trim(ln)
        if b ~= "" and b ~= "origin/HEAD" and b ~= "origin" and not seen[b] then
            seen[b] = true
            table.insert(raw, b)
        end
    end
    -- Put common base branches near the top.
    local priority = { "origin/main", "main", "origin/master", "master" }
    local added: { [string]: boolean } = { HEAD = true }
    for _, p in ipairs(priority) do
        if seen[p] then
            table.insert(out, p)
            added[p] = true
        end
    end
    for _, b in ipairs(raw) do
        if not added[b] then
            table.insert(out, b)
            added[b] = true
            if #out >= 32 then
                break
            end
        end
    end
    return out
end

-- Lists all worktrees of the repository containing @p cwd.
function M.listWorktrees(cwd: string): ({ gitMod.WorktreeEntry }, string?)
    local root, err = M.repoRoot(cwd)
    if not root then
        return {}, err
    end
    local data, listErr = runGit("wt-list", root, { "worktree", "list", "--porcelain" }, 3000)
    if not data then
        return {}, listErr
    end
    local list: { gitMod.WorktreeEntry } = {}
    local cur: { [string]: any } = {}
    local function flush()
        if not cur.path then
            return
        end
        local br = cur.branch or ""
        if string.sub(br, 1, 11) == "refs/heads/" then
            br = string.sub(br, 12)
        elseif cur.bare then
            br = "(bare)"
        elseif cur.detached or br == "" then
            br = "(detached:" .. string.sub(cur.head or "", 1, 7) .. ")"
        end
        local cleanCur = M.normalizePath(cur.path)
        table.insert(list, {
            path = cleanCur,
            branch = br,
            is_main = cleanCur == root or #list == 0,
            is_current = false,
            head = string.sub(cur.head or "", 1, 7),
            bare = cur.bare == true,
        })
    end
    for ln in string.gmatch((data.stdout or "") .. "\n", "(.-)\n") do
        local line = trim(ln)
        if line == "" then
            flush()
            cur = {}
        elseif string.sub(line, 1, 9) == "worktree " then
            cur.path = trim(string.sub(line, 10))
        elseif string.sub(line, 1, 5) == "HEAD " then
            cur.head = trim(string.sub(line, 6))
        elseif string.sub(line, 1, 7) == "branch " then
            cur.branch = trim(string.sub(line, 8))
        elseif line == "bare" then
            cur.bare = true
        elseif line == "detached" then
            cur.detached = true
        end
    end
    flush()
    local enclosing = M.enclosingWorktree(cwd, list)
    if enclosing then
        enclosing.is_current = true
    end
    return list, nil
end

-- Creates a new worktree for @p branch (from @p baseBranch when creating a new
-- branch), and runs @p setupCmd inside it when configured.
function M.create(
    baseCwd: string,
    branch: string,
    baseBranch: string?,
    worktreeDirOpt: string?,
    setupCmd: string?,
    homeDir: string?,
    knownRoot: string?
): (string?, string?)
    if branch == "" or string.sub(branch, 1, 1) == "-" or string.find(branch, "[%s%c~^:?*%[\\]") or string.find(branch, "..", 1, true) or string.find(branch, "@{", 1, true) then
        return nil, "Not a valid branch name"
    end
    local root = knownRoot
    if not root or root == "" then
        local rootErr
        root, rootErr = M.repoRoot(baseCwd)
        if not root then
            return nil, rootErr or "Could not find the root of the Git repository"
        end
    end

    local parentDir = M.worktreeBaseDir(root, worktreeDirOpt, homeDir)
    local wtPath = parentDir .. "/" .. M.sanitizeBranchPath(branch)

    local createArgs: { string }
    if baseBranch and baseBranch ~= "" and baseBranch ~= "HEAD" then
        createArgs = { "worktree", "add", "-b", branch, "--", wtPath, baseBranch }
    else
        createArgs = { "worktree", "add", "-b", branch, "--", wtPath }
    end

    local _, addErr = runGit("git-worktree-add", root, createArgs, 15000)
    if addErr and string.find(string.lower(addErr), "already exists", 1, true) then
        _, addErr = runGit("git-worktree-add", root, { "worktree", "add", "--", wtPath, branch }, 15000)
    end
    if addErr then
        return nil, addErr
    end

    local setup = trim(setupCmd)
    if setup ~= "" then
        local _, setupErr, res = afterglow.await(afterglow.exec("wt-setup", { "sh", "-c", setup }, {
            cwd = wtPath,
            timeout_ms = 30000,
            max_bytes = 16384,
        }))
        if setupErr then
            return wtPath, "Worktree created, but setup command failed: " .. gitError(setupErr, res)
        end
    end
    return wtPath, nil
end

-- Finds panes whose working directory belongs to @p wtPath. When @p allWorktrees
-- is provided, panes inside a more-specific nested worktree (e.g. .worktrees/feat)
-- are excluded so no pane is owned by two worktrees at once.
function M.panesInWorktree(
    terminal: any,
    wtPath: string,
    allWorktrees: { gitMod.WorktreeEntry }?,
    excludeIds: { [number]: boolean }?
): { any }
    local out = {}
    local clean = M.normalizePath(wtPath)
    if clean == "" then
        return out
    end
    for _, pane in ipairs((terminal and terminal.panes) or {}) do
        if excludeIds and excludeIds[pane.id] then
            continue
        end
        local cwd = type(pane.cwd) == "string" and M.normalizePath(pane.cwd) or ""
        if M.pathContains(clean, cwd) then
            if type(allWorktrees) == "table" and #allWorktrees > 0 then
                local owner = M.enclosingWorktree(cwd, allWorktrees)
                if owner and M.normalizePath(owner.path) ~= clean then
                    continue
                end
            end
            table.insert(out, pane)
        end
    end
    return out
end

-- Safely removes a linked worktree after confirmation, optionally deleting its
-- local branch and closing panes rooted inside it.
function M.remove(
    pane: any,
    wtPath: string,
    branch: string?,
    terminal: any,
    excludeIds: { [number]: boolean }?
): (boolean, string?, { any })
    local root, rootErr = M.repoRoot(wtPath)
    if not root then
        return false, rootErr or "Could not locate repository", {}
    end
    local cleanWt = M.normalizePath(wtPath)
    local cleanRoot = M.normalizePath(root)
    if cleanWt == cleanRoot then
        return false, "Cannot remove the primary repository checkout", {}
    end

    local statusData = runGit("wt-dirty", wtPath, { "status", "--porcelain" }, 3000)
    local isDirty = statusData ~= nil and trim(statusData.stdout) ~= ""
    local allWts = M.listWorktrees(root)
    local openPanes = M.panesInWorktree(terminal, wtPath, allWts, excludeIds)

    local title = "Remove worktree " .. st.truncate(branch or st.basename(wtPath), 40)
    if isDirty then
        title ..= " (uncommitted changes!)"
    elseif #openPanes > 0 then
        title ..= string.format(" (%d open pane%s)", #openPanes, #openPanes == 1 and "" or "s")
    end

    local choices = {}
    if not isDirty then
        table.insert(choices, { id = "remove", title = "Remove worktree" })
    end
    table.insert(choices, { id = "force", title = isDirty and "Force remove (discard uncommitted changes)" or "Force remove worktree" })
    table.insert(choices, { id = "cancel", title = "Cancel" })

    local confirm, _, fresh = afterglow.await(afterglow.select(pane, title, choices))
    if not confirm or confirm.id == "cancel" then
        return false, nil, {}
    end
    local force = confirm.id == "force"

    local deleteBranch = false
    local realBranch = branch and branch ~= "" and string.sub(branch, 1, 1) ~= "("
        and branch ~= "main" and branch ~= "master"
    if realBranch then
        local brChoice = afterglow.await(afterglow.select(pane, "Also delete local branch " .. st.truncate(branch, 44) .. "?", {
            { id = "keep", title = "Keep branch " .. st.truncate(branch, 36) },
            { id = "delete", title = "Delete local branch " .. st.truncate(branch, 36) },
        }))
        if brChoice and brChoice.id == "delete" then
            deleteBranch = true
        end
    end

    local rmArgs = force and { "worktree", "remove", "--force", "--", wtPath } or { "worktree", "remove", "--", wtPath }
    local _, rmErr = runGit("wt-remove", root, rmArgs, 15000)
    if rmErr then
        return false, rmErr, {}
    end

    local branchNote = ""
    if deleteBranch and branch then
        local brFlag = force and "-D" or "-d"
        local _, brErr = runGit("wt-branch-del", root, { "branch", brFlag, "--", branch }, 5000)
        if brErr then
            branchNote = " (branch kept: " .. brErr .. ")"
        else
            branchNote = " and deleted branch " .. branch
        end
    end

    local closeEffects = {}
    local latestTerm = (fresh and fresh.terminal) or terminal
    local remainingPanes = M.panesInWorktree(latestTerm, wtPath, allWts, excludeIds)
    local totalPanes = latestTerm and #(latestTerm.panes or {}) or 0
    -- Close panes inside the removed worktree, leaving at least one pane alive in the app.
    for _, p in ipairs(remainingPanes) do
        if totalPanes > 1 then
            table.insert(closeEffects, afterglow.close(p.id))
            totalPanes -= 1
        end
    end

    return true, "Removed worktree " .. st.basename(wtPath) .. branchNote, closeEffects
end

return M

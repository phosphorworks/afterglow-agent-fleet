-- SPDX-FileCopyrightText: 2026 Phosphor Works Team
-- SPDX-License-Identifier: GPL-3.0-or-later

-- The right inspector dock: Orca-style Changes (Source Control), GitHub PR &
-- CI Checks, and Worktrees for the focused pane, and the "Needs you" tab with
-- what waits for the user in all panes.
local st = require("state")
local gitMod = require("git")
local wtMod = require("worktree")
local reqMod = require("requests")
local extMod = require("external")
local T = st.THEME

local M = {}

local MaxRuns = 960
local MaxBytes = 15000

export type InspectorRefs = {
    files: { [number]: { entry: gitMod.FileEntry, scope: string, cwd: string } },
    checks: { [number]: gitMod.CheckEntry },
    worktrees: { [number]: { entry: gitMod.WorktreeEntry, pane_id: number? } },
}

-- What the "Needs you" tab lists: the requests that wait, and the rows of
-- the command of the needs_command option with the reason when it failed.
export type Needs = {
    requests: { reqMod.Request },
    rows: { extMod.Row },
    -- Counts each list of rows that the command gave. An item of a row names it,
    -- so a click on a list that is gone runs nothing of the new list.
    generation: number,
    -- The subtitle of the last output of the command, for the header of the tab.
    subtitle: string?,
    -- The tone of the last output: the color of the icon of a row with no state.
    tone: string?,
    -- The rows that show inside the card of a request (M.merge), when the caller found them.
    merge: Merge?,
}

-- The card of a permission request in the "Needs you" tab at a draw: its first
-- row in the body (the scroll that shows it at the top is top - 1), whether
-- the dock showed all of it, and whether all of it can show at once.
export type CardView = { top: number, whole: boolean, fits: boolean }

-- The rows of the command that show inside the card of a permission request:
-- the row of each request by its handle, and the requests of the rows.
export type Merge = { by_request: { [number]: number }, by_row: { [number]: number }, count: number }

-- Finds the row of the command for each permission request: the first row
-- with merge "request" whose pane_var names the pane of the request. Only the first permission
-- request of a pane takes a row, and a row goes to one request only.
function M.merge(panesMeta: { [number]: st.PaneMeta }, requests: { reqMod.Request }, rows: { extMod.Row }): Merge
    local out: Merge = { by_request = {}, by_row = {}, count = 0 }
    local paneTaken: { [number]: boolean } = {}
    for _, req in ipairs(requests) do
        local meta = panesMeta[req.pane_id]
        if req.kind == "permission" and not paneTaken[req.pane_id] and meta then
            paneTaken[req.pane_id] = true
            for ri, row in ipairs(rows) do
                local link = row.pane_var
                if link and row.merge == "request" and not out.by_row[ri] and not row.failed and meta.vars[link.name] == link.value then
                    out.by_request[req.handle] = ri
                    out.by_row[ri] = req.handle
                    out.count += 1
                    break
                end
            end
        end
    end
    return out
end


local function lineCost(runs: { any }): (number, number)
    local bytes = 0
    for _, run in ipairs(runs) do
        bytes += #(run.text or "") + #(run.item or "") + #(run.accessible_text or "")
    end
    return #runs, bytes
end

-- Left border separating the right inspector from the terminal panes.
local function withLeftBorder(runs: { any }, borderChar: string?): { any }
    local out = { { text = borderChar or "│", fg = T.border, bg = T.sidebar_bg } }
    for _, r in ipairs(runs) do
        table.insert(out, r)
    end
    return out
end

local function ruleLine(innerW: number)
    return withLeftBorder({ { text = string.rep("─", math.max(1, innerW)), fg = T.rule, bg = T.sidebar_bg } }, "├")
end

local function blankLine()
    return withLeftBorder({ { spacer = true, bg = T.sidebar_bg } })
end

local function sectionHeader(title: string, count: number?, color: string)
    local runs = {
        { text = " " .. title .. " ", fg = color, bg = T.sidebar_bg, bold = true },
    }
    if count ~= nil then
        table.insert(runs, { text = tostring(count), fg = T.text_subtle, bg = T.sidebar_bg })
    end
    table.insert(runs, { spacer = true, bg = T.sidebar_bg })
    return withLeftBorder(runs)
end

local function statusColor(status: string): string
    if status == "M" then
        return st.COLORS.blocked.text
    elseif status == "A" then
        return st.COLORS.done.text
    elseif status == "D" or status == "U" then
        return st.COLORS.error.text
    elseif status == "R" then
        return T.accent
    elseif status == "?" then
        return T.mux_fg
    end
    return T.text_muted
end

-- @p spoken is the name of the button for assistive technology, when the label alone does not tell what it acts on.
local function actionPill(runs: { any }, text: string, item: string, hoveredItem: string?, fg: string?, bg: string?, spoken: string?)
    local isHover = hoveredItem == item
    table.insert(runs, {
        text = text,
        fg = isHover and T.text_strong or (fg or T.text),
        bg = isHover and T.hover_bg or (bg or T.surface),
        bold = isHover,
        item = item,
        accessible_text = spoken,
    })
    table.insert(runs, { text = " ", bg = T.sidebar_bg })
end

local function wrapLines(text: string, width: number, maxLines: number): { string }
    local out = {}
    local remaining = text
    while #remaining > 0 and #out < maxLines do
        if st.displayWidth(remaining) <= width or #out == maxLines - 1 then
            table.insert(out, st.truncate(remaining, width))
            break
        end
        local cut = st.truncate(remaining, width)
        -- Strip trailing ellipsis and break at a word boundary when possible.
        local raw = string.gsub(cut, "…$", "")
        local space = string.match(raw, "^(.*)%s+%S*$")
        if space and #space >= math.floor(#raw * 0.5) then
            raw = space
        end
        table.insert(out, raw)
        remaining = string.match(string.sub(remaining, #raw + 1), "^%s*(.*)$") or ""
    end
    return out
end

-- The lines of a text at a width, kept from one draw to the next: the tab
-- draws again at each change of any pane, and a request does not change.
-- Only a long text is kept. The texts of one draw fit, for two widths: 8
-- requests have at most 8 calls, or 32 questions with 256 option labels.
local wrapCache: { [string]: { string } } = {}
local wrapCacheSize = 0

local function wrapCached(text: string, width: number): { string }
    if #text <= 64 then
        return st.wrap(text, width)
    end
    local key = tostring(width) .. ":" .. text
    local lines = wrapCache[key]
    if not lines then
        if wrapCacheSize >= 640 then
            wrapCache = {}
            wrapCacheSize = 0
        end
        lines = st.wrap(text, width)
        wrapCache[key] = lines
        wrapCacheSize += 1
    end
    return lines
end

local function buildChangesTab(
    pushBody: (any) -> (),
    pane: any?,
    gitInfo: gitMod.GitInfo?,
    diffScope: string,
    innerW: number,
    hoveredItem: string?,
    refs: InspectorRefs
)
    if not pane then
        pushBody(withLeftBorder({
            { text = " No active pane", fg = T.text_subtle, bg = T.sidebar_bg, italic = true },
            { spacer = true, bg = T.sidebar_bg },
        }))
        return
    end
    if not gitInfo or not gitInfo.is_repo then
        local msg = (pane.context or "") ~= "" and " Remote pane (no local Git)" or " Not a Git repository"
        pushBody(withLeftBorder({
            { text = msg, fg = T.text_subtle, bg = T.sidebar_bg, italic = true },
            { spacer = true, bg = T.sidebar_bg },
        }))
        return
    end

    -- Scope toggle row: Working vs Branch
    local workN = #gitInfo.files
    local brN = #gitInfo.branch_files
    local isBranch = diffScope == "branch"
    local workHover = hoveredItem == "insp_scope:working"
    local brHover = hoveredItem == "insp_scope:branch"
    local scopeRow = {
        { text = " ", bg = T.sidebar_bg },
        {
            text = string.format(" Work %d ", workN),
            fg = (not isBranch or workHover) and T.text_strong or T.text_muted,
            bg = workHover and T.hover_bg or (not isBranch and T.surface_hi or T.sidebar_bg),
            bold = not isBranch,
            item = "insp_scope:working",
        },
        { text = " ", bg = T.sidebar_bg },
        {
            text = string.format(" Branch %d ", brN),
            fg = (isBranch or brHover) and T.text_strong or T.text_muted,
            bg = brHover and T.hover_bg or (isBranch and T.surface_hi or T.sidebar_bg),
            bold = isBranch,
            item = "insp_scope:branch",
        },
        { spacer = true, bg = T.sidebar_bg },
    }
    pushBody(withLeftBorder(scopeRow))

    -- Compact Source Control action bar (always near top so never buried under long file lists)
    local actRuns = { { text = " ", bg = T.sidebar_bg } }
    actionPill(actRuns, " Diff ", "open_diff", hoveredItem, T.accent, T.accent_bg)
    if innerW >= 26 then
        actionPill(actRuns, " +All ", "git_stage_all", hoveredItem, st.COLORS.done.text, T.surface)
    end
    if innerW >= 30 then
        actionPill(actRuns, " Commit ", "git_commit", hoveredItem, T.text, T.surface)
    elseif innerW >= 22 then
        actionPill(actRuns, " Cmt ", "git_commit", hoveredItem, T.text, T.surface)
    end
    if innerW >= 36 then
        actionPill(actRuns, " Push ", "git_push", hoveredItem, T.text_muted, T.surface)
    end
    table.insert(actRuns, { spacer = true, bg = T.sidebar_bg })
    pushBody(withLeftBorder(actRuns))
    pushBody(ruleLine(innerW))

    local list = isBranch and gitInfo.branch_files or gitInfo.files
    if #list == 0 then
        local cleanMsg = isBranch and " No changes vs " .. (gitInfo.base ~= "" and gitInfo.base or "base")
            or " Working tree clean"
        pushBody(withLeftBorder({
            { text = st.truncate(cleanMsg, innerW), fg = T.text_subtle, bg = T.sidebar_bg, italic = true },
            { spacer = true, bg = T.sidebar_bg },
        }))
        return
    end

    -- Summary stat line
    local insTotal = isBranch and gitInfo.branch_ins or gitInfo.ins
    local delTotal = isBranch and gitInfo.branch_del or gitInfo.dels
    local sumRuns = {
        { text = string.format(" %d file%s ", #list, #list == 1 and "" or "s"), fg = T.text_muted, bg = T.sidebar_bg },
        { spacer = true, bg = T.sidebar_bg },
    }
    if insTotal > 0 then
        table.insert(sumRuns, { text = "+" .. tostring(insTotal) .. " ", fg = st.COLORS.done.text, bg = T.sidebar_bg })
    end
    if delTotal > 0 then
        table.insert(sumRuns, { text = "-" .. tostring(delTotal) .. " ", fg = st.COLORS.error.text, bg = T.sidebar_bg })
    end
    pushBody(withLeftBorder(sumRuns))

    local lastGroup = ""
    local cwd = gitInfo.wt_root ~= "" and gitInfo.wt_root or pane.cwd
    for idx, entry in ipairs(list) do
        if not isBranch then
            local grp = entry.stage == "S" and "STAGED" or (entry.stage == "?" and "UNTRACKED" or "CHANGES")
            if grp ~= lastGroup then
                lastGroup = grp
                local grpCount = grp == "STAGED" and gitInfo.staged or (grp == "UNTRACKED" and gitInfo.untracked or gitInfo.unstaged)
                local grpCol = grp == "STAGED" and st.COLORS.done.text or (grp == "UNTRACKED" and T.mux_fg or st.COLORS.blocked.text)
                pushBody(sectionHeader(grp, grpCount, grpCol))
            end
        end

        refs.files[idx] = { entry = entry, scope = isBranch and "branch" or (entry.stage == "S" and "staged" or "working"), cwd = cwd }
        local item = "ifile:" .. tostring(idx)
        local isHover = hoveredItem == item
        local bg = isHover and T.hover_bg or T.sidebar_bg
        local statParts = {}
        local rightW = 0
        if entry.ins > 0 then
            local s = "+" .. tostring(entry.ins)
            table.insert(statParts, { text = s .. " ", fg = st.COLORS.done.text })
            rightW += #s + 1
        end
        if entry.dels > 0 then
            local s = "-" .. tostring(entry.dels)
            table.insert(statParts, { text = s .. " ", fg = st.COLORS.error.text })
            rightW += #s + 1
        end
        local nameMax = math.max(5, innerW - 4 - rightW - 1)
        local base = st.basename(entry.path)
        local dir = string.match(entry.path, "^(.*)/[^/]+$")
        local shown = base
        if dir and st.displayWidth(base) + 4 < nameMax then
            local rem = nameMax - st.displayWidth(base) - 1
            shown = st.truncate(dir, rem) .. "/" .. base
        end
        shown = st.truncate(shown, nameMax)

        local runs = {
            { text = " ", bg = bg, item = item },
            { text = entry.status .. " ", fg = statusColor(entry.status), bg = bg, bold = true, item = item },
            { text = shown, fg = isHover and T.text_strong or T.text, bg = bg, item = item },
            { spacer = true, bg = bg, item = item },
        }
        for _, sp in ipairs(statParts) do
            table.insert(runs, { text = sp.text, fg = sp.fg, bg = bg, item = item })
        end
        pushBody(withLeftBorder(runs))
    end
end

local function buildPrTab(
    pushBody: (any) -> (),
    pane: any?,
    gitInfo: gitMod.GitInfo?,
    prInfo: gitMod.PrInfo?,
    innerW: number,
    hoveredItem: string?,
    refs: InspectorRefs
)
    if not pane or not gitInfo or not gitInfo.is_repo then
        pushBody(withLeftBorder({
            { text = " Open a Git repo pane", fg = T.text_subtle, bg = T.sidebar_bg, italic = true },
            { spacer = true, bg = T.sidebar_bg },
        }))
        return
    end
    if not prInfo then
        pushBody(withLeftBorder({
            { text = " Checking PR status…", fg = T.text_subtle, bg = T.sidebar_bg, italic = true },
            { spacer = true, bg = T.sidebar_bg },
        }))
        return
    end
    if prInfo.status == "nogh" or prInfo.status == "unavailable" then
        local reason = prInfo.reason ~= "" and prInfo.reason or "GitHub CLI unavailable"
        pushBody(withLeftBorder({
            { text = " " .. st.truncate(reason, innerW - 2), fg = T.text_muted, bg = T.sidebar_bg },
            { spacer = true, bg = T.sidebar_bg },
        }))
        pushBody(blankLine())
        local retryRuns = { { text = " ", bg = T.sidebar_bg } }
        actionPill(retryRuns, " ↻ Retry ", "insp_refresh", hoveredItem, T.accent, T.surface)
        table.insert(retryRuns, { spacer = true, bg = T.sidebar_bg })
        pushBody(withLeftBorder(retryRuns))
        return
    end
    if prInfo.status == "nopr" then
        pushBody(withLeftBorder({
            { text = " No PR for " .. st.truncate(gitInfo.label, math.max(6, innerW - 12)), fg = T.text_muted, bg = T.sidebar_bg },
            { spacer = true, bg = T.sidebar_bg },
        }))
        if gitInfo.ahead_base > 0 then
            pushBody(withLeftBorder({
                { text = string.format(" %d commit%s ahead of %s", gitInfo.ahead_base, gitInfo.ahead_base == 1 and "" or "s", gitInfo.base ~= "" and gitInfo.base or "base"), fg = T.text_subtle, bg = T.sidebar_bg },
                { spacer = true, bg = T.sidebar_bg },
            }))
        end
        pushBody(blankLine())
        local actRuns = { { text = " ", bg = T.sidebar_bg } }
        actionPill(actRuns, " + Create PR ", "insp_pr_create", hoveredItem, T.accent, T.accent_bg)
        if innerW >= 26 then
            actionPill(actRuns, " Push ", "git_push", hoveredItem, T.text, T.surface)
        end
        table.insert(actRuns, { spacer = true, bg = T.sidebar_bg })
        pushBody(withLeftBorder(actRuns))
        return
    end

    -- PR exists!
    local stateLabel = prInfo.draft and "DRAFT" or (prInfo.state ~= "" and prInfo.state or "OPEN")
    local statePal = stateLabel == "MERGED" and st.COLORS.done
        or (stateLabel == "CLOSED" and st.COLORS.error or (prInfo.draft and st.COLORS.idle or st.COLORS.working))
    pushBody(withLeftBorder({
        { text = " #" .. tostring(prInfo.number or 0) .. " ", fg = T.text_strong, bg = T.sidebar_bg, bold = true, item = "insp_pr_open" },
        { text = " " .. stateLabel .. " ", fg = statePal.fg, bg = statePal.bg, bold = true, item = "insp_pr_open" },
        { spacer = true, bg = T.sidebar_bg, item = "insp_pr_open" },
        { text = " ↗ ", fg = hoveredItem == "insp_pr_open" and T.text_strong or T.accent, bg = hoveredItem == "insp_pr_open" and T.hover_bg or T.surface, item = "insp_pr_open" },
        { text = " ", bg = T.sidebar_bg },
    }))
    if prInfo.title ~= "" then
        for _, line in ipairs(wrapLines(prInfo.title, math.max(8, innerW - 2), 2)) do
            pushBody(withLeftBorder({
                { text = " " .. line, fg = T.text, bg = T.sidebar_bg },
                { spacer = true, bg = T.sidebar_bg },
            }))
        end
    end
    if prInfo.mergeable == "CONFLICTING" then
        pushBody(withLeftBorder({
            { text = " ▲ Merge conflicts with base", fg = st.COLORS.blocked.fg, bg = st.COLORS.blocked.bg, bold = true },
            { spacer = true, bg = st.COLORS.blocked.bg },
        }))
    elseif prInfo.review ~= "" then
        local revCol = prInfo.review == "APPROVED" and st.COLORS.done.text
            or (prInfo.review == "CHANGES_REQUESTED" and st.COLORS.error.text or T.text_muted)
        pushBody(withLeftBorder({
            { text = " Review: " .. string.lower(string.gsub(prInfo.review, "_", " ")), fg = revCol, bg = T.sidebar_bg },
            { spacer = true, bg = T.sidebar_bg },
        }))
    end

    pushBody(blankLine())
    -- Quick Orca feedback actions: send failing CI or PR review comments straight to agent!
    local fbRuns = { { text = " ", bg = T.sidebar_bg } }
    if prInfo.fail > 0 then
        actionPill(fbRuns, " Fix CI → ", "insp_send_ci", hoveredItem, st.COLORS.error.solid_fg, st.COLORS.error.solid_bg)
    end
    actionPill(fbRuns, " Comments → ", "insp_send_comments", hoveredItem, T.accent, T.accent_bg)
    table.insert(fbRuns, { spacer = true, bg = T.sidebar_bg })
    pushBody(withLeftBorder(fbRuns))
    pushBody(ruleLine(innerW))

    local totalChecks = #prInfo.checks
    local chkColor = prInfo.fail > 0 and st.COLORS.error.text
        or (prInfo.pending > 0 and st.COLORS.working.text or st.COLORS.done.text)
    pushBody(sectionHeader(
        string.format("CHECKS ✓%d ✕%d ●%d", prInfo.pass, prInfo.fail, prInfo.pending),
        nil,
        chkColor
    ))
    if totalChecks == 0 then
        pushBody(withLeftBorder({
            { text = " No status checks reported", fg = T.text_subtle, bg = T.sidebar_bg, italic = true },
            { spacer = true, bg = T.sidebar_bg },
        }))
    else
        for idx, chk in ipairs(prInfo.checks) do
            refs.checks[idx] = chk
            local item = "ichk:" .. tostring(idx)
            local isHover = hoveredItem == item
            local bg = isHover and T.hover_bg or T.sidebar_bg
            local icon = chk.bucket == "fail" and "✕ "
                or (chk.bucket == "pending" and "● " or (chk.bucket == "pass" and "✓ " or "○ "))
            local iconFg = chk.bucket == "fail" and st.COLORS.error.text
                or (chk.bucket == "pending" and st.COLORS.working.text or (chk.bucket == "pass" and st.COLORS.done.text or T.text_subtle))
            local nameFg = isHover and T.text_strong or (chk.bucket == "fail" and st.COLORS.error.text or T.text)
            pushBody(withLeftBorder({
                { text = " ", bg = bg, item = item },
                { text = icon, fg = iconFg, bg = bg, bold = chk.bucket == "fail", item = item },
                { text = st.truncate(chk.name, math.max(6, innerW - 5)), fg = nameFg, bg = bg, item = item },
                { spacer = true, bg = bg, item = item },
            }))
        end
    end
end

local function buildWorktreesTab(
    pushBody: (any) -> (),
    terminal: any,
    pane: any?,
    panesMeta: { [number]: st.PaneMeta },
    gitCache: { [string]: gitMod.GitInfo },
    gitInfo: gitMod.GitInfo?,
    innerW: number,
    hoveredItem: string?,
    refs: InspectorRefs,
    excludeIds: { [number]: boolean }?
)
    if not pane or not gitInfo or not gitInfo.is_repo then
        pushBody(withLeftBorder({
            { text = " Open a Git repo pane", fg = T.text_subtle, bg = T.sidebar_bg, italic = true },
            { spacer = true, bg = T.sidebar_bg },
        }))
        return
    end

    local actRuns = { { text = " ", bg = T.sidebar_bg } }
    actionPill(actRuns, " + New WT ", "insp_wt_new", hoveredItem, T.accent, T.accent_bg)
    if innerW >= 25 then
        actionPill(actRuns, " ⚡ Fan-out ", "spawn_fanout", hoveredItem, T.mux_fg, T.mux_bg)
    end
    table.insert(actRuns, { spacer = true, bg = T.sidebar_bg })
    pushBody(withLeftBorder(actRuns))
    pushBody(ruleLine(innerW))

    local wts = gitInfo.worktrees or {}
    pushBody(sectionHeader("WORKTREES", #wts, T.accent))
    for idx, wt in ipairs(wts) do
        if not wt.bare then
            local matchedPane = nil
            local bestPrio = -1
            local owned = wtMod.panesInWorktree(terminal, wt.path, wts, excludeIds)
            local paneCount = #owned
            for _, p in ipairs(owned) do
                local pState = st.paneState(p, panesMeta[p.id])
                local prio = st.PRIORITY[pState] or 0
                if p.focused or prio > bestPrio then
                    matchedPane = p
                    bestPrio = prio
                end
            end

            refs.worktrees[idx] = { entry = wt, pane_id = matchedPane and matchedPane.id or nil }
            local item = "iwt:" .. tostring(idx)
            local isHover = hoveredItem == item
            local bg = isHover and T.hover_bg or (wt.is_current and T.focused_bg or T.sidebar_bg)

            local stateName = matchedPane and st.paneState(matchedPane, panesMeta[matchedPane.id]) or "idle"
            local icon = matchedPane and (st.ICON[stateName] or "○") or "◇"
            local iconFg = matchedPane and ((st.COLORS[stateName] and st.COLORS[stateName].text) or T.text_muted) or T.text_subtle

            local cachedWt = gitMod.lookupByCwd(gitCache, wt.path)
            local badge = ""
            local badgeFg = T.text_subtle
            if cachedWt and cachedWt.stat ~= "" then
                badge = cachedWt.stat
                badgeFg = T.text_muted
            elseif wt.is_main then
                badge = "main"
            elseif paneCount > 0 then
                badge = tostring(paneCount) .. "p"
            else
                badge = "idle"
            end
            local badgeW = st.displayWidth(badge)
            local brMax = math.max(5, innerW - 5 - (badgeW > 0 and (badgeW + 2) or 1))
            pushBody(withLeftBorder({
                { text = wt.is_current and "▎" or " ", fg = wt.is_current and T.accent or T.sidebar_bg, bg = bg, item = item },
                { text = " " .. icon .. " ", fg = iconFg, bg = bg, bold = matchedPane ~= nil, item = item },
                { text = st.truncate(wt.branch ~= "" and wt.branch or st.basename(wt.path), brMax), fg = (isHover or wt.is_current) and T.text_strong or T.text, bg = bg, bold = wt.is_current, item = item },
                { spacer = true, bg = bg, item = item },
                { text = badge .. " ", fg = badgeFg, bg = bg, item = item },
            }))
            pushBody(withLeftBorder({
                { text = "    " .. st.truncate(st.basename(wt.path), math.max(5, innerW - 5)), fg = T.text_subtle, bg = bg, item = item },
                { spacer = true, bg = bg, item = item },
            }))
        end
    end
end

-- The panes that are blocked with no request that the tab can answer: an
-- agent with no request hook, or a call that the hook withheld.
function M.blockedWithoutRequest(
    terminal: any,
    panesMeta: { [number]: st.PaneMeta },
    requests: { reqMod.Request },
    excludeIds: { [number]: boolean }?
): { any }
    local hasRequest: { [number]: boolean } = {}
    for _, req in ipairs(requests) do
        hasRequest[req.pane_id] = true
    end
    local out = {}
    for _, pane in ipairs(terminal.panes or {}) do
        if excludeIds and excludeIds[pane.id] then
            continue
        end
        local meta = panesMeta[pane.id]
        if meta and meta.liveness ~= "gone" and not hasRequest[pane.id] and st.effectiveState(meta) == "blocked" then
            table.insert(out, pane)
        end
    end
    return out
end

-- How many entries the "Needs you" tab has.
function M.needsCount(
    terminal: any,
    panesMeta: { [number]: st.PaneMeta },
    needs: Needs,
    excludeIds: { [number]: boolean }?
): number
    local merge = needs.merge or M.merge(panesMeta, needs.requests, needs.rows)
    return #needs.requests + #M.blockedWithoutRequest(terminal, panesMeta, needs.requests, excludeIds) + #needs.rows - merge.count
end

-- A text on as many lines as it needs, or on at most maxLines lines with a cut at the end of the last.
-- With @p spoken, assistive technology gets that text in place of the lines: on the first line, and nothing on the others.
local function textLines(pushBody: (any) -> (), text: string, innerW: number, maxLines: number?, fg: string, item: string?, spoken: string?)
    local lines = if maxLines then wrapLines(text, math.max(8, innerW - 4), maxLines) else wrapCached(text, math.max(8, innerW - 4))
    for li, line in ipairs(lines) do
        pushBody(withLeftBorder({
            { text = "   " .. line, fg = fg, bg = T.sidebar_bg, item = item, accessible_text = spoken and (li == 1 and ("   " .. spoken) or "") or nil },
            { spacer = true, bg = T.sidebar_bg, item = item },
        }))
    end
end

local function needsHeader(pushBody: (any) -> (), icon: string, iconFg: string, label: string, tag: string, innerW: number, hoveredItem: string?, item: string?, spans: { extMod.Span }?)
    local isHover = item ~= nil and hoveredItem == item
    local bg = isHover and T.hover_bg or T.sidebar_bg
    local tagW = tag ~= "" and (st.displayWidth(tag) + 1) or 0
    local runs = { { text = " " .. icon .. " ", fg = iconFg, bg = bg, bold = true, item = item } }
    for _, run in ipairs(extMod.spanRuns(label, spans, math.max(4, innerW - 4 - tagW), T.text_strong, bg, item, true)) do
        table.insert(runs, run)
    end
    table.insert(runs, { spacer = true, bg = bg, item = item })
    if tag ~= "" then
        table.insert(runs, { text = tag .. " ", fg = T.text_muted, bg = bg, item = item })
    end
    pushBody(withLeftBorder(runs))
end

-- What assistive technology gets in place of the call and of the questions of a request. A program on the
-- accessibility bus of the session reads the names and the text of every dock, so the tab gives it no text of a request.
local SpokenCall = "The call shows in the terminal of the agent"
local SpokenQuestion = "The question shows in the terminal of the agent"

-- The call of a request as code: on the color of a surface, on as many lines as it needs.
local function codeLines(pushBody: (any) -> (), text: string, innerW: number)
    for li, line in ipairs(wrapCached(text, math.max(8, innerW - 6))) do
        pushBody(withLeftBorder({
            { text = "   ", bg = T.sidebar_bg },
            { text = " " .. line .. " ", fg = T.text_strong, bg = T.surface, accessible_text = li == 1 and SpokenCall or "" },
            { spacer = true, bg = T.sidebar_bg },
        }))
    end
end

-- The lines of a row of the command: a plain line wraps on 2 lines at most,
-- a line with spans keeps its colors on one line.
-- With @p silent, assistive technology gets none of the text of the runs.
local function silence(runs: { any }, silent: boolean?): { any }
    if silent then
        for _, run in ipairs(runs) do
            if run.text then
                run.accessible_text = ""
            end
        end
    end
    return runs
end

-- With @p silent, assistive technology gets none of the lines.
local function rowLines(pushBody: (any) -> (), row: extMod.Row, innerW: number, silent: boolean?)
    for li, line in ipairs(row.lines) do
        local spans = row.line_spans[li]
        if spans then
            local runs = { { text = "   ", bg = T.sidebar_bg } }
            for _, run in ipairs(silence(extMod.spanRuns(line, spans, math.max(4, innerW - 4), T.text_muted, T.sidebar_bg), silent)) do
                table.insert(runs, run)
            end
            table.insert(runs, { spacer = true, bg = T.sidebar_bg })
            pushBody(withLeftBorder(runs))
        else
            textLines(pushBody, line, innerW, 2, T.text_muted, nil, silent and "" or nil)
        end
    end
end

-- The actions of a row of the command, as items "ext_act:GEN:ROW:N". With
-- @p runs, the pills go on that line (after the buttons of a request), and
-- an action that has no room goes to a line of its own. The layout
-- "options" puts each action on a line of its own, as wide as the tab.
local function rowActions(pushBody: (any) -> (), row: extMod.Row, ri: number, generation: number, innerW: number, hoveredItem: string?, runs: { any }?, used: number?)
    if row.layout == "options" then
        if runs then
            table.insert(runs, { spacer = true, bg = T.sidebar_bg })
            pushBody(withLeftBorder(runs))
        end
        for ai, action in ipairs(row.actions) do
            local item = string.format("ext_act:%d:%d:%d", generation, ri, ai)
            local isHover = hoveredItem == item
            local bg = isHover and T.hover_bg or T.surface
            pushBody(withLeftBorder({
                { text = "   ", bg = T.sidebar_bg },
                { text = " " .. st.truncate(action.title, math.max(4, innerW - 7)), fg = isHover and T.text_strong or T.text, bg = bg, item = item },
                { spacer = true, bg = bg, item = item },
                { text = " ", bg = T.sidebar_bg },
            }))
        end
        return
    end
    local line = runs or { { text = "   ", bg = T.sidebar_bg } }
    local width = used or 3
    for ai, action in ipairs(row.actions) do
        local label = " " .. st.truncate(action.title, math.max(4, innerW - 6)) .. " "
        local w = st.displayWidth(label) + 1
        if width + w > innerW and #line > 1 then
            table.insert(line, { spacer = true, bg = T.sidebar_bg })
            pushBody(withLeftBorder(line))
            line = { { text = "   ", bg = T.sidebar_bg } }
            width = 3
        end
        width += w
        actionPill(line, label, string.format("ext_act:%d:%d:%d", generation, ri, ai), hoveredItem, T.accent, T.accent_bg)
    end
    if #line > 1 then
        table.insert(line, { spacer = true, bg = T.sidebar_bg })
        pushBody(withLeftBorder(line))
    end
end

-- The title of a row of the command as a line of the card of a request: its
-- parts keep their colors, and a long title wraps when it has no parts.
-- With @p silent, assistive technology gets none of the title.
local function rowTitle(pushBody: (any) -> (), row: extMod.Row, innerW: number, silent: boolean?)
    if row.title_spans then
        local runs = { { text = "   ", bg = T.sidebar_bg } }
        for _, run in ipairs(silence(extMod.spanRuns(row.title, row.title_spans, math.max(4, innerW - 4), T.text_strong, T.sidebar_bg, nil, true), silent)) do
            table.insert(runs, run)
        end
        table.insert(runs, { spacer = true, bg = T.sidebar_bg })
        pushBody(withLeftBorder(runs))
    else
        textLines(pushBody, row.title, innerW, 2, T.text_strong, nil, silent and "" or nil)
    end
end

-- With @p silent, assistive technology gets none of the footer.
local function footerLine(pushBody: (any) -> (), text: string, innerW: number, silent: boolean?)
    textLines(pushBody, text, innerW, 2, T.text_subtle, nil, silent and "" or nil)
end

local function buildNeedsTab(
    pushRow: (any) -> (),
    terminal: any,
    panesMeta: { [number]: st.PaneMeta },
    needs: Needs,
    innerW: number,
    hoveredItem: string?,
    excludeIds: { [number]: boolean }?
): ({ [any]: number }, { [number]: { number } })
    local blockedPal = st.COLORS.blocked
    local any = false
    -- The row of the body that has the buttons of each request, by its handle,
    -- and the rows of the other entries of the tab, by a name.
    local answerRows: { [any]: number } = {}
    -- The first and the last row of the body of the card of each permission request.
    local cardTop: { [number]: number } = {}
    local cardBottom: { [number]: number } = {}
    local rows = 0
    local function pushBody(runs: any)
        rows += 1
        pushRow(runs)
    end
    local merge = needs.merge or M.merge(panesMeta, needs.requests, needs.rows)
    for _, req in ipairs(needs.requests) do
        any = true
        local h = tostring(req.handle)
        local pane = afterglow.panes(terminal, "pane", req.pane_id)[1]
        local label = pane and st.paneLabel(pane, panesMeta[req.pane_id], terminal) or ("pane " .. tostring(req.pane_id))
        if req.sub_id then
            label = label .. " ↳ " .. (req.sub_name ~= "" and req.sub_name or req.sub_id)
        end
        local tag = req.host ~= "" and ("@" .. st.truncate(req.host, 12)) or ""
        local focusItem = "req_focus:" .. h
        -- The buttons of a request tell assistive technology the tool and the pane, and never the call.
        local spokenPane = ", " .. st.truncate(label, 64)
        local spokenTool = req.tool ~= "" and (" " .. req.tool) or ""
        if req.kind == "permission" then
            -- The row of the command that tells more of this call: its title, lines, actions and footer.
            local ri = merge.by_request[req.handle]
            local row = ri and needs.rows[ri] or nil
            -- The first row of the card: the answer goes to this pane, and to this subagent.
            cardTop[req.handle] = rows + 1
            needsHeader(pushBody, row and row.icon or "▲", blockedPal.text, label, tag, innerW, hoveredItem, focusItem)
            if req.tool ~= "" then
                -- The whole name of the tool, as the call below it.
                textLines(pushBody, "Allow " .. req.tool .. "?", innerW, nil, T.text_muted, nil)
            end
            if row then
                -- The title of the row of the command, in its colors, on as many lines as it needs. It tells of
                -- the call, so assistive technology gets none of it, as of the call.
                rowTitle(pushBody, row, innerW, true)
            end
            if req.text ~= "" then
                -- The whole call: the user allows what the tab shows, and scrolls to read a long one.
                codeLines(pushBody, req.text, innerW)
            end
            if row then
                rowLines(pushBody, row, innerW, true)
            end
            local actRuns = { { text = "   ", bg = T.sidebar_bg } }
            actionPill(actRuns, " Allow once ", "req_allow:" .. h, hoveredItem, st.COLORS.done.solid_fg, st.COLORS.done.solid_bg, "Allow" .. spokenTool .. " once" .. spokenPane)
            actionPill(actRuns, " Deny ", "req_deny:" .. h, hoveredItem, st.COLORS.error.text, T.surface, "Deny" .. spokenTool .. spokenPane)
            -- The buttons of the request are on this row of the body: the actions of the row come after them.
            answerRows[req.handle] = rows + 1
            if row and #row.actions > 0 then
                rowActions(pushBody, row, ri :: number, needs.generation, innerW, hoveredItem, actRuns, 3 + 13 + 7)
            else
                table.insert(actRuns, { spacer = true, bg = T.sidebar_bg })
                pushBody(withLeftBorder(actRuns))
            end
            if req.holds then
                -- The agent cannot ask in its terminal while this request waits: this button ends the wait.
                local askRuns = { { text = "   ", bg = T.sidebar_bg } }
                -- The short label fits the narrowest tab.
                local ask = innerW >= 25 and " Ask in the terminal " or " In terminal "
                actionPill(askRuns, ask, "req_pane:" .. h, hoveredItem, T.text_muted, T.surface, "Ask in the terminal" .. spokenPane)
                table.insert(askRuns, { spacer = true, bg = T.sidebar_bg })
                pushBody(withLeftBorder(askRuns))
            end
            if row and row.footer then
                footerLine(pushBody, row.footer, innerW, true)
            elseif not req.holds then
                footerLine(pushBody, "Also in the terminal. The first answer counts.", innerW)
            end
            cardBottom[req.handle] = rows
        else
            needsHeader(pushBody, "?", T.accent, label, tag, innerW, hoveredItem, focusItem)
            for qi, q in ipairs(req.questions) do
                if q.header ~= "" then
                    pushBody(withLeftBorder({
                        { text = "   " .. st.truncate(q.header, math.max(6, innerW - 4)), fg = T.accent, bg = T.sidebar_bg, bold = true, accessible_text = "" },
                        { spacer = true, bg = T.sidebar_bg },
                    }))
                end
                textLines(pushBody, q.question, innerW, nil, T.text, nil, SpokenQuestion)
                for oi, opt in ipairs(q.options) do
                    local item = string.format("req_opt:%s:%d:%d", h, qi, oi)
                    local isHover = hoveredItem == item
                    local on = q.chosen[oi] == true
                    local mark = q.multi and (on and "[x] " or "[ ] ") or (on and "(*) " or "( ) ")
                    local bg = isHover and T.hover_bg or T.sidebar_bg
                    local spokenOption = string.format("Option %d of question %d, %s", oi, qi, on and "chosen" or "not chosen")
                    -- The whole label, on as many lines as it needs: the user chooses what the agent gets.
                    for li, labelLine in ipairs(wrapCached(opt.label, math.max(4, innerW - 8))) do
                        pushBody(withLeftBorder({
                            { text = "   " .. (li == 1 and mark or "    "), fg = on and T.accent or T.text_subtle, bg = bg, bold = on, item = item, accessible_text = spokenOption },
                            { text = labelLine, fg = (on or isHover) and T.text_strong or T.text, bg = bg, bold = on, item = item, accessible_text = "" },
                            { spacer = true, bg = bg, item = item },
                        }))
                    end
                end
                local otherItem = string.format("req_other:%s:%d", h, qi)
                local otherHover = hoveredItem == otherItem
                local otherOn = q.other ~= ""
                local otherMark = q.multi and (otherOn and "[x] " or "[ ] ") or (otherOn and "(*) " or "( ) ")
                local otherBg = otherHover and T.hover_bg or T.sidebar_bg
                pushBody(withLeftBorder({
                    {
                        text = "   " .. otherMark,
                        fg = otherOn and T.accent or T.text_subtle,
                        bg = otherBg,
                        bold = otherOn,
                        item = otherItem,
                        accessible_text = string.format("Other answer of question %d, %s", qi, otherOn and "set" or "not set"),
                    },
                    {
                        text = st.truncate(otherOn and ("Other: " .. q.other) or "Other…", math.max(4, innerW - 8)),
                        fg = (otherOn or otherHover) and T.text_strong or T.text_muted,
                        bg = otherBg,
                        item = otherItem,
                        accessible_text = "",
                    },
                    { spacer = true, bg = otherBg, item = otherItem },
                }))
            end
            local actRuns = { { text = "   ", bg = T.sidebar_bg } }
            if reqMod.complete(req) then
                actionPill(actRuns, " Submit ", "req_submit:" .. h, hoveredItem, st.COLORS.done.solid_fg, st.COLORS.done.solid_bg, "Submit the answers" .. spokenPane)
            else
                table.insert(actRuns, { text = " Submit ", fg = T.text_subtle, bg = T.surface })
                table.insert(actRuns, { text = " ", bg = T.sidebar_bg })
            end
            actionPill(actRuns, " In the pane ", "req_pane:" .. h, hoveredItem, T.text_muted, T.surface, "Answer in the pane" .. spokenPane)
            table.insert(actRuns, { spacer = true, bg = T.sidebar_bg })
            pushBody(withLeftBorder(actRuns))
            answerRows[req.handle] = rows
        end
        pushBody(ruleLine(innerW))
    end

    for _, pane in ipairs(M.blockedWithoutRequest(terminal, panesMeta, needs.requests, excludeIds)) do
        any = true
        local meta = panesMeta[pane.id]
        local item = "need_focus:" .. tostring(pane.id)
        needsHeader(pushBody, "▲", blockedPal.text, st.paneLabel(pane, meta, terminal), "", innerW, hoveredItem, item)
        local detail = st.effectiveDetail(meta)
        if detail ~= "" then
            textLines(pushBody, detail, innerW, 3, T.text, nil)
        end
        local actRuns = {
            { text = "   Answer in the pane ", fg = T.text_subtle, bg = T.sidebar_bg, italic = true },
        }
        actionPill(actRuns, " Focus ", item .. ":go", hoveredItem, T.accent, T.accent_bg)
        table.insert(actRuns, { spacer = true, bg = T.sidebar_bg })
        pushBody(withLeftBorder(actRuns))
        -- A row below the requests moves down when a request comes in above it.
        answerRows["pane:" .. tostring(pane.id)] = rows
        pushBody(ruleLine(innerW))
    end

    for ri, row in ipairs(needs.rows) do
        -- A row inside the card of a request has no entry of its own.
        if not merge.by_row[ri] then
            any = true
            answerRows["row:" .. tostring(ri)] = rows + 1
            local stateName = row.state or "idle"
            local focusItem = row.pane_var and string.format("ext_focus:%d:%d", needs.generation, ri) or nil
            local iconFg = row.state and st.COLORS[stateName].text or extMod.toneColor(needs.tone, st.COLORS.idle.text)
            needsHeader(pushBody, row.icon or st.ICON[stateName] or "○", iconFg, row.title, row.badge or "", innerW, hoveredItem, focusItem, row.title_spans)
            rowLines(pushBody, row, innerW)
            if #row.actions > 0 then
                rowActions(pushBody, row, ri, needs.generation, innerW, hoveredItem)
            end
            if row.footer then
                footerLine(pushBody, row.footer, innerW)
            end
            pushBody(ruleLine(innerW))
        end
    end

    if not any then
        pushBody(withLeftBorder({
            { text = " Nothing waits for you", fg = T.text_subtle, bg = T.sidebar_bg, italic = true },
            { spacer = true, bg = T.sidebar_bg },
        }))
    end
    local cards: { [number]: { number } } = {}
    for handle, top in pairs(cardTop) do
        cards[handle] = { top, cardBottom[handle] or top }
    end
    return answerRows, cards
end

function M.build(
    terminal: any,
    window: any,
    panesMeta: { [number]: st.PaneMeta },
    gitCache: { [string]: gitMod.GitInfo },
    prCache: { [string]: gitMod.PrInfo },
    activeTab: string,
    diffScope: string,
    size: number,
    layoutCols: number?,
    layoutRows: number?,
    hoveredItem: string?,
    scrollOffset: number,
    needs: Needs,
    excludeIds: { [number]: boolean }?
): (any, number, InspectorRefs, { [any]: number }?)
    local w = math.max(20, math.min(80, size))
    local innerW = math.max(19, math.min(w, layoutCols or w)) - 1
    local rawRows = if layoutRows and layoutRows > 0 then layoutRows else tonumber(window.rows) or 45
    local visibleRows = math.max(2, math.min(256, math.floor(rawRows)))
    local lines = {}
    local refs: InspectorRefs = { files = {}, checks = {}, worktrees = {} }

    local activePane = window.active_pane ~= 0 and afterglow.panes(terminal, "pane", window.active_pane)[1] or nil
    local gitInfo = activePane and gitMod.lookupByCwd(gitCache, activePane.cwd) or nil
    local prInfo = (gitInfo and gitInfo.is_repo and gitInfo.label ~= "")
            and prCache[gitInfo.repo_root .. "|" .. gitInfo.label]
        or nil

    local tab = (activeTab == "pr" or activeTab == "worktrees" or activeTab == "needs") and activeTab or "changes"

    -- Row 1: Tab bar + refresh + close
    local chgCount = gitInfo and gitInfo.is_repo and (diffScope == "branch" and #gitInfo.branch_files or #gitInfo.files) or 0
    local wtCount = gitInfo and gitInfo.is_repo and #(gitInfo.worktrees or {}) or 0
    local prDot = ""
    local prDotFg = T.text_muted
    if prInfo and prInfo.status == "ok" then
        if prInfo.fail > 0 then
            prDot = "✕"
            prDotFg = st.COLORS.error.text
        elseif prInfo.pending > 0 then
            prDot = "●"
            prDotFg = st.COLORS.working.text
        elseif prInfo.pass > 0 then
            prDot = "✓"
            prDotFg = st.COLORS.done.text
        end
    end

    local tabRuns = { { text = " ", bg = T.sidebar_bg } }
    local function addTab(id: string, label: string, extra: string?, extraFg: string?)
        local isAct = tab == id
        local item = "insp_tab:" .. id
        local isHover = hoveredItem == item
        local bg = isHover and T.hover_bg or (isAct and T.surface_hi or T.sidebar_bg)
        local fg = (isAct or isHover) and T.text_strong or T.text_muted
        table.insert(tabRuns, { text = " " .. label, fg = fg, bg = bg, bold = isAct, item = item })
        if extra and extra ~= "" then
            table.insert(tabRuns, { text = extra, fg = extraFg or T.accent, bg = bg, bold = isAct, item = item })
        end
        table.insert(tabRuns, { text = " ", bg = bg, item = item })
    end

    addTab("changes", innerW >= 30 and "Chg" or "Δ", chgCount > 0 and (" " .. tostring(chgCount)) or "", T.accent)
    addTab("pr", "PR", prDot ~= "" and (" " .. prDot) or "", prDotFg)
    addTab("worktrees", innerW >= 30 and "WT" or "⎇", wtCount > 1 and (" " .. tostring(wtCount)) or "", T.text_muted)
    local needsN = M.needsCount(terminal, panesMeta, needs, excludeIds)
    addTab("needs", "▲", needsN > 0 and (" " .. tostring(needsN)) or "", st.COLORS.blocked.text)
    table.insert(tabRuns, { spacer = true, bg = T.sidebar_bg })
    local refHover = hoveredItem == "insp_refresh"
    local hideHover = hoveredItem == "hide_inspector"
    table.insert(tabRuns, { text = " ↻ ", fg = refHover and T.text_strong or T.text_muted, bg = refHover and T.hover_bg or T.sidebar_bg, item = "insp_refresh" })
    table.insert(tabRuns, { text = " × ", fg = hideHover and T.text_strong or T.text_muted, bg = hideHover and T.hover_bg or T.sidebar_bg, item = "hide_inspector" })
    table.insert(lines, withLeftBorder(tabRuns))

    -- Row 2: Context strip (repo / branch / ahead-behind)
    local ctxLeft = " Inspector"
    local ctxRight = ""
    if gitInfo and gitInfo.is_repo then
        ctxLeft = " ⎇ " .. (gitInfo.label ~= "" and gitInfo.label or gitInfo.repo_name)
        local ab = {}
        if gitInfo.ahead > 0 then
            table.insert(ab, "↑" .. tostring(gitInfo.ahead))
        end
        if gitInfo.behind > 0 then
            table.insert(ab, "↓" .. tostring(gitInfo.behind))
        end
        ctxRight = table.concat(ab, " ")
    elseif activePane then
        ctxLeft = " " .. st.paneLabel(activePane, panesMeta[activePane.id], terminal)
    end
    local rightW = st.displayWidth(ctxRight)
    local ctxRuns = {
        { text = st.truncate(ctxLeft, math.max(6, innerW - rightW - 2)), fg = T.accent, bg = T.header_bg, bold = true },
        { spacer = true, bg = T.header_bg },
    }
    if tab == "needs" then
        ctxRuns = {
            { text = " Needs you ", fg = st.COLORS.blocked.text, bg = T.header_bg, bold = true },
            { text = tostring(needsN), fg = T.text_muted, bg = T.header_bg },
        }
        if needs.subtitle then
            local room = innerW - 13 - #tostring(needsN)
            if room >= 6 then
                table.insert(ctxRuns, { text = st.truncate(" · " .. needs.subtitle, room), fg = T.text_muted, bg = T.header_bg })
            end
        end
        table.insert(ctxRuns, { spacer = true, bg = T.header_bg })
    elseif rightW > 0 then
        table.insert(ctxRuns, { text = ctxRight .. " ", fg = T.text_muted, bg = T.header_bg })
    end
    table.insert(lines, withLeftBorder(ctxRuns))
    table.insert(lines, ruleLine(innerW))

    -- Scrollable body
    local body = {}
    local function pushBody(runs)
        table.insert(body, runs)
    end
    -- Where the buttons of each request are, for the "Needs you" tab only.
    local answerRows: { [any]: number }? = nil
    local cards: { [number]: { number } }? = nil

    if tab == "changes" then
        buildChangesTab(pushBody, activePane, gitInfo, diffScope, innerW, hoveredItem, refs)
    elseif tab == "pr" then
        buildPrTab(pushBody, activePane, gitInfo, prInfo, innerW, hoveredItem, refs)
    elseif tab == "needs" then
        answerRows, cards = buildNeedsTab(pushBody, terminal, panesMeta, needs, innerW, hoveredItem, excludeIds)
    else
        buildWorktreesTab(pushBody, terminal, activePane, panesMeta, gitCache, gitInfo, innerW, hoveredItem, refs, excludeIds)
    end

    local bodyRows = math.max(0, visibleRows - #lines)
    local maxScroll = math.max(0, #body - bodyRows)
    local offset = math.max(0, math.min(maxScroll, math.floor(scrollOffset or 0)))
    -- The row of the dock, not of the body: the scroll and the size of the dock move the buttons too.
    if answerRows then
        for handle, row in pairs(answerRows) do
            answerRows[handle] = row - offset + #lines
        end
    end
    local runs, bytes = 0, 0
    for _, line in ipairs(lines) do
        local r, b = lineCost(line)
        runs += r
        bytes += b
    end
    local pad = blankLine()
    local padRuns, padBytes = lineCost(pad)
    -- The last row of the body that the dock shows.
    local lastShown = offset
    -- Whether the budget of the dock, not its rows, ended the body.
    local budgetCut = false
    for i = offset + 1, math.min(#body, offset + bodyRows) do
        local r, b = lineCost(body[i])
        local below = visibleRows - #lines - 1
        if runs + r + below * padRuns > MaxRuns or bytes + b + below * padBytes > MaxBytes then
            budgetCut = true
            break
        end
        table.insert(lines, body[i])
        runs += r
        bytes += b
        lastShown = i
    end
    while #lines < visibleRows do
        table.insert(lines, blankLine())
    end
    -- Where the card of each permission request is: a key allows only a call that the user can read whole.
    local cardView: { [number]: CardView }? = nil
    if cards then
        local views: { [number]: CardView } = {}
        cardView = views
        for handle, span in pairs(cards) do
            local whole = span[1] > offset and span[2] <= lastShown
            -- A card at the top of the tab that the budget cuts never shows whole, as a card with too many rows.
            local cutAtTop = budgetCut and span[1] == offset + 1 and not whole
            views[handle] = {
                top = span[1],
                whole = whole,
                fits = span[2] - span[1] + 1 <= bodyRows and not cutAtTop,
            }
        end
    end

    return {
        id = "fleet_inspector",
        edge = "right",
        size = w,
        scope = "window",
        hide_in_overview = true,
        fill = T.sidebar_bg,
        lines = lines,
    },
        offset,
        refs,
        answerRows,
        cardView
end

return M

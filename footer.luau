-- SPDX-FileCopyrightText: 2026 Phosphor Works Team
-- SPDX-License-Identifier: GPL-3.0-or-later

-- The unified 1-row bottom status bar: clickable slots, bots, tasks and PR
-- wait pills on the left, compact key hints in the middle, focused pane
-- Git/PR summary and pane count on the right. Switches to mode keys or hover
-- details when active.
local st = require("state")
local gitMod = require("git")
local T = st.THEME

local M = {}

local function formatShortcut(raw: string, leader: string, leaderLabel: string, compact: boolean): string
    local s = raw
    if leader ~= "" and leaderLabel ~= "" and string.sub(s, 1, #leader) == leader then
        local rest = string.sub(s, #leader + 1)
        if rest == "" or string.sub(rest, 1, 2) == ", " then
            s = leaderLabel .. rest
        end
    end
    s = string.gsub(s, ", ", " ")
    if compact then
        s = string.gsub(s, "Ctrl%+", "C-")
        s = string.gsub(s, "Shift%+", "S-")
        s = string.gsub(s, "Alt%+", "A-")
        s = string.gsub(s, "Meta%+", "M-")
    end
    return s
end

local function hintWidth(key: string?, label: string): number
    if key and key ~= "" then
        return st.displayWidth(" " .. key .. " ") + st.displayWidth(" " .. label .. "  ")
    end
    return st.displayWidth(" " .. label .. " ") + 1
end

local function hint(runs: { any }, key: string?, label: string, item: string?, hoveredItem: string?)
    local isHover = item ~= nil and hoveredItem == item
    if key and key ~= "" then
        table.insert(runs, {
            text = " " .. key .. " ",
            fg = isHover and T.text_strong or T.accent,
            bg = isHover and T.hover_bg or T.surface,
            bold = true,
            item = item,
        })
        table.insert(runs, {
            text = " " .. label .. "  ",
            fg = isHover and T.text_strong or T.text_muted,
            bg = T.bar_bg,
            item = item,
        })
    else
        table.insert(runs, {
            text = " " .. label .. " ",
            fg = isHover and T.text_strong or T.text_muted,
            bg = isHover and T.hover_bg or T.surface,
            item = item,
        })
        table.insert(runs, {
            text = " ",
            bg = T.bar_bg,
        })
    end
end

local function firstBinding(cmds: any, name: string): string?
    if type(cmds) ~= "table" then
        return nil
    end
    local list = cmds[name]
    if type(list) == "table" and type(list[1]) == "string" and list[1] ~= "" then
        return list[1]
    end
    return nil
end

local function pill(runs: { any }, text: string, fg: string, bg: string, item: string?, hoveredItem: string?, bold: boolean?)
    local isHover = item ~= nil and hoveredItem == item
    table.insert(runs, {
        text = text,
        fg = isHover and T.text_strong or fg,
        bg = isHover and T.hover_bg or bg,
        bold = bold == true,
        item = item,
    })
    table.insert(runs, { text = " ", bg = T.bar_bg })
end

-- Builds clickable status pills from panelData (e.g. `nocti fleet panel`) and
-- detached hidden agent sessions.
local function statusPills(
    panelData: any?,
    muxSessions: { st.MuxSession }?,
    hoveredItem: string?,
    budget: number
): ({ any }, number)
    local runs = {}
    local used = 0
    local function tryAdd(text: string, fg: string, bg: string, item: string, bold: boolean?): boolean
        local w = st.displayWidth(text) + 1
        if used + w > budget then
            return false
        end
        pill(runs, text, fg, bg, item, hoveredItem, bold)
        used += w
        return true
    end

    if type(panelData) == "table" then
        -- 1. Build slots pill (supports both `nocti fleet panel` array format and `{slots, waiting}` table)
        local slotList = nil
        local waiting = 0
        if type(panelData.slots) == "table" then
            if type(panelData.slots.slots) == "table" then
                slotList = panelData.slots.slots
                waiting = type(panelData.slots.waiting) == "table" and #panelData.slots.waiting or (tonumber(panelData.slots.waiting) or 0)
            else
                slotList = panelData.slots
                waiting = tonumber(panelData.waiting) or 0
            end
        end
        if type(slotList) == "table" and #slotList > 0 then
            local total = #slotList
            local held = 0
            local holderName = ""
            for _, sl in ipairs(slotList) do
                if type(sl) == "table" and (sl.state == "held" or sl.held == true) then
                    held += 1
                    if holderName == "" and type(sl.holder) == "string" and sl.holder ~= "" then
                        holderName = st.truncate(st.cleanText(sl.holder, 24), 14)
                    end
                end
            end
            local label = string.format(" Slots %d/%d", held, total)
            if waiting > 0 then
                label ..= string.format(" +%dw", waiting)
            elseif holderName ~= "" and budget >= 70 then
                label ..= " (" .. holderName .. ")"
            end
            label ..= " "
            local fg = held >= total and st.COLORS.blocked.text or (held > 0 and T.accent or T.text_muted)
            local bg = held >= total and st.COLORS.blocked.bg or T.surface
            tryAdd(label, fg, bg, "open_deck:ops", held > 0)
        end

        -- 2. Bots summary pill (counts live sessions from panelData.bots)
        local counts = type(panelData.counts) == "table" and panelData.counts or nil
        local botsTotal = (counts and tonumber(counts.bots_total)) or (type(panelData.bots) == "table" and #panelData.bots or 0)
        local botsRunning = (counts and tonumber(counts.bots_running)) or 0
        if botsRunning == 0 and type(panelData.bots) == "table" then
            for _, b in ipairs(panelData.bots) do
                if type(b) == "table" then
                    local liveStr = type(b.liveness) == "string" and string.lower(b.liveness) or ""
                    local statusStr = type(b.status) == "string" and string.lower(b.status) or ""
                    if b.ended ~= true and liveStr ~= "gone" and statusStr ~= "gone" then
                        if b.session == true or statusStr == "working" or statusStr == "running" or statusStr == "busy" then
                            botsRunning += 1
                        end
                    end
                end
            end
        end
        if botsTotal > 0 then
            local age = type(panelData.bot_session_age) == "string" and panelData.bot_session_age or ""
            local ageSuffix = age ~= "" and (" " .. st.truncate(st.cleanText(age, 12), 10)) or ""
            local label = string.format(" ● %d/%d bots%s ", botsRunning, botsTotal, ageSuffix)
            local fg = botsRunning > 0 and st.COLORS.working.text or T.text_muted
            tryAdd(label, fg, T.surface, "open_deck:bots", botsRunning > 0)
        end

        -- 3. Tasks summary pill (supports `nocti` keys `active`/`open` and `tasks_active`/`tasks_open`)
        if counts then
            local activeTasks = tonumber(counts.active or counts.tasks_active) or 0
            local openTasks = tonumber(counts.open or counts.tasks_open) or 0
            if activeTasks > 0 or openTasks > 0 then
                local parts = {}
                if activeTasks > 0 then
                    table.insert(parts, string.format("%d active", activeTasks))
                end
                if openTasks > 0 then
                    table.insert(parts, string.format("%d open", openTasks))
                end
                local label = " Tasks " .. table.concat(parts, " · ") .. " "
                local fg = openTasks > 0 and st.COLORS.blocked.text or T.accent
                local bg = openTasks > 0 and st.COLORS.blocked.bg or T.surface
                tryAdd(label, fg, bg, "open_deck:tasks", openTasks > 0)
            end
        end

        -- 4. PR waits pill (supports both `panelData.tabs.pr_waits.rows` and `panelData.waits`)
        local waits = nil
        if type(panelData.tabs) == "table" and type(panelData.tabs.pr_waits) == "table" then
            if panelData.tabs.pr_waits.count ~= "?" and type(panelData.tabs.pr_waits.rows) == "table" then
                waits = panelData.tabs.pr_waits.rows
            end
        elseif type(panelData.waits) == "table" then
            waits = panelData.waits
        end
        if waits and #waits > 0 then
            local label = string.format(" PRs %d● ", #waits)
            tryAdd(label, st.COLORS.working.text, T.surface, "open_deck:ops", true)
        end
    end

    -- 5. Hidden detached agent sessions (opens Ops tab where mux sessions live)
    local hiddenCount = 0
    for _, sess in ipairs(muxSessions or {}) do
        if sess.agent and not sess.attached then
            hiddenCount += 1
        end
    end
    if hiddenCount > 0 then
        local label = string.format(" ◇ %d hidden ", hiddenCount)
        tryAdd(label, T.mux_fg, T.mux_bg, "open_deck:ops", false)
    end

    return runs, used
end

function M.build(
    terminal: any,
    window: any,
    panesMeta: { [number]: st.PaneMeta },
    muxSessions: { st.MuxSession },
    sidebarHover: string?,
    footerHover: string?,
    activeMode: string?,
    dockCols: number?,
    keybinds: any?,
    config: any?,
    inspectorHover: string?,
    sidebarRefs: any?,
    inspectorRefs: any?,
    panelData: any?,
    focusedGit: gitMod.GitInfo?,
    focusedPr: gitMod.PrInfo?,
    excludeIds: { [number]: boolean }?
)
    local runs = {}
    local cols = dockCols or window.cols or 100

    if activeMode == "menu" then
        local badge = " ⚡ FLEET "
        local escKey = " Esc "
        local escLabel = " Close "
        local rightCols = st.displayWidth(escKey) + st.displayWidth(escLabel)
        table.insert(runs, { text = badge, fg = T.bar_bg, bg = T.accent, bold = true, item = "end_mode" })
        table.insert(runs, { text = " ", bg = T.bar_bg })
        local used = st.displayWidth(badge) + 1
        local leftBudget = math.max(0, cols - rightCols - 1)
        local menuSpecs = {
            { key = "k", label = "Deck", item = "open_deck" },
            { key = "a", label = "Triage", item = "open_triage" },
            { key = "d", label = "Overview", item = "open_overview" },
            { key = "g", label = "Spawn", item = "spawn_agent" },
            { key = "m", label = "Fan-out", item = "spawn_fanout" },
            { key = "v", label = "Diff", item = "open_diff" },
            { key = "i", label = "Inspector", item = "toggle_inspector" },
            { key = "w", label = "Worktrees", item = "open_worktrees" },
            { key = "c", label = "Git", item = "open_git_actions" },
            { key = "p", label = "PR", item = "open_pr_feedback" },
            { key = "b", label = "Sidebar", item = "toggle_sidebar" },
            { key = "r", label = "Mode", item = "toggle_sidebar_mode" },
            { key = "n", label = "Next", item = "next_attention" },
            { key = "1-9", label = "Pane", item = nil },
        }
        for _, sp in ipairs(menuSpecs) do
            local w = hintWidth(sp.key, sp.label)
            if used + w <= leftBudget then
                hint(runs, sp.key, sp.label, sp.item, footerHover)
                used += w
            end
        end
        table.insert(runs, { spacer = true, bg = T.bar_bg })
        local escHover = footerHover == "end_mode"
        table.insert(runs, {
            text = escKey,
            fg = escHover and T.text_strong or T.text,
            bg = escHover and T.hover_bg or T.surface,
            bold = true,
            item = "end_mode",
        })
        table.insert(runs, {
            text = escLabel,
            fg = escHover and T.text_strong or T.text_muted,
            bg = T.bar_bg,
            item = "end_mode",
        })
    elseif activeMode == "triage" then
        local activePane = window.active_pane ~= 0 and afterglow.panes(terminal, "pane", window.active_pane)[1] or nil
        local meta = activePane and panesMeta[activePane.id] or nil
        local stateName = activePane and st.paneState(activePane, meta) or "blocked"
        local palette = st.COLORS[stateName] or st.COLORS.blocked
        local label = activePane and st.truncate(st.paneLabel(activePane, meta, terminal), 32) or "agent"
        local badge = " " .. (st.ICON[stateName] or "▲") .. " " .. label .. " "
        local effDetail = st.effectiveDetail(meta)
        local detail = effDetail ~= "" and effDetail or (activePane and activePane.cwd or "Reviewing attention queue")
        table.insert(runs, { text = badge, fg = palette.fg, bg = palette.bg, bold = true, item = "end_mode" })
        table.insert(runs, { text = "  " .. st.truncate(detail, math.max(12, cols - st.displayWidth(badge) - 4)), fg = T.text, bg = T.bar_bg })
        table.insert(runs, { spacer = true, bg = T.bar_bg })
    elseif inspectorHover and inspectorRefs then
        local fileIdx = tonumber(string.match(inspectorHover, "^ifile:(%d+)$") or "")
        local chkIdx = tonumber(string.match(inspectorHover, "^ichk:(%d+)$") or "")
        local wtIdx = tonumber(string.match(inspectorHover, "^iwt:(%d+)$") or "")
        if fileIdx and inspectorRefs.files and inspectorRefs.files[fileIdx] then
            local f = inspectorRefs.files[fileIdx]
            local badge = " " .. f.entry.status .. " " .. st.truncate(st.basename(f.entry.path), 24) .. " "
            local rightHint = " L:Diff File · R:Stage/Discard "
            local budget = math.max(10, cols - st.displayWidth(badge) - st.displayWidth(rightHint) - 4)
            table.insert(runs, { text = badge, fg = T.accent, bg = T.accent_bg, bold = true })
            table.insert(runs, { text = "  " .. st.truncate(f.entry.path, budget), fg = T.text, bg = T.bar_bg })
            table.insert(runs, { spacer = true, bg = T.bar_bg })
            table.insert(runs, { text = rightHint, fg = T.text_subtle, bg = T.bar_bg })
        elseif chkIdx and inspectorRefs.checks and inspectorRefs.checks[chkIdx] then
            local chk = inspectorRefs.checks[chkIdx]
            local pal = chk.bucket == "fail" and st.COLORS.error or (chk.bucket == "pending" and st.COLORS.working or st.COLORS.done)
            local badge = " " .. string.upper(chk.bucket) .. " "
            local rightHint = chk.bucket == "fail" and " L:Send Logs to Agent · R:Menu " or " L:Open Check · R:Menu "
            local budget = math.max(10, cols - st.displayWidth(badge) - st.displayWidth(rightHint) - 4)
            table.insert(runs, { text = badge, fg = pal.fg, bg = pal.bg, bold = true })
            table.insert(runs, { text = "  " .. st.truncate(chk.name, budget), fg = T.text, bg = T.bar_bg })
            table.insert(runs, { spacer = true, bg = T.bar_bg })
            table.insert(runs, { text = rightHint, fg = T.text_subtle, bg = T.bar_bg })
        elseif wtIdx and inspectorRefs.worktrees and inspectorRefs.worktrees[wtIdx] then
            local w = inspectorRefs.worktrees[wtIdx]
            local badge = " ⎇ " .. st.truncate(w.entry.branch, 24) .. " "
            local rightHint = w.pane_id and " L:Focus · R:Worktree Menu " or " L:Spawn Here · R:Worktree Menu "
            local budget = math.max(10, cols - st.displayWidth(badge) - st.displayWidth(rightHint) - 4)
            table.insert(runs, { text = badge, fg = T.accent, bg = T.accent_bg, bold = true })
            table.insert(runs, { text = "  " .. st.truncate(w.entry.path, budget), fg = T.text, bg = T.bar_bg })
            table.insert(runs, { spacer = true, bg = T.bar_bg })
            table.insert(runs, { text = rightHint, fg = T.text_subtle, bg = T.bar_bg })
        end
    elseif sidebarHover then
        if sidebarHover == "sidebar_resize" then
            table.insert(runs, { text = " ⬌ Resize Rail ", fg = T.accent, bg = T.accent_bg, bold = true })
            table.insert(runs, { text = "  Drag left or right to resize the fleet rail (24-64 cols)", fg = T.text, bg = T.bar_bg })
            table.insert(runs, { spacer = true, bg = T.bar_bg })
        end
        local paneIdStr = string.match(sidebarHover, "^pane:(%d+)$")
        local subPaneStr, subHandle = string.match(sidebarHover, "^sub:(%d+):(%d+)$")
        local muxHandle = tonumber(string.match(sidebarHover, "^mux:(%d+)$") or "")
        local wtHandle = tonumber(string.match(sidebarHover, "^wt:(%d+)$") or "")
        local repoHandle = tonumber(string.match(sidebarHover, "^repo_wt:(%d+)$") or "")
        if wtHandle and sidebarRefs and sidebarRefs.worktrees and sidebarRefs.worktrees[wtHandle] then
            local wt = sidebarRefs.worktrees[wtHandle]
            local badge = " ⎇ " .. st.truncate(wt.branch, 28) .. " "
            local rightHint = wt.pane_id and " L:Focus · R:Worktree Menu " or " L:Spawn Here · R:Worktree Menu "
            local budget = math.max(10, cols - st.displayWidth(badge) - st.displayWidth(rightHint) - 4)
            table.insert(runs, { text = badge, fg = T.accent, bg = T.accent_bg, bold = true })
            table.insert(runs, { text = "  " .. st.truncate(wt.path, budget), fg = T.text, bg = T.bar_bg })
            table.insert(runs, { spacer = true, bg = T.bar_bg })
            table.insert(runs, { text = rightHint, fg = T.text_subtle, bg = T.bar_bg })
        elseif repoHandle and sidebarRefs and sidebarRefs.repos and sidebarRefs.repos[repoHandle] then
            local r = sidebarRefs.repos[repoHandle]
            table.insert(runs, { text = " + Worktree ", fg = T.accent, bg = T.accent_bg, bold = true })
            table.insert(runs, { text = "  Create a new Git worktree in " .. st.truncate(r.repo_name, 32), fg = T.text, bg = T.bar_bg })
            table.insert(runs, { spacer = true, bg = T.bar_bg })
        elseif subPaneStr and subHandle then
            local paneId = tonumber(subPaneStr)
            local p = paneId and afterglow.panes(terminal, "pane", paneId)[1] or nil
            local meta = paneId and panesMeta[paneId] or nil
            local sa = st.subagentByHandle(meta, tonumber(subHandle))
            if p and sa then
                local palette = st.COLORS[sa.state] or st.COLORS.idle
                local badge = " " .. (st.ICON[sa.state] or "○") .. " " .. st.truncate(st.paneLabel(p, meta, terminal), 24) .. " › " .. st.truncate(sa.name, 32) .. " "
                table.insert(runs, { text = badge, fg = palette.fg, bg = palette.bg, bold = true })
                local msg = sa.text ~= "" and sa.text or (st.LABEL[sa.state] or "WORKING")
                local rightHint = " L:Focus Parent · R:Menu "
                local msgBudget = math.max(10, cols - st.displayWidth(badge) - st.displayWidth(rightHint) - 4)
                table.insert(runs, { text = "  " .. st.truncate(msg, msgBudget), fg = T.text, bg = T.bar_bg })
                table.insert(runs, { spacer = true, bg = T.bar_bg })
                table.insert(runs, { text = rightHint, fg = T.text_subtle, bg = T.bar_bg })
            end
        elseif paneIdStr then
            local paneId = tonumber(paneIdStr)
            local p = paneId and afterglow.panes(terminal, "pane", paneId)[1] or nil
            local meta = paneId and panesMeta[paneId] or nil
            if p then
                local stateName = st.paneState(p, meta)
                local palette = st.COLORS[stateName] or st.COLORS.idle
                local badge = " " .. (st.ICON[stateName] or "○") .. " " .. st.truncate(st.paneLabel(p, meta, terminal), 32) .. " "
                table.insert(runs, { text = badge, fg = palette.fg, bg = palette.bg, bold = true })
                local effDetail = st.effectiveDetail(meta)
                local activeSubs = st.activeSubagentCount(meta)
                local msg = effDetail ~= "" and effDetail or (p.cwd or "")
                if activeSubs > 0 then
                    msg = string.format("↳%d sub · %s", activeSubs, msg)
                end
                local rightHint = " L:Focus · R:Menu · M:Close "
                local msgBudget = math.max(10, cols - st.displayWidth(badge) - st.displayWidth(rightHint) - 4)
                table.insert(runs, { text = "  " .. st.truncate(msg, msgBudget), fg = T.text, bg = T.bar_bg })
                table.insert(runs, { spacer = true, bg = T.bar_bg })
                table.insert(runs, { text = rightHint, fg = T.text_subtle, bg = T.bar_bg })
            end
        elseif muxHandle then
            local sess = st.muxByHandle(muxSessions, muxHandle)
            if sess then
                local badge = " ◆ mux:" .. st.truncate(sess.name, 32) .. " "
                table.insert(runs, { text = badge, fg = T.mux_fg, bg = T.mux_bg, bold = true })
                local detail = sess.attention_text ~= "" and sess.attention_text
                    or string.format("%d panes · %d working · %d blocked · %d done", sess.panes, sess.working, sess.blocked, sess.done)
                local rightHint = " L:Attach · R:Menu · M:Kill "
                local msgBudget = math.max(10, cols - st.displayWidth(badge) - st.displayWidth(rightHint) - 4)
                table.insert(runs, { text = "  " .. st.truncate(detail, msgBudget), fg = T.text, bg = T.bar_bg })
                table.insert(runs, { spacer = true, bg = T.bar_bg })
                table.insert(runs, { text = rightHint, fg = T.text_subtle, bg = T.bar_bg })
            end
        end
    end

    if #runs == 0 then
        local counts = st.counts(terminal, panesMeta, excludeIds)
        local summary = (counts.subagents or 0) > 0
            and string.format("%d %s · ↳%d ", counts.total, counts.total == 1 and "pane" or "panes", counts.subagents)
            or string.format("%d %s ", counts.total, counts.total == 1 and "pane" or "panes")

        -- Focused pane Git / PR badge on the right side
        local gitRuns = {}
        local gitW = 0
        if focusedGit and focusedGit.is_repo and focusedGit.label ~= "" then
            local parts = { " ⎇ " .. st.truncate(focusedGit.label, 18) }
            if focusedGit.stat and focusedGit.stat ~= "" then
                table.insert(parts, focusedGit.stat)
            end
            local prTag = gitMod.prBadge(focusedPr)
            if prTag ~= "" then
                table.insert(parts, prTag)
            end
            local gitText = table.concat(parts, " ") .. " "
            local gitHover = footerHover == "open_diff"
            gitW = st.displayWidth(gitText) + 1
            table.insert(gitRuns, {
                text = gitText,
                fg = gitHover and T.text_strong or T.text_muted,
                bg = gitHover and T.hover_bg or T.surface,
                item = "open_diff",
            })
            table.insert(gitRuns, { text = " ", bg = T.bar_bg })
        end

        local rightCols = st.displayWidth(summary) + 3 + gitW
        local leftBudget = math.max(0, cols - rightCols - 1)
        if leftBudget < 24 and gitW > 0 then
            gitRuns = {}
            gitW = 0
            rightCols = st.displayWidth(summary) + 3
            leftBudget = math.max(0, cols - rightCols - 1)
        end

        table.insert(runs, { text = " ", bg = T.bar_bg })
        local used = 1

        -- Status pills first (Slots, Bots, Tasks, PRs, Hidden sessions)
        local pillRuns, pillUsed = statusPills(panelData, muxSessions, footerHover, math.max(0, leftBudget - 1))
        for _, r in ipairs(pillRuns) do
            table.insert(runs, r)
        end
        used += pillUsed

        -- Compact key hints fill remaining space cleanly
        local cmds = (keybinds and keybinds.commands) or {}
        local leader = (keybinds and type(keybinds.leader) == "string") and keybinds.leader or ""
        local leaderLabel = (config and type(config.leader_label) == "string") and config.leader_label or ""

        local entries = {}
        table.insert(entries, { raw = firstBinding(cmds, "deck"), label = "Deck", item = "open_deck" })
        table.insert(entries, { raw = firstBinding(cmds, "tasks"), label = "Tasks", item = "open_deck:tasks" })
        table.insert(entries, { raw = firstBinding(cmds, "triage"), label = "Triage", item = "open_triage" })
        local menuRaw = firstBinding(cmds, "menu")
        if menuRaw then
            table.insert(entries, { raw = menuRaw, label = "Menu", item = "open_menu" })
        end
        table.insert(entries, { raw = firstBinding(cmds, "spawn"), label = "Spawn", item = "spawn_agent" })
        table.insert(entries, { raw = firstBinding(cmds, "diff"), label = "Diff", item = "open_diff" })
        for _, spec in ipairs({ { "allow", "Allow" }, { "deny", "Deny" }, { "focus-need", "Focus" }, { "hide-tab", "Hide" } }) do
            local raw = firstBinding(cmds, spec[1])
            if raw then
                table.insert(entries, { raw = raw, label = spec[2] })
            end
        end
        local hints = (config and type(config.footer_hints) == "table") and config.footer_hints or {}
        for _, h in ipairs(hints) do
            table.insert(entries, { keys = h.keys, label = h.label })
        end
        local note = (config and type(config.footer_note) == "string" and config.footer_note ~= "")
                and (st.truncate(config.footer_note, 64) .. "  ")
            or nil
        local hintBudget = leftBudget - (note and st.displayWidth(note) or 0)

        local wideTotal = used
        for _, e in ipairs(entries) do
            local k = e.keys or (e.raw and formatShortcut(e.raw, leader, leaderLabel, false) or nil)
            wideTotal += hintWidth(k, e.label)
        end
        local compact = wideTotal > hintBudget

        for _, e in ipairs(entries) do
            local k = e.keys or (e.raw and formatShortcut(e.raw, leader, leaderLabel, compact) or nil)
            local itemW = hintWidth(k, e.label)
            if used + itemW <= hintBudget then
                hint(runs, k, e.label, e.item, footerHover)
                used += itemW
            end
        end

        table.insert(runs, { spacer = true, bg = T.bar_bg })
        if note and used + st.displayWidth(note) <= cols - rightCols then
            table.insert(runs, { text = note, fg = T.text_muted, bg = T.bar_bg })
        end
        for _, r in ipairs(gitRuns) do
            table.insert(runs, r)
        end
        if cols >= st.displayWidth(summary) + 5 then
            table.insert(runs, { text = summary, fg = T.text_subtle, bg = T.bar_bg })
        end
        local hideHover = footerHover == "hide_footer"
        table.insert(runs, {
            text = " × ",
            fg = hideHover and T.text_strong or T.text_muted,
            bg = hideHover and T.hover_bg or T.bar_bg,
            item = "hide_footer",
        })
    end

    return {
        id = "fleet_footer",
        edge = "bottom",
        size = 1,
        hide_in_overview = true,
        scope = "window",
        fill = T.bar_bg,
        lines = { runs },
    }
end

return M

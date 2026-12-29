-- SPDX-FileCopyrightText: 2026 Phosphor Works Team
-- SPDX-License-Identifier: GPL-3.0-or-later

-- Agent Fleet shows the agents that run in panes and in mux sessions: a
-- worktree-grouped left sidebar, a right Changes/PR/Worktrees inspector, a top
-- bar, a footer and a header on each pane. Key modes triage agents and drive
-- the pane overview, dialogs start agents (including agy and parallel fan-out)
-- in Git worktrees, an interactive diff overlay sends inline review comments
-- back to agents, and signals give each pane's state to the rim shader pack.
local json = require("json")
local st = require("state")
local gitMod = require("git")
local wtMod = require("worktree")
local sidebar = require("sidebar")
local inspector = require("inspector")
local topbar = require("topbar")
local footer = require("footer")
local paneHeader = require("pane_header")
local triageMod = require("triage")
local overviewMod = require("overview_mode")
local spawnMod = require("spawn")
local fleetMenu = require("fleet_menu")
local reqMod = require("requests")
local extMod = require("external")
local deckMod = require("deck")
local theme = require("theme")

local script = {
    metadata = {
        id = "agent-fleet",
        name = "Agent Fleet",
    },
}

-- The options and their defaults, as package.json gives them. A value of
-- the wrong type, or that is not finite, takes the default. A number goes
-- into its range.
local Opts: { [string]: any } = {}
Opts.Defaults = {
    sidebar = true,
    sidebar_width = 38,
    sidebar_mode = "worktree",
    inspector = false,
    inspector_width = 40,
    inspector_tab = "changes",
    topbar = true,
    footer = true,
    pane_headers = true,
    git = true,
    git_refresh_seconds = 15,
    diff_base = "",
    diff_side_by_side = false,
    pr_status = true,
    pr_refresh_seconds = 60,
    ports = true,
    port_poll_seconds = 10,
    subagent_scan = true,
    subagent_scan_seconds = 3,
    pulses = true,
    leader_label = "",
    overview_hints = true,
    approve_text = "1\n",
    deny_text = "\27",
    request_wait_seconds = 300,
    held_request_wait_seconds = 30,
    needs_command = {},
    needs_refresh_seconds = 30,
    sections = {},
    panel_command = {},
    panel_refresh_seconds = 15,
    remote_slots_poll_seconds = 20,
    dispatch_command = {},
    dispatch_refresh_seconds = 15,
    dispatch_watch = "",
    auto_spawn = true,
    auto_spawn_open = "tab",
    dashboard = "tab",
    dashboard_view = "grid",
    dashboard_refresh_seconds = 2,
    footer_hints = {},
    footer_note = "",
    signal_channel = 6,
    agent_sessions = false,
    default_agent = "",
    agents = {},
    worktree_dir = ".worktrees",
    worktree_setup_cmd = "",
    review_submit_mode = "ask",
}
Opts.Ranges = {
    sidebar_width = { 24, 64 },
    inspector_width = { 20, 80 },
    git_refresh_seconds = { 5, 300 },
    pr_refresh_seconds = { 15, 600 },
    port_poll_seconds = { 5, 120 },
    subagent_scan_seconds = { 2, 30 },
    request_wait_seconds = { 5, 540 },
    held_request_wait_seconds = { 5, 120 },
    needs_refresh_seconds = { 5, 300 },
    panel_refresh_seconds = { 5, 300 },
    remote_slots_poll_seconds = { 0, 300 },
    dispatch_refresh_seconds = { 5, 300 },
    dashboard_refresh_seconds = { 1, 60 },
    signal_channel = { 0, 7 },
}
Opts.MaxTextOption = {
    leader_label = 16,
    approve_text = 64,
    deny_text = 64,
    diff_base = 64,
    default_agent = 64,
    worktree_dir = 128,
    worktree_setup_cmd = 256,
    footer_note = 96,
    dispatch_watch = 4096,
}
Opts.EnumOptions = {
    sidebar_mode = { worktree = true, window = true },
    inspector_tab = { changes = true, pr = true, worktrees = true, needs = true },
    review_submit_mode = { ask = true, submit = true, paste = true },
    auto_spawn_open = { tab = true, detached = true },
    dashboard = { tab = true, overlay = true, off = true },
    dashboard_view = { grid = true, table = true },
}
Opts.NoControlText = {
    leader_label = true,
    diff_base = true,
    default_agent = true,
    worktree_dir = true,
    worktree_setup_cmd = true,
    footer_note = true,
    dispatch_watch = true,
}

-- The entries of the option footer_hints: at most 8, each with the text of
-- its keys and a label. An entry of another shape is left out.
Opts.MaxFooterHints = 8
local function normalizeHints(raw: { any }): { { keys: string, label: string } }
    local out = {}
    for _, entry in ipairs(raw) do
        if #out >= Opts.MaxFooterHints then
            break
        end
        if type(entry) == "table" then
            local keys, label = entry.keys, entry.label
            if type(keys) == "string" and type(label) == "string" and keys ~= "" and label ~= ""
                and #keys <= 16 and #label <= 24 and not string.find(keys, "%c") and not string.find(label, "%c") then
                table.insert(out, { keys = keys, label = label })
            end
        end
    end
    return out
end

local function normalizeConfig(raw: any): { [string]: any }
    local source = type(raw) == "table" and raw or {}
    local out: { [string]: any } = {}
    for key, default in pairs(Opts.Defaults) do
        local v = source[key]
        if type(default) == "boolean" then
            out[key] = if type(v) == "boolean" then v else default
        elseif type(default) == "number" then
            local range = Opts.Ranges[key]
            if type(v) == "number" and v == v and v > -math.huge and v < math.huge then
                out[key] = math.clamp(math.floor(v), range[1], range[2])
            else
                out[key] = default
            end
        elseif type(default) == "table" then
            out[key] = if type(v) == "table" then v else {}
        elseif Opts.EnumOptions[key] then
            out[key] = if type(v) == "string" and Opts.EnumOptions[key][v] then v else default
        else
            local ok = type(v) == "string" and #v <= (Opts.MaxTextOption[key] or 64)
            if ok and Opts.NoControlText[key] and string.find(v, "%c") then
                ok = false
            end
            out[key] = if ok then v else default
        end
    end
    out.footer_hints = normalizeHints(out.footer_hints)
    -- The dashboard shows the fleet, so the sidebar shows only without it, unless the user set the option.
    if type(source.sidebar) ~= "boolean" then
        out.sidebar = out.dashboard == "off"
    end
    if out.remote_slots_poll_seconds > 0 and out.remote_slots_poll_seconds < 5 then
        out.remote_slots_poll_seconds = 5
    end
    return out
end

local config: { [string]: any } = normalizeConfig(nil)
local keybinds: { leader: string, commands: { [string]: { string } } } = { leader = "", commands = {} }
local packageAssets: { [string]: string } = {}
local packageHome: string = ""
local State: { [string]: any } = {
    persisted = {},
    stateRevision = 0,
    saveInFlightTick = nil,
}
local Lim: { [string]: any } = {
    SaveLostTicks = 5,
    MaxSaveRetries = 2,
    MaxEffectsPerCall = 64,
    EffectBudget = 18,
    DockBudget = 56,
    ReserveEffects = 6,
    DrawMs = 150,
    DrawRepeatMs = 250,
    JobTimeoutTicks = 30,
    HideCheck = "hide-check",
    HideCheckMs = 1500,
    BadNeedsCommand = "needs_command is not a list of 1 to 64 strings",
    ToggleNames = { "sidebar", "inspector", "topbar", "footer", "pane_headers" },
    BlockKindText = {
        permission = "Needs permission",
        question = "Has a question",
        auth = "Needs authentication",
    },
    FocusSources = { palette = true, key = true },
    NoPane = "no pane: run the command in a pane of Afterglow",
    BudgetFree = {
        sleep = true,
        end_key_mode = true,
        cancel = true,
        undock = true,
        output = true,
        output_error = true,
        exit = true,
        release_shader = true,
    },
}
State.savePending = false
State.saveRetries = 0
local tick: number = 0

local UI: { [string]: any } = {
    sidebar = true,
    sidebarMode = "worktree",
    inspector = false,
    topbar = true,
    footer = true,
    headers = true,
}
local ds = deckMod.new()

local panesMeta: { [number]: st.PaneMeta } = {}
-- The requests that wait for the user. They are in this table only: not in
-- the saved state, not in a user variable and not in a log.
local requests = reqMod.new()
-- The rows of the command of needs_command, and when it ran last.
State.needRows = {}
State.needGeneration = 0
-- The subtitle of the last output of the needs command, for the header of the tab.
State.needSubtitle = nil
State.needTone = nil
State.lastNeedsRun = -999

-- Replaces the rows of the needs command. The items of the old rows name the
-- old generation, so a click on them runs nothing of the new rows.
State.needSignature = ""
local function setNeedRows(rows: { extMod.Row })
    -- The same rows keep their generation, so a refresh with no news takes no click away.
    local signature = extMod.signature(rows)
    if signature == State.needSignature and #rows == #State.needRows then
        return
    end
    State.needSignature = signature
    State.needRows = rows
    State.needGeneration += 1
end
-- The pane whose user variable @p link names, or nil. Skips dashboard panes and
-- prefers focused or active panes when multiple panes share a variable value.
local function paneOfLink(link: { name: string, value: string }?, terminal: any): any?
    if not link then
        return nil
    end
    local best: any? = nil
    local bestScore = -1
    for _, pane in ipairs(terminal.panes or {}) do
        if deckMod.isDashboardPane(ds, pane.id) then
            continue
        end
        local meta = panesMeta[pane.id]
        if meta and meta.liveness ~= "gone" and meta.vars[link.name] == link.value then
            local score = (pane.focused and 100 or 0) + (st.PRIORITY[st.effectiveState(meta)] or 0)
            if score > bestScore then
                best = pane
                bestScore = score
            end
        end
    end
    return best
end

-- The sections of the sidebar from the option `sections`.
local sections: { extMod.Source } = {}
local muxSessions: { st.MuxSession } = {}
local triage = triageMod.new()
-- Whether the user started the key mode that is active: with a key, the palette, a menu or a click.
local modeByUser: boolean = false
local overviewState = overviewMod.new()
local menuState = fleetMenu.new()

-- Per-window UI state (not saved: window IDs restart with Afterglow).
local W: { [string]: any } = {
    sidebar = {},
    inspector = {},
    inspectorTab = {},
    inspectorScope = {},
    topbar = {},
    footer = {},
    headers = {},
    sidebarWidths = {},
    sidebarHeights = {},
    inspectorWidths = {},
    inspectorHeights = {},
    topbarWidths = {},
    footerWidths = {},
    sidebarScroll = {},
    inspectorScroll = {},
-- The cards of the permission requests in the "Needs you" tab of each window
-- at its last draw, by handle. A window that hides the tab has none.
    shownCards = {},
    sidebarRefs = {},
    inspectorRefs = {},
    hovered = {},
}

State.lastDockKey = {}
State.lastSignal = {}
State.lastSignalChannel = config.signal_channel
State.installedAgentsCache = nil

------------------------------------------------------------------------------
-- Host effect and dock budgets
-- Budget constants live in Lim.
State.spentEffects = { 0, 0 }
State.spentDocks = { 0, 0 }

local function hasRoom(kind: string, reserve: number?): boolean
    if Lim.BudgetFree[kind] then
        return true
    end
    if kind == "dock" then
        return State.spentDocks[1] + State.spentDocks[2] < Lim.DockBudget
    end
    return State.spentEffects[1] + State.spentEffects[2] + (reserve or 0) < Lim.EffectBudget
end

local function spend(effect: any)
    if Lim.BudgetFree[effect.kind] then
        return
    end
    if effect.kind == "dock" then
        State.spentDocks[1] += 1
    else
        State.spentEffects[1] += 1
    end
end

local function add(out: { any }, effect: any?): boolean
    if effect == nil then
        return true
    end
    if #out >= Lim.MaxEffectsPerCall then
        return false
    end
    table.insert(out, effect)
    spend(effect)
    return true
end

local function addBackground(out: { any }, effect: any, reserve: number?): boolean
    if #out >= Lim.MaxEffectsPerCall - 8 or not hasRoom(effect.kind, reserve or Lim.ReserveEffects) then
        return false
    end
    table.insert(out, effect)
    spend(effect)
    return true
end

-- Budget-aware adder for worker lease/state `exec` ops (uses full EffectBudget
-- with zero background reserve, without bypassing the per-window cap).
local function addWorker(out: { any }, effect: any): boolean
    if #out >= Lim.MaxEffectsPerCall or not hasRoom(effect.kind, 0) then
        return false
    end
    return add(out, effect)
end

local function awaitFresh(effect: any, terminal: any): (any?, any?, any)
    spend(effect)
    local data, err, res = afterglow.await(effect)
    return data, err, (res and res.terminal) or terminal
end

local function fail(ev: any, message: string, code: number?): { any }
    return { afterglow.output_error(ev, message .. "\n"), afterglow.exit(ev, code or 1) }
end

------------------------------------------------------------------------------
-- Docks and caches

local function sidebarOn(winId: number): boolean
    if W.sidebar[winId] ~= nil then
        return W.sidebar[winId]
    end
    return UI.sidebar
end

local function inspectorOn(winId: number): boolean
    if W.inspector[winId] ~= nil then
        return W.inspector[winId]
    end
    return UI.inspector
end

local function inspectorTabFor(winId: number): string
    return W.inspectorTab[winId] or config.inspector_tab or "changes"
end

local function inspectorScopeFor(winId: number): string
    return W.inspectorScope[winId] or "working"
end

local function topbarOn(winId: number): boolean
    if W.topbar[winId] ~= nil then
        return W.topbar[winId]
    end
    return UI.topbar
end

local function footerOn(winId: number): boolean
    if W.footer[winId] ~= nil then
        return W.footer[winId]
    end
    return UI.footer
end

local function headersOn(winId: number): boolean
    if W.headers[winId] ~= nil then
        return W.headers[winId]
    end
    return UI.headers
end

State.dirty = false
State.drawArmedTick = nil

-- Async caches: cwd -> GitInfo, "repo_root|branch" -> PrInfo
local Async: { [string]: any } = {
    gitCache = {},
    prCache = {},
    ghMissing = false,
    jobs = {},
    backoffUntil = {},
    failures = {},
    gitJobCwd = nil,
    ghJobKey = nil,
    ghBatchKeys = nil,
    lastPortPoll = -999,
    lastLivenessPoll = -999,
    livenessStartTick = 0,
    subscanQueue = {},
    lastSubscan = -999,
}

function Async.dropSubscan(pid: number)
    Async.jobs["subscan:" .. tostring(pid)] = nil
    for i = #Async.subscanQueue, 1, -1 do
        if Async.subscanQueue[i] == pid then
            table.remove(Async.subscanQueue, i)
        end
    end
end


local function jobRunning(name: string): boolean
    local started = Async.jobs[name]
    if started == nil then
        return false
    end
    if tick - started > Lim.JobTimeoutTicks then
        Async.jobs[name] = nil
        return false
    end
    return true
end

local function jobEnded(name: string, ok: boolean, baseSeconds: number)
    Async.jobs[name] = nil
    if ok then
        Async.failures[name] = nil
        Async.backoffUntil[name] = nil
    else
        local n = (Async.failures[name] or 0) + 1
        Async.failures[name] = n
        Async.backoffUntil[name] = tick + math.min(600, baseSeconds * 2 ^ math.min(n, 8))
    end
end

local function backedOff(name: string): boolean
    return Async.backoffUntil[name] ~= nil and tick < Async.backoffUntil[name]
end

local function prKeyFor(gitInfo: gitMod.GitInfo?): string?
    if not gitInfo or not gitInfo.is_repo or gitInfo.repo_root == "" or gitInfo.label == "" then
        return nil
    end
    if string.sub(gitInfo.label, 1, 1) == "(" then
        return nil
    end
    return gitInfo.repo_root .. "|" .. gitInfo.label
end

local function lookupPr(gitInfo: gitMod.GitInfo?): gitMod.PrInfo?
    local key = prKeyFor(gitInfo)
    return key and Async.prCache[key] or nil
end

local function invalidateGit(cwd: string?, includePr: boolean?)
    if not cwd or cwd == "" then
        return
    end
    local g = gitMod.lookupByCwd(Async.gitCache, cwd)
    local targetWt = (g and g.wt_root ~= "") and g.wt_root or nil
    local targetRepo = (g and g.repo_root ~= "") and g.repo_root or nil
    if g then
        g.tick = -999
        if includePr then
            local key = prKeyFor(g)
            if key and Async.prCache[key] then
                Async.prCache[key].tick = -999
            end
        end
    end
    for _, cached in pairs(Async.gitCache) do
        if cached and cached.is_repo and ((targetWt and cached.wt_root == targetWt) or (targetRepo and cached.repo_root == targetRepo)) then
            cached.tick = -999
            if includePr then
                local key = prKeyFor(cached)
                if key and Async.prCache[key] then
                    Async.prCache[key].tick = -999
                end
            end
        end
    end
end

local function dockKey(spec: any?): string
    if not spec then
        return ""
    end
    local parts = {
        tostring(spec.id),
        tostring(spec.edge),
        tostring(spec.size or 1),
        tostring(spec.scope),
        tostring(spec.tab_bar),
        tostring(spec.hide_in_overview),
        tostring(spec.fill),
    }
    for _, line in ipairs(spec.lines or {}) do
        local lp = {}
        for _, run in ipairs(line) do
            table.insert(
                lp,
                table.concat({
                    run.text or "~",
                    tostring(run.fg),
                    tostring(run.bg),
                    tostring(run.bold),
                    tostring(run.italic),
                    tostring(run.underline),
                    tostring(run.spacer),
                    tostring(run.item),
                }, "\1")
            )
        end
        table.insert(parts, table.concat(lp, "\2"))
    end
    return table.concat(parts, "\3")
end

local function windowPane(terminal: any, window: any)
    local anyPane = nil
    for _, pane in ipairs(terminal.panes) do
        if pane.id == window.active_pane then
            return pane
        end
        if pane.window == window.id then
            anyPane = anyPane or pane
        end
    end
    return anyPane
end

local function activeModeFor(window: any): string?
    if menuState.active and menuState.window_id == window.id then
        return "menu"
    end
    if triage.active and triage.window_id == window.id then
        return "triage"
    end
    return nil
end

local function flushSignals(out: { any }, terminal: any, limit: number): boolean
    if State.lastSignalChannel ~= config.signal_channel then
        for id, value in pairs(State.lastSignal) do
            if value ~= 0 then
                if #out >= limit or not hasRoom("signal", 2) then
                    return true
                end
                add(out, afterglow.signal(id, State.lastSignalChannel, 0))
                State.lastSignal[id] = 0
            end
        end
        State.lastSignalChannel = config.signal_channel
        State.lastSignal = {}
    end
    local left = false
    for _, pane in ipairs(terminal.panes) do
        local want = st.SIGNAL[st.paneState(pane, panesMeta[pane.id])] or 0
        if State.lastSignal[pane.id] ~= want then
            if #out < limit and hasRoom("signal", 2) then
                add(out, afterglow.signal(pane, config.signal_channel, want))
                State.lastSignal[pane.id] = want
            else
                left = true
            end
        end
    end
    return left
end

local function flush(out: { any }, terminal: any, limit: number?): number
    local cap = math.min(limit or Lim.MaxEffectsPerCall, Lim.MaxEffectsPerCall)
    local before = #out
    st.prune(panesMeta, terminal)
    deckMod.syncDashboardTabs(ds, terminal)
    local dashboardIds = deckMod.dashboardIds(ds)
    overviewMod.sync(overviewState, terminal)
    local left = flushSignals(out, terminal, cap)

    local needs: inspector.Needs = { requests = reqMod.open(requests), rows = State.needRows, generation = State.needGeneration, subtitle = State.needSubtitle, tone = State.needTone }
    needs.merge = inspector.merge(panesMeta, needs.requests, State.needRows)
    -- The first request of each pane, for its header, and what the top bar
    -- counts past the blocked panes: the other requests and the rows.
    local firstRequest: { [number]: reqMod.Request } = {}
    -- A row inside the card of a request counts once, with its request.
    local extraNeeds = #State.needRows - (needs.merge :: inspector.Merge).count
    for _, req in ipairs(needs.requests) do
        if firstRequest[req.pane_id] then
            extraNeeds += 1
        else
            firstRequest[req.pane_id] = req
            -- As st.counts reads the state of the pane, so that no pane counts twice.
            local pane = afterglow.panes(terminal, "pane", req.pane_id)[1]
            if not pane or st.paneState(pane, panesMeta[req.pane_id]) ~= "blocked" then
                extraNeeds += 1
            end
        end
    end

    local liveWin: { [number]: boolean } = {}
    local livePane: { [number]: boolean } = {}
    -- The inspector of each window as this call builds it: the key of its dock, and where the
    -- "Needs you" tab has its entries.
    local tabLayouts: { [number]: { key: string, rows: { [any]: number }?, cards: { [number]: inspector.CardView }? } } = {}
    local pending: { { slot: string, key: string, effect: any } } = {}
    local function want(slot: string, spec: any?, anchor: any, id: string, scope: string?)
        if spec then
            local k = dockKey(spec)
            if k ~= State.lastDockKey[slot] then
                table.insert(pending, { slot = slot, key = k, effect = afterglow.dock(anchor, spec) })
            end
        elseif State.lastDockKey[slot] and State.lastDockKey[slot] ~= "" then
            table.insert(pending, { slot = slot, key = "", effect = afterglow.undock(anchor, id, scope) })
        end
    end

    local windows = table.clone(terminal.windows or {})
    table.sort(windows, function(a, b)
        if a.id == terminal.active_window or b.id == terminal.active_window then
            return a.id == terminal.active_window and b.id ~= terminal.active_window
        end
        return a.id < b.id
    end)
    -- The colors of each window's docks come from its theme. A pane of a
    -- window that the snapshot does not list has no colors, so it gets no
    -- header.
    local themeOf: { [number]: theme.Colors } = {}
    for _, window in ipairs(windows) do
        liveWin[window.id] = true
        themeOf[window.id] = theme.derive(window.theme)
        local anchor = windowPane(terminal, window)
        if anchor then
            st.useTheme(themeOf[window.id])
            local mode = activeModeFor(window)
            local w = tostring(window.id)
            local sbHoverKey = "window:" .. w .. ":fleet_sidebar"
            local inspHoverKey = "window:" .. w .. ":fleet_inspector"
            local tbHoverKey = "window:" .. w .. ":fleet_topbar"
            local ftHoverKey = "window:" .. w .. ":fleet_footer"

            local sbSpec = nil
            if sidebarOn(window.id) then
                local offset, refs
                sbSpec, offset, refs = sidebar.build(
                    terminal,
                    window,
                    panesMeta,
                    muxSessions,
                    Async.gitCache,
                    ds.sidebar_width[window.id] or config.sidebar_width,
                    W.sidebarWidths[window.id],
                    W.sidebarHeights[window.id],
                    W.hovered[sbHoverKey],
                    W.sidebarScroll[window.id] or 0,
                    tick,
                    UI.sidebarMode,
                    Async.prCache,
                    sections,
                    {
                        window = window.id,
                        linked = function(row: extMod.Row)
                            local pane = paneOfLink(row.pane_var, terminal)
                            return pane, pane and panesMeta[pane.id] or nil
                        end,
                        request = function(paneId: number): string?
                            local req = firstRequest[paneId]
                            return req and reqMod.summary(req) or nil
                        end,
                    },
                    dashboardIds
                )
                W.sidebarScroll[window.id] = offset
                W.sidebarRefs[window.id] = refs
            else
                W.sidebarRefs[window.id] = nil
            end

            local inspSpec = nil
            if inspectorOn(window.id) then
                local offset, irefs, answerRows, cardView
                inspSpec, offset, irefs, answerRows, cardView = inspector.build(
                    terminal,
                    window,
                    panesMeta,
                    Async.gitCache,
                    Async.prCache,
                    inspectorTabFor(window.id),
                    inspectorScopeFor(window.id),
                    config.inspector_width,
                    W.inspectorWidths[window.id],
                    W.inspectorHeights[window.id],
                    W.hovered[inspHoverKey],
                    W.inspectorScroll[window.id] or 0,
                    needs,
                    dashboardIds
                )
                W.inspectorScroll[window.id] = offset
                W.inspectorRefs[window.id] = irefs
                tabLayouts[window.id] = { key = dockKey(inspSpec), rows = answerRows, cards = cardView }
            else
                W.inspectorRefs[window.id] = nil
                tabLayouts[window.id] = { key = "", rows = nil, cards = nil }
            end

            local tbSpec = nil
            if topbarOn(window.id) then
                local tbFirst, tbLast
                local fleetPane = deckMod.dashboardPane(ds, terminal, window.id)
                tbSpec, tbFirst, tbLast = topbar.build(
                    terminal,
                    window,
                    panesMeta,
                    muxSessions,
                    W.hovered[tbHoverKey],
                    mode,
                    W.topbarWidths[window.id],
                    inspectorOn(window.id),
                    extraNeeds,
                    inspector.needsCount(terminal, panesMeta, needs, dashboardIds),
                    sidebarOn(window.id),
                    ds.tab_scroll[window.id],
                    config.dashboard == "tab",
                    fleetPane and fleetPane.tab_id or nil,
                    dashboardIds,
                    ds.tab_scroll_end[window.id]
                )
                ds.tab_first[window.id] = tbFirst
                ds.tab_last[window.id] = tbLast
                if ds.tab_scroll_end[window.id] ~= nil then
                    ds.tab_scroll[window.id] = tbFirst
                    ds.tab_scroll_end[window.id] = nil
                elseif ds.tab_scroll[window.id] ~= nil then
                    ds.tab_scroll[window.id] = tbFirst
                end
            else
                ds.tab_scroll_end[window.id] = nil
            end
            want("w:" .. w .. ":fleet_topbar", tbSpec, anchor, "fleet_topbar")

            local focusedGit = anchor.cwd and gitMod.lookupByCwd(Async.gitCache, anchor.cwd) or nil
            local focusedPr = lookupPr(focusedGit)
            local ftSpec = footerOn(window.id)
                and footer.build(
                    terminal,
                    window,
                    panesMeta,
                    muxSessions,
                    W.hovered[sbHoverKey],
                    W.hovered[ftHoverKey],
                    mode,
                    W.footerWidths[window.id],
                    keybinds,
                    config,
                    W.hovered[inspHoverKey],
                    W.sidebarRefs[window.id],
                    W.inspectorRefs[window.id],
                    ds.panel_data,
                    focusedGit,
                    focusedPr,
                    dashboardIds
                )
            want("w:" .. w .. ":fleet_footer", ftSpec or nil, anchor, "fleet_footer")
            want("w:" .. w .. ":fleet_sidebar", sbSpec, anchor, "fleet_sidebar")
            want("w:" .. w .. ":fleet_inspector", inspSpec, anchor, "fleet_inspector")
        end
    end

    local panes = table.clone(terminal.panes)
    table.sort(panes, function(a, b)
        if a.focused ~= b.focused then
            return a.focused
        end
        return a.id < b.id
    end)
    for _, pane in ipairs(panes) do
        livePane[pane.id] = true
        local spec = nil
        local colors = themeOf[pane.window]
        -- The dashboard tab is no agent: its pane has no header.
        if colors and headersOn(pane.window) and not deckMod.isDashboardPane(ds, pane.id) then
            st.useTheme(colors)
            local g = pane.cwd and gitMod.lookupByCwd(Async.gitCache, pane.cwd) or nil
            local pr = lookupPr(g)
            local hKey = "pane:" .. tostring(pane.id) .. ":fleet_pane"
            local req = firstRequest[pane.id]
            spec = paneHeader.build(terminal, pane, panesMeta[pane.id], g, pr, W.hovered[hKey], tick, req and reqMod.summary(req) or nil)
        end
        want("p:" .. tostring(pane.id) .. ":fleet_pane", spec, pane, "fleet_pane", "pane")
    end

    for _, entry in ipairs(pending) do
        local kind = entry.effect.kind
        if #out < cap and hasRoom(kind) then
            add(out, entry.effect)
            State.lastDockKey[entry.slot] = entry.key
        else
            left = true
        end
    end
    State.dirty = left

    -- What the screen has is what was sent. A dock that waits for room is not on the screen yet,
    -- so its layout counts at the call that sends it: the wait after a move starts when the user sees it.
    for wid, built in pairs(tabLayouts) do
        if (State.lastDockKey["w:" .. tostring(wid) .. ":fleet_inspector"] or "") == built.key then
            reqMod.drawn(requests, wid, built.rows, tick)
            W.shownCards[wid] = built.cards
        end
    end
    for wid in pairs(W.shownCards) do
        if not liveWin[wid] then
            W.shownCards[wid] = nil
        end
    end
    reqMod.forgetWindows(requests, liveWin)

    -- Clean up closed windows and panes.
    for slot in pairs(State.lastDockKey) do
        local kind, idStr = string.match(slot, "^([wp]):(%d+):")
        local id = tonumber(idStr)
        if (kind == "w" and id and not liveWin[id]) or (kind == "p" and id and not livePane[id]) then
            State.lastDockKey[slot] = nil
        end
    end
    for key in pairs(W.hovered) do
        local kind, idStr = string.match(key, "^(%a+):(%d+):")
        local id = tonumber(idStr)
        if (kind == "window" and id and not liveWin[id]) or (kind == "pane" and id and not livePane[id]) then
            W.hovered[key] = nil
        end
    end
    for id in pairs(State.lastSignal) do
        if not livePane[id] then
            State.lastSignal[id] = nil
        end
    end
    for _, map in ipairs({
        W.sidebarWidths,
        W.sidebarHeights,
        W.inspectorWidths,
        W.inspectorHeights,
        W.topbarWidths,
        W.footerWidths,
        W.sidebarScroll,
        W.inspectorScroll,
        W.sidebarRefs,
        W.inspectorRefs,
        W.sidebar,
        W.inspector,
        W.inspectorTab,
        W.inspectorScope,
        W.topbar,
        W.footer,
        W.headers,
    }) do
        for wid in pairs(map) do
            if not liveWin[wid] then
                map[wid] = nil
            end
        end
    end
    deckMod.pruneWindows(ds, liveWin, livePane)
    return #out - before
end

local function armDraw(out: { any })
    if State.drawArmedTick ~= nil and tick - State.drawArmedTick < 2 then
        return
    end
    if #out < Lim.MaxEffectsPerCall and hasRoom("timer") then
        add(out, afterglow.timer("draw", Lim.DrawMs, Lim.DrawRepeatMs))
        State.drawArmedTick = tick
    end
end

local function stopDraw(out: { any })
    State.drawArmedTick = nil
    add(out, afterglow.cancel("draw"))
end

local function redraw(out: { any }, terminal: any?, immediate: boolean?): { any }
    State.dirty = true
    if terminal and immediate then
        flush(out, terminal)
    elseif terminal then
        flushSignals(out, terminal, Lim.MaxEffectsPerCall)
    end
    if State.dirty then
        armDraw(out)
    end
    return out
end

local function pulseFor(out: { any }, pane: any, stateName: st.AgentState)
    if not config.pulses then
        return
    end
    local effect = nil
    if stateName == "blocked" then
        effect = afterglow.pulse(pane, "flash", { color = 3, duration_ms = 900 })
    elseif stateName == "error" then
        effect = afterglow.pulse(pane, "shake", { color = 1, duration_ms = 600 })
    elseif stateName == "done" then
        effect = afterglow.pulse(pane, "portal", { color = 2, duration_ms = 800 })
    end
    if effect then
        addBackground(out, effect, 2)
    end
end

------------------------------------------------------------------------------
-- Background jobs: Git/worktrees, GitHub PR/CI, listening ports, subagents

local function parseShortStat(stdout: string?): string
    if not stdout or stdout == "" then
        return ""
    end
    local ins = string.match(stdout, "(%d+) insertion")
    local del = string.match(stdout, "(%d+) deletion")
    if ins and del then
        return "+" .. ins .. " -" .. del
    elseif ins then
        return "+" .. ins
    elseif del then
        return "-" .. del
    end
    return ""
end

local function maybeStartGit(out: { any }, terminal: any)
    if not config.git or jobRunning("git") or backedOff("git") then
        return
    end
    -- Focused pane first so active worktree changes appear immediately.
    local ordered = table.clone(terminal.panes or {})
    table.sort(ordered, function(a, b)
        if a.focused ~= b.focused then
            return a.focused
        end
        return a.id < b.id
    end)
    for _, pane in ipairs(ordered) do
        if not triageMod.localDirectoryProblem(pane) and pane.cwd ~= "/" then
            local cached = Async.gitCache[pane.cwd]
            local ttl = (cached and not cached.is_repo) and math.max(config.git_refresh_seconds * 4, 60) or config.git_refresh_seconds
            if not cached or (tick - cached.tick) >= ttl then
                local effect = gitMod.probeEffect(packageAssets.git_probe, pane.cwd, config.diff_base)
                if addBackground(out, effect) then
                    Async.jobs.git = tick
                    Async.gitJobCwd = pane.cwd
                end
                return
            end
        end
    end
end

local function maybeStartGh(out: { any }, terminal: any)
    if not config.git or not config.pr_status or Async.ghMissing or not packageAssets.gh_probe then
        return
    end
    if jobRunning("gh") or backedOff("gh") then
        return
    end
    local ordered = table.clone(terminal.panes or {})
    table.sort(ordered, function(a, b)
        if a.focused ~= b.focused then
            return a.focused
        end
        return a.id < b.id
    end)
    local targets: { { key: string, cwd: string, branch: string } } = {}
    local seenKeys: { [string]: boolean } = {}
    local firstCandidate: { key: string, cwd: string, branch: string }? = nil
    for _, pane in ipairs(ordered) do
        local g = pane.cwd and gitMod.lookupByCwd(Async.gitCache, pane.cwd) or nil
        local key = prKeyFor(g)
        if g and key and not seenKeys[key] then
            local cached = Async.prCache[key]
            local ttl = config.pr_refresh_seconds
            if cached and cached.status == "unavailable" then
                ttl = math.max(ttl * 3, 180)
            end
            if not cached or (tick - cached.tick) >= ttl then
                seenKeys[key] = true
                local cwd = g.wt_root ~= "" and g.wt_root or pane.cwd
                local entry = { key = key, cwd = cwd, branch = g.label }
                if not firstCandidate then
                    firstCandidate = entry
                end
                -- Keep --targets JSON safely below Afterglow's 4,096-byte argv element cap.
                table.insert(targets, entry)
                if #json.encode(targets) > 3800 then
                    table.remove(targets)
                    break
                end
                if #targets >= 12 then
                    break
                end
            end
        end
    end
    if #targets == 0 then
        if firstCandidate then
            local effect = gitMod.ghStatusEffect(packageAssets.gh_probe, firstCandidate.cwd, firstCandidate.branch)
            if addBackground(out, effect) then
                Async.jobs.gh = tick
                Async.ghJobKey = firstCandidate.key
            end
        end
        return
    end
    local effect = gitMod.ghBatchStatusEffect(packageAssets.gh_probe, targets)
    if addBackground(out, effect) then
        Async.jobs.gh = tick
        Async.ghBatchKeys = {}
        for _, t in ipairs(targets) do
            table.insert(Async.ghBatchKeys, t.key)
        end
    end
end

function Async.maybeProbeLiveness(out: { any }, terminal: any)
    local probeScript = packageAssets.liveness_probe
    if not probeScript or probeScript == "" or jobRunning("liveness") or backedOff("liveness") then
        return
    end
    if (tick - Async.lastLivenessPoll) < 5 then
        return
    end
    local ids: { string } = {}
    for _, pane in ipairs(terminal.panes or {}) do
        -- Only probe local, non-mux panes: remote hosts have separate /proc, and
        -- mux panes use a separate session pane ID space from window pane IDs.
        local isRemote = (pane.context or "") ~= "" or (pane.session_host or "") ~= ""
        local isMux = (pane.session or "") ~= "" or pane.session_pane ~= nil
        if not isRemote and not isMux and not deckMod.isDashboardPane(ds, pane.id) then
            local meta = panesMeta[pane.id]
            if meta and (meta.agent ~= "" or meta.state ~= "idle" or #meta.subagent_order > 0) then
                table.insert(ids, tostring(pane.id))
            end
        end
    end
    if #ids == 0 then
        return
    end
    local argv = { "python3", "-I", probeScript, "check", "--panes", table.concat(ids, ",") }
    if addBackground(out, afterglow.exec("liveness-probe", argv, { timeout_ms = 2000, max_bytes = 32768 })) then
        Async.jobs.liveness = tick
        Async.lastLivenessPoll = tick
        Async.livenessStartTick = tick
    end
end

local function maybePollPorts(out: { any })
    if not config.ports or jobRunning("ports") or backedOff("ports") or (tick - Async.lastPortPoll) < config.port_poll_seconds then
        return
    end
    if addBackground(out, afterglow.exec("ports-ss", { "ss", "-tlnHp" }, { timeout_ms = 1500, max_bytes = 16384 })) then
        Async.jobs.ports = tick
        Async.lastPortPoll = tick
    end
end

local function applyDetectedPorts(terminal: any, stdout: string?)
    for _, meta in pairs(panesMeta) do
        meta.detected_port = ""
    end
    if not stdout or stdout == "" then
        return
    end
    local listeners: { { port: string, proc: string } } = {}
    for line in string.gmatch(stdout, "[^\r\n]+") do
        local addr = string.match(line, "^%S+%s+%S+%s+%S+%s+(%S+)")
        local port = addr and string.match(addr, ":(%d+)$") or nil
        local proc = string.match(line, 'users:%(%("([^"]+)"')
        if port and proc then
            local pnum = tonumber(port) or 0
            if (pnum >= 1024 and pnum < 32768) or pnum == 80 or pnum == 443 then
                table.insert(listeners, { port = port, proc = string.lower(proc) })
            end
        end
    end
    if #listeners == 0 then
        return
    end
    for _, pane in ipairs(terminal.panes) do
        local meta = panesMeta[pane.id]
        if meta and meta.port == "" and not st.isInteractiveCommand(pane.command) then
            local hay = string.lower((pane.command or "") .. " " .. (pane.title or ""))
            if hay ~= " " then
                for _, l in ipairs(listeners) do
                    if #l.proc >= 3 and string.find(hay, l.proc, 1, true) then
                        meta.detected_port = l.port
                        break
                    end
                end
            end
        end
    end
end

local function isClaudePane(pane: any): boolean
    if pane.shell == "prompt" then
        return false
    end
    local cmd = string.lower(pane.command or "")
    local title = string.lower(pane.title or "")
    return string.find(cmd, "claude", 1, true) ~= nil or string.find(title, "claude", 1, true) ~= nil
end

local function maybeScanSubagents(out: { any }, terminal: any, force: boolean?)
    if not config.subagent_scan or backedOff("subscan") then
        return
    end
    if #Async.subscanQueue == 0 then
        if not force and (tick - Async.lastSubscan) < config.subagent_scan_seconds then
            return
        end
        Async.lastSubscan = tick
        for _, pane in ipairs(terminal.panes or {}) do
            if isClaudePane(pane) then
                table.insert(Async.subscanQueue, pane.id)
            end
        end
    end
    local started = 0
    while #Async.subscanQueue > 0 and started < 2 do
        local pid = Async.subscanQueue[1]
        local name = "subscan:" .. tostring(pid)
        if jobRunning(name) then
            table.remove(Async.subscanQueue, 1)
        elseif afterglow.panes(terminal, "pane", pid)[1] == nil then
            table.remove(Async.subscanQueue, 1)
        elseif addBackground(out, afterglow.request(name, afterglow.read_text(pid, "screen", 16384))) then
            table.remove(Async.subscanQueue, 1)
            Async.jobs[name] = tick
            started += 1
        else
            return
        end
    end
end


-- Runs the command of needs_command again when its rows are old enough, or
-- at once with force. It runs with no shell.
local function maybeRunNeeds(out: { any }, force: boolean?)
    if type(config.needs_command) ~= "table" or #config.needs_command == 0 then
        State.needSubtitle = nil
        State.needTone = nil
        setNeedRows({})
        return
    end
    local argv = extMod.argv(config.needs_command)
    if not argv then
        setNeedRows({ extMod.errorRow(Lim.BadNeedsCommand) })
        return
    end
    if jobRunning("needs") then
        if force then
            -- The run in flight can be from before the news: the tick after its result runs the command again.
            State.lastNeedsRun = -999
        end
        return
    end
    if not force and (tick - State.lastNeedsRun) < config.needs_refresh_seconds then
        return
    end
    local effect = afterglow.exec("needs-cmd", argv, { timeout_ms = extMod.TimeoutMs, max_bytes = extMod.MaxBytes })
    if addBackground(out, effect) then
        Async.jobs.needs = tick
        State.lastNeedsRun = tick
    elseif force then
        -- No room in the effect budget of this second: the next tick runs the command.
        State.lastNeedsRun = -999
    end
end

-- Reads the option `sections` again. A source whose entry did not change
-- keeps its rows. The runs of the sources that are gone stop, so that their
-- tasks do not count against the 16 of a script.
local function syncSources(out: { any }?)
    local before: { extMod.Source } = {}
    for _, source in ipairs(sections) do
        table.insert(before, source)
    end
    sections = extMod.sources(config.sections, "section", sections)
    local live: { [string]: boolean } = {}
    for _, source in ipairs(sections) do
        live[source.serial] = true
    end
    for _, source in ipairs(before) do
        if not live[source.serial] then
            if out and Async.jobs["ext:" .. source.serial] ~= nil then
                add(out, afterglow.cancel("ext-cmd:" .. source.serial))
            end
            Async.jobs["ext:" .. source.serial] = nil
        end
    end
end

-- Calls @p visit for each section.
local function eachSource(visit: (extMod.Source) -> ())
    for _, source in ipairs(sections) do
        visit(source)
    end
end

-- Runs the command of each section and top bar item again when its rows
-- are old enough, or at once with force. With @p onlyId, only the sources
-- of that id run. Each command runs with no shell. Returns the count of
-- sources that it looked at.
local function maybeRunSources(out: { any }, force: boolean?, onlyId: string?): number
    local matched = 0
    eachSource(function(source)
        if onlyId and source.id ~= onlyId then
            return
        end
        matched += 1
        if not source.argv then
            return
        end
        local job = "ext:" .. source.serial
        if jobRunning(job) then
            if force then
                -- The run in flight can be from before the news: the tick after its result runs the command again.
                source.last_run = -999
            end
            return
        end
        if not force and (tick - source.last_run) < source.refresh then
            return
        end
        local effect = afterglow.exec("ext-cmd:" .. source.serial, source.argv, { timeout_ms = extMod.TimeoutMs, max_bytes = extMod.MaxBytes })
        if addBackground(out, effect) then
            Async.jobs[job] = tick
            source.last_run = tick
        elseif force then
            -- No room in the effect budget of this second: the next tick runs the command.
            source.last_run = -999
        end
    end)
    return matched
end

-- The source that a task of a section or a top bar item names with its serial.
local function sourceOfTask(serial: string?): extMod.Source?
    local found: extMod.Source? = nil
    eachSource(function(source)
        if source.serial == serial then
            found = source
        end
    end)
    return found
end

-- The pane that a row of the needs command names with its user variable.
local function paneOfRow(row: extMod.Row?, terminal: any): any?
    return paneOfLink(row and row.pane_var, terminal)
end

------------------------------------------------------------------------------
-- Saved state


local function togglesNow(): { [string]: boolean }
    return {
        sidebar = UI.sidebar,
        inspector = UI.inspector,
        topbar = UI.topbar,
        footer = UI.footer,
        pane_headers = UI.headers,
    }
end

local function saveToggles(out: { any }, again: boolean?)
    if not again then
        State.saveRetries = 0
    end
    State.persisted.toggles = togglesNow()
    State.persisted.sidebar_mode = UI.sidebarMode
    State.persisted.sidebar_mode_config = config.sidebar_mode
    local under: { [string]: boolean } = {}
    for _, name in ipairs(Lim.ToggleNames) do
        under[name] = config[name]
    end
    State.persisted.toggles_config = under
    if State.saveInFlightTick ~= nil and tick - State.saveInFlightTick < Lim.SaveLostTicks then
        State.savePending = true
        return
    end
    if add(out, afterglow.request("state-save", afterglow.state_write(State.persisted, State.stateRevision))) then
        State.saveInFlightTick = tick
    end
end

local function restoredToggle(name: string): boolean
    local saved = type(State.persisted.toggles) == "table" and State.persisted.toggles[name]
    local under = type(State.persisted.toggles_config) == "table" and State.persisted.toggles_config[name]
    if type(saved) == "boolean" and under == config[name] then
        return saved
    end
    return config[name]
end

local function restoredSidebarMode(): string
    if (State.persisted.sidebar_mode == "worktree" or State.persisted.sidebar_mode == "window")
        and State.persisted.sidebar_mode_config == config.sidebar_mode
    then
        return State.persisted.sidebar_mode
    end
    return config.sidebar_mode
end

------------------------------------------------------------------------------
-- Toggles, modes, and workflows

local function toggle(map: { [number]: boolean }, current: (number) -> boolean, global: boolean, terminal: any, winId: number?, value: boolean?): (boolean, boolean)
    if winId and winId ~= 0 then
        local nextVal = if value ~= nil then value else not current(winId)
        map[winId] = nextVal
        if #(terminal.windows or {}) <= 1 then
            return nextVal, nextVal
        end
        return nextVal, global
    end
    local nextVal = if value ~= nil then value else not global
    return nextVal, nextVal
end

local function setDock(name: string, terminal: any, winId: number?, value: boolean?): boolean
    local on
    if name == "sidebar" then
        on, UI.sidebar = toggle(W.sidebar, sidebarOn, UI.sidebar, terminal, winId, value)
        if not winId or winId == 0 then
            W.sidebar = {}
        end
    elseif name == "inspector" then
        on, UI.inspector = toggle(W.inspector, inspectorOn, UI.inspector, terminal, winId, value)
        if not winId or winId == 0 then
            W.inspector = {}
        end
    elseif name == "topbar" then
        on, UI.topbar = toggle(W.topbar, topbarOn, UI.topbar, terminal, winId, value)
        if not winId or winId == 0 then
            W.topbar = {}
        end
    elseif name == "footer" then
        on, UI.footer = toggle(W.footer, footerOn, UI.footer, terminal, winId, value)
        if not winId or winId == 0 then
            W.footer = {}
        end
    else
        on, UI.headers = toggle(W.headers, headersOn, UI.headers, terminal, winId, value)
        if not winId or winId == 0 then
            W.headers = {}
        end
    end
    return on
end

local function endModes(): boolean
    local was = menuState.active or triage.active or overviewState.active
    fleetMenu.close(menuState)
    triageMod.reset(triage)
    overviewMod.reset(overviewState)
    return was
end

local function firstDetachedAttention(): st.MuxSession?
    for _, sess in ipairs(muxSessions) do
        if not sess.attached and (sess.blocked > 0 or sess.error > 0) then
            return sess
        end
    end
    return nil
end

local function jumpAttentionOrAttach(terminal: any, enterKeyMode: boolean): ({ any }, boolean)
    local dashboardIds = deckMod.dashboardIds(ds)
    if #st.attentionQueue(terminal, panesMeta, dashboardIds) > 0 then
        return triageMod.jumpNext(triage, terminal, panesMeta, enterKeyMode, dashboardIds)
    end
    local detached = firstDetachedAttention()
    if detached then
        return { afterglow.mux_attach(detached.name) }, true
    end
    return triageMod.jumpNext(triage, terminal, panesMeta, false, dashboardIds)
end

local function appendAll(out: { any }, effects: { any }?)
    for _, eff in ipairs(effects or {}) do
        add(out, eff)
    end
end

local function recordSpawned(out: { any }, pane: any, madeList: { spawnMod.Spawned }, err: string?)
    local sessionsStarted = {}
    for _, made in ipairs(madeList or {}) do
        if made.pane_id then
            local meta = st.ensure(panesMeta, made.pane_id, tick)
            meta.agent = made.label
            st.setState(panesMeta, made.pane_id, made.working and "working" or "idle", nil, tick, true, "agent")
            add(out, afterglow.set_title(made.pane_id, made.label))
        elseif made.session then
            table.insert(sessionsStarted, made.session)
        end
        if made.notice then
            add(out, afterglow.notify("Agent Fleet", "The check of the preset printed: " .. made.notice, pane))
        end
    end
    if #sessionsStarted == 1 then
        add(out, afterglow.notify("Agent Fleet", "Started detached session " .. sessionsStarted[1], pane))
    elseif #sessionsStarted > 1 then
        add(out, afterglow.notify("Agent Fleet", "Started detached sessions: " .. table.concat(sessionsStarted, ", "), pane))
    elseif #madeList > 1 then
        add(out, afterglow.notify("Agent Fleet", string.format("Started %d parallel agents in worktrees", #madeList), pane))
    end
    if err then
        add(out, afterglow.notify("Agent Fleet", "Spawn notice: " .. err, pane))
    end
end

local function getInstalledAgents(): { [string]: boolean }
    if not State.installedAgentsCache then
        State.installedAgentsCache = spawnMod.detectInstalled(spawnMod.resolveHarnesses(config))
    end
    return State.installedAgentsCache :: { [string]: boolean }
end

local function runSpawn(out: { any }, pane: any): string?
    local madeList, err = spawnMod.run(pane, muxSessions, config, packageHome, getInstalledAgents())
    recordSpawned(out, pane, madeList, err)
    invalidateGit(pane and pane.cwd, false)
    redraw(out, nil)
    return err
end

local function runSpawnFanout(out: { any }, pane: any): string?
    local madeList, err = spawnMod.runFanout(pane, muxSessions, config, packageHome, getInstalledAgents())
    recordSpawned(out, pane, madeList, err)
    invalidateGit(pane and pane.cwd, false)
    redraw(out, nil)
    return err
end

local function runSpawnInDir(out: { any }, pane: any, dir: string, branchLabel: string?): string?
    local made, err = spawnMod.runInDirectory(pane, dir, branchLabel, muxSessions, config, getInstalledAgents())
    if made then
        recordSpawned(out, pane, { made }, err)
    elseif err then
        add(out, afterglow.notify("Agent Fleet", "Could not spawn agent: " .. err, pane))
    end
    invalidateGit(pane and pane.cwd, false)
    redraw(out, nil)
    return err
end

local function runOpenOrCreatePr(out: { any }, pane: any, cwd: string, prInfo: gitMod.PrInfo?)
    local effects, created = gitMod.openOrCreatePr(pane, cwd, prInfo)
    appendAll(out, effects)
    if created then
        invalidateGit(cwd, true)
    end
end

-- Opens the interactive Diff & Review TUI and handles any returned review
-- comments or PR action.
local function runDiff(
    out: { any },
    pane: any,
    terminal: any,
    modeOverride: string?,
    fileOverride: string?
): string?
    local mode = modeOverride or (pane and inspectorScopeFor(pane.window)) or "working"
    local opts: triageMod.DiffOptions = {
        script_path = packageAssets.diff_review,
        mode = mode,
        file = fileOverride,
        base = config.diff_base,
        side_by_side = config.diff_side_by_side,
        submit_mode = config.review_submit_mode,
        pane_label = pane and st.paneLabel(pane, panesMeta[pane.id], terminal) or nil,
    }
    local overlay, problem = triageMod.diffOverlay(pane, opts)
    if not overlay then
        add(out, afterglow.notify("Agent Fleet", problem or "No diff", pane))
        return problem or "No diff"
    end
    local data, _, fresh = awaitFresh(overlay, terminal)
    invalidateGit(pane and pane.cwd, false)
    local resultEffects, followUp = triageMod.applyDiffResult(pane.id, data and data.stdout, fresh)
    appendAll(out, resultEffects)
    if followUp == "open_pr" then
        local target = afterglow.panes(fresh, "pane", pane.id)[1] or pane
        local g = target.cwd and gitMod.lookupByCwd(Async.gitCache, target.cwd) or nil
        runOpenOrCreatePr(out, target, target.cwd, lookupPr(g))
    end
    redraw(out, fresh, true)
    return nil
end

-- What the Fleet Deck takes from this module: the state of the fleet, and the
-- functions that its actions run.
local function deckContext(): { [string]: any }
    return {
        ds = ds,
        config = config,
        script_path = packageAssets.fleet_deck,
        requests = requests,
        needState = function(): ({ extMod.Row }, number)
            return State.needRows, State.needGeneration
        end,
        panesMeta = panesMeta,
        gitCache = Async.gitCache,
        muxSessions = muxSessions,
        add = add,
        addBackground = addBackground,
        awaitFresh = awaitFresh,
        paneOfRow = paneOfRow,
        paneOfLink = paneOfLink,
        lookupPr = lookupPr,
        runDiff = runDiff,
        runOpenOrCreatePr = runOpenOrCreatePr,
        tick = function(): number
            return tick
        end,
        resolveNeedAction = function(
            anchor: any,
            expectedGen: number,
            rowIdx: number,
            actIdx: number,
            action: extMod.Action,
            fresh: any
        ): { string }?
            if State.needGeneration ~= expectedGen then
                return nil
            end
            if not action.prompt then
                return action.argv
            end
            local answer = awaitFresh(afterglow.prompt(anchor, action.prompt, ""), fresh)
            if State.needGeneration ~= expectedGen then
                return nil
            end
            local liveRow = State.needRows[rowIdx]
            local liveAct = liveRow and liveRow.actions and liveRow.actions[actIdx]
            if not liveAct or not liveAct.argv or table.concat(liveAct.argv, "\0") ~= table.concat(action.argv, "\0") then
                return nil
            end
            local text = answer and type(answer.text) == "string" and answer.text or ""
            if string.match(text, "^%s*$") or #text > extMod.MaxArgBytes or string.find(text, "\0", 1, true) then
                return nil
            end
            local outArgv = table.clone(liveAct.argv)
            table.insert(outArgv, text)
            return outArgv
        end,
        triggerDispatch = function(o: { any }, fresh: any?)
            deckMod.flushWorkerOps(ds, addWorker, o)
            deckMod.maybeRunDispatch(ds, config, Async.jobs, tick, jobRunning, addBackground, o, true, true, fresh)
        end,
        refresh = function(o: { any }, fresh: any)
            deckMod.maybeRunPanel(ds, config, Async.jobs, tick, jobRunning, addBackground, o, true)
            maybeRunSources(o, true)
            redraw(o, fresh, true)
        end,
        dashboard_title = topbar.FleetTabLabel,
        -- The roles and the states of the theme of the window of @p pane, or nil.
        theme = function(pane: any, terminal: any): any?
            for _, window in ipairs(terminal.windows or {}) do
                if window.id == pane.window and type(window.theme) == "table" then
                    local colors = theme.derive(window.theme)
                    return { roles = colors.roles, states = colors.states }
                end
            end
            return nil
        end,
    }
end

-- The tab that the Fleet Deck opens on: the dashboard, unless the dashboard option is off.
local function deckHome(): string
    return config.dashboard ~= "off" and "fleet" or "tasks"
end

-- Opens the interactive Fleet Deck Mission Control overlay on @p initialTab.
-- Returns (problem, freshTerminal) so callers always redraw against the latest state.
local function openDeck(out: { any }, pane: any, terminal: any, initialTab: string?): (string?, any?)
    return deckMod.run(deckContext(), out, pane, terminal, initialTab or deckHome())
end

-- Shows the fleet dashboard as the option `dashboard` says: its pinned tab, or
-- the Fleet Deck overlay on the Fleet tab. Returns (problem, freshTerminal).
local function openDashboard(out: { any }, pane: any, terminal: any): (string?, any?)
    if config.dashboard == "tab" then
        return deckMod.openTab(deckContext(), out, pane, terminal)
    end
    return openDeck(out, pane, terminal, "fleet")
end

local function createWorktreeAndSpawn(out: { any }, anchor: any, sampleCwd: string)
    local branchRes = afterglow.await(afterglow.prompt(anchor, "Branch of the new worktree", "feat/"))
    local branch = branchRes and type(branchRes.text) == "string" and (string.match(branchRes.text, "^%s*(.-)%s*$") or "") or ""
    if branch == "" then
        return
    end
    local baseBranches = wtMod.listBaseBranches(sampleCwd)
    local baseBranch: string? = nil
    if #baseBranches > 1 then
        local baseItems = {}
        for _, b in ipairs(baseBranches) do
            table.insert(baseItems, { id = b, title = b == "HEAD" and "HEAD (current commit)" or b })
        end
        local picked = afterglow.await(afterglow.select(anchor, "Base branch for " .. st.truncate(branch, 32), baseItems))
        if not picked then
            return
        end
        baseBranch = picked.id
    end
    local wtPath, wtErr = wtMod.create(
        sampleCwd,
        branch,
        baseBranch,
        config.worktree_dir,
        config.worktree_setup_cmd,
        packageHome
    )
    if not wtPath then
        add(out, afterglow.notify("Agent Fleet", "Could not create worktree: " .. (wtErr or "git failed"), anchor))
        return
    end
    if wtErr then
        add(out, afterglow.notify("Agent Fleet", wtErr, anchor))
    end
    invalidateGit(sampleCwd, false)
    runSpawnInDir(out, anchor, wtPath, branch)
end

local function worktreeContextMenu(
    out: { any },
    anchor: any,
    wtPath: string,
    branch: string,
    isMain: boolean,
    paneId: number?,
    terminal: any
)
    local items = {}
    if paneId then
        table.insert(items, { id = "focus", title = "Focus Pane" })
    end
    table.insert(items, { id = "spawn", title = "Spawn Agent Here…" })
    table.insert(items, { id = "shell", title = "Open Shell Tab Here" })
    table.insert(items, { id = "diff", title = "Show Git Diff" })
    if not isMain then
        table.insert(items, { separator = true })
        table.insert(items, { id = "remove", title = "Remove Worktree…" })
    end
    local choice, _, fresh = awaitFresh(afterglow.menu(anchor, items), terminal)
    if not choice then
        return
    end
    if choice.id == "focus" and paneId then
        local target = afterglow.panes(fresh, "pane", paneId)[1]
        if target then
            add(out, afterglow.focus(target))
        end
    elseif choice.id == "spawn" then
        runSpawnInDir(out, anchor, wtPath, branch)
    elseif choice.id == "shell" then
        add(out, afterglow.new_tab(anchor, wtPath))
    elseif choice.id == "diff" then
        local fakePane = table.clone(anchor)
        fakePane.cwd = wtPath
        runDiff(out, fakePane, fresh)
    elseif choice.id == "remove" then
        local ok, msg, closeEffs = wtMod.remove(anchor, wtPath, branch, fresh, deckMod.dashboardIds(ds))
        appendAll(out, closeEffs)
        if msg then
            add(out, afterglow.notify("Agent Fleet", msg, anchor))
        end
        if ok then
            invalidateGit(anchor.cwd, false)
            redraw(out, nil)
        end
    end
end

local function runWorktreeManager(out: { any }, pane: any, terminal: any): string?
    local problem = triageMod.localDirectoryProblem(pane)
    if problem then
        add(out, afterglow.notify("Agent Fleet", problem, pane))
        return problem
    end
    local wts, err = wtMod.listWorktrees(pane.cwd)
    if err then
        add(out, afterglow.notify("Agent Fleet", err, pane))
        return err
    end
    local items = {
        { id = "__new__", title = "+ Create new worktree…" },
        { id = "__fanout__", title = "⚡ Parallel fan-out across worktrees…" },
    }
    local dashboardIds = deckMod.dashboardIds(ds)
    for idx, wt in ipairs(wts) do
        if not wt.bare then
            local openPanes = wtMod.panesInWorktree(terminal, wt.path, wts, dashboardIds)
            local status = #openPanes > 0 and string.format("%d pane%s", #openPanes, #openPanes == 1 and "" or "s") or "idle"
            local mainTag = wt.is_main and " [main]" or ""
            table.insert(items, {
                id = "wt:" .. tostring(idx),
                title = "⎇ " .. wt.branch .. mainTag .. " · " .. status .. " · " .. st.truncate(st.basename(wt.path), 24),
            })
        end
    end
    local picked, _, fresh = awaitFresh(afterglow.select(pane, "Git Worktrees", items), terminal)
    if not picked then
        return nil
    end
    if picked.id == "__new__" then
        createWorktreeAndSpawn(out, pane, pane.cwd)
        return nil
    elseif picked.id == "__fanout__" then
        return runSpawnFanout(out, pane)
    end
    local idx = tonumber(string.match(picked.id, "^wt:(%d+)$") or "")
    local wt = idx and wts[idx]
    if not wt then
        return nil
    end
    local openPanes = wtMod.panesInWorktree(fresh, wt.path, wts, deckMod.dashboardIds(ds))
    local actItems = {}
    if #openPanes > 0 then
        table.insert(actItems, { id = "focus", title = "Focus active pane in " .. wt.branch })
    end
    table.insert(actItems, { id = "spawn", title = "Spawn agent in " .. wt.branch .. "…" })
    table.insert(actItems, { id = "shell", title = "Open shell tab in " .. wt.branch })
    table.insert(actItems, { id = "diff", title = "Review Git diff of " .. wt.branch })
    if not wt.is_main then
        table.insert(actItems, { id = "remove", title = "Remove worktree " .. wt.branch .. "…" })
    end
    local act, _, after = awaitFresh(afterglow.select(pane, "Worktree · " .. wt.branch, actItems), fresh)
    if not act then
        return nil
    end
    if act.id == "focus" and openPanes[1] then
        add(out, afterglow.focus(openPanes[1]))
    elseif act.id == "spawn" then
        runSpawnInDir(out, pane, wt.path, wt.branch)
    elseif act.id == "shell" then
        add(out, afterglow.new_tab(pane, wt.path))
    elseif act.id == "diff" then
        local fake = table.clone(pane)
        fake.cwd = wt.path
        runDiff(out, fake, after)
    elseif act.id == "remove" then
        local ok, msg, closeEffs = wtMod.remove(pane, wt.path, wt.branch, after, deckMod.dashboardIds(ds))
        appendAll(out, closeEffs)
        if msg then
            add(out, afterglow.notify("Agent Fleet", msg, pane))
        end
        if ok then
            invalidateGit(pane.cwd, false)
            redraw(out, nil)
        end
    end
    return nil
end

local function runGitActions(out: { any }, pane: any, terminal: any): string?
    local problem = triageMod.localDirectoryProblem(pane)
    if problem then
        add(out, afterglow.notify("Agent Fleet", problem, pane))
        return problem
    end
    local g = gitMod.lookupByCwd(Async.gitCache, pane.cwd)
    local pr = lookupPr(g)
    local items = {
        { id = "diff", title = "Open interactive Diff & Review…" },
        { id = "stage-all", title = "Stage all changes (git add -A)" },
        { id = "unstage-all", title = "Unstage all changes (git reset HEAD)" },
        { id = "commit", title = "Commit staged changes…" },
        { id = "push", title = "Push branch to origin" },
        { id = "pr", title = (pr and pr.status == "ok") and ("Open PR #" .. tostring(pr.number) .. " in browser") or "Create Pull Request…" },
        { id = "send-ci", title = "Send failing CI logs to agent…" },
        { id = "send-comments", title = "Send unresolved PR comments to agent…" },
    }
    local choice, _, fresh = awaitFresh(afterglow.select(pane, "Git & PR Actions", items), terminal)
    if not choice then
        return nil
    end
    local cwd = (g and g.wt_root ~= "" and g.wt_root) or pane.cwd
    local branch = g and g.label or nil
    if choice.id == "diff" then
        return runDiff(out, pane, fresh)
    elseif choice.id == "stage-all" then
        local ok, msg = gitMod.stageAll(cwd)
        add(out, afterglow.notify("Agent Fleet", ok and "Staged all changes" or ("Stage failed: " .. msg), pane))
        invalidateGit(pane.cwd, false)
    elseif choice.id == "unstage-all" then
        local ok, msg = gitMod.unstageAll(cwd)
        add(out, afterglow.notify("Agent Fleet", ok and "Unstaged all changes" or ("Unstage failed: " .. msg), pane))
        invalidateGit(pane.cwd, false)
    elseif choice.id == "commit" then
        local ok, msg = gitMod.commitPrompt(pane, cwd)
        if msg then
            add(out, afterglow.notify("Agent Fleet", ok and ("Committed: " .. msg) or ("Commit failed: " .. msg), pane))
        end
        if ok then
            invalidateGit(pane.cwd, true)
        end
    elseif choice.id == "push" then
        local ok, msg = gitMod.pushBranch(cwd)
        add(out, afterglow.notify("Agent Fleet", ok and "Pushed branch to origin" or ("Push failed: " .. msg), pane))
        invalidateGit(pane.cwd, true)
    elseif choice.id == "pr" then
        runOpenOrCreatePr(out, pane, cwd, pr)
    elseif choice.id == "send-ci" then
        local effs, err = gitMod.sendGhFeedbackToPane(pane, packageAssets.gh_probe, "failed-logs", cwd, branch, nil, config.review_submit_mode)
        appendAll(out, effs)
        if err then
            add(out, afterglow.notify("Agent Fleet", err, pane))
        end
    elseif choice.id == "send-comments" then
        local effs, err = gitMod.sendGhFeedbackToPane(pane, packageAssets.gh_probe, "pr-comments", cwd, branch, nil, config.review_submit_mode)
        appendAll(out, effs)
        if err then
            add(out, afterglow.notify("Agent Fleet", err, pane))
        end
    end
    redraw(out, nil)
    return nil
end

local function runPrFeedback(out: { any }, pane: any, terminal: any): string?
    local problem = triageMod.localDirectoryProblem(pane)
    if problem then
        add(out, afterglow.notify("Agent Fleet", problem, pane))
        return problem
    end
    local g = gitMod.lookupByCwd(Async.gitCache, pane.cwd)
    local cwd = (g and g.wt_root ~= "" and g.wt_root) or pane.cwd
    local branch = g and g.label or nil
    local choice = afterglow.await(afterglow.select(pane, "Send GitHub PR feedback to agent", {
        { id = "failed-logs", title = "Send failing CI check logs to agent" },
        { id = "pr-comments", title = "Send unresolved PR review comments to agent" },
    }))
    if not choice then
        return nil
    end
    local effs, err = gitMod.sendGhFeedbackToPane(pane, packageAssets.gh_probe, choice.id, cwd, branch, nil, config.review_submit_mode)
    appendAll(out, effs)
    if err then
        add(out, afterglow.notify("Agent Fleet", err, pane))
        return err
    end
    return nil
end

local function confirm(anchor: any, title: string, yes: string, terminal: any): (boolean, any)
    local choice, _, fresh = awaitFresh(afterglow.select(anchor, title, {
        { id = "yes", title = yes },
        { id = "no", title = "Cancel" },
    }), terminal)
    return choice ~= nil and choice.id == "yes", fresh
end

------------------------------------------------------------------------------
-- Events

function script.on_load(ev)
    config = normalizeConfig(ev.config or (ev.package and ev.package.config))
    State.lastSignalChannel = config.signal_channel
    keybinds = (type(ev.keybinds) == "table" and ev.keybinds) or { leader = "", commands = {} }
    packageAssets = (ev.package and type(ev.package.assets) == "table") and ev.package.assets or {}
    packageHome = (ev.package and type(ev.package.home) == "string") and ev.package.home or ""
    State.persisted = (ev.storage and type(ev.storage.value) == "table") and ev.storage.value or {}
    State.stateRevision = (ev.storage and ev.storage.revision) or 0

    syncSources()
    UI.sidebar = restoredToggle("sidebar")
    UI.sidebarMode = restoredSidebarMode()
    UI.inspector = restoredToggle("inspector")
    UI.topbar = restoredToggle("topbar")
    UI.footer = restoredToggle("footer")
    UI.headers = restoredToggle("pane_headers")
    ds.auto_spawn = config.auto_spawn == true

    for _, pane in ipairs(ev.terminal.panes) do
        local initialState, initialText = st.initialPaneState(pane)
        st.setState(panesMeta, pane.id, initialState, initialText, tick, pane.focused, "agent")
    end
    st.restoreSubagents(panesMeta, State.persisted.subagents, ev.terminal, tick)

    local out = {}
    add(out, afterglow.timer("tick", 1000, 1000))
    flush(out, ev.terminal)
    if State.dirty then
        armDraw(out)
    end
    maybeStartGit(out, ev.terminal)
    maybeScanSubagents(out, ev.terminal, true)
    maybeRunNeeds(out, true)
    maybeRunSources(out, true)
    deckMod.syncConfig(ds, config, Async.jobs, add, out)
    deckMod.maybeRunPanel(ds, config, Async.jobs, tick, jobRunning, addBackground, out, true)
    deckMod.syncWatch(ds, config, packageHome, add, addBackground, out, tick, true)
    deckMod.maybeRunDispatch(ds, config, Async.jobs, tick, jobRunning, addBackground, out, false, false, ev.terminal)
    return out
end

function script.on_unload(ev)
    State.persisted.toggles = togglesNow()
    State.persisted.sidebar_mode = UI.sidebarMode
    State.persisted.sidebar_mode_config = config.sidebar_mode
    local under: { [string]: boolean } = {}
    for _, name in ipairs(Lim.ToggleNames) do
        under[name] = config[name]
    end
    State.persisted.toggles_config = under
    State.persisted.subagents = st.serializeSubagents(panesMeta, ev.terminal)
    return afterglow.state_write(State.persisted, State.stateRevision)
end

function script.on_config_changed(ev)
    local prev = config
    if type(ev.config) == "table" then
        config = normalizeConfig(ev.config)
        State.installedAgentsCache = nil
    end
    if type(ev.keybinds) == "table" then
        keybinds = ev.keybinds
    end
    if config.sidebar ~= prev.sidebar then
        setDock("sidebar", ev.terminal, nil, config.sidebar)
    end
    if config.sidebar_mode ~= prev.sidebar_mode then
        UI.sidebarMode = config.sidebar_mode
    end
    if config.sidebar_width ~= prev.sidebar_width then
        ds.sidebar_width = {}
    end
    if config.inspector ~= prev.inspector then
        setDock("inspector", ev.terminal, nil, config.inspector)
    end
    if config.inspector_tab ~= prev.inspector_tab then
        W.inspectorTab = {}
    end
    if config.topbar ~= prev.topbar then
        setDock("topbar", ev.terminal, nil, config.topbar)
    end
    if config.footer ~= prev.footer then
        setDock("footer", ev.terminal, nil, config.footer)
    end
    if config.pane_headers ~= prev.pane_headers then
        setDock("pane_headers", ev.terminal, nil, config.pane_headers)
    end
    if config.auto_spawn ~= prev.auto_spawn then
        ds.auto_spawn = config.auto_spawn == true
    end
    if not config.subagent_scan then
        Async.subscanQueue = {}
    end
    if config.git ~= prev.git or config.ports ~= prev.ports or config.subagent_scan ~= prev.subagent_scan or config.pr_status ~= prev.pr_status then
        Async.backoffUntil = {}
        Async.failures = {}
        Async.ghMissing = false
    end
    if config.diff_base ~= prev.diff_base then
        for _, g in pairs(Async.gitCache) do
            g.tick = -999
        end
    end
    local out = {}
    if type(ev.config) == "table" then
        syncSources(out)
    end
    -- The command of needs_command can be another one now: run it again.
    maybeRunNeeds(out, true)
    -- A new section or item has no rows yet: run its command now.
    eachSource(function(source)
        if not source.ran then
            source.last_run = -999
        end
    end)
    maybeRunSources(out, false)
    deckMod.syncConfig(ds, config, Async.jobs, add, out)
    deckMod.maybeRunPanel(ds, config, Async.jobs, tick, jobRunning, addBackground, out, true)
    deckMod.syncWatch(ds, config, packageHome, add, addBackground, out, tick, true)
    deckMod.maybeRunDispatch(ds, config, Async.jobs, tick, jobRunning, addBackground, out, false, false, ev.terminal)
    flush(out, ev.terminal)
    if overviewState.active then
        local anchor = overviewMod.anchor(overviewState, ev.terminal)
        local ovWin = nil
        for _, w in ipairs(ev.terminal.windows or {}) do
            if w.id == overviewState.window_id then
                ovWin = w
                break
            end
        end
        if anchor then
            add(out, afterglow.key_mode(anchor, overviewMod.badgeLabel(ovWin, keybinds, config, overviewState.leader_pending)))
        end
    end
    if State.dirty then
        armDraw(out)
    end
    return out
end

function script.on_mux_changed(ev)
    muxSessions = st.normalizeMuxSessions(ev.sessions)
    return redraw({}, ev.terminal)
end

-- Another theme, or a profile with other colors: the docks of the window take
-- its colors.
function script.on_theme_changed(ev)
    return redraw({}, ev.terminal, true)
end

function script.on_overview_changed(ev)
    if not ev.open and overviewState.active and overviewState.window_id == ev.window then
        overviewMod.reset(overviewState)
    end
    return redraw({}, ev.terminal)
end

function script.on_key_mode_ended(ev)
    if menuState.window_id == ev.window then
        fleetMenu.close(menuState)
    end
    if triage.window_id == ev.window then
        triageMod.reset(triage)
    end
    if overviewState.window_id == ev.window then
        overviewMod.reset(overviewState)
    end
    return redraw({}, ev.terminal, true)
end

function script.on_pane_created(ev)
    local initialState, initialText = st.initialPaneState(ev.pane)
    local _, resolved = st.setState(panesMeta, ev.pane.id, initialState, initialText, tick, ev.pane.focused, "agent")
    if resolved == "idle" then
        State.lastSignal[ev.pane.id] = 0
    end
    return redraw({}, ev.terminal)
end

function script.on_pane_closed(ev)
    local id = ev.pane.id
    local out = {}
    -- The runs of its requests end with no answer: the agent asks in its terminal.
    reqMod.dropPane(requests, id, "the pane closed", tick)
    requests.ended[id] = nil
    local meta = panesMeta[id]
    if meta and meta.vars and type(meta.vars.agent_x_task) == "string" and meta.vars.agent_x_task ~= "" then
        deckMod.trackWorkerPane(ds, id)
    end
    deckMod.paneClosed(ds, id, config, addWorker, out)
    panesMeta[id] = nil
    State.lastSignal[id] = nil
    Async.jobs["subscan:" .. tostring(id)] = nil
    W.hovered["pane:" .. tostring(id) .. ":fleet_pane"] = nil
    for i = #Async.subscanQueue, 1, -1 do
        if Async.subscanQueue[i] == id then
            table.remove(Async.subscanQueue, i)
        end
    end
    if ev.pane and ev.pane.window then
        ds.tab_scroll[ev.pane.window] = nil
        ds.tab_scroll_end[ev.pane.window] = nil
    end
    if triage.current_pane == id then
        triage.current_pane = nil
    end
    if triage.return_pane == id then
        triage.return_pane = nil
    end
    if menuState.active and menuState.pane_id == id then
        fleetMenu.close(menuState)
        add(out, afterglow.end_key_mode())
    end
    return redraw(out, ev.terminal)
end

function script.on_pane_moved(ev)
    deckMod.syncDashboardTabs(ds, ev.terminal)
    if ev.pane and ev.pane.window then
        ds.tab_scroll[ev.pane.window] = nil
        ds.tab_scroll_end[ev.pane.window] = nil
        if triage.active and triage.current_pane == ev.pane.id then
            triage.window_id = ev.pane.window
        end
        if menuState.active and menuState.pane_id == ev.pane.id then
            menuState.window_id = ev.pane.window
        end
    end
    return redraw({}, ev.terminal, true)
end

function script.on_tab_switch(ev)
    if ev.pane and ev.pane.window then
        ds.tab_scroll[ev.pane.window] = nil
        ds.tab_scroll_end[ev.pane.window] = nil
    end
    return redraw({}, ev.terminal, true)
end

function script.on_file_changed(ev)
    if ev.name == "dispatch-watch" then
        if ev.exists == false then
            -- WatchedFileSet keeps watching the parent directory for recreation.
            return nil
        end
        local out = {}
        deckMod.flushWorkerOps(ds, addWorker, out)
        if deckMod.onWatchChanged(ds, config, Async.jobs, tick, jobRunning, addBackground, out, ev.terminal) then
            maybeRunSources(out, true)
            return redraw(out, ev.terminal)
        end
        if #out > 0 then
            return redraw(out, ev.terminal)
        end
    end
    return nil
end

function script.on_focus(ev)
    local meta = panesMeta[ev.pane.id]
    if meta then
        meta.unread = false
        if meta.source == "shell" and (meta.state == "error" or meta.state == "blocked" or meta.state == "done") then
            st.setState(panesMeta, ev.pane.id, "idle", nil, tick, true, "shell")
        end
    end
    -- Reset inspector scroll when switching to a pane with a different cwd.
    if ev.pane and ev.pane.window then
        W.inspectorScroll[ev.pane.window] = 0
    end
    return redraw({}, ev.terminal, true)
end

function script.on_title(ev)
    return redraw({}, ev.terminal)
end

-- What a blocked pane shows when its program gave the kind of the wait and no text.

-- The agent of a pane reported a state. A blocked report arms the requests
-- of the pane. Another report ends the armed ones: the agent goes on, so its
-- call has its answer from the terminal or from another place.
local function agentReported(paneId: number, state: st.AgentState, subId: string?)
    if state == "blocked" then
        reqMod.arm(requests, paneId, subId)
    else
        reqMod.reported(requests, paneId, subId, tick)
    end
end

local function stateChanged(ev: any, changed: boolean, nextState: st.AgentState): { any }
    local out = {}
    if changed then
        pulseFor(out, ev.pane, nextState)
    end
    return redraw(out, ev.terminal)
end

function script.on_status(ev)
    local state = st.validState(ev.state)
    if not state then
        return nil
    end
    agentReported(ev.pane.id, state)
    local text = ev.text
    if state == "blocked" and (text == nil or text == "") then
        text = Lim.BlockKindText[ev.kind or ""] or text
    end
    local changed, nextState = st.setState(panesMeta, ev.pane.id, state, text, tick, ev.pane.focused, "agent")
    if state == "done" and ev.pane and ev.pane.cwd then
        invalidateGit(ev.pane.cwd, false)
    end
    return stateChanged(ev, changed, nextState)
end

function script.on_command_started(ev)
    local entry = st.ensure(panesMeta, ev.pane.id, tick)
    local agentAttention = entry.source == "agent" and (entry.state == "blocked" or entry.state == "error")
    if not agentAttention and not st.isInteractiveCommand(ev.command) then
        local changed, nextState = st.setState(panesMeta, ev.pane.id, "working", ev.command, tick, ev.pane.focused, "shell")
        return stateChanged(ev, changed, nextState)
    end
    return redraw({}, ev.terminal)
end

function script.on_command_finished(ev)
    if ev.pane.cwd then
        local cmd = string.lower(ev.command or "")
        local touchPr = string.find(cmd, "gh%s+pr") ~= nil or string.find(cmd, "git%s+push") ~= nil
        invalidateGit(ev.pane.cwd, touchPr)
    end
    local meta = panesMeta[ev.pane.id]
    local hadAgent = meta ~= nil and (meta.source == "agent" or meta.agent ~= "" or #meta.subagent_order > 0)
    if st.isInteractiveCommand(ev.command) then
        reqMod.dropPane(requests, ev.pane.id, "the program ended", tick)
        Async.dropSubscan(ev.pane.id)
        local changed, nextState = st.clearAgent(panesMeta, ev.pane.id, tick)
        return stateChanged(ev, changed, nextState)
    end
    local clearedAgent = false
    if hadAgent then
        reqMod.dropPane(requests, ev.pane.id, "the program ended", tick)
        Async.dropSubscan(ev.pane.id)
        clearedAgent = select(1, st.clearAgent(panesMeta, ev.pane.id, tick))
    end

    local nextRaw: st.AgentState = "idle"
    local msg = ""
    if ev.exit_code > 0 and ev.exit_code ~= 130 then
        nextRaw = "error"
        msg = "exit " .. tostring(ev.exit_code)
    elseif ev.exit_code == 0 and ev.duration_ms >= 5000 then
        nextRaw = "done"
        msg = string.format("ok (%ds)", math.floor(ev.duration_ms / 1000))
    end
    local changed, nextState = st.setState(panesMeta, ev.pane.id, nextRaw, msg, tick, ev.pane.focused, "shell")
    return stateChanged(ev, changed or clearedAgent, nextState)
end

function script.on_bell(ev)
    if not ev.pane.focused then
        local changed, nextState = st.setState(panesMeta, ev.pane.id, "blocked", "bell", tick, false, "shell")
        return stateChanged(ev, changed, nextState)
    end
    return nil
end

function script.on_user_var(ev)
    local entry = st.ensure(panesMeta, ev.pane.id, tick)
    local value = st.cleanText(ev.value)
    st.setPaneVar(entry, ev.name, value)
    if ev.name == "agent_name" then
        entry.agent = st.cleanText(value, 64)
    elseif ev.name == "agent_pr" then
        entry.pr = st.cleanText(value, 32)
        if ev.pane and ev.pane.cwd then
            invalidateGit(ev.pane.cwd, true)
        end
    elseif ev.name == "agent_port" then
        entry.port = string.match(value, "^%d%d?%d?%d?%d?$") or ""
    elseif ev.name == "agent_progress" then
        entry.progress = st.cleanText(value, 16)
    elseif ev.name == "agent_step" then
        entry.step = st.cleanText(value, 64)
    elseif ev.name == "agent_context" then
        entry.context = st.contextPercent(value)
    elseif ev.name == "agent_task" then
        entry.text = value
    elseif ev.name == "agent_x_task" then
        if value ~= "" then
            deckMod.trackWorkerPane(ds, ev.pane.id)
        end
    elseif ev.name == "agent_state" then
        local state = st.validState(value)
        if not state then
            return nil
        end
        agentReported(ev.pane.id, state)
        local changed, nextState = st.setState(panesMeta, ev.pane.id, state, nil, tick, ev.pane.focused, "agent")
        return stateChanged(ev, changed, nextState)
    elseif not string.match(ev.name, "^agent_") then
        return nil
    end
    return redraw({}, ev.terminal)
end

local function pruneGitAndPrCache(terminal: any)
    local usedCwd: { [string]: boolean } = {}
    local usedPr: { [string]: boolean } = {}
    for _, pane in ipairs(terminal.panes) do
        if pane.cwd then
            usedCwd[pane.cwd] = true
            local g = gitMod.lookupByCwd(Async.gitCache, pane.cwd)
            if g then
                if g.wt_root ~= "" then
                    usedCwd[g.wt_root] = true
                end
                local key = prKeyFor(g)
                if key then
                    usedPr[key] = true
                end
            end
        end
    end
    for cwd in pairs(Async.gitCache) do
        if not usedCwd[cwd] then
            Async.gitCache[cwd] = nil
        end
    end
    for key in pairs(Async.prCache) do
        if not usedPr[key] then
            Async.prCache[key] = nil
        end
    end
end

-- The windows whose last tab hide-tab hid, by window ID, with the name of
-- their session: the timer HideCheck looks at them HideCheckMs later.
State.hiding = {}

function script.on_timer(ev)
    if ev.name == "draw" then
        local out = {}
        if not State.dirty then
            stopDraw(out)
            return out
        end
        State.drawArmedTick = tick
        flush(out, ev.terminal)
        return out
    end

    if ev.name == Lim.HideCheck then
        local out = {}
        for _, window in ipairs(ev.terminal.windows) do
            local session = State.hiding[window.id]
            if session and window.session == session then
                local anchor = windowPane(ev.terminal, window)
                if anchor then
                    add(out, afterglow.notify("Agent Fleet", "Could not hide the last tab of session " .. session
                        .. ". Its window still shows the session.", anchor))
                end
            end
        end
        State.hiding = {}
        return out
    end

    if ev.name == "tick" then
        tick += 1
        State.spentEffects = { 0, State.spentEffects[1] }
        State.spentDocks = { 0, State.spentDocks[1] }
        st.expireSubagents(panesMeta, tick)
        pruneGitAndPrCache(ev.terminal)
        local out = {}
        if State.saveInFlightTick ~= nil and tick - State.saveInFlightTick >= Lim.SaveLostTicks then
            State.saveInFlightTick = nil
            if State.savePending then
                State.savePending = false
                saveToggles(out)
            end
        end
        flush(out, ev.terminal)
        local flushedWorkerOps = deckMod.flushWorkerOps(ds, addWorker, out)
        deckMod.tickWorkerPanes(ds, ev.terminal, config, addWorker, out)
        maybeStartGit(out, ev.terminal)
        maybeStartGh(out, ev.terminal)
        maybePollPorts(out)
        Async.maybeProbeLiveness(out, ev.terminal)
        maybeScanSubagents(out, ev.terminal, false)
        maybeRunNeeds(out, false)
        maybeRunSources(out, false)
        deckMod.syncWatch(ds, config, packageHome, add, addBackground, out, tick, false)
        deckMod.maybeRunPanel(ds, config, Async.jobs, tick, jobRunning, addBackground, out, false)
        deckMod.maybeRunRemoteSlotsProbe(ds, config, packageAssets.remote_slots_probe, addBackground, out, tick, hasRoom, false)
        if flushedWorkerOps == 0 and not deckMod.hasBusyWorkerOps(ds) then
            deckMod.maybeRunDispatch(ds, config, Async.jobs, tick, jobRunning, addBackground, out, false, false, ev.terminal)
        end
        if State.dirty then
            armDraw(out)
        end
        return out
    end
    return nil
end

function script.on_result(ev)
    local out = {}
    local id = ev.request_id or ""
    if id == "git-probe" then
        jobEnded("git", ev.ok, config.git_refresh_seconds)
        local cwd = Async.gitJobCwd
        Async.gitJobCwd = nil
        if cwd then
            if ev.ok and ev.data and type(ev.data.stdout) == "string" then
                local parsed = gitMod.parseGitProbe(ev.data.stdout, tick)
                Async.gitCache[cwd] = parsed
                if parsed.is_repo and parsed.wt_root ~= "" and parsed.wt_root ~= cwd then
                    Async.gitCache[parsed.wt_root] = parsed
                end
            else
                Async.gitCache[cwd] = gitMod.emptyGitInfo(tick)
            end
        end
    elseif id == "git-branch" then
        jobEnded("git", ev.ok or (ev.error and ev.error.code == "process_failed") or false, 15)
        local cwd = Async.gitJobCwd
        Async.gitJobCwd = nil
        if cwd then
            local branch = ""
            if ev.ok and ev.data and type(ev.data.stdout) == "string" then
                branch = st.cleanText(string.match(ev.data.stdout, "^%s*(.-)%s*$") or "", 128)
            end
            local info = gitMod.emptyGitInfo(tick)
            info.is_repo = branch ~= ""
            info.label = branch
            info.wt_root = cwd
            info.repo_root = cwd
            info.repo_name = st.basename(cwd)
            Async.gitCache[cwd] = info
            if branch ~= "" then
                local effect = afterglow.exec(
                    "git-stat",
                    gitMod.gitCommand(cwd, { "diff", "--no-ext-diff", "--no-textconv", "--shortstat" }),
                    { timeout_ms = 1500, max_bytes = 4096 }
                )
                if addBackground(out, effect) then
                    Async.jobs.git = tick
                    Async.gitJobCwd = cwd
                end
            end
        end
    elseif id == "git-stat" then
        jobEnded("git", true, 15)
        local cwd = Async.gitJobCwd
        Async.gitJobCwd = nil
        if cwd and Async.gitCache[cwd] then
            Async.gitCache[cwd].stat = (ev.ok and ev.data) and parseShortStat(ev.data.stdout) or ""
        end
    elseif id == "gh-batch" then
        jobEnded("gh", ev.ok, config.pr_refresh_seconds)
        local batchKeys = Async.ghBatchKeys
        Async.ghBatchKeys = nil
        if ev.ok and ev.data and type(ev.data.stdout) == "string" then
            local parsedMap = gitMod.parseGhBatchProbe(ev.data.stdout, tick)
            for key, parsed in pairs(parsedMap) do
                if parsed.status == "nogh" then
                    Async.ghMissing = true
                end
                Async.prCache[key] = parsed
            end
            for _, key in ipairs(batchKeys or {}) do
                if not parsedMap[key] then
                    Async.prCache[key] = gitMod.parseGhProbe("UNAVAILABLE", tick)
                end
            end
        end
    elseif id == "gh-status" then
        jobEnded("gh", ev.ok, config.pr_refresh_seconds)
        local key = Async.ghJobKey
        Async.ghJobKey = nil
        if key and ev.ok and ev.data and type(ev.data.stdout) == "string" then
            local parsed = gitMod.parseGhProbe(ev.data.stdout, tick)
            if parsed.status == "nogh" then
                Async.ghMissing = true
            end
            Async.prCache[key] = parsed
        end
    elseif id == "liveness-probe" then
        jobEnded("liveness", ev.ok, 5)
        if ev.ok and ev.data and type(ev.data.stdout) == "string" then
            local decoded = json.decode(ev.data.stdout)
            local panes = type(decoded) == "table" and type(decoded.panes) == "table" and decoded.panes or nil
            if panes then
                for paneIdStr, info in pairs(panes) do
                    local pid = tonumber(paneIdStr)
                    local lv = type(info) == "table" and info.liveness or nil
                    if pid and type(lv) == "string" then
                        local meta = panesMeta[pid]
                        if lv == "gone" then
                            if not (meta and meta.since > (Async.livenessStartTick or 0)) then
                                reqMod.dropPane(requests, pid, "the agent ended", tick)
                                Async.dropSubscan(pid)
                                st.clearAgent(panesMeta, pid, tick)
                            end
                        elseif meta then
                            meta.liveness = lv
                        end
                    end
                end
            end
        end
    elseif id == "ports-ss" then
        jobEnded("ports", ev.ok, config.port_poll_seconds)
        applyDetectedPorts(ev.terminal, ev.ok and ev.data and ev.data.stdout or nil)
    elseif id == "needs-cmd" then
        Async.jobs.needs = nil
        if ev.ok and ev.data and type(ev.data.stdout) == "string" then
            local rows, err, meta = extMod.parseRows(ev.data.stdout)
            State.needSubtitle = if rows then meta.subtitle else nil
            State.needTone = if rows then meta.tone else nil
            setNeedRows(rows or { extMod.errorRow(err or "the output is refused") })
        else
            State.needSubtitle = nil
            State.needTone = nil
            setNeedRows({ extMod.errorRow(extMod.failure(ev)) })
        end
    elseif id == "needs-act" then
        if not ev.ok and ev.terminal.active_pane ~= 0 then
            add(out, afterglow.notify("Agent Fleet", "The action failed: " .. extMod.failure(ev), ev.terminal.active_pane))
        end
        -- The action changed what the command tells: read it again at once.
        maybeRunNeeds(out, true)
    elseif string.sub(id, 1, 8) == "ext-cmd:" then
        local serial = string.sub(id, 9)
        Async.jobs["ext:" .. serial] = nil
        local source = sourceOfTask(serial)
        if not source then
            -- The options no longer name this command.
            return nil
        end
        if ev.ok and ev.data and type(ev.data.stdout) == "string" then
            local rows, err, meta = extMod.parseRows(ev.data.stdout)
            extMod.setRows(source, rows or { extMod.errorRow(err or "the output is refused") }, if rows then meta else nil)
        elseif ev.error and (ev.error.code == "rate_limited" or ev.error.code == "cancelled") then
            -- The host had no room for the run: the rows stay, and the next tick runs the command.
            source.last_run = -999
        else
            extMod.setRows(source, { extMod.errorRow(extMod.failure(ev)) })
        end
    elseif string.sub(id, 1, 8) == "ext-act:" then
        if not ev.ok and ev.terminal.active_pane ~= 0 then
            add(out, afterglow.notify("Agent Fleet", "The action failed: " .. extMod.failure(ev), ev.terminal.active_pane))
        end
        -- The action changed what the command tells: read it again at once.
        local source = sourceOfTask(string.sub(id, 9))
        if source then
            maybeRunSources(out, true, source.id)
        end
    elseif id == "dispatch-watch" then
        if not ev.ok then
            ds.watched_path = ""
        end
    elseif string.sub(id, 1, 10) == "panel-cmd:" then
        local serial = tonumber(string.sub(id, 11))
        if serial ~= ds.panel_serial or ds.panel_cmd_key == "" then
            return nil
        end
        Async.jobs.panel = nil
        if ev.ok and ev.data then
            deckMod.handlePanelOutput(ds, ev.data.stdout, ev.terminal)
            if ds.last_remote_slots_run < 0 then
                deckMod.maybeRunRemoteSlotsProbe(ds, config, packageAssets.remote_slots_probe, addBackground, out, tick, hasRoom, false)
            end
        end
    elseif id == "remote-slots-probe" then
        deckMod.handleRemoteSlotsOutput(ds, ev, config, tick)
        return nil
    elseif string.sub(id, 1, 13) == "dispatch-cmd:" then
        local serial = tonumber(string.sub(id, 14))
        if serial ~= ds.dispatch_serial or ds.dispatch_cmd_key == "" then
            return nil
        end
        local wasManual = ds.dispatch_manual
        ds.dispatch_manual = false
        Async.jobs.dispatch = nil
        if not ds.auto_spawn and not wasManual then
            if ev.ok and ev.data then
                deckMod.releaseDispatchOutput(ds, ev.data.stdout, config, addWorker, out, "auto-spawn disabled")
            end
            return #out > 0 and out or nil
        end
        if ev.ok and ev.data and deckMod.handleDispatchOutput(ds, config, muxSessions, add, addWorker, out, ev.terminal, ev.data.stdout) then
            deckMod.maybeRunPanel(ds, config, Async.jobs, tick, jobRunning, addBackground, out, true)
            maybeRunSources(out, true)
        end
    elseif string.sub(id, 1, 13) == "worker-spawn:" then
        if deckMod.handleWorkerSpawnResult(ds, config, panesMeta, tick, add, addWorker, out, ev, string.sub(id, 14)) then
            deckMod.maybeRunPanel(ds, config, Async.jobs, tick, jobRunning, addBackground, out, true)
            maybeRunSources(out, true)
        end
    elseif id == "deck-act" then
        if not ev.ok and ev.terminal.active_pane ~= 0 then
            add(out, afterglow.notify("Agent Fleet", "The action failed: " .. extMod.failure(ev), ev.terminal.active_pane))
        end
        deckMod.maybeRunPanel(ds, config, Async.jobs, tick, jobRunning, addBackground, out, true)
        maybeRunSources(out, true)
    elseif string.sub(id, 1, 11) == "worker-rec:" then
        if deckMod.handleWorkerOpResult(ds, ev) then
            deckMod.maybeRunPanel(ds, config, Async.jobs, tick, jobRunning, addBackground, out, true)
            maybeRunSources(out, true)
        end
    elseif id == "state-save" then
        State.saveInFlightTick = nil
        if ev.ok and ev.data and type(ev.data.revision) == "number" then
            State.stateRevision = ev.data.revision
            State.saveRetries = 0
        elseif not ev.ok then
            if State.saveRetries < Lim.MaxSaveRetries and add(out, afterglow.request("state-read", afterglow.state_read())) then
                State.savePending = true
                State.saveRetries += 1
                State.saveInFlightTick = tick
            else
                State.savePending = false
            end
            return out
        end
        if State.savePending then
            State.savePending = false
            saveToggles(out)
        end
        return out
    elseif id == "state-read" then
        State.saveInFlightTick = nil
        if ev.ok and ev.data and type(ev.data.revision) == "number" then
            State.stateRevision = ev.data.revision
        end
        if State.savePending and ev.ok then
            State.savePending = false
            saveToggles(out, true)
        else
            State.savePending = false
        end
        return out
    else
        local scanPaneStr = string.match(id, "^subscan:(%d+)$")
        local pid = tonumber(scanPaneStr or "")
        if not pid then
            return nil
        end
        jobEnded("subscan:" .. tostring(pid), true, 0)
        if not ev.ok then
            if not (ev.error and ev.error.code == "no_pane") then
                jobEnded("subscan", false, config.subagent_scan_seconds)
            end
            return nil
        end
        jobEnded("subscan", true, 0)
        local p = ev.data and type(ev.data.text) == "string" and afterglow.panes(ev.terminal, "pane", pid)[1]
        if not p or not isClaudePane(p) then
            return nil
        end
        local hasFooter, rows = st.parseClaudeSubagents(ev.data.text)
        local changed, nextState = st.reconcileScreenSubagents(panesMeta, pid, hasFooter, rows, tick, p.focused)
        if changed then
            pulseFor(out, p, nextState)
        end
    end
    return redraw(out, ev.terminal)
end

function script.on_dock_layout(ev)
    if ev.scope == "window" and ev.shown then
        if ev.dock == "fleet_sidebar" then
            local changed = false
            if ev.cols and ev.cols > 0 and W.sidebarWidths[ev.window] ~= ev.cols then
                W.sidebarWidths[ev.window] = ev.cols
                changed = true
            end
            if ev.rows and ev.rows > 0 and W.sidebarHeights[ev.window] ~= ev.rows then
                W.sidebarHeights[ev.window] = ev.rows
                changed = true
            end
            if changed then
                return redraw({}, ev.terminal, true)
            end
        elseif ev.dock == "fleet_inspector" then
            local changed = false
            if ev.cols and ev.cols > 0 and W.inspectorWidths[ev.window] ~= ev.cols then
                W.inspectorWidths[ev.window] = ev.cols
                changed = true
            end
            if ev.rows and ev.rows > 0 and W.inspectorHeights[ev.window] ~= ev.rows then
                W.inspectorHeights[ev.window] = ev.rows
                changed = true
            end
            if changed then
                return redraw({}, ev.terminal, true)
            end
        elseif ev.dock == "fleet_topbar" and ev.cols and ev.cols > 0 and W.topbarWidths[ev.window] ~= ev.cols then
            W.topbarWidths[ev.window] = ev.cols
            return redraw({}, ev.terminal, true)
        elseif ev.dock == "fleet_footer" and ev.cols and ev.cols > 0 and W.footerWidths[ev.window] ~= ev.cols then
            W.footerWidths[ev.window] = ev.cols
            return redraw({}, ev.terminal, true)
        end
    end
    return nil
end

function script.on_dock_hover(ev)
    local key = ev.scope .. ":" .. tostring(ev.scope == "pane" and (ev.pane and ev.pane.id or 0) or ev.window) .. ":" .. ev.dock
    if W.hovered[key] ~= ev.item then
        W.hovered[key] = ev.item
        return redraw({}, ev.terminal, true)
    end
    return nil
end

function script.on_dock_wheel(ev)
    if ev.scope == "window" and ev.dock == "fleet_sidebar" then
        local cur = W.sidebarScroll[ev.window] or 0
        if ev.direction == "down" then
            W.sidebarScroll[ev.window] = cur + ev.steps
        elseif ev.direction == "up" then
            W.sidebarScroll[ev.window] = math.max(0, cur - ev.steps)
        end
        return redraw({}, ev.terminal, true)
    elseif ev.scope == "window" and ev.dock == "fleet_inspector" then
        reqMod.touch(requests, tick)
        local cur = W.inspectorScroll[ev.window] or 0
        if ev.direction == "down" then
            W.inspectorScroll[ev.window] = cur + ev.steps
        elseif ev.direction == "up" then
            W.inspectorScroll[ev.window] = math.max(0, cur - ev.steps)
        end
        return redraw({}, ev.terminal, true)
    elseif ev.scope == "window" and ev.dock == "fleet_topbar" then
        local steps = math.max(1, ev.steps or 1)
        if ev.direction == "down" or ev.direction == "right" then
            local curLast = math.max(1, ds.tab_last[ev.window] or ds.tab_first[ev.window] or 1)
            ds.tab_scroll_end[ev.window] = curLast + steps
        elseif ev.direction == "up" or ev.direction == "left" then
            local cur = ds.tab_scroll[ev.window] or ds.tab_first[ev.window] or 1
            ds.tab_scroll[ev.window] = math.max(1, cur - steps)
            ds.tab_scroll_end[ev.window] = nil
        end
        return redraw({}, ev.terminal, true)
    end
    return nil
end

function script.on_dock_drag(ev)
    if ev.dock == "fleet_sidebar" and ev.scope == "window" then
        if ev.item == "sidebar_resize" and (ev.phase == "move" or ev.phase == "end") then
            local nextWidth = math.clamp(math.floor((ev.col or 0) + 1), 24, 64)
            if ds.sidebar_width[ev.window] ~= nextWidth then
                ds.sidebar_width[ev.window] = nextWidth
                return redraw({}, ev.terminal, true)
            end
            return nil
        end
        if ev.phase == "end" and ev.item and ev.over then
            local srcId = tonumber(string.match(ev.item, "^pane:(%d+)$") or "")
            local dstId = tonumber(string.match(ev.over, "^pane:(%d+)$") or "")
            if srcId and dstId and srcId ~= dstId then
                return afterglow.move_pane(srcId, dstId, "right")
            end
        end
    end
    return nil
end

local function commandKey(command: string): string?
    local chords = keybinds.commands[command]
    return if type(chords) == "table" and type(chords[1]) == "string" then chords[1] else nil
end

local function paneContextMenu(anchor: any, targetPane: any, terminal: any): { any }?
    local items = {
        { id = "focus", title = "Focus Pane" },
        { id = "diff", title = "Show Git Diff & Review", shortcut = commandKey("diff") },
        { id = "git-actions", title = "Git & PR Actions…" },
        { id = "worktrees", title = "Manage Git Worktrees…" },
        { id = "pr-feedback", title = "Send PR / CI Feedback to Agent…" },
        { separator = true },
        { id = "interrupt", title = "Interrupt the Agent (Ctrl+C)…" },
        { id = "new-tab", title = "Move to a New Tab" },
        { id = "new-window", title = "Move to a New Window" },
    }
    if #st.visibleSubagents(panesMeta[targetPane.id]) > 0 then
        table.insert(items, { id = "clear-subagents", title = "Clear Subagents" })
    end
    table.insert(items, { separator = true })
    table.insert(items, { id = "close", title = "Close Pane…" })

    local label = st.truncate(st.paneLabel(targetPane, panesMeta[targetPane.id], terminal), 48)
    local choice, _, fresh = awaitFresh(afterglow.menu(anchor, items), terminal)
    if not choice then
        return nil
    end
    local target = afterglow.panes(fresh, "pane", targetPane.id)[1]
    if not target then
        return nil
    end
    local out = {}
    if choice.id == "focus" then
        add(out, afterglow.focus(target))
    elseif choice.id == "diff" then
        runDiff(out, target, fresh)
    elseif choice.id == "git-actions" then
        runGitActions(out, target, fresh)
    elseif choice.id == "worktrees" then
        runWorktreeManager(out, target, fresh)
    elseif choice.id == "pr-feedback" then
        runPrFeedback(out, target, fresh)
    elseif choice.id == "interrupt" then
        local agreed, after = confirm(anchor, "Interrupt the agent in " .. label .. "?", "Interrupt", fresh)
        if agreed and afterglow.panes(after, "pane", target.id)[1] then
            add(out, afterglow.send_text(target, "\x03"))
        end
    elseif choice.id == "new-tab" then
        add(out, afterglow.move_pane(target, nil, "new-tab"))
    elseif choice.id == "new-window" then
        add(out, afterglow.move_pane(target, nil, "new-window"))
    elseif choice.id == "clear-subagents" then
        st.clearSubagents(panesMeta, target.id, false)
        redraw(out, fresh, true)
    elseif choice.id == "close" then
        local agreed, after = confirm(anchor, "Close the pane " .. label .. "?", "Close pane", fresh)
        if agreed and afterglow.panes(after, "pane", target.id)[1] then
            add(out, afterglow.close(target.id))
        end
    end
    return out
end

local function muxContextMenu(anchor: any, sessName: string, terminal: any): any?
    local name = st.truncate(sessName, 48)
    local choice, _, fresh = awaitFresh(afterglow.menu(anchor, {
        { id = "attach", title = "Attach in a Window" },
        { id = "rename", title = "Rename Session…" },
        { separator = true },
        { id = "kill", title = "End Session…" },
    }), terminal)
    if not choice then
        return nil
    end
    if choice.id == "attach" then
        return afterglow.mux_attach(sessName)
    elseif choice.id == "rename" then
        local answer = afterglow.await(afterglow.prompt(anchor, "New name of the session " .. name, sessName))
        local newName = answer and type(answer.text) == "string" and (string.match(answer.text, "^%s*(.-)%s*$") or "") or ""
        if newName ~= "" and newName ~= sessName then
            return afterglow.mux_rename(sessName, newName)
        end
    elseif choice.id == "kill" then
        if confirm(anchor, "End the session " .. name .. "?", "End session", fresh) then
            return afterglow.mux_kill(sessName)
        end
    end
    return nil
end

local function inspectorFileContextMenu(
    out: { any },
    anchor: any,
    fileRef: { entry: gitMod.FileEntry, scope: string, cwd: string },
    terminal: any
)
    local entry = fileRef.entry
    local items = {
        { id = "diff", title = "Open Diff for " .. st.truncate(st.basename(entry.path), 36) },
    }
    if entry.stage == "S" then
        table.insert(items, { id = "unstage", title = "Unstage File" })
    elseif entry.stage == "U" or entry.stage == "?" then
        table.insert(items, { id = "stage", title = "Stage File" })
        table.insert(items, { id = "discard", title = entry.stage == "?" and "Delete Untracked File…" or "Discard Unstaged Changes…" })
    end
    table.insert(items, { separator = true })
    table.insert(items, { id = "copy", title = "Copy Relative Path" })

    local choice, _, fresh = awaitFresh(afterglow.menu(anchor, items), terminal)
    if not choice then
        return
    end
    if choice.id == "diff" then
        runDiff(out, anchor, fresh, fileRef.scope, entry.path)
    elseif choice.id == "stage" then
        local ok, msg = gitMod.stageFile(fileRef.cwd, entry.path)
        add(out, afterglow.notify("Agent Fleet", ok and ("Staged " .. entry.path) or ("Stage failed: " .. msg), anchor))
        invalidateGit(anchor.cwd, false)
        redraw(out, nil)
    elseif choice.id == "unstage" then
        local ok, msg = gitMod.unstageFile(fileRef.cwd, entry.path)
        add(out, afterglow.notify("Agent Fleet", ok and ("Unstaged " .. entry.path) or ("Unstage failed: " .. msg), anchor))
        invalidateGit(anchor.cwd, false)
        redraw(out, nil)
    elseif choice.id == "discard" then
        local ok, msg = gitMod.discardFile(anchor, fileRef.cwd, entry.path, entry.stage == "?")
        if msg then
            add(out, afterglow.notify("Agent Fleet", ok and ("Updated " .. entry.path) or msg, anchor))
        end
        if ok then
            invalidateGit(anchor.cwd, false)
            redraw(out, nil)
        end
    elseif choice.id == "copy" then
        add(out, afterglow.copy(entry.path))
    end
end

-- The argument list of an action of a row. An action with a prompt asks for
-- a text first, and the text goes after the list as one more argument.
-- Returns nil when the user gives no text, and when @p current no longer
-- gives the same action after the prompt: the rows changed while it was open.
local function actionArgv(ev: any, action: extMod.Action, current: () -> extMod.Action?): { string }?
    if not action.prompt then
        return action.argv
    end
    local pane = ev.pane or ev.terminal.active_pane
    local answer = afterglow.await(afterglow.prompt(pane, action.prompt, ""))
    local text = answer and type(answer.text) == "string" and answer.text or ""
    if string.match(text, "^%s*$") or #text > extMod.MaxArgBytes or string.find(text, "\0", 1, true) then
        return nil
    end
    local now = current()
    if not now or now.title ~= action.title or table.concat(now.argv, "\0") ~= table.concat(action.argv, "\0") then
        return nil
    end
    local argv = table.clone(action.argv)
    table.insert(argv, text)
    return argv
end

-- Whether a press on an item of a dock is the user's own, with the mouse. The press action of an
-- accessibility client (ev.source "accessibility") is not: any program on the accessibility bus of the
-- session can send it. A press with no known source is not the user's either.
local function userPress(ev: any): boolean
    return ev.source == "pointer"
end

-- A click in the "Needs you" tab. Returns nil for an item of another kind.
-- An answer goes to the run of its request and to nothing else: no key is
-- typed. A request that is gone takes no answer, and a notice says so.
local function needsClick(ev: any, item: string): { any }?
    local out = {}
    local terminal = ev.terminal
    local function focusPane(paneId: number?)
        local pane = paneId and afterglow.panes(terminal, "pane", paneId)[1]
        if pane then
            add(out, afterglow.focus(pane))
        end
    end
    local function gone(): { any }
        local anchor = ev.pane and afterglow.panes(terminal, "pane", ev.pane)[1]
        if anchor then
            add(out, afterglow.notify("Agent Fleet", "The request is gone. Nothing was answered", anchor))
        end
        return redraw(out, terminal, true)
    end

    local action, handleText, rest = string.match(item, "^req_(%a+):(%d+)(.*)$")
    if action then
        local req = reqMod.byHandle(requests, tonumber(handleText))
        if not req then
            return gone()
        end
        local meta = panesMeta[req.pane_id]
        local answers = action == "allow"
            or action == "deny"
            or action == "submit"
            or action == "opt"
            or action == "other"
            or action == "pane"
        if answers and not userPress(ev) then
            -- Only the user answers a request, and chooses the answers of a question. The press of an
            -- accessibility client does neither, and the user learns why.
            local anchor = ev.pane and afterglow.panes(terminal, "pane", ev.pane)[1]
            if anchor then
                add(out, afterglow.notify("Agent Fleet", "An accessibility press answers no request. Press with the mouse, or answer in the terminal of the agent", anchor))
            end
            return out
        end
        if answers and ev.button ~= "left" then
            -- Only the left button answers: another button on a row does nothing.
            return out
        end
        if (action == "allow" or action == "deny" or action == "submit" or action == "pane") and reqMod.rowsMoved(requests, tick) then
            -- A request ended a moment ago with no answer of the user, and the rows moved under the pointer.
            local anchor = ev.pane and afterglow.panes(terminal, "pane", ev.pane)[1]
            if anchor then
                add(out, afterglow.notify("Agent Fleet", "The list moved. Nothing was answered. Press again", anchor))
            end
            return redraw(out, terminal, true)
        end
        if action == "focus" then
            focusPane(req.pane_id)
        elseif (action == "allow" or action == "deny") and req.kind == "permission" then
            local allow = action == "allow"
            reqMod.resolve(req, allow and "allow" or "deny", "answered in the Needs you tab")
            if meta then
                triageMod.markAnswered(meta, allow and "working" or "idle", allow and "Approved" or "Denied", req.sub_id)
            end
        elseif action == "opt" and req.kind == "question" then
            local qi, oi = string.match(rest, "^:(%d+):(%d+)$")
            reqMod.choose(req, tonumber(qi) or 0, tonumber(oi) or 0)
        elseif action == "other" and req.kind == "question" and ev.pane then
            local qi = tonumber(string.match(rest, "^:(%d+)$") or "") or 0
            local q = req.questions[qi]
            if q then
                local title = st.truncate(q.header ~= "" and q.header or q.question, 120)
                local answer, _, fresh = awaitFresh(afterglow.prompt(ev.pane, title, q.other), terminal)
                -- The panes can change while the dialog is open, and the request can end.
                terminal = fresh
                if reqMod.byHandle(requests, req.handle) ~= req then
                    return gone()
                end
                if answer and type(answer.text) == "string" then
                    reqMod.setOther(req, qi, answer.text)
                end
            end
        elseif action == "submit" and req.kind == "question" then
            if reqMod.complete(req) then
                reqMod.resolve(req, "allow", "answered in the Needs you tab")
                if meta then
                    triageMod.markAnswered(meta, "working", "Answered", req.sub_id)
                end
            end
        elseif action == "pane" then
            -- The run ends with no answer, and the agent asks in its terminal. The rows below move up,
            -- so a second press at the same place answers nothing for a moment.
            if reqMod.resolve(req, "none", "answer in the pane") then
                requests.moved_tick = tick
            end
            focusPane(req.pane_id)
        end
        return redraw(out, terminal, true)
    end

    local focusId = string.match(item, "^need_focus:(%d+)")
    if focusId then
        focusPane(tonumber(focusId))
        return out
    end
    local focusGen, rowIndex = string.match(item, "^ext_focus:(%d+):(%d+)$")
    if rowIndex then
        -- The rows changed after this item was drawn: draw the new rows, and focus nothing.
        if tonumber(focusGen) ~= State.needGeneration then
            return redraw(out, terminal, true)
        end
        local pane = paneOfRow(State.needRows[tonumber(rowIndex) or 0], terminal)
        if pane then
            add(out, afterglow.focus(pane))
        end
        return out
    end
    local actGen, actRow, actIndex = string.match(item, "^ext_act:(%d+):(%d+):(%d+)$")
    if actRow then
        -- The rows changed after this item was drawn: run nothing of the new rows.
        if tonumber(actGen) ~= State.needGeneration then
            return redraw(out, terminal, true)
        end
        local row = State.needRows[tonumber(actRow) or 0]
        local act = row and row.actions[tonumber(actIndex) or 0]
        if act then
            local argv = actionArgv(ev, act, function()
                local now = tonumber(actGen) == State.needGeneration and State.needRows[tonumber(actRow) or 0] or nil
                return now and now.actions[tonumber(actIndex) or 0] or nil
            end)
            if argv then
                -- Only the argument list that the command printed for this row, with no shell.
                add(out, afterglow.exec("needs-act", argv, { timeout_ms = extMod.TimeoutMs, max_bytes = extMod.MaxBytes }))
            end
        end
        return out
    end
    return nil
end

-- A click on a row of a section: the pane of the row, or one of its actions.
-- Returns nil for another item.
local function sourceClick(ev: any, item: string): { any }?
    local prefix = string.match(item, "^(%a+_%a+):")
    if prefix ~= "sec_focus" and prefix ~= "sec_act" then
        return nil
    end
    local out = {}
    local source, row, action = extMod.rowOfItem(sections, item, prefix)
    if not row then
        -- The rows changed after this item was drawn: draw the new rows, and run nothing of them.
        return redraw(out, ev.terminal, true)
    end
    if prefix == "sec_act" then
        if action and source then
            local argv = actionArgv(ev, action, function()
                local _, _, now = extMod.rowOfItem(sections, item, prefix)
                return now
            end)
            if argv then
                -- Only the argument list that the command printed for this row, with no shell.
                add(out, afterglow.exec("ext-act:" .. source.serial, argv, { timeout_ms = extMod.TimeoutMs, max_bytes = extMod.MaxBytes }))
            end
        end
        return out
    end
    local pane = paneOfRow(row, ev.terminal)
    if pane then
        add(out, afterglow.focus(pane))
    end
    return out
end

function script.on_dock_click(ev)
    local item = ev.item
    if not item then
        return nil
    end
    if userPress(ev) then
        -- The rows that this press moves in the tab are the user's own move.
        reqMod.touch(requests, tick)
    else
        -- The press of an accessibility client is no action of the user. The rows that it moves count as
        -- moved by a program, also right after a press of the user, and a mode that it starts or moves is not
        -- the user's: its keys answer nothing.
        reqMod.untouch(requests)
        modeByUser = false
        triage.by_user = false
    end
    if ev.dock == "fleet_sidebar" or ev.dock == "fleet_topbar" then
        local handled = sourceClick(ev, item)
        if handled then
            return handled
        end
    end

    -- Pane header clicks
    if ev.dock == "fleet_pane" and ev.scope == "pane" and ev.pane then
        if item == "focus" then
            return afterglow.focus(ev.pane)
        elseif item == "diff" then
            local out = {}
            runDiff(out, ev.pane, ev.terminal)
            return out
        elseif item == "close" then
            return afterglow.close(ev.pane)
        end
        return nil
    end

    local out = {}
    local function leaveModes()
        if endModes() then
            add(out, afterglow.end_key_mode())
        end
    end

    if item == "open_menu" and ev.pane then
        leaveModes()
        modeByUser = userPress(ev)
        appendAll(out, fleetMenu.open(menuState, ev.pane))
        return redraw(out, ev.terminal, true)
    elseif (item == "open_deck" or string.sub(item, 1, 10) == "open_deck:") and ev.pane then
        local term = ev.terminal
        if endModes() then
            local _, _, fresh = awaitFresh(afterglow.end_key_mode(), term)
            term = fresh
        end
        local deckTab = string.match(item, "^open_deck:(%a+)$")
        if not deckTab and config.dashboard == "tab" then
            -- The Deck button shows the dashboard tab. The Deck overlay stays on its key and its command.
            local _, freshTerm = openDashboard(out, ev.pane, term)
            return redraw(out, freshTerm, true)
        end
        openDeck(out, ev.pane, term, deckTab)
        return out
    elseif item == "open_dashboard" and ev.pane then
        local term = ev.terminal
        if endModes() then
            local _, _, fresh = awaitFresh(afterglow.end_key_mode(), term)
            term = fresh
        end
        local _, freshTerm = openDashboard(out, ev.pane, term)
        return redraw(out, freshTerm, true)
    elseif item == "tab_scroll_left" then
        local cur = ds.tab_scroll[ev.window] or ds.tab_first[ev.window] or 1
        ds.tab_scroll[ev.window] = math.max(1, cur - 1)
        ds.tab_scroll_end[ev.window] = nil
        return redraw(out, ev.terminal, true)
    elseif item == "tab_scroll_right" then
        local curLast = math.max(1, ds.tab_last[ev.window] or ds.tab_first[ev.window] or 1)
        ds.tab_scroll_end[ev.window] = curLast + 1
        return redraw(out, ev.terminal, true)
    elseif item == "open_diff" and ev.pane then
        if endModes() then
            afterglow.await(afterglow.end_key_mode())
        end
        runDiff(out, ev.pane, ev.terminal)
        return out
    elseif item == "open_worktrees" and ev.pane then
        if endModes() then
            afterglow.await(afterglow.end_key_mode())
        end
        runWorktreeManager(out, ev.pane, ev.terminal)
        return out
    elseif item == "open_git_actions" and ev.pane then
        if endModes() then
            afterglow.await(afterglow.end_key_mode())
        end
        runGitActions(out, ev.pane, ev.terminal)
        return out
    elseif item == "open_pr_feedback" and ev.pane then
        if endModes() then
            afterglow.await(afterglow.end_key_mode())
        end
        runPrFeedback(out, ev.pane, ev.terminal)
        return out
    elseif item == "toggle_sidebar" or item == "hide_sidebar" or item == "toggle_inspector" or item == "hide_inspector" or item == "hide_footer" then
        leaveModes()
        if item == "toggle_sidebar" then
            setDock("sidebar", ev.terminal, ev.window, nil)
        elseif item == "hide_sidebar" then
            setDock("sidebar", ev.terminal, ev.window, false)
        elseif item == "toggle_inspector" then
            setDock("inspector", ev.terminal, ev.window, nil)
        elseif item == "hide_inspector" then
            setDock("inspector", ev.terminal, ev.window, false)
        else
            setDock("footer", ev.terminal, ev.window, false)
        end
        saveToggles(out)
        return redraw(out, ev.terminal, true)
    elseif item == "toggle_sidebar_mode" then
        leaveModes()
        UI.sidebarMode = UI.sidebarMode == "worktree" and "window" or "worktree"
        W.sidebarScroll[ev.window] = 0
        saveToggles(out)
        return redraw(out, ev.terminal, true)
    elseif item == "new_tab" and ev.pane then
        return afterglow.new_tab(ev.pane)
    elseif item == "spawn_agent" and ev.pane then
        if endModes() then
            afterglow.await(afterglow.end_key_mode())
        end
        runSpawn(out, ev.pane)
        return out
    elseif item == "spawn_fanout" and ev.pane then
        if endModes() then
            afterglow.await(afterglow.end_key_mode())
        end
        runSpawnFanout(out, ev.pane)
        return out
    elseif item == "next_attention" then
        leaveModes()
        appendAll(out, (jumpAttentionOrAttach(ev.terminal, false)))
        return redraw(out, ev.terminal, true)
    elseif item == "open_triage" then
        local wasMenu = menuState.active
        fleetMenu.close(menuState)
        modeByUser = userPress(ev)
        local effects, jumped = jumpAttentionOrAttach(ev.terminal, true)
        triage.by_user = triage.active and modeByUser
        if wasMenu and not (jumped and triage.active) then
            add(out, afterglow.end_key_mode())
        end
        appendAll(out, effects)
        return redraw(out, ev.terminal, true)
    elseif item == "end_mode" then
        local overviewWasOpen = overviewState.active
        endModes()
        add(out, afterglow.end_key_mode())
        if overviewWasOpen and ev.pane then
            add(out, afterglow.overview(ev.pane, "close"))
        end
        return redraw(out, ev.terminal, true)
    elseif item == "open_overview" and ev.pane then
        local terminal = ev.terminal
        if endModes() then
            local _, _, fresh = awaitFresh(afterglow.end_key_mode(), terminal)
            terminal = fresh
        end
        modeByUser = userPress(ev)
        local effects, freshTerm = overviewMod.open(overviewState, ev.pane, terminal, keybinds, config)
        appendAll(out, effects)
        return redraw(out, freshTerm, true)
    end

    if item == "open_needs" then
        leaveModes()
        W.inspectorTab[ev.window] = "needs"
        W.inspectorScroll[ev.window] = 0
        setDock("inspector", ev.terminal, ev.window, true)
        saveToggles(out)
        return redraw(out, ev.terminal, true)
    end
    local needsEffects = needsClick(ev, item)
    if needsEffects then
        return needsEffects
    end

    -- Right inspector actions
    local inspTab = string.match(item, "^insp_tab:(%a+)$")
    if inspTab and (inspTab == "changes" or inspTab == "pr" or inspTab == "worktrees" or inspTab == "needs") then
        W.inspectorTab[ev.window] = inspTab
        W.inspectorScroll[ev.window] = 0
        if inspTab == "pr" and ev.pane and ev.pane.cwd then
            maybeStartGh(out, ev.terminal)
        end
        return redraw(out, ev.terminal, true)
    end
    local inspScope = string.match(item, "^insp_scope:(%a+)$")
    if inspScope and (inspScope == "working" or inspScope == "branch") then
        W.inspectorScope[ev.window] = inspScope
        W.inspectorScroll[ev.window] = 0
        return redraw(out, ev.terminal, true)
    end
    if item == "insp_refresh" then
        Async.ghMissing = false
        Async.backoffUntil = {}
        Async.failures = {}
        if ev.pane and ev.pane.cwd then
            invalidateGit(ev.pane.cwd, true)
        end
        maybeStartGit(out, ev.terminal)
        maybeStartGh(out, ev.terminal)
        return redraw(out, ev.terminal, true)
    elseif item == "git_stage_all" and ev.pane and ev.pane.cwd then
        local ok, msg = gitMod.stageAll(ev.pane.cwd)
        add(out, afterglow.notify("Agent Fleet", ok and "Staged all changes" or ("Stage failed: " .. msg), ev.pane))
        invalidateGit(ev.pane.cwd, false)
        return redraw(out, nil)
    elseif item == "git_commit" and ev.pane and ev.pane.cwd then
        local ok, msg = gitMod.commitPrompt(ev.pane, ev.pane.cwd)
        if msg then
            add(out, afterglow.notify("Agent Fleet", ok and ("Committed: " .. msg) or ("Commit failed: " .. msg), ev.pane))
        end
        if ok then
            invalidateGit(ev.pane.cwd, true)
        end
        return redraw(out, nil)
    elseif item == "git_push" and ev.pane and ev.pane.cwd then
        local ok, msg = gitMod.pushBranch(ev.pane.cwd)
        add(out, afterglow.notify("Agent Fleet", ok and "Pushed branch to origin" or ("Push failed: " .. msg), ev.pane))
        invalidateGit(ev.pane.cwd, true)
        return redraw(out, nil)
    elseif (item == "insp_pr_open" or item == "insp_pr_create") and ev.pane and ev.pane.cwd then
        local g = gitMod.lookupByCwd(Async.gitCache, ev.pane.cwd)
        local cwd = (g and g.wt_root ~= "" and g.wt_root) or ev.pane.cwd
        runOpenOrCreatePr(out, ev.pane, cwd, lookupPr(g))
        return redraw(out, nil)
    elseif item == "insp_send_ci" and ev.pane and ev.pane.cwd then
        local g = gitMod.lookupByCwd(Async.gitCache, ev.pane.cwd)
        local cwd = (g and g.wt_root ~= "" and g.wt_root) or ev.pane.cwd
        local effs, err = gitMod.sendGhFeedbackToPane(ev.pane, packageAssets.gh_probe, "failed-logs", cwd, g and g.label or nil, nil, config.review_submit_mode)
        appendAll(out, effs)
        if err then
            add(out, afterglow.notify("Agent Fleet", err, ev.pane))
        end
        return out
    elseif item == "insp_send_comments" and ev.pane and ev.pane.cwd then
        local g = gitMod.lookupByCwd(Async.gitCache, ev.pane.cwd)
        local cwd = (g and g.wt_root ~= "" and g.wt_root) or ev.pane.cwd
        local effs, err = gitMod.sendGhFeedbackToPane(ev.pane, packageAssets.gh_probe, "pr-comments", cwd, g and g.label or nil, nil, config.review_submit_mode)
        appendAll(out, effs)
        if err then
            add(out, afterglow.notify("Agent Fleet", err, ev.pane))
        end
        return out
    elseif item == "insp_wt_new" and ev.pane and ev.pane.cwd then
        createWorktreeAndSpawn(out, ev.pane, ev.pane.cwd)
        return out
    end

    -- Inspector file, check, and worktree rows
    local irefs = W.inspectorRefs[ev.window]
    if irefs and ev.pane then
        local fIdx = tonumber(string.match(item, "^ifile:(%d+)$") or "")
        if fIdx and irefs.files[fIdx] then
            local fref = irefs.files[fIdx]
            if ev.button == "right" then
                inspectorFileContextMenu(out, ev.pane, fref, ev.terminal)
                return out
            end
            runDiff(out, ev.pane, ev.terminal, fref.scope, fref.entry.path)
            return out
        end
        local cIdx = tonumber(string.match(item, "^ichk:(%d+)$") or "")
        if cIdx and irefs.checks[cIdx] then
            local chk = irefs.checks[cIdx]
            local g = ev.pane.cwd and gitMod.lookupByCwd(Async.gitCache, ev.pane.cwd) or nil
            local cwd = (g and g.wt_root ~= "" and g.wt_root) or ev.pane.cwd
            if ev.button == "right" then
                local mItems = {}
                if chk.bucket == "fail" then
                    table.insert(mItems, { id = "send-logs", title = "Send Failure Logs to Agent" })
                end
                if chk.url ~= "" then
                    table.insert(mItems, { id = "open", title = "Open Check in Browser" })
                end
                if #mItems > 0 then
                    local ch = afterglow.await(afterglow.menu(ev.pane, mItems))
                    if ch and ch.id == "send-logs" then
                        local effs, err = gitMod.sendGhFeedbackToPane(ev.pane, packageAssets.gh_probe, "failed-logs", cwd, g and g.label or nil, chk.name, config.review_submit_mode)
                        appendAll(out, effs)
                        if err then
                            add(out, afterglow.notify("Agent Fleet", err, ev.pane))
                        end
                    elseif ch and ch.id == "open" then
                        add(out, afterglow.open_url(chk.url))
                    end
                end
                return out
            end
            if chk.bucket == "fail" then
                local effs, err = gitMod.sendGhFeedbackToPane(ev.pane, packageAssets.gh_probe, "failed-logs", cwd, g and g.label or nil, chk.name, config.review_submit_mode)
                appendAll(out, effs)
                if err then
                    add(out, afterglow.notify("Agent Fleet", err, ev.pane))
                end
                return out
            elseif chk.url ~= "" then
                return afterglow.open_url(chk.url)
            end
            return nil
        end
        local wIdx = tonumber(string.match(item, "^iwt:(%d+)$") or "")
        if wIdx and irefs.worktrees[wIdx] then
            local wref = irefs.worktrees[wIdx]
            if ev.button == "right" then
                worktreeContextMenu(out, ev.pane, wref.entry.path, wref.entry.branch, wref.entry.is_main, wref.pane_id, ev.terminal)
                return out
            end
            if wref.pane_id then
                local target = afterglow.panes(ev.terminal, "pane", wref.pane_id)[1]
                if target then
                    return afterglow.focus(target)
                end
            end
            runSpawnInDir(out, ev.pane, wref.entry.path, wref.entry.branch)
            return out
        end
    end

    -- Left sidebar worktree and repo-add rows
    local srefs = W.sidebarRefs[ev.window]
    if srefs and ev.pane then
        local wtH = tonumber(string.match(item, "^wt:(%d+)$") or "")
        if wtH and srefs.worktrees[wtH] then
            local w = srefs.worktrees[wtH]
            if ev.button == "right" then
                worktreeContextMenu(out, ev.pane, w.path, w.branch, w.is_main, w.pane_id, ev.terminal)
                return out
            end
            if w.pane_id then
                local target = afterglow.panes(ev.terminal, "pane", w.pane_id)[1]
                if target then
                    return afterglow.focus(target)
                end
            end
            runSpawnInDir(out, ev.pane, w.path, w.branch)
            return out
        end
        local repoH = tonumber(string.match(item, "^repo_wt:(%d+)$") or "")
        if repoH and srefs.repos[repoH] then
            createWorktreeAndSpawn(out, ev.pane, srefs.repos[repoH].sample_cwd)
            return out
        end
    end

    -- A pane or a subagent in the sidebar
    local paneIdStr = string.match(item, "^pane:(%d+)$") or string.match(item, "^sub:(%d+):%d+$")
    if paneIdStr then
        local paneId = tonumber(paneIdStr)
        local target = paneId and afterglow.panes(ev.terminal, "pane", paneId)[1]
        if not target then
            return nil
        end
        if ev.button == "middle" and string.sub(item, 1, 5) == "pane:" then
            if not ev.pane then
                return nil
            end
            local label = st.truncate(st.paneLabel(target, panesMeta[target.id], ev.terminal), 48)
            local agreed, fresh = confirm(ev.pane, "Close the pane " .. label .. "?", "Close pane", ev.terminal)
            if agreed and afterglow.panes(fresh, "pane", target.id)[1] then
                return afterglow.close(target.id)
            end
            return nil
        elseif ev.button == "right" and ev.pane then
            return paneContextMenu(ev.pane, target, ev.terminal)
        end
        if overviewState.active then
            overviewMod.reset(overviewState)
            return {
                afterglow.overview(target, "close"),
                afterglow.end_key_mode(),
                afterglow.focus(target),
            }
        end
        return afterglow.focus(target)
    end

    -- A tab in the top bar
    local tabId = tonumber(string.match(item, "^tab:(%d+)$") or "")
    if tabId then
        for _, tab in ipairs(ev.terminal.tabs) do
            if tab.id == tabId and tab.active_pane ~= 0 then
                if ev.button == "right" then
                    return afterglow.tab_menu(tab.active_pane)
                elseif ev.button == "middle" then
                    return afterglow.action(tab.active_pane, "close_tab")
                end
                if overviewState.active then
                    overviewMod.reset(overviewState)
                    return {
                        afterglow.overview(tab.active_pane, "close"),
                        afterglow.end_key_mode(),
                        afterglow.focus(tab.active_pane),
                    }
                end
                return afterglow.focus(tab.active_pane)
            end
        end
        return nil
    end

    -- A detached mux session in the sidebar
    local sess = st.muxByHandle(muxSessions, tonumber(string.match(item, "^mux:(%d+)$") or ""))
    if sess then
        local name = sess.name
        if ev.button == "middle" then
            if ev.pane and (confirm(ev.pane, "End the session " .. st.truncate(name, 48) .. "?", "End session", ev.terminal)) then
                return afterglow.mux_kill(name)
            end
            return nil
        elseif ev.button == "right" and ev.pane then
            return muxContextMenu(ev.pane, name, ev.terminal)
        end
        return afterglow.mux_attach(name)
    end

    return nil
end

-- The keys of the fleet menu.
local function menuKey(ev: any): { any }
    local action, paneNum = fleetMenu.resolveAction(ev)
    local targetWin = menuState.window_id
        or (ev.pane and ev.pane.window)
        or (ev.terminal.active_window ~= 0 and ev.terminal.active_window or nil)
    local target = (ev.pane and afterglow.panes(ev.terminal, "pane", ev.pane)[1])
        or (menuState.pane_id and afterglow.panes(ev.terminal, "pane", menuState.pane_id)[1])
        or nil
    fleetMenu.close(menuState)
    local out = {}

    local function leaveAndFlush(freshTerm: any): any
        local pre = {}
        flush(pre, freshTerm, 16)
        if #pre > 0 then
            afterglow.await_all(pre)
        end
        return freshTerm
    end

    if action == "triage" then
        local effects, jumped = jumpAttentionOrAttach(ev.terminal, true)
        -- The triage of a menu that a program opened answers nothing.
        triage.by_user = triage.active and modeByUser
        if not (jumped and triage.active) then
            add(out, afterglow.end_key_mode())
        end
        appendAll(out, effects)
        return redraw(out, ev.terminal, true)
    elseif action == "overview" and target then
        local _, _, fresh = awaitFresh(afterglow.end_key_mode(), ev.terminal)
        local pane = afterglow.panes(fresh, "pane", target.id)[1]
        if not pane then
            return redraw(out, fresh, true)
        end
        local effects, freshTerm = overviewMod.open(overviewState, pane, fresh, keybinds, config)
        appendAll(out, effects)
        return redraw(out, freshTerm or fresh, true)
    elseif (action == "deck" or action == "spawn" or action == "spawn-fanout" or action == "worktrees" or action == "git-actions" or action == "pr-feedback" or action == "diff") and target then
        local _, _, fresh = awaitFresh(afterglow.end_key_mode(), ev.terminal)
        leaveAndFlush(fresh)
        local pane = afterglow.panes(fresh, "pane", target.id)[1]
        if pane then
            if action == "deck" then
                openDeck(out, pane, fresh, nil)
            elseif action == "spawn" then
                runSpawn(out, pane)
            elseif action == "spawn-fanout" then
                runSpawnFanout(out, pane)
            elseif action == "worktrees" then
                runWorktreeManager(out, pane, fresh)
            elseif action == "git-actions" then
                runGitActions(out, pane, fresh)
            elseif action == "pr-feedback" then
                runPrFeedback(out, pane, fresh)
            elseif action == "diff" then
                runDiff(out, pane, fresh)
            end
        end
        return out
    elseif action == "toggle-sidebar" or action == "toggle-inspector" or action == "toggle-footer" or action == "toggle-topbar" or action == "toggle-headers" then
        local dockName = ({
            ["toggle-sidebar"] = "sidebar",
            ["toggle-inspector"] = "inspector",
            ["toggle-footer"] = "footer",
            ["toggle-topbar"] = "topbar",
            ["toggle-headers"] = "pane_headers",
        })[action]
        setDock(dockName, ev.terminal, targetWin, nil)
        add(out, afterglow.end_key_mode())
        saveToggles(out)
        return redraw(out, ev.terminal, true)
    elseif action == "toggle-sidebar-mode" then
        UI.sidebarMode = UI.sidebarMode == "worktree" and "window" or "worktree"
        if targetWin then
            W.sidebarScroll[targetWin] = 0
        end
        add(out, afterglow.end_key_mode())
        saveToggles(out)
        return redraw(out, ev.terminal, true)
    elseif action == "next-attention" then
        add(out, afterglow.end_key_mode())
        appendAll(out, (jumpAttentionOrAttach(ev.terminal, false)))
        return redraw(out, ev.terminal, true)
    elseif action == "focus-pane" and paneNum and targetWin then
        local chosen = fleetMenu.windowPanesOrdered(ev.terminal, targetWin)[paneNum]
        add(out, afterglow.end_key_mode())
        if chosen then
            add(out, afterglow.focus(chosen))
        end
        return redraw(out, ev.terminal, true)
    end

    add(out, afterglow.end_key_mode())
    return redraw(out, ev.terminal, true)
end

local function overviewKey(ev: any): { any }?
    local targetWin = overviewState.window_id or (ev.pane and ev.pane.window) or ev.terminal.active_window
    local target = ev.pane and afterglow.panes(ev.terminal, "pane", ev.pane)[1]
    local effects, handled, followUp = overviewMod.handleKey(overviewState, ev, panesMeta, keybinds, config, deckMod.dashboardIds(ds))
    if not handled then
        return nil
    end
    local out = {}
    if followUp == "menu" or followUp == "triage" or followUp == "spawn" or followUp == "diff" then
        local res = afterglow.await_all(effects)
        local fresh = (res and res[#res] and res[#res].terminal) or ev.terminal
        local activeId = fresh.active_pane ~= 0 and fresh.active_pane or (target and target.id)
        local pane = activeId and afterglow.panes(fresh, "pane", activeId)[1]
        if followUp == "menu" and pane then
            appendAll(out, fleetMenu.open(menuState, pane))
        elseif followUp == "triage" then
            appendAll(out, (jumpAttentionOrAttach(fresh, true)))
            triage.by_user = triage.active and modeByUser
        elseif followUp == "spawn" and pane then
            runSpawn(out, pane)
            return out
        elseif followUp == "diff" and pane then
            runDiff(out, pane, fresh)
            return out
        end
        return redraw(out, fresh, true)
    end
    appendAll(out, effects)
    if followUp == "toggle-sidebar" then
        setDock("sidebar", ev.terminal, targetWin, nil)
        saveToggles(out)
    elseif followUp == "toggle-inspector" then
        setDock("inspector", ev.terminal, targetWin, nil)
        saveToggles(out)
    elseif followUp == "toggle-footer" then
        setDock("footer", ev.terminal, targetWin, nil)
        saveToggles(out)
    elseif followUp == "toggle-topbar" then
        setDock("topbar", ev.terminal, targetWin, nil)
        saveToggles(out)
    elseif followUp == "toggle-headers" then
        setDock("pane_headers", ev.terminal, targetWin, nil)
        saveToggles(out)
    end
    return redraw(out, ev.terminal, true)
end

function script.on_key(ev)
    if modeByUser or triage.by_user then
        -- A key of a mode that the user started: the rows that it moves in the tab are the user's own move.
        reqMod.touch(requests, tick)
    end
    if menuState.active then
        return menuKey(ev)
    end
    if overviewState.active then
        return overviewKey(ev)
    end
    if triage.active then
        local effects, handled, followUp = triageMod.handleKey(triage, ev, panesMeta, config, requests, tick, deckMod.dashboardIds(ds))
        if not handled then
            return nil
        end
        local out = {}
        if followUp == "diff" then
            local res = afterglow.await_all(effects)
            local fresh = (res and res[#res] and res[#res].terminal) or ev.terminal
            local target = ev.pane and afterglow.panes(fresh, "pane", ev.pane)[1]
            if target then
                runDiff(out, target, fresh)
            end
            return out
        end
        if followUp == "needs" and triage.window_id then
            reqMod.touch(requests, tick)
            -- An allow needs the whole call: the tab shows it, with its buttons.
            W.inspectorTab[triage.window_id] = "needs"
            W.inspectorScroll[triage.window_id] = 0
            setDock("inspector", ev.terminal, triage.window_id, true)
        end
        appendAll(out, effects)
        return redraw(out, ev.terminal, true)
    end
    return afterglow.end_key_mode()
end

------------------------------------------------------------------------------
-- Commands


-- A key mode that a program started (aglow run, afterglow ctl action) answers
-- nothing in triage: a program in a pane must not turn the keys that the user
-- types into an answer. Each command that starts or moves a key mode notes
-- its source, and a click of the user does too.
local function noteModeSource(ev: any)
    modeByUser = Lim.FocusSources[ev.source] == true
    if not modeByUser then
        triage.by_user = false
    end
end

local function commandPane(ev: any): any?
    if ev.pane then
        return afterglow.panes(ev.terminal, "pane", ev.pane)[1]
    end
    if Lim.FocusSources[ev.source] and ev.terminal.active_pane ~= 0 then
        return afterglow.panes(ev.terminal, "pane", ev.terminal.active_pane)[1]
    end
    return nil
end


local function argsFrom(args: { string }, first: number): string
    local parts = {}
    for i = first, #args do
        table.insert(parts, args[i])
    end
    return table.concat(parts, " ")
end

local function toggleCommand(ev: any, target: any?, dockName: string, label: string): { any }
    local winId = target and target.window or nil
    local on = setDock(dockName, ev.terminal, winId, nil)
    local out = {}
    saveToggles(out)
    add(out, afterglow.output(ev, label .. (on and ": on\n" or ": off\n")))
    return redraw(out, ev.terminal, true)
end

local function subagentCommand(ev: any, target: any): { any }
    local action = ev.args[1]
    local out = {}
    local changed = false
    local nextEff: st.AgentState = st.paneState(target, panesMeta[target.id])
    local notifySub: { name: string, text: string }? = nil
    local function subOf(id: string): st.SubagentMeta?
        local meta = panesMeta[target.id]
        return meta and meta.subagents[id]
    end

    if action == "start" then
        local subId = st.cleanSubagentId(ev.args[2])
        if not subId then
            return fail(ev, "usage: subagent start ID [NAME] [TEXT...]", 2)
        end
        local name = (ev.args[3] and ev.args[3] ~= "") and ev.args[3] or subId
        local msg = argsFrom(ev.args, 4)
        changed, nextEff = st.upsertSubagent(panesMeta, target.id, subId, name, "working", msg ~= "" and msg or "Starting…", tick, target.focused)
    elseif action == "update" then
        local subId = st.cleanSubagentId(ev.args[2])
        local state = st.validState(ev.args[3])
        if not subId or not state then
            return fail(ev, "usage: subagent update ID STATE [--name NAME] [TEXT...]", 2)
        end
        local name: string? = nil
        local msgParts = {}
        local i = 4
        while i <= #ev.args do
            if ev.args[i] == "--name" and ev.args[i + 1] then
                name = ev.args[i + 1]
                i += 2
            else
                table.insert(msgParts, ev.args[i])
                i += 1
            end
        end
        local msg = #msgParts > 0 and table.concat(msgParts, " ") or nil
        local prev = subOf(subId)
        local prevState = prev and prev.state or ""
        agentReported(target.id, state, subId)
        changed, nextEff = st.upsertSubagent(panesMeta, target.id, subId, name, state, msg, tick, target.focused)
        if not target.focused and (state == "blocked" or state == "error") and prevState ~= state then
            local cur = subOf(subId)
            notifySub = {
                name = cur and cur.name or (name or subId),
                text = msg or (state == "blocked" and "Needs approval" or "Subagent error"),
            }
        end
    elseif action == "stop" then
        local subId = st.cleanSubagentId(ev.args[2])
        local state = st.validState((ev.args[3] and ev.args[3] ~= "") and ev.args[3] or "done")
        if not subId or not (state == "done" or state == "error" or state == "idle") then
            return fail(ev, "usage: subagent stop ID [done|error|idle] [TEXT...]", 2)
        end
        local msg = argsFrom(ev.args, 4)
        agentReported(target.id, state, subId)
        changed, nextEff = st.upsertSubagent(panesMeta, target.id, subId, nil, state, msg ~= "" and msg or nil, tick, target.focused)
        if not target.focused and state == "error" then
            local cur = subOf(subId)
            notifySub = { name = cur and cur.name or subId, text = msg ~= "" and msg or "Subagent failed" }
        end
    elseif action == "finish-all" then
        local state = st.validState((ev.args[2] and ev.args[2] ~= "") and ev.args[2] or "done")
        if not (state == "done" or state == "error" or state == "idle") then
            return fail(ev, "usage: subagent finish-all [done|error|idle] [TEXT...]", 2)
        end
        local msg = argsFrom(ev.args, 3)
        reqMod.dropPane(requests, target.id, "the subagents ended", tick, true)
        changed, nextEff = st.finishActiveSubagents(panesMeta, target.id, state, msg ~= "" and msg or nil, tick)
    elseif action == "clear" then
        reqMod.dropPane(requests, target.id, "the subagents ended", tick, true)
        changed, nextEff = st.clearSubagents(panesMeta, target.id, false)
    elseif action == "clear-finished" then
        changed, nextEff = st.clearSubagents(panesMeta, target.id, true)
    else
        return fail(ev, "usage: subagent <start|update|stop|finish-all|clear|clear-finished> [ARGS...]", 2)
    end

    if changed then
        pulseFor(out, target, nextEff)
    end
    if notifySub then
        add(
            out,
            afterglow.notify(
                st.truncate(st.paneLabel(target, panesMeta[target.id], ev.terminal), 32) .. " › " .. st.truncate(notifySub.name, 48),
                notifySub.text,
                target
            )
        )
    end
    add(out, afterglow.output(ev, nextEff .. "\n"))
    return redraw(out, ev.terminal, true)
end

local function spawnWorker(ev: any, target: any?): { any }
    local usage = "usage: spawn-worker NAME [--detach] [--cwd DIR] [--] [COMMAND...]"
    local name = ev.args[1]
    if not name or name == "" then
        return fail(ev, usage, 2)
    end
    name = st.cleanText(name, 64)
    local detach = false
    local cwd = ev.cwd or ""
    local i = 2
    while i <= #ev.args do
        local a = ev.args[i]
        if a == "--" then
            i += 1
            break
        elseif a == "--detach" then
            detach = true
        elseif a == "--cwd" then
            if not ev.args[i + 1] then
                return fail(ev, usage, 2)
            end
            cwd = ev.args[i + 1]
            i += 1
        elseif string.sub(a, 1, 2) == "--" then
            return fail(ev, "unknown option " .. a .. "\n" .. usage, 2)
        else
            break
        end
        i += 1
    end
    local argv: { string } = {}
    for j = i, #ev.args do
        table.insert(argv, ev.args[j])
    end
    if cwd ~= "" and string.sub(cwd, 1, 1) ~= "/" then
        return fail(ev, "--cwd needs an absolute directory", 2)
    end

    if detach then
        local created, err = afterglow.await(afterglow.mux_new({
            name = name,
            cwd = cwd ~= "" and cwd or nil,
            command = argv,
            agent = config.agent_sessions,
            detach = true,
        }))
        if not created then
            return fail(ev, err and err.message or "could not start the session")
        end
        return { afterglow.output(ev, "session=" .. tostring(created.name) .. " session_pane=" .. tostring(created.session_pane) .. "\n") }
    end
    if not target then
        return fail(ev, Lim.NoPane)
    end
    local created, err, fresh = awaitFresh(afterglow.split(target, "right", argv, {
        cwd = cwd ~= "" and cwd or nil,
        env = { AFTERGLOW_AGENT_NAME = name },
    }), ev.terminal)
    if not created or not created.pane_id then
        return fail(ev, err and err.message or "could not split the pane")
    end
    local meta = st.ensure(panesMeta, created.pane_id, tick)
    meta.agent = name
    st.setState(panesMeta, created.pane_id, #argv > 0 and "working" or "idle", nil, tick, false, "agent")
    local out = {}
    add(out, afterglow.set_title(created.pane_id, name))
    add(out, afterglow.output(ev, "pane=" .. tostring(created.pane_id) .. "\n"))
    return redraw(out, fresh)
end

local function renderPreview(ev: any, target: any?): { any }
    local src = ev.args[1]
    if not src or src == "" then
        return fail(ev, "usage: render-preview PATH_OR_URL", 2)
    end
    if not target then
        return fail(ev, Lim.NoPane)
    end
    local isUrl = string.match(src, "^https?://") ~= nil
    local cwd = (type(ev.cwd) == "string" and string.sub(ev.cwd, 1, 1) == "/") and ev.cwd or nil
    if not isUrl then
        if string.sub(src, 1, 1) ~= "/" and not cwd then
            return fail(ev, "a relative path needs the directory of the client", 2)
        end
        if string.sub(src, 1, 1) == "-" then
            src = "./" .. src
        end
    end
    local sh = isUrl
            and 'dir=$(mktemp -d) || exit 1; trap \'rm -rf "$dir"\' EXIT; shot="$dir/shot.png"; '
                .. 'if command -v chromium >/dev/null 2>&1; then chromium --headless --disable-gpu --window-size=1280,720 --screenshot="$shot" "$1" >/dev/null 2>&1; '
                .. 'elif command -v google-chrome >/dev/null 2>&1; then google-chrome --headless --disable-gpu --window-size=1280,720 --screenshot="$shot" "$1" >/dev/null 2>&1; '
                .. 'else echo "No headless browser (chromium or google-chrome) found" >&2; exit 1; fi; '
                .. 'aglow icat "$shot"; echo ""; printf "Preview of %s. Press Enter to close." "$1"; read -r _'
        or 'aglow icat "$1"; echo ""; printf "Preview of %s. Press Enter to close." "$1"; read -r _'
    return {
        afterglow.overlay(target, { "sh", "-c", sh, "_", src }, {
            cwd = cwd,
            title = "Preview · " .. st.truncate(src, 48),
            width = "85%",
            height = "85%",
            position = "center",
            border = true,
            capture = "none",
        }),
    }
end

-- The `request` command: a hook of an agent asks for a permission or sends
-- a question, as JSON on standard input, and waits for the answer. The run
-- prints one line when the request waits, and one line with the decision at
-- its end: allow, deny, or none when the agent must ask in its terminal.
local function requestCommand(ev: any, target: any?): { any }
    if ev.source ~= "shell" and ev.source ~= "remote" then
        return fail(ev, "request: run it with aglow run, with the request on standard input", 2)
    end
    if not target then
        return fail(ev, Lim.NoPane)
    end
    local fields, err = reqMod.parse(ev.stdin)
    if not fields then
        return fail(ev, "request: " .. (err or "the request is refused"), 2)
    end
    local host = (ev.source == "remote" and type(ev.remote) == "table" and ev.remote.host) or target.session_host or ""
    -- A request that holds the dialog of its agent back waits a short time: the agent cannot ask
    -- in its terminal before the run ends.
    local wait = fields.holds and config.held_request_wait_seconds or config.request_wait_seconds
    local req = reqMod.add(requests, target.id, fields, host, tick, wait)
    if not req then
        return { afterglow.output(ev, reqMod.decisionLine(nil, "none", "too many requests wait")) }
    end

    -- The client reports blocked only after this line, so the reports of the
    -- pane from before the request never end it.
    local _, outErr = afterglow.await(afterglow.output(ev, reqMod.waitingLine(wait)))
    if outErr then
        reqMod.endUnanswered(requests, req, outErr.code == "cancelled" and "the client left" or "the script is busy", tick)
    end
    State.dirty = true
    local draw = {}
    armDraw(draw)
    for _, effect in ipairs(draw) do
        local _, drawErr = afterglow.await(effect)
        if drawErr then
            -- The timer did not start: the next change or tick arms it again.
            State.drawArmedTick = nil
        end
    end
    while req.decision == nil and tick < req.deadline do
        local _, sleepErr = afterglow.sleep(250)
        if sleepErr then
            reqMod.endUnanswered(requests, req, sleepErr.code == "cancelled" and "the client left" or "the script is busy", tick)
        end
    end
    if req.decision == nil then
        reqMod.endUnanswered(requests, req, "no answer in " .. tostring(wait) .. " seconds", tick)
    end
    reqMod.remove(requests, req)
    local out = { afterglow.output(ev, reqMod.decisionLine(req, req.decision or "none", req.reason)) }
    return redraw(out, nil)
end

-- hide-tab: the tab of the pane goes to a mux session that no window shows,
-- and its programs run on. The output is the name of that session, which
-- attach takes. The last tab of a session holds all its panes, and
-- detach_tab refuses it: the session itself leaves its window then.
local function hideTab(ev: any, target: any?): any
    if not target then
        return fail(ev, Lim.NoPane)
    end
    local session = target.session
    if type(session) ~= "string" or session == "" then
        return fail(ev, "hide-tab needs a tab of a mux session: no window keeps a hidden tab running")
    end
    local inTab, inWindow = 0, 0
    for _, p in ipairs(ev.terminal.panes) do
        if p.window == target.window then
            inWindow += 1
            if p.tab_id == target.tab_id then
                inTab += 1
            end
        end
    end
    if inTab >= inWindow then
        -- The window closes with the action, and with it the way to a
        -- client in one of its panes. So the name and the end of the run go
        -- first: a wait for the result of the action would lose the exit
        -- status to the close. The timer tells the user when the window
        -- still shows the session.
        State.hiding[target.window] = session
        return {
            afterglow.output(ev, session .. "\n"),
            afterglow.action(target, "detach_session"),
            -- A timer that waits for an earlier hide would refuse this one,
            -- and look at this window too early: one timer, after the last hide.
            afterglow.cancel(Lim.HideCheck),
            afterglow.timer(Lim.HideCheck, Lim.HideCheckMs),
        }
    end
    local moved, err = afterglow.await(afterglow.detach_tab(target, "background"))
    if err or not moved then
        return fail(ev, (err and err.message) or "could not hide the tab")
    end
    return afterglow.output(ev, tostring(moved.session) .. "\n")
end

-- The commands "allow" and "deny": they answer the oldest open permission
-- request, as its buttons in the "Needs you" tab do. Only a key or the
-- palette answers: a program in a pane or an accessibility client cannot. "allow" answers
-- only a request whose whole card the tab of the focused window shows. Else
-- it shows the card there and answers nothing. A card taller than the tab
-- never shows whole: only its Allow once button allows that call.
-- The output never has the call: a client gets no text of a request.
local function answerOldest(ev: any, command: string): { any }
    if ev.source == "accessibility" then
        -- A palette row that an accessibility client pressed: any program on that bus can press it.
        return fail(ev, command .. " answers no press of an accessibility client. Run it with a key, or choose it in the palette", 2)
    end
    if not Lim.FocusSources[ev.source] then
        return fail(ev, command .. " answers only from a key or the palette", 2)
    end
    local req: reqMod.Request? = nil
    for _, open in ipairs(reqMod.open(requests)) do
        if open.kind == "permission" then
            req = open
            break
        end
    end
    if not req then
        return { afterglow.output(ev, "no permission request is open\n") }
    end
    local allow = command == "allow"
    local winId = ev.terminal.active_window
    local cards = W.shownCards[winId]
    local card = cards and cards[req.handle] or nil
    if allow and card and card.whole and reqMod.rowsMoved(requests, tick) then
        -- The card shows, but it moved a moment ago: the scroll of the user stays.
        return { afterglow.output(ev, "nothing was allowed: the list moved. Run allow again\n") }
    end
    if allow and not (card and card.whole) then
        -- The user allows only a call that shows whole: the tab shows its card from its top row.
        local why = (card and not card.fits)
                and "nothing was allowed: the call is taller than the Needs you tab. Allow it with its Allow once button\n"
            or "nothing was allowed: read the call in the Needs you tab\n"
        local out = { afterglow.output(ev, why) }
        if winId and winId ~= 0 then
            W.inspectorTab[winId] = "needs"
            W.inspectorScroll[winId] = card and (card.top - 1) or 0
            setDock("inspector", ev.terminal, winId, true)
        end
        return redraw(out, ev.terminal, true)
    end
    reqMod.resolve(req, allow and "allow" or "deny", "answered with the " .. command .. " command")
    local meta = panesMeta[req.pane_id]
    if meta then
        triageMod.markAnswered(meta, allow and "working" or "idle", allow and "Approved" or "Denied", req.sub_id)
    end
    return redraw({ afterglow.output(ev, allow and "allowed\n" or "denied\n") }, ev.terminal, true)
end

-- The command "focus-need": it focuses the pane of the first entry of the
-- "Needs you" tab, in the order of the tab.
local function focusNeed(ev: any): { any }
    local terminal = ev.terminal
    local open = reqMod.open(requests)
    local pane: any? = nil
    if open[1] then
        pane = afterglow.panes(terminal, "pane", open[1].pane_id)[1]
    end
    pane = pane or inspector.blockedWithoutRequest(terminal, panesMeta, open, deckMod.dashboardIds(ds))[1]
    if not pane then
        for _, row in ipairs(State.needRows) do
            pane = paneOfRow(row, terminal)
            if pane then
                break
            end
        end
    end
    if not pane then
        return { afterglow.output(ev, "nothing needs you\n") }
    end
    return { afterglow.focus(pane) }
end

function script.run_command(command, ev)
    local target = commandPane(ev)
    local out = {}
    if Lim.FocusSources[ev.source] then
        -- A command of the user: the rows that it moves in the tab are the user's own move.
        reqMod.touch(requests, tick)
    elseif ev.source == "accessibility" then
        -- A palette row of an accessibility client: the rows that it moves are no move of the user.
        reqMod.untouch(requests)
    end

    if command == "dashboard" then
        if not target then
            return fail(ev, Lim.NoPane)
        end
        if config.dashboard == "off" then
            return fail(ev, "dashboard: the dashboard option is off. Run deck fleet for the overlay", 2)
        end
        local err, freshTerm = openDashboard(out, target, ev.terminal)
        if err then
            appendAll(out, fail(ev, err))
        end
        return redraw(out, freshTerm, true)
    elseif command == "deck" or command == "tasks" then
        if not target then
            return fail(ev, Lim.NoPane)
        end
        local tabArg = if command == "tasks" then "tasks" else (ev.args and ev.args[1])
        local validTabs: { [string]: boolean } = { fleet = true, tasks = true, bots = true, needs = true, changes = true, ops = true }
        if tabArg ~= nil and not validTabs[tabArg] then
            return fail(ev, "usage: deck [fleet|tasks|bots|needs|changes|ops]", 2)
        end
        local err = openDeck(out, target, ev.terminal, tabArg)
        if err then
            appendAll(out, fail(ev, err))
        end
        return out
    elseif command == "snapshot" then
        -- A view of the Fleet Deck reads its live data with this command. It changes nothing.
        local snapshot = deckMod.snapshotJson(deckContext(), ev.stdin, ev.terminal)
        if not snapshot then
            return fail(ev, "snapshot: only a view of the Fleet Deck reads the snapshot", 2)
        end
        return { afterglow.output(ev, snapshot .. "\n") }
    elseif command == "act" then
        -- The dashboard tab acts with this command, and stays open.
        local err = deckMod.act(deckContext(), out, ev.stdin, ev.terminal)
        if err then
            return fail(ev, err, 2)
        end
        add(out, afterglow.output(ev, "ok\n"))
        return out
    elseif command == "dispatch" then
        if not extMod.argv(config.dispatch_command) then
            return fail(ev, "dispatch_command is not configured", 2)
        end
        deckMod.flushWorkerOps(ds, addWorker, out)
        deckMod.maybeRunDispatch(ds, config, Async.jobs, tick, jobRunning, addBackground, out, true, true, ev.terminal)
        add(out, afterglow.output(ev, "dispatched\n"))
        return redraw(out, ev.terminal, true)
    elseif command == "menu" then
        if not target then
            return fail(ev, Lim.NoPane)
        end
        endModes()
        noteModeSource(ev)
        appendAll(out, fleetMenu.open(menuState, target))
        return redraw(out, ev.terminal, true)
    elseif command == "toggle-sidebar" then
        return toggleCommand(ev, target, "sidebar", "sidebar")
    elseif command == "toggle-inspector" then
        return toggleCommand(ev, target, "inspector", "inspector")
    elseif command == "toggle-sidebar-mode" then
        UI.sidebarMode = UI.sidebarMode == "worktree" and "window" or "worktree"
        if target and target.window then
            W.sidebarScroll[target.window] = 0
        end
        saveToggles(out)
        add(out, afterglow.output(ev, "sidebar_mode: " .. UI.sidebarMode .. "\n"))
        return redraw(out, ev.terminal, true)
    elseif command == "toggle-topbar" then
        return toggleCommand(ev, target, "topbar", "top bar")
    elseif command == "toggle-footer" then
        return toggleCommand(ev, target, "footer", "footer")
    elseif command == "toggle-headers" then
        return toggleCommand(ev, target, "pane_headers", "pane headers")
    elseif command == "next-attention" then
        -- A program that moves triage to another pane takes its answers away. A user who moves
        -- it gives none back: a menu or an overview that a program opened stays as it is.
        if not Lim.FocusSources[ev.source] then
            noteModeSource(ev)
        end
        appendAll(out, (jumpAttentionOrAttach(ev.terminal, false)))
        return redraw(out, ev.terminal, true)
    elseif command == "triage" then
        fleetMenu.close(menuState)
        noteModeSource(ev)
        appendAll(out, (jumpAttentionOrAttach(ev.terminal, true)))
        triage.by_user = triage.active and modeByUser
        return redraw(out, ev.terminal, true)
    elseif command == "overview" then
        if not target then
            return fail(ev, Lim.NoPane)
        end
        fleetMenu.close(menuState)
        noteModeSource(ev)
        local effects, freshTerm = overviewMod.open(overviewState, target, ev.terminal, keybinds, config)
        appendAll(out, effects)
        return redraw(out, freshTerm, true)
    elseif command == "diff" then
        if not target then
            return fail(ev, Lim.NoPane)
        end
        local modeArg: string? = nil
        local fileArg: string? = nil
        for _, a in ipairs(ev.args or {}) do
            if a == "--working" then
                modeArg = "working"
            elseif a == "--staged" then
                modeArg = "staged"
            elseif a == "--branch" then
                modeArg = "branch"
            elseif string.sub(a, 1, 2) == "--" then
                return fail(ev, "usage: diff [--working|--staged|--branch] [FILE]", 2)
            elseif not fileArg then
                fileArg = a
            end
        end
        local err = runDiff(out, target, ev.terminal, modeArg, fileArg)
        if err then
            appendAll(out, fail(ev, err))
        end
        return out
    elseif command == "spawn" then
        if not target then
            return fail(ev, Lim.NoPane)
        end
        local err = runSpawn(out, target)
        if err then
            appendAll(out, fail(ev, err))
        end
        return out
    elseif command == "spawn-fanout" then
        if not target then
            return fail(ev, Lim.NoPane)
        end
        local err = runSpawnFanout(out, target)
        if err then
            appendAll(out, fail(ev, err))
        end
        return out
    elseif command == "worktrees" then
        if not target then
            return fail(ev, Lim.NoPane)
        end
        local err = runWorktreeManager(out, target, ev.terminal)
        if err then
            appendAll(out, fail(ev, err))
        end
        return out
    elseif command == "git-actions" then
        if not target then
            return fail(ev, Lim.NoPane)
        end
        local err = runGitActions(out, target, ev.terminal)
        if err then
            appendAll(out, fail(ev, err))
        end
        return out
    elseif command == "pr-feedback" then
        if not target then
            return fail(ev, Lim.NoPane)
        end
        local err = runPrFeedback(out, target, ev.terminal)
        if err then
            appendAll(out, fail(ev, err))
        end
        return out
    elseif command == "refresh" then
        local only = ev.args[1]
        if only ~= nil then
            -- One section: its command runs again now, and nothing else.
            if not string.match(only, "^[%w_%-]+$") or #only > 32 or maybeRunSources(out, true, only) == 0 then
                return fail(ev, "refresh: no section has the id " .. st.truncate(st.cleanText(only, 64), 32), 2)
            end
            add(out, afterglow.output(ev, "refreshed\n"))
            return redraw(out, ev.terminal, true)
        end
        Async.ghMissing = false
        Async.backoffUntil = {}
        Async.failures = {}
        for _, g in pairs(Async.gitCache) do
            g.tick = -999
        end
        for _, p in pairs(Async.prCache) do
            p.tick = -999
        end
        maybeStartGit(out, ev.terminal)
        maybeStartGh(out, ev.terminal)
        maybeRunNeeds(out, true)
        maybeRunSources(out, true)
        ds.remote_slots_failures = 0
        ds.remote_slots_backoff_until = -999
        deckMod.maybeRunPanel(ds, config, Async.jobs, tick, jobRunning, addBackground, out, true)
        deckMod.maybeRunRemoteSlotsProbe(ds, config, packageAssets.remote_slots_probe, addBackground, out, tick, hasRoom, true)
        add(out, afterglow.output(ev, "refreshed\n"))
        return redraw(out, ev.terminal, true)
    elseif command == "spawn-worker" then
        return spawnWorker(ev, target)
    elseif command == "render-preview" then
        return renderPreview(ev, target)
    elseif command == "notify-done" then
        if not target then
            return fail(ev, Lim.NoPane)
        end
        local msg = #ev.args > 0 and table.concat(ev.args, " ") or "Ready for review"
        local changed, nextState = st.setState(panesMeta, target.id, "done", msg, tick, target.focused, "agent")
        if changed then
            pulseFor(out, target, nextState)
        end
        add(out, afterglow.notify(st.truncate(st.paneLabel(target, panesMeta[target.id], ev.terminal), 48), st.cleanText(msg), target))
        add(out, afterglow.output(ev, "done\n"))
        return redraw(out, ev.terminal, true)
    elseif command == "report" then
        local state = st.validState(ev.args[1])
        if not state then
            return fail(ev, "usage: report <working|blocked|done|error|idle> [MESSAGE]", 2)
        end
        if not target then
            return fail(ev, Lim.NoPane)
        end
        local msg = argsFrom(ev.args, 2)
        agentReported(target.id, state)
        local changed, nextState = st.setState(panesMeta, target.id, state, msg ~= "" and msg or nil, tick, target.focused, "agent")
        if changed then
            pulseFor(out, target, nextState)
        end
        add(out, afterglow.output(ev, nextState .. "\n"))
        return redraw(out, ev.terminal, true)
    elseif command == "request" then
        return requestCommand(ev, target)
    elseif command == "subagent" then
        if not target then
            return fail(ev, Lim.NoPane)
        end
        return subagentCommand(ev, target)
    elseif command == "attach" then
        local sessName = ev.args[1]
        if not sessName or sessName == "" then
            return fail(ev, "usage: attach SESSION", 2)
        end
        local _, err = afterglow.await(afterglow.mux_attach(sessName))
        if err then
            return fail(ev, err.message or "could not attach the session")
        end
        return nil
    elseif command == "hide-tab" then
        return hideTab(ev, target)
    elseif command == "allow" or command == "deny" then
        return answerOldest(ev, command)
    elseif command == "focus-need" then
        return focusNeed(ev)
    elseif command == "use-shaders" then
        if not target then
            return fail(ev, Lim.NoPane)
        end
        return afterglow.action(target, "use_package_shaders")
    end

    return fail(ev, "unknown command: " .. tostring(command), 2)
end

return script

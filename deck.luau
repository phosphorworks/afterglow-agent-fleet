-- SPDX-FileCopyrightText: 2026 Phosphor Works Team
-- SPDX-License-Identifier: GPL-3.0-or-later

-- Mission Control Fleet Deck overlay, unified panel provider polling, and
-- task queue auto-spawn dispatcher.
local st = require("state")
local gitMod = require("git")
local extMod = require("external")
local spawnMod = require("spawn")
local reqMod = require("requests")
local triageMod = require("triage")
local json = require("json")

local M = {}

local MaxLaunchPerDispatch = 3
local WatchDebounceSeconds = 2
local MaxSnapshotBytes = 58000
local MaxPendingWorkerOps = 32
local MaxWorkerOpRetries = 2
local MissingWorkerPaneTicks = 5
local MaxPaneId = 4294967295
-- The dispatcher binary comes from `config.dispatch_command`. Worker updates
-- pass this existing `NOCTI_*` env contract flag so `init.luau` owns the refresh.
local WorkerExecEnv = { NOCTI_FLEET_REFRESH = "0" }
-- The agents of one snapshot, and the files, checks and subagents of one agent.
local MaxAgents = 64
local MaxAgentRows = 8
-- An answer in the dashboard shows the dashboard again. This many answers of one run do.
local MaxReopens = 64
-- The seconds that a dashboard tab has to show after its launch. A second press in that time opens no second tab.
local TabOpenSeconds = 10
local RemoteSlots: { [string]: any } = {
    MaxArgBytes = 3800,
    MaxSystems = 8,
    DefaultPollSeconds = 20,
    MinPollSeconds = 5,
    MaxPollSeconds = 300,
    MaxBackoffSeconds = 600,
    InflightTimeoutSeconds = 20,
    AllowedKinds = {
        ["gpu-builder"] = true,
        server = true,
        desktop = true,
        laptop = true,
    },
}

export type PendingWorker = {
    task_id: string,
    title: string,
    bot: string,
    leased_bot: string?,
    account: string,
    umbrella: string,
    label: string,
    session: string?,
}

export type WorkerOp = {
    id: string,
    argv: { string },
    env: { [string]: string }?,
    retries: number,
}

-- A view of the Fleet Deck: the pane that shows it, or 0 while its tab opens,
-- and whether it is a tab, which stays open when it acts.
export type DeckView = {
    pane_id: number,
    tab: boolean,
    -- The window where this view was opened (for per-window pending tab guards).
    window_id: number?,
    -- The time that the view started.
    since: number,
}

export type DeckState = {
    auto_spawn: boolean,
    panel_data: any?,
    last_panel_run: number,
    last_dispatch_run: number,
    last_watch_trigger: number,
    last_watch_sync: number,
    watched_path: string,
    panel_cmd_key: string,
    dispatch_cmd_key: string,
    panel_serial: number,
    dispatch_serial: number,
    dispatch_manual: boolean,
    tab_scroll: { [number]: number? },
    tab_scroll_end: { [number]: number? },
    tab_first: { [number]: number },
    tab_last: { [number]: number },
    sidebar_width: { [number]: number },
    pending_workers: { [string]: PendingWorker },
    -- Live worker pane IDs tracked from spawn results, panel data, and pane vars.
    worker_panes: { [number]: boolean },
    -- Consecutive ticks a tracked worker pane was absent from `terminal.panes`.
    worker_pane_missing: { [number]: number },
    -- Deferred worker lease/state exec ops queued in strict FIFO order.
    pending_worker_ops: { WorkerOp },
    -- In-flight `worker-rec:*` ops keyed by request ID for bounded transient retries.
    inflight_worker_ops: { [string]: WorkerOp },
    -- The views of the Fleet Deck that show now, by the token that each one got.
    views: { [string]: DeckView },
    -- The pane of the dashboard tab of each window.
    dashboard_tab: { [number]: number },
    -- The number of tokens that this run of the script gave.
    token_serial: number,
    -- Live read-only SSH build-slot occupancy keyed by registered system name.
    remote_slots: { [string]: any },
    remote_slots_inflight: boolean,
    remote_slots_started: number,
    last_remote_slots_run: number,
    remote_slots_failures: number,
    remote_slots_backoff_until: number,
}

function M.new(): DeckState
    return {
        auto_spawn = true,
        panel_data = nil,
        last_panel_run = -999,
        last_dispatch_run = -999,
        last_watch_trigger = -999,
        last_watch_sync = -999,
        watched_path = "",
        panel_cmd_key = "",
        dispatch_cmd_key = "",
        panel_serial = 0,
        dispatch_serial = 0,
        dispatch_manual = false,
        tab_scroll = {},
        tab_scroll_end = {},
        tab_first = {},
        tab_last = {},
        sidebar_width = {},
        pending_workers = {},
        worker_panes = {},
        worker_pane_missing = {},
        pending_worker_ops = {},
        inflight_worker_ops = {},
        views = {},
        dashboard_tab = {},
        token_serial = 0,
        remote_slots = {},
        remote_slots_inflight = false,
        remote_slots_started = -999,
        last_remote_slots_run = -999,
        remote_slots_failures = 0,
        remote_slots_backoff_until = -999,
    }
end

function M.isDashboardPane(ds: DeckState, paneId: number?): boolean
    if not paneId then
        return false
    end
    for _, id in pairs(ds.dashboard_tab) do
        if id == paneId then
            return true
        end
    end
    for _, view in pairs(ds.views) do
        if view.tab and view.pane_id == paneId then
            return true
        end
    end
    return false
end

function M.dashboardIds(ds: DeckState): { [number]: boolean }
    local ids: { [number]: boolean } = {}
    for _, id in pairs(ds.dashboard_tab) do
        ids[id] = true
    end
    for _, view in pairs(ds.views) do
        if view.tab and view.pane_id > 0 then
            ids[view.pane_id] = true
        end
    end
    return ids
end

-- Reconciles dashboard tab ownership against live panes: clears dead panes and
-- migrates a dashboard tab when the user moves it to another window.
function M.syncDashboardTabs(ds: DeckState, terminal: any)
    local byId: { [number]: any } = {}
    for _, pane in ipairs((terminal and terminal.panes) or {}) do
        byId[pane.id] = pane
    end
    local nextTabs: { [number]: number } = {}
    for winId, paneId in pairs(ds.dashboard_tab) do
        local pane = byId[paneId]
        if pane then
            if pane.window == winId then
                nextTabs[winId] = paneId
            elseif pane.window and not nextTabs[pane.window] then
                nextTabs[pane.window] = paneId
            end
        end
    end
    for token, view in pairs(ds.views) do
        if view.pane_id > 0 then
            local pane = byId[view.pane_id]
            if not pane then
                ds.views[token] = nil
            else
                view.window_id = pane.window
                if view.tab and pane.window and not nextTabs[pane.window] then
                    nextTabs[pane.window] = view.pane_id
                end
            end
        end
    end
    ds.dashboard_tab = nextTabs
end

function M.pruneWindows(ds: DeckState, liveWin: { [number]: boolean }, livePane: { [number]: boolean }?)
    for wid in pairs(ds.tab_scroll) do
        if not liveWin[wid] then
            ds.tab_scroll[wid] = nil
        end
    end
    for wid in pairs(ds.tab_scroll_end) do
        if not liveWin[wid] then
            ds.tab_scroll_end[wid] = nil
        end
    end
    for wid in pairs(ds.tab_first) do
        if not liveWin[wid] then
            ds.tab_first[wid] = nil
        end
    end
    for wid in pairs(ds.tab_last) do
        if not liveWin[wid] then
            ds.tab_last[wid] = nil
        end
    end
    for wid in pairs(ds.sidebar_width) do
        if not liveWin[wid] then
            ds.sidebar_width[wid] = nil
        end
    end
    for wid, pid in pairs(ds.dashboard_tab) do
        if not liveWin[wid] or (livePane and not livePane[pid]) then
            ds.dashboard_tab[wid] = nil
        end
    end
    if livePane then
        for token, view in pairs(ds.views) do
            if view.pane_id > 0 and not livePane[view.pane_id] then
                ds.views[token] = nil
            end
        end
        -- Keep ds.worker_panes here because tab close flushes focus and
        -- tab-switch before DeferredDelete delivers on_pane_closed. Only clear
        -- missing ticks for panes confirmed live. tickWorkerPanes handles absent panes.
        for pid in pairs(ds.worker_pane_missing) do
            if livePane[pid] then
                ds.worker_pane_missing[pid] = nil
            end
        end
    end
end

local function argvKey(raw: any): string
    local argv = extMod.argv(raw)
    return argv and table.concat(argv, "\0") or ""
end

local function validToken(s: any, maxLen: number): string?
    if type(s) ~= "string" or s == "" or #s > maxLen then
        return nil
    end
    if not string.match(s, "^[%w_][%w_%-]*$") then
        return nil
    end
    return s
end

local function validBotId(s: any): string?
    if type(s) ~= "string" or s == "" or #s > 32 then
        return nil
    end
    if not string.match(s, "^[a-z0-9][a-z0-9%-]*$") then
        return nil
    end
    return s
end

local function positiveInt(v: any): number?
    local n = tonumber(v)
    if not n or n ~= n or n == math.huge or n == -math.huge then
        return nil
    end
    if n <= 0 or n > MaxPaneId or math.floor(n) ~= n then
        return nil
    end
    return n
end

-- Derives the generic dispatcher binary and optional `--db FILE` value from
-- `config.dispatch_command`. Keeps the package standalone while passing the
-- existing `NOCTI_*` worker contract environment variables.
local function dispatchWorkerTarget(config: { [string]: any }): (string?, string?)
    local argv = extMod.argv(config.dispatch_command)
    if not argv then
        return nil, nil
    end
    local dbPath: string? = nil
    local i = 2
    while i <= #argv do
        local arg = argv[i]
        if arg == "--" then
            break
        elseif arg == "--db" and i < #argv and argv[i + 1] ~= "" then
            dbPath = argv[i + 1]
            i += 2
        elseif string.sub(arg, 1, 5) == "--db=" and #arg > 5 then
            dbPath = string.sub(arg, 6)
            i += 1
        else
            i += 1
        end
    end
    return argv[1], dbPath
end

local function buildWorkerArgv(bin: string, dbPath: string?, tail: { string }): { string }?
    local cmd: { string } = { bin, "tasks", "worker" }
    for _, arg in ipairs(tail) do
        table.insert(cmd, arg)
    end
    if dbPath then
        table.insert(cmd, "--db")
        table.insert(cmd, dbPath)
    end
    if #cmd > extMod.MaxArgs then
        return nil
    end
    return cmd
end

local function makeWorkerExec(op: WorkerOp): any
    return afterglow.exec(op.id, op.argv, {
        timeout_ms = 3000,
        max_bytes = 4096,
        env = op.env,
    })
end

local function queuePendingWorkerOp(ds: DeckState, op: WorkerOp)
    for i, existing in ipairs(ds.pending_worker_ops) do
        if existing.id == op.id then
            ds.pending_worker_ops[i] = op
            return
        end
    end
    if #ds.pending_worker_ops >= MaxPendingWorkerOps then
        table.remove(ds.pending_worker_ops, 1)
    end
    table.insert(ds.pending_worker_ops, op)
end

function M.hasBusyWorkerOps(ds: DeckState): boolean
    return #ds.pending_worker_ops > 0 or next(ds.inflight_worker_ops) ~= nil
end

function M.flushWorkerOps(ds: DeckState, addWorker: ({ any }, any) -> boolean, out: { any }): number
    local flushed = 0
    while #ds.pending_worker_ops > 0 do
        local op = ds.pending_worker_ops[1]
        if ds.inflight_worker_ops[op.id] ~= nil then
            break
        end
        if not addWorker(out, makeWorkerExec(op)) then
            break
        end
        table.remove(ds.pending_worker_ops, 1)
        ds.inflight_worker_ops[op.id] = op
        flushed += 1
    end
    return flushed
end

local function enqueueWorkerOp(
    ds: DeckState,
    addWorker: ({ any }, any) -> boolean,
    out: { any },
    opId: string,
    argv: { string }?
): boolean
    if not argv then
        return false
    end
    local op: WorkerOp = { id = opId, argv = argv, env = WorkerExecEnv, retries = 0 }
    if #ds.pending_worker_ops > 0 then
        M.flushWorkerOps(ds, addWorker, out)
    end
    if #ds.pending_worker_ops > 0 or ds.inflight_worker_ops[opId] ~= nil then
        queuePendingWorkerOp(ds, op)
        return false
    end
    if addWorker(out, makeWorkerExec(op)) then
        ds.inflight_worker_ops[opId] = op
        return true
    end
    queuePendingWorkerOp(ds, op)
    return false
end

-- Settles an in-flight `worker-rec:*` result. Requeues transient failures for
-- the next tick up to `MaxWorkerOpRetries` and returns true only on success.
function M.handleWorkerOpResult(ds: DeckState, ev: any): boolean
    local id = (type(ev) == "table" and type(ev.request_id) == "string") and ev.request_id or ""
    local op = ds.inflight_worker_ops[id]
    ds.inflight_worker_ops[id] = nil
    if type(ev) == "table" and ev.ok then
        return true
    end
    if op then
        local code = (type(ev) == "table" and type(ev.error) == "table" and type(ev.error.code) == "string")
                and ev.error.code
            or ""
        local transient = code == "rate_limited" or code == "busy" or code == "timeout"
        if transient and op.retries < MaxWorkerOpRetries then
            local hasNewer = false
            for _, existing in ipairs(ds.pending_worker_ops) do
                if existing.id == op.id then
                    hasNewer = true
                    break
                end
            end
            if not hasNewer then
                queuePendingWorkerOp(ds, {
                    id = op.id,
                    argv = op.argv,
                    env = op.env,
                    retries = op.retries + 1,
                })
            end
        end
    end
    return false
end

-- Emits an idempotent lease release for a task stuck in `spawning`, forwarding
-- `--bot` when known and `--db` when configured on `dispatch_command`.
local function releaseSpawnLease(
    ds: DeckState,
    config: { [string]: any },
    addWorker: ({ any }, any) -> boolean,
    out: { any },
    taskId: string,
    leasedBot: string?,
    nextState: string,
    reason: string
): boolean
    local dispatchBin, dbPath = dispatchWorkerTarget(config)
    if not dispatchBin then
        return false
    end
    local state = nextState == "failed" and "failed" or "pending"
    local tail: { string } = { taskId, "--release" }
    if leasedBot then
        table.insert(tail, "--bot")
        table.insert(tail, leasedBot)
    end
    table.insert(tail, "--state")
    table.insert(tail, state)
    table.insert(tail, "--reason")
    table.insert(tail, st.cleanText(reason, 120))
    local argv = buildWorkerArgv(dispatchBin, dbPath, tail)
    if not argv then
        return false
    end
    enqueueWorkerOp(ds, addWorker, out, "worker-rec:" .. taskId, argv)
    return true
end

local FleetValuedOptions: { [string]: boolean } = {
    ["--db"] = true,
    ["--root"] = true,
    ["--id"] = true,
    ["--live-sessions"] = true,
}

-- Appends `--live-panes <csv>` when a `fleet dispatch-ready` command does not
-- already pass `--live-panes` and the script holds a live pane snapshot.
local function buildDispatchArgv(argv: { string }, terminal: any?): { string }
    local execArgv = table.clone(argv)
    if execArgv[2] ~= "fleet" then
        return execArgv
    end
    local subcmd: string? = nil
    local i = 3
    while i <= #execArgv do
        local arg = execArgv[i]
        if arg == "--" then
            return execArgv
        elseif arg == "--live-panes" or string.sub(arg, 1, 13) == "--live-panes=" then
            return execArgv
        elseif FleetValuedOptions[arg] then
            i += 2
        elseif string.sub(arg, 1, 1) == "-" then
            i += 1
        else
            if subcmd ~= nil then
                return execArgv
            end
            subcmd = arg
            i += 1
        end
    end
    if subcmd ~= "dispatch-ready" then
        return execArgv
    end
    if #execArgv + 2 > extMod.MaxArgs then
        return execArgv
    end
    if type(terminal) ~= "table" or type(terminal.panes) ~= "table" then
        return execArgv
    end
    local seen: { [number]: boolean } = {}
    local ids: { number } = {}
    for _, pane in ipairs(terminal.panes) do
        local pid = type(pane) == "table" and positiveInt(pane.id) or nil
        if pid and not seen[pid] then
            seen[pid] = true
            table.insert(ids, pid)
        end
    end
    if #ids == 0 then
        return execArgv
    end
    table.sort(ids)
    local parts: { string } = {}
    for _, pid in ipairs(ids) do
        table.insert(parts, tostring(pid))
    end
    local csv = table.concat(parts, ",")
    if #csv > extMod.MaxArgBytes then
        return execArgv
    end
    table.insert(execArgv, "--live-panes")
    table.insert(execArgv, csv)
    return execArgv
end

function M.trackWorkerPane(ds: DeckState, paneId: any)
    local validPaneId = positiveInt(paneId)
    if validPaneId then
        ds.worker_panes[validPaneId] = true
        ds.worker_pane_missing[validPaneId] = nil
    end
end

local function validDir(s: any): string?
    if type(s) ~= "string" or s == "" or #s > 4096 then
        return nil
    end
    if string.sub(s, 1, 1) ~= "/" or string.find(s, "%c") then
        return nil
    end
    return s
end

local function expandHome(path: string, home: string): string?
    if path == "" or #path > 4096 or string.find(path, "%c") then
        return nil
    end
    if path == "~" then
        return (home ~= "" and string.sub(home, 1, 1) == "/") and home or nil
    end
    if string.sub(path, 1, 2) == "~/" then
        if home == "" or string.sub(home, 1, 1) ~= "/" then
            return nil
        end
        return home .. string.sub(path, 2)
    end
    if string.sub(path, 1, 1) ~= "/" then
        return nil
    end
    return path
end

-- Cancels stale panel/dispatch jobs when their configured commands or auto_spawn change.
function M.syncConfig(
    ds: DeckState,
    config: { [string]: any },
    jobs: { [string]: number },
    add: ({ any }, any?) -> boolean,
    out: { any }
)
    local nextPanel = argvKey(config.panel_command)
    if nextPanel ~= ds.panel_cmd_key then
        if jobs.panel ~= nil then
            add(out, afterglow.cancel("panel-cmd:" .. tostring(ds.panel_serial)))
            jobs.panel = nil
        end
        if ds.remote_slots_inflight then
            add(out, afterglow.cancel("remote-slots-probe"))
        end
        ds.remote_slots_inflight = false
        ds.remote_slots_started = -999
        ds.last_remote_slots_run = -999
        ds.remote_slots_failures = 0
        ds.remote_slots_backoff_until = -999
        ds.panel_serial += 1
        ds.panel_cmd_key = nextPanel
        ds.last_panel_run = -999
        if nextPanel == "" then
            ds.panel_data = nil
            ds.remote_slots = {}
        end
    end
    if RemoteSlots.pollInterval(config) <= 0 then
        if ds.remote_slots_inflight then
            add(out, afterglow.cancel("remote-slots-probe"))
        end
        ds.remote_slots_inflight = false
        ds.remote_slots_started = -999
        ds.last_remote_slots_run = -999
        ds.remote_slots_failures = 0
        ds.remote_slots_backoff_until = -999
        ds.remote_slots = {}
    end
    local nextDispatch = argvKey(config.dispatch_command)
    local cancelAuto = not ds.auto_spawn and not ds.dispatch_manual and jobs.dispatch ~= nil
    if nextDispatch ~= ds.dispatch_cmd_key or cancelAuto then
        if jobs.dispatch ~= nil then
            add(out, afterglow.cancel("dispatch-cmd:" .. tostring(ds.dispatch_serial)))
            jobs.dispatch = nil
        end
        ds.dispatch_serial += 1
        ds.dispatch_manual = false
        ds.dispatch_cmd_key = nextDispatch
        ds.last_dispatch_run = -999
    end
end

function M.maybeRunPanel(
    ds: DeckState,
    config: { [string]: any },
    jobs: { [string]: number },
    tick: number,
    jobRunning: (string) -> boolean,
    addBackground: ({ any }, any) -> boolean,
    out: { any },
    force: boolean?
)
    local argv = extMod.argv(config.panel_command)
    if not argv then
        ds.panel_data = nil
        ds.remote_slots = {}
        ds.remote_slots_inflight = false
        ds.remote_slots_started = -999
        ds.last_remote_slots_run = -999
        ds.remote_slots_failures = 0
        ds.remote_slots_backoff_until = -999
        return
    end
    if jobRunning("panel") then
        if force then
            ds.last_panel_run = -999
        end
        return
    end
    if not force and (tick - ds.last_panel_run) < config.panel_refresh_seconds then
        return
    end
    local nextSerial = ds.panel_serial + 1
    local effect = afterglow.exec("panel-cmd:" .. tostring(nextSerial), argv, { timeout_ms = extMod.TimeoutMs, max_bytes = extMod.MaxBytes })
    if addBackground(out, effect) then
        ds.panel_serial = nextSerial
        ds.panel_cmd_key = argvKey(config.panel_command)
        jobs.panel = tick
        ds.last_panel_run = tick
    elseif force then
        ds.last_panel_run = -999
    end
end

function RemoteSlots.cleanTrim(raw: any, maxBytes: number): string
    if type(raw) ~= "string" then
        return ""
    end
    local cleaned = st.cleanText(raw, maxBytes)
    return string.match(cleaned, "^%s*(.-)%s*$") or ""
end

function RemoteSlots.pollInterval(config: { [string]: any }?): number
    local raw = type(config) == "table" and config.remote_slots_poll_seconds or nil
    if raw == nil then
        return RemoteSlots.DefaultPollSeconds
    end
    if type(raw) ~= "number" or raw ~= raw or raw == math.huge or raw == -math.huge then
        return RemoteSlots.DefaultPollSeconds
    end
    local n = math.floor(raw)
    if n <= 0 then
        return 0
    end
    return math.clamp(n, RemoteSlots.MinPollSeconds, RemoteSlots.MaxPollSeconds)
end

function RemoteSlots.isSafeHost(host: any): boolean
    if type(host) ~= "string" or #host == 0 or #host > 253 then
        return false
    end
    return string.match(host, "^[A-Za-z0-9][A-Za-z0-9%._:%-]*$") ~= nil
end

function RemoteSlots.extractTags(rawTags: any): ({ string }, boolean, boolean)
    local tags: { string } = {}
    local hasConsole = false
    local hasSsh = false
    local function push(raw: any)
        if #tags >= 16 or type(raw) ~= "string" then
            return
        end
        local t = string.lower(RemoteSlots.cleanTrim(raw, 32))
        if t == "" then
            return
        end
        if t == "console" then
            hasConsole = true
        elseif t == "ssh" then
            hasSsh = true
        end
        table.insert(tags, t)
    end
    if type(rawTags) == "table" then
        for _, item in ipairs(rawTags) do
            push(item)
        end
    elseif type(rawTags) == "string" then
        for part in string.gmatch(rawTags, "[^,]+") do
            push(part)
        end
    end
    return tags, hasConsole, hasSsh
end

function RemoteSlots.parseEligibleSystem(sys: any): ({ [string]: any }?, boolean)
    if type(sys) ~= "table" then
        return nil, false
    end
    local host = sys.host
    if not RemoteSlots.isSafeHost(host) then
        return nil, false
    end
    local status = string.lower(RemoteSlots.cleanTrim(sys.status, 32))
    if status == "offline" then
        return nil, false
    end
    local tags, hasConsole, hasSsh = RemoteSlots.extractTags(sys.tags)
    if hasConsole then
        return nil, false
    end
    local kind = string.lower(RemoteSlots.cleanTrim(sys.kind, 32))
    if not RemoteSlots.AllowedKinds[kind] and not hasSsh then
        return nil, false
    end
    local name = RemoteSlots.cleanTrim(sys.name, 128)
    if name == "" then
        name = host
    end
    local entry: { [string]: any } = {
        name = name,
        host = host,
        kind = kind,
        status = status,
    }
    local slotsNum = tonumber(sys.slots)
    if slotsNum and slotsNum == slotsNum and slotsNum >= 1 and slotsNum <= 64 and math.floor(slotsNum) == slotsNum then
        entry.slots = slotsNum
    end
    if #tags > 0 then
        entry.tags = tags
    end
    return entry, hasSsh
end

function RemoteSlots.eligibleNames(panel: any): { [string]: boolean }
    local names: { [string]: boolean } = {}
    if type(panel) ~= "table" or type(panel.systems) ~= "table" then
        return names
    end
    for _, sys in ipairs(panel.systems) do
        local entry = RemoteSlots.parseEligibleSystem(sys)
        if entry then
            names[entry.name] = true
        end
    end
    return names
end

function RemoteSlots.prune(ds: DeckState)
    local eligible = RemoteSlots.eligibleNames(ds.panel_data)
    for name in pairs(ds.remote_slots) do
        if not eligible[name] then
            ds.remote_slots[name] = nil
        end
    end
end

function RemoteSlots.buildPayload(panel: any): (string?, number)
    if type(panel) ~= "table" or type(panel.systems) ~= "table" then
        return nil, 0
    end
    local selected: { any } = {}
    local seen: { [string]: boolean } = {}
    local encoded: string? = nil
    for _, sys in ipairs(panel.systems) do
        if #selected >= RemoteSlots.MaxSystems then
            break
        end
        local entry, hasSsh = RemoteSlots.parseEligibleSystem(sys)
        if not entry or seen[entry.name] then
            continue
        end
        table.insert(selected, entry)
        local candidate = json.encode(selected)
        if #candidate > RemoteSlots.MaxArgBytes then
            if entry.tags then
                entry.tags = hasSsh and { "ssh" } or nil
                candidate = json.encode(selected)
            end
            if #candidate > RemoteSlots.MaxArgBytes then
                table.remove(selected)
                continue
            end
        end
        seen[entry.name] = true
        encoded = candidate
    end
    if not encoded or #selected == 0 then
        return nil, 0
    end
    return encoded, #selected
end

function M.maybeRunRemoteSlotsProbe(
    ds: DeckState,
    config: { [string]: any },
    probeScript: string?,
    addBackground: ({ any }, any) -> boolean,
    out: { any },
    now: number,
    hasRoom: ((string, number?) -> boolean)?,
    force: boolean?
): boolean
    if type(probeScript) ~= "string" or probeScript == "" then
        return false
    end
    local interval = RemoteSlots.pollInterval(config)
    if interval <= 0 then
        return false
    end
    if ds.remote_slots_inflight and (now - ds.remote_slots_started) > RemoteSlots.InflightTimeoutSeconds then
        ds.remote_slots_inflight = false
    end
    if ds.remote_slots_inflight then
        if force then
            ds.last_remote_slots_run = -999
        end
        return false
    end
    if not force and now < ds.remote_slots_backoff_until then
        return false
    end
    if not force and (now - ds.last_remote_slots_run) < interval then
        return false
    end
    if hasRoom and not hasRoom("exec") then
        if force then
            ds.last_remote_slots_run = -999
        end
        return false
    end
    local payload = RemoteSlots.buildPayload(ds.panel_data)
    if not payload or #payload > RemoteSlots.MaxArgBytes then
        return false
    end
    local effect = afterglow.exec(
        "remote-slots-probe",
        { "python3", "-I", probeScript, "--systems", payload },
        { timeout_ms = 8000, max_bytes = 65536 }
    )
    if addBackground(out, effect) then
        ds.remote_slots_inflight = true
        ds.remote_slots_started = now
        ds.last_remote_slots_run = now
        return true
    elseif force then
        ds.last_remote_slots_run = -999
    end
    return false
end

function M.handleRemoteSlotsOutput(ds: DeckState, ev: any, config: { [string]: any }?, now: number?): boolean
    ds.remote_slots_inflight = false
    if config ~= nil and (RemoteSlots.pollInterval(config) <= 0 or extMod.argv(config.panel_command) == nil) then
        ds.remote_slots = {}
        ds.remote_slots_failures = 0
        ds.remote_slots_backoff_until = -999
        return false
    end
    RemoteSlots.prune(ds)
    local ts = if type(now) == "number" then now else ds.remote_slots_started
    local function noteFailure(): boolean
        ds.remote_slots_failures += 1
        local base = math.max(RemoteSlots.MinPollSeconds, RemoteSlots.pollInterval(config))
        local delay = math.min(RemoteSlots.MaxBackoffSeconds, base * 2 ^ math.min(ds.remote_slots_failures, 6))
        ds.remote_slots_backoff_until = ts + delay
        return false
    end
    if type(ev) == "table" and type(ev.error) == "table" and ev.error.code == "cancelled" then
        return false
    end
    if type(ev) ~= "table" or not ev.ok or type(ev.data) ~= "table" or type(ev.data.stdout) ~= "string" then
        return noteFailure()
    end
    local decoded = json.decode(ev.data.stdout)
    if type(decoded) ~= "table" or type(decoded.systems) ~= "table" then
        return noteFailure()
    end
    ds.remote_slots_failures = 0
    ds.remote_slots_backoff_until = -999
    local eligible = RemoteSlots.eligibleNames(ds.panel_data)
    local nextSlots: { [string]: any } = {}
    for name, info in pairs(decoded.systems) do
        if type(name) == "string" and name ~= "" and type(info) == "table" and eligible[name] then
            nextSlots[name] = info
        end
    end
    ds.remote_slots = nextSlots
    return true
end

function M.syncWatch(
    ds: DeckState,
    config: { [string]: any },
    packageHome: string,
    add: ({ any }, any?) -> boolean,
    addBackground: ({ any }, any) -> boolean,
    out: { any },
    tick: number?,
    force: boolean?
)
    local raw = type(config.dispatch_watch) == "string" and config.dispatch_watch or ""
    local wantPath = raw ~= "" and expandHome(raw, packageHome) or ""
    if wantPath == nil then
        wantPath = ""
    end
    if wantPath == ds.watched_path then
        return
    end
    if ds.watched_path ~= "" then
        add(out, afterglow.cancel("dispatch-watch"))
        ds.watched_path = ""
    end
    if wantPath ~= "" then
        local now = tick or 0
        local interval = tonumber(config.dispatch_refresh_seconds) or 15
        if not force and (now - ds.last_watch_sync) < interval then
            return
        end
        ds.last_watch_sync = now
        if addBackground(out, afterglow.request("dispatch-watch", afterglow.watch_file("dispatch-watch", wantPath))) then
            ds.watched_path = wantPath
        end
    end
end

function M.maybeRunDispatch(
    ds: DeckState,
    config: { [string]: any },
    jobs: { [string]: number },
    tick: number,
    jobRunning: (string) -> boolean,
    addBackground: ({ any }, any) -> boolean,
    out: { any },
    force: boolean?,
    manual: boolean?,
    terminal: any?
)
    if not ds.auto_spawn and not manual then
        return
    end
    local argv = extMod.argv(config.dispatch_command)
    if not argv then
        return
    end
    if M.hasBusyWorkerOps(ds) then
        if force then
            ds.last_dispatch_run = -999
        end
        return
    end
    if jobRunning("dispatch") then
        if force then
            ds.last_dispatch_run = -999
        end
        return
    end
    if not force and (tick - ds.last_dispatch_run) < config.dispatch_refresh_seconds then
        return
    end
    local nextSerial = ds.dispatch_serial + 1
    local execArgv = buildDispatchArgv(argv, terminal)
    local effect = afterglow.exec("dispatch-cmd:" .. tostring(nextSerial), execArgv, { timeout_ms = extMod.TimeoutMs, max_bytes = extMod.MaxBytes })
    if addBackground(out, effect) then
        ds.dispatch_serial = nextSerial
        ds.dispatch_cmd_key = argvKey(config.dispatch_command)
        ds.dispatch_manual = manual == true
        jobs.dispatch = tick
        ds.last_dispatch_run = tick
    elseif force then
        ds.last_dispatch_run = -999
    end
end

function M.onWatchChanged(
    ds: DeckState,
    config: { [string]: any },
    jobs: { [string]: number },
    tick: number,
    jobRunning: (string) -> boolean,
    addBackground: ({ any }, any) -> boolean,
    out: { any },
    terminal: any?
): boolean
    if tick - ds.last_watch_trigger < WatchDebounceSeconds then
        return false
    end
    ds.last_watch_trigger = tick
    M.maybeRunPanel(ds, config, jobs, tick, jobRunning, addBackground, out, true)
    if ds.auto_spawn then
        M.maybeRunDispatch(ds, config, jobs, tick, jobRunning, addBackground, out, true, false, terminal)
    end
    return true
end

-- Wraps argv with `env K=V ...` for detached mux_new (matching spawn.luau:416-436).
local function wrapCommandEnv(argv: { string }, env: { [string]: string }): { string }?
    if #argv == 0 or string.find(argv[1], "=", 1, true) then
        return nil
    end
    local names: { string } = {}
    for name in pairs(env) do
        table.insert(names, name)
    end
    table.sort(names)
    local cmd: { string } = { "env" }
    for _, name in ipairs(names) do
        table.insert(cmd, name .. "=" .. env[name])
    end
    for _, arg in ipairs(argv) do
        table.insert(cmd, arg)
    end
    if #cmd > extMod.MaxArgs then
        return nil
    end
    return cmd
end

-- Spawns a fresh worker tab (or detached mux session) for one leased task item
-- returned by `dispatch_command` using non-blocking afterglow.request.
-- Releases the SQLite `spawning` lease on every early-return failure path.
local function spawnTaskWorker(
    ds: DeckState,
    config: { [string]: any },
    muxSessions: { st.MuxSession },
    add: ({ any }, any?) -> boolean,
    addWorker: ({ any }, any) -> boolean,
    out: { any },
    terminal: any,
    item: any
): boolean
    if type(item) ~= "table" then
        return false
    end
    local taskId = validToken(item.task or item.task_id, 48)
    if not taskId or ds.pending_workers[taskId] ~= nil then
        return false
    end
    local leasedBot = validBotId(item.bot)
    local dir = validDir(item.directory)
    if not dir then
        releaseSpawnLease(ds, config, addWorker, out, taskId, leasedBot, "failed", "invalid worker directory")
        return false
    end
    local detached = config.auto_spawn_open == "detached"
    local anchor = nil
    if not detached then
        if terminal and terminal.active_pane and terminal.active_pane ~= 0 then
            anchor = afterglow.panes(terminal, "pane", terminal.active_pane)[1]
        end
        if not anchor and terminal and terminal.panes then
            anchor = terminal.panes[1]
        end
        if not anchor then
            releaseSpawnLease(ds, config, addWorker, out, taskId, leasedBot, "pending", "no anchor pane for worker tab")
            return false
        end
    end

    local harnesses = spawnMod.resolveHarnesses(config)
    local chosen: spawnMod.Harness? = nil
    local wantIds = {}
    for _, raw in ipairs({ item.bot, item.account, item.agent, config.default_agent, "claude" }) do
        if type(raw) == "string" and raw ~= "" then
            table.insert(wantIds, raw)
        end
    end
    for _, wantId in ipairs(wantIds) do
        for _, h in ipairs(harnesses) do
            if h.id == wantId and not h.problem then
                chosen = h
                break
            end
        end
        if chosen then
            break
        end
    end
    if not chosen then
        chosen = harnesses[1]
    end
    if not chosen or chosen.problem then
        local reason = (chosen and chosen.problem) or "no runnable agent preset"
        releaseSpawnLease(ds, config, addWorker, out, taskId, leasedBot, "failed", reason)
        return false
    end

    local argv = table.clone(chosen.argv)
    local reqText = (type(item.request) == "string" and item.request ~= "" and item.request)
        or (type(item.prompt) == "string" and item.prompt ~= "" and item.prompt)
        or (type(item.title) == "string" and item.title ~= "" and item.title)
        or ""
    local promptText = reqText ~= "" and ("Work on task " .. taskId .. ": " .. reqText) or ""
    if promptText ~= "" and #argv > 0 and chosen.prompt_flag ~= nil then
        if chosen.prompt_flag ~= "" then
            table.insert(argv, chosen.prompt_flag)
        end
        table.insert(argv, promptText)
    end

    local env: { [string]: string } = {}
    if type(chosen.env) == "table" then
        for k, v in pairs(chosen.env) do
            env[k] = v
        end
    end
    if type(item.config_dir) == "string" and item.config_dir ~= "" and not string.find(item.config_dir, "%c") then
        env.CLAUDE_CONFIG_DIR = item.config_dir
    end
    env.RUN_SLOT_HOLDER = "worker-" .. taskId
    env.NOCTI_TASK_ID = taskId
    env.NOCTI_ROLE = "worker"
    if type(item.umbrella) == "string" and item.umbrella ~= "" and not string.find(item.umbrella, "%c") then
        env.NOCTI_UMBRELLA = item.umbrella
    end

    local botName = type(item.bot) == "string" and item.bot ~= "" and item.bot or chosen.id
    local label = botName .. " · " .. taskId
    local metaEntry: PendingWorker = {
        task_id = taskId,
        title = reqText ~= "" and reqText or ("Task " .. taskId),
        bot = botName,
        leased_bot = leasedBot,
        account = (type(item.account) == "string" and item.account ~= "") and item.account or botName,
        umbrella = type(item.umbrella) == "string" and item.umbrella or "",
        label = label,
        session = nil,
    }

    if detached then
        local command = wrapCommandEnv(argv, env)
        if not command then
            releaseSpawnLease(ds, config, addWorker, out, taskId, leasedBot, "failed", "preset cannot launch in a detached session")
            return false
        end
        local sessName = spawnMod.freeSessionName("worker-" .. taskId, muxSessions)
        metaEntry.session = sessName
        local effect = afterglow.mux_new({
            name = sessName,
            cwd = dir,
            command = command,
            agent = config.agent_sessions == true,
            detach = true,
        })
        if add(out, afterglow.request("worker-spawn:" .. taskId, effect)) then
            ds.pending_workers[taskId] = metaEntry
            return true
        end
        releaseSpawnLease(ds, config, addWorker, out, taskId, leasedBot, "pending", "worker spawn effect queue full")
        return false
    end

    if add(out, afterglow.request("worker-spawn:" .. taskId, afterglow.new_tab(anchor, dir, #argv > 0 and argv or nil, { env = env }))) then
        ds.pending_workers[taskId] = metaEntry
        return true
    end
    releaseSpawnLease(ds, config, addWorker, out, taskId, leasedBot, "pending", "worker spawn effect queue full")
    return false
end

function M.handlePanelOutput(ds: DeckState, stdout: string?, terminal: any?)
    if type(stdout) ~= "string" then
        return
    end
    local decoded = json.decode(stdout)
    if type(decoded) == "table" then
        ds.panel_data = decoded
        RemoteSlots.prune(ds)
        if type(decoded.settings) == "table" and type(decoded.settings["auto-spawn"]) == "string" then
            ds.auto_spawn = decoded.settings["auto-spawn"] ~= "off"
        end
        local livePane: { [number]: boolean }? = nil
        if type(terminal) == "table" and type(terminal.panes) == "table" then
            livePane = {}
            for _, pane in ipairs(terminal.panes) do
                local pid = type(pane) == "table" and positiveInt(pane.id) or nil
                if pid then
                    livePane[pid] = true
                end
            end
        end
        if type(decoded.tasks) == "table" then
            for _, task in ipairs(decoded.tasks) do
                if type(task) == "table" then
                    local wp = positiveInt(task.worker_pane)
                    local spawnState = type(task.spawn_state) == "string" and task.spawn_state or ""
                    local taskState = type(task.state) == "string" and task.state or ""
                    if wp and (livePane == nil or livePane[wp] == true)
                        and spawnState ~= "exited" and spawnState ~= "failed"
                        and taskState ~= "done" and taskState ~= "failed" and taskState ~= "cancelled" then
                        ds.worker_panes[wp] = true
                        ds.worker_pane_missing[wp] = nil
                    end
                end
            end
        end
    end
end

-- Releases every leased task in a `dispatch-ready` response when auto-spawn
-- turned off while the command was in flight.
function M.releaseDispatchOutput(
    ds: DeckState,
    stdout: string?,
    config: { [string]: any },
    addWorker: ({ any }, any) -> boolean,
    out: { any },
    reason: string
): number
    if type(stdout) ~= "string" or stdout == "" then
        return 0
    end
    local parsed = json.decode(stdout)
    if type(parsed) ~= "table" or type(parsed.spawn) ~= "table" then
        return 0
    end
    local released = 0
    for _, item in ipairs(parsed.spawn) do
        if type(item) == "table" then
            local taskId = validToken(item.task or item.task_id, 48)
            if taskId and ds.pending_workers[taskId] == nil then
                if releaseSpawnLease(ds, config, addWorker, out, taskId, validBotId(item.bot), "pending", reason) then
                    released += 1
                end
            end
        end
    end
    return released
end

function M.handleDispatchOutput(
    ds: DeckState,
    config: { [string]: any },
    muxSessions: { st.MuxSession },
    add: ({ any }, any?) -> boolean,
    addWorker: ({ any }, any) -> boolean,
    out: { any },
    terminal: any,
    stdout: string?
): boolean
    if type(stdout) ~= "string" or stdout == "" then
        return false
    end
    local parsed = json.decode(stdout)
    if type(parsed) ~= "table" or type(parsed.spawn) ~= "table" then
        return false
    end
    local spawned = 0
    for _, item in ipairs(parsed.spawn) do
        if spawned >= MaxLaunchPerDispatch then
            if type(item) == "table" then
                local taskId = validToken(item.task or item.task_id, 48)
                if taskId and ds.pending_workers[taskId] == nil then
                    releaseSpawnLease(
                        ds,
                        config,
                        addWorker,
                        out,
                        taskId,
                        validBotId(item.bot),
                        "pending",
                        "exceeded per-dispatch launch cap"
                    )
                end
            end
            continue
        end
        if spawnTaskWorker(ds, config, muxSessions, add, addWorker, out, terminal, item) then
            spawned += 1
        end
    end
    return spawned > 0
end

function M.handleWorkerSpawnResult(
    ds: DeckState,
    config: { [string]: any },
    panesMeta: { [number]: st.PaneMeta },
    tick: number,
    add: ({ any }, any?) -> boolean,
    addWorker: ({ any }, any) -> boolean,
    out: { any },
    ev: any,
    taskId: string
): boolean
    local entry = ds.pending_workers[taskId]
    ds.pending_workers[taskId] = nil
    if not entry then
        return false
    end
    local dispatchBin, dbPath = dispatchWorkerTarget(config)
    local data = type(ev.data) == "table" and ev.data or nil
    if ev.ok then
        if entry.session then
            local sessionName = (data and type(data.name) == "string" and data.name ~= "" and data.name) or entry.session
            if dispatchBin then
                enqueueWorkerOp(
                    ds,
                    addWorker,
                    out,
                    "worker-rec:" .. taskId,
                    buildWorkerArgv(dispatchBin, dbPath, {
                        taskId,
                        "--session",
                        sessionName,
                        "--state",
                        "running",
                    })
                )
            end
            if ev.terminal and ev.terminal.active_pane and ev.terminal.active_pane ~= 0 then
                add(out, afterglow.notify("Agent Fleet", "Spawned " .. entry.label .. " in detached session " .. sessionName, ev.terminal.active_pane))
            end
            return true
        end
        local newPaneId = data
                and (
                    positiveInt(data.pane_id)
                    or (type(data.pane) == "table" and positiveInt(data.pane.id))
                    or positiveInt(data.pane)
                    or positiveInt(data.id)
                )
            or nil
        if newPaneId then
            local meta = st.ensure(panesMeta, newPaneId, tick)
            meta.agent = st.cleanText(entry.label, 64)
            meta.vars.agent_x_task = entry.task_id
            if entry.account ~= "" then
                meta.vars.agent_x_account = entry.account
            end
            if entry.umbrella ~= "" then
                meta.vars.agent_x_umbrella = entry.umbrella
            end
            ds.worker_panes[newPaneId] = true
            ds.worker_pane_missing[newPaneId] = nil
            st.setState(panesMeta, newPaneId, "working", st.cleanText(entry.title, 120), tick, false, "agent")
            add(out, afterglow.set_title(newPaneId, entry.label))
            if dispatchBin then
                enqueueWorkerOp(
                    ds,
                    addWorker,
                    out,
                    "worker-rec:" .. taskId,
                    buildWorkerArgv(dispatchBin, dbPath, {
                        taskId,
                        "--pane",
                        tostring(newPaneId),
                        "--state",
                        "running",
                    })
                )
            end
            add(out, afterglow.notify("Agent Fleet", "Spawned worker tab for " .. entry.label, newPaneId))
            return true
        end
        releaseSpawnLease(ds, config, addWorker, out, taskId, entry.leased_bot, "failed", "worker pane id missing")
        return false
    end
    local code = (type(ev.error) == "table" and type(ev.error.code) == "string") and ev.error.code or ""
    local transient = code == "rate_limited"
        or code == "busy"
        or code == "cancelled"
        or code == "canceled"
        or code == "no_pane"
        or code == "out_of_scope"
    local nextState = transient and "pending" or "failed"
    local defaultReason = entry.session and "worker session launch failed" or "worker tab launch failed"
    local reason = (type(ev.error) == "table" and type(ev.error.message) == "string" and ev.error.message ~= "" and ev.error.message)
        or defaultReason
    releaseSpawnLease(ds, config, addWorker, out, taskId, entry.leased_bot, nextState, reason)
    return false
end

-- Trims panel_data to compact fields needed by Fleet Deck (drops large tabs/requests bloat).
local function compactPanel(panel: any): any
    if type(panel) ~= "table" then
        return {}
    end
    local prWaits = {}
    if type(panel.tabs) == "table" and type(panel.tabs.pr_waits) == "table" then
        if panel.tabs.pr_waits.count ~= "?" and type(panel.tabs.pr_waits.rows) == "table" then
            prWaits = panel.tabs.pr_waits.rows
        end
    elseif type(panel.waits) == "table" then
        prWaits = panel.waits
    end
    return {
        slots = panel.slots,
        waiting = panel.waiting,
        waiters = panel.waiters,
        systems = panel.systems,
        remote_slots = panel.remote_slots,
        settings = panel.settings,
        counts = panel.counts,
        usage_stop = panel.usage_stop,
        bots = panel.bots,
        tasks = panel.tasks,
        waits = prWaits,
        bot_session_age = panel.bot_session_age,
    }
end

-- The time that a request still waits for the user, as "M:SS", or "" when it has no time left.
local function timeLeft(req: reqMod.Request, now: number): string
    local left = math.floor(req.deadline - now)
    if left <= 0 then
        return ""
    end
    return string.format("%d:%02d", left // 60, left % 60)
end

-- One agent of the snapshot: what the fleet knows of the pane, its Git and pull
-- request state, and its first request that waits for the user.
local function agentEntry(ctx: any, pane: any, meta: st.PaneMeta?, terminal: any, req: reqMod.Request?): any
    local now: number = ctx.tick()
    local entry: { [string]: any } = {
        pane_id = pane.id,
        name = st.paneLabel(pane, meta, terminal),
        state = st.paneState(pane, meta),
        step = meta and meta.step or "",
        text = st.effectiveDetail(meta),
        progress = meta and meta.progress or "",
        context = meta and meta.context or -1,
        pr = meta and meta.pr or "",
        port = meta and (meta.port ~= "" and meta.port or meta.detected_port) or "",
        age = meta and st.formatAge(now - meta.since) or "",
        unread = meta ~= nil and meta.unread == true,
        host = type(pane.context) == "string" and pane.context or "",
    }
    local subs = {}
    for _, sub in ipairs(st.visibleSubagents(meta)) do
        if #subs >= MaxAgentRows then
            break
        end
        table.insert(subs, { name = sub.name, state = sub.state, text = sub.text })
    end
    entry.subagents = subs

    local g = gitMod.lookupByCwd(ctx.gitCache, pane.cwd)
    if g and g.is_repo then
        local files = {}
        for _, f in ipairs(g.files or {}) do
            if #files >= MaxAgentRows then
                break
            end
            table.insert(files, { status = f.status, path = f.path, ins = f.ins, dels = f.dels })
        end
        entry.git = {
            repo = g.repo_name,
            branch = g.label,
            ins = g.ins,
            dels = g.dels,
            file_count = #(g.files or {}),
            files = files,
        }
    end
    local pr = ctx.lookupPr(g)
    if pr and pr.status == "ok" and pr.number then
        local checks = {}
        for _, check in ipairs(pr.checks or {}) do
            if #checks >= MaxAgentRows then
                break
            end
            table.insert(checks, { bucket = check.bucket, name = check.name })
        end
        entry.pr_info = {
            number = pr.number,
            state = pr.state,
            draft = pr.draft,
            review = pr.review,
            pass = pr.pass,
            fail = pr.fail,
            pending = pr.pending,
            checks = checks,
        }
    end
    if req then
        local questions = {}
        for _, q in ipairs(req.questions or {}) do
            local options = {}
            for _, opt in ipairs(q.options or {}) do
                table.insert(options, opt.label)
            end
            table.insert(questions, { question = q.question, options = options })
        end
        entry.request = {
            handle = req.handle,
            kind = req.kind,
            tool = req.tool or "",
            text = req.text or "",
            left = timeLeft(req, now),
            questions = questions,
        }
    end
    return entry
end

-- The agents of the snapshot: each pane that has an agent name, a state other
-- than idle, a subagent or a request. The Fleet tab sorts them.
local function agentsSnapshot(ctx: any, terminal: any, openReqs: { reqMod.Request }): { any }
    local firstReq: { [number]: reqMod.Request } = {}
    for _, req in ipairs(openReqs) do
        firstReq[req.pane_id] = firstReq[req.pane_id] or req
    end
    local ds: DeckState = ctx.ds
    local agents = {}
    for _, p in ipairs(terminal.panes or {}) do
        if #agents >= MaxAgents then
            break
        end
        if M.isDashboardPane(ds, p.id) then
            continue
        end
        local meta: st.PaneMeta? = ctx.panesMeta[p.id]
        if meta and meta.liveness == "gone" then
            continue
        end
        local shows = firstReq[p.id] ~= nil
            or st.paneState(p, meta) ~= "idle"
            or (meta ~= nil and (meta.agent ~= "" or #meta.subagent_order > 0))
        if shows then
            table.insert(agents, agentEntry(ctx, p, meta, terminal, firstReq[p.id]))
        end
    end
    return agents
end

-- What the Fleet Deck shows, for the pane that it opens on: the agents, what
-- waits for the user, the Git state of the pane, the panel, the mux sessions
-- and the colors of the window.
local function buildSnapshot(ctx: any, pane: any, terminal: any): { [string]: any }
    local ds: DeckState = ctx.ds
    local config = ctx.config
    local openReqs = reqMod.open(ctx.requests)
    local needsSnap = {}
    for _, req in ipairs(openReqs) do
        local p = afterglow.panes(terminal, "pane", req.pane_id)[1]
        table.insert(needsSnap, {
            kind = req.kind,
            handle = req.handle,
            pane_id = req.pane_id,
            pane_label = p and st.paneLabel(p, ctx.panesMeta[req.pane_id], terminal) or ("pane #" .. tostring(req.pane_id)),
            tool = req.tool or "",
            title = reqMod.summary(req),
            text = req.text or req.detail or "",
            detail = req.text or req.detail or "",
        })
    end
    local snapNeedRows, snapNeedGen = ctx.needState()
    for ri, row in ipairs(snapNeedRows) do
        local p = ctx.paneOfRow(row, terminal)
        table.insert(needsSnap, {
            kind = "external",
            generation = snapNeedGen,
            row_index = ri,
            has_action = type(row.actions) == "table" and #row.actions > 0,
            pane_id = p and p.id or nil,
            pane_var = row.pane_var,
            pane_label = p and st.paneLabel(p, ctx.panesMeta[p.id], terminal) or "",
            title = row.title,
            detail = table.concat(row.lines or {}, " · "),
        })
    end

    local g = pane and gitMod.lookupByCwd(ctx.gitCache, pane.cwd) or nil
    local pr = ctx.lookupPr(g)
    local gitSnap = nil
    if g and g.is_repo then
        local files = {}
        for _, f in ipairs(g.files or {}) do
            table.insert(files, { status = f.status, path = f.path })
        end
        gitSnap = {
            is_repo = true,
            label = g.label,
            stat = g.stat,
            repo_name = g.repo_name,
            files = files,
        }
    end
    local prSnap = nil
    if pr and pr.number and pr.number > 0 then
        prSnap = { number = pr.number, state = pr.state, url = pr.url }
    end
    local muxSnap = {}
    for _, s in ipairs(ctx.muxSessions) do
        table.insert(muxSnap, {
            name = s.name,
            attached = s.attached,
            panes = s.panes,
            working = s.working,
            blocked = s.blocked,
            done = s.done,
            error = s.error,
            attention_text = s.attention_text,
        })
    end

    return {
        agents = agentsSnapshot(ctx, terminal, openReqs),
        panel = compactPanel(ds.panel_data),
        remote_slots = ds.remote_slots,
        needs = needsSnap,
        git = gitSnap or {},
        pr = prSnap or {},
        mux_sessions = muxSnap,
        auto_spawn = ds.auto_spawn,
        auto_spawn_open = config.auto_spawn_open,
        theme = ctx.theme(pane, terminal),
    }
end

-- A token for a new view of the Fleet Deck. The view sends it with each
-- command, so a program in another pane, which can name any pane, gets no
-- snapshot and answers no request. The token is in the environment of the view only.
local function newToken(ds: DeckState, ctx: any): string
    ds.token_serial += 1
    local parts = { string.format("%x", ds.token_serial), string.format("%x", math.floor(ctx.tick() * 1000) % 0x7fffffff) }
    for _ = 1, 4 do
        table.insert(parts, string.format("%08x", math.random(0, 0x7fffffff)))
    end
    return table.concat(parts, "-")
end

-- The view that has @p token and its pane, or nil when no such view shows.
local function viewOf(ds: DeckState, token: any, terminal: any): (DeckView?, any?)
    local view = type(token) == "string" and ds.views[token] or nil
    if not view or view.pane_id == 0 then
        return nil, nil
    end
    local pane = afterglow.panes(terminal, "pane", view.pane_id)[1]
    if not pane then
        return nil, nil
    end
    return view, pane
end

-- The token of the standard input of a command of a view: JSON with `token`.
-- Returns the decoded input too.
local function tokenInput(stdin: any): (string?, any?)
    if type(stdin) ~= "string" or #stdin > 65536 then
        return nil, nil
    end
    local ok, input = pcall(json.decode, stdin)
    if not ok or type(input) ~= "table" or type(input.token) ~= "string" then
        return nil, nil
    end
    return input.token, input
end

-- The snapshot as JSON, for the `snapshot` command: a view of the Fleet Deck
-- reads it while it shows. Only a view gets it, because it holds the calls
-- that wait for the user. @p stdin has the token of the view.
function M.snapshotJson(ctx: any, stdin: any, terminal: any): string?
    local ds: DeckState = ctx.ds
    local _, pane = viewOf(ds, (tokenInput(stdin)), terminal)
    if not pane then
        return nil
    end
    return json.encode(buildSnapshot(ctx, pane, terminal))
end

-- Forgets the views of a pane that closed, and notifies the dispatcher when
-- a tracked worker pane closes. Non-worker panes emit no subprocess.
function M.paneClosed(
    ds: DeckState,
    paneId: number,
    config: { [string]: any }?,
    addWorker: (({ any }, any) -> boolean)?,
    out: { any }?
): boolean
    for token, view in pairs(ds.views) do
        if view.pane_id == paneId then
            ds.views[token] = nil
        end
    end
    for winId, id in pairs(ds.dashboard_tab) do
        if id == paneId then
            ds.dashboard_tab[winId] = nil
        end
    end
    local validPaneId = positiveInt(paneId)
    local wasWorker = validPaneId ~= nil and ds.worker_panes[validPaneId] == true
    if validPaneId then
        ds.worker_panes[validPaneId] = nil
        ds.worker_pane_missing[validPaneId] = nil
    end
    if not wasWorker or not config or not addWorker or not out then
        return false
    end
    local dispatchBin, dbPath = dispatchWorkerTarget(config)
    if not dispatchBin then
        return false
    end
    local argv = buildWorkerArgv(dispatchBin, dbPath, {
        "--pane",
        tostring(validPaneId),
        "--state",
        "exited",
        "--reason",
        "worker pane closed",
    })
    if not argv then
        return false
    end
    enqueueWorkerOp(ds, addWorker, out, "worker-rec:pane:" .. tostring(validPaneId), argv)
    return true
end

-- Checks tracked worker panes on each tick. A pane missing for
-- `MissingWorkerPaneTicks` consecutive ticks triggers `M.paneClosed` once,
-- covering dropped close callbacks without racing `closeTab`'s DeferredDelete.
function M.tickWorkerPanes(
    ds: DeckState,
    terminal: any,
    config: { [string]: any }?,
    addWorker: (({ any }, any) -> boolean)?,
    out: { any }?
): number
    if type(terminal) ~= "table" or type(terminal.panes) ~= "table" then
        return 0
    end
    local livePane: { [number]: boolean } = {}
    for _, pane in ipairs(terminal.panes) do
        local pid = type(pane) == "table" and positiveInt(pane.id) or nil
        if pid then
            livePane[pid] = true
        end
    end
    local tracked: { number } = {}
    for pid in pairs(ds.worker_panes) do
        table.insert(tracked, pid)
    end
    table.sort(tracked)
    local exited = 0
    for _, pid in ipairs(tracked) do
        if livePane[pid] then
            ds.worker_pane_missing[pid] = nil
        else
            local misses = (ds.worker_pane_missing[pid] or 0) + 1
            if misses >= MissingWorkerPaneTicks then
                ds.worker_pane_missing[pid] = nil
                if M.paneClosed(ds, pid, config, addWorker, out) then
                    exited += 1
                end
            else
                ds.worker_pane_missing[pid] = misses
            end
        end
    end
    for pid in pairs(ds.worker_pane_missing) do
        if not ds.worker_panes[pid] then
            ds.worker_pane_missing[pid] = nil
        end
    end
    return exited
end

-- The pane of the dashboard tab of the window @p winId, or nil.
function M.dashboardPane(ds: DeckState, terminal: any, winId: number?): any?
    local id = winId and ds.dashboard_tab[winId] or nil
    if not id then
        return nil
    end
    local pane = afterglow.panes(terminal, "pane", id)[1]
    if not pane or pane.window ~= winId then
        return nil
    end
    return pane
end

-- The command of a view of the Fleet Deck, with the commands that it reads
-- its live data with and that it acts with.
local function viewArgv(ctx: any, initialTab: string?, tab: boolean): { string }
    local config = ctx.config
    local argv = { "python3", "-I", ctx.script_path, "--tab", initialTab or "tasks", "--view", config.dashboard_view }
    local panelArgv = extMod.argv(config.panel_command)
    if panelArgv then
        table.insert(argv, "--panel-cmd")
        table.insert(argv, json.encode(panelArgv))
    end
    -- A view has the socket and the pane ID of its pane, so `aglow run` in it reaches this script.
    table.insert(argv, "--snapshot-cmd")
    table.insert(argv, json.encode({ "aglow", "run", "agent-fleet", "snapshot" }))
    table.insert(argv, "--refresh")
    table.insert(argv, tostring(config.dashboard_refresh_seconds))
    if tab then
        table.insert(argv, "--act-cmd")
        table.insert(argv, json.encode({ "aglow", "run", "agent-fleet", "act" }))
    end
    return argv
end

-- The view of the dashboard that an answer left, to show it again: only the
-- fields that fleet_deck.py reads, each a short text.
local function cleanResume(raw: any): { [string]: any }?
    if type(raw) ~= "table" then
        return nil
    end
    local resume: { [string]: any } = {}
    for _, key in ipairs({ "tab", "view", "chip", "filter" }) do
        if type(raw[key]) == "string" and #raw[key] <= 64 then
            resume[key] = raw[key]
        end
    end
    local key = raw.key
    if type(key) == "table" and type(key[1]) == "string" and type(key[2]) == "string" and #key[1] <= 16 and #key[2] <= 128 then
        resume.key = { key[1], key[2] }
    end
    return resume
end

-- Executes the host action @p act of a view of the Fleet Deck on @p livePane.
-- @p live is true for a tab, which shows while the action runs. Returns the
-- view to show again when the action was an answer in the dashboard of an
-- overlay, and the terminal after the action.
local function perform(ctx: any, out: { any }, livePane: any, fresh: any, act: any, live: boolean): (any?, any)
    local ds: DeckState = ctx.ds
    local config = ctx.config
    -- The Fleet tab names the pane of its agent. The other tabs act on the pane of the overlay.
    local actPane = livePane
    if act.action ~= "focus_pane" and tonumber(act.pane_id) then
        actPane = afterglow.panes(fresh, "pane", tonumber(act.pane_id))[1] or livePane
    end

    -- A tab acts while it shows: the overlay of a diff or of a pull request opens on the
    -- pane of the agent, so that pane shows first.
    local function showActPane()
        if live and actPane and livePane and actPane.id ~= livePane.id then
            afterglow.await(afterglow.focus(actPane))
        end
    end

    local providerBin = (type(config.panel_command) == "table" and type(config.panel_command[1]) == "string" and config.panel_command[1])
        or (type(config.dispatch_command) == "table" and type(config.dispatch_command[1]) == "string" and config.dispatch_command[1])
        or nil

    if act.action == "focus_pane" and tonumber(act.pane_id) then
        local target = afterglow.panes(fresh, "pane", tonumber(act.pane_id))[1]
        if target then
            ctx.add(out, afterglow.focus(target))
        end
    elseif act.action == "focus_var" and type(act.name) == "string" and type(act.value) == "string" then
        local target = ctx.paneOfLink({ name = act.name, value = act.value }, fresh)
        if target then
            ctx.add(out, afterglow.focus(target))
        end
    elseif act.action == "open_diff" and actPane then
        showActPane()
        local fileArg = type(act.file) == "string" and act.file ~= "" and act.file or nil
        ctx.runDiff(out, actPane, fresh, nil, fileArg)
    elseif act.action == "open_pr" and actPane and actPane.cwd then
        showActPane()
        local gNow = gitMod.lookupByCwd(ctx.gitCache, actPane.cwd)
        local cwd = (gNow and gNow.wt_root ~= "" and gNow.wt_root) or actPane.cwd
        ctx.runOpenOrCreatePr(out, actPane, cwd, ctx.lookupPr(gNow))
    elseif act.action == "attach_mux" and type(act.session) == "string" and act.session ~= "" then
        ctx.add(out, afterglow.mux_attach(act.session))
    elseif act.action == "toggle_auto_spawn" then
        ds.auto_spawn = not ds.auto_spawn
        if providerBin then
            ctx.addBackground(out, afterglow.exec("deck-act", {
                providerBin,
                "tasks",
                "set",
                "auto-spawn",
                ds.auto_spawn and "on" or "off",
            }, { timeout_ms = extMod.TimeoutMs, max_bytes = extMod.MaxBytes }))
        end
        ctx.add(out, afterglow.notify("Agent Fleet", "Auto-spawn is now " .. (ds.auto_spawn and "ON" or "OFF"), livePane))
    elseif act.action == "dispatch" or act.action == "spawn_task" then
        if not extMod.argv(config.dispatch_command) then
            ctx.add(out, afterglow.notify("Agent Fleet", "dispatch_command is not configured", livePane))
        else
            ctx.triggerDispatch(out, fresh)
        end
    elseif act.action == "new_task" and providerBin and livePane then
        local titleRes, _, afterPrompt = ctx.awaitFresh(afterglow.prompt(livePane, "New task title", ""), fresh)
        fresh = afterPrompt
        local title = titleRes and type(titleRes.text) == "string" and (string.match(titleRes.text, "^%s*(.-)%s*$") or "") or ""
        if title ~= "" then
            local cmd = { providerBin, "tasks", "add" }
            if livePane.cwd and livePane.cwd ~= "" then
                table.insert(cmd, "--dir")
                table.insert(cmd, livePane.cwd)
            end
            table.insert(cmd, "--")
            table.insert(cmd, title)
            ctx.addBackground(out, afterglow.exec("deck-act", cmd, { timeout_ms = extMod.TimeoutMs, max_bytes = extMod.MaxBytes }))
        end
    elseif act.action == "give_task" and providerBin and livePane then
        local tid = validToken(act.task_id, 48)
        if tid then
            local botRes, _, afterPrompt = ctx.awaitFresh(afterglow.prompt(livePane, "Assign " .. tid .. " to bot", ""), fresh)
            fresh = afterPrompt
            local botRaw = botRes and type(botRes.text) == "string" and (string.match(botRes.text, "^%s*(.-)%s*$") or "") or ""
            local botName = validToken(botRaw, 48)
            if botName then
                ctx.addBackground(out, afterglow.exec("deck-act", { providerBin, "tasks", "give", tid, botName }, { timeout_ms = extMod.TimeoutMs, max_bytes = extMod.MaxBytes }))
            elseif botRaw ~= "" then
                ctx.add(out, afterglow.notify("Agent Fleet", "Invalid bot name: " .. st.cleanText(botRaw, 32), livePane))
            end
        end
    elseif act.action == "cancel_task" and providerBin then
        local tid = validToken(act.task_id, 48)
        if tid then
            ctx.addBackground(out, afterglow.exec("deck-act", { providerBin, "tasks", "cancel", tid }, { timeout_ms = extMod.TimeoutMs, max_bytes = extMod.MaxBytes }))
        end
    elseif (act.action == "allow_request" or act.action == "deny_request") and tonumber(act.handle) then
        local allow = act.action == "allow_request"
        reqMod.touch(ctx.requests, ctx.tick())
        for _, req in ipairs(reqMod.open(ctx.requests)) do
            if req.handle == tonumber(act.handle) and req.kind == "permission" then
                reqMod.resolve(req, allow and "allow" or "deny", "answered in Fleet Deck")
                local meta = ctx.panesMeta[req.pane_id]
                if meta then
                    triageMod.markAnswered(meta, allow and "working" or "idle", allow and "Approved" or "Denied", req.sub_id)
                end
                break
            end
        end
        -- An answer in the Fleet tab: the dashboard shows again, with the next request. The
        -- answer queued no effect, so nothing waits for the end of this run.
        local resumeNext = not live and act.reopen == true and cleanResume(act.resume) or nil
        if resumeNext and livePane then
            return resumeNext, fresh
        end
    elseif act.action == "exec_need" then
        -- Route external need actions strictly through live needGeneration and validated action argv.
        local liveRows, liveGen = ctx.needState()
        local rowIdx = tonumber(act.row) or 0
        local actIdx = tonumber(act.action_index) or 1
        if tonumber(act.generation) == liveGen then
            local row = liveRows[rowIdx]
            local actEntry = row and row.actions and row.actions[actIdx]
            if actEntry then
                local validated = ctx.resolveNeedAction(livePane, liveGen, rowIdx, actIdx, actEntry, fresh)
                if validated then
                    ctx.addBackground(out, afterglow.exec("deck-act", validated, { timeout_ms = extMod.TimeoutMs, max_bytes = extMod.MaxBytes }))
                end
            end
        end
    end

    return nil, fresh
end

-- Opens the Fleet Deck overlay one time and executes the host action that it
-- returns. Returns the problem, if any. Returns the view to show again when
-- the action was an answer in the dashboard, and the terminal after the overlay.
local function runOnce(ctx: any, out: { any }, pane: any, terminal: any, initialTab: string?, resume: any?): (string?, any?, any)
    local ds: DeckState = ctx.ds

    local snapObj = buildSnapshot(ctx, pane, terminal)
    local snapJson = json.encode(snapObj)
    if #snapJson > MaxSnapshotBytes then
        -- Stay under OverlaySpec's 64 KiB env limit; fleet_deck.py fetches fresh panel via --panel-cmd.
        snapObj.panel = {}
        snapJson = json.encode(snapObj)
    end
    if #snapJson > MaxSnapshotBytes then
        snapObj.remote_slots = {}
        snapJson = json.encode(snapObj)
    end
    if #snapJson > MaxSnapshotBytes then
        -- The first read of the live snapshot gives the agents.
        snapObj.agents = {}
        snapJson = json.encode(snapObj)
    end

    local argv = viewArgv(ctx, initialTab, false)
    local token = newToken(ds, ctx)

    local env: { [string]: string } = { AFTERGLOW_DECK_SNAPSHOT = snapJson, AFTERGLOW_DECK_TOKEN = token }
    if resume then
        env.AFTERGLOW_DECK_RESUME = json.encode(resume)
    end
    local spec: { [string]: any } = {
        border = true,
        capture = "file",
        title = "Fleet Deck",
        footer = "0-5 Tabs · / Filter · Enter Action · r Refresh · q Close",
        width = "88%",
        height = "84%",
        env = env,
    }
    local overlay = afterglow.overlay(pane, argv, spec)
    ds.views[token] = { pane_id = pane.id, tab = false, window_id = pane.window, since = ctx.tick() }
    local data, err, fresh = ctx.awaitFresh(overlay, terminal)
    ds.views[token] = nil
    local livePane = (pane and afterglow.panes(fresh, "pane", pane.id)[1])
        or (fresh.active_pane and fresh.active_pane ~= 0 and afterglow.panes(fresh, "pane", fresh.active_pane)[1])
        or pane
    if err and err.code ~= "canceled" then
        ctx.add(out, afterglow.notify("Agent Fleet", "Fleet Deck failed: " .. (err.message or err.code or "error"), livePane))
        ctx.refresh(out, fresh)
        return err.message or "Fleet Deck failed", nil, fresh
    end

    local rawOut = data and type(data.stdout) == "string" and data.stdout or ""
    if rawOut == "" then
        ctx.refresh(out, fresh)
        return nil, nil, fresh
    end
    local act = json.decode(rawOut)
    if type(act) ~= "table" or type(act.action) ~= "string" then
        ctx.refresh(out, fresh)
        return nil, nil, fresh
    end
    local resumeNext, after = perform(ctx, out, livePane, fresh, act, false)
    if resumeNext then
        return nil, resumeNext, after
    end
    ctx.refresh(out, after)
    return nil, nil, after
end

-- Opens the interactive Fleet Deck overlay on @p initialTab and executes the
-- host action that it returns. After an answer in the dashboard, the overlay
-- opens again on the view that the answer left.
-- Returns (problem, freshTerminal) so callers always redraw against the latest state.
function M.run(ctx: any, out: { any }, pane: any, terminal: any, initialTab: string?): (string?, any?)
    local scriptPath = ctx.script_path
    if not scriptPath or scriptPath == "" then
        local msg = "Fleet Deck asset is not configured"
        ctx.add(out, afterglow.notify("Agent Fleet", msg, pane))
        return msg, terminal
    end
    local target = pane
    local resume: any? = nil
    for _ = 1, MaxReopens do
        local problem, again, fresh = runOnce(ctx, out, target, terminal, initialTab, resume)
        if not again then
            return problem, fresh
        end
        resume = again
        terminal = fresh
        target = afterglow.panes(fresh, "pane", target.id)[1]
        if not target then
            return nil, fresh
        end
    end
    ctx.refresh(out, terminal)
    return nil, terminal
end

-- Shows the dashboard tab of the window of @p pane: the Fleet Deck in a tab of
-- its own, first in the window. Opens the tab when the window has none.
-- Returns (problem, freshTerminal) so callers always redraw against the latest state.
function M.openTab(ctx: any, out: { any }, pane: any, terminal: any): (string?, any?)
    local ds: DeckState = ctx.ds
    if not ctx.script_path or ctx.script_path == "" then
        local msg = "Fleet Deck asset is not configured"
        ctx.add(out, afterglow.notify("Agent Fleet", msg, pane))
        return msg, terminal
    end
    local winId = pane.window
    local shown = M.dashboardPane(ds, terminal, winId)
    if shown then
        ctx.add(out, afterglow.focus(shown))
        return nil, terminal
    end
    local now: number = ctx.tick()
    for pending, view in pairs(ds.views) do
        if view.tab and view.pane_id == 0 then
            if now - view.since >= TabOpenSeconds then
                -- The run that opened this tab ended before the tab showed.
                ds.views[pending] = nil
            elseif view.window_id == winId then
                -- A tab opens now in this window: a second press opens no second tab.
                return nil, terminal
            end
        end
    end
    local token = newToken(ds, ctx)
    local view: DeckView = { pane_id = 0, tab = true, window_id = winId, since = now }
    ds.views[token] = view
    -- The tab reads its first snapshot with its token: its environment holds no data of the fleet.
    local cwd = type(pane.cwd) == "string" and pane.cwd ~= "" and pane.cwd or nil
    local created, err, fresh = ctx.awaitFresh(afterglow.new_tab(pane, cwd, viewArgv(ctx, "fleet", true), {
        env = { AFTERGLOW_DECK_TOKEN = token },
    }), terminal)
    local latestTerm = fresh or terminal
    if not created or not created.pane_id then
        ds.views[token] = nil
        local msg = "The fleet dashboard did not open: " .. ((err and (err.message or err.code)) or "error")
        ctx.add(out, afterglow.notify("Agent Fleet", msg, pane))
        return msg, latestTerm
    end
    local tabPane = afterglow.panes(latestTerm, "pane", created.pane_id)[1]
    local actualWin = (tabPane and tabPane.window) or winId
    view.pane_id = created.pane_id
    view.window_id = actualWin
    if ds.views[token] ~= view then
        -- Re-register the view if a slow new_tab caused the pending slot to expire.
        ds.views[token] = view
    end
    ds.dashboard_tab[actualWin] = created.pane_id
    if tabPane then
        ctx.add(out, afterglow.set_title(tabPane, ctx.dashboard_title))
        ctx.add(out, afterglow.move_tab(tabPane, 0))
    end
    ctx.refresh(out, latestTerm)
    return nil, latestTerm
end

-- The command `act`: executes the host action that a dashboard tab sends on
-- its standard input, as JSON with its token and the action. The tab stays
-- open. Returns the problem, if any.
function M.act(ctx: any, out: { any }, stdin: any, terminal: any): string?
    local ds: DeckState = ctx.ds
    local token, input = tokenInput(stdin)
    local view, pane = viewOf(ds, token, terminal)
    if not view or not view.tab or not pane then
        return "act: only the fleet dashboard tab runs this command"
    end
    local act = input.action
    if type(act) ~= "table" or type(act.action) ~= "string" then
        return "act: the input has no action"
    end
    local _, fresh = perform(ctx, out, pane, terminal, act, true)
    ctx.refresh(out, fresh)
    return nil
end

return M

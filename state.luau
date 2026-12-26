-- SPDX-FileCopyrightText: 2026 Phosphor Works Team
-- SPDX-License-Identifier: GPL-3.0-or-later

-- The state model of the agents, the palette, the display width of UTF-8 text,
-- and the labels of panes and of detached aglow-mux sessions.
local theme = require("theme")

local M = {}

export type AgentState = "blocked" | "error" | "working" | "done" | "idle"

export type SubagentMeta = {
    id: string,
    handle: number, -- short and stable: dock items name a subagent by it
    name: string,
    state: AgentState,
    text: string,
    since: number,
    finished_at: number?,
    source: string?,
    age_label: string?,
    screen_key: string?,
}

export type ScreenSubagent = {
    name: string,
    text: string,
    age: string,
    raw: string,
}

export type PaneMeta = {
    state: AgentState,
    -- "agent" for a state that an agent reported, "shell" for one that a shell
    -- event (an exit status, a bell) gave. The user clears a shell state by
    -- focusing the pane.
    source: string,
    text: string,
    agent: string,
    pr: string,
    port: string,
    detected_port: string,
    progress: string,
    -- The subject of the step that the agent works on (agent_step), or "".
    step: string,
    -- The used part of the agent's context window in percent (agent_context), or -1 for none.
    context: number,
    -- The agent_* user variables of the pane, which a row of a command can name its pane by.
    vars: { [string]: string },
    -- Ground-truth liveness classification ("works", "waits", "quiet", "gone") when probed.
    liveness: string?,
    since: number,
    unread: boolean,
    subagents: { [string]: SubagentMeta },
    subagent_order: { string },
    next_handle: number,
}

export type MuxSession = {
    name: string,
    handle: number, -- short and stable: dock items name a session by it
    attached: boolean,
    panes: number,
    agent: boolean,
    blocked: number,
    working: number,
    done: number,
    error: number,
    attention_text: string,
}

-- The longest subagent ID, name and text that the fleet keeps, in bytes.
M.MaxSubagentId = 128
M.MaxText = 256
-- Subagents that the fleet keeps for one pane. A new one past it replaces
-- the oldest finished one, or is not kept.
M.MaxSubagents = 32

M.PRIORITY = {
    blocked = 4,
    error = 3,
    working = 2,
    done = 1,
    idle = 0,
}

-- The value of each state on the signal channel that agent-fleet.rim reads
-- (the signal_channel option of the package, and the channel parameter of the pack).
M.SIGNAL = {
    idle = 0,
    working = 1,
    blocked = 2,
    done = 3,
    error = 4,
}

M.ICON = {
    blocked = "▲",
    error = "✕",
    working = "●",
    done = "✓",
    idle = "○",
}

M.LABEL = {
    blocked = "BLOCKED",
    error = "ERROR",
    working = "WORKING",
    done = "DONE",
    idle = "IDLE",
}

-- The colors of the docks, from the theme of the window that they are built
-- for (theme.luau). useTheme() fills these tables in place, so a module may
-- keep them in a local: build the docks of a window after useTheme() of it.
-- They are empty until the first useTheme().
M.THEME = ({} :: any) :: theme.Roles
-- The colors of each state: tinted badges, and solid ones for the states that need attention.
M.COLORS = ({} :: any) :: { [string]: theme.StateColors }

-- The key of the colors that THEME and COLORS have now.
local usedKey = ""

-- Makes THEME and COLORS the colors of @p colors, from theme.derive(). Does
-- nothing when they already have those colors.
function M.useTheme(colors: theme.Colors)
    if colors.key == usedKey then
        return
    end
    usedKey = colors.key
    for role, value in pairs(colors.roles :: any) do
        (M.THEME :: any)[role] = value
    end
    for name, value in pairs(colors.states) do
        M.COLORS[name] = value
    end
end


-- Programs that stay open and report their state themselves (OSC 7501, the
-- hooks), or wait for the user: their start does not make the pane "working".
local INTERACTIVE_PROCS: { [string]: boolean } = {
    claude = true,
    agy = true,
    codex = true,
    aider = true,
    opencode = true,
    gemini = true,
    fish = true,
    bash = true,
    zsh = true,
    sh = true,
    nu = true,
    vim = true,
    nvim = true,
    hx = true,
    helix = true,
    emacs = true,
    nano = true,
    less = true,
    man = true,
    htop = true,
    btop = true,
    top = true,
    tmux = true,
    lazygit = true,
    ssh = true,
    mosh = true,
    python = true,
    python3 = true,
    ipython = true,
    node = true,
    irb = true,
    psql = true,
    mysql = true,
    sqlite3 = true,
    gdb = true,
    lldb = true,
    ghci = true,
    lua = true,
    luau = true,
    julia = true,
}

-- Words that run the command after them: the program is the next word.
local WRAPPERS: { [string]: boolean } = {
    env = true,
    sudo = true,
    doas = true,
    nice = true,
    nohup = true,
    exec = true,
    command = true,
    time = true,
}

function M.isInteractiveCommand(cmd: string?): boolean
    if not cmd or cmd == "" then
        return false
    end
    for word in string.gmatch(cmd, "%S+") do
        -- Variable assignments (FOO=1) and the options of a wrapper come before the program.
        if not string.find(word, "=", 1, true) and string.sub(word, 1, 1) ~= "-" then
            local base = string.lower(string.match(word, "([^/]+)$") or word)
            if not WRAPPERS[base] then
                return INTERACTIVE_PROCS[base] == true
            end
        end
    end
    return false
end

-- A state name, or nil for a word that names no state.
local function validState(raw: string?): AgentState?
    if type(raw) ~= "string" or raw == "" then
        return nil
    end
    local s = string.lower(raw)
    if s == "blocked" or s == "waiting" or s == "input" or s == "attention" or s == "approval" or s == "needs_input" then
        return "blocked"
    end
    if s == "error" or s == "failed" or s == "fail" then
        return "error"
    end
    if s == "working" or s == "running" or s == "busy" or s == "thinking" or s == "active" then
        return "working"
    end
    if s == "done" or s == "finished" or s == "complete" or s == "completed" or s == "ready" then
        return "done"
    end
    if s == "idle" then
        return "idle"
    end
    return nil
end

M.validState = validState

-- Text of an agent or a subagent, as the docks show it: no control
-- characters, at most @p maxBytes bytes, cut at a whole UTF-8 character.
function M.cleanText(text: string?, maxBytes: number?): string
    local clean = string.gsub(text or "", "%c+", " ")
    local limit = maxBytes or M.MaxText
    if #clean <= limit then
        return clean
    end
    local cut = limit
    while cut > 0 do
        local b = string.byte(clean, cut + 1)
        if not b or b < 0x80 or b >= 0xC0 then
            break
        end
        cut -= 1
    end
    return string.sub(clean, 1, cut)
end

-- The user variables of a pane that the fleet keeps for the rows of commands.
M.MaxPaneVars = 16

-- Keeps an agent_* user variable of the pane. An empty value removes it.
function M.setPaneVar(entry: PaneMeta, name: string, value: string)
    if not string.match(name, "^agent_[%w_]+$") or #name > 64 then
        return
    end
    if value == "" then
        entry.vars[name] = nil
        return
    end
    if entry.vars[name] == nil then
        local n = 0
        for _ in pairs(entry.vars) do
            n += 1
        end
        if n >= M.MaxPaneVars then
            return
        end
    end
    entry.vars[name] = M.cleanText(value, 64)
end

-- The used part of a context window from the text of agent_context: a
-- number from 0 to 100, or -1 for another text.
function M.contextPercent(value: string): number
    local n = tonumber(string.match(value, "^%s*(%d+%.?%d*)%s*%%?%s*$") or "")
    if not n or n ~= n or n < 0 or n > 100 then
        return -1
    end
    return math.floor(n + 0.5)
end

-- A meter of cells columns for a percentage: full cells, then empty ones.
function M.meter(percent: number, cells: number): string
    local full = math.clamp(math.floor(percent / 100 * cells + 0.5), 0, cells)
    if percent > 0 and full == 0 then
        full = 1
    end
    return string.rep("█", full) .. string.rep("░", cells - full)
end

function M.initialPaneState(pane: any): (AgentState, string?)
    local raw = pane.status
    if raw and raw ~= "" and raw ~= "idle" then
        local txt = (pane.status_text and pane.status_text ~= "") and pane.status_text or nil
        return validState(raw) or "idle", txt
    end
    if pane.command and pane.command ~= "" and not M.isInteractiveCommand(pane.command) then
        return "working", nil
    end
    return "idle", nil
end

function M.ensure(panesMeta: { [number]: PaneMeta }, paneId: number, tick: number): PaneMeta
    local entry = panesMeta[paneId]
    if not entry then
        entry = {
            state = "idle",
            source = "agent",
            text = "",
            agent = "",
            pr = "",
            port = "",
            detected_port = "",
            progress = "",
            step = "",
            context = -1,
            vars = {},
            liveness = nil,
            since = tick,
            unread = false,
            subagents = {},
            subagent_order = {},
            next_handle = 1,
        }
        panesMeta[paneId] = entry
    end
    return entry
end

local SUBAGENT_DONE_TTL = 20
local SUBAGENT_ERROR_TTL = 45

local function removeSubagentKey(entry: PaneMeta, subId: string)
    entry.subagents[subId] = nil
    for i = #entry.subagent_order, 1, -1 do
        if entry.subagent_order[i] == subId then
            table.remove(entry.subagent_order, i)
        end
    end
end

-- Makes room for one more subagent: removes the oldest finished one when
-- the pane has M.MaxSubagents. Returns false when all of them still run.
local function roomForSubagent(entry: PaneMeta): boolean
    if #entry.subagent_order < M.MaxSubagents then
        return true
    end
    for _, sid in ipairs(entry.subagent_order) do
        local sub = entry.subagents[sid]
        if not sub or sub.finished_at ~= nil then
            removeSubagentKey(entry, sid)
            return true
        end
    end
    return false
end

local function newSubagent(entry: PaneMeta, id: string, fields: { [string]: any }): SubagentMeta
    local sub: SubagentMeta = {
        id = id,
        handle = entry.next_handle,
        name = fields.name,
        state = fields.state,
        text = fields.text or "",
        since = fields.since,
        finished_at = fields.finished_at,
        source = fields.source,
        age_label = fields.age_label,
        screen_key = fields.screen_key,
    }
    entry.next_handle += 1
    entry.subagents[id] = sub
    table.insert(entry.subagent_order, id)
    return sub
end

-- The subagent of a dock item's handle.
function M.subagentByHandle(meta: PaneMeta?, handle: number?): SubagentMeta?
    if not meta or not handle then
        return nil
    end
    for _, sid in ipairs(meta.subagent_order) do
        local sub = meta.subagents[sid]
        if sub and sub.handle == handle then
            return sub
        end
    end
    return nil
end

-- A subagent ID as the fleet keeps it, or nil when nothing is left of it.
function M.cleanSubagentId(raw: string?): string?
    local clean = string.gsub(raw or "", "%c+", "")
    if clean == "" or #clean > M.MaxSubagentId then
        return nil
    end
    return clean
end

local function isGenericAgentName(name: string?): boolean
    if not name or name == "" then
        return true
    end
    local low = string.lower(name)
    return low == "general-purpose" or low == "subagent" or low == "agent" or string.match(low, "^sub%-") ~= nil
end

local function trimStr(s: string?): string
    return string.match(s or "", "^%s*(.-)%s*$") or ""
end

local function stringsOverlap(a: string?, b: string?): boolean
    local la = string.lower(trimStr(a))
    local lb = string.lower(trimStr(b))
    if #la < 4 or #lb < 4 then
        return false
    end
    return string.find(la, lb, 1, true) ~= nil or string.find(lb, la, 1, true) ~= nil
end

-- Starts or updates the subagent @p subId of a pane. @p subId comes through
-- cleanSubagentId, and @p nextState through validState.
function M.upsertSubagent(
    panesMeta: { [number]: PaneMeta },
    paneId: number,
    subId: string,
    name: string?,
    nextState: AgentState,
    text: string?,
    tick: number,
    focused: boolean
): (boolean, AgentState)
    local entry = M.ensure(panesMeta, paneId, tick)
    local prevEff = M.effectiveState(entry)
    local existing = entry.subagents[subId]
    if nextState == "idle" then
        if existing then
            removeSubagentKey(entry, subId)
        end
        local nextEff = M.effectiveState(entry)
        return nextEff ~= prevEff, nextEff
    end
    local cleanName = (name and name ~= "") and M.cleanText(name) or nil
    local cleanText = text and M.cleanText(text) or nil

    -- A hook's agent ID for a subagent that the screen found first takes its entry.
    if not existing then
        local promoteId: string? = nil
        for _, sid in ipairs(entry.subagent_order) do
            local cand = entry.subagents[sid]
            if cand and cand.source == "screen" and cand.finished_at == nil then
                if stringsOverlap(cand.name, cleanName) or stringsOverlap(cand.text, cleanText) or stringsOverlap(cand.name, cleanText) then
                    promoteId = sid
                    break
                end
            end
        end
        if promoteId then
            local promoted = entry.subagents[promoteId]
            entry.subagents[promoteId] = nil
            promoted.id = subId
            promoted.source = "hook"
            entry.subagents[subId] = promoted
            for i, sid in ipairs(entry.subagent_order) do
                if sid == promoteId then
                    entry.subagent_order[i] = subId
                    break
                end
            end
            existing = promoted
        end
    end

    if not existing then
        if not roomForSubagent(entry) then
            return false, prevEff
        end
        existing = newSubagent(entry, subId, {
            name = cleanName or subId,
            state = nextState,
            text = cleanText,
            since = tick,
            finished_at = (nextState == "done" or nextState == "error") and tick or nil,
            source = "hook",
        })
    else
        existing.source = "hook"
        -- A generic name such as "general-purpose" never replaces a descriptive one.
        if cleanName and (not isGenericAgentName(cleanName) or isGenericAgentName(existing.name)) then
            existing.name = cleanName
        end
        if existing.state ~= nextState then
            existing.state = nextState
            existing.since = tick
        end
        if cleanText ~= nil then
            existing.text = cleanText
        end
        if nextState == "done" or nextState == "error" then
            existing.finished_at = tick
        else
            existing.finished_at = nil
        end
    end

    local nextEff = M.effectiveState(entry)
    if (nextState == "blocked" or nextState == "error") and not focused then
        entry.unread = true
    end
    return nextEff ~= prevEff, nextEff
end

local function compactElapsed(raw: string?): string
    if not raw or raw == "" then
        return ""
    end
    local h, m = string.match(raw, "(%d+)h%s*(%d+)m")
    if h and m then
        return string.format("%dh%02d", tonumber(h) or 0, tonumber(m) or 0)
    end
    local mins = string.match(raw, "(%d+)m")
    if mins then
        return mins .. "m"
    end
    -- Seconds would change the label, and send the sidebar again, at each scan.
    if string.match(raw, "%d+s") then
        return "<1m"
    end
    return ""
end

-- Reads the list of running subagents at the bottom of Claude Code's screen:
--   ● main
--   ◯ general-purpose  waiting on 1 shell · Afterglow usability gaps 3 · since 10:40 AM
--   ◯ general-purpose  Waiting for Lambent gate to finish     2h 33m 49s · ↓ 300.9k tokens
-- Returns (hasFooter, rows). hasFooter is true only when Claude Code's prompt or footer shows.
function M.parseClaudeSubagents(screenText: string?): (boolean, { ScreenSubagent })
    if not screenText or screenText == "" then
        return false, {}
    end
    local lines: { string } = {}
    for line in string.gmatch(screenText .. "\n", "(.-)\n") do
        table.insert(lines, (string.gsub(line, "\r$", "")))
    end

    -- The list starts at the line `● main` or `◯ main`, near the bottom.
    local mainIdx: number? = nil
    local hasClaudeFooter = false
    local startScan = math.max(1, #lines - 28)
    for i = #lines, startScan, -1 do
        local ln = lines[i]
        if string.match(ln, "^%s*●%s+main%s*$")
            or string.match(ln, "^%s*◯%s+main%s*$")
            or string.match(ln, "^%s*◉%s+main%s*$")
        then
            mainIdx = i
            hasClaudeFooter = true
            break
        end
        if string.find(ln, "↓ to manage", 1, true)
            or string.find(ln, "shift+tab to cycle", 1, true)
            or string.find(ln, "auto mode", 1, true)
            or string.match(ln, "^❯")
        then
            hasClaudeFooter = true
        end
    end

    local rows: { ScreenSubagent } = {}
    if not mainIdx then
        return hasClaudeFooter, rows
    end

    for i = mainIdx + 1, #lines do
        local ln = lines[i]
        if trimStr(ln) == "" then
            break
        end
        local rest = string.match(ln, "^%s*◯%s+(.+)$")
            or string.match(ln, "^%s*●%s+(.+)$")
            or string.match(ln, "^%s*◉%s+(.+)$")
            or string.match(ln, "^%s*◐%s+(.+)$")
        if not rest then
            break
        end
        local agentType, body = string.match(rest, "^(%S+)%s*(.*)$")
        if agentType and agentType ~= "" then
            local clean = trimStr(body)
            local age = ""
            -- Remove the token count at the end (`· ↓ 300.9k tokens`).
            clean = trimStr((string.gsub(clean, "%s*·?%s*↓[^·]*tokens.*$", "")))
            -- Remove the start time at the end (`· since 10:40 AM`).
            clean = trimStr((string.gsub(clean, "%s*·%s*since%s+.*$", "")))
            -- Take the run time at the end (`2h 33m 49s`, `11m 55s`, `45s`) out of the text.
            local dur = string.match(clean, "%s+(%d+h%s+%d+m%s+%d+s)%s*$")
                or string.match(clean, "%s+(%d+h%s+%d+m)%s*$")
                or string.match(clean, "%s+(%d+m%s+%d+s)%s*$")
                or string.match(clean, "%s+(%d+[hms])%s*$")
            if dur then
                age = compactElapsed(dur)
                local idx = string.find(clean, dur, 1, true)
                if idx then
                    clean = trimStr(string.sub(clean, 1, idx - 1))
                end
            end

            local name = agentType
            local detail = clean
            -- In `waiting on 1 shell · Afterglow usability gaps 3`, the title comes after ` · `.
            local waitPart, titlePart = string.match(clean, "^(waiting on .- )·%s*(.+)$")
            if not waitPart then
                waitPart, titlePart = string.match(clean, "^(waiting on .-)%s+·%s+(.+)$")
            end
            if waitPart and titlePart and trimStr(titlePart) ~= "" then
                name = trimStr(titlePart)
                detail = trimStr(waitPart)
            elseif isGenericAgentName(agentType) and clean ~= "" then
                name = clean
                detail = clean
            end

            table.insert(rows, {
                name = M.cleanText(name),
                text = M.cleanText(detail),
                age = age,
                raw = clean,
            })
        end
    end

    return hasClaudeFooter, rows
end

-- Matches the subagents on Claude Code's screen with those that the hooks report, so that none shows twice.
function M.reconcileScreenSubagents(
    panesMeta: { [number]: PaneMeta },
    paneId: number,
    hasFooter: boolean,
    rows: { ScreenSubagent },
    tick: number,
    focused: boolean
): (boolean, AgentState)
    if not hasFooter then
        local existing = panesMeta[paneId]
        return false, M.effectiveState(existing)
    end

    local entry = M.ensure(panesMeta, paneId, tick)
    local prevEff = M.effectiveState(entry)
    local matchedRow: { [number]: boolean } = {}
    local matchedSub: { [string]: boolean } = {}

    local activeHookIds: { string } = {}
    local activeScreenIds: { string } = {}
    for _, sid in ipairs(entry.subagent_order) do
        local sub = entry.subagents[sid]
        if sub and sub.finished_at == nil then
            if sub.source == "screen" then
                table.insert(activeScreenIds, sid)
            else
                table.insert(activeHookIds, sid)
            end
        end
    end

    local function applyRowToSub(sub: SubagentMeta, row: ScreenSubagent)
        if isGenericAgentName(sub.name) and not isGenericAgentName(row.name) then
            sub.name = row.name
        end
        if row.text ~= "" and (sub.text == "" or sub.source == "screen" or sub.text == "Starting…") then
            sub.text = row.text
        end
        if row.age ~= "" then
            sub.age_label = row.age
        end
        sub.screen_key = row.name
    end

    -- Pass 1: a row whose name or text holds the name or the text of a running subagent of the hooks.
    for _, sid in ipairs(activeHookIds) do
        local sub = entry.subagents[sid]
        for idx, row in ipairs(rows) do
            if not matchedRow[idx] then
                if stringsOverlap(row.raw, sub.name)
                    or stringsOverlap(row.raw, sub.text)
                    or stringsOverlap(row.name, sub.name)
                    or (sub.screen_key and sub.screen_key == row.name)
                then
                    matchedRow[idx] = true
                    matchedSub[sid] = true
                    applyRowToSub(sub, row)
                    break
                end
            end
        end
    end

    -- Pass 2: a row with the name of a subagent that the screen gave before.
    for _, sid in ipairs(activeScreenIds) do
        local sub = entry.subagents[sid]
        for idx, row in ipairs(rows) do
            if not matchedRow[idx] then
                if sub.name == row.name or stringsOverlap(row.raw, sub.name) then
                    matchedRow[idx] = true
                    matchedSub[sid] = true
                    sub.name = row.name
                    sub.text = row.text
                    if row.age ~= "" then
                        sub.age_label = row.age
                    end
                    sub.screen_key = row.name
                    break
                end
            end
        end
    end

    -- Pass 3: the other subagents of the hooks take the other rows, one each. The hook can
    -- name a subagent after its .meta.json description while the screen shows its task.
    for _, sid in ipairs(activeHookIds) do
        if not matchedSub[sid] then
            local sub = entry.subagents[sid]
            for idx, row in ipairs(rows) do
                if not matchedRow[idx] then
                    matchedRow[idx] = true
                    matchedSub[sid] = true
                    applyRowToSub(sub, row)
                    break
                end
            end
        end
    end

    -- Pass 4: the other subagents of the screen take the rows that are left, so that the
    -- order stays when a task's text changes.
    for _, sid in ipairs(activeScreenIds) do
        if not matchedSub[sid] then
            local sub = entry.subagents[sid]
            for idx, row in ipairs(rows) do
                if not matchedRow[idx] then
                    matchedRow[idx] = true
                    matchedSub[sid] = true
                    sub.name = row.name
                    sub.text = row.text
                    if row.age ~= "" then
                        sub.age_label = row.age
                    end
                    sub.screen_key = row.name
                    break
                end
            end
        end
    end

    -- Pass 5: new entries for the rows that nothing matched.
    for idx, row in ipairs(rows) do
        if not matchedRow[idx] and roomForSubagent(entry) then
            local newId = "screen:" .. tostring(tick) .. ":" .. tostring(idx)
            while entry.subagents[newId] do
                newId = newId .. "_"
            end
            newSubagent(entry, newId, {
                name = M.cleanText(row.name),
                state = "working",
                text = M.cleanText(row.text),
                since = tick,
                source = "screen",
                age_label = row.age ~= "" and row.age or nil,
                screen_key = row.name,
            })
            matchedSub[newId] = true
        end
    end

    -- Pass 6: a subagent of the screen that the list no longer shows is done.
    for _, sid in ipairs(activeScreenIds) do
        if not matchedSub[sid] then
            local sub = entry.subagents[sid]
            if sub then
                sub.state = "done"
                sub.finished_at = tick
                sub.age_label = nil
            end
        end
    end

    local nextEff = M.effectiveState(entry)
    if (nextEff == "blocked" or nextEff == "error") and not focused then
        entry.unread = true
    end
    return nextEff ~= prevEff, nextEff
end

-- What names a pane across a restart of Afterglow: the pane of a mux session
-- that this computer's daemon keeps. A pane of a window has no such name,
-- as its ID starts again from 1 and its programs end with Afterglow.
local function persistentKey(pane: any): string?
    if type(pane.session) == "string" and pane.session ~= "" and type(pane.session_pane) == "number" then
        return (pane.session_host or "") .. "|" .. pane.session .. "|" .. tostring(pane.session_pane)
    end
    return nil
end

-- The running subagents of the panes of mux sessions, for the saved state.
function M.serializeSubagents(panesMeta: { [number]: PaneMeta }, terminal: any): { [string]: any }
    local out: { [string]: any } = {}
    for _, pane in ipairs(terminal.panes or {}) do
        local entry = panesMeta[pane.id]
        local key = persistentKey(pane)
        if entry and key then
            local list = {}
            for _, sid in ipairs(entry.subagent_order) do
                local sub = entry.subagents[sid]
                if sub and sub.finished_at == nil then
                    table.insert(list, {
                        id = sub.id,
                        name = sub.name,
                        state = sub.state,
                        text = sub.text,
                        source = sub.source or "hook",
                        age_label = sub.age_label or "",
                    })
                end
            end
            if #list > 0 then
                out[key] = list
            end
        end
    end
    return out
end

function M.restoreSubagents(panesMeta: { [number]: PaneMeta }, saved: any, terminal: any, tick: number)
    if type(saved) ~= "table" then
        return
    end
    for _, pane in ipairs(terminal.panes or {}) do
        local key = persistentKey(pane)
        local list = key and saved[key]
        if type(list) == "table" then
            local entry = M.ensure(panesMeta, pane.id, tick)
            for _, item in ipairs(list) do
                local id = type(item) == "table" and M.cleanSubagentId(item.id) or nil
                if id and not entry.subagents[id] and roomForSubagent(entry) then
                    newSubagent(entry, id, {
                        name = type(item.name) == "string" and M.cleanText(item.name) or id,
                        state = (type(item.state) == "string" and validState(item.state)) or "working",
                        text = type(item.text) == "string" and M.cleanText(item.text) or "",
                        since = tick,
                        source = item.source == "screen" and "screen" or "hook",
                        age_label = (type(item.age_label) == "string" and item.age_label ~= "")
                                and M.cleanText(item.age_label, 16)
                            or nil,
                    })
                end
            end
        end
    end
end

function M.clearSubagents(panesMeta: { [number]: PaneMeta }, paneId: number, onlyFinished: boolean): (boolean, AgentState)
    local entry = panesMeta[paneId]
    if not entry then
        return false, "idle"
    end
    local prevEff = M.effectiveState(entry)
    if not onlyFinished then
        entry.subagents = {}
        entry.subagent_order = {}
    else
        local keep = {}
        for _, sid in ipairs(entry.subagent_order or {}) do
            local sub = entry.subagents[sid]
            if sub and sub.finished_at == nil then
                table.insert(keep, sid)
            elseif sub then
                entry.subagents[sid] = nil
            end
        end
        entry.subagent_order = keep
    end
    local nextEff = M.effectiveState(entry)
    return nextEff ~= prevEff, nextEff
end

-- Ends the running subagents of a pane with @p targetState. idle removes them.
function M.finishActiveSubagents(panesMeta: { [number]: PaneMeta }, paneId: number, targetState: AgentState, text: string?, tick: number): (boolean, AgentState)
    local entry = panesMeta[paneId]
    if not entry then
        return false, "idle"
    end
    local prevEff = M.effectiveState(entry)
    for _, sid in ipairs(entry.subagent_order or {}) do
        local sub = entry.subagents[sid]
        if sub and sub.finished_at == nil then
            if targetState == "idle" then
                entry.subagents[sid] = nil
            else
                sub.state = targetState
                sub.finished_at = tick
                if text and text ~= "" then
                    sub.text = M.cleanText(text)
                end
            end
        end
    end
    if targetState == "idle" then
        local keep = {}
        for _, sid in ipairs(entry.subagent_order or {}) do
            if entry.subagents[sid] then
                table.insert(keep, sid)
            end
        end
        entry.subagent_order = keep
    end
    local nextEff = M.effectiveState(entry)
    return nextEff ~= prevEff, nextEff
end

-- Removes the subagents that ended longer ago than their TTL. The next flush
-- sends what that changes.
function M.expireSubagents(panesMeta: { [number]: PaneMeta }, tick: number)
    for _, entry in pairs(panesMeta) do
        if entry.subagent_order and #entry.subagent_order > 0 then
            local removedAny = false
            local keep = {}
            for _, sid in ipairs(entry.subagent_order) do
                local sub = entry.subagents[sid]
                if sub then
                    local ttl = sub.state == "error" and SUBAGENT_ERROR_TTL or SUBAGENT_DONE_TTL
                    if sub.finished_at ~= nil and (tick - sub.finished_at) >= ttl then
                        entry.subagents[sid] = nil
                        removedAny = true
                    else
                        table.insert(keep, sid)
                    end
                end
            end
            if removedAny then
                entry.subagent_order = keep
            end
        end
    end
end

function M.visibleSubagents(meta: PaneMeta?): { SubagentMeta }
    local out: { SubagentMeta } = {}
    if not meta or not meta.subagent_order then
        return out
    end
    for _, sid in ipairs(meta.subagent_order) do
        local sub = meta.subagents[sid]
        if sub then
            table.insert(out, sub)
        end
    end
    return out
end

function M.activeSubagentCount(meta: PaneMeta?): number
    if not meta or not meta.subagent_order then
        return 0
    end
    local n = 0
    for _, sid in ipairs(meta.subagent_order) do
        local sub = meta.subagents[sid]
        if sub and (sub.state == "working" or sub.state == "blocked") then
            n += 1
        end
    end
    return n
end

function M.effectiveState(meta: PaneMeta?): AgentState
    if not meta then
        return "idle"
    end
    local best: AgentState = meta.state
    local bestPrio = M.PRIORITY[best] or 0
    for _, sid in ipairs(meta.subagent_order or {}) do
        local sub = meta.subagents[sid]
        if sub then
            -- A running subagent (blocked or working) and an error raise the state of the
            -- pane. A subagent that is done does not change an idle or working pane.
            if sub.state == "blocked" or sub.state == "error" or sub.state == "working" then
                local prio = M.PRIORITY[sub.state] or 0
                if prio > bestPrio then
                    best = sub.state
                    bestPrio = prio
                end
            end
        end
    end
    return best
end

function M.effectiveDetail(meta: PaneMeta?, skipWorkingSubagent: boolean?): string
    if not meta then
        return ""
    end
    -- A blocked or failed subagent names itself, unless the pane itself reports that state.
    if meta.state ~= "blocked" then
        for _, sid in ipairs(meta.subagent_order or {}) do
            local sub = meta.subagents[sid]
            if sub and sub.state == "blocked" then
                local detail = sub.text ~= "" and sub.text or "Needs input"
                return "[" .. sub.name .. "] " .. detail
            end
        end
    end
    if meta.state ~= "blocked" and meta.state ~= "error" then
        for _, sid in ipairs(meta.subagent_order or {}) do
            local sub = meta.subagents[sid]
            if sub and sub.state == "error" then
                local detail = sub.text ~= "" and sub.text or "Subagent error"
                return "[" .. sub.name .. "] " .. detail
            end
        end
    end
    if meta.text ~= "" then
        return meta.text
    end
    if not skipWorkingSubagent then
        for _, sid in ipairs(meta.subagent_order or {}) do
            local sub = meta.subagents[sid]
            if sub and sub.state == "working" then
                local detail = sub.text ~= "" and sub.text or "Working…"
                return "[" .. sub.name .. "] " .. detail
            end
        end
    end
    return ""
end

-- Sets the state that the pane itself reports. @p source: "agent" for a
-- report of an agent, "shell" for a state from a shell event. Returns whether
-- the pane's effective state changed, and that state.
function M.setState(
    panesMeta: { [number]: PaneMeta },
    paneId: number,
    nextState: AgentState,
    text: string?,
    tick: number,
    focused: boolean,
    source: string?
): (boolean, AgentState)
    local entry = M.ensure(panesMeta, paneId, tick)
    local prevEff = M.effectiveState(entry)
    local changed = entry.state ~= nextState
    if changed then
        entry.state = nextState
        entry.since = tick
    end
    entry.source = source or "agent"
    if entry.source == "agent" then
        entry.liveness = nil
    end
    if text ~= nil then
        entry.text = M.cleanText(text)
    elseif changed then
        entry.text = ""
    end
    local nextEff = M.effectiveState(entry)
    if (nextEff == "blocked" or nextEff == "error" or nextEff == "done") and not focused then
        entry.unread = true
    elseif nextEff == "idle" or nextEff == "working" then
        entry.unread = false
    end
    return nextEff ~= prevEff, nextEff
end

-- Clears agent identity, state, subagents and transient variables when an agent
-- exits, finishes its session, or is found gone by ground-truth liveness checks.
function M.clearAgent(panesMeta: { [number]: PaneMeta }, paneId: number, tick: number): (boolean, AgentState)
    local entry = panesMeta[paneId]
    if not entry then
        return false, "idle"
    end
    local prevEff = M.effectiveState(entry)
    local hadInfo = entry.agent ~= ""
        or entry.text ~= ""
        or entry.step ~= ""
        or entry.progress ~= ""
        or entry.context >= 0
        or entry.pr ~= ""
        or entry.port ~= ""
        or entry.unread
        or #entry.subagent_order > 0
        or next(entry.vars) ~= nil
    entry.state = "idle"
    entry.source = "shell"
    entry.text = ""
    entry.agent = ""
    entry.pr = ""
    entry.port = ""
    entry.progress = ""
    entry.step = ""
    entry.context = -1
    entry.vars = {}
    entry.liveness = nil
    entry.unread = false
    entry.subagents = {}
    entry.subagent_order = {}
    if prevEff ~= "idle" or hadInfo then
        entry.since = tick
    end
    return prevEff ~= "idle", "idle"
end

function M.prune(panesMeta: { [number]: PaneMeta }, terminal: any)
    local live: { [number]: boolean } = {}
    for _, pane in ipairs(terminal.panes) do
        live[pane.id] = true
    end
    for id in pairs(panesMeta) do
        if not live[id] then
            panesMeta[id] = nil
        end
    end
end

function M.basename(path: string?): string
    if not path or path == "" then
        return ""
    end
    local trimmed = string.gsub(path, "/+$", "")
    if trimmed == "" then
        return "/"
    end
    return string.match(trimmed, "([^/]+)$") or trimmed
end

-- Approximate terminal cell width for a single Unicode scalar value.
local function codepointWidth(cp: number): number
    if cp < 0x20 or (cp >= 0x7F and cp < 0xA0) then
        return 0
    end
    -- Combining diacritical marks / variation selectors / ZWJ
    if (cp >= 0x0300 and cp <= 0x036F)
        or (cp >= 0x1AB0 and cp <= 0x1AFF)
        or (cp >= 0x200B and cp <= 0x200F)
        or (cp >= 0xFE00 and cp <= 0xFE0F)
    then
        return 0
    end
    -- Common wide emojis and East Asian Wide / Fullwidth blocks
    if cp == 0x26A1
        or (cp >= 0x1100 and cp <= 0x115F)
        or (cp >= 0x2E80 and cp <= 0x303E)
        or (cp >= 0x3041 and cp <= 0x33FF)
        or (cp >= 0x3400 and cp <= 0x4DBF)
        or (cp >= 0x4E00 and cp <= 0x9FFF)
        or (cp >= 0xAC00 and cp <= 0xD7A3)
        or (cp >= 0xF900 and cp <= 0xFAFF)
        or (cp >= 0xFE10 and cp <= 0xFE6F)
        or (cp >= 0xFF01 and cp <= 0xFF60)
        or (cp >= 0xFFE0 and cp <= 0xFFE6)
        or (cp >= 0x1F300 and cp <= 0x1FAFF)
    then
        return 2
    end
    return 1
end

-- Decodes one UTF-8 scalar starting at byte index i, returning (codepoint, nextIndex).
local function nextUtf8(s: string, i: number): (number, number)
    local b1 = string.byte(s, i)
    if not b1 then
        return 0, i
    end
    if b1 < 0x80 then
        return b1, i + 1
    elseif b1 >= 0xC2 and b1 <= 0xDF then
        local b2 = string.byte(s, i + 1)
        if b2 and b2 >= 0x80 and b2 <= 0xBF then
            return (b1 - 0xC0) * 64 + (b2 - 0x80), i + 2
        end
    elseif b1 >= 0xE0 and b1 <= 0xEF then
        local b2, b3 = string.byte(s, i + 1, i + 2)
        if b2 and b3 then
            return ((b1 - 0xE0) * 4096) + ((b2 - 0x80) * 64) + (b3 - 0x80), i + 3
        end
    elseif b1 >= 0xF0 and b1 <= 0xF4 then
        local b2, b3, b4 = string.byte(s, i + 1, i + 3)
        if b2 and b3 and b4 then
            return ((b1 - 0xF0) * 262144) + ((b2 - 0x80) * 4096) + ((b3 - 0x80) * 64) + (b4 - 0x80), i + 4
        end
    end
    return 0xFFFD, i + 1
end

function M.displayWidth(text: string?): number
    if not text or text == "" then
        return 0
    end
    local w = 0
    local i = 1
    local len = #text
    while i <= len do
        local cp, nxt = nextUtf8(text, i)
        w += codepointWidth(cp)
        i = nxt
    end
    return w
end

-- The most columns that a character can take. codepointWidth is approximate:
-- it gives 1 column to some characters that a dock draws 2 wide, and
-- Terminal.ambiguousWide makes many characters past ASCII 2 wide. A dock draws
-- a control as a space. So an ASCII character counts 1, and each other one 2.
local function safeCodepointWidth(cp: number): number
    return cp < 0x80 and 1 or 2
end

-- The whole text on lines of at most maxCols columns, in one pass over the
-- text. A line ends at a space when it has one in its second half, else in
-- the middle of a word. No part of the text is left out. The lines are
-- measured with the safe width, so that no line is wider than maxCols on the
-- screen: a wider line would lose its end at the edge of the dock.
function M.wrap(text: string?, maxCols: number): { string }
    local clean = string.gsub(text or "", "[%c]+", " ")
    local cols = math.max(1, maxCols)
    local lines: { string } = {}
    local len = #clean
    local lineStart = 1 -- the first byte of the line
    local i = 1
    local w = 0
    local spaceAt = 0 -- the last space of the line, and the columns before it
    local spaceW = 0
    while i <= len do
        local cp, nxt = nextUtf8(clean, i)
        local cw = safeCodepointWidth(cp)
        if w + cw > cols and i > lineStart then
            local cut = i - 1 -- the last byte of the line
            local restart = i
            local carried = cw
            -- A full line before a space ends at that space, not at an earlier one.
            if cp ~= 32 and spaceAt > 0 and spaceW * 2 >= w then
                cut = spaceAt - 1
                restart = spaceAt + 1
                carried = w - spaceW - 1 + cw
            end
            table.insert(lines, string.sub(clean, lineStart, cut))
            lineStart = restart
            w = carried
            spaceAt = 0
        else
            w += cw
        end
        if cp == 32 then
            if i == lineStart then
                -- A line does not start with a space.
                lineStart = nxt
                w = 0
            else
                spaceAt = i
                spaceW = w - 1
            end
        end
        i = nxt
    end
    if lineStart <= len then
        table.insert(lines, string.sub(clean, lineStart))
    end
    return lines
end

function M.truncate(text: string?, maxCols: number): string
    if maxCols <= 0 then
        return ""
    end
    local clean = string.gsub(text or "", "[%c]+", " ")
    if M.displayWidth(clean) <= maxCols then
        return clean
    end
    if maxCols == 1 then
        return "…"
    end
    local limit = maxCols - 1
    local w = 0
    local i = 1
    local lastEnd = 0
    local len = #clean
    while i <= len do
        local cp, nxt = nextUtf8(clean, i)
        local cw = codepointWidth(cp)
        if w + cw > limit then
            break
        end
        w += cw
        lastEnd = nxt - 1
        i = nxt
    end
    return string.sub(clean, 1, lastEnd) .. "…"
end

-- An age in whole minutes, so that a dock that shows it changes at most once a minute.
function M.formatAgeCoarse(seconds: number): string
    if seconds < 60 then
        return "<1m"
    end
    return M.formatAge(seconds)
end

function M.formatAge(seconds: number): string
    if seconds < 0 then
        seconds = 0
    end
    if seconds < 60 then
        return string.format("%ds", seconds)
    end
    local mins = math.floor(seconds / 60)
    if mins < 60 then
        return string.format("%dm", mins)
    end
    local hrs = math.floor(mins / 60)
    return string.format("%dh%02d", hrs, mins % 60)
end

local function looksLikePathTitle(title: string): boolean
    return string.match(title, "^~/") ~= nil or string.match(title, "^/") ~= nil
end

-- Turns verbose shell titles like "~/Projects/foo/bar - fish" or "~/Projects/foo: agy --resume ..."
-- into clean, human-scannable labels.
function M.cleanTitle(raw: string?): string
    if not raw or raw == "" then
        return ""
    end
    local t = string.match(raw, "^%s*(.-)%s*$") or ""
    if t == "" then
        return ""
    end
    -- "~/path/to/dir: cmd args - app" -> basename of dir
    local pathPrefix = string.match(t, "^(~?/[^:]+):%s+.+$")
    if pathPrefix then
        return M.basename(pathPrefix)
    end
    -- "~/path/to/dir - fish" -> basename of dir
    local dirOnly = string.match(t, "^(~?/.*)%s+%-%s+[%w_.%-]+$")
    if dirOnly then
        return M.basename(dirOnly)
    end
    if looksLikePathTitle(t) then
        return M.basename(t)
    end
    return t
end

function M.tabLabel(tab: any, index: number): string
    if tab and tab.title and tab.title ~= "" then
        local cleaned = M.cleanTitle(tab.title)
        if cleaned ~= "" then
            return cleaned
        end
    end
    return "tab-" .. tostring(index)
end

function M.paneLabel(pane: any, meta: PaneMeta?, terminal: any?): string
    if meta and meta.agent ~= "" then
        return meta.agent
    end
    -- A pane title that is not a path, such as the name that Claude Code's /rename gives.
    if pane.title and pane.title ~= "" and not looksLikePathTitle(pane.title) then
        return pane.title
    end
    -- The title of the tab, when the pane is alone in it and the title is not a path.
    if terminal and terminal.tabs and pane.tab_id then
        local panesInTab = 0
        for _, p in ipairs(terminal.panes or {}) do
            if p.tab_id == pane.tab_id then
                panesInTab += 1
            end
        end
        if panesInTab == 1 then
            for _, tab in ipairs(terminal.tabs) do
                if tab.id == pane.tab_id and tab.title and tab.title ~= "" and not looksLikePathTitle(tab.title) then
                    return tab.title
                end
            end
        end
    end
    if pane.title and pane.title ~= "" then
        local cleaned = M.cleanTitle(pane.title)
        if cleaned ~= "" then
            return cleaned
        end
    end
    local base = M.basename(pane.cwd)
    if base ~= "" then
        return base
    end
    if pane.command and pane.command ~= "" then
        return string.match(pane.command, "^%s*(%S+)") or pane.command
    end
    return "pane-" .. tostring(pane.id)
end

function M.paneState(pane: any, meta: PaneMeta?): AgentState
    if meta then
        if meta.liveness == "gone" then
            return "idle"
        end
        return M.effectiveState(meta)
    end
    local s = M.initialPaneState(pane)
    return s
end

-- Highest-priority state among all panes in a given tab.
function M.tabState(terminal: any, tabId: number, panesMeta: { [number]: PaneMeta }): AgentState
    local best: AgentState = "idle"
    local bestPrio = 0
    for _, pane in ipairs(terminal.panes) do
        if pane.tab_id == tabId then
            local stName = M.paneState(pane, panesMeta[pane.id])
            local prio = M.PRIORITY[stName] or 0
            if prio > bestPrio then
                best = stName
                bestPrio = prio
            end
        end
    end
    return best
end

-- Panes that need user attention (blocked, error, or unread done), sorted by priority then age.
function M.attentionQueue(terminal: any, panesMeta: { [number]: PaneMeta }, excludeIds: { [number]: boolean }?): { any }
    local list = {}
    for _, pane in ipairs(terminal.panes) do
        if excludeIds and excludeIds[pane.id] then
            continue
        end
        local meta = panesMeta[pane.id]
        if meta and meta.liveness ~= "gone" then
            local eff = M.effectiveState(meta)
            local needs = eff == "blocked" or eff == "error" or (eff == "done" and meta.unread)
            if needs then
                table.insert(list, { pane = pane, meta = meta, state = eff })
            end
        end
    end
    table.sort(list, function(a, b)
        local pa = M.PRIORITY[a.state] or 0
        local pb = M.PRIORITY[b.state] or 0
        if pa ~= pb then
            return pa > pb
        end
        if a.meta.since ~= b.meta.since then
            return a.meta.since < b.meta.since
        end
        return a.pane.id < b.pane.id
    end)
    return list
end

function M.counts(terminal: any, panesMeta: { [number]: PaneMeta }, excludeIds: { [number]: boolean }?)
    local c = { attention = 0, blocked = 0, error = 0, working = 0, done = 0, idle = 0, total = 0, subagents = 0 }
    for _, pane in ipairs(terminal.panes) do
        if excludeIds and excludeIds[pane.id] then
            continue
        end
        local meta = panesMeta[pane.id]
        local stName = (meta and meta.liveness == "gone") and "idle" or M.paneState(pane, meta)
        c[stName] = (c[stName] or 0) + 1
        c.total += 1
        c.subagents += (meta and meta.liveness == "gone") and 0 or M.activeSubagentCount(meta)
        if stName == "blocked" or stName == "error" then
            c.attention += 1
        end
    end
    return c
end

-- The handle of each session name, while the name is in the list. A dock
-- item names a session by its handle: a name can be longer than an item.
local muxHandles: { [string]: number } = {}
local nextMuxHandle = 1

local function count(v: any): number
    local n = tonumber(v)
    if not n or n ~= n or n < 0 then
        return 0
    end
    return math.floor(math.min(n, 1e6))
end

-- The sessions of on_mux_changed, checked and
-- sorted: attention first, then detached, then by name.
function M.normalizeMuxSessions(raw: any): { MuxSession }
    local sessions: { MuxSession } = {}
    local seen: { [string]: boolean } = {}
    if type(raw) ~= "table" then
        raw = {}
    end
    for _, s in ipairs(raw) do
        local name = type(s) == "table" and s.name or nil
        if type(name) == "string" and name ~= "" and not seen[name] then
            seen[name] = true
            local handle = muxHandles[name]
            if not handle then
                handle = nextMuxHandle
                nextMuxHandle += 1
                muxHandles[name] = handle
            end
            table.insert(sessions, {
                name = name,
                handle = handle,
                attached = s.attached == true,
                panes = count(s.panes),
                agent = s.agent == true,
                blocked = count(s.blocked),
                working = count(s.working),
                done = count(s.done),
                error = count(s.error),
                attention_text = type(s.attention_text) == "string" and M.cleanText(s.attention_text) or "",
            })
        end
    end
    for name in pairs(muxHandles) do
        if not seen[name] then
            muxHandles[name] = nil
        end
    end
    table.sort(sessions, function(a, b)
        local attA = a.blocked + a.error
        local attB = b.blocked + b.error
        if attA ~= attB then
            return attA > attB
        end
        if a.attached ~= b.attached then
            return not a.attached
        end
        return a.name < b.name
    end)
    return sessions
end

-- The session of a dock item's handle.
function M.muxByHandle(sessions: { MuxSession }, handle: number?): MuxSession?
    for _, sess in ipairs(sessions) do
        if sess.handle == handle then
            return sess
        end
    end
    return nil
end

return M

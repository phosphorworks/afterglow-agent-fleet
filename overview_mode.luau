-- SPDX-FileCopyrightText: 2026 Phosphor Works Team
-- SPDX-License-Identifier: GPL-3.0-or-later

-- The key mode of the fleet over the pane overview:
--   h j k l, arrows     move the highlight to the card in that direction, also across tabs
--   Tab, Shift+Tab      move to the next or the previous card
--   1 to 9              choose the card of that number
--   n, !                highlight the next card that needs attention
--   v, d                close the overview and show the Git diff of the highlighted pane
--   a                   close the overview and start triage
--   g, s                close the overview and spawn an agent
--   x                   close the highlighted pane
--   Enter, Space        choose the highlighted pane
--   Leader, key         the Leader chords of the fleet's commands
--   Escape, q           close the overview and keep the focus where it was
local st = require("state")

local M = {}

export type OverviewState = {
    active: boolean,
    window_id: number?,
    pane_id: number?,
    leader_pending: boolean,
}

function M.new(): OverviewState
    return {
        active = false,
        window_id = nil,
        pane_id = nil,
        leader_pending = false,
    }
end

function M.reset(ov: OverviewState)
    ov.active = false
    ov.window_id = nil
    ov.pane_id = nil
    ov.leader_pending = false
end

-- The pane that the key mode's effects name: the one that opened it, or
-- another pane of its window when that one closed.
function M.anchor(ov: OverviewState, terminal: any): number?
    local fallback: number? = nil
    for _, pane in ipairs(terminal.panes or {}) do
        if pane.id == ov.pane_id then
            return pane.id
        end
        if pane.window == ov.window_id and not fallback then
            fallback = pane.id
        end
    end
    return fallback
end

local function windowOf(terminal: any, windowId: number?)
    for _, w in ipairs((terminal and terminal.windows) or {}) do
        if w.id == windowId then
            return w
        end
    end
    return nil
end

local KEY_ALIASES: { [string]: string } = {
    ["return"] = "enter",
    ["esc"] = "escape",
    ["pgup"] = "pageup",
    ["pgdown"] = "pagedown",
    ["del"] = "delete",
    ["ins"] = "insert",
    ["bs"] = "backspace",
    ["space"] = "space",
}

local function normalizeKeyName(raw: string): string
    local lower = string.lower(raw)
    return KEY_ALIASES[lower] or lower
end

-- Whether an on_key event is a key in Qt's portable text form, such as
-- "Ctrl+Space", "Ctrl+Shift+D", "Alt+O" or "F".
function M.matchesKeySpec(ev: any, spec: string?): boolean
    if not ev or type(ev.key) ~= "string" or type(spec) ~= "string" or spec == "" then
        return false
    end
    local wantCtrl = false
    local wantShift = false
    local wantAlt = false
    local wantMeta = false
    local rest = spec
    while true do
        local prefix, tail = string.match(rest, "^(Ctrl)%+(.+)$")
        if not prefix then
            prefix, tail = string.match(rest, "^(Shift)%+(.+)$")
        end
        if not prefix then
            prefix, tail = string.match(rest, "^(Alt)%+(.+)$")
        end
        if not prefix then
            prefix, tail = string.match(rest, "^(Meta)%+(.+)$")
        end
        if not prefix or not tail then
            break
        end
        if prefix == "Ctrl" then
            wantCtrl = true
        elseif prefix == "Shift" then
            wantShift = true
        elseif prefix == "Alt" then
            wantAlt = true
        elseif prefix == "Meta" then
            wantMeta = true
        end
        rest = tail
    end

    local wantKey = normalizeKeyName(rest)
    local gotKey = normalizeKeyName(ev.key)
    if gotKey ~= wantKey then
        return false
    end
    if (ev.ctrl == true) ~= wantCtrl then
        return false
    end
    if (ev.alt == true) ~= wantAlt then
        return false
    end
    if (ev.meta == true) ~= wantMeta then
        return false
    end
    -- Letters and named keys compare Shift. A shifted punctuation key, such as "!",
    -- has Shift in ev.key already.
    local isWordOrDigit = string.match(wantKey, "^[a-z0-9]+$") ~= nil
    if isWordOrDigit or wantShift then
        if (ev.shift == true) ~= wantShift then
            return false
        end
    end
    return true
end

local function leaderSuffix(binding: string, leader: string): string?
    if leader == "" or #binding <= #leader + 2 then
        return nil
    end
    if string.sub(binding, 1, #leader) ~= leader or string.sub(binding, #leader + 1, #leader + 2) ~= ", " then
        return nil
    end
    local rest = string.sub(binding, #leader + 3)
    if string.find(rest, ", ", 1, true) then
        return nil
    end
    return rest
end

local function leaderChordFor(keybinds: any, cmdName: string): string?
    local leader = (keybinds and type(keybinds.leader) == "string") and keybinds.leader or ""
    local cmds = (keybinds and type(keybinds.commands) == "table") and keybinds.commands or nil
    local list = cmds and cmds[cmdName]
    if leader == "" or type(list) ~= "table" then
        return nil
    end
    for _, b in ipairs(list) do
        if type(b) == "string" then
            local suffix = leaderSuffix(b, leader)
            if suffix then
                return string.lower(suffix)
            end
        end
    end
    return nil
end

function M.badgeLabel(window: any, keybinds: any?, config: any?, leaderPending: boolean?): string
    local cols = (window and window.cols) or 100
    if leaderPending then
        local leader = (keybinds and type(keybinds.leader) == "string") and keybinds.leader or "Leader"
        local customLabel = (config and type(config.leader_label) == "string" and config.leader_label ~= "")
            and config.leader_label
            or nil
        local prefix = customLabel or string.gsub(leader, "Ctrl%+", "C-")
        local parts = { "Overview [" .. prefix .. " …]" }
        local items = {
            { cmd = "overview", label = "Close" },
            { cmd = "menu", label = "Menu" },
            { cmd = "triage", label = "Triage" },
            { cmd = "spawn", label = "Spawn" },
            { cmd = "toggle-sidebar", label = "Sidebar" },
        }
        for _, item in ipairs(items) do
            local k = leaderChordFor(keybinds, item.cmd)
            if k then
                table.insert(parts, k .. " " .. item.label)
            end
        end
        table.insert(parts, "Esc")
        return table.concat(parts, " · ")
    end

    if config and config.overview_hints == false then
        return "Overview · Esc"
    end
    if cols >= 104 then
        return "Overview · hjkl/1-9 · v Diff · n Next · a Triage · g Spawn · x Close · Enter · Esc"
    elseif cols >= 68 then
        return "Overview · hjkl/1-9 · v Diff · n Next · x Close · Esc"
    end
    return "Overview · 1-9 · Enter · Esc"
end

function M.sync(ov: OverviewState, terminal: any): boolean
    if not ov.active then
        return false
    end
    for _, w in ipairs(terminal.windows or {}) do
        if w.id == ov.window_id then
            if not (w.overview and w.overview.open) then
                M.reset(ov)
                return true
            end
            return false
        end
    end
    M.reset(ov)
    return true
end

function M.open(ov: OverviewState, pane: any, terminal: any?, keybinds: any?, config: any?): ({ any }, any?)
    if not pane then
        return {}, nil
    end
    -- An open overview closes, back to where it was, as Escape and the
    -- overview's own chord close it.
    if terminal and terminal.windows then
        for _, w in ipairs(terminal.windows) do
            if w.id == pane.window and w.overview and w.overview.open then
                M.reset(ov)
                return { afterglow.overview(pane, "close"), afterglow.end_key_mode() }, terminal
            end
        end
    end
    local data, err, res = afterglow.await(afterglow.overview(pane, "open"))
    if err or not (data and data.open) then
        M.reset(ov)
        return {}, res and res.terminal or nil
    end
    ov.active = true
    ov.window_id = pane.window
    ov.pane_id = pane.id
    ov.leader_pending = false
    local freshTerm = res and res.terminal or terminal
    local win = windowOf(freshTerm, pane.window)
    return {
        afterglow.key_mode(pane, M.badgeLabel(win, keybinds, config, false)),
    }, freshTerm
end

local function nextAttentionCard(
    terminal: any,
    windowId: number?,
    highlighted: number?,
    panesMeta: { [number]: st.PaneMeta },
    excludeIds: { [number]: boolean }?
): number?
    local queue = st.attentionQueue(terminal, panesMeta, excludeIds)
    local pick: number? = nil
    for _, entry in ipairs(queue) do
        if entry.pane.window == windowId then
            if not pick then
                pick = entry.pane.id
            end
            if entry.pane.id ~= highlighted then
                return entry.pane.id
            end
        end
    end
    return pick
end

-- Returns the effects of a key, whether the mode took it, and a command of
-- the fleet that init.luau runs after them ("menu", "triage", "spawn" or a toggle).
function M.handleKey(
    ov: OverviewState,
    ev: any,
    panesMeta: { [number]: st.PaneMeta },
    keybinds: any?,
    config: any?,
    excludeIds: { [number]: boolean }?
): ({ any }, boolean, string?)
    local key = ev.key
    local pane = ev.pane or (ev.terminal.active_pane ~= 0 and { id = ev.terminal.active_pane } or nil)
    if not pane then
        M.reset(ov)
        return { afterglow.end_key_mode() }, true, nil
    end

    local winId = ov.window_id or pane.window
    local win = windowOf(ev.terminal, winId)
    local ovInfo = win and win.overview or nil
    if not (ovInfo and ovInfo.open) then
        M.reset(ov)
        return { afterglow.end_key_mode() }, true, nil
    end

    local cards = ovInfo.cards or {}
    local highlighted = ovInfo.highlighted or pane.id
    local leader = (keybinds and type(keybinds.leader) == "string") and keybinds.leader or ""
    local cmds = (keybinds and type(keybinds.commands) == "table") and keybinds.commands or {}

    local function closeWith(operation: string, followUp: string?): ({ any }, boolean, string?)
        M.reset(ov)
        return { afterglow.overview(pane, operation), afterglow.end_key_mode() }, true, followUp
    end

    -- The overview closes onto the highlighted pane, and its diff shows there
    -- through init.luau so inline review comments can be returned to the pane.
    local function diff(): ({ any }, boolean, string?)
        local target = highlighted and afterglow.panes(ev.terminal, "pane", highlighted)[1] or nil
        if not target then
            return {}, true, nil
        end
        M.reset(ov)
        return {
            afterglow.overview(pane, "choose"),
            afterglow.end_key_mode(),
        },
            true,
            "diff"
    end

    local function badge(pending: boolean): { any }
        return { afterglow.key_mode(pane, M.badgeLabel(win, keybinds, config, pending)) }
    end

    -- 1. After the Leader: the key of a "Leader, key" chord of a fleet command.
    if ov.leader_pending then
        ov.leader_pending = false
        if key == "Escape" then
            return badge(false), true, nil
        end
        for cmdName, list in pairs(cmds) do
            if type(list) == "table" then
                for _, binding in ipairs(list) do
                    local suffix = type(binding) == "string" and leaderSuffix(binding, leader) or nil
                    if suffix and M.matchesKeySpec(ev, suffix) then
                        if cmdName == "overview" then
                            return closeWith("close", nil)
                        elseif cmdName == "menu" or cmdName == "triage" or cmdName == "spawn" then
                            return closeWith("close", cmdName)
                        elseif cmdName == "diff" then
                            return diff()
                        elseif cmdName == "next-attention" then
                            local pick = nextAttentionCard(ev.terminal, winId, highlighted, panesMeta, excludeIds)
                            local effects = badge(false)
                            if pick then
                                table.insert(effects, afterglow.overview_move(pane, 0, pick))
                            end
                            return effects, true, nil
                        elseif cmdName == "toggle-sidebar"
                            or cmdName == "toggle-inspector"
                            or cmdName == "toggle-footer"
                            or cmdName == "toggle-topbar"
                            or cmdName == "toggle-headers"
                        then
                            return badge(false), true, cmdName
                        end
                    end
                end
            end
        end
        return badge(false), true, nil
    end

    -- 2. A single-key binding of the overview command closes it.
    if type(cmds["overview"]) == "table" then
        for _, binding in ipairs(cmds["overview"]) do
            if type(binding) == "string" and not string.find(binding, ", ", 1, true) and M.matchesKeySpec(ev, binding) then
                return closeWith("close", nil)
            end
        end
    end

    -- 3. Keybinds.leader starts a Leader chord.
    if leader ~= "" and M.matchesKeySpec(ev, leader) then
        ov.leader_pending = true
        return badge(true), true, nil
    end

    local noMods = not ev.ctrl and not ev.alt and not ev.meta

    if key == "Escape" or (noMods and (key == "q" or key == "Q")) then
        return closeWith("close", nil)
    end

    -- Enter or Space alone: Ctrl+Space can be the Leader.
    if noMods and (key == "Enter" or key == "Space") then
        return closeWith("choose", nil)
    end

    if noMods and key == "Tab" and ev.shift then
        return { afterglow.overview_move(pane, -1) }, true, nil
    end
    if noMods and key == "Tab" then
        return { afterglow.overview_move(pane, 1) }, true, nil
    end

    -- The directions move across the splits of a tab and across tabs.
    if noMods and (key == "Right" or key == "l") then
        return { afterglow.overview_move(pane, "right") }, true, nil
    end
    if noMods and (key == "Left" or key == "h") then
        return { afterglow.overview_move(pane, "left") }, true, nil
    end
    if noMods and (key == "Down" or key == "j") then
        return { afterglow.overview_move(pane, "down") }, true, nil
    end
    if noMods and (key == "Up" or key == "k") then
        return { afterglow.overview_move(pane, "up") }, true, nil
    end
    if noMods and key == "Home" and cards[1] then
        return { afterglow.overview_move(pane, 0, cards[1]) }, true, nil
    end
    if noMods and key == "End" and cards[#cards] then
        return { afterglow.overview_move(pane, 0, cards[#cards]) }, true, nil
    end

    if noMods then
        local num = tonumber(key)
        if num and num >= 1 and num <= 9 and cards[num] then
            M.reset(ov)
            return {
                afterglow.overview_move(pane, 0, cards[num]),
                afterglow.overview(pane, "choose"),
                afterglow.end_key_mode(),
            },
                true,
                nil
        end
    end

    if noMods and (key == "!" or key == "n" or key == "N") then
        local pick = nextAttentionCard(ev.terminal, winId, highlighted, panesMeta, excludeIds)
        if pick then
            return { afterglow.overview_move(pane, 0, pick) }, true, nil
        end
        return {}, true, nil
    end

    if noMods and (key == "v" or key == "V" or key == "d" or key == "D") then
        return diff()
    end

    if noMods and (key == "a" or key == "A") then
        return closeWith("close", "triage")
    end

    if noMods and (key == "g" or key == "G" or key == "s" or key == "S") then
        return closeWith("close", "spawn")
    end

    if noMods and (key == "x" or key == "X") then
        if highlighted and highlighted ~= 0 then
            return { afterglow.close(highlighted) }, true, nil
        end
        return {}, true, nil
    end

    return {}, false, nil
end

return M

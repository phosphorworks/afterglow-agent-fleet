-- SPDX-FileCopyrightText: 2026 Phosphor Works Team
-- SPDX-License-Identifier: GPL-3.0-or-later

-- The fleet menu: a key mode that runs each action of the fleet with one key.
-- Bind `script:agent-fleet.menu` to one chord, such as "Leader, M".
local M = {}

export type MenuState = {
    active: boolean,
    window_id: number?,
    pane_id: number?,
}

M.LABEL = "Fleet · k Deck · a Triage · d Overview · g Spawn · m Fan-out · v Diff · i Inspector · w Worktrees · c Git · p PR · b Sidebar · r Mode · 1-9 Pane · Esc"

function M.new(): MenuState
    return {
        active = false,
        window_id = nil,
        pane_id = nil,
    }
end

function M.open(menu: MenuState, pane: any): { any }
    menu.active = true
    menu.window_id = pane.window
    menu.pane_id = pane.id
    return { afterglow.key_mode(pane, M.LABEL) }
end

function M.close(menu: MenuState)
    menu.active = false
    menu.window_id = nil
    menu.pane_id = nil
end

-- The panes of a window in the order of their tabs, then of their IDs: the
-- order of the keys 1 to 9 of the menu.
function M.windowPanesOrdered(terminal: any, windowId: number): { any }
    local tabIndex: { [number]: number } = {}
    for _, tab in ipairs(terminal.tabs or {}) do
        if tab.window == windowId then
            tabIndex[tab.id] = tab.index
        end
    end
    local panes = {}
    for _, pane in ipairs(terminal.panes or {}) do
        if pane.window == windowId then
            table.insert(panes, pane)
        end
    end
    table.sort(panes, function(a, b)
        local ia = tabIndex[a.tab_id] or a.tab or 0
        local ib = tabIndex[b.tab_id] or b.tab or 0
        if ia ~= ib then
            return ia < ib
        end
        return a.id < b.id
    end)
    return panes
end

-- The action of a key in the menu, and the pane number for the keys 1 to 9.
function M.resolveAction(ev: any): (string, number?)
    if not ev or not ev.key then
        return "cancel", nil
    end
    local key = ev.key
    if key == "Escape" or key == "q" or key == "Q" then
        return "cancel", nil
    end
    -- Ctrl, Alt or Meta with a key closes the menu. Shift does not change the action.
    if ev.ctrl or ev.alt or ev.meta then
        return "cancel", nil
    end
    local lower = string.lower(key)
    if lower == "k" then
        return "deck", nil
    elseif lower == "a" then
        return "triage", nil
    elseif lower == "d" or lower == "o" then
        return "overview", nil
    elseif lower == "g" or lower == "s" then
        return "spawn", nil
    elseif lower == "m" then
        return "spawn-fanout", nil
    elseif lower == "b" then
        return "toggle-sidebar", nil
    elseif lower == "i" then
        return "toggle-inspector", nil
    elseif lower == "r" then
        return "toggle-sidebar-mode", nil
    elseif lower == "f" then
        return "toggle-footer", nil
    elseif lower == "t" then
        return "toggle-topbar", nil
    elseif lower == "h" then
        return "toggle-headers", nil
    elseif lower == "v" then
        return "diff", nil
    elseif lower == "w" then
        return "worktrees", nil
    elseif lower == "c" then
        return "git-actions", nil
    elseif lower == "p" then
        return "pr-feedback", nil
    elseif lower == "n" or key == "Tab" then
        return "next-attention", nil
    end
    local digit = string.match(key, "^([1-9])$")
    if digit then
        return "focus-pane", tonumber(digit)
    end
    return "cancel", nil
end

return M

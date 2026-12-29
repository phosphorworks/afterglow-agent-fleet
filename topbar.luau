-- SPDX-FileCopyrightText: 2026 Phosphor Works Team
-- SPDX-License-Identifier: GPL-3.0-or-later

-- The top bar: a clean 1-row scrollable tab strip with a compact alert badge
-- and quick controls (Fleet Deck, Overview, Inspector). Slot, bot and session
-- status live in the unified bottom status bar.
local st = require("state")
local T = st.THEME

local M = {}

local MaxTabs = 24
local MaxTabTitleCols = 22
local MinTabTitleCols = 6

-- The label of the pinned dashboard tab.
M.FleetTabLabel = "◆ Fleet"

-- The label of a tab: the agent name of its active pane, else of its first
-- pane with an agent name, else its title.
function M.tabTitle(terminal: any, panesMeta: { [number]: st.PaneMeta }, tab: any, index: number): string
    local first: string? = nil
    for _, pane in ipairs(terminal.panes or {}) do
        local meta = panesMeta[pane.id]
        if pane.tab_id == tab.id and meta and meta.agent ~= "" then
            if pane.id == tab.active_pane then
                return meta.agent
            end
            first = first or meta.agent
        end
    end
    return first or st.tabLabel(tab, index)
end

local function windowTabs(terminal: any, windowId: number)
    local tabs = {}
    for _, tab in ipairs(terminal.tabs or {}) do
        if tab.window == windowId then
            table.insert(tabs, tab)
        end
    end
    table.sort(tabs, function(a, b)
        return a.index < b.index
    end)
    return tabs
end

-- The runs of the right side of the bar: the pill of a key mode, or the
-- compact alert badge, Fleet Deck button, overview button and inspector toggle.
local function rightRuns(
    terminal: any,
    panesMeta: { [number]: st.PaneMeta },
    muxSessions: { st.MuxSession },
    hoveredItem: string?,
    activeMode: string?,
    inspectorOpen: boolean?,
    extraNeeds: number,
    tabEntries: number,
    excludeIds: { [number]: boolean }?
): { any }
    local runs = {}
    local counts = st.counts(terminal, panesMeta, excludeIds)
    counts.blocked += extraNeeds
    counts.attention += extraNeeds
    local inTab = tabEntries
    for _, sess in ipairs(muxSessions or {}) do
        if not sess.attached then
            counts.blocked += sess.blocked
            counts.error += sess.error
            counts.attention += sess.blocked + sess.error
        end
    end

    if activeMode == "triage" then
        table.insert(runs, {
            text = " ▲ TRIAGE ",
            fg = st.COLORS.blocked.solid_fg,
            bg = st.COLORS.blocked.solid_bg,
            bold = true,
            item = "end_mode",
        })
        if counts.attention > 0 then
            table.insert(runs, {
                text = string.format(" %d queued ", counts.attention),
                fg = T.text_muted,
                bg = T.surface,
                item = "end_mode",
            })
        end
        return runs
    elseif activeMode == "menu" then
        table.insert(runs, { text = " ⚡ FLEET ", fg = T.bar_bg, bg = T.accent, bold = true, item = "end_mode" })
        table.insert(runs, { text = " Esc ", fg = T.text_muted, bg = T.surface, item = "end_mode" })
        return runs
    end

    if counts.attention > 0 then
        local pillItem = inTab > 0 and "open_deck:needs" or "next_attention"
        local attHover = hoveredItem == pillItem
        local isErrOnly = counts.blocked == 0 and counts.error > 0
        local label = isErrOnly and string.format(" ✕ %d ", counts.error) or string.format(" ▲ %d ", counts.attention)
        local pillBg = isErrOnly and st.COLORS.error.solid_bg or st.COLORS.blocked.solid_bg
        local pillFg = isErrOnly and st.COLORS.error.solid_fg or st.COLORS.blocked.solid_fg
        table.insert(runs, {
            text = label,
            fg = attHover and T.text_strong or pillFg,
            bg = attHover and T.hover_bg or pillBg,
            bold = true,
            item = pillItem,
        })
        table.insert(runs, { text = " ", bg = T.bar_bg })
    end

    local deckHover = hoveredItem == "open_deck"
    table.insert(runs, {
        text = " ⌘ Deck ",
        fg = deckHover and T.text_strong or T.accent,
        bg = deckHover and T.hover_bg or T.accent_bg,
        bold = true,
        item = "open_deck",
    })
    table.insert(runs, { text = " ", bg = T.bar_bg })

    local ovHover = hoveredItem == "open_overview"
    table.insert(runs, {
        text = " ⊞ ",
        fg = ovHover and T.text_strong or T.text_muted,
        bg = ovHover and T.hover_bg or T.surface,
        item = "open_overview",
    })
    table.insert(runs, { text = " ", bg = T.bar_bg })

    local inspHover = hoveredItem == "toggle_inspector"
    table.insert(runs, {
        text = " ◫ ",
        fg = inspHover and T.text_strong or (inspectorOpen and T.accent or T.text_muted),
        bg = inspHover and T.hover_bg or (inspectorOpen and T.accent_bg or T.surface),
        bold = inspectorOpen == true,
        item = "toggle_inspector",
    })
    return runs
end

local function runsWidth(runs: { any }): number
    local w = 0
    for _, run in ipairs(runs) do
        w += st.displayWidth(run.text)
    end
    return w
end

-- The columns of a tab: icon, number and title, and the separator after it.
local function tabWidth(index: number, title: string): number
    return 3 + #tostring(index) + 1 + st.displayWidth(title) + 1 + 1
end

-- Returns the dock spec, the clamped 1-based first visible tab index, and the
-- last visible tab index.
function M.build(
    terminal: any,
    window: any,
    panesMeta: { [number]: st.PaneMeta },
    muxSessions: { st.MuxSession },
    hoveredItem: string?,
    activeMode: string?,
    dockCols: number?,
    inspectorOpen: boolean?,
    extraNeeds: number?,
    tabEntries: number?,
    sidebarOpen: boolean?,
    scrollStart: number?,
    fleetPinned: boolean?,
    fleetTab: number?,
    excludeIds: { [number]: boolean }?,
    scrollEnd: number?
): (any, number, number)
    local runs = {}
    local cols = dockCols or window.cols or 100

    -- Compact left sidebar toggle so the tab strip gets full width.
    local toggleHover = hoveredItem == "toggle_sidebar"
    local sbIcon = " ☰ "
    table.insert(runs, {
        text = sbIcon,
        fg = toggleHover and T.text_strong or (sidebarOpen ~= false and T.accent or T.text_muted),
        bg = toggleHover and T.hover_bg or (sidebarOpen ~= false and T.accent_bg or T.surface),
        bold = true,
        item = "toggle_sidebar",
    })
    table.insert(runs, { text = "│", fg = T.border, bg = T.bar_bg })

    -- Measure right side first so many tabs never push controls off screen.
    local right = rightRuns(terminal, panesMeta, muxSessions, hoveredItem, activeMode, inspectorOpen, extraNeeds or 0, tabEntries or 0, excludeIds)
    local addButton = 4 -- " " and " + "
    local tabAvail = math.max(0, cols - st.displayWidth(sbIcon) - 1 - addButton - runsWidth(right) - 1)

    -- The dashboard tab is pinned: it shows first, before the strip that scrolls. Without a
    -- dashboard tab, its place opens one. The other tabs keep their numbers.
    local tabs = {}
    local nums: { number } = {}
    local fleetActive = false
    for i, tab in ipairs(windowTabs(terminal, window.id)) do
        if fleetPinned and tab.id == fleetTab then
            fleetActive = tab.active == true
        else
            table.insert(tabs, tab)
            table.insert(nums, i)
        end
    end
    if fleetPinned then
        local item = fleetTab and ("tab:" .. tostring(fleetTab)) or "open_dashboard"
        local isHover = hoveredItem == item
        local label = " " .. M.FleetTabLabel .. " "
        table.insert(runs, {
            text = label,
            fg = fleetActive and T.bar_bg or (isHover and T.text_strong or T.accent),
            bg = fleetActive and T.accent or (isHover and T.hover_bg or T.accent_bg),
            bold = true,
            item = item,
        })
        table.insert(runs, { text = "│", fg = T.border, bg = T.bar_bg })
        tabAvail = math.max(0, tabAvail - st.displayWidth(label) - 1)
    end
    local titles: { string } = {}
    local visibleGuess = math.max(1, math.min(#tabs, math.floor(tabAvail / 16)))
    local budget = #tabs > 0 and math.clamp(math.floor(tabAvail / math.max(1, visibleGuess)) - 7, MinTabTitleCols, MaxTabTitleCols) or MaxTabTitleCols
    for i, tab in ipairs(tabs) do
        titles[i] = st.truncate(M.tabTitle(terminal, panesMeta, tab, nums[i]), budget)
    end

    local active = 1
    for i, tab in ipairs(tabs) do
        if tab.active then
            active = i
        end
    end

    local function spanWidth(f: number, l: number): number
        local w = 0
        for i = f, l do
            w += tabWidth(nums[i], titles[i])
        end
        if f > 1 then
            w += 4 + #tostring(f - 1)
        end
        if l < #tabs then
            w += 4 + #tostring(#tabs - l)
        end
        return w
    end

    local first, last = 1, #tabs
    if #tabs > 0 then
        if scrollEnd ~= nil and scrollEnd >= 1 then
            last = math.clamp(math.floor(scrollEnd), 1, #tabs)
            first = last
            while first > 1 and (last - first + 1) < MaxTabs and spanWidth(first - 1, last) <= tabAvail do
                first -= 1
            end
            while last < #tabs and (last - first + 1) < MaxTabs and spanWidth(first, last + 1) <= tabAvail do
                last += 1
            end
        elseif scrollStart ~= nil and scrollStart >= 1 then
            first = math.clamp(math.floor(scrollStart), 1, #tabs)
            last = first
            while last < #tabs and (last - first + 1) < MaxTabs and spanWidth(first, last + 1) <= tabAvail do
                last += 1
            end
            if last == #tabs then
                while first > 1 and (last - first + 1) < MaxTabs and spanWidth(first - 1, last) <= tabAvail do
                    first -= 1
                end
            end
        else
            while last > first and (spanWidth(first, last) > tabAvail or last - first + 1 > MaxTabs) do
                if last - active >= active - first then
                    last -= 1
                else
                    first += 1
                end
            end
        end
    end

    if first > 1 then
        local leftHover = hoveredItem == "tab_scroll_left"
        table.insert(runs, {
            text = string.format(" ‹%d ", first - 1),
            fg = leftHover and T.text_strong or T.accent,
            bg = leftHover and T.hover_bg or T.surface,
            bold = true,
            item = "tab_scroll_left",
        })
        table.insert(runs, { text = "│", fg = T.rule, bg = T.bar_bg })
    end

    for i = first, last do
        local tab = tabs[i]
        local item = "tab:" .. tostring(tab.id)
        local isHover = hoveredItem == item
        local tabSt = st.tabState(terminal, tab.id, panesMeta)
        local icon = st.ICON[tabSt] or "○"
        local palette = st.COLORS[tabSt] or st.COLORS.idle
        local bg = tab.active and T.surface_hi or (isHover and T.surface or T.bar_bg)
        local fg = tab.active and T.text_strong or (isHover and T.text or T.text_muted)
        local numFg = tab.active and T.accent or T.text_subtle

        table.insert(runs, { text = " " .. icon .. " ", fg = palette.text, bg = bg, bold = true, item = item })
        table.insert(runs, { text = tostring(nums[i]) .. ":", fg = numFg, bg = bg, bold = tab.active, item = item })
        table.insert(runs, { text = titles[i] .. " ", fg = fg, bg = bg, bold = tab.active, item = item })
        if i < last then
            table.insert(runs, { text = "│", fg = T.rule, bg = T.bar_bg })
        end
    end

    if last < #tabs then
        local rightHover = hoveredItem == "tab_scroll_right"
        table.insert(runs, { text = "│", fg = T.rule, bg = T.bar_bg })
        table.insert(runs, {
            text = string.format(" %d› ", #tabs - last),
            fg = rightHover and T.text_strong or T.accent,
            bg = rightHover and T.hover_bg or T.surface,
            bold = true,
            item = "tab_scroll_right",
        })
    end

    -- Button to open a new tab
    local addHover = hoveredItem == "new_tab"
    table.insert(runs, { text = " ", bg = T.bar_bg })
    table.insert(runs, {
        text = " + ",
        fg = addHover and T.text_strong or T.text_muted,
        bg = addHover and T.hover_bg or T.bar_bg,
        bold = true,
        item = "new_tab",
    })

    table.insert(runs, { spacer = true, bg = T.bar_bg })
    for _, run in ipairs(right) do
        table.insert(runs, run)
    end

    return {
        id = "fleet_topbar",
        edge = "top",
        size = 1,
        tab_bar = true,
        hide_in_overview = true,
        scope = "window",
        fill = T.bar_bg,
        lines = { runs },
    },
        first,
        last
end

return M

#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit and contract tests for topbar tab overflow scrolling in Agent Fleet."""

import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]


LUAU_BEHAVIOR_SUITE = r"""
local function assertEq(actual, expected, msg)
    if actual ~= expected then
        error((msg or "assertEq") .. ": expected " .. tostring(expected) .. ", got " .. tostring(actual), 2)
    end
end

local function assertTrue(cond, msg)
    if not cond then
        error(msg or "assertTrue failed", 2)
    end
end

local theme = require("theme")
local st = require("state")
local topbar = require("topbar")

local windowTheme = {
    foreground = "#d8e0ee",
    background = "#10131c",
    palette = {
        "#10131c", "#fb7185", "#34d399", "#fbbf24",
        "#38bdf8", "#c084fc", "#22d3ee", "#d8e0ee",
    },
    roles = {
        bar_bg = "#11141d",
        sidebar_bg = "#10131c",
        header_bg = "#11141d",
        surface = "#1b2131",
        surface_hi = "#222d46",
        focused_bg = "#222d46",
        hover_bg = "#2a3550",
        border = "#2d374e",
        rule = "#2d374e",
        text = "#d8e0ee",
        text_strong = "#f8fafc",
        text_muted = "#8b96ae",
        text_subtle = "#5e6982",
        accent = "#38bdf8",
        accent_ink = "#11141d",
        accent_dim = "#1d6b8f",
        accent_bg = "#11303f",
        focus = "#38bdf8",
        mux_fg = "#c084fc",
        violet = "#c084fc",
        mux_bg = "#2a2040",
        danger_bg = "#3f1420",
        danger_fg = "#fb7185",
    },
    states = {
        blocked = { fg = "#fbbf24", bg = "#2b2410", solid_fg = "#1a1405", solid_bg = "#fbbf24", text = "#fbbf24" },
        error = { fg = "#fb7185", bg = "#2d121a", solid_fg = "#22070d", solid_bg = "#fb7185", text = "#fb7185" },
        working = { fg = "#38bdf8", bg = "#11303f", solid_fg = "#11141d", solid_bg = "#38bdf8", text = "#38bdf8" },
        done = { fg = "#34d399", bg = "#122e25", solid_fg = "#11141d", solid_bg = "#34d399", text = "#34d399" },
        idle = { fg = "#8b96ae", bg = "#1b2131", solid_fg = "#11141d", solid_bg = "#8b96ae", text = "#8b96ae" },
    },
}

st.useTheme(theme.derive(windowTheme))

local function makeTerminal(titles, activeIdx, cols)
    local tabs = {}
    local panes = {}
    for i, title in ipairs(titles) do
        local tabId = 100 + i
        local paneId = 200 + i
        table.insert(tabs, {
            id = tabId,
            window = 1,
            index = i,
            title = title,
            active = (i == activeIdx),
            active_pane = paneId,
        })
        table.insert(panes, {
            id = paneId,
            window = 1,
            tab_id = tabId,
            focused = (i == activeIdx),
            title = title,
        })
    end
    local win = { id = 1, cols = cols, active_pane = 200 + activeIdx, theme = windowTheme }
    return {
        windows = { win },
        tabs = tabs,
        panes = panes,
        active_window = 1,
    }, win
end

local function hasItem(spec, itemName)
    for _, line in ipairs(spec.lines or {}) do
        for _, run in ipairs(line) do
            if run.item == itemName then
                return true
            end
        end
    end
    return false
end

local function visibleTabIds(spec)
    local seen = {}
    local ids = {}
    for _, line in ipairs(spec.lines or {}) do
        for _, run in ipairs(line) do
            local id = run.item and tonumber(string.match(run.item, "^tab:(%d+)$"))
            if id and not seen[id] then
                seen[id] = true
                table.insert(ids, id)
            end
        end
    end
    return ids
end

local function buildBar(term, win, cols, scrollStart, scrollEnd, hovered)
    return topbar.build(
        term,
        win,
        {},
        {},
        hovered,
        nil,
        cols,
        false,
        0,
        0,
        true,
        scrollStart,
        true,
        nil,
        nil,
        scrollEnd
    )
end

-- 1. Regression: equal-width tabs starting at first=1 across a full range of
--    widths, including widths where introducing the left scroll pill (5 cols)
--    makes spanWidth(2, last+1) > tabAvail (e.g. cols=85..89, 100..104).
--    Previously clicking tab_scroll_right snapped first back to 1.
do
    local titles = {}
    for i = 1, 10 do
        titles[i] = "worker-" .. string.format("%02d", i)
    end
    for cols = 80, 140 do
        local term, win = makeTerminal(titles, 1, cols)

        local spec, first, last = buildBar(term, win, cols, nil, nil, nil)
        assertEq(first, 1, "initial first at cols=" .. tostring(cols))
        assertTrue(last < #titles, "tabs must overflow at cols=" .. tostring(cols))
        assertTrue(not hasItem(spec, "tab_scroll_left"), "no left scroll button at start")
        assertTrue(hasItem(spec, "tab_scroll_right"), "right scroll button visible at start")

        local scrollStart = nil
        local steps = 0
        while last < #titles do
            local prevLast = last
            local targetEnd = last + 1
            spec, first, last = buildBar(term, win, cols, scrollStart, targetEnd, nil)
            scrollStart = first
            steps += 1
            assertTrue(last >= targetEnd, "right click must reveal tab " .. tostring(targetEnd) .. " at cols=" .. tostring(cols))
            assertTrue(last > prevLast, "right click must advance last at cols=" .. tostring(cols))
            assertTrue(first > 1, "left scroll button should appear after scrolling right")
            assertTrue(hasItem(spec, "tab_scroll_left"), "left scroll item rendered")

            -- Redraw with hover (scrollEnd = nil, scrollStart = first) must be stable.
            local hoverSpec, hoverFirst, hoverLast = buildBar(term, win, cols, scrollStart, nil, "tab_scroll_right")
            assertEq(hoverFirst, first, "hover redraw keeps first stable")
            assertEq(hoverLast, last, "hover redraw keeps last stable")
            assertEq(#visibleTabIds(hoverSpec), #visibleTabIds(spec), "hover redraw keeps same tab count")
            assertTrue(steps <= #titles, "must reach last tab without looping")
        end
        assertEq(last, #titles, "reached final tab")
        assertTrue(not hasItem(spec, "tab_scroll_right"), "right button disappears at end")

        -- Scroll back left to tab 1.
        local backSteps = 0
        while first > 1 do
            local prevFirst = first
            scrollStart = math.max(1, first - 1)
            spec, first, last = buildBar(term, win, cols, scrollStart, nil, nil)
            scrollStart = first
            backSteps += 1
            assertTrue(first < prevFirst, "left click must decrease first")
            local hoverSpec, hoverFirst, hoverLast = buildBar(term, win, cols, scrollStart, nil, "tab_scroll_left")
            assertEq(hoverFirst, first, "left hover redraw keeps first stable")
            assertEq(hoverLast, last, "left hover redraw keeps last stable")
            assertEq(#visibleTabIds(hoverSpec), #visibleTabIds(spec), "left hover redraw keeps tab count")
            assertTrue(backSteps <= #titles, "must reach first tab without looping")
        end
        assertEq(first, 1, "returned to first tab")
        assertTrue(not hasItem(spec, "tab_scroll_left"), "left button disappears at start")
        assertTrue(hasItem(spec, "tab_scroll_right"), "right button visible again at start")
    end
end

-- 2. Regression: unequal-width tabs where the next hidden tab on the right is
--    much wider than the tab scrolling off the left edge.
do
    local titles = { "a", "b", "c", "d", "very-long-tab-name-here", "e", "f" }
    local term, win = makeTerminal(titles, 1, 86)

    local spec, first, last = buildBar(term, win, 86, nil, nil, nil)
    assertEq(first, 1, "unequal initial first")
    assertTrue(last < 5, "wide tab 5 should start hidden")
    assertTrue(hasItem(spec, "tab_scroll_right"), "unequal right button shown")

    -- Click right until tab 5 is visible; each click must advance last.
    local scrollStart = nil
    while last < #titles do
        local prevLast = last
        spec, first, last = buildBar(term, win, 86, scrollStart, last + 1, nil)
        scrollStart = first
        assertTrue(last > prevLast, "unequal right click must advance past wide tab")
        local _, hFirst, hLast = buildBar(term, win, 86, scrollStart, nil, nil)
        assertEq(hFirst, first, "unequal redraw keeps first")
        assertEq(hLast, last, "unequal redraw keeps last")
    end
    assertEq(last, #titles, "unequal reached final tab")
end

-- 3. Narrow window where even a single tab exceeds tabAvail: right and left
--    scroll still step cleanly through every tab 1..#titles.
do
    local titles = { "alpha-service", "beta-service", "gamma-service", "delta-service" }
    local term, win = makeTerminal(titles, 1, 45)

    local _, first, last = buildBar(term, win, 45, nil, nil, nil)
    assertEq(first, 1, "narrow initial first")
    assertEq(last, 1, "narrow initial last")

    local scrollStart = nil
    for expected = 2, #titles do
        local _, f, l = buildBar(term, win, 45, scrollStart, last + 1, nil)
        assertEq(f, expected, "narrow right scroll first")
        assertEq(l, expected, "narrow right scroll last")
        scrollStart = f
        first, last = f, l
        local _, hf, hl = buildBar(term, win, 45, scrollStart, nil, nil)
        assertEq(hf, expected, "narrow hover first")
        assertEq(hl, expected, "narrow hover last")
    end
    for expected = #titles - 1, 1, -1 do
        scrollStart = math.max(1, first - 1)
        local _, f, l = buildBar(term, win, 45, scrollStart, nil, nil)
        assertEq(f, expected, "narrow left scroll first")
        assertEq(l, expected, "narrow left scroll last")
        scrollStart = f
        first, last = f, l
    end
end

-- 4. Multi-step wheel right clamps cleanly at #tabs and backfills trailing space.
do
    local titles = {}
    for i = 1, 8 do
        titles[i] = "tab-" .. tostring(i)
    end
    local term, win = makeTerminal(titles, 1, 100)
    local _, first, last = buildBar(term, win, 100, nil, nil, nil)
    assertEq(first, 1, "wheel initial first")
    assertTrue(last < 8, "wheel tabs overflow")

    local _, endFirst, endLast = buildBar(term, win, 100, first, last + 50, nil)
    assertEq(endLast, 8, "wheel past end clamps to #tabs")
    assertTrue(endFirst < 8, "wheel at end backfills visible tabs before #tabs")

    -- Widening the window at the right end backfills first all the way to 1.
    local _, wideFirst, wideLast = buildBar(term, win, 300, endFirst, nil, nil)
    assertEq(wideFirst, 1, "widening at end backfills to 1")
    assertEq(wideLast, 8, "widening shows all tabs")
end

-- 5. Mid-strip scrollStart does not jump backward when last < #tabs.
do
    local titles = { "a", "b", "c", "d", "very-wide-tab-blocking-right", "f", "g" }
    local term, win = makeTerminal(titles, 1, 82)
    local _, f1, l1 = buildBar(term, win, 82, 2, nil, nil)
    assertEq(f1, 2, "mid-strip scrollStart=2 must not snap back to 1 when last < #tabs")
    assertTrue(l1 < #titles, "mid-strip last stays before #tabs")
end

-- 6. End-to-end init.luau click and wheel dispatch with tab_scroll_right / tab_scroll_left.
do
    local capturedDock = nil
    local function makeAfterglowStub()
        return {
            timer = function(name, delay, interval)
                return { kind = "timer", name = name, delay = delay, interval = interval }
            end,
            dock = function(_pane, spec)
                if spec and spec.id == "fleet_topbar" then
                    capturedDock = spec
                end
                return { kind = "dock", spec = spec }
            end,
            undock = function()
                return { kind = "undock" }
            end,
            panes = function(terminal, scope, id)
                local res = {}
                for _, p in ipairs(terminal.panes or {}) do
                    if scope == "pane" then
                        if p.id == id then
                            table.insert(res, p)
                        end
                    elseif scope == "window" then
                        if p.window == id then
                            table.insert(res, p)
                        end
                    else
                        table.insert(res, p)
                    end
                end
                return res
            end,
            signal = function()
                return { kind = "signal" }
            end,
            watch_file = function()
                return { kind = "watch_file" }
            end,
            cancel = function()
                return { kind = "cancel" }
            end,
            key_mode = function()
                return { kind = "key_mode" }
            end,
            end_key_mode = function()
                return { kind = "end_key_mode" }
            end,
            exec = function()
                return { kind = "exec" }
            end,
            state_write = function()
                return { kind = "state_write" }
            end,
        }
    end
    _G.afterglow = makeAfterglowStub()
    local script = require("init")

    local titles = {}
    for i = 1, 10 do
        titles[i] = "agent-" .. string.format("%02d", i)
    end
    local term, _ = makeTerminal(titles, 1, 100)
    script.on_load({
        config = {
            sidebar = false,
            inspector = false,
            topbar = true,
            footer = false,
            pane_headers = false,
            git = false,
            ports = false,
            pr_status = false,
            subagent_scan = false,
            dashboard = "tab",
            auto_spawn = false,
            panel_command = {},
            dispatch_command = {},
        },
        terminal = term,
        home = "/tmp",
    })
    assertTrue(capturedDock ~= nil, "on_load renders fleet_topbar")

    local initialTabs = visibleTabIds(capturedDock)
    assertEq(initialTabs[1], 101, "starts on tab 1")
    assertTrue(initialTabs[#initialTabs] < 110, "overflows initially")
    assertTrue(hasItem(capturedDock, "tab_scroll_right"), "right scroll button present initially")

    -- Click right repeatedly until the last tab (110) is visible.
    local prevLastId = initialTabs[#initialTabs]
    local clicks = 0
    while prevLastId < 110 do
        script.on_dock_click({
            dock = "fleet_topbar",
            scope = "window",
            window = 1,
            item = "tab_scroll_right",
            button = "left",
            source = "pointer",
            terminal = term,
        })
        clicks += 1
        local ids = visibleTabIds(capturedDock)
        assertTrue(ids[#ids] > prevLastId, "on_dock_click tab_scroll_right must reveal a new tab")
        prevLastId = ids[#ids]

        -- Hovering onto and off an item must re-render and not snap the bar back.
        local hoverTarget = hasItem(capturedDock, "tab_scroll_right") and "tab_scroll_right" or "new_tab"
        capturedDock = nil
        script.on_dock_hover({
            dock = "fleet_topbar",
            scope = "window",
            window = 1,
            item = hoverTarget,
            terminal = term,
        })
        assertTrue(capturedDock ~= nil, "hover enter must trigger topbar redraw")
        local afterHoverEnter = visibleTabIds(capturedDock)
        assertEq(afterHoverEnter[1], ids[1], "hover enter keeps first tab")
        assertEq(afterHoverEnter[#afterHoverEnter], ids[#ids], "hover enter keeps last tab")

        capturedDock = nil
        script.on_dock_hover({
            dock = "fleet_topbar",
            scope = "window",
            window = 1,
            item = nil,
            terminal = term,
        })
        assertTrue(capturedDock ~= nil, "hover leave must trigger topbar redraw")
        local afterHoverLeave = visibleTabIds(capturedDock)
        assertEq(afterHoverLeave[1], ids[1], "hover leave keeps first tab")
        assertEq(afterHoverLeave[#afterHoverLeave], ids[#ids], "hover leave keeps last tab")
        assertTrue(clicks <= 10, "reaches end in bounded clicks")
    end
    assertEq(prevLastId, 110, "reached tab 10 via right clicks")
    assertTrue(not hasItem(capturedDock, "tab_scroll_right"), "right button gone at end")

    -- Click left back to tab 1.
    local prevFirstId = visibleTabIds(capturedDock)[1]
    local leftClicks = 0
    while prevFirstId > 101 do
        script.on_dock_click({
            dock = "fleet_topbar",
            scope = "window",
            window = 1,
            item = "tab_scroll_left",
            button = "left",
            source = "pointer",
            terminal = term,
        })
        leftClicks += 1
        local ids = visibleTabIds(capturedDock)
        assertTrue(ids[1] < prevFirstId, "on_dock_click tab_scroll_left must decrease first tab")
        prevFirstId = ids[1]
        assertTrue(leftClicks <= 10, "returns to start in bounded clicks")
    end
    assertEq(prevFirstId, 101, "returned to tab 1 via left clicks")

    -- Wheel right advances, wheel left returns.
    local beforeWheelLast = visibleTabIds(capturedDock)[#visibleTabIds(capturedDock)]
    script.on_dock_wheel({
        dock = "fleet_topbar",
        scope = "window",
        window = 1,
        direction = "right",
        steps = 2,
        terminal = term,
    })
    local afterWheelRight = visibleTabIds(capturedDock)
    assertTrue(afterWheelRight[#afterWheelRight] >= beforeWheelLast + 2, "wheel right advances by steps")

    script.on_dock_wheel({
        dock = "fleet_topbar",
        scope = "window",
        window = 1,
        direction = "left",
        steps = 10,
        terminal = term,
    })
    assertEq(visibleTabIds(capturedDock)[1], 101, "wheel left clamps at tab 1")

    -- Switching tabs resets manual scroll so the newly active tab is visible.
    script.on_dock_wheel({
        dock = "fleet_topbar",
        scope = "window",
        window = 1,
        direction = "right",
        steps = 10,
        terminal = term,
    })
    assertTrue(visibleTabIds(capturedDock)[1] > 101, "scrolled away from tab 1 before tab switch")
    capturedDock = nil
    script.on_tab_switch({
        pane = term.panes[1],
        terminal = term,
    })
    assertTrue(capturedDock ~= nil, "on_tab_switch redraws topbar")
    assertEq(visibleTabIds(capturedDock)[1], 101, "on_tab_switch resets manual scroll back to active tab 1")
end

print("LUAU_OK")
"""


class TopbarScrollContractTests(unittest.TestCase):
    def setUp(self):
        self.topbar_src = (ROOT / "topbar.luau").read_text(encoding="utf-8")
        self.init_src = (ROOT / "init.luau").read_text(encoding="utf-8")
        self.deck_src = (ROOT / "deck.luau").read_text(encoding="utf-8")

    def test_topbar_supports_scroll_end_and_only_backfills_at_right_edge(self):
        self.assertIn("scrollEnd: number?", self.topbar_src)
        self.assertIn("if scrollEnd ~= nil and scrollEnd >= 1 then", self.topbar_src)
        self.assertIn("if last == #tabs then", self.topbar_src)
        self.assertRegex(self.topbar_src, r"first,\s*\n\s*last\s*\nend\s*\n\s*return M")

    def test_init_routes_right_scroll_through_tab_scroll_end_and_resets_it(self):
        self.assertIn("ds.tab_last[window.id] = tbLast", self.init_src)
        self.assertIn("ds.tab_scroll_end[window.id] = nil", self.init_src)
        self.assertIn("ds.tab_scroll_end[ev.window] = curLast + 1", self.init_src)
        self.assertIn("ds.tab_scroll_end[ev.window] = curLast + steps", self.init_src)
        # Pane close, pane move, and tab switch must clear both scroll anchors.
        self.assertEqual(self.init_src.count("ds.tab_scroll[ev.pane.window] = nil"), 3)
        self.assertEqual(self.init_src.count("ds.tab_scroll_end[ev.pane.window] = nil"), 3)

    def test_deck_initializes_and_prunes_tab_scroll_end_and_tab_last(self):
        for field in ("tab_scroll_end", "tab_last"):
            self.assertIn(f"{field} = {{}}", self.deck_src)
            self.assertIn(f"for wid in pairs(ds.{field}) do", self.deck_src)

    def test_top_level_local_limits(self):
        for name, src in (("init.luau", self.init_src), ("deck.luau", self.deck_src), ("topbar.luau", self.topbar_src)):
            top_locals = [ln for ln in src.splitlines() if re.match(r"^local\b", ln)]
            self.assertLess(len(top_locals), 180, f"{name} has {len(top_locals)} top-level locals")

    def test_luau_vm_behavior_when_runner_available(self):
        """Executes LUAU_BEHAVIOR_SUITE when LUAU_RUNNER_BIN names a harness with ABI `<pkg_root> <script_path>`."""
        runner = os.environ.get("LUAU_RUNNER_BIN", "").strip()
        if not runner:
            self.skipTest("LUAU_RUNNER_BIN is not set")
        if not (os.path.isfile(runner) and os.access(runner, os.X_OK)):
            self.fail(f"LUAU_RUNNER_BIN is not an executable file: {runner}")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script_path = tmp_path / "run_topbar_scroll.luau"
            script_path.write_text(LUAU_BEHAVIOR_SUITE, encoding="utf-8")
            env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "HOME": str(tmp_path),
                "XDG_CONFIG_HOME": str(tmp_path / "config"),
                "XDG_RUNTIME_DIR": str(tmp_path / "runtime"),
                "XDG_STATE_HOME": str(tmp_path / "state"),
            }
            if os.environ.get("LD_LIBRARY_PATH"):
                env["LD_LIBRARY_PATH"] = os.environ["LD_LIBRARY_PATH"]
            proc = subprocess.run(
                [runner, str(ROOT), str(script_path)],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"Luau runner failed:\nstdout={proc.stdout}\nstderr={proc.stderr}")
            self.assertIn("LUAU_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()

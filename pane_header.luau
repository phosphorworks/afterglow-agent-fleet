-- SPDX-FileCopyrightText: 2026 Phosphor Works Team
-- SPDX-License-Identifier: GPL-3.0-or-later

-- The header of each pane: a pane dock of one row with the agent's state,
-- the call that waits for the user, Git branch, diff stat, PR/CI badge, the
-- progress, the extra fields and the context meter. It also shows on the
-- pane's overview card.
local st = require("state")
local gitMod = require("git")
local T = st.THEME

local M = {}

M.MaxFields = 4
M.FieldCols = 32

-- The extra fields of a pane: the values of its user variables whose name
-- starts with agent_x_, in name order, at most 4, each cut to 32 columns.
function M.fields(meta: st.PaneMeta?): { string }
    local names: { string } = {}
    for name in pairs(meta and meta.vars or {}) do
        if string.sub(name, 1, 8) == "agent_x_" then
            table.insert(names, name)
        end
    end
    table.sort(names)
    local out: { string } = {}
    for _, name in ipairs(names) do
        if #out >= M.MaxFields then
            break
        end
        local value = string.match(st.cleanText((meta :: st.PaneMeta).vars[name]), "^%s*(.-)%s*$") or ""
        if value ~= "" then
            table.insert(out, st.truncate(value, M.FieldCols))
        end
    end
    return out
end

function M.build(
    terminal: any,
    pane: any,
    meta: st.PaneMeta?,
    gitInfo: gitMod.GitInfo?,
    prInfo: gitMod.PrInfo?,
    hoveredItem: string?,
    tick: number,
    requestText: string?
)
    local stateName = st.paneState(pane, meta)
    local palette = st.COLORS[stateName] or st.COLORS.idle
    local icon = st.ICON[stateName] or "○"
    local badge = " " .. icon .. " " .. (st.LABEL[stateName] or "IDLE") .. " "

    local label = st.paneLabel(pane, meta, terminal)
    local branchPart = ""
    local gitBranch = gitInfo and gitInfo.label or nil
    if gitBranch and gitBranch ~= "" then
        branchPart = "  ⎇  " .. gitBranch
        if gitInfo and gitInfo.stat ~= "" then
            branchPart = branchPart .. " (" .. gitInfo.stat .. ")"
        end
    elseif pane.context and pane.context ~= "" then
        branchPart = "  @" .. pane.context
    end
    local activePort = meta and (meta.port ~= "" and meta.port or meta.detected_port) or ""
    if activePort ~= "" then
        branchPart = branchPart .. "  :" .. activePort
    end
    local prTag, prKind = gitMod.prBadge(prInfo)
    if prTag ~= "" then
        branchPart = branchPart .. "  " .. prTag
    elseif meta and meta.pr ~= "" then
        branchPart = branchPart .. "  " .. meta.pr
    end
    if meta and meta.progress ~= "" then
        local step = meta.step ~= "" and (" · " .. st.truncate(meta.step, 32)) or ""
        branchPart = branchPart .. "  [" .. meta.progress .. step .. "]"
    end
    local fields = M.fields(meta)
    if #fields > 0 then
        branchPart = branchPart .. "  " .. table.concat(fields, " · ")
    end
    local activeSubs = st.activeSubagentCount(meta)
    local subBadge = activeSubs > 0 and (" ↳" .. tostring(activeSubs) .. " ") or ""
    local effDetail = st.effectiveDetail(meta)
    local msgPart = effDetail ~= "" and ("  · " .. effDetail) or ""
    local age = (meta and meta.since and stateName ~= "idle") and (st.formatAgeCoarse(tick - meta.since) .. " ") or ""
    -- The used part of the context window: a meter of 5 cells and the percentage.
    local context = meta and meta.context or -1
    local meterText = context >= 0 and (st.meter(context, 5) .. " " .. tostring(context) .. "% ") or ""
    local meterFg = context >= 90 and st.COLORS.error.text or (context >= 70 and st.COLORS.blocked.text or T.accent)

    local rightCols = st.displayWidth(age) + st.displayWidth(meterText) + 11 -- " diff ", " ", " × " and a pad column
    local subBadgeW = subBadge ~= "" and (st.displayWidth(subBadge) + 1) or 0
    local availMid = math.max(6, (pane.cols or 80) - st.displayWidth(badge) - subBadgeW - rightCols - 2)

    -- A call that waits for the user gets the room of the header: the label keeps 12 columns.
    local waits = requestText ~= nil and requestText ~= ""
    local labelText = st.truncate(label, math.min(availMid, waits and 12 or 28))
    local rem = availMid - st.displayWidth(labelText)
    -- The call that waits for the user comes first, so that the width cuts the rest and not the call.
    local detail = branchPart .. msgPart
    if waits then
        -- The header shows one row: a few hundred bytes of the call are more than its width.
        detail = "  ▲ " .. st.cleanText(requestText, 256) .. branchPart
    end
    local detailText = rem > 4 and st.truncate(detail, rem) or ""

    local diffHover = hoveredItem == "diff"
    local closeHover = hoveredItem == "close"
    local detailFg = (prKind == "error" and st.COLORS.error.text) or T.text_muted

    local runs = {
        { text = badge, fg = palette.fg, bg = palette.bg, bold = true, item = "focus" },
        { text = " " .. labelText, fg = pane.focused and T.text_strong or T.text, bg = T.header_bg, bold = pane.focused, item = "focus" },
    }
    if subBadge ~= "" then
        table.insert(runs, { text = " ", bg = T.header_bg, item = "focus" })
        table.insert(runs, { text = subBadge, fg = T.mux_fg, bg = T.mux_bg, bold = true, item = "focus" })
    end
    if detailText ~= "" then
        -- The header draws the call of a request. Assistive technology gets no text of a request: a program on
        -- the accessibility bus of the session reads the names of every dock. It gets the branch and the fields.
        table.insert(runs, {
            text = detailText,
            fg = waits and st.COLORS.blocked.text or detailFg,
            bg = T.header_bg,
            item = "focus",
            accessible_text = waits and ("  ▲ a request waits" .. branchPart) or nil,
        })
    end
    table.insert(runs, { spacer = true, bg = T.header_bg, item = "focus" })
    if meterText ~= "" then
        table.insert(runs, { text = meterText, fg = meterFg, bg = T.header_bg, item = "focus" })
    end

    if age ~= "" then
        table.insert(runs, { text = age, fg = T.text_muted, bg = T.header_bg, item = "focus" })
    end
    table.insert(runs, {
        text = " diff ",
        fg = diffHover and T.text_strong or T.text_muted,
        bg = diffHover and T.hover_bg or T.surface,
        item = "diff",
    })
    table.insert(runs, { text = " ", bg = T.header_bg })
    table.insert(runs, {
        text = " × ",
        fg = closeHover and T.danger_fg or T.text_subtle,
        bg = closeHover and T.danger_bg or T.header_bg,
        item = "close",
    })

    return {
        id = "fleet_pane",
        edge = "top",
        size = 1,
        scope = "pane",
        fill = T.header_bg,
        lines = { runs },
    }
end

return M

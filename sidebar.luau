-- SPDX-FileCopyrightText: 2026 Phosphor Works Team
-- SPDX-License-Identifier: GPL-3.0-or-later

-- The sidebar: a window dock at the left edge with pinned Needs Attention,
-- the sections of the commands of the user, panes and worktrees grouped by
-- Repo -> Worktree/Branch (or flat Window view), and detached mux sessions.
local st = require("state")
local gitMod = require("git")
local extMod = require("external")
local wtMod = require("worktree")
local T = st.THEME

local M = {}

-- Below the limits of a dock (MaxDockAreaRuns and MaxDockText in ScriptHost),
-- with room for the lines that pad the visible rows.
local MaxRuns = 960
local MaxBytes = 15000

export type SidebarRefs = {
    worktrees: { [number]: { path: string, branch: string, repo_root: string, is_main: boolean, pane_id: number? } },
    repos: { [number]: { repo_root: string, repo_name: string, sample_cwd: string } },
}

local function lineCost(runs: { any }): (number, number)
    local bytes = 0
    for _, run in ipairs(runs) do
        bytes += #(run.text or "") + #(run.item or "") + #(run.accessible_text or "")
    end
    return #runs, bytes
end

local activeBorderHover: boolean = false

-- The border between the sidebar and the panes, one column wide. Dragging it
-- resizes the left rail live (24-64 cols).
local function withBorder(runs: { any }, borderChar: string?): { any }
    table.insert(runs, {
        text = borderChar or "│",
        fg = activeBorderHover and T.accent or T.border,
        bg = T.sidebar_bg,
        bold = activeBorderHover,
        item = "sidebar_resize",
    })
    return runs
end

-- Wraps plain text into at most @p maxLines lines of width @p maxW without
-- cutting words abruptly when a clean break exists.
local function wrapLines(text: string, maxW: number, maxLines: number): { string }
    local w = math.max(4, maxW)
    if st.displayWidth(text) <= w or maxLines <= 1 then
        return { st.truncate(text, w) }
    end
    local out: { string } = {}
    local rest = text
    while #out < maxLines - 1 and st.displayWidth(rest) > w do
        -- Find last space within w columns.
        local cut = nil
        local acc = 0
        local bytePos = 1
        for p, cp in utf8.codes(rest) do
            local ch = utf8.char(cp)
            local cw = st.displayWidth(ch)
            if acc + cw > w then
                break
            end
            acc += cw
            bytePos = p + #ch
            if ch == " " then
                cut = p
            end
        end
        if cut and cut > 1 then
            local head = string.match(string.sub(rest, 1, cut - 1), "^(.-)%s*$") or ""
            table.insert(out, head)
            rest = string.match(string.sub(rest, cut + 1), "^%s*(.-)$") or ""
        else
            table.insert(out, string.sub(rest, 1, math.max(1, bytePos - 1)))
            rest = string.sub(rest, math.max(2, bytePos))
        end
        if rest == "" then
            break
        end
    end
    if rest ~= "" then
        table.insert(out, st.truncate(rest, w))
    end
    return out
end

local function ruleLine(innerW: number)
    return withBorder({ { text = string.rep("─", math.max(1, innerW)), fg = T.rule, bg = T.sidebar_bg } }, "┤")
end

local function blankLine()
    return withBorder({ { spacer = true, bg = T.sidebar_bg } })
end

local function sectionHeader(title: string, count: number, color: string)
    return withBorder({
        { text = " " .. title .. " ", fg = color, bg = T.sidebar_bg, bold = true },
        { text = tostring(count), fg = T.text_subtle, bg = T.sidebar_bg },
        { spacer = true, bg = T.sidebar_bg },
    })
end

local function cleanPath(p: string?): string
    return wtMod.normalizePath(p)
end

-- What a section needs to know of the panes that its rows link: the pane
-- and its state, and the text of the first open request of a pane.
export type SectionContext = {
    -- The window of the sidebar: its focused pane has the focused row.
    window: number,
    linked: (row: extMod.Row) -> (any?, st.PaneMeta?),
    request: (paneId: number) -> string?,
}

local function meterColor(percent: number): string
    return percent >= 90 and st.COLORS.error.text or (percent >= 70 and st.COLORS.blocked.text or T.accent)
end

-- The runs of a meter line, "LABEL ███░░ N%", in @p width columns: the
-- meter has 3 to 10 cells.
local function meterLine(label: string, percent: number, width: number): { any }
    local cells = math.clamp(width - st.displayWidth(label) - 1 - 1 - #tostring(percent) - 1, 3, 10)
    return {
        { text = label .. " ", fg = T.text_muted },
        { text = st.meter(percent, cells) .. " ", fg = meterColor(percent) },
        { text = tostring(percent) .. "%", fg = meterColor(percent) },
    }
end

-- The lines of one row of a section: its title, meter, lines, the details
-- of its linked pane, its actions and its footer. Each line has a stripe in
-- the color of the state at the left, and the row of the focused pane has
-- the background of a focused row.
local function sectionRow(
    pushBody: ({ any }) -> (),
    section: extMod.Source,
    ri: number,
    row: extMod.Row,
    innerW: number,
    hoveredItem: string?,
    ctx: SectionContext?
)
    local item = row.pane_var and string.format("sec_focus:%d:%s:%d", section.generation, section.id, ri) or nil
    local pane, meta = nil, nil
    if ctx and row.pane_var then
        pane, meta = ctx.linked(row)
    end
    local hover = item ~= nil and hoveredItem == item
    local focused = pane ~= nil and ctx ~= nil and pane.focused == true and pane.window == ctx.window
    local bg = hover and T.hover_bg or (focused and T.focused_bg or T.sidebar_bg)
    local palette = row.state and st.COLORS[row.state] or nil
    local stripeFg = palette and palette.text or extMod.toneColor(section.tone, T.border)
    local function line(runs: { any }, lineItem: string?)
        local out = { { text = " ▎", fg = stripeFg, bg = bg, item = lineItem or item } }
        for _, run in ipairs(runs) do
            run.bg = run.bg or bg
            if run.item == nil then
                run.item = lineItem or item
            end
            table.insert(out, run)
        end
        table.insert(out, { spacer = true, bg = bg, item = lineItem or item })
        pushBody(withBorder(out))
    end
    local inlineMeter = row.meter ~= nil and row.meter_label == nil
    local meterText = inlineMeter and (st.meter(row.meter :: number, 5) .. " " .. tostring(row.meter) .. "% ") or ""
    local badgeText = (not inlineMeter and row.badge) and (row.badge .. " ") or ""
    local rightW = st.displayWidth(meterText) + st.displayWidth(badgeText)
    local icon = row.icon or (row.state and st.ICON[row.state]) or "·"
    local iconFg = palette and palette.text or extMod.toneColor(section.tone, T.text_subtle)
    local titleFg = hover and T.text_strong or T.text
    local title = { { text = icon .. " ", fg = iconFg, bold = true } }
    for _, run in ipairs(extMod.spanRuns(row.title, row.title_spans, math.max(4, innerW - 5 - rightW), titleFg, bg, item, true)) do
        table.insert(title, run)
    end
    table.insert(title, { spacer = true, bg = bg, item = item })
    if meterText ~= "" then
        table.insert(title, { text = meterText, fg = meterColor(row.meter :: number) })
    elseif badgeText ~= "" then
        table.insert(title, { text = badgeText, fg = palette and palette.text or T.accent })
    end
    -- The spacer is in the title already: the line adds no second one at its end.
    local out = { { text = " ▎", fg = stripeFg, bg = bg, item = item } }
    for _, run in ipairs(title) do
        run.bg = run.bg or bg
        run.item = run.item or item
        table.insert(out, run)
    end
    pushBody(withBorder(out))

    local indent = "  "
    if row.meter and row.meter_label then
        local runs = meterLine(row.meter_label, row.meter :: number, innerW - 5)
        table.insert(runs, 1, { text = indent, fg = T.text_muted })
        line(runs)
    end
    for li, text in ipairs(row.lines) do
        local spans = row.line_spans[li]
        local availW = math.max(4, innerW - 5)
        if spans then
            local runs = { { text = indent, fg = T.text_muted } }
            for _, run in ipairs(extMod.spanRuns(text, spans, availW, T.text_muted, bg, item)) do
                table.insert(runs, run)
            end
            line(runs)
        else
            for _, wrapped in ipairs(wrapLines(text, availW, 2)) do
                line({ { text = indent .. wrapped, fg = T.text_muted } })
            end
        end
    end
    if row.pane_details and pane and meta then
        if row.meter == nil and meta.context >= 0 then
            local runs = meterLine("context", meta.context, innerW - 5)
            table.insert(runs, 1, { text = indent, fg = T.text_muted })
            line(runs)
        end
        local asks = ctx and ctx.request(pane.id) or nil
        -- The text of a request is for the eyes of the user only: assistive technology gets that a request waits.
        local spoken = asks and "▲ a request waits" or nil
        if not asks and st.effectiveState(meta) == "blocked" and meta.text ~= "" then
            asks = meta.text
        end
        if asks then
            line({
                { text = indent, fg = T.text_muted },
                { text = st.truncate("▲ asks: " .. asks, math.max(4, innerW - 5)), fg = st.COLORS.blocked.text, accessible_text = spoken },
            })
        end
        local shown = 0
        for _, id in ipairs(meta.subagent_order) do
            local sa = meta.subagents[id]
            if sa and shown < 4 then
                shown += 1
                local saPalette = st.COLORS[sa.state] or st.COLORS.idle
                line({
                    { text = indent .. "  └ ", fg = T.text_subtle },
                    { text = (st.ICON[sa.state] or "○") .. " ", fg = saPalette.text },
                    { text = st.truncate(sa.name, math.max(4, innerW - 11)), fg = T.text_muted },
                })
            end
        end
    end
    if #row.actions > 0 then
        if row.layout == "options" then
            for ai, action in ipairs(row.actions) do
                local actItem = string.format("sec_act:%d:%s:%d:%d", section.generation, section.id, ri, ai)
                local actHover = hoveredItem == actItem
                local label = " " .. st.truncate(action.title, math.max(4, innerW - 8)) .. " "
                line({
                    { text = indent, fg = T.text_muted },
                    { text = label, fg = actHover and T.text_strong or T.text, bg = actHover and T.hover_bg or T.surface, item = actItem },
                }, actItem)
            end
        else
            local runs = { { text = indent, fg = T.text_muted } }
            local used = 4
            for ai, action in ipairs(row.actions) do
                local label = " " .. action.title .. " "
                if ai == 1 then
                    -- The first action always shows: a narrow sidebar cuts its title.
                    label = " " .. st.truncate(action.title, math.max(1, innerW - used - 3)) .. " "
                elseif used + st.displayWidth(label) + 1 > innerW then
                    break
                end
                used += st.displayWidth(label) + 1
                local actItem = string.format("sec_act:%d:%s:%d:%d", section.generation, section.id, ri, ai)
                local actHover = hoveredItem == actItem
                table.insert(runs, { text = label, fg = actHover and T.text_strong or T.accent, bg = actHover and T.hover_bg or T.accent_bg, bold = actHover, item = actItem })
                table.insert(runs, { text = " ", item = false })
            end
            for _, run in ipairs(runs) do
                if run.item == false then
                    run.item = nil
                    run.bg = bg
                end
            end
            -- The gaps between the actions run no action.
            local out2 = { { text = " ▎", fg = stripeFg, bg = bg } }
            for _, run in ipairs(runs) do
                run.bg = run.bg or bg
                table.insert(out2, run)
            end
            table.insert(out2, { spacer = true, bg = bg })
            pushBody(withBorder(out2))
        end
    end
    if row.footer then
        line({ { text = indent .. st.truncate(row.footer, math.max(4, innerW - 5)), fg = T.text_subtle, italic = true } })
    end
end

-- The sections of the `sections` option: a header with the count and the
-- subtitle of the command, then the rows of the command. An item names the
-- rows that it was drawn from.
local function pushSections(pushBody: ({ any }) -> (), sections: { extMod.Source }, innerW: number, hoveredItem: string?, ctx: SectionContext?)
    for _, section in ipairs(sections) do
        if #section.rows == 0 and section.ran and section.hide_when_empty ~= false then
            continue
        end
        local color = extMod.toneColor(section.tone, T.accent)
        local header = sectionHeader(st.truncate(section.title, math.max(4, innerW - 6)), #section.rows, color)
        if section.subtitle then
            local room = math.max(0, innerW - st.displayWidth(section.title) - #tostring(#section.rows) - 3)
            if room >= 6 then
                -- Before the spacer and the border of the header.
                table.insert(header, 3, { text = st.truncate(" · " .. section.subtitle, room), fg = T.text_muted, bg = T.sidebar_bg })
            end
        end
        pushBody(header)
        if #section.rows == 0 then
            pushBody(withBorder({
                { text = section.ran and "  (no rows)" or "  …", fg = T.text_subtle, bg = T.sidebar_bg, italic = true },
                { spacer = true, bg = T.sidebar_bg },
            }))
        end
        for ri, row in ipairs(section.rows) do
            sectionRow(pushBody, section, ri, row, innerW, hoveredItem, ctx)
        end
        pushBody(blankLine())
    end
end

local function lookupPr(prCache: { [string]: gitMod.PrInfo }?, gitInfo: gitMod.GitInfo?): gitMod.PrInfo?
    if not prCache or not gitInfo or not gitInfo.is_repo or gitInfo.label == "" then
        return nil
    end
    return prCache[gitInfo.repo_root .. "|" .. gitInfo.label]
end

local function paneRow(
    terminal: any,
    pane: any,
    meta: st.PaneMeta?,
    innerW: number,
    hoveredItem: string?,
    gitInfo: gitMod.GitInfo?,
    prInfo: gitMod.PrInfo?,
    tick: number,
    inAttention: boolean,
    indent: string?
): { any }
    local stateName = st.paneState(pane, meta)
    local palette = st.COLORS[stateName] or st.COLORS.idle
    local item = "pane:" .. tostring(pane.id)
    local isHovered = hoveredItem == item
    local isFocused = pane.focused
    local padLeft = indent or ""
    local padW = st.displayWidth(padLeft)

    local icon = st.ICON[stateName] or "○"
    local label = st.paneLabel(pane, meta, terminal)
    local age = meta and meta.since and st.formatAgeCoarse(tick - meta.since) or ""

    local activeSubs = st.activeSubagentCount(meta)
    local visSubs = st.visibleSubagents(meta)

    local badgeText = ""
    local badgeFg: string = T.text_subtle
    local badgeBg: string? = nil
    if stateName == "blocked" then
        badgeText = " input "
        badgeFg = palette.fg
        badgeBg = palette.bg
    elseif stateName == "error" then
        badgeText = " err "
        badgeFg = palette.fg
        badgeBg = palette.bg
    elseif activeSubs > 0 then
        badgeText = " ↳" .. tostring(activeSubs) .. " "
        badgeFg = T.mux_fg
        badgeBg = T.mux_bg
    elseif meta and meta.progress ~= "" then
        badgeText = " " .. meta.progress .. " "
        badgeFg = T.accent
        badgeBg = T.accent_bg
    elseif age ~= "" and stateName ~= "idle" then
        badgeText = age .. " "
        badgeFg = T.text_subtle
    end

    local rowBg = isHovered and T.hover_bg or (isFocused and T.focused_bg or T.sidebar_bg)
    local textFg = (isHovered or isFocused) and T.text_strong or (inAttention and T.text_strong or T.text)
    local railChar = isFocused and "▎" or " "
    local railFg = isFocused and (inAttention and palette.text or T.accent) or T.sidebar_bg

    local badgeW = st.displayWidth(badgeText)
    local avail = math.max(4, innerW - 4 - padW - (badgeW > 0 and (badgeW + 2) or 1))
    local shortLabel = st.truncate(label, avail)

    local line = {
        { text = railChar .. " " .. padLeft, fg = railFg, bg = rowBg, item = item },
        { text = icon .. " ", fg = palette.text, bg = rowBg, bold = true, item = item },
        { text = shortLabel, fg = textFg, bg = rowBg, bold = isFocused or inAttention, item = item },
        { spacer = true, bg = rowBg, item = item },
    }
    if badgeText ~= "" then
        table.insert(line, {
            text = badgeText,
            fg = badgeFg,
            bg = isHovered and rowBg or (badgeBg or rowBg),
            bold = stateName == "blocked" or stateName == "error",
            item = item,
        })
        table.insert(line, { text = " ", bg = rowBg, item = item })
    end
    withBorder(line)

    -- The detail row
    local sub = nil
    local leftDetail = ""
    local effDetail = st.effectiveDetail(meta, #visSubs > 0)
    if effDetail ~= "" then
        leftDetail = effDetail
    elseif padW == 0 and gitInfo and gitInfo.label and gitInfo.label ~= "" then
        leftDetail = "⎇  " .. gitInfo.label
    elseif pane.context and pane.context ~= "" then
        leftDetail = "@" .. pane.context
    elseif padW == 0 and pane.cwd and pane.cwd ~= "" then
        leftDetail = st.basename(pane.cwd)
    end

    local activePort = meta and (meta.port ~= "" and meta.port or meta.detected_port) or ""
    local rightMeta = ""
    local rightFg = T.text_subtle
    local gitIns: string? = nil
    local gitDel: string? = nil
    local prTag, prKind = gitMod.prBadge(prInfo)
    if prTag ~= "" and padW == 0 then
        rightMeta = prTag
        rightFg = (st.COLORS[prKind] and st.COLORS[prKind].text) or st.COLORS.done.text
    elseif meta and meta.pr ~= "" then
        rightMeta = meta.pr
        rightFg = st.COLORS.done.text
    elseif activePort ~= "" then
        rightMeta = ":" .. activePort
        rightFg = T.accent
    elseif padW == 0 and gitInfo and gitInfo.stat and gitInfo.stat ~= "" then
        rightMeta = gitInfo.stat
        gitIns = string.match(gitInfo.stat, "(%+%d+)")
        gitDel = string.match(gitInfo.stat, "(%-%d+)")
        rightFg = T.text_muted
    end

    if leftDetail ~= "" or rightMeta ~= "" then
        local rightW = st.displayWidth(rightMeta)
        local maxLeft = math.max(4, innerW - 4 - padW - (rightW > 0 and (rightW + 2) or 1))
        local subRail = isFocused and "▎" or " "
        local subRailFg = isFocused and T.accent_dim or T.sidebar_bg
        sub = {
            { text = subRail, fg = subRailFg, bg = rowBg, item = item },
            { text = "   " .. padLeft .. st.truncate(leftDetail, maxLeft), fg = isHovered and T.text or T.text_muted, bg = rowBg, item = item },
            { spacer = true, bg = rowBg, item = item },
        }
        if gitIns or gitDel then
            if gitIns then
                table.insert(sub, { text = gitIns .. " ", fg = st.COLORS.done.text, bg = rowBg, item = item })
            end
            if gitDel then
                table.insert(sub, { text = gitDel .. " ", fg = st.COLORS.error.text, bg = rowBg, item = item })
            end
        elseif rightMeta ~= "" then
            table.insert(sub, {
                text = rightMeta .. " ",
                fg = rightFg,
                bg = rowBg,
                item = item,
            })
        end
        withBorder(sub)
    end

    -- The subagents as a tree under their pane, at most 8 rows
    local subagentRows = {}
    if #visSubs > 0 then
        local maxRows = 8
        local overflow = #visSubs > maxRows and (#visSubs - (maxRows - 1)) or 0
        local showCount = overflow > 0 and (maxRows - 1) or #visSubs
        local subRail = isFocused and "▎" or " "
        local subRailFg = isFocused and T.accent_dim or T.sidebar_bg

        for idx = 1, showCount do
            local sa = visSubs[idx]
            local saItem = "sub:" .. tostring(pane.id) .. ":" .. tostring(sa.handle)
            local saHover = hoveredItem == saItem
            local saBg = saHover and T.hover_bg or (isFocused and T.focused_bg or T.sidebar_bg)
            local saPalette = st.COLORS[sa.state] or st.COLORS.idle
            local saIcon = st.ICON[sa.state] or "○"
            local isLast = (idx == showCount) and (overflow == 0)
            local branch = isLast and "└─ " or "├─ "

            local saBadge = ""
            local saBadgeFg = T.text_subtle
            local saBadgeBg: string? = nil
            if sa.state == "blocked" then
                saBadge = " input "
                saBadgeFg = saPalette.fg
                saBadgeBg = saPalette.bg
            elseif sa.state == "error" then
                saBadge = " err "
                saBadgeFg = saPalette.fg
                saBadgeBg = saPalette.bg
            elseif sa.state == "done" then
                saBadge = " ok "
                saBadgeFg = saPalette.text
            else
                saBadge = ((sa.age_label and sa.age_label ~= "") and sa.age_label or st.formatAgeCoarse(tick - sa.since)) .. " "
            end

            local saBadgeW = st.displayWidth(saBadge)
            local saNameMax = math.max(4, innerW - 8 - padW - (saBadgeW > 0 and (saBadgeW + 2) or 1))
            local saNameFg = (saHover or sa.state == "blocked" or sa.state == "error") and T.text_strong
                or (sa.state == "done" and T.text_muted or T.text)

            local sline = {
                { text = subRail .. "  " .. padLeft, fg = subRailFg, bg = saBg, item = saItem },
                { text = branch, fg = T.text_subtle, bg = saBg, item = saItem },
                { text = saIcon .. " ", fg = saPalette.text, bg = saBg, bold = sa.state == "blocked" or sa.state == "error", item = saItem },
                { text = st.truncate(sa.name, saNameMax), fg = saNameFg, bg = saBg, bold = sa.state == "blocked" or sa.state == "error", item = saItem },
                { spacer = true, bg = saBg, item = saItem },
            }
            if saBadge ~= "" then
                table.insert(sline, {
                    text = saBadge,
                    fg = saBadgeFg,
                    bg = saHover and saBg or (saBadgeBg or saBg),
                    bold = sa.state == "blocked" or sa.state == "error",
                    item = saItem,
                })
                table.insert(sline, { text = " ", bg = saBg, item = saItem })
            end
            withBorder(sline)
            table.insert(subagentRows, sline)
        end

        if overflow > 0 then
            local moreLine = withBorder({
                { text = subRail .. "  " .. padLeft .. "└─ ", fg = T.text_subtle, bg = rowBg, item = item },
                { text = string.format("+%d more subagents", overflow), fg = T.mux_fg, bg = rowBg, italic = true, item = item },
                { spacer = true, bg = rowBg, item = item },
            })
            table.insert(subagentRows, moreLine)
        end
    end

    return { primary = line, secondary = sub, subagents = subagentRows }
end

local function pushPaneRow(pushBody: (any) -> (), row: any)
    pushBody(row.primary)
    if row.secondary then
        pushBody(row.secondary)
    end
    for _, sline in ipairs(row.subagents or {}) do
        pushBody(sline)
    end
end

-- Groups panes by Repo -> Worktree/Branch (Orca style), also surfacing idle
-- linked worktrees discovered by git_probe so the user can jump or spawn in one click.
local function buildWorktreeSections(
    pushBody: (any) -> (),
    terminal: any,
    window: any,
    panesMeta: { [number]: st.PaneMeta },
    gitCache: { [string]: gitMod.GitInfo },
    prCache: { [string]: gitMod.PrInfo }?,
    excludeIds: { [number]: boolean },
    dashboardIds: { [number]: boolean }?,
    innerW: number,
    hoveredItem: string?,
    tick: number,
    refs: SidebarRefs
): boolean
    type WtGroup = {
        path: string,
        branch: string,
        is_main: boolean,
        panes: { any },
        occupied_pane: any?,
        git: gitMod.GitInfo?,
        has_focused: boolean,
    }
    type RepoGroup = {
        repo_root: string,
        repo_name: string,
        sample_cwd: string,
        has_focused: boolean,
        wt_map: { [string]: WtGroup },
        wt_order: { string },
    }

    local repoMap: { [string]: RepoGroup } = {}
    local repoOrder: { string } = {}
    local nonGitPanes: { any } = {}
    local seenPane: { [number]: boolean } = {}
    local anyRepo = false

    local function ensureRepo(root: string, name: string, sampleCwd: string): RepoGroup
        local key = cleanPath(root)
        local g = repoMap[key]
        if not g then
            g = {
                repo_root = key,
                repo_name = name ~= "" and name or st.basename(key),
                sample_cwd = sampleCwd,
                has_focused = false,
                wt_map = {},
                wt_order = {},
            }
            repoMap[key] = g
            table.insert(repoOrder, key)
        end
        return g
    end

    local function ensureWt(repo: RepoGroup, wtPath: string, branch: string, isMain: boolean): WtGroup
        local key = cleanPath(wtPath)
        local w = repo.wt_map[key]
        if not w then
            w = {
                path = key,
                branch = branch,
                is_main = isMain,
                panes = {},
                occupied_pane = nil,
                git = gitMod.lookupByCwd(gitCache, key),
                has_focused = false,
            }
            repo.wt_map[key] = w
            table.insert(repo.wt_order, key)
        else
            if branch ~= "" and w.branch == "" then
                w.branch = branch
            end
            if isMain then
                w.is_main = true
            end
        end
        return w
    end

    -- First register every repo and worktree known from live panes that are not
    -- already shown in NEEDS ATTENTION, a provider section (e.g. BOTS), or a dashboard tab.
    for _, pane in ipairs(terminal.panes or {}) do
        if seenPane[pane.id] or excludeIds[pane.id] then
            continue
        end
        seenPane[pane.id] = true
        local g = gitMod.lookupByCwd(gitCache, pane.cwd)
        if g and g.is_repo and g.repo_root ~= "" then
            anyRepo = true
            local sampleCwd = g.wt_root ~= "" and g.wt_root or pane.cwd
            local repo = ensureRepo(g.repo_root, g.repo_name, sampleCwd)
            local wtKey = cleanPath(g.wt_root ~= "" and g.wt_root or pane.cwd)
            local wt = ensureWt(repo, wtKey, g.label, wtKey == cleanPath(g.repo_root))
            wt.git = g
            if pane.focused and pane.window == window.id then
                repo.has_focused = true
                wt.has_focused = true
            end
            table.insert(wt.panes, pane)
            -- Also register sibling worktrees reported by git worktree list.
            for _, wInfo in ipairs(g.worktrees or {}) do
                if not wInfo.bare and wInfo.path ~= "" then
                    ensureWt(repo, wInfo.path, wInfo.branch, wInfo.is_main)
                end
            end
        else
            table.insert(nonGitPanes, pane)
        end
    end

    -- Also register repos, worktrees, and sibling worktrees for panes shown in
    -- NEEDS ATTENTION or provider sections (never dashboard tabs) BEFORE the
    -- empty-repo check, so their repo/worktree stays visible and occupied instead
    -- of dropping worktree mode or showing falsely "idle".
    for _, pane in ipairs(terminal.panes or {}) do
        if excludeIds[pane.id] and not (dashboardIds and dashboardIds[pane.id]) then
            local g = gitMod.lookupByCwd(gitCache, pane.cwd)
            if g and g.is_repo and g.repo_root ~= "" then
                anyRepo = true
                local sampleCwd = g.wt_root ~= "" and g.wt_root or pane.cwd
                local repo = ensureRepo(g.repo_root, g.repo_name, sampleCwd)
                local wtKey = cleanPath(g.wt_root ~= "" and g.wt_root or pane.cwd)
                local wt = ensureWt(repo, wtKey, g.label, wtKey == cleanPath(g.repo_root))
                wt.git = wt.git or g
                local isFocused = pane.focused and pane.window == window.id
                if #wt.panes == 0 and (not wt.occupied_pane or isFocused) then
                    wt.occupied_pane = pane
                end
                if isFocused then
                    repo.has_focused = true
                    wt.has_focused = true
                end
                for _, wInfo in ipairs(g.worktrees or {}) do
                    if not wInfo.bare and wInfo.path ~= "" then
                        ensureWt(repo, wInfo.path, wInfo.branch, wInfo.is_main)
                    end
                end
            end
        end
    end

    if not anyRepo then
        return false
    end

    -- Sort repos stably: focused repo first, then alphabetically, then repo_root tie-breaker.
    table.sort(repoOrder, function(a, b)
        local ra, rb = repoMap[a], repoMap[b]
        if ra.has_focused ~= rb.has_focused then
            return ra.has_focused
        end
        local na, nb = string.lower(ra.repo_name), string.lower(rb.repo_name)
        if na ~= nb then
            return na < nb
        end
        return a < b
    end)

    local nextWtHandle = 1
    local nextRepoHandle = 1
    local renderedRepos = 0

    for _, rKey in ipairs(repoOrder) do
        local repo = repoMap[rKey]
        if #repo.wt_order == 0 then
            continue
        end
        renderedRepos += 1
        if renderedRepos > 1 then
            pushBody(blankLine())
        end
        local rh = nextRepoHandle
        nextRepoHandle += 1
        refs.repos[rh] = { repo_root = repo.repo_root, repo_name = repo.repo_name, sample_cwd = repo.sample_cwd }
        local addItem = "repo_wt:" .. tostring(rh)
        local addHover = hoveredItem == addItem
        local wtCount = #repo.wt_order
        local repoMax = math.max(6, innerW - 9 - #tostring(wtCount))
        pushBody(withBorder({
            { text = " ▾ " .. st.truncate(repo.repo_name, repoMax) .. " ", fg = T.accent, bg = T.sidebar_bg, bold = true },
            { text = tostring(wtCount), fg = T.text_subtle, bg = T.sidebar_bg },
            { spacer = true, bg = T.sidebar_bg },
            { text = " + ", fg = addHover and T.text_strong or T.text_muted, bg = addHover and T.hover_bg or T.surface, bold = true, item = addItem },
            { text = " ", bg = T.sidebar_bg },
        }))

        -- Sort worktrees stably: focused first, active panes, occupied in another section, main, branch, path.
        table.sort(repo.wt_order, function(a, b)
            local wa, wb = repo.wt_map[a], repo.wt_map[b]
            if wa.has_focused ~= wb.has_focused then
                return wa.has_focused
            end
            local actA, actB = #wa.panes > 0, #wb.panes > 0
            if actA ~= actB then
                return actA
            end
            local occA, occB = wa.occupied_pane ~= nil, wb.occupied_pane ~= nil
            if occA ~= occB then
                return occA
            end
            if wa.is_main ~= wb.is_main then
                return wa.is_main
            end
            local ba, bb = string.lower(wa.branch), string.lower(wb.branch)
            if ba ~= bb then
                return ba < bb
            end
            return a < b
        end)

        for _, wKey in ipairs(repo.wt_order) do
            local wt = repo.wt_map[wKey]
            table.sort(wt.panes, function(a, b)
                local fa = a.focused == true and a.window == window.id
                local fb = b.focused == true and b.window == window.id
                if fa ~= fb then
                    return fa
                end
                local pa = st.PRIORITY[st.paneState(a, panesMeta[a.id])] or 0
                local pb = st.PRIORITY[st.paneState(b, panesMeta[b.id])] or 0
                if pa ~= pb then
                    return pa > pb
                end
                return a.id < b.id
            end)
            local wh = nextWtHandle
            nextWtHandle += 1
            local primaryPane = wt.panes[1] or wt.occupied_pane
            local hasPane = #wt.panes > 0 or wt.occupied_pane ~= nil
            refs.worktrees[wh] = {
                path = wt.path,
                branch = wt.branch,
                repo_root = repo.repo_root,
                is_main = wt.is_main,
                pane_id = primaryPane and primaryPane.id or nil,
            }
            local wtItem = "wt:" .. tostring(wh)
            local wtHover = hoveredItem == wtItem
            local wtBg = wtHover and T.hover_bg or (wt.has_focused and T.surface or T.sidebar_bg)

            local prInfo = lookupPr(prCache, wt.git)
            local prTag, prKind = gitMod.prBadge(prInfo)
            local statStr = (wt.git and wt.git.stat) or ""
            local rightText = ""
            local rightFg = T.text_subtle
            local insPart: string? = nil
            local delPart: string? = nil
            if prTag ~= "" then
                rightText = prTag
                rightFg = (st.COLORS[prKind] and st.COLORS[prKind].text) or st.COLORS.done.text
            elseif statStr ~= "" then
                rightText = statStr
                insPart = string.match(statStr, "(%+%d+)")
                delPart = string.match(statStr, "(%-%d+)")
            elseif #wt.panes == 0 and wt.occupied_pane ~= nil then
                rightText = "active"
                rightFg = T.accent
            elseif #wt.panes == 0 then
                rightText = wt.is_main and "main" or "idle"
            elseif wt.is_main then
                rightText = "main"
            end

            local rightW = st.displayWidth(rightText)
            local brIcon = hasPane and "⎇ " or "◇ "
            local brIconFg = hasPane and T.accent or T.text_subtle
            local brFg = wtHover and T.text_strong or (hasPane and T.text or T.text_muted)
            local brMax = math.max(4, innerW - 5 - (rightW > 0 and (rightW + 2) or 1))
            local brLine = {
                { text = "  ", bg = wtBg, item = wtItem },
                { text = brIcon, fg = brIconFg, bg = wtBg, bold = hasPane, item = wtItem },
                { text = st.truncate(wt.branch ~= "" and wt.branch or st.basename(wt.path), brMax), fg = brFg, bg = wtBg, bold = wt.has_focused, item = wtItem },
                { spacer = true, bg = wtBg, item = wtItem },
            }
            if insPart or delPart then
                if insPart then
                    table.insert(brLine, { text = insPart .. " ", fg = st.COLORS.done.text, bg = wtBg, item = wtItem })
                end
                if delPart then
                    table.insert(brLine, { text = delPart .. " ", fg = st.COLORS.error.text, bg = wtBg, item = wtItem })
                end
            elseif rightText ~= "" then
                table.insert(brLine, { text = rightText .. " ", fg = rightFg, bg = wtBg, item = wtItem })
            end
            withBorder(brLine)
            pushBody(brLine)

            for _, pane in ipairs(wt.panes) do
                local row = paneRow(terminal, pane, panesMeta[pane.id], innerW, hoveredItem, wt.git, prInfo, tick, false, "  ")
                pushPaneRow(pushBody, row)
            end
        end
    end

    if renderedRepos == 0 then
        return false
    end

    if #nonGitPanes > 0 then
        pushBody(blankLine())
        pushBody(sectionHeader("OTHER PANES", #nonGitPanes, T.text_muted))
        for _, pane in ipairs(nonGitPanes) do
            local row = paneRow(terminal, pane, panesMeta[pane.id], innerW, hoveredItem, nil, nil, tick, false, "")
            pushPaneRow(pushBody, row)
        end
    end

    return true
end

-- Returns the dock, the clamped scroll offset, and the handle lookup tables
-- for clickable worktrees and repos.
function M.build(
    terminal: any,
    window: any,
    panesMeta: { [number]: st.PaneMeta },
    muxSessions: { st.MuxSession },
    gitCache: { [string]: gitMod.GitInfo },
    size: number,
    layoutCols: number?,
    layoutRows: number?,
    hoveredItem: string?,
    scrollOffset: number,
    tick: number,
    sidebarMode: string?,
    prCache: { [string]: gitMod.PrInfo }?,
    sections: { extMod.Source }?,
    ctx: SectionContext?,
    dashboardIds: { [number]: boolean }?
): (any, number, SidebarRefs)
    local w = math.max(18, math.min(80, size))
    local innerW = math.max(17, math.min(w, layoutCols or w)) - 1
    local rawRows = if layoutRows and layoutRows > 0 then layoutRows else tonumber(window.rows) or 45
    local visibleRows = math.max(2, math.min(256, math.floor(rawRows)))
    local lines = {}
    local refs: SidebarRefs = { worktrees = {}, repos = {} }
    local mode = sidebarMode == "window" and "window" or "worktree"
    activeBorderHover = hoveredItem == "sidebar_resize"

    -- The header, which does not scroll
    local headerTitle = window.session ~= "" and ("⚡ " .. st.truncate(window.session, math.max(6, innerW - 15))) or "⚡ Fleet"
    local modeHover = hoveredItem == "toggle_sidebar_mode"
    local addHover = hoveredItem == "spawn_agent"
    local hideHover = hoveredItem == "hide_sidebar"
    local modeIcon = mode == "worktree" and " ⎇ " or " ⊞ "
    table.insert(lines, withBorder({
        { text = " " .. headerTitle, fg = T.accent, bg = T.sidebar_bg, bold = true },
        { spacer = true, bg = T.sidebar_bg },
        { text = modeIcon, fg = modeHover and T.text_strong or T.accent, bg = modeHover and T.hover_bg or T.surface, item = "toggle_sidebar_mode" },
        { text = " ", bg = T.sidebar_bg },
        { text = " + ", fg = addHover and T.text_strong or T.text, bg = addHover and T.hover_bg or T.surface, bold = true, item = "spawn_agent" },
        { text = " ", bg = T.sidebar_bg },
        { text = " × ", fg = hideHover and T.text_strong or T.text_muted, bg = hideHover and T.hover_bg or T.sidebar_bg, item = "hide_sidebar" },
    }))
    table.insert(lines, ruleLine(innerW))

    -- The rows that scroll under the header
    local body = {}
    local function pushBody(runs)
        table.insert(body, runs)
    end

    -- 1. Panes and detached sessions that need attention (always pinned at top)
    local queue = st.attentionQueue(terminal, panesMeta, dashboardIds)
    local detachedAttention = {}
    local detachedNormal = {}
    for _, sess in ipairs(muxSessions) do
        if not sess.attached then
            if sess.blocked > 0 or sess.error > 0 then
                table.insert(detachedAttention, sess)
            else
                table.insert(detachedNormal, sess)
            end
        end
    end

    local attentionIds: { [number]: boolean } = {}
    local totalAttention = #queue + #detachedAttention
    if totalAttention > 0 then
        local hasBlocked = false
        for _, entry in ipairs(queue) do
            if entry.state == "blocked" then
                hasBlocked = true
                break
            end
        end
        for _, sess in ipairs(detachedAttention) do
            if sess.blocked > 0 then
                hasBlocked = true
                break
            end
        end
        pushBody(sectionHeader("NEEDS ATTENTION", totalAttention, hasBlocked and st.COLORS.blocked.text or st.COLORS.error.text))
        for _, entry in ipairs(queue) do
            attentionIds[entry.pane.id] = true
            local g = gitMod.lookupByCwd(gitCache, entry.pane.cwd)
            local pr = lookupPr(prCache, g)
            local row = paneRow(terminal, entry.pane, entry.meta, innerW, hoveredItem, g, pr, tick, true, "")
            pushPaneRow(pushBody, row)
        end
        for _, sess in ipairs(detachedAttention) do
            local item = "mux:" .. tostring(sess.handle)
            local isHovered = hoveredItem == item
            local bg = isHovered and T.hover_bg or T.sidebar_bg
            local fg = isHovered and T.text_strong or T.text
            local isErr = sess.blocked == 0 and sess.error > 0
            local palette = isErr and st.COLORS.error or st.COLORS.blocked
            local icon = isErr and "✕ " or "▲ "
            local badge = " mux "
            local maxName = math.max(4, innerW - 4 - st.displayWidth(badge) - 2)
            pushBody(withBorder({
                { text = "  ", bg = bg, item = item },
                { text = icon, fg = palette.text, bg = bg, bold = true, item = item },
                { text = st.truncate(sess.name, maxName), fg = fg, bg = bg, bold = true, item = item },
                { spacer = true, bg = bg, item = item },
                { text = badge, fg = palette.fg, bg = isHovered and bg or palette.bg, bold = true, item = item },
                { text = " ", bg = bg, item = item },
            }))
            local detail = sess.attention_text ~= "" and sess.attention_text
                or string.format("%d panes · detached · click to attach", sess.panes)
            pushBody(withBorder({
                { text = "    " .. st.truncate(detail, math.max(4, innerW - 5)), fg = T.text_muted, bg = bg, item = item },
                { spacer = true, bg = bg, item = item },
            }))
        end
        pushBody(blankLine())
    end

    -- 2. The sections of the commands of the user (top sections followed by
    -- bottom-ordered sections inline in the smooth scrollable body, with no
    -- 50/50 hard clipping). Collect every linked pane ID so bot panes show
    -- only under their provider section and never duplicate in WORKSPACE.
    local topSections: { extMod.Source } = {}
    local bottomSections: { extMod.Source } = {}
    local excludeIds: { [number]: boolean } = {}
    for pid, v in pairs(attentionIds) do
        excludeIds[pid] = v
    end
    for pid, v in pairs(dashboardIds or {}) do
        if v then
            excludeIds[pid] = true
        end
    end
    for _, section in ipairs(sections or {}) do
        if ctx then
            for _, row in ipairs(section.rows) do
                if row.pane_var then
                    local linkedPane = ctx.linked(row)
                    if linkedPane and linkedPane.id then
                        excludeIds[linkedPane.id] = true
                    end
                end
            end
        end
        table.insert(section.place == "bottom" and bottomSections or topSections, section)
    end
    pushSections(pushBody, topSections, innerW, hoveredItem, ctx)
    pushSections(pushBody, bottomSections, innerW, hoveredItem, ctx)

    -- 3. Repo -> Worktree grouping (when enabled and repos are known), else Window view.
    -- Bot-linked panes are excluded so they appear only once (under BOTS).
    local drewWorktrees = false
    if mode == "worktree" then
        drewWorktrees = buildWorktreeSections(pushBody, terminal, window, panesMeta, gitCache, prCache, excludeIds, dashboardIds, innerW, hoveredItem, tick, refs)
    end

    if not drewWorktrees then
        local thisWin = {}
        local otherWin = {}
        for _, pane in ipairs(terminal.panes) do
            if not excludeIds[pane.id] then
                if pane.window == window.id then
                    table.insert(thisWin, pane)
                else
                    table.insert(otherWin, pane)
                end
            end
        end

        if #thisWin > 0 then
            pushBody(sectionHeader("WORKSPACE", #thisWin, T.accent))
            for _, pane in ipairs(thisWin) do
                local g = gitMod.lookupByCwd(gitCache, pane.cwd)
                local pr = lookupPr(prCache, g)
                local row = paneRow(terminal, pane, panesMeta[pane.id], innerW, hoveredItem, g, pr, tick, false, "")
                pushPaneRow(pushBody, row)
            end
        end

        if #otherWin > 0 then
            if #thisWin > 0 then
                pushBody(blankLine())
            end
            pushBody(sectionHeader("OTHER WINDOWS", #otherWin, T.text_muted))
            for _, pane in ipairs(otherWin) do
                local g = gitMod.lookupByCwd(gitCache, pane.cwd)
                local pr = lookupPr(prCache, g)
                local row = paneRow(terminal, pane, panesMeta[pane.id], innerW, hoveredItem, g, pr, tick, false, "")
                pushBody(row.primary)
            end
        end
    end

    -- 4. Detached mux sessions
    if #detachedNormal > 0 then
        pushBody(blankLine())
        pushBody(sectionHeader("BACKGROUND", #detachedNormal, T.mux_fg))
        for _, sess in ipairs(detachedNormal) do
            local item = "mux:" .. tostring(sess.handle)
            local isHovered = hoveredItem == item
            local bg = isHovered and T.hover_bg or T.sidebar_bg
            local fg = isHovered and T.text_strong or T.text
            local icon = sess.working > 0 and "● " or (sess.done > 0 and "✓ " or (sess.agent and "◆ " or "◇ "))
            local iconFg = sess.working > 0 and st.COLORS.working.text
                or (sess.done > 0 and st.COLORS.done.text or T.mux_fg)
            local badge = string.format("%dp%s", sess.panes, sess.agent and "·agt" or "")
            local maxName = math.max(4, innerW - 4 - st.displayWidth(badge) - 2)
            pushBody(withBorder({
                { text = "  ", bg = bg, item = item },
                { text = icon, fg = iconFg, bg = bg, bold = true, item = item },
                { text = st.truncate(sess.name, maxName), fg = fg, bg = bg, item = item },
                { spacer = true, bg = bg, item = item },
                { text = badge .. " ", fg = T.text_subtle, bg = bg, item = item },
            }))
        end
    end

    -- Only the rows that show go to the dock, within its limits of runs and bytes.
    local bodyRows = visibleRows - #lines
    local maxScroll = math.max(0, #body - bodyRows)
    local offset = math.max(0, math.min(maxScroll, math.floor(scrollOffset or 0)))
    local runs, bytes = 0, 0
    for _, line in ipairs(lines) do
        local r, b = lineCost(line)
        runs += r
        bytes += b
    end
    local pad = blankLine()
    local padRuns, padBytes = lineCost(pad)
    for i = offset + 1, math.min(#body, offset + bodyRows) do
        local r, b = lineCost(body[i])
        local below = visibleRows - #lines - 1
        if runs + r + below * padRuns > MaxRuns or bytes + b + below * padBytes > MaxBytes then
            break
        end
        table.insert(lines, body[i])
        runs += r
        bytes += b
    end
    while #lines < visibleRows do
        table.insert(lines, blankLine())
    end
    activeBorderHover = false

    return {
        id = "fleet_sidebar",
        edge = "left",
        size = w,
        scope = "window",
        hide_in_overview = true,
        fill = T.sidebar_bg,
        lines = lines,
    },
        offset,
        refs
end

return M

-- SPDX-FileCopyrightText: 2026 Phosphor Works Team
-- SPDX-License-Identifier: GPL-3.0-or-later

-- Rows that a command of the user prints as JSON, for the "Needs you" tab,
-- the sections of the sidebar and the items of the top bar. A command runs
-- with no shell, at most 5 seconds, and prints at most 64 KiB. An action of
-- a row runs only the argument list that the command printed for that row.
local st = require("state")
local json = require("json")

local M = {}

-- An action runs its argument list. With a prompt, a click first asks for a
-- text, which goes after the list as one more argument.
export type Action = { title: string, argv: { string }, prompt: string? }

-- A part of a text in a color of its own (a tone, see M.Tones).
export type Span = { text: string, tone: string? }

export type Row = {
    title: string,
    -- The parts of the title with their tones, or nil for a title of one color.
    title_spans: { Span }?,
    state: st.AgentState?,
    -- A percentage from 0 to 100, which a section draws as a meter.
    meter: number?,
    -- With a label, the meter has a line of its own: "LABEL ▬▬▬ N%".
    meter_label: string?,
    lines: { string },
    -- The parts of each line with their tones, by the index of the line.
    line_spans: { [number]: { Span } },
    -- A short text at the right of the title, in the color of the state.
    badge: string?,
    -- One character in place of the icon of the state.
    icon: string?,
    pane_var: { name: string, value: string }?,
    -- Draw the context meter, the open request and the subagents of the linked pane.
    pane_details: boolean?,
    -- "options": the actions are rows of their own, one under the other.
    layout: string?,
    -- "request": a row of the needs command that shows inside the card of a
    -- permission request of its linked pane. Without it, the row is a card of its own.
    merge: string?,
    -- A muted line after the actions.
    footer: string?,
    actions: { Action },
    -- True for the row that stands for a command that failed.
    failed: boolean?,
}

-- What a command tells beside its rows.
export type Meta = { subtitle: string?, tone: string? }

-- A section of the sidebar or an item of the top bar: a command of the
-- user, and the rows of its last run.
export type Source = {
    kind: string, -- "section" or "topbar"
    id: string,
    -- Names the tasks of this source. A source with another command has another serial,
    -- so the result of a command that the options no longer name goes nowhere.
    serial: string,
    title: string,
    -- "top" or "bottom": where a section shows in the sidebar.
    place: string,
    -- Auto-hide section when ran and rows is empty (default true).
    hide_when_empty: boolean,
    -- The subtitle and the tone of the last output of the command.
    subtitle: string?,
    tone: string?,
    argv: { string }?, -- nil for an entry that is refused
    refresh: number,
    rows: { Row },
    ran: boolean, -- a run gave a result
    signature: string,
    -- Changes with the rows. An item of a row names it, so a click on an old row runs nothing.
    generation: number,
    last_run: number,
}

M.MaxSources = 4
M.MinRefresh = 5
M.MaxRefresh = 300
M.DefaultRefresh = 30
M.MaxRows = 32
M.MaxBytes = 65536
M.TimeoutMs = 5000
M.MaxLines = 8
M.MaxSpans = 16
M.MaxBadge = 16
M.MaxMeterLabel = 12
M.MaxFooter = 256
M.MaxPrompt = 128
M.MaxSubtitle = 64

-- The names of the colors that a command can give a text.
M.Tones = { "muted", "strong", "accent", "working", "blocked", "done", "error", "idle", "violet" }
local toneSet: { [string]: boolean } = {}
for _, tone in ipairs(M.Tones) do
    toneSet[tone] = true
end

-- @p value when it names a tone, else nil.
function M.tone(value: any): string?
    return if type(value) == "string" and toneSet[value] then value else nil
end
M.MaxActions = 4
M.MaxArgs = 64
M.MaxArgBytes = 4096

-- The argument list of an option or of a row: 1 to 64 strings with no NUL,
-- each at most 4,096 bytes. Returns nil for another value.
function M.argv(raw: any): { string }?
    if type(raw) ~= "table" or #raw < 1 or #raw > M.MaxArgs then
        return nil
    end
    local out: { string } = {}
    for i, arg in ipairs(raw) do
        if type(arg) ~= "string" or #arg > M.MaxArgBytes or string.find(arg, "\0", 1, true) or (i == 1 and arg == "") then
            return nil
        end
        out[i] = arg
    end
    return out
end

local function cleanLine(value: any, limit: number): string?
    if type(value) ~= "string" then
        return nil
    end
    local clean = string.match(st.cleanText(value, limit), "^%s*(.-)%s*$") or ""
    return if clean ~= "" then clean else nil
end

-- @p value when it is one character of at most 4 bytes and one column, with
-- no control character and no space, else nil.
function M.icon(value: any): string?
    if type(value) ~= "string" or #value < 1 or #value > 4 or utf8.len(value) ~= 1 then
        return nil
    end
    -- One column, as the icon of a state: a wide character would move the title.
    if st.displayWidth(value) ~= 1 then
        return nil
    end
    local code = utf8.codepoint(value)
    if code <= 0x20 or (code >= 0x7F and code <= 0xA0) or code == 0x2028 or code == 0x2029
        or (code >= 0x200B and code <= 0x200F) or (code >= 0x202A and code <= 0x202E)
        or (code >= 0x2066 and code <= 0x2069) or code == 0xFEFF then
        return nil
    end
    return value
end

-- The color of @p tone, or @p fallback for no tone.
function M.toneColor(tone: string?, fallback: string): string
    local T = st.THEME
    if tone == "muted" then
        return T.text_muted
    elseif tone == "strong" then
        return T.text_strong
    elseif tone == "accent" then
        return T.accent
    elseif tone == "violet" then
        return T.violet
    elseif tone and st.COLORS[tone] then
        return st.COLORS[tone].text
    end
    return fallback
end

-- The runs of a text with its spans, at most @p width columns wide: a span
-- with a tone has the color of its tone, the others @p fg.
function M.spanRuns(text: string, spans: { Span }?, width: number, fg: string, bg: string, item: string?, bold: boolean?): { any }
    if not spans then
        return { { text = st.truncate(text, math.max(1, width)), fg = fg, bg = bg, item = item, bold = bold } }
    end
    local runs = {}
    local left = math.max(1, width)
    local whole = st.displayWidth(text)
    for _, span in ipairs(spans) do
        if left <= 0 then
            break
        end
        local spanText = span.text
        local spanWidth = st.displayWidth(spanText)
        -- The part at the cut gets the ellipsis of a cut text, also when it fills the room exactly.
        if whole > width and spanWidth >= left then
            spanText = st.truncate(spanText .. " ", left)
            spanWidth = left
        end
        if spanText ~= "" then
            table.insert(runs, { text = spanText, fg = M.toneColor(span.tone, fg), bg = bg, item = item, bold = bold })
        end
        left -= spanWidth
    end
    return runs
end

-- A text of a row: a string, or a list of at most 16 spans. Returns the
-- plain text, cut to @p limit bytes, and the spans when the value had them.
-- Returns nil for an empty text or another value.
function M.rich(value: any, limit: number): (string?, { Span }?)
    if type(value) == "string" then
        return cleanLine(value, limit), nil
    end
    if type(value) ~= "table" or #value < 1 or #value > M.MaxSpans then
        return nil, nil
    end
    local spans: { Span } = {}
    local used = 0
    for _, raw in ipairs(value) do
        if type(raw) ~= "table" or type(raw.text) ~= "string" then
            return nil, nil
        end
        local text = st.cleanText(raw.text, math.max(0, limit - used))
        if text ~= "" then
            used += #text
            table.insert(spans, { text = text, tone = M.tone(raw.tone) })
        end
    end
    -- The plain text has no space at its ends, as a string field has none.
    while #spans > 0 and string.match(spans[1].text, "^%s*$") do
        table.remove(spans, 1)
    end
    while #spans > 0 and string.match(spans[#spans].text, "^%s*$") do
        table.remove(spans)
    end
    if #spans == 0 then
        return nil, nil
    end
    spans[1].text = string.match(spans[1].text, "^%s*(.-)$") or spans[1].text
    spans[#spans].text = string.match(spans[#spans].text, "^(.-)%s*$") or spans[#spans].text
    local parts: { string } = {}
    for _, span in ipairs(spans) do
        table.insert(parts, span.text)
    end
    return table.concat(parts), spans
end

-- Reads what the command printed: {"rows": [...]} or the list of rows itself.
-- Returns the rows, or nil and why the output is refused, and the subtitle
-- and the tone of the output. One wrong row refuses all of them, so that a
-- broken command never shows half a list.
function M.parseRows(stdout: any): ({ Row }?, string?, Meta)
    local meta: Meta = {}
    if type(stdout) ~= "string" or #stdout > M.MaxBytes then
        return nil, "the output is over 64 KiB", meta
    end
    if string.match(stdout, "^%s*$") then
        return {}, nil, meta
    end
    local data, err = json.decode(stdout)
    if type(data) ~= "table" then
        return nil, "the output is not JSON" .. (err and (": " .. err) or ""), meta
    end
    local list = data
    if data[1] == nil and next(data) ~= nil then
        list = data.rows
        if type(list) ~= "table" then
            return nil, 'the output has no "rows" list', meta
        end
        meta.subtitle = cleanLine(data.subtitle, M.MaxSubtitle)
        meta.tone = M.tone(data.tone)
    end
    if #list > M.MaxRows then
        return nil, "the output has more than " .. tostring(M.MaxRows) .. " rows", meta
    end
    local rows: { Row } = {}
    for i, raw in ipairs(list) do
        local title, titleSpans = nil, nil
        if type(raw) == "table" then
            title, titleSpans = M.rich(raw.title, 128)
        end
        if not title then
            return nil, "row " .. tostring(i) .. " has no title", meta
        end
        -- Prune rows that an external provider explicitly marks as gone/ended.
        local rawLive = type(raw.liveness) == "string" and string.lower(raw.liveness) or ""
        local rawState = type(raw.state) == "string" and string.lower(raw.state) or ""
        if raw.ended == true or rawLive == "gone" or rawState == "gone" then
            continue
        end
        local row: Row = {
            title = title,
            title_spans = titleSpans,
            state = st.validState(raw.state),
            meter = nil,
            lines = {},
            line_spans = {},
            pane_var = nil,
            actions = {},
        }
        local meter = raw.meter
        if type(meter) == "number" and meter >= 0 and meter <= 100 then
            row.meter = math.floor(meter + 0.5)
            row.meter_label = cleanLine(raw.meter_label, M.MaxMeterLabel)
        end
        row.badge = cleanLine(raw.badge, M.MaxBadge)
        row.icon = M.icon(raw.icon)
        row.footer = cleanLine(raw.footer, M.MaxFooter)
        row.pane_details = raw.pane_details == true or nil
        row.layout = if raw.layout == "options" then "options" else nil
        row.merge = if raw.merge == "request" then "request" else nil
        if type(raw.lines) == "table" then
            for _, line in ipairs(raw.lines) do
                local clean, spans = M.rich(line, st.MaxText)
                if clean and #row.lines < M.MaxLines then
                    table.insert(row.lines, clean)
                    if spans then
                        row.line_spans[#row.lines] = spans
                    end
                end
            end
        end
        if type(raw.pane_var) == "table" then
            local name = raw.pane_var.name
            local value = cleanLine(raw.pane_var.value, 64)
            if type(name) == "string" and string.match(name, "^agent_[%w_]+$") and #name <= 64 and value then
                row.pane_var = { name = name, value = value }
            end
        end
        if type(raw.actions) == "table" then
            for _, action in ipairs(raw.actions) do
                local actionTitle = type(action) == "table" and cleanLine(action.title, 24)
                local argv = type(action) == "table" and M.argv(action.argv)
                if not actionTitle or not argv then
                    return nil, "row " .. tostring(i) .. " has an action with no title or no argv list", meta
                end
                -- A prompt adds one argument: the list must have room for it.
                local prompt = cleanLine(action.prompt, M.MaxPrompt)
                if prompt and #argv >= M.MaxArgs then
                    return nil, "row " .. tostring(i) .. " has an action with a prompt and no room for its text", meta
                end
                if #row.actions < M.MaxActions then
                    table.insert(row.actions, { title = actionTitle, argv = argv, prompt = prompt })
                end
            end
        end
        table.insert(rows, row)
    end
    return rows, nil, meta
end

-- The spans of the lines as one text: the index of each line with its spans.
local function lineSpansKey(spans: { [number]: { Span } }): string
    local parts: { string } = {}
    for index = 1, M.MaxLines do
        if spans[index] then
            table.insert(parts, tostring(index) .. "=" .. json.encode(spans[index]))
        end
    end
    return table.concat(parts, ";")
end

-- A text that is the same for two lists of rows only when the lists are the same.
function M.signature(rows: { Row }): string
    local parts: { string } = {}
    for _, row in ipairs(rows) do
        table.insert(parts, json.encode({
            title = row.title,
            state = row.state or "",
            meter = row.meter or -1,
            lines = table.concat(row.lines, "\n"),
            pane_var = row.pane_var and (row.pane_var.name .. "=" .. row.pane_var.value) or "",
            actions = json.encode(row.actions),
            failed = row.failed == true,
            title_spans = row.title_spans and json.encode(row.title_spans) or "",
            line_spans = lineSpansKey(row.line_spans),
            meter_label = row.meter_label or "",
            badge = row.badge or "",
            icon = row.icon or "",
            pane_details = row.pane_details == true,
            layout = row.layout or "",
            merge = row.merge or "",
            footer = row.footer or "",
        }))
    end
    return table.concat(parts, "\n")
end

-- The one row that stands for a command that failed or broke a limit.
function M.errorRow(why: string): Row
    return {
        title = "The command failed",
        state = "error",
        lines = { st.cleanText(why, st.MaxText) },
        line_spans = {},
        pane_var = nil,
        actions = {},
        failed = true,
    }
end

local generations = 0
local serials = 0

-- Replaces the rows of a source. The same rows keep their generation, so a
-- run with no news takes no click away. @p meta is what the output told
-- beside its rows. Without it, the source keeps no subtitle and no tone.
function M.setRows(source: Source, rows: { Row }, meta: Meta?)
    source.subtitle = meta and meta.subtitle or nil
    source.tone = meta and meta.tone or nil
    local signature = M.signature(rows)
    if source.ran and signature == source.signature and #rows == #source.rows then
        return
    end
    generations += 1
    source.ran = true
    source.signature = signature
    source.rows = rows
    source.generation = generations
end

-- The sources of the option `sections` or `topbar_items`: a list of at most
-- 4 entries, each with `id`, `command` and `refresh_seconds`, and `title`
-- for a section. An entry that breaks a rule stays in the list with one
-- error row, so that the user sees it. A source of @p old with the same
-- id, command and interval keeps its rows.
function M.sources(raw: any, kind: string, old: { Source }): { Source }
    local kept: { [string]: Source } = {}
    for _, source in ipairs(old) do
        kept[source.id] = source
    end
    local out: { Source } = {}
    local seen: { [string]: boolean } = {}
    if type(raw) ~= "table" then
        return out
    end
    for i, entry in ipairs(raw) do
        if #out >= M.MaxSources then
            break
        end
        local problem: string? = nil
        local id = type(entry) == "table" and entry.id
        if type(id) ~= "string" or #id > 32 or not string.match(id, "^[%w_%-]+$") then
            -- "#" is in no id of the user, so this name is the name of no other entry.
            problem = "the entry has no id of 1 to 32 letters, digits, _ or -"
            id = "#" .. tostring(i)
        elseif seen[id] then
            problem = "the id " .. id .. " names two entries"
            id = "#" .. tostring(i)
        end
        seen[id] = true
        local argv = type(entry) == "table" and M.argv(entry.command) or nil
        if not problem and not argv then
            problem = "command is not a list of 1 to 64 strings"
        end
        local refresh = M.DefaultRefresh
        local seconds = type(entry) == "table" and entry.refresh_seconds
        if type(seconds) == "number" and seconds == seconds then
            refresh = math.clamp(math.floor(seconds), M.MinRefresh, M.MaxRefresh)
        end
        local title = type(entry) == "table" and cleanLine(entry.title, 32) or id
        local place = if type(entry) == "table" and entry.place == "bottom" then "bottom" else "top"
        local hideWhenEmpty = if type(entry) == "table" and entry.hide_when_empty == false then false else true
        local before = kept[id]
        local same = before ~= nil and not problem and before.argv ~= nil and before.refresh == refresh
        if same then
            same = table.concat((before :: Source).argv :: { string }, "\0") == table.concat(argv :: { string }, "\0")
        end
        if same then
            local source = before :: Source
            source.title = title
            source.place = place
            source.hide_when_empty = hideWhenEmpty
            table.insert(out, source)
        else
            serials += 1
            local source: Source = {
                kind = kind,
                id = id,
                serial = tostring(serials),
                title = title,
                place = place,
                hide_when_empty = hideWhenEmpty,
                argv = if problem then nil else argv,
                refresh = refresh,
                rows = {},
                ran = false,
                signature = "",
                generation = 0,
                last_run = -999,
            }
            if problem then
                M.setRows(source, { M.errorRow(problem) })
            end
            table.insert(out, source)
        end
    end
    return out
end

-- The source and the row that the item of a dock names: "<prefix>:<generation>:<id>:<row>"
-- and, for an action, ":<action>". Returns nil for rows that are gone.
function M.rowOfItem(sources: { Source }, item: string, prefix: string): (Source?, Row?, Action?)
    local gen, id, rowText, rest = string.match(item, "^" .. prefix .. ":(%d+):([%w_%-]+):(%d+)(.*)$")
    if not gen then
        return nil, nil, nil
    end
    for _, source in ipairs(sources) do
        if source.id == id then
            if source.generation ~= tonumber(gen) then
                return source, nil, nil
            end
            local row = source.rows[tonumber(rowText) or 0]
            local actionText = string.match(rest, "^:(%d+)$")
            return source, row, row and actionText and row.actions[tonumber(actionText) or 0] or nil
        end
    end
    return nil, nil, nil
end

-- Why a run of the command gave no rows, from the result event of its exec.
function M.failure(ev: any): string
    local code = ev.error and ev.error.code or ""
    if code == "timeout" then
        return "it ran longer than 5 seconds"
    elseif code == "output_limit" then
        return "it printed more than 64 KiB"
    elseif code == "busy" then
        return "another action still runs"
    elseif code == "spawn_failed" then
        return "it could not start"
    elseif code == "process_failed" then
        local status = ev.data and ev.data.exit_code
        return "it ended with status " .. tostring(status or "?")
    end
    return (ev.error and ev.error.message) or "it gave no result"
end

return M

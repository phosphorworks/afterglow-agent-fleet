-- SPDX-FileCopyrightText: 2026 Phosphor Works Team
-- SPDX-License-Identifier: GPL-3.0-or-later

-- A JSON reader and writer for the requests of the agent hooks and for the
-- output of the commands that the options name. The input comes from other
-- programs, also from other hosts: the reader bounds its size and its depth,
-- and never fails with a Luau error.
local M = {}

-- The longest text that decode reads, in bytes.
M.MaxBytes = 65536
-- The deepest nesting of arrays and objects.
M.MaxDepth = 12

local Escapes: { [string]: string } = {
    ['"'] = '"',
    ["\\"] = "\\",
    ["/"] = "/",
    b = "\b",
    f = "\f",
    n = "\n",
    r = "\r",
    t = "\t",
}

local function utf8Of(cp: number): string
    if cp < 0x80 then
        return string.char(cp)
    elseif cp < 0x800 then
        return string.char(0xC0 + bit32.rshift(cp, 6), 0x80 + bit32.band(cp, 0x3F))
    elseif cp < 0x10000 then
        return string.char(0xE0 + bit32.rshift(cp, 12), 0x80 + bit32.band(bit32.rshift(cp, 6), 0x3F), 0x80 + bit32.band(cp, 0x3F))
    end
    return string.char(
        0xF0 + bit32.rshift(cp, 18),
        0x80 + bit32.band(bit32.rshift(cp, 12), 0x3F),
        0x80 + bit32.band(bit32.rshift(cp, 6), 0x3F),
        0x80 + bit32.band(cp, 0x3F)
    )
end

-- Reads a JSON text. Returns the value, or nil and why the text is not JSON.
-- An object is a table with string keys, and an array a table with the keys
-- 1 to n. A null in an array is false, and a member that is null is left out.
function M.decode(text: any): (any, string?)
    if type(text) ~= "string" then
        return nil, "no text"
    end
    if #text > M.MaxBytes then
        return nil, "the text is longer than " .. tostring(M.MaxBytes) .. " bytes"
    end
    local pos = 1
    local failure: string? = nil

    local function fail(why: string)
        failure = failure or (why .. " at byte " .. tostring(pos))
    end
    local function skip()
        pos = (string.find(text, "[^ \t\r\n]", pos)) or (#text + 1)
    end

    local function readString(): string?
        -- pos is at the opening quote.
        local parts: { string } = {}
        local from = pos + 1
        while true do
            local stop = string.find(text, '["\\%c]', from)
            if not stop then
                pos = #text + 1
                fail("a string does not end")
                return nil
            end
            local ch = string.sub(text, stop, stop)
            if stop > from then
                table.insert(parts, string.sub(text, from, stop - 1))
            end
            if ch == '"' then
                pos = stop + 1
                return table.concat(parts)
            elseif ch ~= "\\" then
                pos = stop
                fail("a control character in a string")
                return nil
            end
            local esc = string.sub(text, stop + 1, stop + 1)
            if esc == "u" then
                local cp = tonumber(string.match(text, "^%x%x%x%x", stop + 2) or "", 16)
                if not cp then
                    pos = stop
                    fail("a wrong \\u escape")
                    return nil
                end
                from = stop + 6
                if cp >= 0xD800 and cp <= 0xDBFF then
                    local low = tonumber(string.match(text, "^\\u(%x%x%x%x)", from) or "", 16)
                    if low and low >= 0xDC00 and low <= 0xDFFF then
                        cp = 0x10000 + (cp - 0xD800) * 0x400 + (low - 0xDC00)
                        from += 6
                    else
                        cp = 0xFFFD
                    end
                elseif cp >= 0xDC00 and cp <= 0xDFFF then
                    cp = 0xFFFD
                end
                table.insert(parts, utf8Of(cp))
            elseif Escapes[esc] then
                table.insert(parts, Escapes[esc])
                from = stop + 2
            else
                pos = stop
                fail("a wrong escape")
                return nil
            end
        end
    end

    local readValue: (depth: number) -> any

    readValue = function(depth: number): any
        skip()
        local ch = string.sub(text, pos, pos)
        if ch == '"' then
            return readString()
        elseif ch == "{" or ch == "[" then
            if depth >= M.MaxDepth then
                fail("the value is nested too deep")
                return nil
            end
            local isObject = ch == "{"
            local close = isObject and "}" or "]"
            local out = {}
            pos += 1
            skip()
            if string.sub(text, pos, pos) == close then
                pos += 1
                return out
            end
            while true do
                local key: string? = nil
                if isObject then
                    skip()
                    if string.sub(text, pos, pos) ~= '"' then
                        fail("an object key is not a string")
                        return nil
                    end
                    key = readString()
                    skip()
                    if failure or string.sub(text, pos, pos) ~= ":" then
                        fail("no colon after an object key")
                        return nil
                    end
                    pos += 1
                end
                skip()
                local isNull = string.sub(text, pos, pos + 3) == "null"
                local value = readValue(depth + 1)
                if failure then
                    return nil
                end
                if key then
                    if not isNull then
                        out[key] = value
                    end
                else
                    table.insert(out, if isNull then false else value)
                end
                skip()
                local sep = string.sub(text, pos, pos)
                pos += 1
                if sep == close then
                    return out
                elseif sep ~= "," then
                    pos -= 1
                    fail("no comma between two values")
                    return nil
                end
            end
        elseif string.sub(text, pos, pos + 3) == "true" then
            pos += 4
            return true
        elseif string.sub(text, pos, pos + 4) == "false" then
            pos += 5
            return false
        elseif string.sub(text, pos, pos + 3) == "null" then
            pos += 4
            return nil
        end
        local numberText = string.match(text, "^-?%d+%.?%d*[eE]?[+-]?%d*", pos)
        local number = numberText and tonumber(numberText)
        if not numberText or not number or number ~= number or number == math.huge or number == -math.huge then
            fail("not a JSON value")
            return nil
        end
        pos += #numberText
        return number
    end

    skip()
    local startsNull = string.sub(text, pos, pos + 3) == "null"
    local value = readValue(0)
    if failure then
        return nil, failure
    end
    skip()
    if pos <= #text then
        return nil, "text after the JSON value at byte " .. tostring(pos)
    end
    if value == nil and not startsNull then
        return nil, "no JSON value"
    end
    return value, nil
end

local function quote(text: string): string
    local out = string.gsub(text, '[%c"\\]', function(ch: string): string
        if ch == '"' then
            return '\\"'
        elseif ch == "\\" then
            return "\\\\"
        elseif ch == "\n" then
            return "\\n"
        end
        return string.format("\\u%04x", string.byte(ch))
    end)
    return '"' .. out .. '"'
end

-- Writes a value as JSON on one line: a string, a number, a boolean, or a
-- table. A table with the key 1 is an array, another table is an object with
-- its string keys in order. Another value is null.
function M.encode(value: any): string
    local kind = type(value)
    if kind == "string" then
        return quote(value)
    elseif kind == "number" then
        if value ~= value or value == math.huge or value == -math.huge then
            return "null"
        end
        return if value == math.floor(value) and math.abs(value) < 2 ^ 53 then string.format("%d", value) else tostring(value)
    elseif kind == "boolean" then
        return if value then "true" else "false"
    elseif kind ~= "table" then
        return "null"
    end
    local parts: { string } = {}
    if value[1] ~= nil then
        for _, item in ipairs(value) do
            table.insert(parts, M.encode(item))
        end
        return "[" .. table.concat(parts, ",") .. "]"
    end
    local keys: { string } = {}
    for key in pairs(value) do
        if type(key) == "string" then
            table.insert(keys, key)
        end
    end
    table.sort(keys)
    for _, key in ipairs(keys) do
        table.insert(parts, quote(key) .. ":" .. M.encode(value[key]))
    end
    return "{" .. table.concat(parts, ",") .. "}"
end

return M

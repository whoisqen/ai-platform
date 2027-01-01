-- Refuses a body that repeats a JSON key: Agent Router rewrites only the first occurrence (005 T023).
local MAX_DEPTH, MAX_VALUES, MAX_KEY = 128, 1000000, 65536
-- Totals of one body: Lua holds the keys beside the body, and unbounded they get Envoy killed for memory.
local MAX_KEYS, MAX_KEY_BYTES = 100000, 8388608
-- The body is read in windows, so a large body is not copied into one Lua string.
local WINDOW = 1048576
local ESCAPES = {['"']='"', ["\\"]="\\", ["/"]="/", b="\b", f="\f", n="\n", r="\r", t="\t"}
local REPEATED, TOO_MANY = {}, {}

local function invalid() error("json", 0) end

local function utf8_char(code)
  local byte, floor = string.char, math.floor
  if code < 128 then return byte(code) end
  if code < 2048 then return byte(192 + floor(code / 64), 128 + code % 64) end
  if code < 65536 then return byte(224 + floor(code / 4096), 128 + floor(code / 64) % 64, 128 + code % 64) end
  return byte(240 + floor(code / 262144), 128 + floor(code / 4096) % 64, 128 + floor(code / 64) % 64, 128 + code % 64)
end

-- A lenient reader downstream could turn malformed bytes of two keys into the same text.
local function check_utf8(key)
  local at = key:find("[\128-\255]")
  while at do
    local first, second, third, fourth = key:byte(at, at + 3)
    local length, low, high = 0, 128, 191
    if first >= 194 and first <= 223 then length = 2
    elseif first >= 224 and first <= 239 then
      length = 3
      if first == 224 then low = 160 elseif first == 237 then high = 159 end
    elseif first >= 240 and first <= 244 then
      length = 4
      if first == 240 then low = 144 elseif first == 244 then high = 143 end
    else invalid() end
    if not second or second < low or second > high then invalid() end
    if length > 2 and (not third or third < 128 or third > 191) then invalid() end
    if length > 3 and (not fourth or fourth < 128 or fourth > 191) then invalid() end
    at = key:find("[\128-\255]", at + length)
  end
end

-- Strict parser of one JSON object without recursion; raises on anything else and on a repeated key.
local function scan(body)
  local size = body:length()
  local buf, base, pos = "", 0, 1

  local function more()
    if pos <= #buf then return true end
    local at = base + pos - 1
    if at >= size then return false end
    local want = math.min(WINDOW, size - at)
    local chunk = body:getBytes(at, want)
    if type(chunk) ~= "string" or #chunk ~= want then error("read", 0) end
    buf, base, pos = chunk, at, 1
    return true
  end

  local function char()
    if not more() then invalid() end
    local c = buf:sub(pos, pos)
    pos = pos + 1
    return c
  end

  local function skip()
    while more() do
      local at = buf:find("[^ \t\r\n]", pos)
      if at then
        pos = at
        return
      end
      pos = #buf + 1
    end
  end

  local function peek()
    skip()
    if not more() then return "" end
    return buf:sub(pos, pos)
  end

  local function hex4()
    if pos + 3 <= #buf then
      if not buf:find("^%x%x%x%x", pos) then invalid() end
      pos = pos + 4
      return buf, pos - 4
    end
    local digits = char() .. char() .. char() .. char()
    if not digits:find("^%x%x%x%x$") then invalid() end
    return digits, 1
  end

  local function code_unit()
    local text, at = hex4()
    return tonumber(text:sub(at, at + 3), 16)
  end

  local function escape(parts)
    local c = char()
    if c ~= "u" then
      if not ESCAPES[c] then invalid() end
      if parts then parts[#parts + 1] = ESCAPES[c] end
    elseif not parts then
      hex4()
    else
      local code = code_unit()
      if code >= 0xDC00 and code <= 0xDFFF then invalid() end
      if code >= 0xD800 and code <= 0xDBFF then
        if char() ~= "\\" or char() ~= "u" then invalid() end
        local low = code_unit()
        if low < 0xDC00 or low > 0xDFFF then invalid() end
        code = 65536 + (code - 0xD800) * 1024 + (low - 0xDC00)
      end
      parts[#parts + 1] = utf8_char(code)
    end
  end

  -- Starts at the opening quote; returns the decoded text only for a key.
  local function str(is_key)
    pos = pos + 1
    local parts, length = is_key and {} or nil, 0
    while true do
      if not more() then invalid() end
      local at = buf:find('[%z\1-\31"\\]', pos)
      local stop = at or #buf + 1
      if parts then
        length = length + stop - pos
        if length > MAX_KEY or #parts > MAX_KEY then invalid() end
        if stop > pos then parts[#parts + 1] = buf:sub(pos, stop - 1) end
      end
      pos = stop
      if at then
        local c = buf:sub(at, at)
        pos = at + 1
        if c == '"' then
          if not parts then return end
          local key = table.concat(parts)
          check_utf8(key)
          return key
        end
        if c ~= "\\" then invalid() end
        escape(parts)
      end
    end
  end

  local function number(word)
    local rest = word:match("^%-?0(.*)$") or word:match("^%-?[1-9]%d*(.*)$")
    if not rest then return false end
    rest = rest:match("^%.%d+(.*)$") or rest
    return rest == "" or rest:find("^[eE][%+%-]?%d+$") ~= nil
  end

  local function scalar()
    local parts, length = {}, 0
    while more() do
      local stop = buf:find("[^%w%.%+%-]", pos)
      local piece = buf:sub(pos, (stop or #buf + 1) - 1)
      length = length + #piece
      if length > 1024 then invalid() end
      parts[#parts + 1] = piece
      pos = pos + #piece
      if stop then break end
    end
    local word = table.concat(parts)
    if not (word == "true" or word == "false" or word == "null" or number(word)) then invalid() end
  end

  -- One entry per open container: the set of its keys, or false for an array.
  local open, depth, values, keys, key_bytes = {}, 0, 0, 0, 0

  local function key()
    if peek() ~= '"' then invalid() end
    local name = str(true)
    keys, key_bytes = keys + 1, key_bytes + #name
    if keys > MAX_KEYS or key_bytes > MAX_KEY_BYTES then error(TOO_MANY, 0) end
    if open[depth][name] then error(REPEATED, 0) end
    open[depth][name] = true
    if peek() ~= ":" then invalid() end
    pos = pos + 1
  end

  if peek() ~= "{" then invalid() end
  while true do
    local c, complete = peek(), true
    values = values + 1
    if values > MAX_VALUES then error(TOO_MANY, 0) end
    if c == "{" or c == "[" then
      pos = pos + 1
      depth = depth + 1
      if depth > MAX_DEPTH then invalid() end
      open[depth] = c == "{" and {}
      if peek() == (c == "{" and "}" or "]") then
        pos = pos + 1
        depth = depth - 1
      else
        if c == "{" then key() end
        complete = false
      end
    elseif c == '"' then
      str(false)
    else
      scalar()
    end
    while complete do
      if depth == 0 then
        if peek() ~= "" then invalid() end
        return
      end
      local mark = peek()
      pos = pos + 1
      if mark == "," then
        if open[depth] then key() end
        break
      end
      if mark ~= (open[depth] and "}" or "]") then invalid() end
      depth = depth - 1
    end
  end
end

local function check(handle)
  local headers = handle:headers()
  -- The scan reads plain bytes only; whatever is behind a content coding stays unchecked.
  local encoding = headers:get("content-encoding")
  if encoding and encoding:lower() ~= "identity" then return "415", "Compressed request bodies are not accepted." end
  local method = headers:get(":method")
  local body = handle:body()
  if not body or body:length() == 0 then
    if method == "GET" or method == "HEAD" or method == "OPTIONS" then return end
    return "400", "The request body must be one JSON object."
  end
  scan(body)
end

-- Envoy continues a request whose script raises, so every error refuses the request here.
function envoy_on_request(handle)
  local ok, status, message = pcall(check, handle)
  if not ok then
    message = "The request body must be one JSON object."
    if status == REPEATED then message = "The request repeats a key in a JSON object." end
    if status == TOO_MANY then message = "The request has too many JSON keys or values." end
    status = "400"
  end
  if status then
    handle:respond({[":status"] = status, ["content-type"] = "application/json"},
      '{"error":{"type":"invalid_request","message":"' .. message .. '"}}')
  end
end

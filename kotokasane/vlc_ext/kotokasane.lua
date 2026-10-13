--[[
Kotokasane for VLC 3: Japanese + English subtitles for the video that's playing.

View menu -> "Kotokasane (日本語 + English)". The heavy lifting (finding, syncing, translating)
is done by the Kotokasane companion server on 127.0.0.1; this extension starts it if needed,
asks it for the dual subtitle file and loads that into VLC. Installed by `kotokasane install-vlc`.
]]

local dlg, status_lbl, auto_cb
local auto_load = false
local info = nil

function descriptor()
  return {
    title = "Kotokasane (日本語 + English)",
    version = "0.1.0",
    author = "kotokasane",
    shortdesc = "Kotokasane",
    description = "Find, sync and load Japanese + English subtitles for language study.",
    capabilities = { "input-listener" }
  }
end

-- ------------------------------------------------------------------------------ helpers

local function set_status(text)
  if status_lbl then status_lbl:set_text(text) end
  if dlg then dlg:update() end
  vlc.msg.info("[kotokasane] " .. text)
end

local function read_file(path)
  local f = io.open(path, "rb")
  if not f then return nil end
  local s = f:read("*a")
  f:close()
  return s
end

local function json_unescape(s)
  s = s:gsub("\\u(%x%x%x%x)", function(h)
    local n = tonumber(h, 16)
    if n < 0x80 then return string.char(n)
    elseif n < 0x800 then return string.char(0xC0 + math.floor(n / 64), 0x80 + n % 64)
    else return string.char(0xE0 + math.floor(n / 4096), 0x80 + math.floor(n / 64) % 64, 0x80 + n % 64) end
  end)
  s = s:gsub('\\"', '"'):gsub("\\/", "/"):gsub("\\n", "\n"):gsub("\\\\", "\\")
  return s
end

local function json_string(body, key)
  local v = body:match('"' .. key .. '"%s*:%s*"(.-[^\\])"') or body:match('"' .. key .. '"%s*:%s*""')
  if v == nil then return nil end
  return json_unescape(v)
end

local function load_info()
  local appdata = os.getenv("APPDATA") or ""
  local body = read_file(appdata .. "\\kotokasane\\server.json")
  if not body then return nil end
  local t = { token = json_string(body, "token"), port = tonumber(body:match('"port"%s*:%s*(%d+)')) or 47321 }
  local launch = body:match('"launch"%s*:%s*%[(.-)%]')
  t.launch = {}
  if launch then
    for s in launch:gmatch('"(.-)"') do table.insert(t.launch, json_unescape(s)) end
  end
  return t
end

local function urlencode(s)
  return (s:gsub("([^%w%-%.%_%~])", function(c) return string.format("%%%02X", string.byte(c)) end))
end

local function http_get(path)
  if not info then info = load_info() end
  if not info then return nil end
  local sep = path:find("?", 1, true) and "&" or "?"
  local url = "http://127.0.0.1:" .. info.port .. path .. sep .. "token=" .. urlencode(info.token or "")
  local s = vlc.stream(url)
  if not s then return nil end
  local chunks = {}
  while true do
    local d = s:read(65536)
    if not d or #d == 0 then break end
    table.insert(chunks, d)
  end
  return table.concat(chunks)
end

local function sleep(seconds)
  vlc.misc.mwait(vlc.misc.mdate() + seconds * 1000000)
end

local function ensure_server()
  if http_get("/status") then return true end
  info = load_info()
  if not info or #info.launch == 0 then
    set_status("Kotokasane isn't set up: run  python -m kotokasane install-vlc")
    return false
  end
  set_status("Starting Kotokasane…")
  local cmd = 'start "" /b "' .. info.launch[1] .. '"'
  for i = 2, #info.launch do cmd = cmd .. " " .. info.launch[i] end
  os.execute(cmd)
  for _ = 1, 30 do
    sleep(0.5)
    if http_get("/status") then return true end
  end
  set_status("Couldn't start Kotokasane (try running: python -m kotokasane serve)")
  return false
end

local function current_path()
  local item = vlc.input.item()
  if not item then return nil end
  local uri = item:uri()
  if not uri or not uri:match("^file://") then return nil end
  local path = vlc.strings.decode_uri(uri:gsub("^file:///", ""):gsub("^file://", ""))
  if package.config:sub(1, 1) == "\\" then path = path:gsub("/", "\\") end
  return path
end

-- ------------------------------------------------------------------------------ actions

local function build(force)
  local path = current_path()
  if not path then set_status("Play a local video file first.") return end
  if not ensure_server() then return end
  set_status("Looking for subtitles…")
  local body = http_get("/build?path=" .. urlencode(path) .. "&force=" .. (force and "1" or "0"))
  local job = body and json_string(body, "job")
  if not job then set_status("Kotokasane server error") return end
  for _ = 1, 1800 do
    sleep(1)
    local r = http_get("/job?id=" .. job)
    if not r then set_status("Lost connection to Kotokasane") return end
    local state = json_string(r, "state")
    local last = nil
    for line in r:gmatch('"([^"]-)"%s*[,%]]') do last = line end
    if state == "done" then
      local out = json_string(r, "output")
      if out and out ~= "" then
        local ok = pcall(vlc.input.add_subtitle, out, true)
        if not ok then pcall(vlc.input.add_subtitle_mrl, vlc.strings.make_uri(out), true) end
        set_status("Loaded: " .. out:match("[^\\/]+$"))
      else
        set_status("No subtitles found for this video.")
      end
      return
    elseif state == "error" then
      set_status("Failed: " .. (json_string(r, "error") or "?"))
      return
    elseif last then
      set_status(json_unescape(last):sub(1, 90))
    end
  end
end

local function open_player()
  local path = current_path()
  if not path or not ensure_server() then return end
  local input = vlc.object.input()
  local t = input and (vlc.var.get(input, "time") or 0) or 0
  if t > 100000 then t = t / 1000000 end -- VLC 3 reports microseconds
  vlc.playlist.pause()
  http_get("/open?path=" .. urlencode(path) .. "&time=" .. string.format("%.2f", t))
  set_status("Opened in the Kotokasane study player")
end

-- ------------------------------------------------------------------------------ VLC hooks

function activate()
  dlg = vlc.dialog("Kotokasane")
  dlg:add_label("<b>Japanese + English subtitles</b>", 1, 1, 3, 1)
  dlg:add_button("Load dual subtitles", function() build(false) end, 1, 2, 1, 1)
  dlg:add_button("Rebuild", function() build(true) end, 2, 2, 1, 1)
  dlg:add_button("Open in Study Player", open_player, 3, 2, 1, 1)
  auto_cb = dlg:add_check_box("Load automatically for each new video", auto_load, 1, 3, 3, 1)
  status_lbl = dlg:add_label("", 1, 4, 3, 1)
  dlg:add_label("<small>Subtitle timing: G / H keys shift by 50 ms</small>", 1, 5, 3, 1)
  dlg:show()
  if vlc.input.item() then build(false) end
end

function input_changed()
  if auto_cb then auto_load = auto_cb:get_checked() end
  if auto_load and vlc.input.item() then build(false) end
end

function close()
  vlc.deactivate()
end

function deactivate()
  if dlg then dlg:delete() end
  dlg = nil
end

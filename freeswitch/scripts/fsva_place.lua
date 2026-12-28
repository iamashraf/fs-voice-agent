-- Place a call on an agent worker, or send it to the fallback extension.
-- Never log the worker token or the dispatcher key.
local uuid = session:get_uuid()
local api = freeswitch.API()

local dispatcher = (freeswitch.getGlobalVariable("fsva_dispatcher_url") or ""):gsub("/+$", "")
local key = freeswitch.getGlobalVariable("fsva_dispatcher_key") or ""
local agent = session:getVariable("fsva_agent") or "support"

local START_OPTS = "proto=twilio dtmf=on vad=on commands=transfer,hangup "
  .. "connect_timeout=2 liveness=5 ping=1 reconnect_deadline=3"

-- A peer chooses its Call-ID, so charset-check and cap it before it reaches a log line.
local function safe_id(v) return (tostring(v or ""):sub(1, 128):gsub("[^%w%.%-_@:]", "?")) end
-- Joins this call's Kamailio line (Call-ID) to the uuid the dispatcher and worker log.
freeswitch.consoleLog("info", "fsva_place " .. uuid .. " sip_call_id=" .. safe_id(session:getVariable("sip_call_id")) .. "\n")

local function log(level, msg)
  freeswitch.consoleLog(level, "fsva_place " .. uuid .. " " .. msg .. "\n")
end

local function fallback(why)
  log("warning", "fallback: " .. why)
  session:transfer("fsva_to_fallback", "XML", "fsva_internal")
end

-- mod_curl splits its command on spaces and URL-decodes the post body, so encode every byte
-- that is not unreserved.
local function enc(s)
  return (s:gsub("[^%w_.~-]", function(c) return string.format("%%%02X", c:byte()) end))
end

-- Returns {id=, url=, token=} or nil, reason. The reply is one line: "ok <id> <ws_url> <token>"
-- (HTTP 200) or "busy <reason>" (HTTP 503). mod_curl returns only the body, so the body decides.
local function ask(exclude)
  if dispatcher == "" then return nil, "no dispatcher url" end
  if not agent:match("^[%w_.-]+$") then return nil, "bad agent name" end
  if key ~= "" and not key:match("^[%w_.~+/=-]+$") then return nil, "bad characters in dispatcher key" end
  local ex = {}
  for _, id in ipairs(exclude) do ex[#ex + 1] = '"' .. id .. '"' end
  local body = string.format('{"call_uuid":"%s","agent":"%s","exclude":[%s]}', uuid, agent, table.concat(ex, ","))
  local cmd = "curl " .. dispatcher .. "/v1/calls?format=text content-type application/json connect-timeout 1 timeout 1"
  if key ~= "" then cmd = cmd .. " append_headers X-Fsva-Key:" .. key end
  local out = api:executeString(cmd .. " post " .. enc(body)) or ""
  local id, url, token = out:match("^ok ([%w_.:-]+) (wss?://%S+) ([%w_.~+/=-]+)%s*$")
  if id then return { id = id, url = url, token = token } end
  if out:match("^busy") then return nil, "dispatcher busy: " .. (out:match("^busy%s+([^\r\n]*)") or ""):sub(1, 60) end
  return nil, "no usable dispatcher answer (" .. (out:match("^(%S*)") or ""):sub(1, 20) .. ")"
end

-- true: connected. false: not connected in 2 s, stream stopped. nil: the caller hung up.
local function try(w)
  session:setVariable("earshot_failed", "false")
  session:setVariable("EARSHOT_AUTH", "Bearer " .. w.token) -- mod_earshot clears it after each start
  local r = api:executeString("earshot " .. uuid .. " start " .. w.url .. " " .. START_OPTS) or ""
  if r:find("^%+OK") then
    for _ = 1, 40 do -- 40 x 50 ms
      if not session:ready() then return nil end
      if session:getVariable("earshot_failed") == "true" then break end
      local s = api:executeString("earshot " .. uuid .. " status") or ""
      if s:find('"ws_connected":1', 1, true) then
        -- State first, so a gave_up after this point reaches fsva_on_error.lua; then recheck
        -- for one that came before it.
        session:setVariable("fsva_state", "connected")
        if session:getVariable("earshot_failed") ~= "true" then return true end
        session:setVariable("fsva_state", "placing")
        break
      end
      session:sleep(50)
    end
  else
    log("err", "earshot start refused: " .. (r:gsub("%s+$", "")))
  end
  api:executeString("earshot " .. uuid .. " stop")
  return false
end

session:setVariable("fsva_state", "placing")
local exclude = {}
for attempt = 1, 2 do
  local w, why = ask(exclude)
  if not w then return fallback("attempt " .. attempt .. ": " .. why) end
  local ok = try(w)
  if ok == nil then return end
  if ok then
    log("info", "connected to worker " .. w.id)
    session:execute("park")
    return
  end
  log("warning", "worker " .. w.id .. " not connected")
  exclude[#exclude + 1] = w.id
end
fallback("second worker failed too")

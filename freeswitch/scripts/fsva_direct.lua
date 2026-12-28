-- Direct mode (ext 5001): one fixed worker, no dispatcher.
-- The token goes in through a channel variable set from Lua. Setting it with a dialplan "set"
-- would make FreeSWITCH log it at INFO. Never log the worker token.
local uuid = session:get_uuid()
local api = freeswitch.API()
-- A peer chooses its Call-ID, so charset-check and cap it before it reaches a log line.
local function safe_id(v) return (tostring(v or ""):sub(1, 128):gsub("[^%w%.%-_@:]", "?")) end
freeswitch.consoleLog("info", "fsva_direct " .. uuid .. " sip_call_id=" .. safe_id(session:getVariable("sip_call_id")) .. "\n")

local url = freeswitch.getGlobalVariable("fsva_worker_url") or ""
local token = freeswitch.getGlobalVariable("fsva_worker_token") or ""

local function fallback(why)
  freeswitch.consoleLog("warning", "fsva_direct " .. uuid .. " fallback: " .. why .. "\n")
  session:transfer("fsva_to_fallback", "XML", "fsva_internal")
end

if url == "" or token == "" then return fallback("worker url or token not set") end
if not token:match("^[%w_.~-]+$") then return fallback("bad characters in worker token") end

-- State first, so a gave_up after the start reaches fsva_on_error.lua.
session:setVariable("fsva_state", "connected")
session:setVariable("EARSHOT_AUTH", "Bearer " .. token) -- mod_earshot clears it after each start
local r = api:executeString("earshot " .. uuid .. " start " .. url
  .. " proto=twilio dtmf=on vad=on commands=transfer,hangup connect_timeout=2 liveness=5 ping=1 reconnect_deadline=3") or ""
if not r:find("^%+OK") then
  return fallback("earshot start refused: " .. (r:gsub("%s+$", "")))
end
session:execute("park")

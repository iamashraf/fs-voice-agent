-- Hook for CUSTOM earshot::error (see lua.conf in freeswitch.xml).
-- When the stream gave up reconnecting on a call that was connected, send the call to the
-- fallback. Any other state (placing, handed_off) is handled elsewhere. Keep this short: it
-- runs on a FreeSWITCH event thread.
local uuid = event:getHeader("Unique-ID")
if event:getHeader("reason") ~= "gave_up" or not uuid then return end

local api = freeswitch.API()
local state = (api:executeString("uuid_getvar " .. uuid .. " fsva_state") or ""):gsub("%s+", "")
if state == "connected" then
  freeswitch.consoleLog("warning", "fsva_on_error " .. uuid .. " agent gave up, to fallback\n")
  api:executeString("uuid_transfer " .. uuid .. " fsva_to_fallback XML fsva_internal")
end

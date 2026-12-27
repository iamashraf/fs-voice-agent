-- Ext 5002: put the ESL key on the channel, so the dispatcher can read it from the connect reply.
-- A dialplan "set" would make FreeSWITCH log the value at INFO. Never log the key.
session:setVariable("fsva_esl_key", freeswitch.getGlobalVariable("fsva_esl_key") or "")

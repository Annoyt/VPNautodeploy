-- The waiting front on entry (AGENTS.md §86): the server speaks first.
--
-- One TLS record: an alert, level warning, "unrecognized name". A TLS client
-- skips a warning that comes before the server's hello and goes on with its
-- handshake; a filter that judges a connection by who speaks first sees the
-- server.
local HELLO = "\x15\x03\x01\x00\x02\x01\x70"

core.register_action("speak_first", { "tcp-req" }, function(txn)
    txn.res:send(HELLO)
end, 0)

"""ProxyCommand that lets the server speak first (AGENTS.md §64, §70, §80).

Connect, wait for the server's first line (the SSH banner), hand it to ssh,
then relay both ways. ssh's own banner waits in the stdin pipe until then, so
on the wire the server speaks first.

Why: on a Russian address the filter lets a TCP connection open and then
drops it at the first payload the client sends (TLS ClientHello, QUIC, an
OpenSSH client's banner); a flow whose first bytes come from the server
passes. Entry's addresses got that treatment on 2026-11-19 and 2026-12-15.
The reverse tunnels exit → entry and DE → entry dial through this helper.

    ssh -o ProxyCommand='python3 -I sf_proxycommand.py %h %p' host

Installed as /usr/local/lib/nekovpn-revssh/sf.py by scripts/install_revssh.sh.
Exit status 1 when the server closes before its first line.
"""
import os
import select
import socket
import sys

s = socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=30)
buf = b''
while b'\n' not in buf:
    chunk = s.recv(4096)
    if not chunk:
        sys.exit(1)
    buf += chunk
os.write(1, buf)
s.settimeout(None)
stdin_open = True
while True:
    watch = [s] + ([0] if stdin_open else [])
    ready, _, _ = select.select(watch, [], [])
    if 0 in ready:
        data = os.read(0, 65536)
        if data:
            s.sendall(data)
        else:
            stdin_open = False
            s.shutdown(socket.SHUT_WR)
    if s in ready:
        data = s.recv(65536)
        if not data:
            break
        os.write(1, data)

"""scripts/sf_proxycommand.py — the ProxyCommand that lets the server speak
first (AGENTS.md §64, §70, §80).

The script runs for real against a TCP server on loopback. What is pinned:
nothing the client wrote reaches the server before the server's first line;
the line goes to ssh first, then both ways; a server that closes before its
line is exit 1 with nothing sent; ssh closing its side is a half-close, and
the server's answer still comes back.
"""

import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'scripts' / 'sf_proxycommand.py'
BANNER = b'SSH-2.0-OpenSSH_9.6p1 test\r\n'


class Server:
    """One connection: optional pause, the banner in the given pieces, then a script."""

    def __init__(self, pieces=(BANNER,), pause=0.4, then=None):
        self.sock = socket.socket()
        self.sock.bind(('127.0.0.1', 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.pieces, self.pause, self.then = pieces, pause, then
        self.before_banner = b''
        self.got = b''
        self.error = None
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        try:
            conn, _ = self.sock.accept()
            with conn:
                # Whatever arrives before the banner is what the filter would see first.
                conn.settimeout(self.pause)
                try:
                    while True:
                        chunk = conn.recv(4096)
                        if not chunk:
                            break
                        self.before_banner += chunk
                except socket.timeout:
                    pass
                conn.settimeout(5)
                for piece in self.pieces:
                    conn.sendall(piece)
                    time.sleep(0.05)
                if self.then:
                    self.then(self, conn)
        except Exception as e:      # surfaced by the test
            self.error = e
        finally:
            self.sock.close()

    def read_until(self, conn, marker):
        while marker not in self.got:
            chunk = conn.recv(4096)
            if not chunk:
                break
            self.got += chunk


def run(port, stdin_data=b'', close_stdin=True, timeout=10):
    p = subprocess.Popen([sys.executable, '-I', str(SCRIPT), '127.0.0.1', str(port)],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if stdin_data:
        p.stdin.write(stdin_data)
        p.stdin.flush()
    if close_stdin:
        p.stdin.close()
    return p


def test_the_server_speaks_first_and_the_client_waits():
    def then(srv, conn):
        srv.read_until(conn, b'hello\n')
        conn.sendall(b'pong\n')

    srv = Server(then=then)
    # ssh writes its own banner at once; it must wait in the pipe
    p = run(srv.port, b'SSH-2.0-client\r\nhello\n', close_stdin=False)
    out = b''
    deadline = time.time() + 10
    while b'pong\n' not in out and time.time() < deadline:
        out += p.stdout.read1(4096)
    p.stdin.close()
    p.wait(timeout=10)
    srv.thread.join(timeout=5)
    assert srv.error is None, srv.error
    assert srv.before_banner == b''
    assert srv.got == b'SSH-2.0-client\r\nhello\n'
    assert out == BANNER + b'pong\n'


def test_a_banner_in_pieces_is_handed_over_whole():
    def then(srv, conn):
        srv.read_until(conn, b'x\n')

    srv = Server(pieces=(b'SSH-2.0-', b'Open', b'SSH\r\n'), then=then)
    p = run(srv.port, b'x\n', close_stdin=False)
    first = b''
    while b'\n' not in first:
        first += p.stdout.read1(4096)
    p.stdin.close()
    p.wait(timeout=10)
    srv.thread.join(timeout=5)
    assert first == b'SSH-2.0-OpenSSH\r\n'
    assert srv.before_banner == b'' and srv.got == b'x\n'


def test_a_server_that_closes_before_its_line_is_exit_1_with_nothing_sent():
    srv = Server(pieces=(b'no newline',), then=lambda s, c: None)
    p = run(srv.port, b'SSH-2.0-client\r\n', close_stdin=False)
    rc = p.wait(timeout=10)
    srv.thread.join(timeout=5)
    assert rc == 1
    assert srv.before_banner == b''
    assert p.stdout.read() == b''


def test_ssh_closing_its_side_is_a_half_close_and_the_answer_still_comes():
    def then(srv, conn):
        # read to EOF: the client's half-close, then answer
        while True:
            chunk = conn.recv(4096)
            if not chunk:
                break
            srv.got += chunk
        conn.sendall(b'bye\n')

    srv = Server(then=then)
    p = run(srv.port, close_stdin=False)
    out, _ = p.communicate(input=b'last words\n', timeout=10)   # writes, then closes
    srv.thread.join(timeout=5)
    assert srv.error is None, srv.error
    assert srv.got == b'last words\n'
    assert out == BANNER + b'bye\n'
    assert p.returncode == 0


def test_no_server_is_an_error_not_a_hang():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()                       # nobody listens there now
    p = run(port, close_stdin=False)
    _, err = p.communicate(timeout=10)
    assert p.returncode != 0
    assert b'ConnectionRefusedError' in err


@pytest.mark.parametrize('argv', [[], ['127.0.0.1'], ['127.0.0.1', 'port']])
def test_bad_arguments_fail(argv):
    p = subprocess.run([sys.executable, '-I', str(SCRIPT), *argv], capture_output=True, timeout=10)
    assert p.returncode != 0

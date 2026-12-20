"""A client of the QEMU guest agent, on the host side of a guest's
org.qemu.guest_agent.0 port (a UNIX socket). scripts/qga-exec.py and the
boot tests use it.
"""

import json
import random
import socket


class AgentError(RuntimeError):
    """The agent answered a command with an error."""

    def __init__(self, command: str, error: dict):
        super().__init__(f"{command}: {error.get('class')}: {error.get('desc')}")
        self.error = error


class Agent:
    def __init__(self, path: str, timeout: float):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(timeout)
        self.sock.connect(path)
        self.buf = b""
        self.sync()

    def close(self) -> None:
        self.sock.close()

    def send(self, command: str, arguments: dict | None = None) -> None:
        msg: dict = {"execute": command}
        if arguments is not None:
            msg["arguments"] = arguments
        self.sock.sendall(json.dumps(msg).encode() + b"\n")

    def read(self) -> dict:
        while b"\n" not in self.buf:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("guest agent closed the connection")
            self.buf += chunk
        line, self.buf = self.buf.split(b"\n", 1)
        return json.loads(line.lstrip(b"\xff"))

    def sync(self) -> None:
        # A delimited sync discards whatever an earlier client left behind.
        token = random.randrange(1, 2**31)
        self.sock.sendall(b"\xff")
        self.send("guest-sync-delimited", {"id": token})
        while self.read().get("return") != token:
            pass

    def call(self, command: str, arguments: dict | None = None):
        self.send(command, arguments)
        reply = self.read()
        if "error" in reply:
            raise AgentError(command, reply["error"])
        return reply["return"]

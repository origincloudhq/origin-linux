#!/usr/bin/env python3
"""Run a shell command in a guest through the QEMU guest agent.

    scripts/qga-exec.py SOCKET COMMAND [TIMEOUT]

SOCKET is the host side of the guest's org.qemu.guest_agent.0 port. Prints
the command's output and exits with its status. The boot test uses it to
read a guest's state when SSH does not come up.
"""

import base64
import json
import random
import socket
import sys
import time


class Agent:
    def __init__(self, path, timeout):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(timeout)
        self.sock.connect(path)
        self.buf = b""
        self.sync()

    def send(self, command, arguments=None):
        msg = {"execute": command}
        if arguments is not None:
            msg["arguments"] = arguments
        self.sock.sendall(json.dumps(msg).encode() + b"\n")

    def read(self):
        while b"\n" not in self.buf:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("guest agent closed the connection")
            self.buf += chunk
        line, self.buf = self.buf.split(b"\n", 1)
        return json.loads(line.lstrip(b"\xff"))

    def sync(self):
        # A delimited sync discards whatever an earlier client left behind.
        token = random.randrange(1, 2**31)
        self.sock.sendall(b"\xff")
        self.send("guest-sync-delimited", {"id": token})
        while self.read().get("return") != token:
            pass

    def call(self, command, arguments=None):
        self.send(command, arguments)
        reply = self.read()
        if "error" in reply:
            raise RuntimeError(f"{command}: {reply['error']}")
        return reply["return"]


def main():
    path, command = sys.argv[1], sys.argv[2]
    timeout = float(sys.argv[3]) if len(sys.argv) > 3 else 60
    agent = Agent(path, timeout)
    pid = agent.call("guest-exec", {
        "path": "/bin/sh", "arg": ["-c", command], "capture-output": True,
    })["pid"]
    deadline = time.monotonic() + timeout
    while True:
        status = agent.call("guest-exec-status", {"pid": pid})
        if status["exited"]:
            break
        if time.monotonic() > deadline:
            sys.exit(f"command still running after {timeout:.0f}s")
        time.sleep(0.5)
    for key, stream in (("out-data", sys.stdout), ("err-data", sys.stderr)):
        if key in status:
            stream.write(base64.b64decode(status[key]).decode(errors="replace"))
    sys.exit(status.get("exitcode", 1))


if __name__ == "__main__":
    main()

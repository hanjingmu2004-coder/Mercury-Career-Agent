"""Synchronous stdio client for the MCP initialize-based protocol revisions."""

import json
import os
from queue import Empty, Full, Queue
import subprocess
from threading import Thread
from time import monotonic


VERSION = "2025-11-25"
SUPPORTED = {VERSION, "2025-06-18", "2025-03-26", "2024-11-05"}
MAX_FRAME = 256 * 1024


class MCPError(RuntimeError):
    pass


class PeerError(MCPError):
    """A valid JSON-RPC error, which does not tear down the connection."""


class StdioClient:
    def __init__(self, argv, cwd, timeout):
        self.timeout = timeout
        self.closed = False
        self.sequence = 0
        self.incoming = Queue(maxsize=32)
        env = {
            key: value
            for key, value in os.environ.items()
            if key.upper()
            in {
                "PATH",
                "PATHEXT",
                "SYSTEMROOT",
                "WINDIR",
                "TEMP",
                "TMP",
                "TMPDIR",
                "HOME",
                "USERPROFILE",
                "APPDATA",
                "LOCALAPPDATA",
            }
        }
        self.process = subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        self.reader = Thread(target=self.read_frames, daemon=True)
        self.reader.start()

    def read_frames(self):
        with self.process.stdout as stream:
            try:
                while True:
                    line = stream.readline(MAX_FRAME + 1)
                    if not line:
                        self.incoming.put(None, timeout=0.1)
                        return
                    if len(line) > MAX_FRAME or not line.endswith(b"\n"):
                        self.incoming.put(MCPError("Invalid MCP stdio frame."), timeout=0.1)
                        return
                    self.incoming.put(line, timeout=0.1)
            except Full:
                return
            except OSError:
                try:
                    self.incoming.put_nowait(None)
                except Full:
                    pass

    def send(self, message, deadline):
        if self.closed:
            raise MCPError("MCP service is disconnected.")
        frame = json.dumps({"jsonrpc": "2.0", **message}, allow_nan=False).encode() + b"\n"
        if len(frame) > MAX_FRAME:
            raise MCPError("MCP request exceeds the stdio frame limit.")
        written = Queue(maxsize=1)

        def write():
            try:
                self.process.stdin.write(frame)
                self.process.stdin.flush()
                written.put(True)
            except (OSError, ValueError):
                written.put(False)

        Thread(target=write, daemon=True).start()
        try:
            if not written.get(timeout=max(0, deadline - monotonic())):
                raise MCPError("MCP service is disconnected.")
        except Empty as exc:
            # The peer may have stopped reading stdin. Break the blocked write
            # before attempting graceful stdin closure.
            self.close(kill=True)
            raise MCPError("MCP request timed out.") from exc
        except KeyboardInterrupt:
            self.close(kill=True)
            raise

    def request(self, method, params):
        self.sequence += 1
        request_id = self.sequence
        deadline = monotonic() + self.timeout
        try:
            self.send({"id": request_id, "method": method, "params": params}, deadline)
            while monotonic() < deadline:
                try:
                    frame = self.incoming.get(timeout=max(0, deadline - monotonic()))
                except Empty as exc:
                    self.cancel_request(request_id)
                    raise MCPError("MCP request timed out.") from exc
                if frame is None:
                    raise MCPError("MCP service disconnected before responding.")
                if isinstance(frame, MCPError):
                    raise frame
                try:
                    message = json.loads(frame.decode("utf-8"))
                    # Python's JSON decoder accepts lone surrogates and non-JSON
                    # constants. Keep them out of the registry and model context.
                    json.dumps(message, ensure_ascii=False, allow_nan=False).encode("utf-8")
                except (UnicodeError, ValueError, RecursionError) as exc:
                    raise MCPError("Invalid MCP JSON-RPC message.") from exc
                if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                    raise MCPError("Invalid MCP JSON-RPC message.")
                if isinstance(message.get("method"), str):
                    if "id" in message:
                        reply = (
                            {"result": {}}
                            if message["method"] == "ping"
                            else {"error": {"code": -32601, "message": "Method not supported"}}
                        )
                        self.send({"id": message["id"], **reply}, deadline)
                    continue
                if type(message.get("id")) is not int or message["id"] != request_id:
                    raise MCPError("MCP response ID did not match the request.")
                if ("result" in message) == ("error" in message):
                    raise MCPError("Invalid MCP JSON-RPC response.")
                if "error" in message:
                    error = message["error"]
                    if not isinstance(error, dict) or type(error.get("code")) is not int:
                        raise MCPError("Invalid MCP JSON-RPC error.")
                    raise PeerError(f"MCP request failed with JSON-RPC code {error['code']}.")
                if not isinstance(message["result"], dict):
                    raise MCPError("Invalid MCP result.")
                return message["result"]
            self.cancel_request(request_id)
            raise MCPError("MCP request timed out.")
        except PeerError:
            raise
        except (MCPError, KeyboardInterrupt):
            self.close()
            raise

    def cancel_request(self, request_id):
        """Make a bounded attempt to notify a peer before closing a timed-out session."""
        try:
            self.send(
                {"method": "notifications/cancelled",
                 "params": {"requestId": request_id, "reason": "Request timed out."}},
                monotonic() + min(self.timeout, 0.2),
            )
        except (MCPError, OSError):
            pass

    def initialize(self):
        result = self.request(
            "initialize",
            {
                "protocolVersion": VERSION,
                "capabilities": {},
                "clientInfo": {"name": "Mercury", "version": "0.13.0"},
            },
        )
        version = result.get("protocolVersion")
        if not isinstance(version, str) or version not in SUPPORTED:
            raise MCPError("Unsupported MCP protocol version.")
        capabilities = result.get("capabilities")
        if not isinstance(capabilities, dict) or not isinstance(result.get("serverInfo"), dict):
            raise MCPError("Invalid MCP initialization response.")
        self.send({"method": "notifications/initialized"}, monotonic() + self.timeout)
        return "tools" in capabilities

    def close(self, *, kill=False):
        if self.closed:
            return
        self.closed = True
        process = self.process
        if kill and process.poll() is None:
            process.kill()
        try:
            process.stdin.close()
        except OSError:
            pass
        try:
            process.wait(timeout=0.3)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=0.3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)
        self.reader.join(timeout=0.2)

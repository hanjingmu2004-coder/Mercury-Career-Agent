"""Read Ink control messages independently of the active model request."""

import json
import os
from queue import Queue
from threading import Event, Thread


class DraftTask(str):
    """A task restricted to the plan tool catalog."""


class SpecTask(str):
    """A single task selected by the desktop specification scheduler."""


class InkInput:
    def __init__(self, fd):
        self.lines = Queue()
        self.cancelled = Event()
        # Keep blocking reads off fd 0, which Windows also uses when starting subprocesses.
        Thread(target=self._read, args=(os.dup(fd),), daemon=True).start()

    def _read(self, fd):
        pending = b""
        try:
            while chunk := os.read(fd, 4096):
                pending += chunk
                while b"\n" in pending:
                    line, pending = pending.split(b"\n", 1)
                    if line.rstrip(b"\r") == b"\x1ecancel":
                        self.cancelled.set()
                        self.lines.put(None)  # Wake an approval waiting for input.
                    else:
                        text = line.decode("utf-8").rstrip("\r")
                        if text.startswith(("\x1etask:", "\x1edraft:", "\x1espec:")):
                            prefix, _, payload = text.partition(":")
                            try:
                                task = json.loads(payload)
                            except ValueError:
                                continue
                            if isinstance(task, str):
                                task = task.replace("\x1e", " ")
                                kind = {"\x1edraft": DraftTask, "\x1espec": SpecTask}.get(prefix, str)
                                self.lines.put(kind(task))
                        else:
                            self.lines.put(text)
        except (OSError, UnicodeError):
            pass
        finally:
            os.close(fd)
            self.lines.put(EOFError)

    def read(self, *, approval=False):
        while True:
            line = self.lines.get()
            if line is EOFError:
                self.lines.put(EOFError)
                raise EOFError
            if line is None:
                if approval and self.cancelled.is_set():
                    return None
                continue
            if line.startswith("\x1eapproval:"):
                if approval:
                    return line.removeprefix("\x1eapproval:")
                continue
            if not approval:
                return line

    def check_cancelled(self):
        if self.cancelled.is_set():
            raise KeyboardInterrupt

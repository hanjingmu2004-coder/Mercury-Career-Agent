"""Read Ink control messages independently of the active model request."""

import os
from queue import Queue
from threading import Event, Thread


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
                        self.lines.put(line.decode("utf-8").rstrip("\r"))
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

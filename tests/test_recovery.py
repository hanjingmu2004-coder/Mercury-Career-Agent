"""End-to-end recovery across terminal processes with a scripted local provider."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import subprocess
import sys
from threading import Thread

from mercury.context.budget import TokenBudget
from mercury.execution.config import Settings


def test_small_window_edits_and_recovers_across_cli_processes(tmp_path):
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "--quiet", str(repo)], check=True)
    (repo / "a.py").write_text("value = 1\n", encoding="utf-8")
    (repo / "b.py").write_text("value = 1\n", encoding="utf-8")
    (repo / "verify.py").write_text("from a import value\nassert value == 2\n", encoding="utf-8")
    tasks = [{"title": "Review both call sites", "status": "pending"}]

    def call(name, **arguments):
        return json.dumps({"tool": name, "arguments": arguments})

    replies = iter(
        [
            call("update_tasks", tasks=tasks),
            call("edit_file", path="a.py", old="value = 1", new="value = 2"),
            call("run_command", argv=[sys.executable, "verify.py"]),
            "First edit and verification complete.",
            call("edit_file", path="b.py", old="value = 1", new="value = 2"),
            "Second edit complete.",
            "Recovered prior edits, test outcome, and pending task.",
        ]
    )
    received = []

    class Provider(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append(request["messages"])
            body = json.dumps({"choices": [{"message": {"content": next(replies)}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        env = {
            **os.environ,
            "MERCURY_DEPENDENCY_SANDBOX": "0",
            "MERCURY_SESSION_DB": str(tmp_path / "sessions.db"),
            "MERCURY_LLM_PROVIDER": "compatible",
            "MERCURY_LLM_API_KEY": "local-test",
            "MERCURY_LLM_URL": f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
            "MERCURY_CONTEXT_WINDOW": "6200",
            "MERCURY_OUTPUT_TOKENS": "240",
            "MERCURY_CONTEXT_MARGIN": "256",
            "MERCURY_CONTEXT_TOKENIZER_PATH": "",
            "MERCURY_LLM_TIMEOUT": "5",
        }
        base = ["--workspace", str(repo), "--no-stream"]
        # Simulate interactive approvals in the initial process while keeping the real
        # CLI session storage, permission dispatcher, files and verification command.
        approved = [
            sys.executable,
            "-c",
            "import mercury.cli.main as cli; cli.approve = lambda _: True; raise SystemExit(cli.main())",
        ]

        def run(command, *args):
            result = subprocess.run(
                [*command, *base, *args], env=env, capture_output=True, text=True, timeout=20
            )
            assert result.returncode == 0, result.stderr
            return result.stdout

        try:
            goal = (
                "Update the two modules. " + "background " * 95 + "Keep the public API unchanged."
            )
            run(approved, goal)
            run(approved, "--resume", "latest", "Update b.py. " + "details " * 105)
            cli = [sys.executable, "-m", "mercury"]
            run(cli, "--resume", "latest", "Continue the previous task.")
            raw = json.loads(run(cli, "--export-session", "latest"))
        finally:
            server.shutdown()
            worker.join(timeout=5)

    assert (repo / "a.py").read_text(encoding="utf-8") == "value = 2\n"
    assert (repo / "b.py").read_text(encoding="utf-8") == "value = 2\n"
    assert raw["history"][0][0]["content"] == goal
    assert raw["pending"] is None
    assert raw["tasks"] == tasks
    budget = TokenBudget(Settings(context_window=6200, output_tokens=240, context_margin=256))
    assert all(budget.count(messages) <= budget.limit for messages in received)
    summary = next(m["content"] for m in received[-1] if "Session continuity" in m["content"])
    assert "Keep the public API unchanged." in summary
    assert "Review both call sites" in summary
    assert "a.py" in summary and "b.py" in summary
    assert '"exitCode":0' in summary

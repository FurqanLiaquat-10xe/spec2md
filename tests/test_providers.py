import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from spec2md import assemble, cli, ingest, llm

FX = Path(__file__).parent / "fixtures"
PDF = FX / "pbc_spec.pdf"
MOCK = json.loads((FX / "pbc_mock.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("provider,models,expected", [
    ("gemini", ["models/gemini-2.5-flash", "gemini-3.6-flash", "gemini-3.8-flash", "gemini-3.8-flash-lite",
                "gemini-3.8-pro", "gemini-3.8-flash-image", "text-embedding-004"], "gemini-3.8-flash"),
    ("openai", ["gpt-4o-mini", "gpt-4.1-mini", "gpt-4.1-nano", "gpt-4o-mini-audio-preview", "gpt-4.1-mini-2025-04-14"], "gpt-4.1-mini"),
    ("anthropic", ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-haiku-4-5"], "claude-haiku-5-5"),
    ("xai", ["grok-4", "grok-4-1-fast-non-reasoning", "grok-4-1-fast-reasoning", "grok-imagine-image"], "grok-4-1-fast-non-reasoning"),
    ("deepseek", ["deepseek-flash", "deepseek-v4-pro"], "deepseek-flash"),
    ("kimi", ["kimi-k2", "kimi-k3", "kimi-k3-vision-preview", "moonshot-v1-8k"], "kimi-k3"),
])
def test_pick_model_from_live_list(provider, models, expected):
    assert llm.pick_model(provider, [m.removeprefix("models/") for m in models]) == expected


def test_aliases():
    assert llm.resolve("claude") == "anthropic" and llm.resolve("ChatGPT") == "openai"
    assert llm.resolve("grok") == "xai" and llm.resolve("moonshot") == "kimi" and llm.resolve("google") == "gemini"


def test_missing_key_message(monkeypatch):
    for k in ("XAI_API_KEY",):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(SystemExit, match="XAI_API_KEY"):
        llm.make("grok")


def test_dotenv_does_not_override(tmp_path, monkeypatch):
    monkeypatch.setenv("KEEP_ME", "shell")
    monkeypatch.delenv("NEW_KEY", raising=False)
    env = tmp_path / ".env"
    env.write_text('# comment\nexport NEW_KEY="abc"\nKEEP_ME=file\n', encoding="utf-8")
    llm.load_dotenv(env)
    assert os.environ["NEW_KEY"] == "abc" and os.environ["KEEP_ME"] == "shell"


class Fake(BaseHTTPRequestHandler):
    """Behaves like a picky cloud API: lists models, rate-limits once, rejects some params."""
    seen: list = []
    state = {"rate_limited": False}

    def _send(self, code, obj, headers=None):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        assert self.headers["Authorization"] == "Bearer test-key"
        self._send(200, {"data": [{"id": "models/gemini-3.6-flash"}, {"id": "models/gemini-3.8-flash"},
                                  {"id": "models/gemini-3.8-flash-lite"}, {"id": "models/gemini-3.8-pro"}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Fake.seen.append(body)
        if not Fake.state["rate_limited"]:
            Fake.state["rate_limited"] = True
            return self._send(429, {"error": "slow down"}, {"Retry-After": "0"})
        if "max_tokens" in body:
            return self._send(400, {"error": {"message": "Unsupported parameter: 'max_tokens'. Use 'max_completion_tokens' instead."}})
        if "response_format" in body:
            return self._send(400, {"error": {"message": "response_format is not supported by this model"}})
        user = body["messages"][1]["content"]
        content = next((json.dumps(r["reply"]) for r in MOCK if r["match"] in user), "{}")
        self._send(200, {"choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                         "usage": {"prompt_tokens": 10, "completion_tokens": 5}})

    def log_message(self, *a):
        pass


def test_cloud_preset_auto_pick_retry_and_param_adaptation(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    Fake.seen.clear()
    Fake.state["rate_limited"] = False
    srv = HTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        out = tmp_path / "g"
        rc = cli.main(["convert", str(PDF), "-o", str(out), "-p", "google",
                       "--base-url", f"http://127.0.0.1:{srv.server_port}/v1beta/openai"])
        assert rc == 0
        run = json.loads((out / ".spec2md" / "run.json").read_text(encoding="utf-8"))
        assert run["provider"] == "gemini" and run["model"] == "gemini-3.8-flash"
        assert run["usage"]["calls"] == 4
        last = Fake.seen[-1]
        assert "max_completion_tokens" in last and "response_format" not in last
        assert last.get("reasoning_effort") == "low" and last["model"] == "gemini-3.8-flash"
        assert "Ingress FSM" in (out / "SPEC_GUIDE.md").read_text(encoding="utf-8")
    finally:
        srv.shutdown()


def test_auth_error_stops_run(tmp_path, monkeypatch):
    class Deny(BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_response(401)
            self.end_headers()
            self.wfile.write(b'{"error":"invalid key"}')

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Deny)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with pytest.raises(SystemExit, match="401"):
            cli.main(["convert", str(PDF), "-o", str(tmp_path / "g"), "-p", "deepseek", "-m", "deepseek-flash",
                      "--base-url", f"http://127.0.0.1:{srv.server_port}"])
    finally:
        srv.shutdown()


def test_command_provider_any_cli(tmp_path):
    script = tmp_path / "fake model.py"   # space in the path on purpose
    script.write_text("import sys, json\nsys.stdin.read()\nprint(json.dumps({'issues': []}))\n", encoding="utf-8")
    p = llm.make("command", command=f'"{sys.executable}" "{script}"')
    assert json.loads(p.ask("sys", "user")) == {"issues": []}


def test_spec_on_other_drive_links_by_uri(tmp_path, monkeypatch):
    doc = ingest.load(PDF, "basic")

    def boom(*a, **k):
        raise ValueError("path is on mount 'D:', start on mount 'C:'")
    monkeypatch.setattr(assemble.os.path, "relpath", boom)
    w = assemble.Writer(doc, tmp_path, PDF)
    assert w.spec_rel.startswith("file:///")


def test_providers_command(capsys):
    assert cli.main(["providers"]) == 0
    out = capsys.readouterr().out
    for name in ("gemini", "anthropic", "openai", "xai", "kimi", "deepseek", "openrouter"):
        assert name in out

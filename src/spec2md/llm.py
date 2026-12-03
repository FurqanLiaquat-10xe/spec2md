"""Model providers. Standard library only: nothing to install, no local model needed.

Cloud models are called directly over HTTPS with your API key. Every provider
below except Anthropic speaks the OpenAI chat-completions format, so one client
covers them. Run `spec2md providers` to see the list and which keys are set,
and `spec2md models -p <provider>` to see the provider's live model list.

If --model is not given, Spec2MD asks the provider for its live model list and
picks a fast, low-cost model, so the defaults do not go stale.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

# name: base URL, API-key env vars, model preference (regexes, first match wins),
#       exclusions, fallback model, extra request fields, aliases
PROVIDERS: dict[str, dict] = {
    "openai": {"url": "https://api.openai.com/v1", "keys": ["OPENAI_API_KEY"], "aka": ["chatgpt", "gpt"],
               "prefer": [r"^gpt-[\d.]+-mini$", r"^gpt-[\d.]+o?-mini$", r"^gpt-.*-mini$"],
               "exclude": r"audio|realtime|search|transcribe|tts|image|embed|instruct|codex|nano",
               "fallback": "gpt-4o-mini", "chunk": 8000, "site": "https://platform.openai.com/api-keys"},
    "gemini": {"url": "https://generativelanguage.googleapis.com/v1beta/openai", "keys": ["GEMINI_API_KEY", "GOOGLE_API_KEY"],
               "aka": ["google"], "prefer": [r"^gemini-[\d.]+-flash$", r"^gemini-[\d.]+-flash-latest$", r"^gemini-[\d.]+-flash"],
               "exclude": r"lite|image|tts|live|audio|embed|exp|thinking|native", "fallback": "gemini-2.5-flash",
               # Free-tier quotas are per model: Flash-Lite has its own (usually larger) quota.
               "also": [r"^gemini-[\d.]+-flash-lite$", r"^gemini-flash-lite-latest$"], "chunk": 12000,
               "extra": {"reasoning_effort": "low"}, "site": "https://aistudio.google.com/apikey"},
    "anthropic": {"url": "https://api.anthropic.com", "keys": ["ANTHROPIC_API_KEY"], "aka": ["claude"], "native": "anthropic",
                  "prefer": [r"^claude-haiku-[\d-]+$", r"haiku"], "exclude": r"^$", "fallback": "claude-haiku-5-5", "chunk": 8000,
                  "site": "https://console.anthropic.com/settings/keys"},
    "xai": {"url": "https://api.x.ai/v1", "keys": ["XAI_API_KEY"], "aka": ["grok"],
            "prefer": [r"^grok-[\d.-]+-fast-non-reasoning$", r"^grok-[\d.-]+-fast$", r"^grok-[\d.]+$"],
            "exclude": r"image|vision|imagine|code|mini", "fallback": "grok-4", "chunk": 8000, "site": "https://console.x.ai"},
    "deepseek": {"url": "https://api.deepseek.com", "keys": ["DEEPSEEK_API_KEY"], "aka": [],
                 "prefer": [r"^deepseek-flash$", r"^deepseek-v[\d.]+-flash$", r"^deepseek-chat$"],
                 "exclude": r"vision|reasoner", "fallback": "deepseek-flash", "chunk": 8000, "site": "https://platform.deepseek.com/api_keys"},
    "kimi": {"url": "https://api.moonshot.ai/v1", "keys": ["MOONSHOT_API_KEY", "KIMI_API_KEY"], "aka": ["moonshot"],
             "prefer": [r"^kimi-k\d+$", r"^kimi-k[\d.]+"], "exclude": r"vision|preview", "fallback": "kimi-k3", "chunk": 8000,
             "site": "https://platform.kimi.ai"},
    "openrouter": {"url": "https://openrouter.ai/api/v1", "keys": ["OPENROUTER_API_KEY"], "aka": [],
                   "prefer": [], "fallback": "", "site": "https://openrouter.ai/keys",
                   "note": "hundreds of models incl. open-source; `spec2md models -p openrouter --free` lists $0 ones"},
    "groq": {"url": "https://api.groq.com/openai/v1", "keys": ["GROQ_API_KEY"], "aka": [],
             "prefer": [r"^llama-[\d.]+-70b-versatile$", r"gpt-oss-120b"], "exclude": r"guard|whisper|tts",
             "fallback": "llama-3.3-70b-versatile", "site": "https://console.groq.com/keys"},
    "mistral": {"url": "https://api.mistral.ai/v1", "keys": ["MISTRAL_API_KEY"], "aka": [],
                "prefer": [r"^mistral-small-latest$", r"^mistral-medium-latest$"], "exclude": r"embed|ocr|moderation",
                "fallback": "mistral-small-latest", "site": "https://console.mistral.ai/api-keys"},
    "together": {"url": "https://api.together.xyz/v1", "keys": ["TOGETHER_API_KEY"], "aka": [], "prefer": [],
                 "fallback": "", "site": "https://api.together.ai/settings/api-keys"},
    "huggingface": {"url": "https://router.huggingface.co/v1", "keys": ["HF_TOKEN", "HUGGINGFACE_API_KEY"], "aka": ["hf"],
                    "prefer": [], "fallback": "", "site": "https://huggingface.co/settings/tokens"},
    "cerebras": {"url": "https://api.cerebras.ai/v1", "keys": ["CEREBRAS_API_KEY"], "aka": [],
                 "prefer": [r"gpt-oss-120b", r"llama"], "exclude": r"^$", "fallback": "", "site": "https://cloud.cerebras.ai"},
    "github": {"url": "https://models.github.ai/inference", "keys": ["GITHUB_TOKEN"], "aka": ["github-models"],
               "prefer": [], "fallback": "openai/gpt-4.1-mini", "site": "https://github.com/settings/tokens", "no_list": True},
    # Optional: models you run yourself (not required).
    "ollama": {"url": "http://localhost:11434/v1", "keys": [], "aka": [], "prefer": [], "fallback": "", "local": True},
    "lmstudio": {"url": "http://localhost:1234/v1", "keys": [], "aka": [], "prefer": [], "fallback": "", "local": True},
    "vllm": {"url": "http://localhost:8000/v1", "keys": [], "aka": [], "prefer": [], "fallback": "", "local": True},
    "llamacpp": {"url": "http://localhost:8080/v1", "keys": [], "aka": [], "prefer": [], "fallback": "", "local": True},
}
ALIASES = {a: name for name, p in PROVIDERS.items() for a in p.get("aka", [])}
RETRY_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 529}


def resolve(name: str) -> str:
    name = (name or "none").lower()
    return ALIASES.get(name, name)


def est_tokens(text: str) -> int:
    """Cheap, model-agnostic estimate (~4 characters per token)."""
    return max(1, len(text) // 4)


def load_dotenv(*paths: Path) -> None:
    """Read KEY=VALUE lines from .env files; never overrides variables already set."""
    for p in paths:
        try:
            lines = p.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        for ln in lines:
            ln = ln.strip()
            if not ln or ln.startswith("#") or "=" not in ln:
                continue
            k, v = ln.split("=", 1)
            k = k.strip().removeprefix("export ").strip()
            v = v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v


def find_key(provider: str) -> tuple[str, str]:
    for k in PROVIDERS.get(provider, {}).get("keys", []):
        if os.environ.get(k):
            return os.environ[k], k
    return "", ""


@dataclass
class Usage:
    calls: int = 0
    cache_hits: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    estimated: bool = False
    log: list = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"calls": self.calls, "cache_hits": self.cache_hits, "tokens_in": self.tokens_in,
                "tokens_out": self.tokens_out, "estimated": self.estimated}


class ProviderError(RuntimeError):
    pass


class QuotaExhausted(ProviderError):
    """Daily quota or credit used up for every model we may use: stop calling, keep partial results."""


def classify(code: int, body: str, retry_after: str | None) -> tuple[str, float | None]:
    """Sort an error into: minute (wait, then retry), day (switch model or stop),
    credit (stop), busy (server overload: back off, then try another model)."""
    b = body.lower().replace(" ", "")
    wait = None
    m = re.search(r"retryin([\d.]+)s", b) or re.search(r'"retrydelay":"([\d.]+)s"', b)
    if m:
        wait = float(m.group(1))
    elif retry_after and retry_after.replace(".", "", 1).isdigit():
        wait = float(retry_after)
    if code == 429:
        if "perday" in b or "requestsperday" in b or "dailylimit" in b or "per_day" in b:
            return "day", wait
        if "insufficient_quota" in b or "creditbalance" in b:
            return "credit", wait
        if "perminute" in b or "per_minute" in b or wait is not None:
            return "minute", wait
        return "busy", wait
    return "busy", wait


class Provider:
    name = "none"
    model = ""

    def __init__(self, cache_dir: Path | None = None, rpm: float = 0, retries: int = 6, max_wait: float = 300,
                 fallbacks: list[str] | None = None):
        self.usage = Usage()
        self.cache_dir = cache_dir
        self.min_gap = 60.0 / rpm if rpm else 0.0
        self.retries = retries
        self.max_wait = max_wait
        self.fallbacks = list(fallbacks or [])
        self.events: list[str] = []          # shown in the guide's coverage section
        self._recent: list[float] = []       # request start times in the last minute
        self._last = 0.0
        if cache_dir:
            cache_dir.mkdir(parents=True, exist_ok=True)

    @property
    def enabled(self) -> bool:
        return self.name != "none"

    def note(self, msg: str) -> None:
        self.events.append(msg)
        print(f"    ... {msg}", file=sys.stderr, flush=True)

    def ask(self, system: str, user: str, max_out: int = 1500, tag: str = "") -> str:
        # The cache key ignores which fallback model answered, so a resumed run reuses every finished chunk.
        key = hashlib.sha256(f"{self.name}|{getattr(self, 'cache_id', '') or self.base_model}|{system}|{user}".encode()).hexdigest()[:32]
        cf = self.cache_dir / f"{key}.json" if self.cache_dir else None
        if cf and cf.exists():
            self.usage.cache_hits += 1
            return json.loads(cf.read_text(encoding="utf-8"))["text"]
        t0 = time.time()
        text, tin, tout = self._with_retries(system, user, max_out)
        if tin is None:
            tin, tout, self.usage.estimated = est_tokens(system + user), est_tokens(text), True
        self.usage.calls += 1
        self.usage.tokens_in += tin
        self.usage.tokens_out += tout or 0
        self.usage.log.append({"tag": tag, "model": self.model, "in": tin, "out": tout, "s": round(time.time() - t0, 1)})
        if cf:
            cf.write_text(json.dumps({"text": text, "model": self.model}, ensure_ascii=False), encoding="utf-8")
        return text

    @property
    def base_model(self) -> str:
        return getattr(self, "_base_model", "") or self.model

    def _throttle(self) -> None:
        now = time.time()
        if self.min_gap:
            wait = self._last + self.min_gap - now
            if wait > 0:
                time.sleep(wait)
        self._last = time.time()
        self._recent = [t for t in self._recent if self._last - t < 60] + [self._last]

    def _switch_model(self, why: str) -> bool:
        if not self.fallbacks:
            return False
        old, self.model = self.model, self.fallbacks.pop(0)
        if not getattr(self, "_base_model", ""):
            self._base_model = old
        self.note(f"{why} for {old}; switching to {self.model}")
        return True

    def _with_retries(self, system, user, max_out):
        delay, busy_streak, attempt = 2.0, 0, 0
        while True:
            self._throttle()
            try:
                return self._complete(system, user, max_out)
            except urllib.error.HTTPError as e:
                try:
                    body = e.read().decode("utf-8", "replace")
                except Exception:  # noqa: BLE001
                    body = ""
                if e.code not in RETRY_STATUS:
                    raise ProviderError(_http_msg(self, e.code, body)) from e
                kind, wait = classify(e.code, body, e.headers.get("Retry-After") if e.headers else None)
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                kind, wait = "net", None
                if attempt >= self.retries:
                    raise ProviderError(f"{self.name}: cannot reach the server ({e}). Check the network/proxy.") from e
            attempt += 1
            if kind == "credit":
                if self._switch_model("no credit"):
                    continue
                raise QuotaExhausted(f"{self.name}: the account has no credit left for {self.model}.")
            if kind == "day" or (wait is not None and wait > self.max_wait):
                if self._switch_model("daily quota used up"):
                    attempt, busy_streak, delay = 0, 0, 2.0
                    continue
                raise QuotaExhausted(f"{self.name}: daily quota used up for {self.model}. "
                                     "Finished sections are cached: run the same command again after the quota "
                                     "resets (Gemini: midnight Pacific time) and only the rest is sent.")
            if kind == "minute":
                # Learn the real limit from what we managed this minute (needs a few requests to know).
                if len(self._recent) >= 3:
                    rpm = len(self._recent) - 1
                    if not self.min_gap or 60.0 / rpm > self.min_gap:
                        self.min_gap = 60.0 / rpm
                        self.note(f"{self.name} per-minute limit reached; slowing to {rpm} requests/min")
                wait = wait if wait is not None else max(self.min_gap, 15.0)
            elif kind in ("busy", "net"):
                busy_streak += 1
                if busy_streak >= 3 and self._switch_model("server overloaded (503/429)"):
                    attempt, busy_streak, delay = 0, 0, 2.0
                    continue
                wait = wait if wait is not None else delay
                delay = min(delay * 2, 60)
            if attempt > self.retries + (6 if kind == "minute" else 0):
                if self._switch_model("still failing"):
                    attempt, busy_streak, delay = 0, 0, 2.0
                    continue
                raise ProviderError(f"{self.name}: gave up after {attempt} attempts ({kind}).")
            label = {"minute": "rate limit (per minute)", "busy": "server busy/overloaded", "net": "network error"}[kind]
            print(f"    ... {self.name} {label}; retrying in {wait:.0f}s", file=sys.stderr, flush=True)
            time.sleep(min(wait, self.max_wait))

    def _complete(self, system: str, user: str, max_out: int):
        raise NotImplementedError


def _http_msg(p: "Provider", code: int, body: str) -> str:
    body = body[:400]
    hint = ""
    if code in (401, 403):
        keys = PROVIDERS.get(p.name, {}).get("keys", [])
        hint = f" Check your API key{(' (' + ' or '.join(keys) + ')') if keys else ''}."
    elif code == 404 or ("model" in body.lower() and "not" in body.lower()):
        hint = f" Model '{p.model}' may not exist: run `spec2md models -p {p.name}`."
    elif code == 402:
        hint = " The account has no credit or this model is not on your plan."
    return f"{p.name}: HTTP {code} {body}{hint}"


class NoModel(Provider):
    name = "none"


def _request(url: str, body: dict | None, headers: dict, timeout: int) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if body is not None else "GET",
                                 headers={"Content-Type": "application/json", "User-Agent": "spec2md", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


class OpenAICompat(Provider):
    """Any OpenAI-compatible chat-completions API. Adapts to what each server accepts."""
    name = "openai"

    def __init__(self, model: str, base_url: str, api_key: str = "", extra: dict | None = None, timeout: int = 600, **kw):
        super().__init__(**kw)
        self.model, self.base, self.key, self.timeout = model, base_url.rstrip("/"), api_key, timeout
        self.opts = {"temperature": 0, "response_format": {"type": "json_object"}, **(extra or {})}
        self.max_key = "max_tokens"

    def _headers(self):
        return {"Authorization": f"Bearer {self.key}"} if self.key else {}

    def _complete(self, system, user, max_out):
        for _ in range(6):  # drop/rename parameters the server rejects
            body = {"model": self.model, self.max_key: max_out,
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}], **self.opts}
            try:
                d = _request(f"{self.base}/chat/completions", body, self._headers(), self.timeout)
            except urllib.error.HTTPError as e:
                if e.code not in (400, 422):
                    raise
                msg = e.read().decode("utf-8", "replace").lower()
                if self.max_key == "max_tokens" and "max_tokens" in msg and "max_completion_tokens" in msg:
                    self.max_key = "max_completion_tokens"
                    continue
                dropped = next((k for k in list(self.opts) if k in msg or k.replace("_", " ") in msg), None)
                if dropped is None and "response_format" in self.opts and ("json" in msg or "format" in msg):
                    dropped = "response_format"
                if dropped is None:
                    raise ProviderError(f"{self.name}: HTTP {e.code} {msg[:400]}") from e
                self.opts.pop(dropped)
                continue
            choice = (d.get("choices") or [{}])[0]
            content = choice.get("message", {}).get("content") or ""
            if isinstance(content, list):  # some servers return content parts
                content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
            if not content.strip() and choice.get("finish_reason") == "length" and max_out < 12000:
                max_out *= 3  # reasoning models can spend the budget thinking; give them room once
                continue
            u = d.get("usage") or {}
            return content, u.get("prompt_tokens"), u.get("completion_tokens")
        raise ProviderError(f"{self.name}: the server rejected every request variant")

    def list_models(self) -> list[dict]:
        d = _request(f"{self.base}/models", None, self._headers(), 60)
        items = d.get("data") or d.get("models") or []
        out = []
        for m in items:
            mid = str(m.get("id") or m.get("name") or "").removeprefix("models/")
            if mid:
                out.append({"id": mid, "pricing": m.get("pricing"), "context": m.get("context_length")})
        return out


class Anthropic(Provider):
    name = "anthropic"

    def __init__(self, model: str, api_key: str, base_url: str = "https://api.anthropic.com", timeout: int = 600, **kw):
        super().__init__(**kw)
        self.model, self.key, self.base, self.timeout = model, api_key, base_url.rstrip("/"), timeout

    def _headers(self):
        return {"x-api-key": self.key, "anthropic-version": "2023-06-01"}

    def _complete(self, system, user, max_out):
        body = {"model": self.model, "max_tokens": max_out, "temperature": 0, "system": system,
                "messages": [{"role": "user", "content": user}]}
        d = _request(f"{self.base}/v1/messages", body, self._headers(), self.timeout)
        text = "".join(b.get("text", "") for b in d.get("content", []) if b.get("type") == "text")
        u = d.get("usage") or {}
        return text, u.get("input_tokens"), u.get("output_tokens")

    def list_models(self) -> list[dict]:
        d = _request(f"{self.base}/v1/models?limit=100", None, self._headers(), 60)
        return [{"id": m["id"], "pricing": None, "context": None} for m in d.get("data", [])]


class Command(Provider):
    name = "command"

    def __init__(self, command: str, timeout: int = 900, **kw):
        super().__init__(**kw)
        self.cmd, self.timeout = command, timeout
        # Show only the program name (e.g. "claude"): the full command line can hold paths, flags or tokens
        # and must not end up in a guide that gets shared. The cache still tells different commands apart.
        first = (shlex.split(command, posix=os.name != "nt") or ["command"])[0].strip('"')
        self.model = re.sub(r"\.(exe|cmd|bat|py)$", "", Path(first).name, flags=re.I) or "command"
        self.cache_id = hashlib.sha256(command.encode()).hexdigest()[:16]

    def _complete(self, system, user, max_out):
        args = shlex.split(self.cmd, posix=os.name != "nt")
        if os.name == "nt":
            args = [a.strip('"') for a in args]
        p = subprocess.run(args, input=f"{system}\n\n{user}", capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=self.timeout, shell=False)
        if p.returncode != 0:
            raise ProviderError(f"command failed ({p.returncode}): {p.stderr[:300]}")
        return p.stdout, None, None


class Mock(Provider):
    """Replies from a JSON file: [{"match": "substring of prompt", "reply": {...}}, ...]."""
    name = "mock"

    def __init__(self, path: str, **kw):
        super().__init__(**kw)
        self.model = Path(path).name
        self.rules = json.loads(Path(path).read_text(encoding="utf-8"))

    def _complete(self, system, user, max_out):
        for r in self.rules:
            if r["match"] in user:
                return json.dumps(r["reply"]), None, None
        return "{}", None, None


def _version_key(mid: str):
    return tuple(int(x) for x in re.findall(r"\d+", mid)[:4]) or (0,)


def rank_models(name: str, models: list[str]) -> list[str]:
    """Fast, low-cost models from the live list, best first; then same-family fallbacks."""
    cfg = PROVIDERS[name]
    excl = re.compile(cfg.get("exclude", r"^$"), re.I)
    usable = [m for m in models if not excl.search(m)]
    out: list[str] = []
    for rx in cfg.get("prefer", []):
        for m in sorted((m for m in usable if re.search(rx, m, re.I)), key=_version_key, reverse=True):
            if m not in out:
                out.append(m)
    for rx in cfg.get("also", []):
        for m in sorted((m for m in models if re.search(rx, m, re.I)), key=_version_key, reverse=True):
            if m not in out:
                out.append(m)
    return out


def pick_model(name: str, models: list[str]) -> str:
    """Choose a fast, low-cost model from the provider's live list."""
    ranked = rank_models(name, models)
    return ranked[0] if ranked else ""


def make(provider: str, model: str = "", base_url: str = "", api_key: str = "", command: str = "",
         mock: str = "", cache_dir: Path | None = None, rpm: float = 0, log=None,
         fallbacks: list[str] | None = None, max_wait: float = 300) -> Provider:
    name = resolve(provider)
    kw = {"cache_dir": cache_dir, "rpm": rpm, "max_wait": max_wait, "fallbacks": fallbacks}
    log = log or (lambda *a: None)
    if name == "none":
        return NoModel(None)
    if name == "command":
        if not command:
            raise SystemExit('--command is required, e.g. --command "llm -m gemini-flash"')
        return Command(command, **kw)
    if name == "mock":
        return Mock(mock, **kw)
    if name == "custom":
        name = "openai"
        if not base_url:
            raise SystemExit("--provider custom needs --base-url")
    if name not in PROVIDERS:
        raise SystemExit(f"Unknown provider '{provider}'. Run `spec2md providers` to see the list.")
    cfg = PROVIDERS[name]
    key, key_name = (api_key, "") if api_key else find_key(name)
    if cfg["keys"] and not key and not base_url:
        raise SystemExit(f"No API key for {name}. Set {' or '.join(cfg['keys'])} (in your shell or a .env file). "
                         f"Get one at {cfg.get('site', 'the provider console')}.")
    if cfg.get("native") == "anthropic":
        p: Provider = Anthropic(model or "", key, base_url or cfg["url"], **kw)
    else:
        p = OpenAICompat(model or "", base_url or cfg["url"], key, cfg.get("extra"), **kw)
    p.name = name
    if not model:
        ranked: list[str] = []
        if cfg.get("prefer") and not cfg.get("no_list"):
            try:
                ranked = rank_models(name, [m["id"] for m in p.list_models()])
            except Exception as e:  # noqa: BLE001
                log(f"      could not list {name} models ({e}); using the fallback")
        ranked = ranked or ([cfg["fallback"]] if cfg.get("fallback") else [])
        if not ranked:
            raise SystemExit(f"{name} hosts many models; choose one with --model. See `spec2md models -p {name}`.")
        p.model = ranked[0]
        if fallbacks is None:  # automatic: other models of the same family, used only on quota/overload errors
            p.fallbacks = ranked[1:4]
        log(f"      {name}: using model {p.model} (override with --model)"
            + (f"; fallbacks on quota/overload: {', '.join(p.fallbacks)}" if p.fallbacks else ""))
    return p


def default_chunk(provider: str) -> int:
    """Big-context models get bigger chunks: fewer requests, which matters most on free tiers."""
    return PROVIDERS.get(resolve(provider), {}).get("chunk", 3000)


def parse_json(text: str) -> dict:
    """Tolerant JSON parsing: strips code fences/thinking text, takes the outermost object."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    try:
        v = json.loads(text)
        return v if isinstance(v, dict) else {}
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object in reply")
    depth, in_str, esc = 0, False, False
    for i in range(start, len(text)):
        c = text[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return json.loads(re.sub(r",\s*([}\]])", r"\1", text[start:i + 1]))
    raise ValueError("unterminated JSON object in reply")

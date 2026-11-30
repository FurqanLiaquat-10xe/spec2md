"""spec2md command line (Linux, Windows, macOS)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import tomllib
from pathlib import Path

from . import __version__, assemble, deterministic, extract, ingest, ir, llm

DEFAULTS = {"provider": "none", "model": "", "base_url": "", "api_key_env": "", "command": "", "mock": "",
            "budget": 60000, "chunk_tokens": 3000, "parser": "auto", "vlm": False, "animate": False, "rpm": 0}


def _safe_console() -> None:
    # Windows consoles may not be UTF-8: never crash on a character from the spec.
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass


def _config(path: str | None) -> dict:
    cfg = dict(DEFAULTS)
    for env, key in (("SPEC2MD_PROVIDER", "provider"), ("SPEC2MD_MODEL", "model"), ("SPEC2MD_BASE_URL", "base_url")):
        if os.environ.get(env):
            cfg[key] = os.environ[env]
    p = Path(path) if path else Path("spec2md.toml")
    if p.exists():
        cfg.update(tomllib.loads(p.read_text(encoding="utf-8")).get("spec2md", {}))
    elif path:
        raise SystemExit(f"Config file not found: {path}")
    return cfg


PROVIDER_HELP = ("gemini | anthropic (claude) | openai (chatgpt) | xai (grok) | kimi | deepseek | openrouter | groq | "
                 "mistral | together | huggingface | cerebras | github | custom | command | none. "
                 "Optional self-hosted: ollama | lmstudio | vllm | llamacpp")


def _args(argv):
    ap = argparse.ArgumentParser(prog="spec2md", description="Turn a spec into an easy-to-understand Markdown guide.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("spec", help="PDF, DOCX, HTML, MD or TXT")
        p.add_argument("-o", "--out", help="output folder (default: <spec name>_guide)")
        p.add_argument("--config", help="TOML file with a [spec2md] table (default: ./spec2md.toml if present)")
        p.add_argument("--parser", choices=["auto", "docling", "basic"])
        p.add_argument("--vlm", action="store_true", default=None, help="Docling VLM pipeline (scanned or hard PDFs)")

    def model_args(p):
        p.add_argument("-p", "--provider", help=PROVIDER_HELP)
        p.add_argument("-m", "--model", help="model id; omit to auto-pick a fast, low-cost model from the live list")
        p.add_argument("--base-url", help="OpenAI-compatible base URL (for 'custom' or to override a preset)")
        p.add_argument("--api-key-env", help="name of the env var holding the API key (default: the provider's usual one)")

    c = sub.add_parser("convert", help="full pipeline -> SPEC_GUIDE.md")
    common(c)
    model_args(c)
    c.add_argument("--command", help='for --provider command: any CLI that reads stdin, e.g. "llm -m gemini-flash"')
    c.add_argument("--mock", help="for --provider mock: JSON reply file")
    c.add_argument("--budget", type=int, help="max input tokens sent to the model (default 60000)")
    c.add_argument("--chunk-tokens", type=int, help="max tokens per model call (default 3000)")
    c.add_argument("--rpm", type=float, help="max requests per minute (use for free tiers, e.g. 10)")
    c.add_argument("--animate", action="store_true", default=None, help="write GIF walkthroughs")
    c.add_argument("--section", action="append", help="convert only matching chapter/section(s), e.g. --section 3 --section A.3 (repeatable)")
    c.add_argument("--pages", help="convert only these 1-based pages, e.g. 17-52 or 17-52,106")
    c.add_argument("--spec-url", help="link citations to this URL (e.g. the published PDF) instead of the local file")
    c.add_argument("--dry-run", action="store_true", help="show what would be sent and the token estimate; call no model")
    c.add_argument("--no-cache", action="store_true", help="ignore cached model answers")

    i = sub.add_parser("ingest", help="parse only; write doc.json and a raw Markdown dump")
    common(i)

    o = sub.add_parser("outline", help="list chapters and sections with page numbers and token counts")
    common(o)
    o.add_argument("--depth", type=int, default=3, help="max heading level to show (default 3)")

    sub.add_parser("providers", help="list supported providers and which API keys are set")

    m = sub.add_parser("models", help="list a provider's live models")
    model_args(m)
    m.add_argument("--free", action="store_true", help="OpenRouter: only models priced at $0")
    return ap.parse_args(argv)


def _providers() -> int:
    print(f"{'provider':12} {'aliases':16} {'API key env var':34} {'key set':8} default model")
    for name, p in llm.PROVIDERS.items():
        _, found = llm.find_key(name)
        keys = " / ".join(p["keys"]) or "(none: self-hosted)"
        auto = "auto-pick from live list" if p.get("prefer") and not p.get("no_list") else (p.get("fallback") or "choose with --model")
        print(f"{name:12} {','.join(p.get('aka', [])):16} {keys:34} {('yes' if found else '-'):8} {auto}")
    print("\nAlso: custom (--base-url, any OpenAI-compatible API), command (any CLI), none (0 tokens).")
    print("Keys can live in a .env file next to where you run spec2md, or in ~/.spec2md.env.")
    return 0


def _models(a, cfg) -> int:
    name = llm.resolve(a.provider or cfg["provider"])
    key = os.environ.get(a.api_key_env, "") if a.api_key_env else ""
    p = llm.make(name, "list-only", a.base_url or cfg["base_url"], key)
    if not hasattr(p, "list_models"):
        raise SystemExit(f"{name} cannot list models")
    try:
        models = p.list_models()
    except Exception as e:  # noqa: BLE001
        raise SystemExit(f"Could not list models: {e}")
    if a.free:
        models = [m for m in models if isinstance(m.get("pricing"), dict)
                  and all(str(v) in ("0", "0.0", "") for k, v in m["pricing"].items() if k in ("prompt", "completion"))]
    pick = llm.pick_model(name, [m["id"] for m in models]) if name in llm.PROVIDERS else ""
    for m in sorted(models, key=lambda m: m["id"]):
        print(("* " if m["id"] == pick else "  ") + m["id"] + (f"  (ctx {m['context']})" if m.get("context") else ""))
    if pick:
        print(f"\n* = what spec2md picks when --model is omitted")
    return 0


def _parse_pages(raw: str) -> set[int]:
    pages: set[int] = set()
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            lo, hi = int(a), int(b)
            pages.update(range(min(lo, hi), max(lo, hi) + 1))
        else:
            pages.add(int(part))
    return pages


def _load_or_cache(spec: Path, work: Path, parser: str, vlm: bool, no_cache: bool, log) -> ir.SpecDoc:
    st = spec.stat()
    sig = {"path": str(spec.resolve()), "size": st.st_size, "mtime_ns": st.st_mtime_ns, "parser": parser, "vlm": vlm}
    doc_f, sig_f = work / "doc.json", work / "doc.meta.json"
    if not no_cache and doc_f.exists() and sig_f.exists():
        try:
            if json.loads(sig_f.read_text(encoding="utf-8")) == sig:
                doc = ir.SpecDoc.from_json(doc_f.read_text(encoding="utf-8"))
                log(f"[1/5] Loaded cached parse for {spec.name} ({doc.pages} pages, {len(doc.sections) - 1} sections, {doc.parser})")
                return doc
        except Exception:  # noqa: BLE001
            pass
    log(f"[1/5] Parsing {spec.name} ...")
    doc = ingest.load(spec, parser, vlm)
    doc_f.write_text(doc.to_json(), encoding="utf-8")
    sig_f.write_text(json.dumps(sig), encoding="utf-8")
    log(f"      {doc.pages} pages, {len(doc.sections) - 1} sections, {len(doc.tables)} tables, {len(doc.lines)} lines ({doc.parser})")
    return doc


def _outline(doc: ir.SpecDoc, depth: int) -> int:
    tok_by_sec: dict[int, int] = {}
    for ln in doc.lines:
        tok_by_sec[ln.sec] = tok_by_sec.get(ln.sec, 0) + llm.est_tokens(ln.text)
    print(f"{doc.title} ({doc.pages} pages, {len(doc.sections) - 1} sections, ~{sum(tok_by_sec.values())} tokens)\n")
    for i, s in enumerate(doc.sections[1:], 1):
        if s.level > depth:
            continue
        # Roll up token count of this section + its descendants
        sub = tok_by_sec.get(i, 0)
        for j in range(i + 1, len(doc.sections)):
            if doc.sections[j].level <= s.level:
                break
            sub += tok_by_sec.get(j, 0)
        indent = "  " * max(0, s.level - 1)
        name = f"{s.num} {s.title}" if s.num else s.title
        print(f"p.{s.page:3d}  {indent}{name}  (~{sub} tok)")
    return 0


def main(argv=None) -> int:
    _safe_console()
    llm.load_dotenv(Path.cwd() / ".env", Path.home() / ".spec2md.env")
    a = _args(argv)
    cfg = _config(getattr(a, "config", None))
    if a.cmd == "providers":
        return _providers()
    if a.cmd == "models":
        return _models(a, cfg)
    for k in ("parser", "vlm", "provider", "model", "base_url", "api_key_env", "command", "mock", "budget",
              "chunk_tokens", "animate", "rpm"):
        v = getattr(a, k, None)
        if v is not None:
            cfg[k] = v
    spec = Path(a.spec)
    if not spec.exists():
        raise SystemExit(f"No such file: {spec}")
    out = Path(a.out or f"{spec.stem}_guide")
    work = out / ".spec2md"
    work.mkdir(parents=True, exist_ok=True)
    log = lambda *x: print(*x, file=sys.stderr, flush=True)  # noqa: E731

    t0 = time.time()
    doc = _load_or_cache(spec, work, cfg["parser"], bool(cfg["vlm"]), bool(getattr(a, "no_cache", False)), log)
    if a.cmd == "outline":
        return _outline(doc, int(a.depth))
    if a.cmd == "ingest":
        raw = []
        for ln in doc.lines:
            raw.append(("#" * min(6, doc.sections[ln.sec].level + 1) + " " if ln.kind == "h" else "- " if ln.kind == "li" else "")
                       + f"{ln.text}  <sub>[{ln.id} p{ln.page}]</sub>")
        (out / "raw.md").write_text("\n\n".join(raw), encoding="utf-8")
        log(f"Wrote {out / 'raw.md'}")
        return 0

    scope_parts = []
    if a.section or a.pages:
        try:
            page_set = _parse_pages(a.pages) if a.pages else None
            doc = doc.slice(sections=a.section, pages=page_set)
        except ValueError as e:
            raise SystemExit(str(e))
        if a.section:
            scope_parts.append("sections: " + ", ".join(a.section))
        if a.pages:
            scope_parts.append("pages: " + a.pages)
        log(f"      Scoped to {'; '.join(scope_parts)} -> {len(doc.sections) - 1} sections, {len(doc.tables)} tables, {len(doc.lines)} lines")

    log("[2/5] Zero-token extraction (tables, signals, registers, glossary) ...")
    det = deterministic.extract(doc)
    log(f"      {len(det['signals'])} signals, {len(det['registers'])} registers, {len(det['glossary'])} glossary terms")

    pl = extract.plan(doc, det["table_kinds"], need_signals=not det["signals"],
                      chunk_tokens=int(cfg["chunk_tokens"]), budget=int(cfg["budget"]))
    whole = sum(llm.est_tokens(l.text) for l in doc.lines)
    sent = sum(c.tokens for c in pl.chunks)
    log(f"[3/5] Model plan: {len(pl.chunks)} calls, ~{pl.total_tokens} input tokens incl. instructions; "
        f"sends ~{sent} of ~{whole} document tokens ({100 * sent // max(whole, 1)}%); {len(pl.skipped)} chunks skipped")
    if a.dry_run:
        for c in pl.chunks:
            log(f"      send  {', '.join(doc.sections[s].label for s in c.secs[:5]):40s} {','.join(sorted(c.domains)):30s} ~{c.tokens}")
        for c in pl.skipped:
            log(f"      skip  {', '.join(doc.sections[s].label for s in c.secs[:5]):40s} ~{c.tokens}")
        return 0

    key = ""
    if cfg.get("api_key_env"):
        key = os.environ.get(cfg["api_key_env"], "")
        if not key:
            raise SystemExit(f"Env var {cfg['api_key_env']} is empty")
    provider = llm.make(cfg["provider"], cfg["model"], cfg["base_url"], key, cfg["command"], cfg["mock"],
                        cache_dir=None if a.no_cache else work / "cache", rpm=float(cfg["rpm"] or 0), log=log)
    if provider.enabled:
        llm_facts = extract.run(doc, det, provider, pl, log=log)
    else:
        log("      no model: deterministic guide only (add --provider to extract intent, FSMs, timing, issues)")
        llm_facts = {"tldr": ""}
    facts = extract.merge(det, llm_facts)
    if not facts.get("tldr"):
        facts["tldr"] = extract.tldr_fallback(doc)
    facts["table_kinds"] = {str(k): v for k, v in det["table_kinds"].items()}
    (out / "facts.json").write_text(json.dumps(facts, indent=1, ensure_ascii=False), encoding="utf-8")

    log("[4/5] Rendering diagrams" + (" and animations" if cfg["animate"] else "") + " ...")
    meta = {"version": __version__, "provider": provider.name, "model": provider.model if provider.enabled else "",
            "usage": provider.usage.as_dict(), "plan": pl, "scope": "; ".join(scope_parts),
            "spec_url": getattr(a, "spec_url", None) or ""}
    guide = assemble.build(doc, facts, out, spec, meta, bool(cfg["animate"]))
    (work / "run.json").write_text(json.dumps({"provider": provider.name, "model": provider.model,
                                               "usage": provider.usage.as_dict(), "calls": provider.usage.log,
                                               "seconds": round(time.time() - t0, 1)}, indent=1), encoding="utf-8")
    u = provider.usage
    log(f"[5/5] Wrote {guide}  (tokens in/out {u.tokens_in}/{u.tokens_out}, {u.calls} calls, {u.cache_hits} cached, {time.time() - t0:.1f}s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

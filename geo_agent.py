#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GEO Auditor — an agent harness for the real `zerolabel-geo-mcp` tools, traced with
Sentry Agent Tracing (manual instrumentation, OpenTelemetry GenAI semantic conventions).

Two harness versions are kept on purpose, so the same task can be replayed:

    --harness v1   the first version: no tool-result cache, full tool payloads in the
                   conversation, no guard against repeating a call that returned nothing
    --harness v2   the fixed version: tool-call cache, compact tool digests, explicit
                   "do not retry this URL" signal, step budget

The model is a free, keyless OpenAI-compatible endpoint (Pollinations), so the whole
run costs 0. Nothing here bills anybody: no API key, no paid tier.

Usage:
    SENTRY_DSN=... python3 geo_agent.py --harness v1 --task tasks/three_audits.txt
    SENTRY_DSN=... python3 geo_agent.py --harness v2 --task tasks/three_audits.txt
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path

import httpx
import sentry_sdk
import sentry_sdk.ai  # noqa: F401  (submodule: set_conversation_id lives here)

HERE = Path(__file__).resolve().parent
WORKSPACE = HERE.parent.parent
GEO_MCP = WORKSPACE / "work" / "zerolabel-geo-mcp"

try:                                    # installed from PyPI (public repo layout)
    from zerolabel_geo_mcp import tools as geo_tools
except ImportError:                     # local checkout of the MCP server
    sys.path.insert(0, str(GEO_MCP))
    from zerolabel_geo_mcp import tools as geo_tools  # noqa: E402  (real project code)

# ---------------------------------------------------------------- configuration
LLM_URL = os.environ.get("GEO_LLM_URL", "https://text.pollinations.ai/openai")
LLM_MODEL = os.environ.get("GEO_LLM_MODEL", "openai")          # provider alias, resolved server-side
AGENT_NAME = "GEO Auditor"
PIPELINE = "geo-audit"
MAX_STEPS = int(os.environ.get("GEO_MAX_STEPS", "8"))
HTTP_TIMEOUT = 120.0
LLM_RETRIES = 6          # free keyless tier: 1 reply / 45 s per IP, and 429 when busy
RUNS = HERE / "runs"
RUNS.mkdir(exist_ok=True)


# ---------------------------------------------------------------- model client
def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


class LLMClient:
    """Minimal OpenAI-compatible chat client. Every call becomes one `gen_ai.chat` span."""

    def __init__(self, conversation_id: str, run_id: str):
        self.conversation_id = conversation_id
        self.run_id = run_id
        self.http = httpx.Client(timeout=HTTP_TIMEOUT)
        self.calls = 0
        self.waited = 0.0        # seconds spent waiting out the keyless tier's cool-down

    def chat(self, messages: list[dict], tool_specs: list[dict], temperature: float = 0.2) -> dict:
        payload = {
            "model": LLM_MODEL,
            "messages": messages,
            "tools": tool_specs,
            "tool_choice": "auto",
            "temperature": temperature,
            "max_tokens": 700,
        }
        self.calls += 1
        with sentry_sdk.start_span(
            name=f"chat {LLM_MODEL}",
            attributes={
                "sentry.op": "gen_ai.chat",
                "gen_ai.operation.name": "chat",
                "gen_ai.provider.name": "pollinations",
                "gen_ai.request.model": LLM_MODEL,
                "gen_ai.agent.name": AGENT_NAME,
                "gen_ai.pipeline.name": PIPELINE,
                "gen_ai.request.temperature": temperature,
                "gen_ai.request.max_tokens": 700,
                "gen_ai.system_instructions": messages[0]["content"] if messages else "",
                "gen_ai.input.messages": json.dumps(_to_otel_messages(messages)),
                "gen_ai.tool.definitions": json.dumps(
                    [{"name": t["function"]["name"], "description": t["function"]["description"]}
                     for t in tool_specs]
                ),
                "geo_agent.run_id": self.run_id,
                "geo_agent.step": self.calls,
            },
        ) as span:
            before = self.waited
            data = self._post(payload, span)
            span.set_attribute("geo_agent.free_tier_wait_seconds", round(self.waited - before, 3))
            choice = (data.get("choices") or [{}])[0]
            message = choice.get("message") or {}
            usage = data.get("usage") or {}
            span.set_attribute("gen_ai.response.model", data.get("model", ""))
            span.set_attribute("gen_ai.response.id", data.get("id", ""))
            span.set_attribute("gen_ai.response.finish_reasons",
                               json.dumps([choice.get("finish_reason")]))
            span.set_attribute("gen_ai.output.messages",
                               json.dumps(_to_otel_output(message)))
            if usage:
                span.set_attribute("gen_ai.usage.input_tokens", int(usage.get("prompt_tokens", 0)))
                span.set_attribute("gen_ai.usage.output_tokens", int(usage.get("completion_tokens", 0)))
                span.set_attribute("gen_ai.usage.total_tokens", int(usage.get("total_tokens", 0)))
                cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
                if cached:
                    span.set_attribute("gen_ai.usage.cache_read.input_tokens", int(cached))
            message["_usage"] = usage
            message["_model"] = data.get("model", "")
            return message

    def _post(self, payload: dict, span) -> dict:
        last: Exception | None = None
        for attempt in range(1, LLM_RETRIES + 1):
            try:
                r = self.http.post(LLM_URL, json=payload)
                if r.status_code == 200:
                    return r.json()
                # the keyless tier allows one reply every 45 s per IP: wait it out, it is free
                if r.status_code in (402, 429) and attempt < LLM_RETRIES:
                    m = re.search(r"retry after (\d+)\s*s", r.text, re.I)
                    wait = int(m.group(1)) + 3 if m else 47
                    print(f"  [llm] rate limited, waiting {wait}s (free tier: 1 reply / 45 s)",
                          flush=True)
                    time.sleep(min(wait, 120))
                    self.waited += min(wait, 120)
                    continue
                if r.status_code in (502, 503, 504) and attempt < LLM_RETRIES:
                    time.sleep(5 * attempt)
                    continue
                raise RuntimeError(f"LLM HTTP {r.status_code}: {r.text[:300]}")
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last = exc
                if attempt < LLM_RETRIES:
                    time.sleep(5 * attempt)
                    continue
        span.status = "error"
        span.set_attribute("error.type", type(last).__name__ if last else "LLMUnavailable")
        raise RuntimeError(f"LLM endpoint failed after {LLM_RETRIES} attempts: {last}")


def _to_otel_messages(messages: list[dict]) -> list[dict]:
    """Translate chat-completions messages into the {role, parts} shape Sentry renders."""
    out = []
    for m in messages:
        role = m.get("role")
        if role == "assistant" and m.get("tool_calls"):
            parts = []
            if m.get("content"):
                parts.append({"type": "text", "content": m["content"]})
            for tc in m["tool_calls"]:
                fn = tc.get("function", {})
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = fn.get("arguments")
                parts.append({"type": "tool_call", "id": tc.get("id"),
                              "name": fn.get("name"), "arguments": args})
            out.append({"role": "assistant", "parts": parts})
        elif role == "tool":
            out.append({"role": "tool", "parts": [{
                "type": "tool_call_response", "id": m.get("tool_call_id"),
                "name": m.get("name", ""), "content": m.get("content", "")}]})
        else:
            out.append({"role": role, "parts": [{"type": "text", "content": m.get("content", "")}]})
    return out


def _to_otel_output(message: dict) -> list[dict]:
    parts = []
    if message.get("content"):
        parts.append({"type": "text", "content": message["content"]})
    for tc in message.get("tool_calls") or []:
        fn = tc.get("function", {})
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except json.JSONDecodeError:
            args = fn.get("arguments")
        parts.append({"type": "tool_call", "id": tc.get("id"),
                      "name": fn.get("name"), "arguments": args})
    return [{"role": "assistant", "parts": parts}]


# ---------------------------------------------------------------- tool layer
TOOL_SPECS = [
    {"type": "function", "function": {
        "name": t["name"],
        "description": t["description"],
        "parameters": t["inputSchema"],
    }}
    for t in geo_tools.TOOLS
]


def slim_specs(specs: list[dict]) -> list[dict]:
    """v2: the ten tool schemas are 9.3 kB of the 16 kB free-tier prompt budget (58% of it
    before the first token). Keep every parameter and its type, cut the prose."""
    out = []
    for t in specs:
        f = t["function"]
        params = {}
        for key, val in f["parameters"].get("properties", {}).items():
            desc = (val.get("description") or "").split(". ")[0][:70]
            new = {k: v for k, v in val.items() if k in ("type", "enum", "minimum", "maximum")}
            if desc:
                new["description"] = desc
            params[key] = new
        out.append({"type": "function", "function": {
            "name": f["name"],
            "description": f["description"].split(". ")[0][:160],
            "parameters": {"type": "object", "properties": params,
                           "required": f["parameters"].get("required", [])},
        }})
    return out


def _canonical(args: dict) -> str:
    return hashlib.sha256(
        json.dumps(args, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:16]


def _unreadable_site(text: str) -> bool:
    return "could not be read" in text or "No score yet" in text


def _digest(tool_name: str, text: str) -> str:
    """The v2 compaction: keep what the model needs, drop the 3 KB of rubric boilerplate."""
    if _unreadable_site(text):
        url = ""
        m = re.search(r"Site \(could not be read\): (\S+)", text)
        if m:
            url = m.group(1)
        return (f"SITE_UNREADABLE {url} — the site did not answer (DNS/connection). "
                "No checks were scored. Do not call geo_audit_score again with this URL; "
                "report it as a finding instead.")
    if tool_name == "geo_audit_score":
        head = []
        for line in text.splitlines():
            s = line.strip()
            if s.startswith("# GEO audit") or s.startswith("**Score") or s.startswith("Site read"):
                head.append(s)
            elif s.startswith("|") and ("no" in s.split("|")[3:4][0].lower()
                                        if len(s.split("|")) > 3 else False):
                cells = [c.strip() for c in s.split("|")]
                if len(cells) > 4:
                    head.append(f"WEAK: {cells[1][:90]} → {cells[3]}")
        m = re.search(r"## Fix order(.+?)(?:\n## |\Z)", text, re.S)
        if m:
            fix = " ".join(x.strip(" -0123456789.") for x in m.group(1).strip().splitlines() if x.strip())
            head.append("FIX ORDER: " + fix[:400])
        return "\n".join(head)[:700] or text[:600]
    return text[:1400]


class ToolRunner:
    """Executes MCP tool handlers. Every execution becomes one `gen_ai.execute_tool` span."""

    def __init__(self, harness: str, run_id: str):
        self.harness = harness
        self.run_id = run_id
        self.cache: dict[str, dict] = {}
        self.stats = {"calls": 0, "duplicates": 0, "errors": 0, "unreadable": 0,
                      "tool_seconds": 0.0, "bytes_returned": 0}

    def run(self, name: str, args: dict, call_id: str) -> tuple[str, bool]:
        spec = geo_tools.TOOL_BY_NAME.get(name)
        key = _canonical({"name": name, "args": args})
        dup = key in self.cache

        if dup and self.harness == "v2":
            self.stats["duplicates"] += 1
            cached = self.cache[key]
            note = ("ALREADY_EXECUTED: identical call earlier in this run, not re-run. "
                    "Digest below.\n" + cached["digest"])
            with sentry_sdk.start_span(
                name=f"execute_tool {name}",
                attributes={
                    "sentry.op": "gen_ai.execute_tool",
                    "gen_ai.operation.name": "execute_tool",
                    "gen_ai.agent.name": AGENT_NAME,
                    "gen_ai.pipeline.name": PIPELINE,
                    "gen_ai.tool.name": name,
                    "gen_ai.tool.description": (spec or {}).get("description", "")[:300],
                    "gen_ai.tool.call.arguments": json.dumps(args, ensure_ascii=False),
                    "geo_agent.dedup_hit": True,
                    "geo_agent.run_id": self.run_id,
                },
            ) as span:
                span.set_attribute("gen_ai.tool.call.result", note)
            return note, False

        self.stats["calls"] += 1
        with sentry_sdk.start_span(
            name=f"execute_tool {name}",
            attributes={
                "sentry.op": "gen_ai.execute_tool",
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.agent.name": AGENT_NAME,
                "gen_ai.pipeline.name": PIPELINE,
                "gen_ai.tool.name": name,
                "gen_ai.tool.description": (spec or {}).get("description", "")[:300],
                "gen_ai.tool.call.arguments": json.dumps(args, ensure_ascii=False),
                "gen_ai.tool.call.id": call_id,
                "geo_agent.dedup_hit": False,
                "geo_agent.run_id": self.run_id,
            },
        ) as span:
            started = time.time()
            try:
                if spec is None:
                    raise KeyError(f"unknown tool {name!r}")
                result = spec["handler"](args)
                text = result["content"][0]["text"]
                is_err = bool(result.get("isError"))
            except Exception as exc:                          # tool crashed
                self.stats["errors"] += 1
                span.status = "error"
                span.set_attribute("error.type", type(exc).__name__)
                span.set_attribute("sentry.status.message", repr(exc)[:500])
                return f"TOOL_ERROR {type(exc).__name__}: {exc}", True
            elapsed = time.time() - started
            self.stats["tool_seconds"] += elapsed
            self.stats["bytes_returned"] += len(text)
            span.set_attribute("geo_agent.tool.seconds", round(elapsed, 3))
            span.set_attribute("geo_agent.tool.result_chars", len(text))
            span.set_attribute("gen_ai.tool.call.result", text[:20000])

            if _unreadable_site(text):
                # v1 stays silent about it (the tool says isError=False), v2 marks the span
                self.stats["unreadable"] += 1
                if self.harness == "v2":
                    span.status = "error"
                    span.set_attribute("error.type", "SITE_UNREADABLE")
            if is_err:
                self.stats["errors"] += 1
                span.status = "error"
                span.set_attribute("error.type", "TOOL_RETURNED_ERROR")

        if self.harness == "v2":
            digest = _digest(name, text)
        elif self.harness == "v1b":
            digest = text[:1190] + ("\n…[truncated by harness]" if len(text) > 1190 else "")
        else:
            digest = text
        self.cache[key] = {"text": text, "digest": _digest(name, text)}
        return digest, is_err


# ---------------------------------------------------------------- agent loop
SYSTEM_PROMPT = """You are GEO Auditor, an agent that audits how ready a local business is to be
quoted by AI answer engines (ChatGPT, Perplexity, Gemini).

Rules:
- Use the tools. You cannot score a business from memory.
- After the audits, write a plain summary of at most 120 words naming the two weakest areas and
  the first thing to fix. Do not invent numbers that a tool did not return.
- If a tool reports that a site could not be read, say so plainly; never present a missing
  result as a passing check."""


def _usage_totals(transcript: list[dict]) -> dict:
    totals = {"prompt_tokens": 0, "completion_tokens": 0}
    for t in transcript:
        u = t.get("usage") or {}
        totals["prompt_tokens"] += int(u.get("prompt_tokens", 0))
        totals["completion_tokens"] += int(u.get("completion_tokens", 0))
    return totals


def _summary(run_id, harness, conv, turn, wall, client, runner, transcript, final_text,
             status="ok", error=None) -> dict:
    usage = _usage_totals(transcript)
    return {
        "run_id": run_id,
        "harness": harness,
        "conversation_id": conv,
        "turn": turn,
        "started": _now(),
        "status": status,
        "error": error,
        "wall_seconds": round(wall, 2),
        "free_tier_wait_seconds": round(client.waited, 2),
        "active_seconds": round(wall - client.waited, 2),
        "chat_calls": client.calls,
        "steps_used": len(transcript),
        "prompt_tokens": usage["prompt_tokens"],
        "completion_tokens": usage["completion_tokens"],
        "total_tokens": usage["prompt_tokens"] + usage["completion_tokens"],
        "tool_calls": runner.stats["calls"],
        "duplicate_tool_calls": runner.stats["duplicates"],
        "tool_errors": runner.stats["errors"],
        "unreadable_site_hits": runner.stats["unreadable"],
        "tool_seconds": round(runner.stats["tool_seconds"], 2),
        "tool_result_chars": runner.stats["bytes_returned"],
        "final_answer": final_text,
        "per_step": transcript,
        "model": LLM_MODEL,
        "llm_url": LLM_URL,
    }


CONVERSATIONS = HERE / "conversations"


def _history_path(conv: str) -> Path:
    CONVERSATIONS.mkdir(exist_ok=True)
    return CONVERSATIONS / f"{conv}.json"


def run_agent(task: str, harness: str, conversation_id: str | None = None,
              turn: int = 1, quiet: bool = False, with_history: bool = False) -> dict:
    run_id = f"{harness}-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}"
    conv = conversation_id or f"geo-audit-{uuid.uuid4().hex[:12]}"
    out_dir = RUNS / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    specs = slim_specs(TOOL_SPECS) if harness == "v2" else TOOL_SPECS

    sentry_sdk.ai.set_conversation_id(conv)
    client = LLMClient(conv, run_id)
    runner = ToolRunner(harness, run_id)
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    if with_history and _history_path(conv).exists():
        # v2.1: a follow-up in the same conversation keeps the earlier turns, so the model
        # answers from audits it already ran instead of inventing a business name.
        messages += json.loads(_history_path(conv).read_text(encoding="utf-8"))
    messages.append({"role": "user", "content": task})
    transcript: list[dict] = []
    final_text = ""
    started = time.time()

    def _save(summary: dict) -> dict:
        _history_path(conv).write_text(json.dumps(messages, ensure_ascii=False, indent=1),
                                       encoding="utf-8")
        (out_dir / "run.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                          encoding="utf-8")
        (out_dir / "answer.md").write_text(summary.get("final_answer") or "(no final answer)",
                                           encoding="utf-8")
        print(json.dumps({k: v for k, v in summary.items()
                          if k not in ("final_answer", "per_step")}, indent=2, ensure_ascii=False))
        return summary

    try:
        with sentry_sdk.start_span(
            name=f"invoke_agent {AGENT_NAME}",
            attributes={
                "sentry.op": "gen_ai.invoke_agent",
                "gen_ai.operation.name": "invoke_agent",
                "gen_ai.agent.name": AGENT_NAME,
                "gen_ai.pipeline.name": PIPELINE,
                "gen_ai.provider.name": "pollinations",
                "gen_ai.request.model": LLM_MODEL,
                "gen_ai.system_instructions": SYSTEM_PROMPT,
                "gen_ai.input.messages": json.dumps(_to_otel_messages(messages)),
                "gen_ai.tool.definitions": json.dumps(
                    [{"name": t["function"]["name"], "description": t["function"]["description"]}
                     for t in specs]),
                "geo_agent.harness": harness,
                "geo_agent.run_id": run_id,
                "geo_agent.turn": turn,
            },
        ) as agent_span:
            step = 0
            while step < MAX_STEPS:
                step += 1
                message = client.chat(messages, specs)
                assistant = {"role": "assistant", "content": message.get("content") or ""}
                if message.get("tool_calls"):
                    assistant["tool_calls"] = message["tool_calls"]
                messages.append(assistant)
                transcript.append({"step": step, "assistant": message.get("content"),
                                   "tool_calls": [
                                       {"name": tc["function"]["name"],
                                        "arguments": tc["function"]["arguments"]}
                                       for tc in (message.get("tool_calls") or [])],
                                   "usage": message.get("_usage")})

                if not message.get("tool_calls"):
                    final_text = message.get("content") or ""
                    break

                for tc in message["tool_calls"]:
                    fn = tc.get("function", {})
                    name = fn.get("name", "")
                    raw_args = fn.get("arguments") or "{}"
                    try:
                        args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                    except json.JSONDecodeError:
                        args = {}
                    text, is_err = runner.run(name, args, tc.get("id", ""))
                    messages.append({"role": "tool", "tool_call_id": tc.get("id", ""),
                                     "name": name, "content": text})
                    if not quiet:
                        print(f"  [{step}] {name} -> {len(text)} chars"
                              f"{' (error)' if is_err else ''}", flush=True)

            usage_totals = _usage_totals(transcript)
            wall = time.time() - started
            agent_span.set_attribute("gen_ai.output.messages", json.dumps([
                {"role": "assistant", "parts": [{"type": "text", "content": final_text}]}]))
            agent_span.set_attribute("gen_ai.usage.input_tokens", usage_totals["prompt_tokens"])
            agent_span.set_attribute("gen_ai.usage.output_tokens", usage_totals["completion_tokens"])
            agent_span.set_attribute("geo_agent.chat_calls", client.calls)
            agent_span.set_attribute("geo_agent.tool_calls", runner.stats["calls"])
            agent_span.set_attribute("geo_agent.duplicate_tool_calls", runner.stats["duplicates"])
            agent_span.set_attribute("geo_agent.wall_seconds", round(wall, 2))
    except Exception as exc:
        summary = _save(_summary(run_id, harness, conv, turn, time.time() - started,
                                 client, runner, transcript, final_text,
                                 status="crashed", error=f"{type(exc).__name__}: {exc}"))
        print(f"\nCRASHED {run_id} after {len(transcript)} step(s): {exc}", flush=True)
        raise

    return _save(_summary(run_id, harness, conv, turn, time.time() - started,
                          client, runner, transcript, final_text))


def init_sentry() -> None:
    dsn = os.environ.get("SENTRY_DSN") or (HERE / "sentry_dsn.txt").read_text().strip()
    sentry_sdk.init(
        dsn=dsn,
        traces_sample_rate=1.0,
        environment=os.environ.get("SENTRY_ENV", "challenge"),
        release=os.environ.get("SENTRY_RELEASE", "geo-agent@1.0.0"),
        auto_enabling_integrations=False,   # manual instrumentation only; no double spans
        data_collection={"gen_ai": {"inputs": True, "outputs": True}},
    )
    sentry_sdk.set_tag("app", "geo-agent")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--harness", choices=["v1", "v1b", "v2"], default="v1")
    ap.add_argument("--task", default=str(HERE / "tasks" / "three_audits.txt"))
    ap.add_argument("--ask", help="inline task text instead of --task")
    ap.add_argument("--conversation-id")
    ap.add_argument("--turn", type=int, default=1)
    ap.add_argument("--with-history", action="store_true",
                    help="reuse the saved messages of this conversation id (v2.1 follow-up)")
    args = ap.parse_args()

    init_sentry()
    task = args.ask or Path(args.task).read_text(encoding="utf-8").strip()
    print(f"[harness {args.harness}] task: {task[:120]}...", flush=True)
    try:
        summary = run_agent(task, args.harness, args.conversation_id, args.turn,
                            with_history=args.with_history)
    except Exception:
        # a crashed run is the most interesting trace there is: keep it in Sentry
        sentry_sdk.capture_exception()
        sentry_sdk.flush(timeout=15)
        raise
    sentry_sdk.flush(timeout=15)
    print(f"\nDONE {summary['run_id']}: {summary['total_tokens']} tokens, "
          f"{summary['tool_calls']} tool calls, {summary['wall_seconds']}s")


if __name__ == "__main__":
    main()

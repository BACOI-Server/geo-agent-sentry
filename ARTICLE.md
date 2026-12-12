---
title: "The trace that told me my agent couldn't finish: 16,000 characters, three audits, one dead domain"
published: false
tags: devchallenge, sentrychallenge, ai, python
---

*This is a submission for the [Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02)*

## What I Built

**GEO Auditor** is a small agent that audits how ready a local business is to be quoted by AI answer engines
(ChatGPT, Perplexity, Gemini), and then writes the files that make it quotable.

The interesting part is the tools, not the model. They are three real MCP tools from my open-source server
[`zerolabel-geo-mcp`](https://pypi.org/project/zerolabel-geo-mcp/): `geo_audit_score` (scores a business on a
10-item rubric out of 100 and reads the live page, `robots.txt` and `llms.txt`), `generate_geo_files`
(Schema.org JSON-LD + `llms.txt`), and `zerolabel_blind_rubric` (blind comparison of several model answers).
The server is keyless, standard library only, MIT, and it reads nothing but the public URL you give it.

The agent itself is ~500 lines of Python: a chat-completions loop with function calling, a tool dispatcher,
and Sentry Agent Tracing. It runs on `gpt-6-luna-classic` through a **keyless OpenAI-compatible endpoint**, so
the whole thing costs $0 and needs no API key from a judge. That was deliberate: I wanted the numbers in this
post to be reproducible by anyone who clones the repo.

Typical task I gave it:

> Check how ready these three local businesses are to be quoted in AI answers: Blue Bottle Coffee,
> Starbucks Korea, and 이오대게 하저점. For the weakest one also produce the JSON-LD and llms.txt. Then give me
> a 120-word summary.

## Demo

- Code and instructions: **[https://github.com/BACOI-Server/geo-agent-sentry](https://github.com/BACOI-Server/geo-agent-sentry)**
  — `pip install -r requirements.txt`, set `SENTRY_DSN`, run `python geo_agent.py --harness v2`.
- Recorded-run replay (no login, no key): **[https://bacoi-server.github.io/geo-agent-sentry/](https://bacoi-server.github.io/geo-agent-sentry/)**
  — the three runs side by side, plus every Sentry screenshot at full size.
- The traces themselves: Sentry project `bacoi-server/python`, environment `final`. The run folders in the repo
  (`runs/<run_id>/run.json`) carry the same token, latency and tool-call numbers if you want them without a login.

Two commands reproduce every screenshot in this post:

```bash
python geo_agent.py --harness v1  --task tasks/three_audits.txt   # hits the 16k limit and dies
python geo_agent.py --harness v2  --task tasks/three_audits.txt   # finishes in 13s
```

## Code

- Agent harness: `geo_agent.py` (this repo).
- MCP server it calls: [`BACOI-Server/zerolabel-geo-mcp`](https://github.com/BACOI-Server/zerolabel-geo-mcp) (MIT, on PyPI).

## How I Traced My Agent with Sentry

I used the **Python SDK 3.1** with manual instrumentation, following Sentry's documented OpenTelemetry
GenAI attribute conventions. I turned auto-instrumentation off (`auto_enabling_integrations=False`) because
the model endpoint is a plain OpenAI-compatible URL — there is no vendor SDK to hook — and I wanted the span
tree to say exactly what happened:

```
invoke_agent GEO Auditor            sentry.op=gen_ai.invoke_agent, gen_ai.agent.name
├── chat openai                     gen_ai.chat + input/output tokens + finish_reason
├── execute_tool geo_audit_score    gen_ai.execute_tool + arguments + result + error.type
├── execute_tool geo_audit_score
├── chat openai
└── ...
```

```python
sentry_sdk.init(
    dsn=DSN,
    traces_sample_rate=1.0,
    auto_enabling_integrations=False,        # manual spans only: no double counting
    data_collection={"gen_ai": {"inputs": True, "outputs": True}},
    release="geo-agent@1.1.0",
    environment="final",
)
sentry_sdk.ai.set_conversation_id(conv_id)   # every span in a chat shares gen_ai.conversation.id

with sentry_sdk.start_span(name="invoke_agent GEO Auditor", attributes={
        "sentry.op": "gen_ai.invoke_agent",
        "gen_ai.operation.name": "invoke_agent",
        "gen_ai.agent.name": "GEO Auditor",
        "gen_ai.pipeline.name": "geo-audit",
        "gen_ai.input.messages": json.dumps(msgs_in_otel_shape),
        "gen_ai.tool.definitions": json.dumps(tool_defs),
}) as agent_span:
    ...
```

Each model call is one `gen_ai.chat` span carrying `gen_ai.usage.input_tokens` / `output_tokens`,
`gen_ai.response.model` (the concrete `gpt-6-luna-classic`, not my request alias) and `gen_ai.response.finish_reasons`.
Each tool run is one `gen_ai.execute_tool` span carrying `gen_ai.tool.call.arguments` and
`gen_ai.tool.call.result`, and it sets `span.status = "error"` + `error.type` when the tool fails — that is what
paints the red tools in the dashboard and feeds the Tool Errors widget.

One detail that made the whole post possible: I sent **RFC-valid `{role, parts}` messages**, not chat-completions
blobs. That is what lets Sentry render the Conversation view with the user message on the right, the tool calls
as their own rows with their size and latency, and the answer below them.

## What the Traces Showed

### 1. How the agent performs (latency, tokens, cost)

The fixed harness (`v2`) run of the three-business task, straight from the trace:

| | value |
|---|---|
| Root `invoke_agent` duration | **13.00 s** (20 spans) |
| Model calls | 3 — **337.7 ms**, **423.1 ms**, **8.53 s** |
| Tool calls | 4 — 452.8 ms, **3.13 s**, 128.4 ms, 0.33 ms |
| Tokens | **4,989 in / 1,125 out = 6,114** |
| Prompt growth across steps | 1,033 → 1,636 → 2,320 tokens |
| Cost | **$0.00** (keyless free endpoint) |

Two things jumped out of the waterfall.

**The answer, not the work, was the slow part.** The three audits and the file generation together took 4.0 s;
the final chat span alone took **8.53 s** because it generated 1,125 output tokens of markdown. If I optimize
anything next, it is the final answer length, not the tools.

**One tool was 5× slower than the others, for a boring reason.** `geo_audit_score` on Starbucks Korea took 3.13 s
against 452 ms for Blue Bottle. The waterfall shows the cause immediately: the tool makes four sequential
requests (page, `robots.txt`, `llms.txt`, and a redirect to `error_page.html`), and this site answers each one in
~0.7–0.8 s. Blue Bottle answers in 30–110 ms, and its span shows eight short requests because of redirect hops
(`www` → apex, trailing slash). Same tool, same code, 7× difference — because of the target, not my loop. That is a
real fix to make later (fetch `robots.txt` and `llms.txt` in parallel), and I would never have guessed it from
"the audit felt slow".

Cost deserves one honest line: Sentry's **Estimated Cost** widget shows *No data to plot* for this project,
because `gpt-6-luna-classic` is not in Sentry's model price table. The tokens are recorded correctly; only the
price is unknown. For a free model that is the right outcome, and Sentry documents how to send custom costs if
you bill against a table of your own.

### 2. What went wrong

![Waterfall of the crashed run](https://bacoi-server.github.io/geo-agent-sentry/assets/trace_v1b_crashed.png)

My first harness was the obvious one: append the model's tool call, run the tool, append the **full** tool
result, repeat. I ran it on the three-business task and it died on the second model call:

```
RuntimeError: LLM HTTP 413: PAYLOAD_TOO_LARGE — "Prompt too long for the free Classic API:
16,000 characters max (about 4,000 tokens), counting messages and tools."
```

The trace points at the culprit with no ambiguity. I measured the payload by hand afterwards:

| part of the prompt | characters |
|---|---|
| 3 MCP tool schemas (full descriptions) | **9,351** |
| system + user message | 962 |
| 3 raw `geo_audit_score` reports | 8,611 |
| **total at the second call** | **~21,300** — limit is 16,000 |

Two findings hid in that table.

**The tool schemas were 58% of my entire prompt budget.** My MCP server documents every parameter properly —
which is good for a human reading the schema, and expensive on every single turn. Before the agent had read a
single page, more than half of its context was a manual about itself.

**A tool that "succeeded" with nothing in it.** One of the three domains — `iodaege.co.kr`, the URL I had for the
third business — does not resolve, and a dead URL is the most common thing a GEO audit actually meets.
The MCP tool handles that gracefully — which is exactly the problem: it returns `isError: false` and a
3,121-character report that says *"Site (could not be read)… No score yet"*. To my harness that was a normal
tool result, so it went into the context verbatim, 3 KB of rubric boilerplate carrying zero information. A
model that gets 3 KB of "here are all 10 checks, none of them answered" will very reasonably try again.

I then did what everyone does first: I truncated tool results to 1,200 characters (`v1b`). It got one step
further and died the same way — 5,556 tokens spent, no answer:

![The 413 as a Sentry issue, with the exact request that failed](https://bacoi-server.github.io/geo-agent-sentry/assets/issue_413.png)

The issue page is where the loop finally became obvious. The breadcrumbs show the last four HTTP requests
before the failure — `GET /`, `GET /robots.txt` (200), `GET /llms.txt` (302 → `error_page.html`) — and the
stack frame is my `_post()` raising on the 413. Truncating the *results* was never going to fix a prompt that
grows by a schema dump plus N result blobs on every turn.

### 3. How I fixed it

Three changes, all in the harness, none of them model-side:

1. **Slim tool schemas.** Keep every parameter and its type; cut the prose to the first clause
   (9,351 → 4,736 characters, −49%). The model still calls the tools correctly — the arguments in the trace are
   complete, including optional ones like `top_n` and `language`.
2. **Digest tool results before they enter the context.** For `geo_audit_score` I keep the score line, the
   "Site read/could not be read" line, the weak checks and the fix order: 3.4 KB → **700 characters**. The full
   report is still attached to the span (`gen_ai.tool.call.result`, truncated at 20 KB), so Sentry keeps the
   evidence and the model only pays for the summary.
3. **Make failure explicit and cache identical calls.** If the tool says the site could not be read, the digest
   becomes one line: `SITE_UNREADABLE <url> — do not call geo_audit_score again with this URL`, and the span is
   marked `error.type = SITE_UNREADABLE`. Identical `(tool, arguments)` pairs in one run are served from a cache
   with `geo_agent.dedup_hit = true`, which shows up in the trace as a 0.13 ms tool span.

Same task, same model, same free endpoint, after the fix:

![Agent activity for the fixed run: 6.1K tokens, 13.00s, 20 spans](https://bacoi-server.github.io/geo-agent-sentry/assets/trace_agent_activity.png)

| | v1 (raw) | v1b (truncate) | **v2 (fixed)** |
|---|---|---|---|
| Finished the task | ❌ 413 | ❌ 413 | ✅ |
| Model calls | 2 | 3 | 3 |
| Tokens spent | 2,132 | 5,556 | **6,114** |
| Prompt at step 1 | 1,965 | 1,965 | **1,033** (−47%) |
| Tool output kept in context | 8,611 chars | 10,384 chars | **2,964 chars** (10.3 KB kept on spans) |
| Wall time | 4.3 s | 3.9 s | 13.0 s (doing the work) |

The number I keep looking at: **v2 finished the whole job using 558 tokens more than v1b burned before
crashing.** The cheap version did not fail by being small; it failed by carrying the wrong things.

## Traces and Screenshots

- **Fixed run, Conversation view** — system prompt, the three audits as tool rows (452.8 ms / 3.13 s / 128.4 ms
  with the unreadable-site row in red), and the answer. 6.1K tokens, 3 LLM calls, 1 error.
  ![Conversation transcript](https://bacoi-server.github.io/geo-agent-sentry/assets/conversation_transcript.png)
- **Waterfall of the full trace**, including the nested `http.client` requests inside each tool span.
  ![Waterfall](https://bacoi-server.github.io/geo-agent-sentry/assets/trace_waterfall.png)
- **The failed run's waterfall**, ending in the 413 error span (20 spans, 1 issue).
  ![Crashed trace](https://bacoi-server.github.io/geo-agent-sentry/assets/trace_v1b_crashed.png)
- **The issue**, with stack frame `geo_agent.py:144 in _post` and the request breadcrumbs.
  ![Issue detail](https://bacoi-server.github.io/geo-agent-sentry/assets/issue_413.png)
- **Agents dashboard** filtered to environment `final`: 5 agent runs, 15 tool calls, `geo_audit_score` 13 /
  `generate_geo_files` 2.
  ![Agents dashboard](https://bacoi-server.github.io/geo-agent-sentry/assets/agents_overview.png)

## Bonus

**Broken tool call (found, then fixed).** The Conversations view groups traces by `gen_ai.conversation.id`, and
that is how I caught my worst bug of the day. I ran a follow-up in the same conversation — "for the two
businesses that did get a score, which check should we fix first?" — and the trace showed the agent calling
`geo_audit_score` with

```json
{"business_name": "The user hasn't provided the name of either business.", "language": "en"}
```

It had invented a business name to fill a required argument, and the tool politely scored it as nothing. The
conversation view made this unmissable: **2 traces, 9.3K tokens, 2 errors**, and the second trace's answer was
"Send the two business names and their audit results". My harness had thrown the chat history away between
turns. Fix: persist the messages per conversation id and replay them (`--with-history`). The next follow-up ran
**1 model call, 0 tool calls, 1,893 tokens** and answered from the audits it had already done.

**Wasted tokens (spotted, measured, removed).** In that same broken follow-up the model issued the identical
`geo_audit_score` call twice; the second one appears in the trace as a tool span of **0.13 ms / 246 B** with
`geo_agent.dedup_hit=true` instead of another page scan and another 2.9 KB of context. Over a 3-business task
the digests plus the cache removed ~5.6 KB of context per turn, which is what moved the run from "cannot
finish" to "finishes in 13 seconds".

**What I'd do next, from the traces only:** fetch `robots.txt` and `llms.txt` in parallel inside the tool
(3.13 s → ~0.8 s on slow sites), and send custom cost attributes so the Estimated Cost widget stops being
empty for models Sentry cannot price.

---

*Everything above was run for real on 2026-12-12: Sentry org `bacoi-server`, project `python`, environment
`final`, releases `geo-agent@1.0.0` (v1), `1.0.1` (v1b), `1.1.0`/`1.2.0` (v2). The MCP server under test is
public on GitHub and PyPI; the model endpoint is keyless and free, so no judge needs a key, a card, or an
account to reproduce the numbers.*

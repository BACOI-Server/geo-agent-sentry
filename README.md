# GEO Auditor — an agent over `zerolabel-geo-mcp`, traced with Sentry Agent Tracing

A small Python agent that audits how ready a local business is to be quoted by AI answer engines, using three
real MCP tools from [`zerolabel-geo-mcp`](https://github.com/BACOI-Server/zerolabel-geo-mcp) (MIT, on PyPI):
`geo_audit_score`, `generate_geo_files`, `zerolabel_blind_rubric`.

Every model call and tool call is instrumented by hand with Sentry's OpenTelemetry GenAI attributes
(`gen_ai.invoke_agent`, `gen_ai.chat`, `gen_ai.execute_tool`, token usage, tool arguments and results,
conversation ids), so the whole agent run shows up as one trace in Sentry → Explore → Agents.

The model is `gpt-6-luna-classic` on a **keyless** OpenAI-compatible endpoint, so this runs at $0 with no
account. The free tier allows one reply every 45 seconds; the harness reads the `Retry after Ns` header and
waits, and keeps that waiting time out of the reported latency (`free_tier_wait_seconds`).

- **Write-up:** [The trace that told me my agent couldn't finish](https://dev.to/bacoi/the-trace-that-told-me-my-agent-couldnt-finish-16000-characters-three-audits-one-dead-domain-48kf)
  (DEV submission, tags `#sentrychallenge` `#devchallenge`)
- **Demo (no login, no key):** <https://bacoi-server.github.io/geo-agent-sentry/> — a recorded-run replay page
- **Article source in this repo:** [`ARTICLE.md`](ARTICLE.md)

## Two harness versions, kept on purpose

| flag | what it does |
|---|---|
| `--harness v1` | first version: full tool payloads in the conversation, no cache, no failure signal. Dies with `413 PAYLOAD_TOO_LARGE` on a 3-business task. |
| `--harness v1b` | v1 + truncating each tool result to 1,200 chars. Still dies, one step later. |
| `--harness v2` | slim tool schemas (−49%), tool-result digests (~700 chars, full text still on the span), identical-call cache (`geo_agent.dedup_hit`), explicit `SITE_UNREADABLE` error status, step budget. Finishes the same task in 13 s / 6,114 tokens. |

`--with-history` replays the stored messages of a conversation id, so a follow-up answers from audits it already
ran instead of inventing a business name to fill a required tool argument.

## Run it

```bash
pip install -r requirements.txt
export SENTRY_DSN="https://<key>@<org>.ingest.sentry.io/<project>"   # your own project
python geo_agent.py --harness v1 --task tasks/three_audits.txt
python geo_agent.py --harness v2 --task tasks/three_audits.txt
```

Each run writes `runs/<run_id>/run.json` (tokens, latency, tool calls, per-step usage) and `answer.md`.
The committed `runs/` folders are the exact runs described in the article, so every number can be checked.

## Recorded results (2026-12-12)

| | v1 | v1b | v2 |
|---|---|---|---|
| finished | ❌ 413 | ❌ 413 | ✅ |
| model calls | 2 | 3 | 3 |
| tokens | 2,132 | 5,556 | 6,114 |
| first prompt | 1,965 | 1,965 | 1,033 |
| wall time | 4.3 s | 3.9 s | 13.0 s |

## What the traces look like

| | |
|---|---|
| Fixed run — agent activity, 6.1K tokens, 13.00 s, 20 spans | ![agent activity](assets/trace_agent_activity.png) |
| Fixed run — conversation view with tool rows | ![conversation](assets/conversation_transcript.png) |
| Failed run — waterfall ending in the 413 | ![crashed trace](assets/trace_v1b_crashed.png) |
| The 413 as an issue, with breadcrumbs | ![issue](assets/issue_413.png) |

## Layout

```
geo_agent.py        the harness (v1 / v1b / v2, --with-history)
tasks/              the exact task prompts used in the article
runs/               per-run run.json + answer.md (tokens, latency, tool calls)
conversations/      stored message history for follow-up turns
assets/             Sentry screenshots used in the write-up
docs/               the static replay page served by GitHub Pages
ARTICLE.md          the DEV.to submission text
```

MIT.

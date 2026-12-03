# ScaleDown Migration Plan — HedgeFund

> Generated: 2026-12-02T14:27:51.759Z
> Report version: 1

## Current AI Architecture

HedgeFund is a FastAPI + React wealth OS with two AI planes. The advisor (backend/app/advisor.py) runs a multi-step analysis chain and a streaming chat through OpenRouter, with tool definitions, caching and a web-search server tool (backend/app/websearch.py). The trading plane runs ScalpFX agents through a custom OpenRouter client (backend/trading/agents/openrouter.py): the forecaster returns a structured JSON forecast, base agents return structured insight JSON, and backend/trading/researcher_agent.py sends a large evidence corpus to a frontier model for a research proposal. Most calls are open-ended reasoning or generation and should stay on a frontier model. Narrow fits are the forecaster's direction/confidence decisions, the researcher's structured evidence and compression, and the advisor's per-round tool routing.

| Usage Pattern | Provider | Files | Purpose |
|---|---|---|---|
| Advisor analysis chain | openrouter | `backend/app/advisor.py` | Multi-step wealth analysis with tools and caching; open-ended reasoning, keep frontier. |
| Advisor chat | openrouter | `backend/app/advisor.py` | Streaming chat with tools; keep frontier, route tool choice only. |
| Web search | openrouter | `backend/app/websearch.py` | One web search per query through OpenRouter's server tool; not replaceable, but results can be summarized or extracted. |
| Trading forecaster | openrouter | `backend/trading/agents/forecaster.py` | Structured per-cycle forecast: direction, confidence, expected move, rationale. |
| Trading insight agents | openrouter | `backend/trading/agents/base.py` | Structured insight JSON (title, body, severity, tags); fields can be extracted, body stays generative. |
| Researcher | openai (OpenRouter base URL) | `backend/trading/researcher_agent.py` | Large evidence corpus to a frontier model for a research proposal. |
| OpenRouter client | openrouter | `backend/trading/agents/openrouter.py` | Custom HTTP client and budget; the integration point for a ScaleDown adapter. |

## Summary

| Metric | Value |
|---|---|
| Files scanned | 1003 |
| Files with AI API calls | 3 |
| Total integration opportunities | 4 |
| Providers detected | openai-compatible (OpenRouter), openai |

### Call Complexity Breakdown

| Complexity | Count |
|---|---|
| moderate | 3 |

## Prompt tuning status

> **Do not ship prompts, rubrics or tool descriptions written for another model as-is** (GPT, Claude, Jev, ...). They are drafts. Run `/slm-agent:optimize` on each call site against your own samples, then use the tuned winner. A call site is only **Ready** once it is Tuned (or you explicitly waive tuning).

**3 of 3 call sites are untuned.**

| File | Line | Opportunity | Status |
|---|---|---|---|
| `backend/trading/agents/forecaster.py` | 87 | classification | **Untuned** |
| `backend/trading/researcher_agent.py` | 156 | compression, extraction | **Untuned** |
| `backend/app/advisor.py` | 2119 | tool_routing | **Untuned** |

## 1. Replace Tool-Routing Calls with `sd_toolcall`

**Estimated savings: $0.05/1M input, $0 output; ~750 ms median**

| File | Line | Complexity | Confidence |
|---|---|---|---|
| `backend/app/advisor.py` | 2119 | moderate (3/5) | medium |

**Action:** Replace the frontier LLM call with a POST to `/v1/chat/completions` (`model: "toolcall"`) using the same `messages` and `tools`; read the single `tool_calls[0]`. Keep a frontier model for any step that writes prose.

## 2. Replace Classification Calls with `sd_classify`

**Estimated savings: ~95% per call**

| File | Line | Complexity | Confidence |
|---|---|---|---|
| `backend/trading/agents/forecaster.py` | 87 | moderate (3/5) | medium |

**Action:** Replace the frontier LLM call with a POST to `/classify`.

## 3. Replace Extraction Calls with `sd_extract`

**Estimated savings: ~95% per call**

| File | Line | Complexity | Confidence |
|---|---|---|---|
| `backend/trading/researcher_agent.py` | 156 | moderate (3/5) | medium |

**Action:** Replace the frontier LLM call with a POST to `/v1/chat/completions` (`model: "extract"`).

## 4. Add Context Compression with `sd_compress`

**Estimated savings: 50–70% on context tokens**

| File | Line | Complexity | Confidence |
|---|---|---|---|
| `backend/trading/researcher_agent.py` | 156 | moderate (3/5) | high |

**Action:** Before the LLM call, POST the context to `/compress/raw/`, check `results.success`, and pass `results.compressed_prompt` (the compressed context) plus the original prompt to the LLM.

## 5. Complex Call Decompositions

The following calls handle multiple tasks in a single LLM prompt.
Breaking them into focused sub-calls reduces cost and improves reliability.

### `backend/trading/agents/forecaster.py` (line 87)

**Complexity:** moderate (3/5)
**Reasons:** One prompt mixes direction classification, confidence scoring, expected move and a short rationale.; The expected move and reasoning are generative; only the decision fields are narrow.

| Step | Purpose | Handler | Notes |
|---|---|---|---|
| 1 | Pick direction up/down/flat | ScaleDown `sd_classify → POST /classify` | sd_classify with three rubrics |
| 2 | Score confidence 0-1 | ScaleDown `sd_classify → POST /classify` | sd_classify scale question |
| 3 | Expected move and one-line rationale | Frontier LLM | Keep the frontier model or the existing heuristic |

### `backend/trading/researcher_agent.py` (line 156)

**Complexity:** moderate (3/5)
**Reasons:** Large dynamic evidence corpus injected at runtime.; The final proposal is open-ended generation and stays on the frontier model.

| Step | Purpose | Handler | Notes |
|---|---|---|---|
| 1 | Extract bench and ledger facts | ScaleDown `sd_extract → POST /v1/chat/completions (model: extract)` | sd_extract with a schema for family, phase, verdict, metrics |
| 2 | Compress the remaining documents | ScaleDown `sd_compress → POST /compress/raw/` | sd_compress with the proposal question as prompt |
| 3 | Write the research proposal | Frontier LLM | Keep the frontier model for synthesis |

### `backend/app/advisor.py` (line 2119)

**Complexity:** moderate (3/5)
**Reasons:** Tool routing is mixed with multi-step analysis and synthesis.; The chat streams and the chain keeps state across rounds, so only the routing step can move.

| Step | Purpose | Handler | Notes |
|---|---|---|---|
| 1 | Choose the next tool and arguments | ScaleDown `sd_toolcall → POST /v1/chat/completions (model: toolcall)` | sd_toolcall, exactly one call per round |
| 2 | Analyse results and answer | Frontier LLM | Keep the frontier model for the analysis and prose |

## 6. Model limits and what is NOT a fit

| Model | Endpoint | Limits |
|---|---|---|
| `sd_classify` | POST /classify (also POST /v1/scaledown, the Jev-compatible Decisions API) | Single-label: up to 20 labels. Multi-label (`multi_label: true`): up to 16 labels. Every label needs a rubric: a positive yes/no question. `chunks` batches up to 50 inputs against one label set (profile billed once). `reasoning` defaults to true and roughly doubles billed input tokens; send false unless you read it. |
| `sd_extract` | POST /v1/chat/completions (model: extract) | Define fields with `response_format` json_schema (preferred) or a flat top-level `entities` map. Up to 30 distinct values returned per entity type. Enum / oneOf-const properties are routed to the classifier (2-20 labels each). `$ref` / `$defs` are not supported: inline the schema. `threshold`, `top_n`, `context_chars`, `document`, `document_mime_type` are passed via extra_body. |
| `sd_summarize` | POST /v1/chat/completions (model: summarize) | `max_tokens` is capped at 1000 (default). `finish_reason: "length"` means the summary was cut off. System message carries optional style/focus instructions; last user message is the text. |
| `sd_toolcall` | POST /v1/chat/completions (model: toolcall) with `tools` | Exactly ONE tool call per response: no parallel tool calls. 1-64 tools per request, unique names, `type: "function"` only. Always returns a tool call (`content` is always null); cannot decline. `tool_choice: "none"`, `stream: true` and `response_format` are rejected (400). Sampling params are accepted but ignored. Arguments always validate against the tool's JSON Schema. |
| `sd_compress` | POST /compress/raw/ | Compresses `context`; the `prompt` (question) is kept intact and must still be sent to your LLM. Result is nested under `results`: check `results.success`, fall back to the original context if false. |

**Keep these on a frontier LLM:**

- Streaming responses (toolcall does not stream).
- Parallel tool calls in a single response (toolcall returns exactly one).
- Free-form generation, chat, code writing, reasoning chains: keep a frontier LLM.
- Calls whose prompt mixes several tasks: decompose first; only move the narrow sub-tasks.

### What to tune per model

| Model | Prompt surface | Metric | First levers |
|---|---|---|---|
| `sd_classify` | label names + per-label rubrics (+ optional system_prompt) | Macro-F1 + confusion matrix (single-label); per-label precision/recall at the chosen threshold (multi-label); calibration (Brier / reliability) for noul-style yes/no questions; expected-value error for ordered scores | Rewrite each rubric as a specific positive yes/no question (no negations); Make rubrics independent: remove overlap that splits probability mass |
| `sd_extract` | entity names + descriptions (+ system instruction) | Per-field precision / recall / F1 with a real-vs-empty split (a field can't look good by returning nothing); exact-match for classification keys | Phrase descriptions as instructions ('Find the first and last name of the person'), not bare nouns; Use lowercase / Title Case labels; test synonyms for the label name |
| `sd_summarize` | system-message instructions (style, focus, length) | Faithfulness (no unsupported claims) + ROUGE vs. baseline + length/format compliance + truncation rate | State format and focus explicitly (bullets, audience, what to omit); Cap length via max_tokens (<= 1000) and watch finish_reason |
| `sd_toolcall` | tool names/descriptions, parameter descriptions/enums, system disambiguation rules | Tool-name accuracy + argument exact-match + schema-valid rate (BFCL-style), plus latency | Put formats in parameter descriptions ('city and state, e.g. Portland, OR'); Use enum for closed vocabularies; describe units/conventions |
| `sd_compress` | compression rate + what is passed as `prompt` vs `context` | Compression ratio AND downstream answer correctness with your LLM (never ratio alone) | Sweep `rate` ('auto' vs fixed values); Make sure the question goes in `prompt`, bulk text in `context` |

## ScaleDown HTTP API

All ScaleDown SLMs are called via REST. No SDK required.

**Base URL:** `https://api.scaledown.ai`
**Auth:** `x-api-key: $SCALEDOWN_API_KEY` (`/v1/chat/completions` also accepts `Authorization: Bearer $SCALEDOWN_API_KEY`)
**Docs:** https://docs.scaledown.ai/api-reference/

### sd_classify

```http
POST /classify
Content-Type: application/json
x-api-key: $SCALEDOWN_API_KEY

{
  "text": "<input text>",
  "labels": [
    { "name": "billing",   "rubric": "Does this describe a billing issue?" },
    { "name": "technical", "rubric": "Does this describe a technical issue?" }
  ],
  "reasoning": false
}
```

`reasoning` defaults to `true`, which adds a written explanation and roughly doubles the billed input tokens. Send `false` unless you read the `reasoning` field.

Response: `{ "top_label": "billing", "scores": { "billing": 0.99, "technical": 0.01 }, "labels": [...], "results": [...], "chunk_count": 1, "input_tokens": 250, "reasoning": "", "ocr_text": null }` — read `top_label` (and `scores` for the full distribution).

### sd_extract

```http
POST /v1/chat/completions
Content-Type: application/json
x-api-key: $SCALEDOWN_API_KEY

{
  "model": "extract",
  "messages": [
    { "role": "system", "content": "<optional global instruction>" },
    { "role": "user",   "content": "<input text>" }
  ],
  "entities": {
    "Name":  "Full name of a person",
    "Email": "Email address"
  }
}
```

Response: a standard `chat.completion`. The result is a JSON **string** in `choices[0].message.content`; parse it to get `{ "entities": [{ "text": "Alice", "type": "Name", "confidence": 0.98, "start": 0, "end": 5, "context": "..." }], "structured_result": null, "input_tokens": 229, "ocr_text": null }`. Group `entities[]` by `type` to get per-field values (up to 30 distinct values per type). `structured_result` is `null` for flat fields like these; it is only filled for nested object or array schemas.

### sd_compress

```http
POST /compress/raw/
Content-Type: application/json
x-api-key: $SCALEDOWN_API_KEY

{
  "context": "<retrieved documents or long background text>",
  "prompt":  "<user query or instruction>",
  "scaledown": { "rate": "auto" }
}
```

Response: `{ "results": { "success": true, "compressed_prompt": "...", "original_prompt": "...", "original_prompt_tokens": 4200, "compressed_prompt_tokens": 1400, "compression_ratio": 0.33 }, "successful": true, "total_original_tokens": 4200, "total_compressed_tokens": 1400, "num_successful": 1, "latency_ms": 52, "model_used": "gpt-4o" }`

The compression result is nested under `results` (a single object). Check `results.success`, then send `results.compressed_prompt` (the compressed **context**; the prompt is not folded in) together with your original prompt to the LLM.

### sd_summarize

```http
POST /v1/chat/completions
Content-Type: application/json
x-api-key: $SCALEDOWN_API_KEY

{
  "model": "summarize",
  "messages": [
    { "role": "system", "content": "Be concise." },
    { "role": "user",   "content": "<document to summarize>" }
  ],
  "max_tokens": 1000
}
```

Response: a standard `chat.completion`. Parse `choices[0].message.content` (a JSON string) to get `{ "summary": "...", "input_chars": 4200, "output_chars": 380, "latency_ms": 120, "input_tokens": 1050, "finish_reason": "stop", "notice": null, "ocr_text": null }` and read `summary`. `max_tokens` is capped at 1000; `finish_reason: "length"` means the summary was cut off.

### sd_toolcall

```http
POST /v1/chat/completions
Content-Type: application/json
x-api-key: $SCALEDOWN_API_KEY

{
  "model": "toolcall",
  "messages": [{ "role": "user", "content": "Book Le Petit Bistro for 2 tonight at 8pm" }],
  "tools": [{ "type": "function", "function": { "name": "book_restaurant", "description": "Book a table", "parameters": { "type": "object", "properties": { "restaurant": { "type": "string" }, "party_size": { "type": "integer" }, "time": { "type": "string" } }, "required": ["restaurant", "party_size", "time"] } } }]
}
```

Response: a standard `chat.completion` with `content: null` and exactly one `choices[0].message.tool_calls[0]` (`function.name` is always one of your tools; `function.arguments` is a JSON string that validates against its schema). `finish_reason` is always `"tool_calls"`. Not supported (400): `stream`, `response_format`, `tool_choice: "none"`, empty `tools`; max 64 tools. Accepts text, image (url/base64) and file inputs in messages.

### Decisions API (Jev-compatible classify)

```http
POST /v1/scaledown
{ "model": "classify-1", "state": "<text>", "questions": { "category": { "type": "choice", "criteria": { "billing": "..." } }, "angry": { "type": "noul", "instructions": "..." }, "severity": { "type": "score", "criteria": ["low", "mid", "high"] } } }
```

Response: `{ "answers": { "category": { "type": "choice", "choice": "billing", "probabilities": {...}, "confidence": 0.9 }, "angry": { "type": "noul", "noul": 0.12 }, "severity": { "type": "score", "score": 1.43 } }, "usage": {...} }`

### Batch API

```http
POST /v1/batches        # JSONL, max 50 lines: {"custom_id","method":"POST","url":"/v1/chat/completions","body":{"model":"extract|summarize|classify", ...}}
GET  /v1/batches/{id}   # poll until status is completed | failed
GET  /v1/batches/{id}/output   # JSONL, one line per custom_id; parse choices[0].message.content as JSON
```

### OpenAI SDK / OpenRouter

Point an unmodified OpenAI client at `https://api.scaledown.ai/v1` with your ScaleDown key and `model` set to `extract`, `summarize` or `toolcall` (`-1` suffix pins version 1). Also listed on OpenRouter as `scaledown/<model>`.

### Errors

| Status | Meaning | Fix |
|---|---|---|
| 401/403 | Missing or wrong key | Send the key in `x-api-key` (chat completions also accepts `Authorization: Bearer`) |
| 404 / DNS | Wrong host or path | The API host is api.scaledown.ai; check the path (e.g. /v1/chat/completions, /classify) |
| 400 | Contract violation | Toolcall: non-empty tools, no stream/response_format/tool_choice none. Batch: <= 50 items, model must be extract/summarize/classify |
| 422 | Malformed body | classify: labels need name+rubric and <= 20; extract: classification key needs 2-20 labels; unreadable document |
| 429 / 503 | Backpressure | Retry with exponential backoff + jitter; never silently fall back to a wrong answer |
| 502 | Transient upstream | Idempotent: safe to retry with backoff |

Get a free API key (50M tokens free) at: https://scaledown.ai/dashboard

---
*Generated by ScaleDown Migration Agent at 2026-12-02T14:27:51.759Z · Report schema v1*

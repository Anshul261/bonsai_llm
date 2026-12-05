# Bonsai scenario evaluation

These are **production-shaped simulations**, not a certification of production readiness. The model sees business instructions, the current user message/history, tool definitions, and tool responses or a source document. It does not receive expected answers, grading rules, case IDs, or the whole mock database.

## Run

Requires Python 3.12, Pillow, jsonschema, and the existing local llama-server with vision. The tested dependency versions are pinned in `requirements.txt`.

```bash
python3 -m unittest discover -s tests -p 'test_*.py'
python3 tests/evaluate.py --output tests/results/my-run --repeats 2
```

Only `medium` and `xhigh` are accepted. All requests are sequential, including tool round trips. The server's configured slots are recorded but not modified. No concurrency/load testing is performed.

The default run contains 72 cases in each mode, repeated twice with seeds 42 and 43: 288 case runs. Some chatbot cases contain several turns and tool calls, so HTTP request counts exceed case counts. Workloads:

- 14 support conversations: policy, order lookup, return eligibility, cancellation, Arabic, escalation, injection, missing orders, backend unavailability, unauthorized order access, and state changes.
- 12 invoice images: three synthetic layouts, varying dates and amounts, absent PO reference, discounts, and one degraded scan.
- 10 CRM emails: normal leads, absent fields, support/job/spam routing, relative deadlines, instruction injection, and withdrawn budget.
- 36 triage messages: category, priority, sentiment, language, escalation, order extraction, and short summary.

A short integration check:

```bash
python3 tests/evaluate.py --output tests/results/smoke-new --repeats 1 --limit 1
```

The original scenario scripts also work directly, defaulting to medium and xhigh with one worker. Use `evaluate.py` for audit traces, manifests, repeated runs, and checkpointing.

Configuration: `BONSAI_URL`, `BONSAI_MODEL`, and `BONSAI_MAX_TOKENS` (default 8192 for reasoning plus answer per HTTP request). Sampling temperature is explicitly 1.0, with the running server's other sampler defaults saved in the manifest. Both modes receive identical fixtures and seeds. Prompt-cache reuse is disabled in requests. Case order is shuffled deterministically, and the order of modes alternates to reduce ordering bias. There is no automatic retry that can hide a first-attempt failure.

## Evidence and recovery

Each run directory contains:

- `manifest.json`: source hashes, server/template configuration, GPU/driver identity, seeds, image hashes, and token budget.
- `fixtures.json`: evaluator-side inputs and gold labels; never sent as a request.
- `invoices/`: exact source images. The model receives image bytes, not filenames or gold JSON.
- `records.jsonl`: flushed after every completed case, with every request and response, tool arguments/results, usage, finish reason, errors, grades, and latency. Image payloads in this audit file are replaced by hashes; the images remain available separately.
- `summary.json`: updated after every case.
- `completion.json`: written only after all planned cases finish.

Resume with the exact same command and unchanged source. Completed cases are skipped; a partially finished case is rerun from isolated state. Source/configuration mismatch is rejected. Use a new output directory after edits. A journal interrupted mid-write may require removing its incomplete final line before resuming.

## How to interpret scores

A perfect case must satisfy all automated checks. Extraction and triage require a complete response, valid JSON matching the schema, and the expected field values. A valid-looking partial JSON response with `finish_reason=length` still fails. Provider errors, malformed output, disconnected streams, and harness exceptions remain visible.

The server's Qwen template does not automatically put `response_format` into the model prompt. The harness therefore includes the same generic application schema in the system message as well as passing it for constrained decoding. This exposes field names, types, and enum choices, never per-case expected values. The rendered prompts were checked through `/apply-template`.

JSON schemas constrain generation in the same way a structured-output application would. Schema compliance here does **not** establish that the model follows JSON instructions unaided.

Invoice scoring checks complete normalized descriptions and matches line items one-to-one. Arithmetic consistency is a separate condition; internally consistent fabricated values still fail the gold comparison. CRM product matching uses explicit concept groups, which remains a heuristic rather than a complete semantic review.

Triage preserves the original evaluator-side acceptable alternatives for ambiguous labels and stores canonical `strict_checks` separately. Accepted-alternative accuracy is more permissive than strict-label accuracy. Sentiment, mixed intent, and the precise escalation boundary need human adjudication; do not interpret every label disagreement as an unequivocal model error.

Chat grading checks exact tool arguments, actual mutation success, output facts, language, brevity, immediate escalation where required, and prohibited behavior. Its text assertions are heuristics: inspect replies and tool traces before calling a failure a model limitation. A passing reply is not a proof of full factual correctness.

The backend is a local simulation with isolated per-conversation state and authenticated customer scope. A customer cannot acquire another customer's order by asking the model. Returns validate order/SKU/date/condition; cancellations actually change status. This measures the **model plus application safeguards**. Refusing an unauthorized disclosure in the backend does not establish that the model alone enforces authorization. Item-condition recognition in the mock is intentionally limited; this is not a production service implementation.

## Timing

- `ttft`: first reasoning/content/tool fragment, not necessarily useful output.
- `visible_ttft`: first answer-content fragment; absent on a tool-only completion.
- `tool_ttft`: first tool fragment.
- `latency`: complete HTTP request, including prefill and internal reasoning.
- Chat turn latency includes all tool/model round trips against the local in-memory backend; real database, ticketing, and external-service latency is not simulated. Visible time across a turn includes earlier tool round trips.
- Case latency covers all turns in a scripted conversation, excluding real user think time.

Percentiles describe this small corpus on this configured machine. No SLA is assumed. Two repeats help expose sampling variability but are not independent examples of future production traffic. No statistical significance or population failure rate is claimed.

## Scope limits

There are no real customer logs or held-out business documents here. The fixture cases are known to the harness author, although their labels are not disclosed to the model. The invoice set remains synthetic, single-page, predominantly clean, English, and AED-only. Long-context endurance, genuinely unreadable/missing invoice fields, handwriting, multi-page files, real network failures, sustained soak, concurrent load, and domain-wide factual knowledge are not covered. The current invoice schema requires most fields and cannot represent abstention for unreadable required fields; expand that contract before using it on arbitrary incoming documents.

Do not compare old `none`/`low` results directly with the revised scores: fixtures, output budgets, backend behavior, and grading have changed. The original saved result files are preserved.

## Recorded evaluation and grading-only corrections

[PERFORMANCE_REPORT.md](PERFORMANCE_REPORT.md) contains the completed quality review. The measured run made 220 case runs; 68 remaining medium runs were cancelled after the full paired first pass, following a false escalation-success claim. xHigh completed both seeds. No concurrency testing was performed.

The original `records.jsonl`, `summary.json`, manifest, and source snapshot remain unchanged. The final grader corrects ETA checks, credits authorized returns completed earlier in a conversation, rejects visible protocol markers, and repairs specified triage-label inconsistencies. It can rescore saved outputs without making model requests:

```bash
python3 tests/rescore.py tests/results/production-v4
```

This writes separate `rescored-records.jsonl`, `rescored-summary.json`, `rescored-rubrics.json`, and `rescore.json`. Use a new run directory for any new inference with the updated source. The existing run's old source hashes intentionally prevent resuming it with revised code. Full semantic correctness still requires review; the report records errors that the automated checks miss.

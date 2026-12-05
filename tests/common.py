"""HTTP harness. Gold labels never enter this layer; requests are auditable."""
import copy
import hashlib
import json
import os
import statistics
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BASE = os.environ.get("BONSAI_URL", "http://127.0.0.1:8080").rstrip("/")
MODEL = os.environ.get("BONSAI_MODEL", "bonsai-2-27b")
RESULTS = os.environ.get("BONSAI_RESULTS", str(Path(__file__).resolve().parent / "results"))
Path(RESULTS).mkdir(parents=True, exist_ok=True)
_print_lock = threading.Lock()
local = threading.local()


def log(*a):
    with _print_lock:
        print(*a, flush=True)


def audit_body(body):
    body = copy.deepcopy(body)
    for m in body["messages"]:
        if isinstance(m.get("content"), list):
            for part in m["content"]:
                if part.get("type") == "image_url":
                    url = part["image_url"]["url"]
                    part["image_url"]["url"] = "image-sha256:" + hashlib.sha256(url.encode()).hexdigest()
    return body


def chat(messages, *, reasoning="medium", tools=None, schema=None, max_tokens=None,
         temperature=None, timeout=180):
    if reasoning not in ("medium", "xhigh"):
        raise ValueError("Evaluation supports only medium and xhigh; high is not a model mode")
    # The Qwen template does not inject response_format into the prompt. Expose
    # the application output contract explicitly, never any per-case answers.
    messages = copy.deepcopy(messages)
    if schema:
        contract = "\n\nReturn a JSON object matching this application output schema. All fields must be present; use null only where permitted. This is a field contract, not source data:\n" + json.dumps(schema, ensure_ascii=False)
        if messages and messages[0]["role"] == "system":
            messages[0]["content"] += contract
        else:
            messages.insert(0, {"role": "system", "content": contract.strip()})
    # Equal, explicit reasoning+answer budget across workloads and modes.
    body = {"model": MODEL, "messages": messages,
            "max_tokens": max_tokens if max_tokens is not None else int(os.environ.get("BONSAI_MAX_TOKENS", "8192")),
            "reasoning_effort": reasoning, "temperature": 1.0 if temperature is None else temperature,
            "seed": getattr(local, "seed", 42), "cache_prompt": False}
    if tools:
        body["tools"] = tools
    if schema:
        body["response_format"] = {"type": "json_schema", "json_schema": {"name": "out", "schema": schema}}
    # Stream all requests to distinguish first event, reasoning, and visible output.
    body.update(stream=True, stream_options={"include_usage": True})
    req = urllib.request.Request(f"{BASE}/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    content, reasoning_c, calls, usage = "", "", {}, {}
    first_event = first_token = first_visible = first_tool = finish = error = None
    done = False
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            for raw in resp:
                elapsed = time.perf_counter() - t0
                if elapsed > timeout:
                    raise TimeoutError("Request exceeded total time budget")
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if first_event is None:
                    first_event = elapsed
                if data == "[DONE]":
                    done = True
                    break
                ev = json.loads(data)
                if ev.get("error"):
                    raise RuntimeError(str(ev["error"]))
                if ev.get("usage"):
                    usage = ev["usage"]
                for ch in ev.get("choices", []):
                    d = ch.get("delta", {})
                    finish = ch.get("finish_reason") or finish
                    if d.get("content") or d.get("reasoning_content") or d.get("tool_calls"):
                        if first_token is None:
                            first_token = elapsed
                    if d.get("content"):
                        if first_visible is None:
                            first_visible = elapsed
                        content += d["content"]
                    reasoning_c += d.get("reasoning_content") or ""
                    for tc in d.get("tool_calls", []) or []:
                        if first_tool is None:
                            first_tool = elapsed
                        slot = calls.setdefault(tc.get("index", 0), {"id": None, "type": "function",
                            "function": {"name": "", "arguments": ""}})
                        slot["id"] = tc.get("id") or slot["id"]
                        for key in ("name", "arguments"):
                            slot["function"][key] += tc.get("function", {}).get(key) or ""
        if not done:
            error = "incomplete_stream"
    except urllib.error.HTTPError as exc:
        error = f"HTTP {exc.code}: {exc.read().decode(errors='replace')[:2000]}"
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    m = {"role": "assistant", "content": content or None}
    if reasoning_c:
        m["reasoning_content"] = reasoning_c
    if calls:
        m["tool_calls"] = [calls[k] for k in sorted(calls)]
    r = {"message": m, "usage": usage, "ttft": first_token, "first_event_s": first_event,
         "visible_ttft": first_visible, "tool_ttft": first_tool, "latency": time.perf_counter() - t0,
         "finish": finish, "error": error, "complete": not error and finish in ("stop", "tool_calls")}
    if hasattr(local, "trace"):
        local.trace.append({"request": audit_body(body), "response": r})
    return r


def parallel(fn, items, workers=1):
    with ThreadPoolExecutor(max_workers=workers) as ex:
        return list(ex.map(fn, items))


def pct(xs, p):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    k = (len(xs) - 1) * p / 100
    f, c = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[f] + (xs[c] - xs[f]) * (k - f)


def latency_summary(recs):
    lat = [r["latency"] for r in recs]
    ttft = [r.get("ttft") for r in recs]
    out_tok = [r.get("usage", {}).get("completion_tokens", 0) for r in recs]
    def rounded(x):
        return round(x, 3) if x is not None else None
    return {"n": len(recs), "p50_s": rounded(pct(lat, 50)), "p95_s": rounded(pct(lat, 95)),
            "max_s": rounded(max(lat)) if lat else None,
            "ttft_p50_s": rounded(pct(ttft, 50)), "ttft_p95_s": rounded(pct(ttft, 95)),
            "out_tokens_mean": rounded(statistics.mean(out_tok)) if out_tok else 0,
            "out_tokens_total": sum(out_tok)}


def save(name, obj):
    p = Path(RESULTS) / name
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False))
    tmp.replace(p)
    return str(p)


def parse_json(s):
    try:
        obj = json.loads(s)
        if not isinstance(obj, dict):
            raise ValueError("Expected a JSON object")
        return obj, None
    except Exception as e:
        return {}, str(e)


def validate_output(r, schema):
    from jsonschema import Draft202012Validator
    got, err = parse_json(r["message"].get("content") or "")
    errors = list(Draft202012Validator(schema).iter_errors(got))
    issues = ([err] if err else []) + [e.message for e in errors]
    if not r["complete"]:
        issues.append(r["error"] or f"finish_reason={r['finish']}")
    return got, "; ".join(issues) or None

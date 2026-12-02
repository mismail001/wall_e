"""Provider adapters against a local mock server. No bench or site needed:
env/bin/python apps/eva/eva/tests/test_providers.py
"""
import base64, io, json, os, sys, threading
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from http.server import BaseHTTPRequestHandler, HTTPServer
from eva.agent import providers as P
from eva.agent.loop import ModelConfig, run_turn, TurnFailed

SEEN, SCRIPT = [], []
REJECT = {"reasoning_effort": False}

def oa_chunks(text=None, calls=None, finish="stop", usage=(100, 20, 30)):
    out = []
    base = {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": "m"}
    if text:
        for piece in (text[: len(text)//2], text[len(text)//2 :]):
            out.append({**base, "choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}]})
    for i, (cid, name, args) in enumerate(calls or []):
        out.append({**base, "choices": [{"index": 0, "delta": {"tool_calls": [{"index": i, "id": cid, "type": "function", "function": {"name": name, "arguments": ""}}]}, "finish_reason": None}]})
        a = json.dumps(args)
        out.append({**base, "choices": [{"index": 0, "delta": {"tool_calls": [{"index": i, "function": {"arguments": a[:5]}}]}, "finish_reason": None}]})
        out.append({**base, "choices": [{"index": 0, "delta": {"tool_calls": [{"index": i, "function": {"arguments": a[5:]}}]}, "finish_reason": None}]})
    out.append({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]})
    out.append({**base, "choices": [], "usage": {"prompt_tokens": usage[0], "completion_tokens": usage[1], "total_tokens": usage[0]+usage[1], "prompt_tokens_details": {"cached_tokens": usage[2]}}})
    return b"".join(f"data: {json.dumps(c)}\n\n".encode() for c in out) + b"data: [DONE]\n\n"

def an_stream(text, stop="end_turn"):
    ev = [{"type": "message_start", "message": {"id": "m", "type": "message", "role": "assistant", "model": "c", "content": [], "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 50, "output_tokens": 1, "cache_read_input_tokens": 7, "cache_creation_input_tokens": 3}}},
          {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
          {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}},
          {"type": "content_block_stop", "index": 0},
          {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 5}},
          {"type": "message_stop"}]
    return b"".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in ev)

class Mock(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        body = json.dumps({"object": "list", "data": [{"id": i, "object": "model", "created": 0, "owned_by": "x"} for i in ["models/gemini-x", "gpt-z", "text-embedding-3-small", "whisper-1", "gpt-image-1"]]}).encode()
        self.send_response(200); self.send_header("content-type", "application/json"); self.end_headers(); self.wfile.write(body)
    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["content-length"])))
        SEEN.append((self.path, req))
        if "reasoning_effort" in req and REJECT["reasoning_effort"]:
            body = json.dumps({"error": {"message": "Unrecognized request argument supplied: reasoning_effort", "type": "invalid_request_error"}}).encode()
            self.send_response(400); self.send_header("content-type", "application/json"); self.end_headers(); self.wfile.write(body); return
        self.send_response(200); self.send_header("content-type", "text/event-stream"); self.end_headers()
        self.wfile.write(SCRIPT.pop(0))

srv = HTTPServer(("127.0.0.1", 0), Mock); port = srv.server_port
threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{port}/v1"

def check(label, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + label + (f"  {detail}" if detail else ""))
    if not ok: check.failed += 1
check.failed = 0

TOOLS = [{"name": "get_list", "description": "List records", "input_schema": {"type": "object", "properties": {"doctype": {"type": "string"}}, "required": ["doctype"]}, "eager_input_streaming": True},
         {"type": "web_search_20260209", "name": "web_search", "max_uses": 5}]

# a minimal PDF with text
from pypdf import PdfWriter
from pypdf.generic import NameObject, DictionaryObject, StreamObject, ArrayObject, NumberObject
w = PdfWriter(); page = w.add_blank_page(300, 200)
font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"), NameObject("/BaseFont"): NameObject("/Helvetica")})
page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): w._add_object(font)})})
cs = StreamObject(); cs.set_data(b"BT /F1 12 Tf 20 100 Td (Invoice total 4200 SAR) Tj ET"); page[NameObject("/Contents")] = w._add_object(cs)
buf = io.BytesIO(); w.write(buf); PDF = base64.b64encode(buf.getvalue()).decode()

def history():
    return [{"role": "user", "content": [
        {"type": "text", "text": "<context>today</context>"},
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "iVBORw0KGgo="}},
        {"type": "document", "title": "inv.pdf", "source": {"type": "base64", "media_type": "application/pdf", "data": PDF}},
        {"type": "document", "title": "notes", "source": {"type": "text", "media_type": "text/plain", "data": "hello notes"}},
        {"type": "text", "text": "How many customers?"}]}]

def turn(adapter, msgs, effort="high", model="m-1"):
    stored, texts, executed = [], [], []
    def exe(uses):
        executed.extend(uses)
        return [{"type": "tool_result", "tool_use_id": u["id"], "content": json.dumps({"count": 42})} for u in uses]
    r = run_turn(adapter, ModelConfig(model, effort, 64000, 6), system=[{"type": "text", "text": "You are EVA."}], tools=TOOLS,
                 messages=msgs, persist=lambda role, b: stored.append((role, b)), execute_tools=exe, on_text=texts.append, on_reset=lambda: None, cancelled=lambda: False)
    return r, stored, texts, executed

# ---- 1. OpenAI-compatible: tool call then answer; Gemini-like provider (no native pdf, reasoning) that rejects reasoning_effort
prov = P.PROVIDERS["Google Gemini"]
ad = P.make_adapter(prov, "k", URL, timeout=10, max_retries=0)
REJECT["reasoning_effort"] = True
SCRIPT[:] = [oa_chunks(text="Let me check. ", calls=[("call_1", "get_list", {"doctype": "Customer"})], finish="tool_calls"),
             oa_chunks(text="You have 42 customers.", usage=(300, 10, 200))]
msgs = history()
r, stored, texts, executed = turn(ad, msgs)
reqs = [q for p, q in SEEN]
check("turn ends normally", r.stop == "end_turn", r.stop)
check("2 model calls", r.iterations == 2)
check("tool ran with parsed args", executed and executed[0]["input"] == {"doctype": "Customer"} and executed[0]["id"] == "call_1", executed)
check("streamed text reached the UI", "".join(texts) == "Let me check. You have 42 customers.", "".join(texts))
check("stored as Anthropic tool_use block", stored[0][1][-1]["type"] == "tool_use" and stored[0][1][0]["type"] == "text")
check("final answer stored", stored[-1] == ("assistant", [{"type": "text", "text": "You have 42 customers."}]))
check("usage mapped (input excludes cached)", r.usage == {"input_tokens": 170, "output_tokens": 30, "cache_read_input_tokens": 230, "cache_creation_input_tokens": 0}, r.usage)
check("context tokens = last prompt size", r.context_tokens == 300)
check("reasoning_effort rejected once, then dropped", "reasoning_effort" in reqs[0] and all("reasoning_effort" not in q for q in reqs[1:]), [("reasoning_effort" in q) for q in reqs])
first = reqs[1]
check("tools in function format, web_search omitted", [t["function"]["name"] for t in first["tools"]] == ["get_list"] and first["tools"][0]["function"]["parameters"]["required"] == ["doctype"])
check("system prompt first", first["messages"][0] == {"role": "system", "content": "You are EVA."})
parts = first["messages"][1]["content"]
check("image -> image_url data URI", parts[1] == {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}})
check("PDF -> extracted text for this provider", parts[2]["type"] == "text" and "Invoice total 4200 SAR" in parts[2]["text"], parts[2]["text"][:80])
check("text document -> text part", "hello notes" in parts[3]["text"])
second = reqs[2]["messages"]
check("assistant tool_calls replayed", second[2]["tool_calls"][0]["function"] == {"name": "get_list", "arguments": '{"doctype": "Customer"}'} and second[2]["content"] == "Let me check. ")
check("tool result as role=tool", second[3] == {"role": "tool", "tool_call_id": "call_1", "content": '{"count": 42}'})
check("effort mapped high", reqs[0].get("reasoning_effort") == "high")

# ---- 2. OpenAI provider: PDF sent natively; stream_usage + parallel flag present
SEEN.clear(); REJECT["reasoning_effort"] = False
ad2 = P.make_adapter(P.PROVIDERS["OpenAI"], "k", URL, timeout=10, max_retries=0)
SCRIPT[:] = [oa_chunks(text="Hi")]
r, *_ = turn(ad2, history(), effort="max", model="gpt-z")
q = SEEN[0][1]
check("OpenAI gets PDF as file part", q["messages"][1]["content"][2]["type"] == "file" and q["messages"][1]["content"][2]["file"]["filename"] == "inv.pdf")
check("OpenAI effort max -> high", q["reasoning_effort"] == "high")
check("stream_options include_usage", q["stream_options"] == {"include_usage": True})
check("DeepSeek-like provider sends no reasoning_effort", "reasoning_effort" not in P.OpenAIAdapter(P.PROVIDERS["DeepSeek"], "k", URL, 5, 0)._params(ModelConfig("d"), [], [], history()))

# ---- 3. 'stop' finish with tool calls is treated as tool_use; truncated tool args are refused
SEEN.clear()
SCRIPT[:] = [oa_chunks(calls=[("", "get_list", {"doctype": "Item"})], finish="stop"), oa_chunks(text="done")]
r, stored, _, executed = turn(ad2, history())
check("finish=stop with calls still runs tools", executed and executed[0]["name"] == "get_list" and executed[0]["id"].startswith("call_"), executed)
SCRIPT[:] = [oa_chunks(calls=[("c9", "get_list", {"doctype": "Item"})], finish="length")]
try:
    turn(ad2, history()); check("truncated call refused", False)
except TurnFailed as e:
    check("truncated call refused", e.code == "tool_input_truncated", e.code)

# ---- 4. cancel mid-stream
SCRIPT[:] = [oa_chunks(text="abcdef")]
res = ad2.respond(ModelConfig("m"), [], [], history(), lambda t: None, lambda: True)
check("cancel returns None", res is None)

# ---- 5. history from Anthropic (thinking + web search blocks) replays to OpenAI cleanly
claude_hist = history() + [
    {"role": "assistant", "content": [{"type": "thinking", "thinking": "hmm", "signature": "s"}, {"type": "server_tool_use", "id": "srv", "name": "web_search", "input": {"query": "x"}},
                                      {"type": "web_search_tool_result", "tool_use_id": "srv", "content": []}, {"type": "text", "text": "Weather is fine."}, {"type": "tool_use", "id": "toolu_1", "name": "get_list", "input": {"doctype": "User"}}]},
    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": [{"type": "text", "text": "[]"}], "is_error": True}]},
    {"role": "assistant", "content": [{"type": "thinking", "thinking": "only thinking", "signature": "s"}]},
    {"role": "user", "content": [{"type": "text", "text": "and now?"}]}]
m = P.to_openai_messages([{"type": "text", "text": "S"}], claude_hist, False)
check("thinking/web search dropped, text + call kept", m[2] == {"role": "assistant", "content": "Weather is fine.", "tool_calls": [{"id": "toolu_1", "type": "function", "function": {"name": "get_list", "arguments": '{"doctype": "User"}'}}]})
check("error result flagged", m[3] == {"role": "tool", "tool_call_id": "toolu_1", "content": "Error: []"})
check("thinking-only message skipped", m[4] == {"role": "user", "content": [{"type": "text", "text": "and now?"}]})

# ---- 6. list models filters non-chat and strips models/
names = [x["id"] for x in ad2.list_models()]
check("list_models filters", names == ["gemini-x", "gpt-z"], names)

# ---- 7. error codes
import openai, httpx
def err(cls, status, msg):
    resp = httpx.Response(status, request=httpx.Request("POST", URL), json={"error": {"message": msg}})
    return cls(msg, response=resp, body=None)
check("401 -> bad_api_key", ad2.error_code(err(openai.AuthenticationError, 401, "bad key")) == "bad_api_key")
check("429 quota -> no_credit", ad2.error_code(err(openai.RateLimitError, 429, "You exceeded your current quota")) == "no_credit")
check("429 -> rate_limited", ad2.error_code(err(openai.RateLimitError, 429, "slow down")) == "rate_limited")
check("404 -> model_not_found", ad2.error_code(err(openai.NotFoundError, 404, "model nope")) == "model_not_found")
check("connection -> connection_error", ad2.error_code(openai.APIConnectionError(request=httpx.Request("POST", URL))) == "connection_error")
check("other -> None", ad2.error_code(KeyError("x")) is None)

# ---- 8. Anthropic adapter still works through the same loop
SEEN.clear()
an = P.make_adapter(P.PROVIDERS["Anthropic"], "k", None, timeout=10, max_retries=0)
an.client = an.client.with_options(base_url=f"http://127.0.0.1:{port}")
SCRIPT[:] = [an_stream("Hello from Claude")]
r, stored, texts, _ = turn(an, history())
path, q = SEEN[0]
check("anthropic: endpoint + tools untouched", path.startswith("/v1/messages") and q["tools"] == TOOLS and q["thinking"] == {"type": "adaptive"}, path)
check("anthropic: answer stored", stored[-1] == ("assistant", [{"type": "text", "text": "Hello from Claude"}]))
check("anthropic: usage", r.usage == {"input_tokens": 50, "output_tokens": 5, "cache_read_input_tokens": 7, "cache_creation_input_tokens": 3} and r.context_tokens == 60, (r.usage, r.context_tokens))
print(f"RESULT failures={check.failed}")

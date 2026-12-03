import os, json, time
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()
client = OpenAI(base_url="https://integrate.api.nvidia.com/v1",
                api_key=os.environ["NVIDIA_API_KEY"], timeout=40, max_retries=0)

CANDIDATES = [
    "nvidia/nemotron-3.5-lightning-30b-a3b",
    "mistralai/mistral-large-4-1t-a52b",
    "z-ai/glm-5.3-flash",
    "moonshotai/kimi-k3.1-pro",
    "minimaxai/minimax-m3.1-flash",
]
CLASSIFY = [{"type": "function", "function": {
    "name": "submit_classification", "description": "Submit the alert classification",
    "parameters": {"type": "object", "properties": {
        "severity": {"type": "string", "enum": ["Low", "Medium", "High", "Critical"]},
        "confidence": {"type": "number"}},
        "required": ["severity", "confidence"]}}}]

def forced_tool_json(m):
    r = client.chat.completions.create(
        model=m, max_tokens=800, tools=CLASSIFY,
        tool_choice={"type": "function", "function": {"name": "submit_classification"}},
        messages=[{"role": "user", "content": "Classify this alert: disk 91% on log-shipper"}])
    calls = r.choices[0].message.tool_calls or []
    if not calls:
        raise ValueError("no tool call; content=" + repr((r.choices[0].message.content or "")[:120]))
    return json.loads(calls[0].function.arguments)["severity"] in ("Low", "Medium", "High", "Critical")

def raw_json(m):
    r = client.chat.completions.create(
        model=m, max_tokens=800,
        messages=[{"role": "user", "content":
                   'Classify "disk 91% on log-shipper". Reply with ONLY JSON: {"severity":"Low","confidence":0.5}'}])
    txt = r.choices[0].message.content or ""
    try:
        json.loads(txt.strip().strip("`").removeprefix("json").strip()); return True
    except Exception:
        raise ValueError("raw reply: " + repr(txt[:120]))

for m in CANDIDATES:
    row = {"model": m}
    for name, fn in (("forced_tool", forced_tool_json), ("raw_json", raw_json)):
        t = time.time()
        try:
            row[name] = f"{'OK' if fn(m) else 'FAIL'} {time.time()-t:.1f}s"
        except Exception as e:
            row[name] = f"ERR {time.time()-t:.1f}s {type(e).__name__}: {str(e)[:110]}"
        time.sleep(2)
    print(row, flush=True)
import os, json, time, statistics
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()
client = OpenAI(base_url="https://integrate.api.nvidia.com/v1",
                api_key=os.environ["NVIDIA_API_KEY"], timeout=60, max_retries=0)
MODELS = ["nvidia/nemotron-3.5-lightning-30b-a3b",
          "nvidia/nemotron-3-ultra-550b-a55b",
          "nvidia/nemotron-3.5-super-vl-120b-a12b"]
TOOLS = [{"type": "function", "function": {
    "name": "submit_classification", "description": "Submit the classification",
    "parameters": {"type": "object", "properties": {
        "severity": {"type": "string", "enum": ["Low", "Medium", "High", "Critical"]},
        "confidence": {"type": "number"}}, "required": ["severity", "confidence"]}}}]

def call(m):
    r = client.chat.completions.create(
        model=m, max_tokens=1500, tools=TOOLS,
        tool_choice={"type": "function", "function": {"name": "submit_classification"}},
        messages=[{"role": "user", "content": "Classify: HTTP 500 rate above 15% right after a deploy"}])
    c = r.choices[0].message.tool_calls or []
    return bool(c) and json.loads(c[0].function.arguments)["severity"] in ("Low", "Medium", "High", "Critical")

for m in MODELS:
    times, ok = [], 0
    for _ in range(3):
        t = time.time()
        try: ok += bool(call(m)); times.append(time.time() - t)
        except Exception as e: times.append(float("nan")); print("  ", type(e).__name__)
        time.sleep(3)
    good = [x for x in times if x == x]
    print(m, f"ok {ok}/3", f"median {statistics.median(good):.1f}s" if good else "all failed", flush=True)
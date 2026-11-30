import os
from dotenv import load_dotenv
import anthropic

load_dotenv()

try:
    client = anthropic.Anthropic(
        api_key=os.getenv("ANTHROPIC_API_KEY"),
        timeout=60.0,   # 60 s, in seconds
        max_retries=0,  # one attempt, so the whole test stays within 60 s
    )
    r = client.messages.create(
        model="claude-haiku-5-5",
        max_tokens=1024,
        messages=[{"role": "user", "content": "What is machine learning? Answer in one sentence"}],
    )
    if r.stop_reason == "refusal":
        print("Refused:", r.stop_details.explanation if r.stop_details else "no details")
    else:
        print("Answer:", "".join(b.text for b in r.content if b.type == "text"))
except Exception as e:
    print(f"Error: {type(e).__name__}: {e}")

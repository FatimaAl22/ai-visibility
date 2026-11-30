import os
from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv()
client = genai.Client(
    api_key=os.getenv("GEMINI_API_KEY"),
    http_options=types.HttpOptions(timeout=60000),  # 60 s, in milliseconds
)

try:
    r = client.models.generate_content(
        model="gemini-3.8-flash",
        contents="In one sentence, what is machine learning?",
    )
    print("Answer:", r.text)
except Exception as e:
    print(f"Error: {type(e).__name__}: {e}")

import os, json, time
from datetime import datetime
from dotenv import load_dotenv
from openai import OpenAI
from google import genai
from google.genai import types, errors as genai_errors
import anthropic

load_dotenv()
openai_client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
gemini_client = genai.Client(
    api_key=os.getenv("GEMINI_API_KEY"),
    http_options=types.HttpOptions(timeout=60000),  # 60 s, in milliseconds
)

OPENAI_MODEL = "gpt-4o-mini"
GEMINI_MODEL = "gemini-3.8-flash"
ANTHROPIC_MODEL = "claude-haiku-5-5"
USE_GEMINI = False     # set to True to include Gemini in the checks
USE_ANTHROPIC = True   # set to False to leave Anthropic out
RUNS_PER_QUESTION = 3  # AI answers vary, so ask each question this many times per platform

GEMINI_RETRIES = 3        # extra tries after a 503 or a timeout
GEMINI_RETRY_WAIT = 10    # seconds between tries

# Only create the Anthropic client when it's used, so a missing key doesn't
# stop OpenAI-only runs. 60 s timeout, no automatic SDK retries.
anthropic_client = (
    anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"), timeout=60.0, max_retries=0)
    if USE_ANTHROPIC else None
)

def ask_openai(question):
    r = openai_client.responses.create(
        model=OPENAI_MODEL,
        tools=[{"type": "web_search_preview"}],
        input=question,
    )
    return r.output_text

def _gemini_should_retry(e):
    """True for a 503 (overloaded), a 504 deadline, or a client-side timeout."""
    if isinstance(e, genai_errors.APIError) and e.code in (503, 504):
        return True
    while e is not None:  # timeouts can be wrapped in other exceptions
        if "timeout" in type(e).__name__.lower():
            return True
        e = e.__cause__ or e.__context__
    return False

def ask_gemini(question):
    for attempt in range(1 + GEMINI_RETRIES):
        try:
            r = gemini_client.models.generate_content(
                model=GEMINI_MODEL,
                contents=question,
            )
            return r.text
        except Exception as e:
            if attempt == GEMINI_RETRIES or not _gemini_should_retry(e):
                raise  # reported by the question loop, which moves on
            print(f"    Gemini: {type(e).__name__}, retrying in {GEMINI_RETRY_WAIT}s "
                  f"(try {attempt + 2} of {1 + GEMINI_RETRIES})")
            time.sleep(GEMINI_RETRY_WAIT)

# Anthropic's server-side web search tool (runs on Anthropic's servers; billed
# per search). web_search_20250305 is the version the docs list as compatible
# with every model that supports web search.
ANTHROPIC_WEB_SEARCH = {"type": "web_search_20250305", "name": "web_search", "max_uses": 5}

def ask_anthropic(question):
    messages = [{"role": "user", "content": question}]
    for _ in range(3):  # a long search turn may pause; continue it at most twice
        r = anthropic_client.messages.create(
            model=ANTHROPIC_MODEL,
            max_tokens=4096,
            tools=[ANTHROPIC_WEB_SEARCH],
            messages=messages,
        )
        if r.stop_reason != "pause_turn":
            break
        # Send the paused turn back unchanged so Claude can carry on.
        so_far = messages[1]["content"] if len(messages) > 1 else []
        messages = [messages[0], {"role": "assistant", "content": list(so_far) + list(r.content)}]
    if r.stop_reason == "refusal":
        raise RuntimeError("Claude declined to answer this question")

    # The answer is built only from the model's text blocks. Search queries
    # (server_tool_use) and search results (web_search_tool_result) are skipped,
    # and so is narration written before the last search ("I'll search for...").
    blocks = list(r.content)
    last_search = max((i for i, b in enumerate(blocks)
                       if b.type in ("server_tool_use", "web_search_tool_result")), default=-1)
    return "".join(b.text for b in blocks[last_search + 1:] if b.type == "text")

def extract_brands(answer):
    r = openai_client.chat.completions.create(
        model=OPENAI_MODEL,
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content":
                "List every company or brand recommended in the text, in the order "
                "they first appear. Reply as JSON: {\"brands\": [\"...\", \"...\"]}"},
            {"role": "user", "content": answer},
        ],
    )
    return json.loads(r.choices[0].message.content)["brands"]

def position_of(brand, brands):
    for i, b in enumerate(brands, start=1):
        if brand.lower() in b.lower():
            return i
    return None

if __name__ == "__main__":
    # Drop the invisible byte-order mark (U+FEFF) that PowerShell adds to piped text
    brand = input("Brand name: ").strip().lstrip(chr(0xFEFF)).strip()
    if not brand:
        raise SystemExit("No brand name given.")

    # Website is optional; keep just the domain (e.g. "https://www.zaka.ai/about" -> "www.zaka.ai").
    website = input("Brand website (e.g. zaka.ai, optional): ").strip().lstrip(chr(0xFEFF)).strip()
    website = website.split("://", 1)[-1].split("/", 1)[0].lower()

    # One question per line; blank lines are skipped.
    questions_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "questions.txt")
    with open(questions_file, encoding="utf-8") as f:
        questions = [line.strip() for line in f if line.strip()]

    platforms = [("OpenAI", ask_openai)]
    if USE_GEMINI:
        platforms.append(("Gemini", ask_gemini))
    if USE_ANTHROPIC:
        platforms.append(("Anthropic", ask_anthropic))

    # 1. One record per question, platform and run.
    records = []
    for question in questions:
        print(f"\nQUESTION: {question}")
        for name, ask in platforms:
            results = []
            for run in range(1, RUNS_PER_QUESTION + 1):
                record = {
                    "question": question,
                    "platform": name,
                    "run": run,
                    "answer": None,
                    "brands": [],
                    "position": None,
                    "error": None,
                }
                try:
                    record["answer"] = ask(question)
                    record["brands"] = extract_brands(record["answer"])
                    record["position"] = position_of(brand, record["brands"])
                    pos = record["position"]
                    results.append(f"#{pos}" if pos else "-")
                except Exception as e:
                    record["error"] = f"{type(e).__name__}: {e}"
                    results.append("error")
                records.append(record)
            print(f"  {name}: runs [{', '.join(results)}]")

    # 2. Summary. Runs with an error don't count.
    def tally(rs):
        ok = [r for r in rs if r["error"] is None]
        hits = [r for r in ok if r["position"] is not None]
        return {"named": len(hits), "answers": len(ok), "failed": len(rs) - len(ok),
                "best_position": min((r["position"] for r in hits), default=None)}

    succeeded = [r for r in records if r["error"] is None]
    named = [r for r in succeeded if r["position"] is not None]
    total = len(succeeded)
    percent = round(100 * len(named) / total, 1) if total else 0.0
    per_platform = {name: tally([r for r in records if r["platform"] == name])
                    for name, _ in platforms}
    per_question = [
        {"question": q,
         **tally([r for r in records if r["question"] == q]),
         "per_platform": {name: tally([r for r in records
                                       if r["question"] == q and r["platform"] == name])
                          for name, _ in platforms}}
        for q in questions
    ]

    summary = {
        "runs_per_question": RUNS_PER_QUESTION,
        "answers_succeeded": total,
        "answers_failed": len(records) - total,
        "answers_named": len(named),
        "percent_named": percent,
        "named_first": sum(1 for r in named if r["position"] == 1),
        "per_platform": per_platform,
        "per_question": per_question,
    }

    def runs_text(t):
        s = f"{t['named']} of {t['answers']}"
        return s + (f" ({t['failed']} failed)" if t["failed"] else "")

    print(f"\n=== SUMMARY for {brand} ({RUNS_PER_QUESTION} runs per question) ===")
    print(f"Answers that succeeded: {total}"
          + (f" ({summary['answers_failed']} failed)" if summary["answers_failed"] else ""))
    print(f"Named in {len(named)} of {total} answers ({percent}%)")
    print(f"Named first: {summary['named_first']} time(s)")
    print("Per platform: " + ", ".join(
        f"{n} {p['named']}/{p['answers']} runs" for n, p in per_platform.items()))
    print("Per question:")
    for pq in per_question:
        print(f"  {runs_text(pq)} - {pq['question']}")
        print("      " + ", ".join(f"{n} {runs_text(t)}" for n, t in pq["per_platform"].items()))

    # 3. Save everything for reuse.
    results_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "results.json")
    with open(results_file, "w", encoding="utf-8") as f:
        json.dump({
            "brand": brand,
            "website": website,
            "date": datetime.now().isoformat(timespec="seconds"),
            "records": records,
            "summary": summary,
        }, f, ensure_ascii=False, indent=2)
    print(f"\nSaved {len(records)} records to {results_file}")
import os, json
from datetime import datetime
from dotenv import load_dotenv
from openai import OpenAI
from google import genai
from google.genai import types

load_dotenv()
openai_client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
gemini_client = genai.Client(
    api_key=os.getenv("GEMINI_API_KEY"),
    http_options=types.HttpOptions(timeout=60000),  # 60 s, in milliseconds
)

OPENAI_MODEL = "gpt-4o-mini"
GEMINI_MODEL = "gemini-3.8-flash"
USE_GEMINI = False  # set to True to include Gemini in the checks

def ask_openai(question):
    r = openai_client.responses.create(
        model=OPENAI_MODEL,
        tools=[{"type": "web_search_preview"}],
        input=question,
    )
    return r.output_text

def ask_gemini(question):
    r = gemini_client.models.generate_content(
        model=GEMINI_MODEL,
        contents=question,
    )
    return r.text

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

    # 1. One record per question and platform.
    records = []
    for question in questions:
        print(f"\nQUESTION: {question}")
        for name, ask in platforms:
            record = {
                "question": question,
                "platform": name,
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
                result = f"Named you #{pos}" if pos else "Not named"
            except Exception as e:
                record["error"] = f"{type(e).__name__}: {e}"
                result = f"Error: {record['error']}"
            records.append(record)
            print(f"  {name}: {result}")

    # 2. Summary. Answers with an error don't count.
    succeeded = [r for r in records if r["error"] is None]
    named = [r for r in succeeded if r["position"] is not None]
    total = len(succeeded)
    percent = round(100 * len(named) / total, 1) if total else 0.0
    per_platform = {}
    for name, _ in platforms:
        ok = [r for r in succeeded if r["platform"] == name]
        hits = [r for r in ok if r["position"] is not None]
        per_platform[name] = {"named": len(hits), "answers": len(ok)}

    summary = {
        "answers_succeeded": total,
        "answers_failed": len(records) - total,
        "answers_named": len(named),
        "percent_named": percent,
        "named_first": sum(1 for r in named if r["position"] == 1),
        "per_platform": per_platform,
    }

    print(f"\n=== SUMMARY for {brand} ===")
    print(f"Answers that succeeded: {total}"
          + (f" ({summary['answers_failed']} failed)" if summary["answers_failed"] else ""))
    print(f"Named in {len(named)} of {total} answers ({percent}%)")
    print(f"Named first: {summary['named_first']} time(s)")
    print("Per platform: " + ", ".join(
        f"{n} {p['named']}/{p['answers']}" for n, p in per_platform.items()))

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
# AI visibility check

Checks whether AI assistants mention your brand when people ask them for
recommendations. `check.py` asks each question in `questions.txt` to OpenAI
(and optionally Gemini), records which companies each answer names and where
your brand appears, and saves everything to `results.json`. `python -m report` turns
that file into a single self-contained `report.html`. The report has a score
ring, per-platform tallies, every answer, a PDF download and a shareable score
image.

## Install

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

On macOS/Linux, activate with `source venv/bin/activate`.

## Add your API keys

Copy the example file and put your own keys in the copy:

```powershell
copy .env.example .env
```

```
OPENAI_API_KEY=your_key_here
GEMINI_API_KEY=your_key_here
```

`.env` is listed in `.gitignore`, so it is never committed. The Gemini key
is only needed if you turn Gemini on (see below).

## Run

1. Put your questions in `questions.txt`, one per line.
2. Run the check. It asks only for the brand's website (`zaka.ai`,
   `www.zaka.ai` or a full `https://` address), then detects the company's
   name and location with OpenAI web search. Press Enter to accept them or
   type your own:

   ```powershell
   python check.py
   ```

3. Build the report from `results.json`:

   ```powershell
   python -m report
   ```

4. Open `report.html` in a browser. Use **Download PDF** to print it and
   **Save score image** for a 1200×630 PNG.

## Run from other code

```python
from check import run_check

results = run_check("zaka.ai", runs=1, platforms=["openai"],
                    on_progress=lambda stage, done, total, platform, question: ...)
print(results["id"], results["summary"]["percent_named"])
```

Leave `name` and `location` out to detect them, or pass them to skip
detection (`location=""` leaves it empty). Each check is saved to
`results/<id>.json`; the command line also writes the latest one to
`results.json`.

## Gemini is optional

Gemini is off by default. To include it, set this at the top of `check.py`:

```python
USE_GEMINI = True
```

Gemini calls time out after 60 seconds; a failed call is recorded as an error
and the check moves on. `test_gemini.py` sends one short question to check
that your Gemini key and model work.

## Report sections

Built: **Your score**, **What a customer saw** and **Every answer**.

Placeholders that show "Coming soon" (and are left out of the PDF):
Vs top competitor, Your story, Who AI recommends, Your fixes,
Why AI picks them, Can AI read your site?, Where competitors get picked,
Check again, Ask AI yourself.

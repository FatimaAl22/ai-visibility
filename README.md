# AI visibility check

Checks whether AI assistants recommend a company when customers ask them.

You give it a website. It reads the site, detects the company's name and location
(OpenAI with web search) and lets you confirm them. It then writes six questions a
customer might ask, puts each one to OpenAI, Gemini and Anthropic (each with web
search), and records which companies every answer names and where yours comes. The
result is a report.

**Report sections**

- Built: Your score, What a customer saw, Vs top competitor, Your story, Who AI
  recommends, Your fixes, Why AI picks them, Can AI read your site?, Where
  competitors get picked, Sites AI relied on, Did AI link to your website?, Every
  answer, Check again, Ask AI yourself (the questions asked, with your result, plus
  `EXTRA_QUESTIONS` untested ones saved as `extra_questions`; each with Copy and
  links that open ChatGPT, Perplexity or Google with it filled in).

**Check again.** The report's **Check again now** button (or
`python check.py --again results/<id>.json`) starts a new check of the same website
with the same name, location, questions and platforms. Nothing is detected or written
again, so the two results can be compared. The new check is saved with
`"previous_check": "<old id>"`, and its Check again section shows what changed since
then: the score (overall and per platform), who AI picks (the top 5 before and now),
each question, and your next fix. Only answers that came back are compared. A finished
check also shows "Check again in 7 days" (`CHECK_AGAIN_DAYS`) with an **Add to
calendar** button that downloads an `.ics` file. There is no email and nothing runs in
the background.

The report is one self-contained HTML page with **Download PDF** and **Save score
image** buttons.

Answers that fail or time out are never counted as "not mentioned". They are left out
of the score and shown as "Didn't answer".

## Install

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## API keys (.env)

The code reads three keys from `.env` in the project folder:

```
OPENAI_API_KEY=...
GEMINI_API_KEY=...
ANTHROPIC_API_KEY=...
```

`.env.example` lists all three. To leave a platform out, set
`USE_ANTHROPIC = False` in `aivis/config.py`. Gemini can be turned off the same way,
with `USE_GEMINI = False`. `.env` is in `.gitignore`, so it is never committed.

To check one key, `test_gemini.py` and `test_anthropic.py` each send one short
question (one paid call each).

## Run the web app

```powershell
python app.py
```

Then open http://127.0.0.1:5000. The app listens on this computer only.

On Windows, `start_app.bat` does the same in one step:
- It first stops anything already listening on port 5000.
- It opens the browser and writes the app's output to `app.log`.

In the app:
- Enter a website and press **Check**.
- **Quick check** asks each question once instead of `RUNS_PER_QUESTION` times, all at
  once.
- **More options**: company name, location, and companies to leave out of the
  comparison. Typing a location skips the "Is this right?" screen.
- At most 2 checks run at the same time.
- The web app never falls back to `questions.txt`, and it only starts once the
  location is confirmed or typed in.
- While a check runs, the progress page shows a live table of answers. When it's done,
  the page opens the report (`/report/<id>`).

Stopping the app with Ctrl+C saves any running check as "incomplete". The terminal
prints one line for each check it saved.

## Run from the command line

```powershell
python check.py
```

It asks for the website, shows what it detected, and asks you to accept or type the
name and location. Enter accepts a detected location only if it was confirmed on the
company's own site. The check then runs and prints the results.

- Each check is saved to `results/<id>.json`, and the latest one is also written to
  `results.json`.
- If the questions can't be written from the website, the general questions in
  `questions.txt` are used, with a warning.
- Ctrl+C saves the answers so far as "incomplete".

Options (`python check.py --help` lists them):

| Option | What it does |
|---|---|
| `--profile-only` | Detect the company and write the questions, then stop before asking any platform |
| `--platforms LIST` | Platforms for this run, e.g. `openai` or `openai,anthropic` (default: OpenAI plus whatever `USE_GEMINI` / `USE_ANTHROPIC` turn on) |
| `--runs N` | Runs per question (default 3) |
| `--workers N` | Answer calls running at once (default 6) |
| `--deadline N` | Seconds to wait for one answer before it counts as "Didn't answer" (default 45) |
| `--openai-model NAME` | Model for the OpenAI answers this run |
| `--exclude NAME` | Leave a company out of the competitor analysis; repeat for several (also works with `--reanalyze`) |
| `--again FILE` | Check the website of a saved check again with the same name, location, questions, platforms and runs, with no detection or question writing, and save it as a new check with `"previous_check"`. Can't be combined with `--runs`, `--platforms`, `--openai-model`, `--exclude` or `--profile-only` |

These redo one part of a saved check and save it back into that file:

| Option | What it does | AI calls |
|---|---|---|
| `--reanalyze FILE` | Competitor analysis (Who AI recommends, Vs top competitor, Where competitors get picked) | None if the saved name grouping covers every name. Otherwise one call to group the new names |
| `--regroup` | With `--reanalyze`: ask for a fresh name grouping instead of reusing the saved one | One |
| `--rewhy FILE` | Why AI picks them: the reasons the answers give for recommending you and your top 3 competitors, and the cautions they give (what AI warns people about), each with an exact quote checked against the answers. Needs the competitor analysis (run `--reanalyze` first if it's missing) | One (`WHY_MODEL`) |
| `--resources FILE` | Sites AI relied on, from the saved sources | None |
| `--restory FILE` | Your story | One |
| `--recrawl FILE` | Can AI read your site? (requests to the website only) | None |
| `--refixes FILE` | Your fixes, from the saved data | None |

For example:

```powershell
python check.py --resources results/<id>.json
```

There is no "quick" option on the command line. Use `--runs 1` instead.

## Build a report file

```powershell
python -m report
```

Reads `results.json` (the latest command-line check) and writes `report.html`. In the
web app, every saved check has its report at `/report/<id>`.

## Settings

All settings are in `aivis/config.py`:
- **Models:** `OPENAI_MODEL`, `OPENAI_ANSWER_MODEL`, `GEMINI_MODEL`, `ANTHROPIC_MODEL`.
- **Which platforms run:** `USE_GEMINI`, `USE_ANTHROPIC`.
- **Runs, workers and the answer deadline:** `RUNS_PER_QUESTION`, `WORKERS`,
  `DEADLINE`.
- **Questions and competitors:** `GENERATE_QUESTIONS`, `EXTRA_QUESTIONS`, `EXCLUDED_COMPETITORS`.
- **Check again:** `CHECK_AGAIN_DAYS` (the reminder's date, 7 days after the check).
- **Why AI picks them:** `WHY_MODEL` (the model for its one call), `WHY_COMPETITORS`
  (top competitors compared), `WHY_MAX_SNIPPETS` (answer parts per company) and
  `WHY_SNIPPET_CHARS`.
- **Site reading and the site check:** `SITE_*` and `CRAWL_*`.
- **Retries:** `RATE_LIMIT_*` and `GEMINI_RETRIES` / `GEMINI_RETRY_WAIT`.

The story model is `STORY_MODEL` in `aivis/analysis/story.py`.

**Time limits** are in the "Time limits" block of `aivis/config.py`. Every outside call
has one:
- the client timeouts `OPENAI_TIMEOUT`, `GEMINI_TIMEOUT` and `ANTHROPIC_TIMEOUT`;
- `BRANDS_TIME_LIMIT`, `DETECTION_TIME_LIMIT`, `REPAIR_TIME_LIMIT`,
  `QUESTIONS_TIME_LIMIT`, `GROUPING_TIME_LIMIT`, `STORY_TIME_LIMIT`, `WHY_TIME_LIMIT`;
- `SITE_PAGE_TIME_LIMIT`, `SITE_READ_TIME_LIMIT`, `CRAWL_REQUEST_TIME_LIMIT`;
- `CHECK_TIME_LIMIT` for the whole check (30 minutes).

A call that hits its limit counts as "timed out", a failure, never as "not mentioned".

## How checks are saved

Each check is one file, `results/<id>.json`, where `<id>` looks like
`20261208-135712-zaka-a88c22`. It's saved as it goes:

- **`"status": "running"`:** saved as soon as the questions are written, then again
  after every answer, together with the summary so far.
- **`"status": "complete"`:** saved at the end.
- **`"status": "incomplete"`:** the check stopped early (an error, Ctrl+C, the app
  stopping, or `CHECK_TIME_LIMIT`). The file keeps every answer so far, plus
  `"stopped_because"` and `"answers_planned"`. The report, the web app and the command
  line say "This check didn't finish" and give the `--re…` commands for the analyses
  that didn't run.

Checks saved before `"status"` existed count as complete.

Every save goes to a temporary file first, which then replaces the old one, so a crash
never leaves a half-written file.

## Project structure

```
app.py                 starts the web app (the app itself is web/app.py)
check.py               starts the command line (the code is aivis/cli.py)
start_app.bat          Windows: stop whatever is on port 5000, start the app, log to app.log
questions.txt          general questions, used by the command line when none can be written
requirements.txt       Python packages
pytest.ini             test settings (tests/ only)
test_gemini.py         one Gemini call, to check the key and model
test_anthropic.py      one Anthropic call, to check the key and model

aivis/                 the checker itself
  config.py            settings: models, platforms, runs, time limits; loads .env
  util.py              small helpers that import nothing from aivis (see below)
  storage.py           check ids, the safe save, load, and the "didn't finish" wording
  providers/
    __init__.py        shared by the platforms: cited sources, retrying after a rate limit
    openai.py          OpenAI client and answers (web search)
    gemini.py          Gemini client and answers (Google Search grounding)
    anthropic.py       Anthropic client and answers (web search)
  site/
    fetch.py           the one place that downloads web pages
    crawl_check.py     "Can AI read your site?" (robots.txt and pages, no AI calls)
  matching.py          reading the brands out of an answer and matching yours (whole words)
  profile.py           detecting the company and its location, writing the questions
  analysis/
    competitors.py     Who AI recommends / Vs top competitor / Where competitors get picked
    sources.py         Sites AI relied on / Did AI link to your website?
    story.py           Your story: what the site says against what the answers say
    why.py             Why AI picks them: reasons for you and the top competitors, quotes checked
    fixes.py           Your fixes: up to five, from the saved check only
  pipeline.py          run_check: a whole check, step by step; ALL_PLATFORMS; the summary;
                       again_setup() for checking again with the same setup
  again.py             Check again: what changed since the previous check, the .ics reminder
  cli.py               the command line: options, questions to you, printing

web/
  app.py               the Flask app: routes, background checks, progress, saving on stop
  templates/           home.html, confirm.html, progress.html, message.html, style.css

report/
  build.py             build_report(): puts the parts together into one HTML page
  template.html        the page skeleton
  style.css            the report's styles
  script.js            builds every section from the check's data, in the browser
  __main__.py          python -m report: results.json -> report.html

tests/                 offline tests (see below)
  conftest.py          fake API keys, fake AI clients, network blocked, temporary results folder
  fixtures/            a small invented check (BrightPath), its website text, a detection reply
  report_dom.js        runs the report's script under Node.js and prints what a reader sees
  test_*.py            one file per area (website, brands, location, detection, analyses,
                       why AI picks them, report, web app, summary, failures, saving,
                       ask AI yourself, check again, offline guard)
```

**Why `util.py` exists:** almost every module needs a few small things: the logger,
hiding API keys in error messages, cleaning up website addresses, the progress stage
names and the time-limit helper. `util.py` imports nothing from `aivis`, so any module
can import it without creating an import loop.

**Why `ALL_PLATFORMS` is in `pipeline.py`:** it maps each platform to its answer
function in `openai.py`, `gemini.py` and `anthropic.py`. Those three files import
shared helpers from `providers/__init__.py`. If the map lived there too, that file
would have to import the three files that import it, which is a loop. `pipeline.py`
is where the map is used, and `cli.py` imports it from there.

## Tests

```powershell
python -m pytest
```

The tests run fully offline:
- `.env` is never read, and the API keys are fake.
- The AI clients are replaced by fakes, and any network connection makes the test
  fail.
- Checks are saved to a temporary folder, never to `results/`.

The report tests that run the page's script need Node.js (`node` on the PATH). Without
it they are skipped.

## Using it from other code

```python
from aivis.pipeline import run_check

results = run_check("zaka.ai", name="ZAKA", location="Beirut, Lebanon",
                    runs=1, platforms=["openai"])
print(results["status"], results["summary"]["percent_named"], results["file"])
```

This makes real AI calls. Leave `name` and `location` out to detect them; with
`location=""` the location is left empty without detecting. Other useful arguments:
`workers`, `deadline`, `exclude`, `on_progress(stage, done, total, platform, question)`
and `on_answer(record)`. With `profile_only=True` it returns after writing the
questions, without asking any platform or saving.

The check is saved to `results/<id>.json`, and its path is in `results["file"]`.

To build a report from a saved check:

```python
from aivis.storage import load_results
from report import build_report

html = build_report(load_results("results/<id>.json"))
```

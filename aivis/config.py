"""Settings: models, limits and the platform list.
Importing this module loads .env (the API keys)."""
import os

from dotenv import load_dotenv

load_dotenv()

OPENAI_MODEL = "gpt-4o-mini"          # brand extraction, profile detection, question generation (cheap)
OPENAI_ANSWER_MODEL = "gpt-6-luna"    # the OpenAI answers being checked; --openai-model overrides
GEMINI_MODEL = "gemini-3.8-flash"
ANTHROPIC_MODEL = "claude-haiku-5-5"
USE_GEMINI = True      # set to False to leave Gemini out
USE_ANTHROPIC = True   # set to False to leave Anthropic out
RUNS_PER_QUESTION = 3  # AI answers vary, so ask each question this many times per platform
GENERATE_QUESTIONS = True  # build questions from the brand's website; False = use questions.txt
# Extra questions for people to try themselves (the report's "Ask AI yourself"), written
# in the same call as the questions and checked by the same rules. Never asked to the platforms.
EXTRA_QUESTIONS = 4
# "Check again": the report's reminder is for this many days after the check.
CHECK_AGAIN_DAYS = 7
# Companies to leave out of the competitor analysis (e.g. a partner), matched
# without regard to case against each company's name and its merged variants.
# --exclude "Name" adds to this for one run (or one --reanalyze).
EXCLUDED_COMPETITORS = []

# "Why AI picks them" (aivis/analysis/why.py): us and the top competitors, with
# the parts of the answers about each one, sent to WHY_MODEL in one call.
WHY_MODEL = "gpt-6-luna"     # the same model as the story comparison
WHY_COMPETITORS = 3          # top competitors compared with us
WHY_MAX_SNIPPETS = 12        # answer snippets per company, at most
WHY_SNIPPET_CHARS = 400      # a longer snippet is cut at a word

SITE_TIMEOUT = 15          # seconds per page
SITE_MAX_PAGES = 3         # internal pages to read besides the homepage
SITE_MAX_CHARS = 8000      # visible text sent to the model
# Picking the location (see profile.choose_location): mentions are counted in the
# full text of every page read plus up to LOCATION_CITED_PAGES of the company's
# own pages that detection cited. The most mentioned confirmed operating location
# replaces the order found only with a lead of LOCATION_CLEAR_LEAD mentions or more.
LOCATION_CITED_PAGES = 5
LOCATION_CLEAR_LEAD = 2
# Cited pages not counted: legal pages name countries for the law that applies
# (copyright, export rules), not for where the company works.
LOCATION_SKIP_PAGE_WORDS = ("terms", "privacy", "policy", "policies", "legal", "cookie",
                            "cookies", "disclaimer", "gdpr", "imprint", "impressum")
SITE_USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
# Internal links worth reading, in order of preference.
SITE_PAGE_HINTS = ("about", "service", "course", "training", "corporate",
                   "program", "solution", "bootcamp", "academy", "offer", "product")
# Addresses never read: articles and listing pages say little about the company.
SITE_SKIP_SEGMENTS = {"blog", "blogs", "news", "tag", "tags", "category", "categories",
                      "author", "authors", "press", "article", "articles", "post", "posts",
                      "event", "events", "feed", "page"}

# Gemini 3 thinking depth: "low", "medium" (the model's default) or "high"
# ("minimal" isn't supported by 3.8 Flash). The docs say "low" reduces
# time-to-answer; these answers are short recommendation lists, so "low" is used.
GEMINI_THINKING_LEVEL = "low"
GEMINI_RETRIES = 3        # extra tries after a 503 or a timeout
GEMINI_RETRY_WAIT = 10    # seconds between tries

WORKERS = 6               # answer calls running at once; --workers overrides
DEADLINE = 45             # seconds to wait for one answer (retries included); --deadline overrides.
                          # A late answer is recorded as "Didn't answer" (timed out).
RATE_LIMIT_RETRIES = 3    # extra tries after a 429 (rate limit), on any platform
RATE_LIMIT_WAIT = 20      # seconds before the 1st retry; 2x, 3x for the next ones
                          # (or the server's Retry-After, if it asks for longer)

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # the project folder
RESULTS_DIR = os.path.join(HERE, "results")   # one <id>.json per check

def default_platforms():
    """Platform keys used when none are given: OpenAI plus the USE_ flags."""
    return ["openai"] + (["gemini"] if USE_GEMINI else []) + (["anthropic"] if USE_ANTHROPIC else [])

# ---------- Time limits (seconds) ----------
# Every outside call has one. A call that hits its limit is recorded as "timed out"
# (a failure, never "not mentioned"); the check carries on without it. The limit is
# on one call: waits after a rate limit (429) come on top. A late call can't be
# stopped mid-way: it is abandoned and ends at its client timeout below.
OPENAI_TIMEOUT = 120         # each OpenAI request, set on the client
GEMINI_TIMEOUT = 60          # each Gemini request, set on the client
ANTHROPIC_TIMEOUT = 60       # each Anthropic request, set on the client
BRANDS_TIME_LIMIT = 60       # reading the brands out of one answer
DETECTION_TIME_LIMIT = 120   # finding the company's name and location (web search)
REPAIR_TIME_LIMIT = 60       # repairing a detection reply that wasn't valid JSON
QUESTIONS_TIME_LIMIT = 90    # one question-writing call
GROUPING_TIME_LIMIT = 90     # grouping competitor names
STORY_TIME_LIMIT = 180       # comparing the story
WHY_TIME_LIMIT = 120         # "Why AI picks them": the one reasons call
SITE_PAGE_TIME_LIMIT = 30    # one page download, start to end (SITE_TIMEOUT is per network wait)
SITE_READ_TIME_LIMIT = 90    # no new pages after this long when reading a site
CRAWL_REQUEST_TIME_LIMIT = 30  # one site-check request, start to end
CHECK_TIME_LIMIT = 30 * 60   # the whole check: after this, no new answers are asked
                             # and it is saved as "incomplete"

CRAWL_TIMEOUT = 15        # seconds per request
CRAWL_MAX_REQUESTS = 8    # requests in total, all to the entered website
CRAWL_MAX_SECONDS = 60    # stop making new requests after this long

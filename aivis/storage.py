"""Loading and saving check results (results/<id>.json)."""
import json
import os
import re
import tempfile
import time
import uuid
from datetime import datetime

from aivis import config
from aivis.util import domain_stem, normalize_website

# A check id as new_check_id() makes it (also the only file names read as previous checks).
CHECK_ID_RE = re.compile(r"^\d{8}-\d{6}-[a-z0-9-]{1,63}-[0-9a-f]{6}$")

def new_check_id(website):
    """Unique and sortable, e.g. 20261202-153012-example-3f9a1c."""
    stem = re.sub(r"[^a-z0-9-]", "", domain_stem(normalize_website(website))) or "site"
    return f"{datetime.now():%Y%m%d-%H%M%S}-{stem}-{uuid.uuid4().hex[:6]}"

def save_results(results, path=None):
    """Write results to path, by default results/<id>.json. Returns the path.
    The write is safe: a crash leaves either the old file or the new one, never
    a half-written file (see write_json_safely)."""
    if path is None:
        os.makedirs(config.RESULTS_DIR, exist_ok=True)
        path = os.path.join(config.RESULTS_DIR, f"{results['id']}.json")
    write_json_safely(path, results)
    return path

def write_json_safely(path, data):
    """Write the JSON to a temporary file in the same folder, flush it to disk, then
    replace the file in one step. If anything fails, the temporary file is removed
    and the old file (if any) is left as it was."""
    folder = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=os.path.basename(path) + ".", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:  # Windows: the file is open elsewhere for a moment
                if attempt == 4:
                    raise
                time.sleep(0.1 * (attempt + 1))
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise

def check_status(data):
    """The check's status: "complete", "running" or "incomplete". Checks saved before "status"
    existed were only ever saved at the end, so they count as complete."""
    return data.get("status") or "complete"

def mark_stopped(data, reason):
    """A copy of a saved check that says "running" but isn't running any more
    (the program stopped without saving why): shown as "incomplete" with this
    reason. The file itself isn't changed."""
    if check_status(data) != "running":
        return data
    return {**data, "status": "incomplete", "stopped_because": data.get("stopped_because") or reason}

# The analyses that run after the answers: (key in the file, name, command that adds it).
ANALYSES = (("analysis", "competitors", "--reanalyze"),
            ("why", "why AI picks them", "--rewhy"),        # after: it reads the competitors
            ("sources_analysis", "sources", "--resources"),
            ("story", "story", "--restory"),
            ("crawl", "site check", "--recrawl"),
            ("fixes", "fixes", "--refixes"))   # last: it reads the others

def analyses_not_run(data):
    """[(name, command), ...] for the analyses a check doesn't have: missing, or
    skipped because the check stopped ("didn't run: ...")."""
    out = []
    for key, name, flag in ANALYSES:
        v = data.get(key)
        if v is None or (isinstance(v, dict) and str(v.get("error") or "").startswith("didn't run")):
            out.append((name, flag))
    return out

def _and(items):
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]

def unfinished_text(data):
    """For a check that didn't finish: what was saved, what the score uses, and
    which analyses didn't run with the commands that add them, e.g.
    "This check didn't finish (the app stopped). All 18 answers were saved, but the
    analyses didn't run: competitors, sources, story and fixes. To add them: python
    check.py --reanalyze / --resources / --restory / --refixes results/<id>.json"
    None for a complete check. (The report says the same.)"""
    status = check_status(data)
    if status == "complete":
        return None
    records = data.get("records") or []
    saved = len(records)
    planned = data.get("answers_planned") or saved
    reason = data.get("stopped_because")
    why = (f"This check didn't finish{f' ({reason})' if reason else ''}" if status == "incomplete"
           else "This check hasn't finished: it is still running, or it stopped without saving why")
    back = sum(1 for r in records if r.get("error") is None)
    uses = ("There is no score." if not saved
            else f"The score uses those {saved}." if back == saved
            else f"The score uses the {back} of them that came back." if back
            else "None of them came back, so there is no score.")
    missing = analyses_not_run(data)
    if missing:
        one = len(missing) == 1
        todo = (f"the {'analysis' if one else 'analyses'} didn't run: "
                f"{_and([n for n, _ in missing])}. To add {'it' if one else 'them'}: python check.py "
                f"{' / '.join(f for _, f in missing)} results/{data.get('id') or '<id>'}.json")
    if saved and saved == planned:
        # Every answer came in: what is missing is the analyses (if anything).
        return (f"{why}. All {saved} answers were saved"
                + (f", but {todo}" if missing else f". {uses}"))
    return (f"{why}: {saved} of {planned} answer{'' if planned == 1 else 's'} "
            f"{'was' if saved == 1 else 'were'} saved. {uses}"
            + (f" {todo[0].upper()}{todo[1:]}" if missing else ""))

def load_results(path):
    """A saved check (results/<id>.json or any results file), as a dictionary."""
    with open(path, encoding="utf-8") as f:
        return json.load(f)

"""Loading and saving check results (results/<id>.json)."""
import json
import os
import re
import uuid
from datetime import datetime

from aivis import config
from aivis.util import domain_stem, normalize_website

def new_check_id(website):
    """Unique and sortable, e.g. 20261202-153012-example-3f9a1c."""
    stem = re.sub(r"[^a-z0-9-]", "", domain_stem(normalize_website(website))) or "site"
    return f"{datetime.now():%Y%m%d-%H%M%S}-{stem}-{uuid.uuid4().hex[:6]}"

def save_results(results, path=None):
    """Write results to path, by default results/<id>.json. Returns the path."""
    if path is None:
        os.makedirs(config.RESULTS_DIR, exist_ok=True)
        path = os.path.join(config.RESULTS_DIR, f"{results['id']}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    return path

def load_results(path):
    """A saved check (results/<id>.json or any results file), as a dictionary."""
    with open(path, encoding="utf-8") as f:
        return json.load(f)

"""Brand names in answers: extracting the listed brands, whole-word matching of
our names (aliases), joint mentions ("AUB + ZAKA") and positions."""
import json
import re

from aivis import config
from aivis.config import OPENAI_MODEL
from aivis.providers import openai as openai_provider
from aivis.util import domain_stem, normalize_website, with_time_limit

def extract_brands(answer):
    r = with_time_limit(lambda: openai_provider.openai_client.chat.completions.create(
        model=OPENAI_MODEL,
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content":
                "List every company or brand recommended in the text, in the order "
                "they first appear. Reply as JSON: {\"brands\": [\"...\", \"...\"]}"},
            {"role": "user", "content": answer},
        ],
    ), config.BRANDS_TIME_LIMIT, "brand extraction")
    return json.loads(r.choices[0].message.content)["brands"]

def _name_pattern(name):
    """Whole-word, case-insensitive: "acme" matches "Acme", "ACME AI" and
    "Acme AI Inc." but not "Acmes". Spaces in the name match any spacing."""
    words = r"\s+".join(re.escape(w) for w in name.split())
    return re.compile(rf"(?<!\w){words}(?!\w)", re.I)

def find_brand(names, brands):
    """(position, exact listed brand string) of the first listed brand that
    contains any of the names as a whole word, or (None, None).
    names: one name or a list of names."""
    if isinstance(names, str):
        names = [names]
    patterns = [_name_pattern(n) for n in names if n and n.strip()]
    for i, b in enumerate(brands, start=1):
        if any(p.search(b) for p in patterns):
            return i, b
    return None, None

def position_of(names, brands):
    """Position only; see find_brand."""
    return find_brand(names, brands)[0]

# Words and signs that join two companies in one brand string:
# "Other Co / ACME", "Acme & Other Co", "Other Co + ACME", "ACME x Other Co",
# "Other Co and ACME", "Other Co (in partnership with ACME)".
_JOINT_SPLIT = re.compile(
    r"\s*(?:[/&+|,;×]|\s(?:and|x|with|in\s+partnership\s+with|partnered\s+with|"
    r"together\s+with|in\s+collaboration\s+with|powered\s+by|by)\s)\s*", re.I)

def joint_partners(names, brand):
    """The other companies named in a brand string that names ours together
    with another one, e.g. "Other Co + ACME" -> ["Other Co"]. [] when the
    string is only ours ("ACME AI", "Acme-AI", "ACME (Paris)") or not ours."""
    if isinstance(names, str):
        names = [names]
    patterns = [_name_pattern(n) for n in names if n and n.strip()]
    if not any(p.search(brand) for p in patterns):
        return []
    unbracketed = " ".join(re.sub(r"[()\[\]{}]", " ", brand).split())  # "(with X)" -> "with X"
    parts = [p.strip(" \"'.-–—:") for p in _JOINT_SPLIT.split(unbracketed)]
    parts = [p for p in parts if re.search(r"[^\W\d_]", p)]  # keep parts with letters
    if len(parts) < 2 or not any(any(pt.search(p) for pt in patterns) for p in parts):
        return []
    return [p for p in parts if not any(pt.search(p) for pt in patterns)]

def _word_pattern(words):
    """Whole words, case-insensitive, any spacing between them."""
    return re.compile(r"(?<!\w)" + r"\s+".join(re.escape(w) for w in words.split()) + r"(?!\w)", re.I)

def _contains(text, quote):
    """True when the quote's words appear in the text in order (case and spacing ignored)."""
    words = re.findall(r"\w+", quote)
    if not words:
        return False
    return re.search(r"(?<!\w)" + r"\W+".join(re.escape(w) for w in words) + r"(?!\w)", text, re.I) is not None

def _match_names_of(data):
    names = (data.get("profile") or {}).get("match_names")
    if names:
        return names
    stem = domain_stem(normalize_website(data.get("website") or "")) if data.get("website") else ""
    return [n for n in (data.get("brand", "").lower(), stem if len(stem) >= 3 else "") if n]

def other_brands_of(record, match_names):
    """The record's other companies: saved, or worked out from its brands list
    with the same rules (our names and joint entries are ours, not theirs)."""
    if record.get("other_brands") is not None:
        return record["other_brands"]
    return [b for b in record.get("brands") or [] if find_brand(match_names, [b])[0] is None]

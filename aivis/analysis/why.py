"""Why AI picks them: the reasons the AI answers give for recommending us and our
top competitors, each backed by an exact quote from the answers, checked in code.
One call to WHY_MODEL (no tools, JSON mode)."""
import html
import json
import re
from datetime import datetime

from aivis import config
from aivis.analysis.story import _answer_units, _story_name_patterns
from aivis.matching import _name_pattern
from aivis.profile import _json_from_text
from aivis.providers import openai as openai_provider
from aivis.providers import with_rate_limit_retry
from aivis.storage import load_results, save_results
from aivis.util import scrub_secrets, with_time_limit

WHY_PROMPT = """You read parts of AI assistant answers about several companies and find
the reasons the answers give for recommending each company, and the cautions they give.

Each snippet has an id like S12 and is about one company (named before it).
Reply with JSON only, in this shape:
{
  "companies": [
    {"name": "<company name exactly as given>",
     "reasons": [
       {"reason": "<2-5 words, e.g. 'hands-on bootcamps'>",
        "snippets": ["S1", "S4"],
        "quote": "<words copied exactly from ONE of those snippets that say it>"}
     ],
     "cautions": [
       {"caution": "<2-5 words, e.g. 'needs programming experience'>",
        "snippets": ["S2"],
        "quote": "<words copied exactly from ONE of those snippets that say it>"}
     ]}
  ],
  "they_have_you_dont": [
    {"reason": "<2-5 words>",
     "from": [{"company": "<competitor name>", "reason": "<that competitor's reason, exactly as you wrote it above>"}]}
  ],
  "our_tone": {"tone": "positive" | "neutral" | "negative",
               "snippet": "S3",
               "quote": "<words copied exactly from that snippet>"}
}
Rules:
- 2 to 4 reasons per company, the ones the snippets give most often. Each reason is 2-5
  words. Use only what the snippets say; never add your own knowledge.
- A reason is something the answers give FOR recommending the company. Cautions,
  drawbacks, limits and warnings ("treat cautiously", "may not suit beginners",
  "expensive", "requires experience", "applications closed") are never reasons: put
  them in "cautions" (0 to 4 per company; empty list if there are none).
- "snippets": only ids of snippets about THAT company which say the reason or caution.
- "quote": copy the words exactly, character for character, from one of the cited snippets.
  Keep it short (a few words to one sentence). Never paraphrase.
- "they_have_you_dont": reasons given for the competitors that are never given for {us}.
  Each points to the competitor reasons (above) it comes from, never to a caution. Empty
  list if there are none.
- "our_tone": how the answers speak about {us}, with one exact quote from a snippet about
  {us}. Use null if there is no snippet about {us}."""

# Citation links and URLs glued into the text: "…training ([zaka.ai](https://zaka.ai/?utm_source=openai))",
# "…bootcamps.https://zaka.ai", "[1]", "[cite: 2, 3]".
_CITATION = re.compile(r"\s*\(\s*\[[^\]]*\]\((?:[^()]|\([^)]*\))*\)\s*\)")
_MD_LINK = re.compile(r"\[([^\]]+)\]\((?:[^()]|\([^)]*\))*\)")
_URL = re.compile(r"(?:https?://|www\.)[^\s)\]>\"']+", re.I)
_MARKERS = re.compile(r"\s*\[(?:\d+(?:\s*[,-]\s*\d+)*|cite[^\]]*)\]", re.I)


def clean_text(text, keep_lines=False):
    """Answer text -> plain snippet text: citation links and glued URLs removed,
    HTML entities decoded (&amp; -> &), spacing tidied. keep_lines: keep the
    line breaks and list markers (for a whole answer, before it is cut into parts)."""
    text = html.unescape(html.unescape(text or ""))   # "&amp;amp;" happens too
    text = _CITATION.sub("", text)
    text = _MD_LINK.sub(r"\1", text)
    text = _URL.sub("", text)
    text = _MARKERS.sub("", text)
    text = re.sub(r"\(\s*\)", "", text)               # brackets left empty
    text = re.sub(r"[ \t]+([.,;:!?])", r"\1", text)   # "word ." -> "word."
    if keep_lines:
        return "\n".join(re.sub(r"(?<=\S)[ \t]{2,}", " ", l.rstrip()) for l in text.splitlines())
    # Table rows: "| Beirut AI | A bootcamp | Four weeks |" -> "Beirut AI - A bootcamp - Four weeks";
    # a separator row ("|---|:--:|") leaves nothing.
    if "|" in text:
        cells = [c.strip() for c in text.split("|")]
        text = " - ".join(c for c in cells if c and not re.fullmatch(r":?-{2,}:?", c))
    return " ".join(text.split())


def _squash(s):
    """For comparing quotes: whitespace ignored."""
    return re.sub(r"\s+", "", s or "")


def _answer_key(r):
    return f"{r['platform']}|{r['question']}|{r.get('run', 1)}"


def pick_companies(data):
    """Us and the top WHY_COMPETITORS competitors from the saved competitor
    analysis (merged names; companies left out are not in its list). Returns
    (companies, None) or (None, the reason it can't run)."""
    a = data.get("analysis")
    if not isinstance(a, dict) or not a:
        return None, "there is no competitor analysis"
    if a.get("error"):
        return None, f"the competitor analysis didn't run ({a['error']})"
    excluded = {" ".join(str(n).lower().split()) for n in (a.get("excluded") or [])}
    others = [c for c in a.get("companies") or []
              if " ".join(c["name"].lower().split()) not in excluded][:config.WHY_COMPETITORS]
    if not others:
        return None, "the answers named no other companies"
    us = {"name": data.get("brand") or (a.get("us") or {}).get("name") or "Us", "is_us": True,
          "variants": list((data.get("profile") or {}).get("match_names") or []),
          "patterns": _story_name_patterns(data)}
    them = [{"name": c["name"], "is_us": False, "variants": list(c.get("variants") or []),
             "patterns": [_name_pattern(v) for v in dict.fromkeys([c["name"]] + list(c.get("variants") or []))
                          if v and v.strip()]}
            for c in others]
    return [us] + them, None


_LIST_ITEM = re.compile(r"^\s*(?:[-*•+]|\d+[.)])\s+")
_HEADING = re.compile(r"^\s*(#{1,6})\s")
_BOLD_LINE = re.compile(r"^\s*\*\*[^*]+\*\*:?\s*$")   # "**Acme AI**" on a line of its own


def _line_level(line):
    """Where a line sits in the answer's outline: a smaller number is higher up.
    Headings 1-6, a bold line on its own 7, a plain paragraph 9, a list item or
    an indented line 10 + its indent, a table row 50. Returns (level, structural)."""
    indent = len(line) - len(line.lstrip())
    h = _HEADING.match(line)
    if h:
        return len(h.group(1)), True
    if line.strip().startswith("|"):
        return 50, True
    if _LIST_ITEM.match(line):               # "1. **Acme**" is a list item, not a bold line
        return 10 + indent, True
    if _BOLD_LINE.match(line) and not indent:
        return 7, True
    return (10 + indent if indent else 9), False


def attributed_units(answer, companies, brands=()):
    """The answer cut into parts (story's _answer_units), each with the companies
    it is about:
    - A part under an entry (a heading, list item, bold line or table row that
      names a company) belongs to the companies that entry names, not to the
      ones the part itself mentions ("They partner with Beirut AI" under our
      entry is ours). When the outer entry names a company, it wins over entries
      inside it. An entry for a company that isn't compared (one of the answer's
      other brands) owns its parts too: they are nobody's here.
    - An entry that names us and a competitor ("Beirut AI + ZAKA") is ours only.
    - Parts outside every entry, or every part of an answer with no entries,
      get None: they go to the companies they name (see collect_snippets).
    Returns [(set of company names or None, part text)]."""
    text = clean_text(answer, keep_lines=True)
    lines = [l for l in text.splitlines() if l.strip() and l.strip() != "---"]
    other = [_name_pattern(b) for b in brands if isinstance(b, str) and b.strip()]

    def names_in(line):
        named = {c["name"] for c in companies if any(p.search(line) for p in c["patterns"])}
        us = next((c["name"] for c in companies if c["is_us"]), None)
        if us in named:
            named = {us}                     # a joint entry: ours only
        return named, bool(named) or any(p.search(line) for p in other)

    stack, owner_of = [], []                 # stack: (level, entry id or None, owners)
    entries = 0
    for line in lines:
        level, structural = _line_level(line)
        while stack and stack[-1][0] >= level:
            stack.pop()
        if structural:
            named, is_entry = names_in(line)
            if is_entry:
                entries += 1
            stack.append((level, entries if is_entry else None, named if is_entry else None))
        outer = next((s for s in stack if s[1] is not None), None)   # the outermost entry
        owner_of.append((outer[1], outer[2]) if outer else (None, None))
    if not entries:
        return [(None, clean_text(u)) for u in _answer_units(text)]
    # Consecutive lines with the same owner form one block, cut into parts as usual.
    blocks = []                              # [entry id, owners, lines]
    for line, (eid, owners) in zip(lines, owner_of):
        if not blocks or blocks[-1][0] != eid:
            blocks.append([eid, owners, []])
        blocks[-1][2].append(line)
    out = []
    for _, owners, block in blocks:
        parts = [p for p in (clean_text(u) for u in _answer_units("\n".join(block))) if p]
        for i, p in enumerate(parts):
            # "Heading: paragraph" is followed by the paragraph alone: keep it once.
            if i and parts[i - 1].endswith(": " + p):
                continue
            out.append((owners, p))
    return out


def collect_snippets(data, companies, limit=None):
    """For each company, the parts of the answers that came back (no error) about
    it, cleaned (see attributed_units):
    - a part under a company's entry belongs to that company;
    - a part outside every entry (or in an answer with no entries) belongs to the
      companies it names, as the line or sentence that names it with its
      description; one that names us and a competitor is ours only.
    At most `limit` per company, one per answer first so one long answer can't
    fill the list. Returns a list of
    {"id", "company", "platform", "question", "run", "answer", "text"}."""
    limit = config.WHY_MAX_SNIPPETS if limit is None else limit
    came_back = [r for r in data.get("records", []) if r.get("error") is None and r.get("answer")]
    units = [(r, attributed_units(r["answer"], companies, r.get("brands") or [])) for r in came_back]
    us_patterns = next((c["patterns"] for c in companies if c["is_us"]), [])
    out = []
    for c in companies:
        per_answer = []
        for r, parts in units:
            found, seen = [], set()
            for owners, u in parts:
                if owners is not None:
                    if c["name"] not in owners:
                        continue  # under another company's entry
                elif not any(p.search(u) for p in c["patterns"]):
                    continue
                elif not c["is_us"] and any(p.search(u) for p in us_patterns):
                    continue  # names us too: a joint mention, ours only
                if re.search(r"\w", u) and u.lower() not in seen:
                    seen.add(u.lower())
                    if len(u) > config.WHY_SNIPPET_CHARS:
                        u = u[:config.WHY_SNIPPET_CHARS].rsplit(" ", 1)[0] + "…"
                    found.append({"company": c["name"], "platform": r["platform"],
                                  "question": r["question"], "run": r.get("run", 1),
                                  "answer": _answer_key(r), "text": u})
            if found:
                per_answer.append(found)
        ordered = [a[i] for i in range(max(map(len, per_answer), default=0))
                   for a in per_answer if i < len(a)]
        picked, texts = [], set()
        for s in ordered:
            if len(picked) == limit:
                break
            if s["text"].lower() not in texts:
                texts.add(s["text"].lower())
                picked.append(s)
        out.extend(picked)
    for i, s in enumerate(out, start=1):
        s["id"] = f"S{i}"
    return out


def _ids(raw):
    """"S3", "[S3]", 3 or a list of them -> ["S3", ...]."""
    out = []
    for x in raw if isinstance(raw, list) else [raw]:
        m = re.fullmatch(r"\[?S?(\d+)\]?", str(x).strip(), re.I) if x is not None else None
        if m:
            out.append(f"S{int(m.group(1))}")
    return list(dict.fromkeys(out))


def _words(s):
    return " ".join(str(s or "").split())


def _name_key(s):
    """"American University of Beirut (AUB)" -> "americanuniversityofbeirut":
    the part in brackets, case, spaces and punctuation ignored."""
    return re.sub(r"[^\w]", "", re.sub(r"\([^)]*\)", "", str(s or "")).lower())


def _company_for(name, companies):
    """The company a name in the reply means: the same name or one of its merged
    variants (brackets, case, spaces and punctuation ignored); else the only
    company whose name contains it or is contained in it. None if unclear."""
    key = _name_key(name)
    if not key:
        return None
    for c in companies:
        if key in {_name_key(v) for v in [c["name"]] + list(c.get("variants") or [])}:
            return c["name"]
    close = [c["name"] for c in companies
             if any(len(k) >= 4 and (k in key or key in k)
                    for k in {_name_key(v) for v in [c["name"]] + list(c.get("variants") or [])})]
    return close[0] if len(close) == 1 else None


def check_reply(out, companies, snippets):
    """Keep only what the snippets back up:
    - a snippet id that doesn't exist (or is about another company) is dropped;
    - a reason or caution with no valid snippet left, or whose quote isn't in
      one of its cited snippets (whitespace ignored), is dropped;
    - each reason and caution is counted by the distinct answers behind it;
    - a reason that is also given as a caution is dropped from the reasons;
    - a "they_have_you_dont" item keeps only the competitor reasons that were
      kept (never a caution), and is dropped when none is left;
    - the tone is dropped unless its quote is in its snippet, about us.
    Returns (companies, they_have_you_dont, our_tone, dropped), where dropped has
    the counts plus "items": every dropped thing with what it was and why."""
    by_id = {s["id"]: s for s in snippets}
    dropped = {"snippet_ids": 0, "reasons": 0, "they_have_you_dont": 0, "tone": 0}
    items = []

    def drop(kind, why, **info):
        items.append({"kind": kind, **info, "why": why})

    # The reply's companies, matched to ours by name (see _company_for). A company
    # that matches none of ours is dropped with its reasons and cautions, and listed.
    replied, unmatched = {}, []
    for rc in out.get("companies") or []:
        if not isinstance(rc, dict):
            continue
        name = _company_for(rc.get("name"), companies)
        lists = {k: rc.get(k) if isinstance(rc.get(k), list) else [] for k in ("reasons", "cautions")}
        if name is None:
            unmatched.append(_words(rc.get("name")))
            dropped["reasons"] += len(lists["reasons"])
            dropped["cautions"] = dropped.get("cautions", 0) + len(lists["cautions"])
            drop("company", "the name is none of the companies compared",
                 company=_words(rc.get("name")), reasons=len(lists["reasons"]),
                 cautions=len(lists["cautions"]))
            continue
        for k, v in lists.items():
            replied.setdefault(name, {"reasons": [], "cautions": []})[k].extend(v)
    dropped.setdefault("cautions", 0)

    def proven(c, raw, key):
        """The reasons (key "reason") or cautions (key "caution") the snippets back
        up, most answers first, at most 4; the rest are dropped with why."""
        kind, count = key, key + "s"
        kept_items = []
        for it in raw:
            if not isinstance(it, dict) or not _words(it.get(key)):
                dropped[count] += 1
                drop(kind, f"no {kind} text", company=c["name"])
                continue
            text = _words(it[key])
            cited = _ids(it.get("snippets", it.get("snippet")))
            ok = [i for i in cited if i in by_id and by_id[i]["company"] == c["name"]]
            for i in cited:
                if i not in ok:
                    dropped["snippet_ids"] += 1
                    drop("snippet id", "no such snippet" if i not in by_id
                         else f"the snippet is about {by_id[i]['company']}",
                         company=c["name"], **{kind: text}, snippet=i)
            quote = _words(it.get("quote"))
            in_snippet = next((i for i in ok if quote and _squash(quote) in _squash(by_id[i]["text"])), None)
            if not ok or not in_snippet:
                dropped[count] += 1   # nothing to point to, or the quote isn't really there
                drop(kind, "no valid snippet cited" if not ok else
                     "no quote given" if not quote else "the quote isn't in the snippets it cites",
                     company=c["name"], **{kind: text}, quote=quote, snippets=cited)
                continue
            kept_items.append({key: text, "answers": len({by_id[i]["answer"] for i in ok}),
                               "snippets": ok, "quote": quote, "quote_snippet": in_snippet})
        kept_items.sort(key=lambda r: -r["answers"])   # stable: the model's order for ties
        for r in kept_items[4:]:
            dropped[count] += 1
            drop(kind, f"more than 4 {count}: the least backed are left out",
                 company=c["name"], **{kind: r[key]})
        return kept_items[:4]

    result = []
    for c in companies:
        mine = [s for s in snippets if s["company"] == c["name"]]
        got = replied.get(c["name"]) or {"reasons": [], "cautions": []}
        cautions = proven(c, got["cautions"], "caution")
        reasons = proven(c, got["reasons"], "reason")
        # A reason that is also given as a caution (same words or same quote) isn't a reason.
        warn = {_squash(x["caution"]).lower() for x in cautions} | {_squash(x["quote"]).lower() for x in cautions}
        for r in [r for r in reasons if {_squash(r["reason"]).lower(), _squash(r["quote"]).lower()} & warn]:
            reasons.remove(r)
            dropped["reasons"] += 1
            drop("reason", "it is also given as a caution", company=c["name"], reason=r["reason"])
        result.append({"name": c["name"], "is_us": c["is_us"], "snippets": len(mine),
                       "answers_with_snippets": len({s["answer"] for s in mine}),
                       "reasons": reasons, "cautions": cautions})

    # "They have, you don't" comes from the competitors' kept reasons only, never a caution.
    kept = {(r_c["name"], r["reason"].lower()): r["reason"] for r_c in result if not r_c["is_us"]
            for r in r_c["reasons"]}   # (company, reason) -> the reason as kept
    cautions_kept = {(r_c["name"], x["caution"].lower()) for r_c in result for x in r_c["cautions"]}
    gaps = []
    for it in out.get("they_have_you_dont") or []:
        if not isinstance(it, dict) or not _words(it.get("reason")):
            dropped["they_have_you_dont"] += 1
            drop("they have, you don't", "no reason text")
            continue
        sources, lost, from_caution = {}, [], False
        for f in it.get("from") or []:
            if isinstance(f, dict):
                key = (_company_for(f.get("company"), companies[1:]), _words(f.get("reason")).lower())
                if key in kept:
                    sources[key] = {"company": key[0], "reason": kept[key]}
                else:
                    lost.append(f"{_words(f.get('company'))}: {_words(f.get('reason'))}")
                    from_caution |= key in cautions_kept
        sources = list(sources.values())
        if not sources:
            dropped["they_have_you_dont"] += 1
            drop("they have, you don't",
                 "it comes from a caution, not a reason" if from_caution
                 else "none of the competitor reasons it comes from was kept",
                 reason=_words(it["reason"]), comes_from=lost)
            continue
        gaps.append({"reason": _words(it["reason"]), "from": sources})

    tone = None
    t = out.get("our_tone")
    if isinstance(t, dict):
        sid = (_ids(t.get("snippet")) or [None])[0]
        quote = _words(t.get("quote"))
        s = by_id.get(sid)
        if (t.get("tone") in ("positive", "neutral", "negative") and s and s["company"] == companies[0]["name"]
                and quote and _squash(quote) in _squash(s["text"])):
            tone = {"tone": t["tone"], "quote": quote, "snippet": sid}
        else:
            dropped["tone"] += 1
            drop("tone", "not positive, neutral or negative" if t.get("tone") not in ("positive", "neutral", "negative")
                 else "no such snippet" if not s
                 else f"the snippet is about {s['company']}" if s["company"] != companies[0]["name"]
                 else "the quote isn't in the snippet", tone=t.get("tone"), quote=quote, snippet=sid)
    if unmatched:
        dropped["companies_not_matched"] = unmatched   # names in the reply that are none of ours
    dropped["items"] = items
    return result, gaps, tone, dropped


def analyze_why(data):
    """The "why" block for the check's JSON. Skipped (with "reason") when there is
    no competitor analysis or no answer to read. Raises if the model call fails;
    the caller saves {"error": ...}."""
    base = {"model": config.WHY_MODEL, "created": datetime.now().isoformat(timespec="seconds")}
    companies, why_not = pick_companies(data)
    if why_not:
        return {**base, "status": "skipped", "reason": why_not}
    snippets = collect_snippets(data, companies)
    if not snippets:
        return {**base, "status": "skipped",
                "reason": "no answer that came back says anything about these companies"}

    us = companies[0]["name"]
    blocks = []
    for c in companies:
        mine = [s for s in snippets if s["company"] == c["name"]]
        label = f"{c['name']} (us)" if c["is_us"] else c["name"]
        blocks.append(f"## {label}\n" + ("\n".join(f"[{s['id']}] {s['text']}" for s in mine)
                                         or "(no snippets)"))
    prompt_input = (f"We are {us}. Competitors: {', '.join(c['name'] for c in companies[1:])}.\n\n"
                    + "\n\n".join(blocks) + "\n\nReply with the json object described above.")
    r = with_rate_limit_retry(lambda: with_time_limit(
        lambda: openai_provider.openai_client.responses.create(
            model=config.WHY_MODEL,
            instructions=WHY_PROMPT.replace("{us}", us),
            input=prompt_input,
            text={"format": {"type": "json_object"}},
        ), config.WHY_TIME_LIMIT, "why AI picks them"), "Why")
    out = _json_from_text(r.output_text or "")
    if not isinstance(out, dict):
        raise ValueError("the reply wasn't a JSON object")
    result, gaps, tone, dropped = check_reply(out, companies, snippets)
    usage = getattr(r, "usage", None)
    return {**base, "status": "ok",
            "companies": result,            # us first, then the competitors, most named first
            "they_have_you_dont": gaps,
            # What AI warns people about us (also in companies[0]["cautions"]).
            "our_cautions": result[0]["cautions"],
            "our_tone": tone,
            "snippets": snippets,
            "dropped": dropped,             # what the evidence check removed
            "reply": out,                   # the model's reply as received, to check the above
            "model_input": {"chars": len(prompt_input),
                            "input_tokens": getattr(usage, "input_tokens", None),
                            "output_tokens": getattr(usage, "output_tokens", None)}}


def run_why(data):
    """analyze_why, with a failure saved as {"error": reason} (as for the story)."""
    try:
        return analyze_why(data)
    except Exception as e:
        return {"error": scrub_secrets(f"{type(e).__name__}: {e}")}


def rewhy_file(path):
    """Run only "Why AI picks them" for a saved check and save it back."""
    data = load_results(path)
    if data.get("why"):
        data["why_previous"] = data["why"]  # keep the one being replaced
    data["why"] = run_why(data)
    save_results(data, path)
    return data["why"]

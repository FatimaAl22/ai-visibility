"""Who AI recommends: the other companies named, grouped by name, and the top
competitor (from the saved answers; no platform calls)."""
import json
from collections import Counter
from datetime import datetime

from aivis import config
from aivis.config import EXCLUDED_COMPETITORS, OPENAI_MODEL
from aivis.matching import _match_names_of, other_brands_of
from aivis.providers import openai as openai_provider
from aivis.providers import with_rate_limit_retry
from aivis.storage import load_results, save_results
from aivis.util import scrub_secrets, with_time_limit

GROUPING_PROMPT = """Below is a JSON list of company or organization names taken from AI answers.
Group the strings that refer to the SAME organization: abbreviations, full names,
spelling or capitalization variants, and names with a suffix such as "Inc." or
a city (e.g. "MIT" and "Massachusetts Institute of Technology"; "Acme" and "Acme.com").
Rules:
- Never put two different organizations in one group, even if they are related,
  partners, or have similar names. When unsure, keep them apart.
- A string that names two different organizations stays in a group of its own.
- Every input string must appear in exactly one group, spelled exactly as given.
- The group name is the organization's clearest common name.
Reply with JSON only: {"groups": {"Group name": ["variant", "..."], "...": ["..."]}}"""


def _group_by_lowercase(strings):
    groups = {}
    for s in strings:
        groups.setdefault(" ".join(s.lower().split()), []).append(s)
    # Name each group after its first-seen spelling.
    return {v[0]: v for v in groups.values()}

def group_company_names(strings, counts=None):
    """One call to the cheaper model: {group name: [variants]}, covering every
    string exactly once. Falls back to grouping by lowercase text.
    Returns (groups, info) where info says how it was grouped."""
    strings = list(dict.fromkeys(strings))
    if len(strings) < 2:
        return {s: [s] for s in strings}, {"method": "none needed"}
    try:
        r = with_rate_limit_retry(lambda: with_time_limit(
            lambda: openai_provider.openai_client.chat.completions.create(
                model=OPENAI_MODEL,
                response_format={"type": "json_object"},
                messages=[{"role": "system", "content": GROUPING_PROMPT},
                          {"role": "user", "content": json.dumps(strings, ensure_ascii=False)}],
            ), config.GROUPING_TIME_LIMIT, "name grouping"), "Name grouping")
        raw = json.loads(r.choices[0].message.content)["groups"]
        if not isinstance(raw, dict):
            raise ValueError("groups is not an object")
        known, seen, groups = set(strings), set(), {}
        for name, variants in raw.items():
            if not isinstance(name, str) or not isinstance(variants, list):
                continue
            # Keep only real input strings, each once (the model may invent or repeat).
            vs = [v for v in variants if isinstance(v, str) and v in known and v not in seen]
            if vs:
                seen.update(vs)
                name = " ".join(name.split()) or vs[0]
                groups.setdefault(name, []).extend(vs)
        for s in strings:  # anything the model left out stays on its own
            if s not in seen:
                groups.setdefault(s, []).append(s)
        return groups, {"method": "model", "model": OPENAI_MODEL}
    except Exception as e:
        return _group_by_lowercase(strings), {
            "method": "lowercase", "error": scrub_secrets(f"{type(e).__name__}: {e}")}

def reuse_grouping(saved, strings):
    """The grouping saved in an earlier analysis, applied to these strings, with
    no model call. Strings it doesn't cover are grouped by one small call
    (joining an existing group when the model gives it the same name), or kept
    as their own groups if that call fails. Returns (groups, info)."""
    old = {}
    for name, variants in saved["groups"].items():
        for v in variants:
            old.setdefault(v, name)
    present = set(strings)
    groups = {}
    for s in strings:
        if s in old:
            groups.setdefault(old[s], []).append(s)
    new = [s for s in strings if s not in old]
    info = {"method": "reused",
            "original_method": saved.get("original_method") or saved.get("method"),
            "model": saved.get("model"),
            "created_at": saved.get("created_at"),  # when the reused grouping was made
            "added": new}
    if new:
        new_groups, new_info = group_company_names(new)
        info["added_by"] = new_info["method"]
        by_lower = {n.lower(): n for n in groups}
        for name, vs in new_groups.items():
            groups.setdefault(by_lower.get(name.lower(), name), []).extend(vs)
    # Keep the saved names only for strings still present.
    groups = {n: [v for v in vs if v in present] for n, vs in groups.items()}
    return {n: vs for n, vs in groups.items() if vs}, info

def analyze_competitors(data, exclude=None, regroup=False):
    """Who else the AI platforms recommend, from the saved records only.
    exclude: company names to leave out (default EXCLUDED_COMPETITORS).
    regroup: ask the model for a fresh name grouping even if the data already
    has one (otherwise a saved grouping is reused without any model call).
    Returns the "analysis" block for the check's JSON."""
    if exclude is None:
        exclude = EXCLUDED_COMPETITORS
    match_names = _match_names_of(data)
    ok = [r for r in data.get("records", []) if r.get("error") is None]
    platforms = list(dict.fromkeys(
        list((data.get("models") or {}).keys()) + [r["platform"] for r in data.get("records", [])]))
    questions = list(dict.fromkeys(
        (data.get("questions") or []) + [r["question"] for r in data.get("records", [])]))
    total = len(ok)

    # 1. Other-company strings per answer, and how often each string appears.
    others_by_record = [other_brands_of(r, match_names) for r in ok]
    string_counts = Counter(s for others in others_by_record for s in dict.fromkeys(others))
    strings = sorted(string_counts, key=lambda s: -string_counts[s])
    saved = ((data.get("analysis") or {}).get("grouping") or {})
    if saved.get("groups") and not regroup:
        groups, grouping_info = reuse_grouping(saved, strings)
    else:
        groups, grouping_info = group_company_names(strings)
        grouping_info["created_at"] = datetime.now().isoformat(timespec="seconds")
    canonical = {v: name for name, vs in groups.items() for v in vs}

    def blank():
        return {"named": 0, "answers": total, "best_position": None,
                "per_platform": {p: {"named": 0, "answers": sum(1 for r in ok if r["platform"] == p)}
                                 for p in platforms},
                "per_question": {q: {"named": 0, "answers": sum(1 for r in ok if r["question"] == q)}
                                 for q in questions},
                "_cells": Counter()}  # (question, platform) -> answers named in

    def count(stats, r, pos):
        stats["named"] += 1
        stats["per_platform"][r["platform"]]["named"] += 1
        stats["per_question"][r["question"]]["named"] += 1
        stats["_cells"][(r["question"], r["platform"])] += 1
        if pos and (stats["best_position"] is None or pos < stats["best_position"]):
            stats["best_position"] = pos

    # 2. Count each company once per answer, with its best position in that answer.
    companies = {}
    for r, others in zip(ok, others_by_record):
        others = set(others)
        best = {}
        for i, b in enumerate(r.get("brands") or [], start=1):
            if b in others:
                c = canonical.get(b, b)
                best.setdefault(c, i)
        for b in others:  # in case a string isn't in the brands list
            best.setdefault(canonical.get(b, b), None)
        for c, pos in best.items():
            count(companies.setdefault(c, blank()), r, pos)

    us = blank()
    for r in ok:
        if r.get("position"):
            count(us, r, r["position"])

    def finish(name, st, is_us=False):
        best_q = max(questions, key=lambda q: st["per_question"][q]["named"], default=None)
        out = {"name": name, "is_us": is_us,
               "variants": [] if is_us else groups.get(name, [name]),
               "named": st["named"], "answers": total, "best_position": st["best_position"],
               "per_platform": st["per_platform"],
               "per_question": [{"question": q, **st["per_question"][q]} for q in questions],
               "strongest_question": ({"question": best_q, **st["per_question"][best_q]}
                                      if best_q and st["per_question"][best_q]["named"] else None)}
        return out

    # Companies left out on request: matched against each group's name and
    # every variant merged into it, ignoring case and spacing.
    wanted = {" ".join(str(n).lower().split()) for n in (exclude or []) if str(n).strip()}
    excluded = sorted(c for c in companies
                      if {" ".join(v.lower().split()) for v in [c] + groups.get(c, [])} & wanted)
    for c in excluded:
        del companies[c]
    matched_wanted = {" ".join(v.lower().split()) for c in excluded for v in [c] + groups.get(c, [])}
    not_found = sorted(n for n in (exclude or []) if " ".join(str(n).lower().split()) not in matched_wanted)

    ranked = sorted(companies.items(),
                    key=lambda kv: (-kv[1]["named"], kv[1]["best_position"] or 999, kv[0].lower()))
    company_list = [finish(n, st) for n, st in ranked]
    us_out = finish(data.get("brand", "Us"), us, is_us=True)

    # 3. Top competitor: named in the most answers.
    top = None
    if ranked:
        top_name, top_st = ranked[0]
        grid, gaps = [], []
        for q in questions:
            cells = {p: {"us": us["_cells"][(q, p)], "them": top_st["_cells"][(q, p)],
                         "answers": sum(1 for r in ok if r["question"] == q and r["platform"] == p)}
                     for p in platforms}
            us_q, them_q = us["per_question"][q]["named"], top_st["per_question"][q]["named"]
            grid.append({"question": q, "us": us_q, "them": them_q, "platforms": cells})
            gaps.append((them_q - us_q, q, us_q, them_q))
        margin, q, us_q, them_q = max(gaps, key=lambda g: g[0]) if gaps else (0, None, 0, 0)
        top = {
            "name": top_name,
            "variants": groups.get(top_name, [top_name]),
            "named": top_st["named"], "us_named": us["named"], "answers": total,
            "per_platform": {p: {"us": us["per_platform"][p]["named"],
                                 "them": top_st["per_platform"][p]["named"],
                                 "answers": us["per_platform"][p]["answers"]} for p in platforms},
            "grid": grid,
            "biggest_gap": ({"question": q, "us": us_q, "them": them_q, "margin": margin}
                            if margin > 0 else None),
        }

    return {
        "answers": total,
        "platforms": platforms,
        "questions": questions,
        "match_names": match_names,
        "us": us_out,
        "companies": company_list,          # every other company, most named first
        "top_competitor": top,
        "we_beat_everyone": bool(us["named"] and all(us["named"] > c["named"] for c in company_list)),
        "runs_per_question": (data.get("summary") or {}).get("runs_per_question")
                             or max((r.get("run", 1) for r in data.get("records", [])), default=1),
        "excluded": excluded,               # companies left out of the comparison
        "exclude_not_found": not_found,     # requested names that matched no company
        "grouping": {**grouping_info,
                     "groups": groups,      # group name -> the strings merged into it
                     "merged": {n: vs for n, vs in groups.items() if len(vs) > 1}},
        "created": datetime.now().isoformat(timespec="seconds"),
    }

def combine_exclusions(*sources):
    """sources: (label, names) pairs, e.g. ("saved in the check", [...]).
    Returns (names, where): the names without duplicates (case and spacing ignored,
    first spelling kept) and, per name, the labels it came from."""
    names, where, key_of = [], {}, {}
    for label, items in sources:
        for n in items or []:
            n = " ".join(str(n).split())
            if not n:
                continue
            k = n.lower()
            if k not in key_of:
                key_of[k] = n
                names.append(n)
                where[n] = []
            if label not in where[key_of[k]]:
                where[key_of[k]].append(label)
    return names, where

def reanalyze_file(path, exclude=None, regroup=False):
    """Rebuild the analysis of a saved check without asking any platform,
    and save it back into the same file. Reuses the saved name grouping
    unless regroup is True.
    Companies left out: the names saved in the check ("exclude", e.g. from the web
    app's box), plus EXCLUDED_COMPETITORS, plus `exclude` (e.g. --exclude). The saved
    "exclude" list itself is not changed. Returns the analysis, whose
    "exclude_sources" says where each name came from."""
    data = load_results(path)
    saved = data.get("exclude") if isinstance(data.get("exclude"), list) else []
    names, where = combine_exclusions(("saved in the check", saved),
                                      ("EXCLUDED_COMPETITORS", EXCLUDED_COMPETITORS),
                                      ("--exclude", exclude))
    data["analysis"] = analyze_competitors(data, names, regroup)
    data["analysis"]["exclude_sources"] = where
    save_results(data, path)
    return data["analysis"]

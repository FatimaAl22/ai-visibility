"""The command line (python check.py [options]): options, questions to the user,
and printing the results."""
import logging
import os
import sys
import time

from aivis.analysis.competitors import reanalyze_file
from aivis.analysis.fixes import refixes_file
from aivis.analysis.sources import resources_file
from aivis.analysis.story import STORY_MODEL, restory_file
from aivis.analysis.why import rewhy_file
from aivis.config import (ANTHROPIC_MODEL, DEADLINE, EXCLUDED_COMPETITORS, GEMINI_MODEL, HERE,
                          OPENAI_ANSWER_MODEL, RUNS_PER_QUESTION, WHY_MODEL, WORKERS,
                          default_platforms)
from aivis.again import comparison_for
from aivis.pipeline import ALL_PLATFORMS, again_setup, run_check
from aivis.profile import detect_company, prepare_check
from aivis.site.crawl_check import recrawl_file
from aivis.storage import load_results, save_results, unfinished_text
from aivis.util import (STAGE_ANALYZING, STAGE_ANSWER, STAGE_ASKING, STAGE_CRAWL,
                        STAGE_DETECTING, STAGE_QUESTIONS, STAGE_READING, STAGE_SAVING,
                        STAGE_STORY, domain_stem, log, normalize_website)

def parse_args():
    import argparse
    ap = argparse.ArgumentParser(description="Check whether AI assistants name a brand.")
    ap.add_argument("--profile-only", action="store_true",
                    help="build and print the profile and questions, then stop "
                         "before asking any AI platform")
    ap.add_argument("--openai-model", metavar="NAME",
                    help=f"model for the OpenAI answers this run (default {OPENAI_ANSWER_MODEL})")
    ap.add_argument("--runs", type=int, metavar="N",
                    help=f"runs per question this run (default {RUNS_PER_QUESTION})")
    ap.add_argument("--workers", type=int, metavar="N",
                    help=f"answer calls running at once (default {WORKERS})")
    ap.add_argument("--reanalyze", metavar="FILE",
                    help="rebuild the competitor analysis of a saved check, e.g. "
                         "results/<id>.json, without asking any platform, and save it into that file")
    ap.add_argument("--regroup", action="store_true",
                    help="with --reanalyze: ask the model for a fresh competitor name grouping "
                         "instead of reusing the one saved in the check")
    ap.add_argument("--exclude", metavar="NAME", action="append", default=[],
                    help="leave a company out of the competitor analysis; repeat for several "
                         "(adds to EXCLUDED_COMPETITORS; works with --reanalyze too)")
    ap.add_argument("--restory", metavar="FILE",
                    help="run only the \"Your story\" comparison for a saved check, "
                         f"e.g. results/<id>.json, and save it into that file (one {STORY_MODEL} call)")
    ap.add_argument("--rewhy", metavar="FILE",
                    help="run only \"Why AI picks them\" for a saved check, e.g. results/<id>.json, "
                         f"and save it into that file (one {WHY_MODEL} call)")
    ap.add_argument("--recrawl", metavar="FILE",
                    help="run only the \"Can AI read your site?\" check for a saved check, "
                         "e.g. results/<id>.json, and save it into that file (no AI calls)")
    ap.add_argument("--resources", metavar="FILE",
                    help="rebuild \"Sites AI relied on\" for a saved check, e.g. results/<id>.json, "
                         "from its saved sources, and save it into that file (no AI calls)")
    ap.add_argument("--refixes", metavar="FILE",
                    help="rebuild \"Your fixes\" for a saved check, e.g. results/<id>.json, "
                         "from its saved data, and save them into that file (no AI calls)")
    ap.add_argument("--again", metavar="FILE",
                    help="check the website of a saved check, e.g. results/<id>.json, again with the "
                         "same name, location, questions and platforms (nothing is detected or "
                         "written again), so the two can be compared; saved as a new check")
    ap.add_argument("--deadline", type=int, metavar="N",
                    help=f"seconds to wait for one answer before recording it as "
                         f"\"Didn't answer\" (default {DEADLINE})")
    ap.add_argument("--platforms", metavar="LIST",
                    help="comma-separated platforms to run, e.g. openai or openai,anthropic "
                         "(default: OpenAI plus whatever USE_GEMINI / USE_ANTHROPIC turn on)")
    args = ap.parse_args()
    if args.again and (args.runs or args.platforms or args.openai_model or args.profile_only
                       or args.exclude):
        ap.error("--again repeats the saved setup: it can't be used with --runs, --platforms, "
                 "--openai-model, --exclude or --profile-only")
    if args.runs is not None and args.runs < 1:
        ap.error("--runs must be 1 or more")
    if args.workers is not None and args.workers < 1:
        ap.error("--workers must be 1 or more")
    if args.deadline is not None and args.deadline < 1:
        ap.error("--deadline must be 1 or more")
    if args.platforms:
        names = [p.strip().lower() for p in args.platforms.split(",") if p.strip()]
        unknown = [p for p in names if p not in ALL_PLATFORMS]
        if unknown or not names:
            ap.error(f"unknown platform(s) {unknown}; choose from {', '.join(ALL_PLATFORMS)}")
        args.platforms = list(dict.fromkeys(names))  # keep order, drop repeats
    return args

def print_analysis(a, top_n=10):
    """The competitor analysis as plain text."""
    if a.get("error"):
        print(f"Competitor analysis failed: {a['error']}")
        return
    g = a["grouping"]
    print(f"\n=== WHO AI RECOMMENDS (top {top_n}, out of {a['answers']} answers) ===")
    if g["method"] == "reused":
        print(f"Names grouped by: the saved grouping from {g.get('created_at') or 'an earlier analysis'}"
              f" (no model call)" + (f"; {len(g['added'])} new name(s) added by {g.get('added_by')}"
                                     if g.get("added") else ""))
    else:
        print(f"Names grouped by: {g['method']}" + (f" ({g['model']})" if g.get("model") else "")
              + (f" - fell back because: {g['error']}" if g.get("error") else ""))
    ranking = sorted(a["companies"] + [a["us"]],
                     key=lambda c: (-c["named"], c["best_position"] or 999, not c["is_us"]))
    shown = ranking[:top_n]
    if a["us"] not in shown:
        shown.append(a["us"])
    for c in shown:
        rank = ranking.index(c) + 1
        print(f"{rank:>3}. {c['name']}{'  <- you' if c['is_us'] else ''}: named in {c['named']} of "
              f"{c['answers']} answers" + (f", best #{c['best_position']}" if c["best_position"] else ""))
        if len(c["variants"]) > 1:
            print(f"       merged: {' | '.join(c['variants'])}")
    if a.get("excluded"):
        print(f"Excluded from the comparison: {', '.join(a['excluded'])}")
    if a.get("exclude_not_found"):
        print(f"(No company matched: {', '.join(a['exclude_not_found'])})")
    t = a["top_competitor"]
    print("\n=== VS TOP COMPETITOR ===")
    if not t:
        print("No other company was named.")
        return
    print(f"Top competitor: {t['name']} - named in {t['named']} of {t['answers']} answers "
          f"(you: {t['us_named']})")
    print("Per platform: " + ", ".join(f"{p} you {v['us']} / them {v['them']}"
                                       for p, v in t["per_platform"].items()))
    if a["we_beat_everyone"]:
        print("You were named in more answers than any other company.")
    if t["biggest_gap"]:
        b = t["biggest_gap"]
        print(f"They beat you most on: {b['question']} (them {b['them']}, you {b['us']})")
    else:
        print(f"{t['name']} doesn't beat you on any question.")

def print_fixes(fixes):
    print("\n=== YOUR FIXES ===")
    if not fixes:
        print("(No fixes: this check doesn't have the data they need.)")
        return
    for i, f in enumerate(fixes, 1):
        print(f"{i}. [{f['type']}] {f['title']}")
        print(f"   {f['sentence']}")
        p = f["proof"]
        if f["type"] == "wrong":
            for a in p.get("ai") or []:
                print(f"   AI ({a['platform']}, \"{a['question']}\"): \"{(a.get('quote') or '')[:160]}\"")
            print(f"   Your site: \"{p.get('site_quote')}\" on {p.get('page')}"
                  + ("" if p.get("site_quote_verified", True) else " (exact words not found on the page)"))
        elif f["type"] in ("question", "site"):
            named = p.get("named_instead") or p.get("companies_named") or []
            print(("   Named instead: " if f["type"] == "question" else "   Those answers named: ") +(", ".join(f"{c['name']} ({c['answers']})" for c in named) or "(none)"))
        elif f["type"] == "gap":
            print("   " + ", ".join([f"{k}: them {v['them']} / you {v['us']} of {v['answers']}"
                                     for k, v in p["per_platform"].items()]
                                    + [f"{k}: no answers" for k in p.get("no_answers") or []]))
        elif f["type"] == "missing":
            print(f"   On your site: {p.get('page')}")
        print(f"   How: {f['how']}")

def print_sources(s, top_n=10):
    print("\n=== SITES AI RELIED ON ===")
    if s.get("error"):
        print(f"(Couldn't build it: {s['error']})")
        return
    if not s.get("available"):
        print(s.get("message") or "Run a new check to see the sites AI relied on.")
        return
    n = s["answers"]
    print(f"{s['answers_with_sources']} of {n} answers cited at least one source.")
    for i, d in enumerate(s["top_domains"][:top_n], 1):
        plats = ", ".join(f"{p} {c}" for p, c in d["platforms"].items())
        print(f"{i:>3}. {d['domain']}{'  <- you' if d['is_us'] else ''}: "
              f"cited in {d['answers']} of {n} answers ({plats})")
    c = s["competitor_not_us"]
    print(f"\nCited when a competitor was named but you weren't ({c['answers']} answers):")
    for d in c["top_domains"][:5]:
        print(f"     {d['domain']}: {d['answers']} answers")
    if not c["top_domains"]:
        print("     (none)")
    u = s["us"]
    print(f"\n=== DID AI LINK TO YOUR WEBSITE ({s['our_domain']})? ===")
    if u["answers"]:
        print(f"{u['answers']} of {n} answers linked to you "
              f"({', '.join(f'{p} {c}' for p, c in u['platforms'].items())})")
        for p in u["pages"]:
            print(f"     {p['url'] or '(a page; the platform gave only a redirect)'}: "
                  f"{p['answers']} answers")
    else:
        print("No answer linked to your website.")
    print("\nAnswers with no sources:")
    for p, v in s["no_sources"].items():
        print(f"     {p}: {v['no_sources']} of {v['answers']}" if v["answers"] else f"     {p}: no answers")
    if s.get("answers_with_redirect_sources"):
        print(f"({s['answers_with_redirect_sources']} answers gave only redirect addresses; "
              "their domains come from the titles.)")
    print(s["note"])

def print_crawl(c):
    if c.get("error"):
        print(f"Site check failed: {c['error']}")
        return
    marks = {"ok": "OK     ", "warning": "WARNING", "problem": "PROBLEM"}
    print(f"\n=== CAN AI READ YOUR SITE? ({c['url']}, {c['requests']} requests) ===")
    print(f"Verdict: {c['verdict']}")
    for x in c["checks"]:
        print(f"  [{marks[x['status']]}] {x['title']}: {x['meaning']}")
        print(f"            evidence: {x['evidence']}")

def print_story(st):
    if st.get("error"):
        print(f"Story comparison failed: {st['error']}")
        return
    print(f"\n=== YOUR STORY ({st['answers_named']} answers named you, "
          f"{len(st['snippets'])} snippets, {st['model']}) ===")
    if st["status"] == "not_enough":
        print("AI named you in too few answers to compare your story.")
        return
    print(f"Your website says: {st['website_says']}")
    print(f"AI says:           {st['ai_says']}")
    print(f"Rating:            {st['rating']} of the story told")
    print(f"Compared on:       {st.get('created')} with {st.get('model')}")
    mi = st.get("model_input") or {}
    if mi:
        print(f"Sent to the model: {mi.get('website_chars', 0):,} characters of website text, "
              f"{mi.get('total_chars', 0):,} in total; {mi.get('input_tokens')} input + "
              f"{mi.get('output_tokens')} output tokens, about ${mi.get('estimated_cost_usd')}")
    pages = st.get("pages") or []
    print(f"We read {len(pages)} page{'' if len(pages) == 1 else 's'}:")
    for u in pages:
        print(f"  {u}")
    print("Claims may be on pages we did not read.")
    for key, title in (("gets_right", "GETS RIGHT"), ("leaves_out", "LEAVES OUT"),
                       ("differs_from_site", "DIFFERS FROM YOUR SITE"),
                       ("not_found_on_pages", "AI SAYS, NOT FOUND ON THE PAGES WE READ")):
        items = st.get(key) or []
        print(f"\n{title} ({len(items)})")
        for it in items:
            print(f"  - {it['text']}")
            if key == "differs_from_site":
                platforms = ", ".join(dict.fromkeys(ev["platform"] for ev in it.get("evidence", [])))
                print(f"      {it.get('topic') or 'detail'}: AI ({platforms}) says \"{it.get('ai_says')}\"")
                print(f"      your site says \"{it.get('site_quote')}\" on {it.get('page')}"
                      + ("" if it.get("site_quote_verified") else "  [exact words NOT found on the page]"))
                print("      The site may describe a different offer, so check whether these are the same thing.")
                continue
            if key == "leaves_out":
                print(f"      page: {it['page']}")
            kc = it.get("keyword_check")
            if kc is not None:
                print(f"      key words searched: {', '.join(kc['keywords']) or '(none given)'}")
                if kc["mentions"]:
                    for m in kc["mentions"]:
                        pair = (f" (\"{m['keywords'][0]}\" and \"{m['keywords'][1]}\" close together)"
                                if len(m.get("keywords") or []) > 1 else "")
                        print(f"      Mentioned on {m['page']}{pair}: {m['context']} please check")
                else:
                    print("      Not found on the pages we read")
            for ev in it.get("evidence", []):
                print(f"      [S{ev['n']}] {ev['platform']} | {ev['question'][:60]}")
                print(f"           \"{ev['quote'][:200]}\"")
    if st.get("dropped_items"):
        print(f"\n({st['dropped_items']} item(s) dropped for having no valid snippet or page number)")

def print_why(w):
    if w.get("error"):
        print(f"This part didn't run: {w['error']}")
        return
    if w.get("status") == "skipped":
        print(f"Why AI picks them: skipped ({w['reason']})")
        return
    print(f"\n=== WHY AI PICKS THEM ({len(w['snippets'])} snippets, {w['model']}) ===")
    for c in w["companies"]:
        n, a = c["snippets"], c["answers_with_snippets"]
        print(f"\n{c['name']}{' (you)' if c['is_us'] else ''}: {n} snippet{'' if n == 1 else 's'} "
              f"from {a} answer{'' if a == 1 else 's'}")
        for key, title in (("reason", "Reasons"), ("caution", "Cautions")):
            found = c.get(key + "s") or []
            print(f"  {title}:" + ("" if found else " (none backed by the answers)"))
            for r in found:
                print(f"  - {r[key]}  ({r['answers']} answer{'' if r['answers'] == 1 else 's'}; "
                      f"{', '.join(r['snippets'])})")
                print(f"      \"{r['quote']}\" [{r['quote_snippet']}]")
    print("\nAI WARNS PEOPLE ABOUT YOU")
    for x in w.get("our_cautions") or []:
        print(f"  - {x['caution']}: \"{x['quote']}\" [{x['quote_snippet']}]")
    if not w.get("our_cautions"):
        print("  (nothing)")
    print("\nTHEY HAVE, YOU DON'T")
    for g in w["they_have_you_dont"] or []:
        print(f"  - {g['reason']}  (from: "
              + "; ".join(f"{f['company']}: {f['reason']}" for f in g["from"]) + ")")
    if not w["they_have_you_dont"]:
        print("  (none)")
    t = w.get("our_tone")
    print(f"\nYOUR TONE: {t['tone']}  \"{t['quote']}\" [{t['snippet']}]" if t
          else "\nYOUR TONE: (not backed by a quote)")
    items = (w.get("dropped") or {}).get("items") or []
    print(f"\nDROPPED BY THE EVIDENCE CHECK ({len(items)})")
    for it in items:
        what = ", ".join(f"{k}: {v}" for k, v in it.items() if k not in ("kind", "why") and v not in (None, "", []))
        print(f"  - {it['kind']}: {it['why']}" + (f"  ({what})" if what else ""))
    if not items:
        print("  (nothing)")

def print_changes(results):
    """After --again: the score before and now (the report shows the rest)."""
    c = comparison_for(results)
    print(f"\n=== CHANGES SINCE {results.get('previous_check')} ===")
    if not c or c.get("missing"):
        print("The previous check's file wasn't found in the results folder, so there is "
              "nothing to compare with.")
        return
    def pct(t):
        return f"{t['percent']:g}% ({t['named']} of {t['answers']})" if t["answers"] else "no answers"
    sc = c["score"]
    print(f"Score: {pct(sc['before'])} -> {pct(sc['now'])}"
          + ("" if sc["change"] is None else " (no change)" if not sc["change"]
             else f" ({sc['change']:+g} points)"))
    for note in c["notes"]:
        print(f"  {note}")
    print("Build the report (python -m report) to see who AI picks, each question and your "
          "next fix, before and now.")


def main():
    args = parse_args()
    if args.rewhy:
        path = args.rewhy
        if not os.path.isfile(path):
            raise SystemExit(f"No such file: {path}")
        print(f"Finding why AI picks you and your top competitors, for {path}...")
        print_why(rewhy_file(path))
        print(f"\nSaved it into {path}")
        return
    if args.restory:
        path = args.restory
        if not os.path.isfile(path):
            raise SystemExit(f"No such file: {path}")
        print(f"Comparing how the website and the AIs describe the company, for {path}...")
        print_story(restory_file(path))
        print(f"\nSaved the story into {path}")
        return
    if args.refixes:
        path = args.refixes
        if not os.path.isfile(path):
            raise SystemExit(f"No such file: {path}")
        print(f"Rebuilding your fixes for {path} (no AI calls)...")
        print_fixes(refixes_file(path))
        print(f"\nSaved the fixes into {path}")
        return
    if args.resources:
        path = args.resources
        if not os.path.isfile(path):
            raise SystemExit(f"No such file: {path}")
        print(f"Rebuilding the sites AI relied on for {path} (no AI calls)...")
        print_sources(resources_file(path))
        print(f"\nSaved the analysis into {path}")
        return
    if args.recrawl:
        path = args.recrawl
        if not os.path.isfile(path):
            raise SystemExit(f"No such file: {path}")
        print(f"Checking the website of {path} the way AI crawlers see it (no AI calls)...")
        print_crawl(recrawl_file(path))
        print(f"\nSaved the site check into {path}")
        return
    if args.reanalyze:
        path = args.reanalyze
        if not os.path.isfile(path):
            raise SystemExit(f"No such file: {path}")
        print(f"Rebuilding the competitor analysis for {path} (no platform is asked)...")
        analysis = reanalyze_file(path, args.exclude, args.regroup)
        where = analysis.get("exclude_sources") or {}
        print("Companies to leave out:" if where else "Companies to leave out: (none)")
        for n, labels in where.items():
            print(f"  {n}  (from: {', '.join(labels)})")
        print_analysis(analysis)
        print(f"\nSaved the analysis into {path}")
        return
    runs = args.runs or RUNS_PER_QUESTION
    workers = args.workers or WORKERS
    deadline = args.deadline or DEADLINE
    platforms = args.platforms or default_platforms()
    started = time.time()
    # Retry notes and skipped pages from the check, shown as plain lines.
    # Only this tool's own logger, so the SDKs' HTTP request logs stay hidden.
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False

    def ask(prompt):
        # Drop the invisible byte-order mark (U+FEFF) that PowerShell adds to piped text
        try:
            text = input(prompt)
        except EOFError:
            text = ""
        return " ".join(text.lstrip(chr(0xFEFF)).split())

    def show_progress(stage, done, total, platform, question):
        if stage == STAGE_READING:
            print("\nReading the website...")
        elif stage == STAGE_DETECTING:
            print("Detecting the company's name and location (OpenAI web search)...")
        elif stage == STAGE_QUESTIONS:
            print("\nGenerating questions...")
        elif stage == STAGE_ASKING:
            print(f"\nAsking {total} answers...")
        elif stage == STAGE_ANSWER:
            print(f"  [{done}/{total}] {platform}: {question[:70]}", flush=True)
        elif stage == STAGE_CRAWL:
            print("  (Checking your site the way AI crawlers see it: "
                  + ("done)" if done else "started)"))
        elif stage == STAGE_ANALYZING:
            print("\nComparing competitors...")
        elif stage == STAGE_STORY:
            print("Comparing your story...")
        elif stage == STAGE_SAVING:
            print("Saving...")

    if args.again:
        path = args.again
        if not os.path.isfile(path):
            raise SystemExit(f"No such file: {path}")
        try:
            setup = again_setup(load_results(path))
        except (ValueError, KeyError) as e:   # CantCheckAgain, or not a check's JSON
            raise SystemExit(f"Can't check {path} again: {e}")
        prep = setup["prepared"]
        print(f"Checking {setup['website']} again, with the same setup as {setup['previous_check']}:")
        print(f"Name:      {prep['brand']}")
        print(f"Location:  {prep['profile'].get('location') or '(empty)'}")
        print(f"Platforms: {', '.join(ALL_PLATFORMS[k][0] for k in setup['platforms'])}")
        print(f"Questions ({len(prep['questions'])}):")
        for i, q in enumerate(prep["questions"], 1):
            print(f"{i}. {q}")
        run_and_print(setup["website"], prep["brand"], prep["profile"].get("location"), prep,
                      setup["platforms"], setup["runs"], workers, deadline,
                      setup["openai_model"], setup["exclude"], show_progress, started,
                      previous_check=setup["previous_check"])
        return

    # The website is the only required input; keep just the host name.
    website = normalize_website(ask("Brand website (e.g. example.com): "))
    if not website or "." not in website:
        raise SystemExit("No valid website given.")
    stem = domain_stem(website)

    # Read the site and detect the name and location, then let the user confirm them.
    company = detect_company(website, show_progress)
    for w in company["warnings"]:
        print(f"*** {w}")
    detected = company["detected"]
    failed = company.get("detection_failed")
    nothing = "(detection didn't run)" if failed else "(not found)"
    print("\n=== DETECTED ===")
    if failed:
        print(f"Detection didn't run: {failed}")
        print("This is a failure, not \"nothing found\": the AI service couldn't be reached.")
    print(f"Name:             {detected['name'] or nothing}")
    chk = detected.get("location_check") or {}
    print(f"Based in:         {detected['location'] or nothing}")
    if detected.get("location_pick"):
        print(f"                  {detected['location_pick']['reason']}")
    for l in detected.get("locations") or []:
        print(f"  found: {l['location']} ({l['kind']}, "
              f"{'confirmed' if l['check']['confirmed'] else 'not confirmed'}) "
              f"from {l.get('source') or '(no page given)'}")
    if detected["location"]:
        print(f"Location source:  {detected.get('location_source') or '(none given)'}")
        print("Confirmed:        " + (
            f"yes, \"{chk.get('city')}\" is on {chk.get('page')}" if chk.get("how") == "site_text"
            else f"yes, the source is on the company's own site" if chk.get("how") == "own_domain"
            else "NO"))
    print(f"Countries served: {', '.join(detected['countries_served']) or nothing}")
    print("Sources:")
    for s in detected["sources"] or ["(none)"]:
        print(f"  {s}")

    # Enter accepts what was detected; anything typed replaces it.
    default_name = detected["name"] or stem.capitalize()
    brand = ask(f"\nBrand name [{default_name}] (Enter to accept, or type another): ") or default_name
    if detected["location"] and chk.get("confirmed"):
        location = ask(f"Location [{detected['location']}] (Enter to accept, or type another): ") \
                   or detected["location"]
    elif detected["location"]:
        # Never accepted with just Enter: it has to be typed.
        print("\n" + "!" * 70)
        print(f"WARNING: the detected location \"{detected['location']}\" couldn't be confirmed.")
        print("Its city isn't in the website text we read, and the cited page isn't on the")
        print("company's own site. Please type the location yourself.")
        print("!" * 70)
        location = ""
        for _ in range(3):
            location = ask("Location (city, country), or type none to leave it empty: ")
            if location:
                break
            print("Please type the location; Enter alone doesn't accept the detected one.")
        if not location:
            raise SystemExit("No location typed. Run again and type the city and country.")
        if location.lower() == "none":
            location = ""
    elif failed:
        print("We couldn't reach the AI service to detect the company, so its location "
              "is unknown. Type it, or run again.")
        location = ask("Location (city, country), or Enter to leave it empty: ")  # "" = empty
    else:
        print("The location couldn't be found.")
        location = ask("Location (city, country), or Enter to leave it empty: ")  # "" = empty

    prep = prepare_check(website, brand, location, company=company, on_progress=show_progress)
    print(f"Counting the brand as named when an answer lists: "
          f"{' or '.join(prep['profile']['match_names'])}")
    for w in prep["warnings"][len(company["warnings"]):]:
        print(f"\n*** {w}")

    profile = prep["profile"]
    if prep["questions_source"] == "generated":
        print("\n=== PROFILE ===")
        print(f"Name:     {profile['brand']}")
        print(f"Summary:  {profile['summary']}")
        print(f"Location: {profile['location'] or '(empty)'}"
              + (f"  ({profile['location_source']})" if profile["location_source"] else ""))
        print(f"Serves:   {', '.join(profile['countries_served']) or '(unknown)'}")
        print(f"Category: {profile['category']}")
        print("Pages read:")
        for u in profile["pages_read"]:
            print(f"  {u}")

    if prep["questions_source"] != "generated":
        print("\n" + "!" * 70)
        print("WARNING: questions couldn't be generated from this website, so the general")
        print("questions in questions.txt are used instead. They are not about this")
        print("company's own services, so the results say less about it.")
        print("!" * 70)
    print(f"\n=== QUESTIONS ({prep['questions_source']}) ===")
    for i, q in enumerate(prep["questions"], 1):
        print(f"{i}. {q}")

    if args.profile_only:
        print("\n--profile-only: stopping before the check. No AI platform was asked.")
        return

    run_and_print(website, brand, location, prep, platforms, runs, workers, deadline,
                  args.openai_model, EXCLUDED_COMPETITORS + args.exclude, show_progress, started)


def run_and_print(website, brand, location, prep, platforms, runs, workers, deadline,
                  openai_model, exclude, show_progress, started, previous_check=None):
    """Run the check (prep: the prepared profile and questions) and print the results.
    previous_check: the id of the check this one repeats (--again)."""
    answer_model = openai_model or OPENAI_ANSWER_MODEL
    labels = [ALL_PLATFORMS[k][0] for k in platforms]
    models = {"OpenAI": answer_model, "Gemini": GEMINI_MODEL, "Anthropic": ANTHROPIC_MODEL}
    print(f"\nPlatforms: {', '.join(f'{n} ({models[n]})' for n in labels)}"
          f" | {runs} run{'' if runs == 1 else 's'} per question"
          f" | {workers} call{'' if workers == 1 else 's'} at once | {deadline}s per answer")

    try:
        results = run_check(website, brand, location, runs=runs, platforms=platforms,
                            workers=workers, on_progress=show_progress,
                            openai_model=openai_model, prepared=prep, deadline=deadline,
                            exclude=exclude, previous_check=previous_check)
    except KeyboardInterrupt:
        # run_check has already saved the answers so far as "incomplete" (the line above).
        print("\nStopped. The answers so far are saved, marked \"incomplete\". Answers already "
              "on their way can take up to a minute to end; press Ctrl+C again to quit now.")
        raise SystemExit(130)
    records, summary = results["records"], results["summary"]
    unfinished = unfinished_text(results)
    if unfinished:
        print("\n" + "!" * 70 + f"\n{unfinished}\n" + "!" * 70)

    # Results grouped by question and platform (records are in that order).
    for q in results["questions"]:
        print(f"\nQUESTION: {q}")
        for n in labels:
            marks = [("timed out" if r.get("timed_out") else "error" if r["error"]
                      else f"#{r['position']}" if r["position"] else "-")
                     for r in records if r["question"] == q and r["platform"] == n]
            print(f"  {n}: runs [{', '.join(marks)}]")

    def runs_text(t):
        if not t["answers"]:  # every answer failed: never "0 of 0"
            return "no answers" + (f" ({t['timed_out']} didn't answer in time)" if t.get("timed_out")
                                   else "") + (f" ({t['failed']} failed)" if t["failed"] else "")
        s = f"{t['named']} of {t['answers']}"
        if t.get("timed_out"):
            s += f" ({t['timed_out']} didn't answer in time)"
        return s + (f" ({t['failed']} failed)" if t["failed"] else "")

    total = summary["answers_succeeded"]
    print(f"\n=== SUMMARY for {results['brand']} ({runs} run{'' if runs == 1 else 's'} per question) ===")
    if unfinished:
        print(unfinished)
    print(f"Answers that succeeded: {total}"
          + (f" ({summary['answers_failed']} failed)" if summary["answers_failed"] else ""))
    if summary["answers_timed_out"]:
        print(f"Didn't answer within {deadline}s: {summary['answers_timed_out']}")
    missing = summary["answers_failed"] + summary["answers_timed_out"]
    if missing:
        print(f"{missing} of {total + missing} answers didn't come back "
              f"({summary['answers_timed_out']} timed out, {summary['answers_failed']} errors). "
              f"The score uses the {total} that did.")
    if total:
        print(f"Named in {summary['answers_named']} of {total} answers ({summary['percent_named']}%)")
    else:
        print("No answers came back, so there is no score.")
    print(f"Named first: {summary['named_first']} time(s)")
    print("Matched as: " + (", ".join(f"{s} x{n}" for s, n in summary["matched_as"].items())
                            or "(no matches)"))
    if summary["joint_entries"]:
        print("Joint entries (counted for us, not for the other company) - please review:")
        for j in summary["joint_entries"]:
            print(f"  \"{j['brand']}\" with {', '.join(j['with'])} | {j['platform']} run {j['run']}"
                  f" #{j['position']} | {j['question'][:60]}")
    print("Per platform: " + ", ".join(
        f"{n} {p['named']}/{p['answers']} runs" if p["answers"] else f"{n} no answers"
        for n, p in summary["per_platform"].items()))
    print("Per question:")
    for pq in summary["per_question"]:
        print(f"  {runs_text(pq)} - {pq['question']}")
        print("      " + ", ".join(f"{n} {runs_text(t)}" for n, t in pq["per_platform"].items()))

    print(f"\n=== TIMING per platform ({workers} calls at once, so totals overlap) ===")
    for n, t in summary["timing"].items():
        if not t["answers"]:
            continue
        line = (f"{n:<10} total {t['total_seconds']:6.1f}s | average {t['average_seconds']:5.1f}s"
                f" | slowest {t['slowest_seconds']:5.1f}s (run {t['slowest_run']}: "
                f"{t['slowest_question'][:50]})")
        if n == "Gemini":
            line += f" | Gemini retries {t['gemini_retries']}"
        if t["rate_limit_retries"]:
            line += f" | 429 retries {t['rate_limit_retries']}"
        if t["timed_out"]:
            line += f" | timed out {t['timed_out']}"
        print(line)

    print_analysis(results.get("analysis") or {"error": "missing"}, top_n=5)
    print_sources(results.get("sources_analysis") or {"error": "missing"})
    print_crawl(results.get("crawl") or {"error": "missing"})
    print_story(results.get("story") or {"error": "missing"})
    print_fixes(results.get("fixes") or [])
    if previous_check:
        print_changes(results)

    # The latest check is also written to results.json, as before.
    latest = save_results(results, os.path.join(HERE, "results.json"))
    print(f"\nSaved {len(records)} records to {results['file']}"
          + (" (incomplete)" if unfinished else ""))
    print(f"Latest check also written to {latest}")
    mins, secs = divmod(round(time.time() - started), 60)
    print(f"Took {mins}m {secs}s")

"""Read results.json and write a self-contained report.html (no external files,
except the brand's own favicon, loaded from Google's favicon service)."""
import json
from urllib.parse import urlencode
import os
from html import escape as html_escape

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS_FILE = os.path.join(HERE, "results.json")
REPORT_FILE = os.path.join(HERE, "report.html")

TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AI visibility report</title>
<style>
  :root {
    --bg: #0f1115; --panel: #181b22; --line: #2a2f3a;
    --text: #e6e8ec; --muted: #9aa1ad;
    --good: #4ade80; --bad: #f87171; --warn: #fbbf24; --accent: #60a5fa;
    --nav-h: 56px;
  }
  * { box-sizing: border-box; }
  html { scroll-behavior: smooth; }
  @media (prefers-reduced-motion: reduce) { html { scroll-behavior: auto; } }
  body {
    margin: 0; background: var(--bg); color: var(--text);
    font: 15px/1.5 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
  }
  .wrap { max-width: 960px; margin: 0 auto; padding: 0 20px; }

  /* Header */
  header { padding-top: 32px; padding-bottom: 20px; display: flex; align-items: center; gap: 16px; }
  .logo {
    width: 56px; height: 56px; flex: none; border-radius: 50%;
    background: var(--panel); border: 1px solid var(--line);
    display: grid; place-items: center; overflow: hidden;
  }
  .logo img { width: 36px; height: 36px; object-fit: contain; }
  .logo .letter { font-size: 24px; font-weight: 700; color: var(--accent); }
  header h1 { margin: 0; font-size: 28px; }
  header p { margin: 2px 0 0; color: var(--muted); }
  #based { overflow-wrap: anywhere; }
  .check-again { display: inline-block; margin-top: 4px; font-size: 14px; }
  header a { color: var(--muted); }

  /* Sticky navigation bar */
  nav.toc {
    position: sticky; top: 0; z-index: 10;
    background: rgba(15, 17, 21, 0.94); backdrop-filter: blur(6px);
    border-bottom: 1px solid var(--line);
  }
  nav.toc .wrap { display: flex; align-items: center; gap: 8px; height: var(--nav-h); }
  nav.toc .label {
    flex: none; color: var(--muted); font-size: 12px;
    text-transform: uppercase; letter-spacing: .06em; margin-right: 4px;
  }
  .arrow {
    flex: none; width: 30px; height: 30px; border-radius: 50%;
    border: 1px solid var(--line); background: var(--panel); color: var(--text);
    font-size: 16px; line-height: 1; cursor: pointer;
  }
  .arrow:hover:not(:disabled) { border-color: var(--accent); }
  .arrow:disabled { opacity: .3; cursor: default; }
  .track {
    flex: 1; min-width: 0; display: flex; gap: 6px; overflow-x: auto;
    scroll-behavior: smooth; scrollbar-width: none;
  }
  .track::-webkit-scrollbar { display: none; }
  .track a {
    flex: none; white-space: nowrap; padding: 6px 12px; border-radius: 999px;
    color: var(--muted); text-decoration: none; font-size: 14px;
    border: 1px solid transparent;
  }
  .track a:hover { color: var(--text); }
  .track a.active { color: var(--text); background: var(--panel); border-color: var(--accent); }

  /* Sections */
  main { padding-bottom: 64px; }
  section.block { scroll-margin-top: calc(var(--nav-h) + 16px); padding-top: 32px; }
  section.block > h2 { font-size: 20px; margin: 0 0 12px; }
  .panel {
    background: var(--panel); border: 1px solid var(--line);
    border-radius: 12px; padding: 20px;
  }
  .soon { color: var(--muted); margin: 0; }

  /* Score */
  .score { display: flex; align-items: center; gap: 28px; flex-wrap: wrap; }
  .ring { position: relative; width: 140px; height: 140px; flex: none; }
  .ring svg { transform: rotate(-90deg); }
  .ring .pct { position: absolute; inset: 0; display: grid; place-items: center; font-size: 30px; font-weight: 700; }
  .score .big { font-size: 20px; font-weight: 600; margin: 0; }
  .score .small { color: var(--muted); margin: 6px 0 0; }
  .tallies { display: flex; gap: 12px; flex-wrap: wrap; margin-top: 16px; }
  .panel.joint { margin-top: 16px; }
  .panel.joint h3 { margin: 0 0 4px; font-size: 16px; }
  .panel.joint ul { margin: 10px 0 0; padding-left: 20px; }
  .panel.joint li { margin: 6px 0; overflow-wrap: anywhere; }
  .panel.joint li .cell-note { display: inline; }
  .tally { background: var(--panel); border: 1px solid var(--line); border-radius: 10px; padding: 12px 18px; min-width: 130px; }
  .tally .name { color: var(--muted); font-size: 13px; }
  .tally .num { font-size: 22px; font-weight: 700; }

  /* Your fixes */
  ol.fixes { list-style: none; margin: 0; padding: 0; counter-reset: fix; }
  ol.fixes > li { counter-increment: fix; position: relative; margin: 0 0 12px; padding: 14px 16px 12px 52px;
                  background: var(--bg); border: 1px solid var(--line); border-radius: 10px; }
  ol.fixes > li::before { content: counter(fix); position: absolute; left: 16px; top: 13px; width: 24px; height: 24px;
                          border-radius: 99px; background: var(--accent); color: #0b1220; font-weight: 700;
                          font-size: 13px; line-height: 24px; text-align: center; }
  .fix-title { font-weight: 700; margin: 0; }
  .fix-sentence { margin: 4px 0 0; overflow-wrap: anywhere; }
  .fix details { margin-top: 8px; }
  .fix details > div { margin: 8px 0 2px; overflow-wrap: anywhere; }
  .fix .quote { margin: 0 0 8px; padding: 8px 12px; border-left: 3px solid var(--line); }
  .fix ul { margin: 0; padding-left: 18px; }
  .fix .how { margin: 8px 0 2px; }

  /* Sites AI relied on */
  ol.rank.small li { margin-bottom: 8px; padding: 4px 10px; }
  .src-pages { margin: 10px 0 0; padding-left: 20px; }
  .src-pages li { margin: 0 0 6px; overflow-wrap: anywhere; }
  .src-big { font-size: 22px; font-weight: 700; margin: 0 0 6px; }

  /* Competitor sections */
  .scroll-x { overflow-x: auto; }
  ol.rank { margin: 12px 0 0; padding-left: 28px; }
  ol.rank li { margin: 0 0 14px; padding: 6px 10px; border-radius: 8px; }
  ol.rank li.us { background: rgba(96, 165, 250, .12); outline: 1px solid rgba(96, 165, 250, .5); }
  .rank-top { display: flex; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
  .rank-name { font-weight: 600; overflow-wrap: anywhere; }
  .rank-num { color: var(--muted); font-size: 14px; }
  .bar { height: 8px; border-radius: 99px; background: var(--bg); margin-top: 6px; overflow: hidden; }
  .bar div { height: 100%; background: #6b7280; border-radius: 99px; }
  li.us .bar div { background: var(--accent); }
  .versus { display: flex; gap: 12px; flex-wrap: wrap; }
  .tally.us { border-color: var(--accent); }
  .tally.them { border-color: var(--warn); }
  table.vs td, table.where td { border-top: 1px solid var(--line); }
  table.vs td.vs-q { min-width: 220px; }
  /* Each cell: one line per side, "● 2/3", stacked so columns stay narrow. */
  .vs-line { display: flex; align-items: center; gap: 2px; white-space: nowrap; line-height: 1.6; }
  .vs-count { font-size: 12px; color: var(--muted); font-variant-numeric: tabular-nums; }
  .gap-note { display: inline; font-weight: 400; }
  .excluded { margin: 12px 0 0; }
  @media (max-width: 600px) {
    table.vs td.vs-q { min-width: 96px; font-size: 13px; overflow-wrap: anywhere; }
    table.vs th, table.vs td { padding: 8px 3px; }
    table.vs th { font-size: 12px; }
    .vs-count { font-size: 11px; }
    .dot { width: 10px; height: 10px; margin-right: 3px; }
  }
  .dot { display: inline-block; width: 12px; height: 12px; border-radius: 50%;
         margin-right: 5px; vertical-align: middle; border: 2px solid; }
  .dot.us { border-color: var(--accent); }
  .dot.them { border-color: var(--warn); }
  .dot.us.on { background: var(--accent); }
  .dot.them.on { background: var(--warn); }
  .legend { margin-top: 10px; }

  /* Your story */
  .story-cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 12px; }
  .story-card { background: var(--bg); border: 1px solid var(--line); border-radius: 10px; padding: 14px 16px; }
  .story-card .name { color: var(--muted); font-size: 13px; }
  .story-card p { margin: 6px 0 0; }
  .story-rating { font-size: 17px; font-weight: 600; margin: 16px 0 4px; }
  .story-rating.full { color: var(--good); }
  .story-rating.part { color: var(--warn); }
  .story-rating.little { color: var(--bad); }
  .story-list { margin-top: 16px; padding-left: 14px; border-left: 4px solid var(--line); }
  .story-list.ok { border-color: var(--good); }
  .story-list.warning { border-color: var(--warn); }
  .story-list.problem { border-color: var(--bad); }
  .story-list.grey { border-color: #6b7280; }
  .story-list h3 { margin: 0 0 6px; font-size: 15px; }
  .story-list.ok h3 { color: var(--good); }
  .story-list.warning h3 { color: var(--warn); }
  .story-list.problem h3 { color: var(--bad); }
  .story-list.grey h3 { color: var(--muted); }
  .story-list ul { margin: 0; padding-left: 18px; }
  .story-list li { margin: 0 0 10px; overflow-wrap: anywhere; }
  .story-list a { color: var(--muted); }
  .story-pages { margin-top: 20px; padding-top: 12px; border-top: 1px solid var(--line); }
  .story-pages h3 { margin: 0 0 6px; font-size: 14px; color: var(--muted); }
  .story-pages ul { margin: 0; padding-left: 18px; font-size: 13px; }
  .story-pages li { overflow-wrap: anywhere; }
  .story-pages a { color: var(--muted); }
  .story-meta { margin: 10px 0 0; }
  .differs { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px; margin: 8px 0 4px; }
  .differs-side { background: var(--bg); border: 1px solid var(--line); border-radius: 8px; padding: 10px 12px; }
  .differs-side .name { color: var(--muted); font-size: 12px; margin-bottom: 4px; }
  .differs-side a { font-size: 12px; overflow-wrap: anywhere; }
  .mention { margin-top: 4px; }

  /* Can AI read your site? */
  .crawl-verdict { font-size: 18px; font-weight: 600; margin: 0 0 12px; display: flex; gap: 10px; align-items: center; }
  ul.checklist { list-style: none; margin: 0; padding: 0; }
  ul.checklist li { display: flex; gap: 12px; padding: 10px 0; border-top: 1px solid var(--line); }
  .mark { flex: none; width: 22px; height: 22px; border-radius: 50%; display: grid; place-items: center;
          font-size: 13px; font-weight: 700; color: #0b1220; }
  .mark.ok { background: var(--good); }
  .mark.warning { background: var(--warn); }
  .mark.problem { background: var(--bad); }
  .check-title { font-weight: 600; }
  .evidence { overflow-wrap: anywhere; }
  .crawl-note { margin: 12px 0 0; }

  /* What a customer saw */
  .chat { display: flex; flex-direction: column; gap: 12px; }
  .bubble { padding: 12px 16px; border-radius: 14px; max-width: 85%; }
  .bubble.user { align-self: flex-end; background: #1e3a5f; border-bottom-right-radius: 4px; }
  .bubble.ai { align-self: flex-start; background: var(--bg); border: 1px solid var(--line); border-bottom-left-radius: 4px; }
  .bubble .who { font-size: 12px; color: var(--muted); margin-bottom: 4px; }
  .bubble pre { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; font: inherit; font-size: 14px; }
  .bubble.ai pre { max-height: 360px; overflow: auto; }
  pre.md a { color: var(--accent); text-decoration: underline; text-underline-offset: 2px; }
  pre.md strong { font-weight: 700; }
  .verdict { margin: 14px 0 0; font-weight: 600; }

  /* Every answer table */
  table { width: 100%; border-collapse: collapse; }
  th, td { text-align: left; padding: 10px 8px; vertical-align: top; }
  thead th { color: var(--muted); font-weight: 500; border-bottom: 1px solid var(--line); }
  tr.q td { border-top: 1px solid var(--line); }
  tr.q:first-child td { border-top: none; }
  tr.more td { padding-top: 0; }
  .named { color: var(--good); font-weight: 600; }
  .notnamed { color: var(--bad); }
  .noanswer { color: var(--warn); }
  details summary { cursor: pointer; color: var(--accent); font-size: 13px; }
  details .answer { margin: 10px 0 4px; padding: 12px; border-radius: 8px; background: var(--bg); border: 1px solid var(--line); }
  details .answer h3 { margin: 0 0 6px; font-size: 13px; color: var(--muted); }
  details .answer pre { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; font: inherit; font-size: 14px; }
  .empty { color: var(--muted); }
  #answers .panel { overflow-x: auto; }  /* narrow screens: scroll the table, not the page */
  .search-tag {
    display: inline-block; margin: 0 0 8px; padding: 2px 8px; border-radius: 999px;
    font-size: 12px; border: 1px solid var(--line);
  }
  .search-tag.on { color: var(--good); border-color: rgba(74, 222, 128, .4); }
  .search-tag.off { color: var(--muted); }
  .cell-note { font-size: 12px; font-weight: 400; color: var(--muted); margin-top: 2px; }
  details .run { margin-top: 12px; }
  details .run h4 { margin: 0 0 4px; font-size: 14px; }

  /* Header buttons */
  .actions { margin-left: auto; display: flex; gap: 8px; flex-wrap: wrap; justify-content: flex-end; }
  .btn {
    padding: 8px 14px; border-radius: 8px; cursor: pointer; font: inherit; font-size: 14px;
    background: var(--panel); color: var(--text); border: 1px solid var(--line);
  }
  .btn:hover { border-color: var(--accent); }
  a.btn { text-decoration: none; display: inline-block; }

  /* Printing / "Download PDF" */
  @media print {
    @page { margin: 14mm; }
    html { scroll-behavior: auto; }
    body { background: #fff; color: #111; font-size: 12pt; }
    .wrap { max-width: none; padding: 0; }
    nav.toc, .actions, .home-link, details summary { display: none !important; }
    header { padding-top: 0; }
    header p, header a, .score .small, .tally .name, thead th,
    .bubble .who, details .answer h3, .soon, .empty { color: #555; }
    .logo, .panel, .tally, details .answer, .bubble.ai {
      background: #fff; border-color: #ccc;
    }
    .bubble.user { background: #eef3fb; color: #111; }
    .bubble.ai pre { max-height: none; overflow: visible; }
    .ring circle:first-child { stroke: #e5e7eb; }
    .named { color: #15803d; }
    .notnamed { color: #b91c1c; }
    .noanswer { color: #a16207; }
    section.block { padding-top: 18px; }
    section.coming-soon { display: none; }
    /* Your fixes: both toggles open (beforeprint) and their labels kept as headings. */
    .fix details summary { display: block !important; color: #111; font-weight: 600; cursor: default; }
    ol.fixes > li { background: #fff; border-color: #ccc; break-inside: avoid; }
    ol.fixes > li::before { color: #fff; background: #1d4ed8; }
    .fix .quote { border-color: #ccc; }
    pre.md a { color: #1d4ed8; }
    section.block > h2 { break-after: avoid; }
    .score, .tally { break-inside: avoid; }
    /* Long answers flow across pages. Only keep each question row whole and
       attached to the answer under it, and the customer's question with the reply. */
    tr.q { break-inside: avoid; break-after: avoid; }
    .bubble.user { break-inside: avoid; break-after: avoid; }
    * { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
  }
</style>
</head>
<body>
<header class="wrap">
  <div class="logo" id="logo"></div>
  <div>
    <h1 id="brand"></h1>
    <p id="date"></p>
    <p id="based"></p>
    __CHECK_AGAIN__
  </div>
  <div class="actions">
    __HOME_LINK__
    <button class="btn" id="btn-pdf" type="button">Download PDF</button>
    <button class="btn" id="btn-img" type="button">Save score image</button>
  </div>
</header>

<nav class="toc" aria-label="In this report">
  <div class="wrap">
    <span class="label">In this report</span>
    <button class="arrow" id="nav-left" aria-label="Scroll left">&#8249;</button>
    <div class="track" id="track"></div>
    <button class="arrow" id="nav-right" aria-label="Scroll right">&#8250;</button>
  </div>
</nav>

<main class="wrap" id="sections"></main>

<script id="data" type="application/json">__DATA__</script>
<script>
  const data = JSON.parse(document.getElementById("data").textContent);
  const s = data.summary;
  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  };
  // Every platform in results.json gets a column and a tally box: those in the
  // summary, plus any that appear only in the records.
  const platforms = [...new Set([
    ...Object.keys(s.per_platform),
    ...data.records.map(r => r.platform),
  ])];
  for (const p of platforms) {
    if (!s.per_platform[p]) {
      const ok = data.records.filter(r => r.platform === p && !r.error);
      s.per_platform[p] = { named: ok.filter(r => r.position).length, answers: ok.length };
    }
  }

  // ---------- Header ----------
  document.getElementById("brand").textContent = data.brand;
  const d = new Date(data.date);
  const dateP = document.getElementById("date");
  dateP.textContent = "Checked on " +
    (isNaN(d) ? data.date : d.toLocaleString(undefined, { dateStyle: "long", timeStyle: "short" }));
  if (data.website) {
    dateP.append(" · ");
    const a = el("a", null, data.website);
    a.href = "https://" + data.website;
    a.target = "_blank"; a.rel = "noopener";
    dateP.append(a);
  }

  // Based in: where the location came from (a detected page, or the person).
  {
    const pr = data.profile || {};
    const based = document.getElementById("based");
    if (pr.location) {
      based.append(`Based in: ${pr.location} `);
      if (pr.location_source === "user") based.append("(entered by you)");
      else if (pr.location_source === "detected" && pr.location_page) {
        const a = el("a", null, pr.location_page);
        a.href = pr.location_page; a.target = "_blank"; a.rel = "noopener";
        based.append("(detected from ", a, ")");
      } else if (pr.location_source === "detected") based.append("(detected)");
    } else {
      based.append("Based in: not set");
    }
  }

  // Logo: the brand's own favicon, or a circle with its first letter.
  const logo = document.getElementById("logo");
  const showLetter = () => {
    logo.replaceChildren(el("span", "letter", (data.brand.trim()[0] || "?").toUpperCase()));
  };
  if (data.website) {
    const img = new Image();
    img.alt = "";
    img.onerror = showLetter;
    img.src = "https://www.google.com/s2/favicons?domain=" + encodeURIComponent(data.website) + "&sz=128";
    logo.replaceChildren(img);
  } else {
    showLetter();
  }

  // ---------- Sections and navigation ----------
  const SECTIONS = [
    ["score", "Your score"],
    ["customer", "What a customer saw"],
    ["competitor", "Vs top competitor"],
    ["story", "Your story"],
    ["recommends", "Who AI recommends"],
    ["fixes", "Your fixes"],
    ["why", "Why AI picks them"],
    ["readable", "Can AI read your site?"],
    ["where", "Where competitors get picked"],
    ["sources", "Sites AI relied on"],
    ["linked", "Did AI link to your website?"],
    ["answers", "Every answer"],
    ["again", "Check again"],
    ["ask", "Ask AI yourself"],
  ];
  const builders = { score: buildScore, customer: buildCustomer, answers: buildAnswers,
                     recommends: buildRecommends, competitor: buildCompetitor, where: buildWhere,
                     readable: buildReadable, story: buildStory,
                     sources: buildSources, linked: buildLinked, fixes: buildFixes };

  const main = document.getElementById("sections");
  const track = document.getElementById("track");
  for (const [id, title] of SECTIONS) {
    const sec = el("section", "block");
    sec.id = id;
    sec.append(el("h2", null, title));
    if (builders[id]) builders[id](sec);
    else {
      sec.classList.add("coming-soon");  // hidden when printing
      const p = el("div", "panel"); p.append(el("p", "soon", "Coming soon")); sec.append(p);
    }
    main.append(sec);

    const a = el("a", null, title);
    a.href = "#" + id;
    a.dataset.target = id;
    // Scroll in JS rather than relying on "#id" navigation, which some viewers
    // (previews, email clients, data: URLs) don't handle.
    a.addEventListener("click", e => {
      e.preventDefault();
      const smooth = !matchMedia("(prefers-reduced-motion: reduce)").matches;
      sec.scrollIntoView({ behavior: smooth ? "smooth" : "auto", block: "start" });
      try { history.replaceState(null, "", "#" + id); } catch (_) {}
    });
    track.append(a);
  }

  // Arrow buttons scroll the bar; disable them at the ends.
  const left = document.getElementById("nav-left");
  const right = document.getElementById("nav-right");
  const step = () => track.clientWidth * 0.7;
  left.onclick = () => track.scrollBy({ left: -step() });
  right.onclick = () => track.scrollBy({ left: step() });
  const updateArrows = () => {
    left.disabled = track.scrollLeft <= 1;
    right.disabled = track.scrollLeft + track.clientWidth >= track.scrollWidth - 1;
  };
  track.addEventListener("scroll", updateArrows);
  window.addEventListener("resize", updateArrows);
  updateArrows();

  // Highlight the item for the section on screen (the last one whose top
  // has passed just below the sticky bar), and keep it visible in the bar.
  const links = [...track.querySelectorAll("a")];
  const secs = SECTIONS.map(([id]) => document.getElementById(id));
  let current = null;
  const setActive = id => {
    if (id === current) return;
    current = id;
    for (const a of links) {
      const on = a.dataset.target === id;
      a.classList.toggle("active", on);
      if (on) {
        a.setAttribute("aria-current", "true");
        const aL = a.offsetLeft - track.offsetLeft, aR = aL + a.offsetWidth;
        if (aL < track.scrollLeft || aR > track.scrollLeft + track.clientWidth)
          track.scrollTo({ left: aL - 24 });
      } else a.removeAttribute("aria-current");
    }
  };
  const spy = () => {
    const line = document.querySelector("nav.toc").offsetHeight + 40;
    let id = secs[0].id;
    for (const sec of secs) if (sec.getBoundingClientRect().top <= line) id = sec.id;
    // At the very bottom, the last section counts as on screen.
    if (window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 2)
      id = secs[secs.length - 1].id;
    setActive(id);
  };
  window.addEventListener("scroll", spy, { passive: true });
  window.addEventListener("resize", spy);
  spy();

  // ---------- Download PDF ----------
  // Every "Read the whole answer" section is opened for printing, then put back.
  let openedForPrint = [];
  window.addEventListener("beforeprint", () => {
    openedForPrint = [...document.querySelectorAll("details:not([open])")];
    openedForPrint.forEach(d => (d.open = true));
  });
  window.addEventListener("afterprint", () => {
    openedForPrint.forEach(d => (d.open = false));
    openedForPrint = [];
  });
  document.getElementById("btn-pdf").addEventListener("click", () => window.print());

  // ---------- Save score image ----------
  document.getElementById("btn-img").addEventListener("click", () => {
    const canvas = drawScoreCard();
    const name = "score-" + (data.brand.trim().replace(/[\\/:*?"<>|]+/g, "").replace(/\s+/g, "-") || "brand") + ".png";
    canvas.toBlob(blob => {
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url; a.download = name;
      document.body.append(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }, "image/png");
  });

  function drawScoreCard() {
    const W = 1200, H = 630;
    const canvas = document.createElement("canvas");
    canvas.width = W; canvas.height = H;
    const ctx = canvas.getContext("2d");
    const font = (weight, size) => `${weight} ${size}px system-ui, -apple-system, "Segoe UI", Roboto, sans-serif`;
    const pct = s.percent_named || 0;

    // Background with a soft red glow.
    ctx.fillStyle = "#0f1115";
    ctx.fillRect(0, 0, W, H);
    for (const [x, y, r, a] of [[220, 120, 520, 0.28], [960, 560, 460, 0.16]]) {
      const g = ctx.createRadialGradient(x, y, 0, x, y, r);
      g.addColorStop(0, `rgba(239, 68, 68, ${a})`);
      g.addColorStop(1, "rgba(239, 68, 68, 0)");
      ctx.fillStyle = g;
      ctx.fillRect(0, 0, W, H);
    }

    // Brand name, large, shrunk to fit the left column.
    const left = 80, colW = 620;
    let size = 84;
    ctx.font = font(800, size);
    while (ctx.measureText(data.brand).width > colW && size > 36) ctx.font = font(800, --size);
    ctx.fillStyle = "#ffffff";
    ctx.textBaseline = "alphabetic";
    ctx.fillText(data.brand, left, 230, colW);

    // Headline.
    ctx.font = font(500, 34);
    ctx.fillStyle = "#e6e8ec";
    ctx.fillText(`AI named us in ${s.answers_named} of ${s.answers_succeeded} answers`, left, 300, colW);

    // One pill per platform.
    let x = left;
    ctx.font = font(600, 24);
    for (const name of platforms) {
      const p = s.per_platform[name];
      const label = `${name} ${p.named}/${p.answers}`;
      const w = ctx.measureText(label).width + 40;
      if (x + w > left + colW) break;
      roundRect(ctx, x, 345, w, 48, 24);
      ctx.fillStyle = "rgba(255,255,255,0.08)"; ctx.fill();
      ctx.strokeStyle = "rgba(255,255,255,0.18)"; ctx.lineWidth = 1.5; ctx.stroke();
      ctx.fillStyle = "#e6e8ec";
      ctx.textBaseline = "middle";
      ctx.fillText(label, x + 20, 370);
      x += w + 12;
    }

    // Percentage ring on the right.
    const cx = 935, cy = 300, r = 150;
    ctx.lineWidth = 28;
    ctx.lineCap = "round";
    ctx.strokeStyle = "#2a2f3a";
    ctx.beginPath(); ctx.arc(cx, cy, r, 0, Math.PI * 2); ctx.stroke();
    if (pct > 0) {
      ctx.strokeStyle = "#f87171";
      ctx.beginPath();
      ctx.arc(cx, cy, r, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * Math.min(pct, 100) / 100);
      ctx.stroke();
    }
    ctx.textAlign = "center";
    ctx.textBaseline = "alphabetic";
    ctx.fillStyle = "#ffffff";
    ctx.font = font(800, 88);
    ctx.fillText(Math.round(pct) + "%", cx, cy + 22);
    ctx.fillStyle = "#9aa1ad";
    ctx.font = font(500, 26);
    ctx.fillText("named us", cx, cy + 66);

    // Footer.
    ctx.textAlign = "left";
    ctx.strokeStyle = "rgba(255,255,255,0.12)";
    ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(left, 540); ctx.lineTo(W - left, 540); ctx.stroke();
    ctx.fillStyle = "#9aa1ad";
    ctx.font = font(500, 22);
    ctx.fillText("AI visibility check", left, 580);

    return canvas;
  }

  function roundRect(ctx, x, y, w, h, r) {
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
  }

  // ---------- Answer text: tiny markdown converter ----------
  // Handles **bold**, _italic_ / *italic*, and [text](url) links (shown as the
  // text only, with utm_* tracking removed). Everything is built with DOM text
  // nodes, so any HTML in an answer is shown as plain text, never run.
  // (Function declarations, so the section builders above can call them.)
  function inlinePattern() {
    return new RegExp(
      String.raw`\[([^\[\]]+)\]\((https?:\/\/[^\s)]+)\)` +   // 1,2: [text](url), text may span lines
      String.raw`|\*\*([^\n]+?)\*\*` +                          // 3:   **bold**
      String.raw`|(?<![\w*])\*(?![\s*])([^*\n]+?)\*(?![\w*])` + // 4:   *italic*
      String.raw`|(?<!\w)_(?![\s_])([^_\n]+?)_(?!\w)`,          // 5:   _italic_
      "g");
  }

  function cleanUrl(url) {
    try {
      const u = new URL(url);
      for (const k of [...u.searchParams.keys()]) if (/^utm_/i.test(k)) u.searchParams.delete(k);
      return u.toString().replace(/\?$/, "");
    } catch (_) {
      return url.replace(/[?&]utm_[^#]*/i, "");
    }
  }

  function renderInline(text, parent) {
    let last = 0;
    for (const m of text.matchAll(inlinePattern())) {
      if (m.index > last) parent.append(text.slice(last, m.index));
      if (m[1] !== undefined) {
        const a = el("a");
        a.href = cleanUrl(m[2]);
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        renderInline(m[1], a);
        parent.append(a);
      } else if (m[3] !== undefined) {
        const b = el("strong"); renderInline(m[3], b); parent.append(b);
      } else {
        const i = el("em"); renderInline(m[4] ?? m[5], i); parent.append(i);
      }
      last = m.index + m[0].length;
    }
    if (last < text.length) parent.append(text.slice(last));
    return parent;
  }

  // A <pre> keeps the answer's line breaks; its content is the formatted text.
  function answerBlock(text) { return renderInline(text, el("pre", "md")); }

  // ---------- Section builders ----------
  function buildScore(sec) {
    const pct = s.percent_named || 0;
    const panel = el("div", "panel score");
    panel.innerHTML = `
      <div class="ring">
        <svg width="140" height="140" viewBox="0 0 140 140" aria-hidden="true">
          <circle cx="70" cy="70" r="60" fill="none" stroke="#2a2f3a" stroke-width="14"/>
          <circle class="arc" cx="70" cy="70" r="60" fill="none" stroke="#4ade80"
                  stroke-width="14" stroke-linecap="round"/>
        </svg>
        <div class="pct"></div>
      </div>
      <div><p class="big"></p><p class="small"></p></div>`;
    const c = 2 * Math.PI * 60;
    const arc = panel.querySelector(".arc");
    arc.setAttribute("stroke-dasharray", c);
    arc.setAttribute("stroke-dashoffset", c * (1 - pct / 100));
    if (pct === 0) arc.style.display = "none";
    panel.querySelector(".pct").textContent = Math.round(pct) + "%";
    panel.querySelector(".big").textContent =
      `AI named you in ${s.answers_named} of ${s.answers_succeeded} answers`;
    panel.querySelector(".small").textContent = `Named first in ${s.named_first} answer(s)` +
      (s.answers_timed_out ? ` · ${s.answers_timed_out} didn't answer in time (not counted)` : "");

    const tallies = el("div", "tallies");
    for (const name of platforms) {
      const p = s.per_platform[name];
      const box = el("div", "tally");
      box.append(el("div", "name", name), el("div", "num", `${p.named}/${p.answers}`));
      tallies.append(box);
    }
    sec.append(panel, tallies);

    // Brand strings that name us together with another company ("Other Co + ACME").
    const joint = s.joint_entries || [];
    if (joint.length) {
      const box = el("div", "panel joint");
      box.append(el("h3", null, `Joint mentions to review (${joint.length})`),
        el("p", "cell-note", "These name you together with another company. They count for you, " +
                             "and not for the other company."));
      const list = el("ul");
      for (const j of joint) {
        const li = el("li");
        li.append(el("strong", null, `“${j.brand}”`),
          ` with ${j.with.join(", ")} · ${j.platform}, run ${j.run}, #${j.position} · `,
          el("span", "cell-note", j.question));
        list.append(li);
      }
      box.append(list);
      sec.append(box);
    }
  }

  // The first question, exactly as a customer asking the AI would have seen it.
  function buildCustomer(sec) {
    const panel = el("div", "panel");
    const r = data.records.find(r => !r.error && r.answer);
    if (!r) {
      panel.append(el("p", "soon", "No AI answered, so there is nothing to show yet."));
      sec.append(panel);
      return;
    }
    const chat = el("div", "chat");
    const q = el("div", "bubble user");
    q.append(el("div", "who", "Customer"), el("pre", null, r.question));
    const a = el("div", "bubble ai");
    a.append(el("div", "who", r.platform), answerBlock(r.answer));
    chat.append(q, a);
    const v = el("p", "verdict " + (r.position ? "named" : "notnamed"),
      r.position ? `${r.platform} named you #${r.position} in this answer.`
                 : `${r.platform} did not name you in this answer.`);
    panel.append(chat, v);
    sec.append(panel);
  }

  // ---------- Competitor sections (from data.analysis) ----------
  // A function, not a const: the section builders run before this point in the script.
  function getAnalysis() { return data.analysis && !data.analysis.error ? data.analysis : null; }
  function noAnalysis(sec) {
    const p = el("div", "panel");
    p.append(el("p", "soon", data.analysis && data.analysis.error
      ? "The competitor analysis couldn't be built for this check."
      : "No competitor analysis for this check yet. Run: python check.py --reanalyze results/" +
        (data.id || "<id>") + ".json"));
    sec.append(p);
  }
  function variantsNote(c) {
    return c.variants && c.variants.length > 1 ? "Also listed as: " +
      c.variants.filter(v => v !== c.name).join(", ") : "";
  }

  function buildRecommends(sec) {
    const A = getAnalysis();
    if (!A) return noAnalysis(sec);
    const ranking = [...A.companies, A.us].sort((a, b) =>
      b.named - a.named || (a.best_position || 999) - (b.best_position || 999) || (a.is_us ? -1 : 1));
    const shown = ranking.slice(0, 10);
    if (!shown.includes(A.us)) shown.push(A.us);
    const max = Math.max(1, ...ranking.map(c => c.named));
    const panel = el("div", "panel");
    panel.append(el("p", "cell-note", `Companies named in the ${A.answers} answers that came back. ` +
      "Name variants are merged."));
    const list = el("ol", "rank");
    for (const c of shown) {
      const li = el("li", c.is_us ? "us" : null);
      li.value = ranking.indexOf(c) + 1;
      const top = el("div", "rank-top");
      top.append(el("span", "rank-name", c.is_us ? `${c.name} (you)` : c.name),
                 el("span", "rank-num", `named in ${c.named} of ${c.answers} answers`));
      const bar = el("div", "bar"); const fill = el("div");
      fill.style.width = (100 * c.named / max) + "%";
      bar.append(fill);
      li.append(top, bar);
      const note = variantsNote(c);
      if (note) li.append(el("div", "cell-note", note));
      list.append(li);
    }
    panel.append(list);
    excludedNote(A, panel);
    sec.append(panel);
  }

  function buildCompetitor(sec) {
    const A = getAnalysis();
    if (!A) return noAnalysis(sec);
    const t = A.top_competitor;
    const panel = el("div", "panel");
    if (!t) {
      panel.append(el("p", null, "No other company was named in these answers."));
      excludedNote(A, panel);
      return sec.append(panel);
    }
    const head = el("div", "versus");
    for (const [who, n, cls] of [[`${data.brand} (you)`, t.us_named, "us"], [t.name, t.named, "them"]]) {
      const box = el("div", "tally " + cls);
      box.append(el("div", "name", who), el("div", "num", `${n}/${t.answers}`),
                 el("div", "cell-note", "answers named in"));
      head.append(box);
    }
    panel.append(head);
    if (A.we_beat_everyone)
      panel.append(el("p", "verdict named", "You were named in more answers than any other company."));
    const gap = t.biggest_gap;
    const beat = el("p", "verdict " + (gap ? "notnamed" : "named"),
      gap ? `They beat you most on: ${gap.question}` : `${t.name} doesn't beat you on any question.`);
    if (gap) {
      beat.append(" ", el("span", "cell-note gap-note",
        `(them ${gap.them}, you ${gap.us} answers${gap.margin === 1 ? ", a small difference" : ""})`));
    }
    panel.append(beat);

    // One row per question; per platform, a dot and "named runs / runs" for each side.
    const wrap = el("div", "scroll-x");
    const table = el("table", "vs");
    const hr = el("tr"); hr.append(el("th", null, "Question"));
    for (const p of A.platforms) hr.append(el("th", null, p));
    const thead = el("thead"); thead.append(hr);
    const tbody = el("tbody");
    const mark = (n, total, cls, who) => {
      const line = el("span", "vs-line");
      const d = el("span", "dot " + cls + (n ? " on" : ""));
      const label = `${who}: named in ${n} of ${total} run${total === 1 ? "" : "s"}`;
      line.title = label;
      line.setAttribute("aria-label", label);
      line.append(d, el("span", "vs-count", `${n}/${total}`));
      return line;
    };
    for (const row of t.grid) {
      const tr = el("tr");
      tr.append(el("td", "vs-q", row.question));
      for (const p of A.platforms) {
        const c = row.platforms[p];
        const td = el("td", "vs-cell");
        td.append(mark(c.us, c.answers, "us", "You"), mark(c.them, c.answers, "them", t.name));
        tr.append(td);
      }
      tbody.append(tr);
    }
    table.append(thead, tbody);
    wrap.append(table);
    const legend = el("p", "cell-note legend");
    legend.append(el("span", "dot us on"), " you   ", el("span", "dot them on"), ` ${t.name}   `,
                  "(filled = named, empty = not named)");
    const runs = A.runs_per_question;
    const note = el("p", "cell-note",
      "Each cell counts the runs (out of the number of runs per question) in which the company was named." +
      (runs ? ` This check asked each question ${runs} time${runs === 1 ? "" : "s"} per platform.` : ""));
    panel.append(wrap, legend, note);
    excludedNote(A, panel);
    sec.append(panel);
  }

  // Companies left out on request (EXCLUDED_COMPETITORS / --exclude).
  function excludedNote(A, panel) {
    if (A.excluded && A.excluded.length)
      panel.append(el("p", "cell-note excluded", "Excluded from the comparison: " + A.excluded.join(", ")));
  }

  function buildWhere(sec) {
    const A = getAnalysis();
    if (!A) return noAnalysis(sec);
    const top5 = A.companies.slice(0, 5);
    const panel = el("div", "panel");
    if (!top5.length) {
      panel.append(el("p", null, "No other company was named in these answers."));
      excludedNote(A, panel);
      return sec.append(panel);
    }
    const wrap = el("div", "scroll-x");
    const table = el("table", "where");
    const hr = el("tr"); hr.append(el("th", null, "Competitor"));
    for (const p of A.platforms) hr.append(el("th", null, p));
    hr.append(el("th", null, "Strongest on"));
    const thead = el("thead"); thead.append(hr);
    const tbody = el("tbody");
    for (const c of top5) {
      const tr = el("tr");
      const name = el("td");
      name.append(el("strong", null, c.name),
                  el("div", "cell-note", `named in ${c.named} of ${c.answers} answers`));
      tr.append(name);
      for (const p of A.platforms) {
        const v = c.per_platform[p] || { named: 0, answers: 0 };
        tr.append(el("td", v.named ? null : "empty", `${v.named} of ${v.answers}`));
      }
      const sq = c.strongest_question;
      const td = el("td");
      if (sq) td.append(sq.question, el("div", "cell-note", `named in ${sq.named} of ${sq.answers}`));
      else td.append("-");
      tr.append(td);
      tbody.append(tr);
    }
    table.append(thead, tbody);
    wrap.append(table);
    panel.append(wrap);
    excludedNote(A, panel);
    sec.append(panel);
  }

  // ---------- Your story (from data.story) ----------
  function buildStory(sec) {
    const st = data.story;
    const panel = el("div", "panel");
    if (!st || st.error) {
      panel.append(el("p", "soon", st && st.error
        ? "Your story couldn't be compared for this check."
        : "No story comparison for this check yet. Run: python check.py --restory results/" +
          (data.id || "<id>") + ".json"));
      return sec.append(panel);
    }
    if (st.status === "not_enough") {
      panel.append(el("p", null, "AI named you in too few answers to compare your story."));
      return sec.append(panel);
    }
    const cards = el("div", "story-cards");
    for (const [title, text] of [["Your website says", st.website_says], ["AI says", st.ai_says]]) {
      const c = el("div", "story-card");
      c.append(el("div", "name", title), el("p", null, text || "-"));
      cards.append(c);
    }
    const RATING = { full: "AI tells the full story of your business.",
                     part: "AI tells part of your story.",
                     little: "AI tells little of your story." };
    panel.append(cards, el("p", "story-rating " + (st.rating || ""), RATING[st.rating] || ""));

    const link = (url, text) => {
      const a = el("a", null, text || url); a.href = url; a.target = "_blank"; a.rel = "noopener";
      return a;
    };
    const LISTS = [
      ["gets_right", "Gets right", "ok"],
      ["leaves_out", "Leaves out", "warning"],
      ["differs_from_site", "Differs from your site", "warning"],
      ["not_found_on_pages", "AI says, not found on the pages we read", "grey"],
    ];
    for (const [key, title, cls] of LISTS) {
      // Older checks: "not_on_site" was the grey list; "gets_wrong" had no side-by-side quotes.
      const items = st[key] || (key === "not_found_on_pages" ? st.not_on_site : null) || [];
      const box = el("div", "story-list " + cls);
      box.append(el("h3", null, `${title} (${items.length})`));
      if (!items.length) {
        box.append(el("p", "cell-note", key === "differs_from_site"
          ? "No AI answer gave a different value for something your site states." : "Nothing here."));
      }
      if (key === "differs_from_site" && items.length) {
        box.append(el("p", "cell-note",
          "The site may describe a different offer, so check whether these are the same thing."));
      }
      const ul = el("ul");
      for (const it of items) {
        const li = el("li");
        li.append(el("div", null, it.text));
        if (key === "differs_from_site") {
          // Side by side: what the AI said, and the site's own words with a link.
          const pair = el("div", "differs");
          const ai = el("div", "differs-side");
          const platforms = [...new Set((it.evidence || []).map(e => e.platform))].join(", ");
          ai.append(el("div", "name", `AI said (${platforms})`), el("div", null, `“${it.ai_says || "-"}”`));
          const site = el("div", "differs-side");
          site.append(el("div", "name", "Your site says"), el("div", null, `“${it.site_quote || "-"}”`));
          if (it.page) site.append(el("div", "cell-note"), link(it.page));
          if (it.site_quote_verified === false)
            site.append(el("div", "cell-note", "These exact words weren't found on the page; check it."));
          pair.append(ai, site);
          li.append(pair);
        }
        // Key-word search on the full pages read (no model).
        const kc = it.keyword_check;
        if (kc) {
          if (kc.mentions && kc.mentions.length) {
            for (const m of kc.mentions) {
              const note = el("div", "cell-note mention", "Mentioned on ");
              const pair = m.keywords && m.keywords.length > 1
                ? ` (“${m.keywords[0]}” and “${m.keywords[1]}” close together)` : "";
              note.append(link(m.page), `${pair}: ${m.context} please check`);
              li.append(note);
            }
          } else {
            li.append(el("div", "cell-note", "Not found on the pages we read" +
              (kc.keywords && kc.keywords.length ? ` (searched: ${kc.keywords.join(", ")})` : "")));
          }
        }
        if (key === "leaves_out" && it.page) {
          const note = el("div", "cell-note", "On your site: ");
          note.append(link(it.page)); li.append(note);
        }
        // Where the AI said it: platform and question, with the quote on hover.
        const seen = new Set();
        for (const ev of it.evidence || []) {
          const k = ev.platform + "|" + ev.question;
          if (seen.has(k)) continue;
          seen.add(k);
          const n = el("div", "cell-note", `${ev.platform} · ${ev.question}`);
          n.title = ev.quote;
          li.append(n);
        }
        ul.append(li);
      }
      box.append(ul);
      panel.append(box);
    }

    // Always: how many pages the comparison read, with links.
    const read = st.pages || [];
    const pagesBox = el("div", "story-pages");
    pagesBox.append(el("h3", null, `We read ${read.length} page${read.length === 1 ? "" : "s"}`));
    const pul = el("ul");
    for (const u of read) {
      const li = el("li"); li.append(link(u)); pul.append(li);
    }
    pagesBox.append(pul, el("p", "cell-note", "Claims may be on pages we did not read."));
    panel.append(pagesBox);
    if (st.created || st.model) {
      const when = st.created ? new Date(st.created) : null;
      panel.append(el("p", "cell-note story-meta",
        "Compared" + (when && !isNaN(when)
          ? " on " + when.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : "") +
        (st.model ? ` with ${st.model}` : "") + "."));
    }
    sec.append(panel);
  }

  // ---------- Can AI read your site? (from data.crawl) ----------
  // ---------- Sites AI relied on / Did AI link to your website? ----------
  // Function declarations (not consts): the sections are built before this point runs.
  function sourcesNote() {
    return "Platforms differ in how they show their sources, so counts are approximate.";
  }
  function getSources(sec) {
    const S = data.sources_analysis;
    if (S && S.available) return S;
    const p = el("div", "panel");
    p.append(el("p", "soon", S && S.error
      ? "The sources couldn't be analyzed for this check."
      : "Run a new check to see the sites AI relied on."));
    sec.append(p);
    return null;
  }
  function platformList(counts) {
    return Object.entries(counts || {}).map(([p, n]) => `${p} ${n}`).join(", ");
  }
  function domainList(domains, total, cls) {
    const max = Math.max(1, ...domains.map(d => d.answers));
    const list = el("ol", cls);
    for (const d of domains) {
      const li = el("li", d.is_us ? "us" : null);
      const top = el("div", "rank-top");
      top.append(el("span", "rank-name", d.is_us ? `${d.domain} (your site)` : d.domain),
                 el("span", "rank-num", `cited in ${d.answers} of ${total} answers`));
      const bar = el("div", "bar"); const fill = el("div");
      fill.style.width = (100 * d.answers / max) + "%";
      bar.append(fill);
      li.append(top, bar, el("div", "cell-note", platformList(d.platforms)));
      list.append(li);
    }
    return list;
  }
  function buildSources(sec) {
    const S = getSources(sec);
    if (!S) return;
    const panel = el("div", "panel");
    panel.append(el("p", "cell-note",
      `${S.answers_with_sources} of ${S.answers} answers cited at least one web page. ` +
      "Each site is counted once per answer."));
    const top = (S.top_domains || []).slice(0, 10);
    if (!top.length) panel.append(el("p", null, "No answer cited a web page."));
    else panel.append(domainList(top, S.answers, "rank"));

    const C = S.competitor_not_us || { answers: 0, top_domains: [] };
    panel.append(el("h3", null, "Cited when a competitor was named but you weren't"));
    if (!C.answers) panel.append(el("p", "cell-note", "No answer named a competitor without you."));
    else if (!C.top_domains.length)
      panel.append(el("p", "cell-note", `${C.answers} answers named a competitor without you, but cited no pages.`));
    else {
      panel.append(el("p", "cell-note", `In the ${C.answers} answers that named a competitor but not you:`));
      panel.append(domainList(C.top_domains.slice(0, 5), C.answers, "rank small"));
    }
    if (S.answers_with_redirect_sources)
      panel.append(el("p", "cell-note", `${S.answers_with_redirect_sources} answers gave only redirect ` +
        "addresses, so their sites are taken from the page titles."));
    panel.append(el("p", "cell-note", sourcesNote()));
    sec.append(panel);
  }
  function buildLinked(sec) {
    const S = getSources(sec);
    if (!S) return;
    const U = S.us || { answers: 0, pages: [] };
    const panel = el("div", "panel");
    if (!U.answers) {
      panel.append(el("p", "verdict notnamed", "No answer linked to your website."));
    } else {
      panel.append(el("p", "src-big", `${U.answers} of ${S.answers} answers linked to you`));
      panel.append(el("p", "cell-note", "By platform: " + platformList(U.platforms)));
      const list = el("ul", "src-pages");
      for (const p of U.pages || []) {
        const li = el("li");
        if (p.url) {
          const a = el("a", null, p.url); a.href = p.url; a.target = "_blank"; a.rel = "noopener";
          li.append(a);
        } else {
          li.append("A page of your site (the platform gave only a redirect address)");
        }
        li.append(el("span", "cell-note",
          ` · cited in ${p.answers} answer${p.answers === 1 ? "" : "s"} (${platformList(p.platforms)})`));
        list.append(li);
      }
      panel.append(el("h3", null, "Pages of your site that were cited"), list);
    }
    const noSrc = Object.entries(S.no_sources || {})
      .map(([p, v]) => `${p} ${v.no_sources} of ${v.answers}`).join(", ");
    if (noSrc) panel.append(el("p", "cell-note", `Answers with no sources at all: ${noSrc}.`));
    panel.append(el("p", "cell-note", sourcesNote()));
    sec.append(panel);
  }

  // ---------- Your fixes ----------
  // Built from data.fixes (check.py analyze_fixes / --refixes), text only.
  function buildFixes(sec) {
    const panel = el("div", "panel");
    sec.append(panel);
    if (!Array.isArray(data.fixes)) {
      panel.append(el("p", "soon", "No fixes for this check yet. Run: python check.py --refixes results/" +
        (data.id || "<id>") + ".json"));
      return;
    }
    if (!data.fixes.length) {
      panel.append(el("p", "soon", "No fixes for this check: it doesn't have the data they need."));
      return;
    }
    const list = el("ol", "fixes");
    for (const f of data.fixes) {
      const li = el("li", "fix");
      li.append(el("p", "fix-title", f.title || ""), el("p", "fix-sentence", f.sentence || ""));
      const why = el("details");
      why.append(el("summary", null, "Why we say this"));
      const body = el("div");
      fixProof(f, body);
      why.append(body);
      const how = el("details");
      how.append(el("summary", null, "How"), el("p", "how", f.how || ""));
      li.append(why, how);
      list.append(li);
    }
    panel.append(list);
  }
  function fixLink(url) {
    const a = el("a", null, url);
    a.href = url; a.target = "_blank"; a.rel = "noopener";
    return a;
  }
  function fixCompanies(label, items, total) {
    const p = el("p", null, label);
    const ul = el("ul");
    for (const c of items || [])
      ul.append(el("li", null, `${c.name}: named in ${c.answers} of ${total} answer${total === 1 ? "" : "s"}`));
    if (!ul.children.length) ul.append(el("li", null, "No other company was named."));
    return [p, ul];
  }
  function fixProof(f, box) {
    const p = f.proof || {};
    if (f.type === "wrong") {
      const pair = el("div", "differs");
      const ai = el("div", "differs-side");
      ai.append(el("div", "name", "What AI said"));
      for (const q of p.ai || []) {
        const b = el("div", "quote");
        b.append(el("div", null, `“${q.quote || ""}”`),
                 el("div", "cell-note", `${q.platform}, asked “${q.question}”`));
        ai.append(b);
      }
      const site = el("div", "differs-side");
      site.append(el("div", "name", "What your site says"), el("div", null, `“${p.site_quote || ""}”`));
      if (p.page) site.append(fixLink(p.page));
      if (p.site_quote_verified === false)
        site.append(el("div", "cell-note", "These exact words weren't found on the page; check it."));
      pair.append(ai, site);
      box.append(pair, el("p", "cell-note",
        "The site may describe a different offer, so check whether these are the same thing."));
    } else if (f.type === "question") {
      const n = (data.records || []).filter(r => r.question === f.question && !r.error).length;
      box.append(...fixCompanies("AI named these companies instead:", p.named_instead, n));
    } else if (f.type === "gap") {
      const t = el("table", "vs");
      const head = el("tr");
      for (const h of ["Platform", f.competitor || "Them", `${data.brand} (you)`]) head.append(el("th", null, h));
      t.append(head);
      for (const [plat, v] of Object.entries(p.per_platform || {})) {
        const tr = el("tr");
        tr.append(el("td", null, plat), el("td", null, `${v.them} of ${v.answers}`),
                  el("td", null, `${v.us} of ${v.answers}`));
        t.append(tr);
      }
      box.append(t);
    } else if (f.type === "site") {
      const n = Object.values(p.platforms || {}).reduce((a, b) => a + b, 0);
      box.append(el("p", null, `Cited in ${n} answer${n === 1 ? "" : "s"}: ` +
        Object.entries(p.platforms || {}).map(([k, v]) => `${k} ${v}`).join(", ") + "."));
      box.append(...fixCompanies("Those answers named:", p.companies_named, n));
    } else if (f.type === "missing") {
      const q = el("p", null, "Your site says it on ");
      if (p.page) q.append(fixLink(p.page)); else q.append("your website");
      box.append(q);
    } else {
      box.append(el("p", "cell-note", "No details saved for this fix."));
    }
  }

  function buildReadable(sec) {
    const c = data.crawl;
    const panel = el("div", "panel");
    if (!c || c.error) {
      panel.append(el("p", "soon", c && c.error
        ? "The site check couldn't run for this check."
        : "No site check for this check yet. Run: python check.py --recrawl results/" +
          (data.id || "<id>") + ".json"));
      return sec.append(panel);
    }
    const head = el("p", "crawl-verdict " + c.level);
    head.append(el("span", "mark " + c.level, c.level === "ok" ? "✓" : c.level === "warning" ? "!" : "✕"),
                c.verdict);
    panel.append(head);
    const list = el("ul", "checklist");
    for (const x of c.checks) {
      const li = el("li");
      const mark = el("span", "mark " + x.status, x.status === "ok" ? "✓" : x.status === "warning" ? "!" : "✕");
      mark.setAttribute("aria-label", x.status);
      const body = el("div");
      body.append(el("div", "check-title", x.title), el("div", null, x.meaning),
                  el("div", "cell-note evidence", x.evidence));
      li.append(mark, body);
      list.append(li);
    }
    panel.append(list, el("p", "cell-note crawl-note",
      "This simulates how crawlers see your page. Real crawlers can behave differently, and some " +
      "sites block by network address, which this can't test."));
    sec.append(panel);
  }

  function buildAnswers(sec) {
    const panel = el("div", "panel");
    const table = el("table");
    const head = el("tr");
    head.append(el("th", null, "Question"));
    for (const name of platforms) head.append(el("th", null, name));
    const thead = el("thead"); thead.append(head);
    const rows = el("tbody");

    const questions = [];
    for (const r of data.records) if (!questions.includes(r.question)) questions.push(r.question);

    // Older results.json files have no run numbers: treat each record as run 1.
    const runOf = r => r.run || 1;

    for (const q of questions) {
      const qRecs = data.records.filter(r => r.question === q);
      const tr = el("tr", "q");
      tr.append(el("td", null, q));

      // One cell per platform: in how many of its runs the brand was named.
      for (const p of platforms) {
        const runs = qRecs.filter(r => r.platform === p);
        const ok = runs.filter(r => !r.error);
        const hits = ok.filter(r => r.position);
        const failed = runs.length - ok.length;
        if (!ok.length) {
          tr.append(el("td", "noanswer", "Didn't answer"));
          continue;
        }
        const td = el("td", hits.length ? "named" : "notnamed",
          `Named in ${hits.length} of ${ok.length} run${ok.length === 1 ? "" : "s"}`);
        if (hits.length) {
          const best = Math.min(...hits.map(r => r.position));
          td.append(el("div", "cell-note", `Best position #${best}`));
        }
        if (failed) td.append(el("div", "cell-note noanswer", `${failed} didn't answer`));
        tr.append(td);
      }
      rows.append(tr);

      // Full answers, grouped by run, then by platform.
      const runNumbers = [...new Set(qRecs.map(runOf))].sort((a, b) => a - b);
      const more = el("tr", "more");
      const td = el("td");
      td.colSpan = platforms.length + 1;
      const det = el("details");
      det.append(el("summary", null,
        runNumbers.length > 1 ? `Read the whole answers (${runNumbers.length} runs)` : "Read the whole answer"));
      for (const n of runNumbers) {
        const group = el("div", "run");
        if (runNumbers.length > 1) group.append(el("h4", null, `Run ${n}`));
        for (const p of platforms) {
          const r = qRecs.find(x => x.platform === p && runOf(x) === n);
          const box = el("div", "answer");
          const label = !r || r.error ? "didn't answer"
                      : r.position ? `named you #${r.position}` : "not named";
          box.append(el("h3", null, `${p} · ${label}`));
          // Search label, for platforms that record it (Gemini).
          if (r && r.searches) {
            const s = r.searches;
            box.append(el("span", "search-tag " + (s.used ? "on" : "off"),
              s.used ? `Searched the web (${s.count} ${s.count === 1 ? "query" : "queries"})`
                     : "No web search"));
          }
          if (r && r.answer) box.append(answerBlock(r.answer));
          else box.append(el("p", "empty",
            r && r.timed_out ? `Didn't answer: no reply within ${s.deadline_seconds || "the time limit"}${s.deadline_seconds ? " seconds" : ""}.`
            : r && r.error ? "Error: " + r.error : "No answer."));
          group.append(box);
        }
        det.append(group);
      }
      td.append(det);
      more.append(td);
      rows.append(more);
    }
    table.append(thead, rows);
    panel.append(table);
    sec.append(panel);
  }
</script>
</body>
</html>
"""


def build_report(data, home_link=None):
    """The report page for one check's results, as an HTML string.
    home_link: a URL for a "Check another website" button in the header
    (the web app passes "/"); None leaves it out, as in the saved report.html.
    The button is hidden when printing."""
    data = dict(data)
    data.setdefault("website", "")  # results files from before the website prompt
    # Only what the page uses; the saved file path stays on the server.
    data.pop("file", None)

    # Embed the data safely inside <script>: escape "<" so text like "</script>"
    # in an answer can't end the block early.
    embedded = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    link = again = ""
    if home_link:
        link = f'<a class="btn home-link" href="{html_escape(home_link, quote=True)}">Check another website</a>'
        # "Wrong details? Check again": the home page with the website, name and
        # location filled in through the address. Nothing else goes in it.
        prof = data.get("profile") or {}
        params = {k: v for k, v in (("website", data.get("website")), ("name", data.get("brand")),
                                    ("location", prof.get("location"))) if v}
        params["options"] = "1"
        url = home_link + ("&" if "?" in home_link else "?") + urlencode(params)
        again = (f'<a class="check-again home-link" href="{html_escape(url, quote=True)}">'
                 "Wrong details? Check again</a>")
    return (TEMPLATE.replace("__HOME_LINK__", link).replace("__CHECK_AGAIN__", again)
            .replace("__DATA__", embedded))


def main():
    with open(RESULTS_FILE, encoding="utf-8") as f:
        data = json.load(f)
    html = build_report(data)

    with open(REPORT_FILE, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"Wrote {REPORT_FILE}")


if __name__ == "__main__":
    main()

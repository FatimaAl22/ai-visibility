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
      const all = data.records.filter(r => r.platform === p);
      const ok = all.filter(r => !r.error);
      const late = all.filter(r => r.timed_out).length;
      s.per_platform[p] = { named: ok.filter(r => r.position).length, answers: ok.length,
                            failed: all.length - ok.length - late, timed_out: late };
    }
  }

  // ---------- Failures are never shown as "not named" ----------
  // Answers that failed or timed out ("didn't come back") don't count in any score.
  // A count with no answers behind it shows "no answers", never "0/0" or "0%".
  const answersBack = s.answers_succeeded || 0;
  const answersMissing = (s.answers_failed || 0) + (s.answers_timed_out || 0);
  function countText(n, total, sep) {
    return total ? `${n}${sep || "/"}${total}` : "no answers";
  }
  function plural(n, word) { return `${n} ${word}${n === 1 ? "" : "s"}`; }
  // "4 of 18 answers didn't come back (2 timed out, 2 errors). The score uses the 14 that did."
  function missingLine() {
    if (!answersMissing) return "";
    const total = answersBack + answersMissing;
    const parts = [];
    if (s.answers_timed_out) parts.push(`${s.answers_timed_out} timed out`);
    if (s.answers_failed) parts.push(plural(s.answers_failed, "error"));
    return `${answersMissing} of ${plural(total, "answer")} didn't come back (${parts.join(", ")}). ` +
      (answersBack ? `The score uses the ${answersBack} that did.` : "So there is no score.");
  }
  // A check that didn't finish (saved early): what was saved, and what the score uses.
  // Old checks have no "status": they were only ever saved at the end, so complete.
  const status = data.status || "complete";
  function unfinishedLine() {
    if (status === "complete") return "";
    const saved = data.records.length;
    const planned = data.answers_planned || saved;
    const why = status === "incomplete"
      ? `This check didn't finish${data.stopped_because ? ` (${data.stopped_because})` : ""}`
      : "This check hasn't finished: it is still running, or it stopped without saving why";
    const back = saved - (data.records.filter(r => r.error).length);
    const uses = !saved ? "There is no score."
      : back === saved ? `The score uses those ${saved}.`
      : back ? `The score uses the ${back} of them that came back.`
      : "None of them came back, so there is no score.";
    const missing = analysesNotRun();
    let todo = "";
    if (missing.length) {
      const one = missing.length === 1;
      todo = `the ${one ? "analysis" : "analyses"} didn't run: ${andList(missing.map(m => m[0]))}. ` +
        `To add ${one ? "it" : "them"}: python check.py ${missing.map(m => m[1]).join(" / ")} ${reportFile}`;
    }
    if (saved && saved === planned)  // every answer came in: what is missing is the analyses
      return `${why}. All ${saved} answers were saved` + (missing.length ? `, but ${todo}` : `. ${uses}`);
    return `${why}: ${saved} of ${plural(planned, "answer")} ${saved === 1 ? "was" : "were"} saved. ${uses}` +
      (missing.length ? " " + todo[0].toUpperCase() + todo.slice(1) : "");
  }

  // The analyses that run after the answers: [key in the file, name, command that adds it].
  // Same list and wording as aivis/storage.py (unfinished_text).
  const ANALYSES = [["analysis", "competitors", "--reanalyze"],
                    ["why", "why AI picks them", "--rewhy"],
                    ["sources_analysis", "sources", "--resources"],
                    ["story", "story", "--restory"],
                    ["crawl", "site check", "--recrawl"],
                    ["fixes", "fixes", "--refixes"]];
  const reportFile = `results/${data.id || "<id>"}.json`;
  function analysesNotRun() {
    return ANALYSES.filter(([key]) => {
      const v = data[key];
      return v == null || (typeof v === "object" && !Array.isArray(v) &&
                           String(v.error || "").startsWith("didn't run"));
    }).map(([, name, flag]) => [name, flag]);
  }
  function andList(xs) {
    return xs.length === 1 ? xs[0] : xs.slice(0, -1).join(", ") + " and " + xs[xs.length - 1];
  }
  // A section with nothing saved: in a check that didn't finish, say so and give the
  // command that adds it (never "Run a new check"); otherwise the usual text.
  function notRunYet(what, flag, usual) {
    if (status !== "complete")
      return el("p", "soon didnt-run",
        `${what} didn't run because this check didn't finish. To add it: python check.py ${flag} ${reportFile}`);
    return el("p", "soon", usual);
  }

  // A failed step: say it didn't run, and why (shortened).
  function didntRun(reason, flag) {
    let r = String(reason || "unknown error").replace(/\s+/g, " ").trim();
    if (r.length > 200) r = r.slice(0, 197) + "...";
    r = r.replace(/^didn't run: /, "");  // skipped steps already say "didn't run: <why>"
    return el("p", "soon didnt-run", `This part didn't run: ${r}` +
      (flag && status !== "complete" ? `. To add it: python check.py ${flag} ${reportFile}` : ""));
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
                     sources: buildSources, linked: buildLinked, fixes: buildFixes,
                     why: buildWhy, ask: buildAsk, again: buildAgain };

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
    ctx.fillText(answersBack ? `AI named us in ${s.answers_named} of ${s.answers_succeeded} answers`
                             : "No AI answers came back", left, 300, colW);

    // One pill per platform.
    let x = left;
    ctx.font = font(600, 24);
    for (const name of platforms) {
      const p = s.per_platform[name];
      const label = `${name} ${countText(p.named, p.answers)}`;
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
    ctx.fillText(answersBack ? Math.round(pct) + "%" : "–", cx, cy + 22);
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
    if (status !== "complete") sec.append(el("p", "unfinished", unfinishedLine()));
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
    panel.querySelector(".pct").textContent = answersBack ? Math.round(pct) + "%" : "–";
    panel.querySelector(".big").textContent = answersBack
      ? `AI named you in ${s.answers_named} of ${s.answers_succeeded} answers`
      : "No AI answers came back";
    panel.querySelector(".small").textContent = answersBack
      ? `Named first in ${s.named_first} answer(s)` : "";
    if (answersMissing)
      panel.querySelector(".small").after(el("p", "missing-line", missingLine()));

    const tallies = el("div", "tallies");
    for (const name of platforms) {
      const p = s.per_platform[name];
      const box = el("div", "tally" + (p.answers ? "" : " no-answers"));
      box.append(el("div", "name", name), el("div", "num", countText(p.named, p.answers)));
      const gone = (p.failed || 0) + (p.timed_out || 0);
      if (gone) box.append(el("div", "cell-note", `${gone} didn't come back`));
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
  // Nothing came back: say so, never "no other company was named" or "0 of 0".
  function noAnswersBack(sec, what) {
    const p = el("div", "panel");
    p.append(el("p", "missing-line", `No AI answers came back, so there is nothing to ${what}.`));
    sec.append(p);
  }
  function noAnalysis(sec) {
    const p = el("div", "panel");
    p.append(data.analysis && data.analysis.error ? didntRun(data.analysis.error, "--reanalyze")
      : notRunYet("The competitor analysis", "--reanalyze",
        "No competitor analysis for this check yet. Run: python check.py --reanalyze results/" +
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
    if (!A.answers) return noAnswersBack(sec, "rank");
    const ranking = [...A.companies, A.us].sort((a, b) =>
      b.named - a.named || (a.best_position || 999) - (b.best_position || 999) || (a.is_us ? -1 : 1));
    const shown = ranking.slice(0, 10);
    if (!shown.includes(A.us)) shown.push(A.us);
    const max = Math.max(1, ...ranking.map(c => c.named));
    const panel = el("div", "panel");
    panel.append(el("p", "cell-note", `Companies named in the ${A.answers} answers that came back. ` +
      "Name variants are merged." +
      (answersMissing ? ` ${answersMissing} didn't come back and aren't counted.` : "")));
    const g = A.grouping || {};
    if (g.error)  // the name grouping step failed: say so, it isn't "no variants"
      panel.append(el("p", "missing-line", "Name grouping didn't run, so names were only merged " +
        `when spelled the same: ${String(g.error).slice(0, 200)}`));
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
    if (!A.answers) return noAnswersBack(sec, "compare");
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
      if (!total) {  // every answer here failed: not "not named"
        const label = `${who}: no answers came back`;
        line.title = label;
        line.setAttribute("aria-label", label);
        line.append(el("span", "vs-count no-answers", "no answers"));
        return line;
      }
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
        if (!c.answers) td.append(mark(0, 0, "us", "Both"));
        else td.append(mark(c.us, c.answers, "us", "You"), mark(c.them, c.answers, "them", t.name));
        tr.append(td);
      }
      tbody.append(tr);
    }
    table.append(thead, tbody);
    wrap.append(table);
    const legend = el("p", "cell-note legend");
    legend.append(el("span", "dot us on"), " you   ", el("span", "dot them on"), ` ${t.name}   `,
                  "(filled = named, empty = not named; \"no answers\" = none came back)");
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
    if (!A.answers) return noAnswersBack(sec, "compare");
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
        tr.append(el("td", v.named ? null : v.answers ? "empty" : "no-answers",
                     countText(v.named, v.answers, " of ")));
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
      panel.append(st && st.error ? didntRun(st.error, "--restory")
        : notRunYet("The story comparison", "--restory", "No story comparison for this check yet. Run: python check.py --restory results/" +
          (data.id || "<id>") + ".json"));
      return sec.append(panel);
    }
    // The story reads only the answers that came back: say so when some didn't.
    if (answersMissing)
      panel.append(el("p", "missing-line", `Based on the ${plural(answersBack, "answer")} that came back. ` +
        `${answersMissing} didn't come back and ${answersMissing === 1 ? "isn't" : "aren't"} counted.`));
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
    if (S && S.available && !S.answers) { noAnswersBack(sec, "look at"); return null; }
    if (S && S.available) return S;
    const p = el("div", "panel");
    p.append(S && S.error ? didntRun(S.error, "--resources")
      : notRunYet("The sources analysis", "--resources", "Run a new check to see the sites AI relied on."));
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
      .map(([p, v]) => `${p} ${countText(v.no_sources, v.answers, " of ")}`).join(", ");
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
      panel.append(notRunYet("The fixes", "--refixes", "No fixes for this check yet. Run: python check.py --refixes results/" +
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
      const gone = (data.records || []).filter(r => r.question === f.question && r.error).length;
      if (gone) box.append(el("p", "cell-note",
        `${plural(gone, "answer")} to this question didn't come back and ${gone === 1 ? "isn't" : "aren't"} counted.`));
    } else if (f.type === "gap") {
      const t = el("table", "vs");
      const head = el("tr");
      for (const h of ["Platform", f.competitor || "Them", `${data.brand} (you)`]) head.append(el("th", null, h));
      t.append(head);
      const none = [...(p.no_answers || [])];
      for (const [plat, v] of Object.entries(p.per_platform || {})) {
        if (!v.answers) { if (!none.includes(plat)) none.push(plat); continue; }  // older fixes
        const tr = el("tr");
        tr.append(el("td", null, plat), el("td", null, `${v.them} of ${v.answers}`),
                  el("td", null, `${v.us} of ${v.answers}`));
        t.append(tr);
      }
      for (const plat of none) {
        const tr = el("tr");
        const td = el("td", "no-answers", "no answers came back");
        td.colSpan = 2;
        tr.append(el("td", null, plat), td);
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

  // ---------- Why AI picks them (from data.why) ----------
  // Every reason, caution and "they have, you don't" item points to snippets of the
  // answers; the "Why we say this" toggles show the quote with its platform and question.
  function buildWhy(sec) {
    const w = data.why;
    const panel = el("div", "panel");
    sec.append(panel);
    if (!w || typeof w !== "object") {
      panel.append(notRunYet("Why AI picks them", "--rewhy",
        "No reasons for this check yet. Run: python check.py --rewhy " + reportFile));
      return;
    }
    if (w.error) { panel.append(didntRun(w.error, "--rewhy")); return; }
    if (w.status === "skipped" || !Array.isArray(w.companies)) {
      const r = String(w.reason || "it had nothing to work with");
      panel.append(el("p", "soon", "Why AI picks them was skipped: " + r + (/[.!?]$/.test(r) ? "" : ".")));
      return;
    }
    const snip = Object.fromEntries((w.snippets || []).map(x => [x.id, x]));
    if (answersMissing)
      panel.append(el("p", "missing-line", `Based on the ${plural(answersBack, "answer")} that came back. ` +
        `${answersMissing} didn't come back and ${answersMissing === 1 ? "isn't" : "aren't"} counted.`));

    // "They have, you don't": competitor reasons never given for us.
    const gaps = w.they_have_you_dont || [];
    const gapBox = el("div", "why-gaps");
    gapBox.append(el("h3", null, "They have, you don't"));
    if (!gaps.length)
      gapBox.append(el("p", "cell-note", "AI gave no reason for a competitor that it didn't also give for you."));
    const gl = el("ul");
    for (const g of gaps) {
      const li = el("li");
      const names = [...new Set((g.from || []).map(f => f.company))];
      li.append(el("span", "why-reason", g.reason || ""), el("span", "why-who", " · " + names.join(", ")));
      const det = el("details");
      det.append(el("summary", null, "Where this comes from"));
      const body = el("div");
      for (const f of g.from || []) {
        const c = (w.companies || []).find(x => x.name === f.company);
        const r = c && (c.reasons || []).find(x => x.reason === f.reason);
        body.append(el("div", "why-from", `${f.company}: ${f.reason}`));
        if (r) body.append(whyProof(r, snip));
      }
      det.append(body);
      li.append(det);
      gl.append(li);
    }
    gapBox.append(gl);
    panel.append(gapBox);

    // Your tone: a small three-step gauge with the quote behind it.
    const t = w.our_tone;
    const toneBox = el("div", "why-tone");
    toneBox.append(el("span", "why-tone-label", "Your tone"));
    if (t && t.tone) {
      const gauge = el("span", "why-gauge");
      for (const step of ["negative", "neutral", "positive"]) {
        const seg = el("span", "seg " + step + (step === t.tone ? " on" : ""), step);
        if (step === t.tone) seg.setAttribute("aria-current", "true");
        gauge.append(seg);
      }
      toneBox.append(gauge);
      const q = el("div", "why-tone-quote");
      q.append(proofQuote(t.quote, snip[t.snippet]));
      toneBox.append(q);
    } else {
      toneBox.append(el("span", "cell-note", "No quote backs how AI speaks about you."));
    }
    panel.append(toneBox);

    // Cards: you first, then the competitors, as saved.
    const A = getAnalysis();
    const cards = el("div", "why-cards");
    for (const c of w.companies) {
      const card = el("div", "why-card" + (c.is_us ? " us" : ""));
      card.append(el("div", "why-name", c.is_us ? `${c.name} (you)` : c.name));
      const ac = A && [A.us, ...(A.companies || [])].find(x => x && x.name === c.name);
      card.append(el("div", "cell-note", ac
        ? `Named in ${ac.named} of ${plural(ac.answers, "answer")} that came back`
        : `In ${plural(c.answers_with_snippets || 0, "answer")} that came back`));
      const reasons = c.reasons || [];
      if (!reasons.length) card.append(el("p", "soon why-none", "AI didn't give clear reasons for this company."));
      else card.append(whyList(reasons, "reason", snip, "why-list"));
      const cautions = c.cautions || [];
      if (cautions.length) {
        const box = el("div", "why-cautions");
        box.append(el("div", "why-warn-title", c.is_us ? "AI warns about you:" : "AI warns:"));
        box.append(whyList(cautions, "caution", snip, "why-list"));
        card.append(box);
      }
      cards.append(card);
    }
    panel.append(cards);
    if (w.created || w.model) {
      const when = w.created ? new Date(w.created) : null;
      panel.append(el("p", "cell-note story-meta",
        "Read" + (when && !isNaN(when)
          ? " on " + when.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : "") +
        (w.model ? ` with ${w.model}` : "") + ". Every quote was checked against the answers."));
    }
  }
  // A list of reasons or cautions, each with its count and a "Why we say this" toggle.
  function whyList(items, key, snip, cls) {
    const ul = el("ul", cls);
    for (const r of items) {
      const li = el("li");
      const top = el("div", "why-item");
      top.append(el("span", "why-reason", r[key] || ""),
                 el("span", "why-count", `in ${plural(r.answers || 0, "answer")}`));
      const det = el("details");
      det.append(el("summary", null, "Why we say this"));
      const body = el("div");
      body.append(whyProof(r, snip));
      det.append(body);
      li.append(top, det);
      ul.append(li);
    }
    return ul;
  }
  // The quote with where it was said, then the other answers that say the same.
  function whyProof(r, snip) {
    const box = el("div", "why-proof");
    box.append(proofQuote(r.quote, snip[r.quote_snippet]));
    const seen = new Set();
    const qs = snip[r.quote_snippet];
    if (qs) seen.add(qs.platform + "|" + qs.question);
    const more = [];
    for (const id of r.snippets || []) {
      const x = snip[id];
      if (!x || seen.has(x.platform + "|" + x.question)) continue;
      seen.add(x.platform + "|" + x.question);
      more.push(x);
    }
    if (more.length) {
      box.append(el("div", "cell-note", "Also said in:"));
      const ul = el("ul");
      for (const x of more) {
        const li = el("li", "cell-note", `${x.platform}, asked “${x.question}”`);
        li.title = x.text || "";
        ul.append(li);
      }
      box.append(ul);
    }
    return box;
  }
  function proofQuote(quote, s) {
    const q = el("div", "quote");
    q.append(el("div", null, `“${quote || ""}”`));
    if (s) q.append(el("div", "cell-note", `${s.platform}, asked “${s.question}”`));
    return q;
  }

  // ---------- Ask AI yourself ----------
  // The questions we asked (with our result) and the extra ones (never asked), each
  // with a Copy button and links that open it already filled in.
  // (A function, not a const: the sections are built before this point runs.)
  function askLinks() {
    return [["Ask ChatGPT", "https://chatgpt.com/?q="],
            ["Ask Perplexity", "https://www.perplexity.ai/search?q="],
            ["Search Google", "https://www.google.com/search?q="]];
  }
  // ---------- Check again ----------
  // Built in Python (aivis/again.py): data.check_again = {comparison, reminder, command, again_url}.
  function buildAgain(sec) {
    const ca = data.check_again || {};
    const panel = el("div", "panel");
    sec.append(panel);
    const c = ca.comparison;
    if (c && c.missing) {
      panel.append(el("p", "missing-line", `The previous check (${c.previous_check}) wasn't found in ` +
        "the results folder, so we can't show what changed since then."));
    } else if (c) {
      againChanges(panel, c);
    } else {
      panel.append(el("p", "again-intro", "When you check again, the new check will be compared with " +
        "this one: your score, who AI picks, each question and your next fix."));
    }

    const r = ca.reminder;
    if (r) {
      const box = el("div", "again-reminder");
      box.append(el("h3", "again-title", `Check again in ${plural(r.days, "day")}`));
      box.append(el("p", "again-when", r.overdue
        ? `This check is more than ${plural(r.days, "day")} old, so it's a good time to check again. ` +
          `The calendar reminder is for ${dayText(r.date)}.`
        : `On ${dayText(r.date)}. AI answers change over time: checking again shows what moved.`));
      const actions = el("div", "again-actions");
      const cal = el("a", "btn", "Add to calendar");
      cal.href = "data:text/calendar;charset=utf-8," + encodeURIComponent(r.ics);
      cal.setAttribute("download", r.filename);
      actions.append(cal);
      box.append(actions);
      panel.append(box);
    }

    if (status === "running") return;   // a check still running can't be repeated yet
    const now = el("div", "again-now");
    if (ca.again_url) {
      const form = el("form", "again-actions");
      form.method = "post";
      form.action = ca.again_url;
      const b = el("button", "btn", "Check again now");
      b.type = "submit";
      form.addEventListener("submit", () => { b.disabled = true; b.textContent = "Starting..."; });
      form.append(b, el("span", "again-note",
        "Same name, location, questions and platforms, so the two checks can be compared."));
      now.append(form);
    } else if (ca.command) {
      const p = el("p", "again-note", "To check again with the same name, location, questions and platforms, run: ");
      p.append(el("code", "again-cmd", ca.command));
      now.append(p);
    }
    panel.append(now);
  }

  // "December 22, 2026" from "2026-12-22" or "2026-12-22T10:30:00" (read as a local date).
  function dayText(iso) {
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(iso || ""));
    if (!m) return String(iso || "an unknown date");
    const months = ["January", "February", "March", "April", "May", "June", "July", "August",
                    "September", "October", "November", "December"];
    return `${months[+m[2] - 1]} ${+m[3]}, ${m[1]}`;
  }
  // "40% (2 of 5)", or "no answers" / "not asked".
  function againCount(t) {
    if (!t) return "not asked";
    return t.answers ? `${t.percent}% (${t.named} of ${t.answers})` : "no answers";
  }
  function againPoints(change) {
    if (change === null || change === undefined) return ["", ""];
    if (!change) return ["no change", ""];
    return [`${change > 0 ? "+" : ""}${change} points`, change > 0 ? "named" : "notnamed"];
  }
  function againTable(head, rows) {
    const wrap = el("div", "scroll-x");
    const t = el("table", "again-table");
    const thead = el("thead"), tr = el("tr");
    for (const h of head) tr.append(el("th", null, h));
    thead.append(tr);
    const tbody = el("tbody");
    for (const row of rows) {
      const r = el("tr", "q");
      for (const [text, cls] of row) r.append(el("td", cls || null, text));
      tbody.append(r);
    }
    t.append(thead, tbody);
    wrap.append(t);
    return wrap;
  }

  function againChanges(panel, c) {
    panel.append(el("h3", "again-title", `What changed since ${dayText(c.previous_date)}`));
    panel.append(el("p", "again-dates",
      `Previous check: ${dayText(c.previous_date)}. This check: ${dayText(c.date)}.`));
    for (const n of c.notes || []) panel.append(el("p", "missing-line", n));

    // The score, before -> now, and per platform.
    const sc = c.score;
    const score = el("div", "again-block");
    score.append(el("h4", "again-sub", "Your score"));
    const line = el("p", "again-score");
    const pct = t => (t.answers ? `${t.percent}%` : "no answers");
    line.append(`${pct(sc.before)} → ${pct(sc.now)}`);
    const [pts, cls] = againPoints(sc.change);
    if (pts) line.append(" ", el("span", cls || "again-same", `(${pts})`));
    score.append(line);
    score.append(el("p", "again-dates",
      `Named in ${sc.before.answers ? `${sc.before.named} of ${plural(sc.before.answers, "answer")}` : "no answers"} ` +
      `before, ${sc.now.answers ? `${sc.now.named} of ${plural(sc.now.answers, "answer")}` : "no answers"} now.`));
    if ((c.per_platform || []).length) {
      score.append(againTable(["Platform", "Before", "Now", "Change"], c.per_platform.map(p => {
        const [pp, pc] = againPoints(p.change);
        return [[p.platform], [againCount(p.before)], [againCount(p.now)], [pp || "-", pc]];
      })));
    }
    panel.append(score);

    // Who AI picks: the top competitors before vs now.
    const comp = c.competitors || {};
    const who = el("div", "again-block");
    who.append(el("h4", "again-sub", "Who AI picks"));
    if (!comp.available) {
      const which = (comp.missing || []).map(w => (w === "this" ? "this check" : "the previous check"));
      who.append(el("p", "soon", `The competitor comparison isn't available for ${which.join(" or ") || "one of the checks"}.`));
    } else if (!comp.now.length && !comp.dropped.length) {
      who.append(el("p", "soon", "AI named no other companies in either check."));
    } else {
      const named = (n, a) => (a ? `${n} of ${a}` : "no answers");
      if (comp.now.length) {
        who.append(againTable(["Now", "Company", "Named now", "Before"], comp.now.map(r => {
          const before = r.change === "new"
            ? [r.before_rank ? `New in the top ${comp.top} (was #${r.before_rank})` : `New in the top ${comp.top}`]
            : r.change === "same" ? [`Same place (${named(r.before_named, r.before_answers)})`]
            : [`${r.change === "up" ? "Up" : "Down"} from #${r.before_rank} (${named(r.before_named, r.before_answers)})`];
          return [[`#${r.rank}`], [r.name], [named(r.named, r.answers)], before];
        })));
      }
      if (comp.dropped.length) {
        const p = el("p", "again-dates", `Dropped out of the top ${comp.top}: `);
        p.append(comp.dropped.map(d => `${d.name} (was #${d.before_rank}, ` +
          (d.rank ? `now #${d.rank})` : "not named now)")).join("; "));
        who.append(p);
      }
    }
    panel.append(who);

    // Per question: named before vs now (answers that came back only).
    if ((c.questions || []).length) {
      const qs = el("div", "again-block");
      qs.append(el("h4", "again-sub", "Each question"));
      const cell = t => (!t ? ["Not asked", "again-same"]
        : !t.answers ? ["No answers came back", "noanswer"]
        : t.named ? [`Named in ${t.named} of ${t.answers}`, "named"]
        : [`Not named (0 of ${t.answers})`, "notnamed"]);
      qs.append(againTable(["Question", "Before", "Now"], c.questions.map(q => [[q.question], cell(q.before), cell(q.now)])));
      panel.append(qs);
    }

    // Your next fix: the first fix now, and whether last time's first fix is still there.
    const fx = c.fixes || {};
    const fix = el("div", "again-block");
    fix.append(el("h4", "again-sub", "Your next fix"));
    if (fx.now_first) {
      const p = el("p", "again-fix");
      p.append(el("strong", null, fx.now_first.title));
      if (fx.now_first.sentence) p.append(" " + fx.now_first.sentence);
      fix.append(p);
    } else {
      fix.append(el("p", "soon", fx.now_available ? "This check has no fixes." : "This check has no fixes saved."));
    }
    const b = fx.before_first;
    if (b) {
      const said = b.status === "first" ? "is still your first fix."
        : b.status === "listed" ? `is still on the list (now #${b.now_position}).`
        : "is no longer on the list.";
      fix.append(el("p", "again-dates", `Last time's first fix, "${b.title}", ${said}`));
    } else {
      fix.append(el("p", "again-dates", "The previous check had no fixes."));
    }
    panel.append(fix);
  }

  function buildAsk(sec) {
    const panel = el("div", "panel");
    sec.append(panel);
    panel.append(el("p", "ask-intro", "Paste these into ChatGPT, Gemini, Claude or Google and see who comes up. " +
      "ChatGPT, Perplexity and Google open with the question filled in."));
    const perQ = Object.fromEntries(((s && s.per_question) || []).map(q => [q.question, q]));
    const asked = data.questions || [];
    if (asked.length) {
      panel.append(el("h3", "ask-title", "The questions we asked"));
      const ul = el("ul", "ask-list");
      for (const q of asked) {
        const r = perQ[q];
        let res;
        if (!r) res = "We asked this, but no result was saved for it";
        else if (!r.answers) res = "We tested this: no answers came back";
        else {
          const gone = (r.failed || 0) + (r.timed_out || 0);
          res = `We tested this: you were named in ${r.named} of ${plural(r.answers, "answer")}` +
            (gone ? ` (${gone} didn't come back)` : "");
        }
        ul.append(askItem(q, res, r && r.answers ? (r.named ? "named" : "notnamed") : "noanswer"));
      }
      panel.append(ul);
    }
    const extra = Array.isArray(data.extra_questions) ? data.extra_questions.filter(q => typeof q === "string" && q.trim()) : [];
    if (extra.length) {
      panel.append(el("h3", "ask-title", "More questions to try"));
      const ul = el("ul", "ask-list");
      for (const q of extra) ul.append(askItem(q, "Not tested yet", "ask-untested"));
      panel.append(ul);
    }
    if (!asked.length && !extra.length) panel.append(el("p", "soon", "This check has no questions saved."));
  }
  function askItem(q, result, cls) {
    const li = el("li", "ask-item");
    const text = el("div", "ask-q", q);
    li.append(text, el("div", "ask-result " + cls, result));
    const actions = el("div", "ask-actions");
    const copy = el("button", "btn ask-btn", "Copy");
    copy.type = "button";
    copy.addEventListener("click", () => copyQuestion(q, text, copy));
    actions.append(copy);
    for (const [label, base] of askLinks()) {
      const a = el("a", "btn ask-btn", label);
      a.href = base + encodeURIComponent(q);
      a.target = "_blank"; a.rel = "noopener noreferrer";
      actions.append(a);
    }
    li.append(actions);
    return li;
  }
  function copyQuestion(q, textEl, btn) {
    const said = msg => {
      btn.textContent = msg;
      setTimeout(() => (btn.textContent = "Copy"), 2000);
    };
    // Fallback: select the question on the page (and try the old copy command).
    const selectIt = () => {
      try {
        const range = document.createRange();
        range.selectNodeContents(textEl);
        const sel = window.getSelection();
        sel.removeAllRanges(); sel.addRange(range);
        said(document.execCommand && document.execCommand("copy") ? "Copied" : "Selected: press Ctrl+C");
      } catch (_) { said("Select the text to copy it"); }
    };
    if (navigator.clipboard && navigator.clipboard.writeText)
      navigator.clipboard.writeText(q).then(() => said("Copied"), selectIt);
    else selectIt();
  }

  function buildReadable(sec) {
    const c = data.crawl;
    const panel = el("div", "panel");
    if (!c || c.error) {
      panel.append(c && c.error ? didntRun(c.error, "--recrawl")
        : notRunYet("The site check", "--recrawl", "No site check for this check yet. Run: python check.py --recrawl results/" +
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
          if (r && r.answer) {
            box.append(answerBlock(r.answer));
            // An answer whose brands couldn't be read (e.g. that step timed out): not counted.
            if (r.error) box.append(el("p", "missing-line", `Not counted: ${r.error}.`));
          } else box.append(el("p", "empty",
            r && r.timed_out && r.error === "timed out"
              ? `Didn't answer: no reply within ${s.deadline_seconds || "the time limit"}${s.deadline_seconds ? " seconds" : ""}.`
            : r && r.timed_out ? `Didn't answer: ${r.error}.`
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

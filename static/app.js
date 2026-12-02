/* Shared logic for /dashboard and /new_positions */

const CAT_COLORS = {
  "DevOps Engineer": "var(--cat-devops)",
  "Site Reliability Engineer": "var(--cat-sre)",
  "AI Engineer": "var(--cat-ai)",
  "Data Engineer": "var(--cat-data)",
};
const CAT_CLASS = {
  "DevOps Engineer": "badge-devops",
  "Site Reliability Engineer": "badge-sre",
  "AI Engineer": "badge-ai",
  "Data Engineer": "badge-data",
};
const TILE_GRADS = {
  "AI Engineer": "linear-gradient(90deg,#a78bfa,#f472b6)",
  "Data Engineer": "linear-gradient(90deg,#fb923c,#f43f5e)",
  "DevOps Engineer": "linear-gradient(90deg,#60a5fa,#22d3ee)",
  "Site Reliability Engineer": "linear-gradient(90deg,#34d399,#22d3ee)",
};

const state = {
  usOnly: document.body.dataset.page === "dashboard",
  categories: new Set(),
  locations: new Set(),
  q: "",
  sortByMatch: false,
  sponsorOnly: false,
};

const $ = (sel) => document.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
// Only http(s) links become clickable; anything else (javascript:, data:) is dropped.
const safeUrl = (u) => (/^https?:\/\//i.test(String(u || "")) ? esc(u) : "#");

async function fetchJSON(url, opts) {
  const r = await fetch(url, opts);
  if (!r.ok) throw new Error(`${url} → ${r.status}`);
  return r.json();
}

function jobsURL() {
  const p = new URLSearchParams();
  if (state.usOnly) p.set("us_only", "1");
  if (state.categories.size) p.set("categories", [...state.categories].join("|"));
  if (state.locations.size) p.set("locations", [...state.locations].join("|"));
  if (state.q) p.set("q", state.q);
  if (state.sortByMatch) p.set("sort", "match");
  if (state.sponsorOnly) p.set("sponsor", "1");
  return "/api/jobs?" + p.toString();
}

const matchCell = (j) => {
  if (j.match_pct == null) {
    return `<td class="match match-none" title="Add your skills on the Profile page to see match scores">—</td>`;
  }
  const tier = j.match_pct >= 70 ? "hi" : j.match_pct >= 40 ? "mid" : "lo";
  const tip = j.matched_skills && j.matched_skills.length
    ? "Matches: " + j.matched_skills.join(", ")
    : "None of your skills appear in this posting";
  return `<td class="match" title="${esc(tip)}">
      <div class="match-pill match-${tier}">${j.match_pct}%</div>
      <div class="match-sub">${j.matched}/${j.total} skills</div>
    </td>`;
};

/* H-1B signals: what the posting says first, then the employer's DOL filing record. */
const POSTING_BADGES = {
  refuses: ["visa-no", "No sponsorship", "The posting says it does not sponsor visas."],
  citizens_only: ["visa-no", "Citizens / clearance only",
    "The posting requires US citizenship, permanent residency or a security clearance."],
  offers: ["visa-yes", "Mentions sponsorship", "The posting mentions visa sponsorship."],
};
const TIER_BADGES = {
  strong: ["visa-yes", "H-1B: strong"],
  moderate: ["visa-ok", "H-1B: moderate"],
  weak: ["visa-dim", "H-1B: weak"],
  "staffing-shop": ["visa-warn", "H-1B: staffing firm"],
  none: ["visa-dim", "No H-1B filings"],
};
const sponsorBadges = (j) => {
  const out = [];
  const post = POSTING_BADGES[j.visa];
  if (post) out.push(`<span class="visa ${post[0]}" title="${esc(post[2])}">${esc(post[1])}</span>`);
  const s = j.sponsor || {};
  const tier = TIER_BADGES[s.tier];
  if (tier && j.visa !== "refuses" && j.visa !== "citizens_only") {
    let tip = s.employer
      ? `${s.employer}: ${s.lcas} H-1B filings (LCAs) and ${s.green_cards} green-card filings since FY2020, last in ${s.last_year}.`
      : "";
    if (s.match === "loose") tip += " Best-guess name match; set h1b_name in companies.json if it's the wrong employer.";
    out.push(`<span class="visa ${tier[0]}${s.match === "loose" ? " visa-guess" : ""}" title="${esc(tip.trim())}">${esc(tier[1])}${s.match === "loose" ? "?" : ""}</span>`);
  }
  return out.length ? `<div class="visas">${out.join("")}</div>` : "";
};

const rowHTML = (j) => `
    <tr>
      <td class="role">
        <a href="${safeUrl(j.url)}" target="_blank" rel="noopener">${esc(j.title)}</a>
        <div class="company">${esc(j.company)}${j.posted_at ? " · " + esc(j.posted_at) : ""}</div>
        ${sponsorBadges(j)}
      </td>
      ${matchCell(j)}
      <td class="cat"><span class="badge ${CAT_CLASS[j.category] || ""}">${esc(j.category)}</span></td>
      <td class="loc">${esc(j.location || "—")}</td>
      <td class="summary">${esc(j.summary || "")}</td>
      <td class="apply">
        <a href="${safeUrl(j.url)}" target="_blank" rel="noopener">View posting →</a>
        <button class="chip track-btn" data-url="${esc(j.url)}" data-title="${esc(j.title)}"
          data-company="${esc(j.company)}" data-category="${esc(j.category)}">＋ Track</button>
        <button class="chip auto-apply" data-url="${esc(j.url)}" data-title="${esc(j.title)}"
          data-company="${esc(j.company)}" data-category="${esc(j.category)}">⚡ Auto-apply</button>
      </td>
    </tr>`;

function renderRows(jobs) {
  const tbody = $("#rows");
  if (!tbody) return renderGroups(jobs);
  tbody.innerHTML = jobs.length
    ? jobs.map(rowHTML).join("")
    : `<tr><td colspan="6" class="empty">No matching positions — try widening the filters.</td></tr>`;
}

const tableHTML = (jobs) => `
  <div class="table-wrap">
    <table>
      <thead><tr><th>Role</th><th>Match</th><th>Category</th><th>Location</th><th>Summary</th><th>Link</th></tr></thead>
      <tbody>${jobs.map(rowHTML).join("")}</tbody>
    </table>
  </div>`;

function renderGroups(jobs) {
  const box = $("#groups");
  const today = new Date();
  const ageDays = (j) => {
    if (!j.posted_at) return Infinity;
    return Math.floor((today - new Date(j.posted_at + "T00:00:00")) / 86400000);
  };
  const buckets = [
    { title: "Posted in the last 24 hours", test: (d) => d <= 1, jobs: [] },
    { title: "Posted this week", test: (d) => d > 1 && d <= 7, jobs: [] },
    { title: "Posted this month", test: (d) => d > 7 && d <= 30, jobs: [] },
    { title: "Older than 30 days", test: (d) => d > 30, jobs: [] },
  ];
  for (const j of jobs) {
    const d = ageDays(j);
    (buckets.find((b) => b.test(d)) || buckets[3]).jobs.push(j);
  }
  box.innerHTML = buckets.map((b, i) => {
    if (!b.jobs.length) {
      return `<section class="group"><h2>${b.title} <span class="group-count">0</span></h2>
        <p class="group-empty">Nothing here right now.</p></section>`;
    }
    if (i === 3) {
      return `<section class="group"><details>
        <summary><h2>${b.title} <span class="group-count">${b.jobs.length}</span></h2></summary>
        ${tableHTML(b.jobs)}</details></section>`;
    }
    return `<section class="group"><h2>${b.title} <span class="group-count">${b.jobs.length}</span></h2>
      ${tableHTML(b.jobs)}</section>`;
  }).join("");
}

async function refreshJobs() {
  const data = await fetchJSON(jobsURL());
  let note = `${data.count} position${data.count === 1 ? "" : "s"}`;
  if (data.hidden_no_sponsorship) {
    note += ` · ${data.hidden_no_sponsorship} hidden (posting rules out sponsorship)`;
  }
  if (data.hidden_filtered) {
    const parts = Object.entries(data.hidden_by || {}).map(([k, n]) => `${n} ${k}`).join(", ");
    note += ` · ${data.hidden_filtered} filtered out (${parts})`;
  }
  $("#result-count").textContent = note;
  renderRows(data.jobs);
}

function renderTiles(meta) {
  const tiles = $("#tiles");
  if (!tiles) return;
  const total = state.usOnly ? meta.us_total : meta.total;
  let html = `
    <div class="tile"><div class="label">Open roles${state.usOnly ? " (US)" : ""}</div><div class="value">${total}</div></div>
    <div class="tile"><div class="label">Companies tracked</div><div class="value">${meta.companies}</div></div>`;
  const counts = state.usOnly ? meta.category_counts_us : meta.category_counts;
  for (const [cat, n] of Object.entries(counts)) {
    html += `<div class="tile" style="--g:${TILE_GRADS[cat] || ""}"><div class="label"><i class="dot" style="background:${CAT_COLORS[cat]}"></i>${esc(cat)}</div><div class="value">${n}</div></div>`;
  }
  tiles.innerHTML = html;
}

function bindCategoryChips(meta) {
  const box = $("#cat-chips");
  box.innerHTML = meta.categories.map((c) => `
    <button class="chip" data-cat="${esc(c)}">
      <i class="dot" style="background:${CAT_COLORS[c]}"></i>${esc(c)}
    </button>`).join("");
  box.querySelectorAll(".chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      const c = chip.dataset.cat;
      state.categories.has(c) ? state.categories.delete(c) : state.categories.add(c);
      chip.classList.toggle("on");
      refreshJobs();
    });
  });
}

function bindLocationPicker(meta) {
  const picker = $("#loc-picker");
  if (!picker) return;
  const menu = $("#loc-menu"), list = $("#loc-list"), search = $("#loc-search");

  const render = (filter = "") => {
    const f = filter.toLowerCase();
    list.innerHTML = meta.locations
      .filter((l) => l.name.toLowerCase().includes(f))
      .slice(0, 200)
      .map((l) => `
        <label><input type="checkbox" value="${esc(l.name)}" ${state.locations.has(l.name) ? "checked" : ""}>
        ${esc(l.name)}<span class="n">${l.count}</span></label>`).join("");
  };
  render();

  $("#loc-toggle").addEventListener("click", () => menu.classList.toggle("open"));
  document.addEventListener("click", (e) => {
    if (!picker.contains(e.target)) menu.classList.remove("open");
  });
  search.addEventListener("input", () => render(search.value));
  list.addEventListener("change", (e) => {
    const v = e.target.value;
    e.target.checked ? state.locations.add(v) : state.locations.delete(v);
    renderSelected();
    refreshJobs();
  });

  const renderSelected = () => {
    $("#selected-locs").innerHTML = [...state.locations].map((l) =>
      `<button class="chip on" data-loc="${esc(l)}">${esc(l)}</button>`).join("");
    $("#loc-toggle").textContent = state.locations.size
      ? `Locations (${state.locations.size}) ▾` : "Select locations ▾";
    $("#selected-locs").querySelectorAll(".chip").forEach((chip) =>
      chip.addEventListener("click", () => {
        state.locations.delete(chip.dataset.loc);
        renderSelected(); render(search.value); refreshJobs();
      }));
  };
}

function bindSortMatch() {
  const btn = $("#sort-match");
  if (!btn) return;
  btn.addEventListener("click", () => {
    state.sortByMatch = !state.sortByMatch;
    btn.classList.toggle("on", state.sortByMatch);
    refreshJobs();
  });
}

function bindSponsorOnly(meta) {
  const btn = $("#sponsor-only");
  if (!btn) return;
  if (!meta.h1b_index || !meta.h1b_index.installed) {
    btn.title += ". Employer records need a one-time `python3 sponsors.py install`; until then only posting text counts.";
  }
  btn.addEventListener("click", () => {
    state.sponsorOnly = !state.sponsorOnly;
    btn.classList.toggle("on", state.sponsorOnly);
    refreshJobs();
  });
}

function bindUsToggle() {
  const btn = $("#us-toggle");
  if (!btn) return;
  btn.addEventListener("click", () => {
    state.usOnly = !state.usOnly;
    btn.classList.toggle("on", state.usOnly);
    refreshJobs();
  });
}

function bindSearch() {
  const input = $("#search");
  let t;
  input.addEventListener("input", () => {
    clearTimeout(t);
    t = setTimeout(() => { state.q = input.value; refreshJobs(); }, 250);
  });
}

function bindRefresh() {
  const btn = $("#refresh");
  if (!btn) return;
  btn.addEventListener("click", async () => {
    btn.disabled = true;
    btn.textContent = "Refreshing…";
    try {
      await fetchJSON("/api/refresh", { method: "POST" });
      await init(false);
    } catch (e) {
      alert("Refresh failed: " + e.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Refresh jobs";
    }
  });
}

/* ---- auto-apply approval modal ---- */
let profileCache = null;

async function showApplyModal(job) {
  if (!profileCache) {
    profileCache = await fetchJSON("/api/profile").catch(() => null);
  }
  const p = profileCache || {};
  const ready = p.first_name && p.last_name && p.email && p.resume_path;
  const aiNote = p.ai_answer_questions
    ? "AI-drafted answers to screening questions always pause for your review."
    : "Any custom questions it can't fill are left open for you.";
  const overlay = document.createElement("div");
  overlay.className = "modal-overlay";
  overlay.innerHTML = `
    <div class="modal">
      <h2>Approve auto-apply?</h2>
      <p class="m-job"><b>${esc(job.title)}</b> at <b>${esc(job.company)}</b></p>
      ${ready ? `
        <p class="m-info">The agent will open the application on this Mac and fill it from your profile.</p>
        <p class="m-info">Applying as <b>${esc(p.first_name)} ${esc(p.last_name)}</b> · ${esc(p.email)}<br>
           Resume: <code>${esc(p.resume_path)}</code></p>
        <label class="m-info" style="display:flex; gap:10px; align-items:flex-start; cursor:pointer">
          <input type="checkbox" id="one-submit" ${p.auto_submit ? "checked" : ""} style="width:auto; margin-top:3px">
          <span><b>Auto-submit this one</b> — press the final Submit for me if everything fills cleanly.
            Leave off to fill and stop for my review. ${aiNote}</span>
        </label>
        <p class="m-info m-dim">It never touches CAPTCHAs. This choice applies to this job only;
           set your default in <a href="/profile">Profile</a>.</p>
        <div class="m-actions">
          <button class="chip" data-act="cancel">Cancel</button>
          <button class="action" data-act="approve">Approve &amp; run</button>
        </div>` : `
        <p class="m-info">Your profile is incomplete — the agent needs at least your name, email and a
           resume file before it can apply. Fill it in on the <a href="/profile">Profile page</a>.</p>
        <div class="m-actions"><button class="chip" data-act="cancel">Close</button></div>`}
    </div>`;
  document.body.appendChild(overlay);
  overlay.addEventListener("click", async (e) => {
    const act = e.target.dataset && e.target.dataset.act;
    if (e.target === overlay || act === "cancel") return overlay.remove();
    if (act === "approve") {
      e.target.disabled = true;
      e.target.textContent = "Launching…";
      try {
        const oneSubmit = !!(overlay.querySelector("#one-submit") || {}).checked;
        const body = Object.assign({}, job, { auto_submit: oneSubmit });
        const r = await fetchJSON("/api/apply", { method: "POST", body: JSON.stringify(body) });
        overlay.querySelector(".modal").innerHTML = `
          <h2>Agent launched ⚡</h2>
          <p class="m-info">Mode: ${esc(r.mode)}.</p>
          <p class="m-info">A browser window is opening on your Mac. Track results under
             <a href="/profile">Profile → Auto-apply history</a>.</p>
          <div class="m-actions"><button class="chip" data-act="cancel">Done</button></div>`;
      } catch (err) {
        overlay.querySelector(".modal").innerHTML = `
          <h2>Couldn't launch</h2>
          <p class="m-info">${esc(err.message)} — most likely the profile is incomplete.
             Check the <a href="/profile">Profile page</a>.</p>
          <div class="m-actions"><button class="chip" data-act="cancel">Close</button></div>`;
      }
    }
  });
}

document.addEventListener("click", (e) => {
  const btn = e.target.closest && e.target.closest(".auto-apply");
  if (btn) {
    showApplyModal({ url: btn.dataset.url, title: btn.dataset.title, company: btn.dataset.company });
  }
});

document.addEventListener("click", async (e) => {
  const btn = e.target.closest && e.target.closest(".track-btn");
  if (!btn || btn.disabled) return;
  btn.disabled = true;
  try {
    await fetchJSON("/api/tracker", {
      method: "POST",
      body: JSON.stringify({
        url: btn.dataset.url, title: btn.dataset.title,
        company: btn.dataset.company, category: btn.dataset.category, stage: "saved",
      }),
    });
    btn.textContent = "✓ Saved";
    btn.classList.add("on");
  } catch (err) {
    btn.textContent = "Failed";
    btn.disabled = false;
  }
});

async function init(bind = true) {
  const meta = await fetchJSON("/api/meta");
  let metaText = meta.last_updated
    ? "Updated " + new Date(meta.last_updated).toLocaleString() : "";
  if (meta.next_run) {
    metaText += (metaText ? " · " : "") + "auto-refresh " +
      new Date(meta.next_run).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  }
  $("#last-updated").textContent = metaText;
  const sub = $("#hero-sub");
  if (sub) {
    const page = document.body.dataset.page;
    sub.textContent = page === "dashboard"
      ? `${meta.us_total} open US positions across ${meta.companies} companies — auto-refreshed four times a day.`
      : page === "new_positions"
        ? `${meta.total} tracked roles worldwide — pick one or more locations to narrow down.`
        : `${meta.total} roles grouped by posting age — freshest first.`;
  }
  renderTiles(meta);
  if (bind) {
    bindCategoryChips(meta);
    bindLocationPicker(meta);
    bindSortMatch();
    bindSponsorOnly(meta);
    bindUsToggle();
    bindSearch();
    bindRefresh();
  }
  await refreshJobs();
}

init();

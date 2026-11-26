// Results pages (admin + reveal):
//  - dot plot of every voter's score per festival; click a dot to follow a voter
//  - ballot table: highlight a festival, filter by a distribution segment, search
(() => {
  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => [...document.querySelectorAll(sel)];
  const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;

  // ---------- shared state ----------
  let hl = null;        // highlighted festival id (string)
  let filter = null;    // {fid, key} from a distribution segment
  let voter = null;     // selected voter name

  // ---------- dot plot ----------
  const plot = document.getElementById("dotplot");
  const D = typeof DOTS !== "undefined" ? DOTS : [];
  const GAP = 11;        // vertical px between stacked dots

  // Diverging color for a score: red (low) → gray (middle) → blue (high).
  const colorFor = (s) => {
    const pct = Math.round(Math.abs(s - 0.5) * 200);
    return `color-mix(in oklab, ${s >= 0.5 ? "#2166ac" : "#b2182b"} ${pct}%, #8e8b84)`;
  };

  function drawPlot() {
    if (!plot || !D.length) return;
    // Stack dots that share (nearly) the same score: 0, -1, +1, -2, +2 …
    let maxStack = 1;
    const placed = D.map((f) => {
      const bins = {};
      return f.pts.map((p) => {
        const b = Math.round(p.s * 40);
        const k = (bins[b] = (bins[b] || 0) + 1) - 1;
        maxStack = Math.max(maxStack, bins[b]);
        return { ...p, off: (k % 2 ? 1 : -1) * Math.ceil(k / 2) };
      });
    });
    const H = Math.max(34, maxStack * GAP + 14);
    const rows = D.map((f, i) => {
      const dots = placed[i].map((p) => {
        const cg = p.l === "can't go";
        return `<span class="dp-dot${cg ? " dp-x" : ""}" role="button" tabindex="0"
          data-v="${encodeURIComponent(p.v)}" data-i="${i}"
          style="left:${(p.s * 100).toFixed(2)}%;top:calc(50% + ${p.off * GAP}px);${cg ? "" : `background:${colorFor(p.s)}`}"
          >${cg ? "✕" : ""}</span>`;
      }).join("");
      return `<div class="dp-row">
        <div class="dp-name"><span class="dist-rank">${f.rank}</span>${f.flag} ${esc(f.name)}</div>
        <div class="dp-track" style="height:${H}px">
          <span class="dp-mid"></span>
          <span class="dp-adj" style="left:${(f.adj * 100).toFixed(2)}%" title="final score ${f.adj.toFixed(3)}"></span>
          ${dots}
        </div></div>`;
    }).join("");
    plot.innerHTML = rows +
      `<div class="dp-row dp-axis" aria-hidden="true"><div></div><div class="dp-track">
        <span style="left:0">0</span><span style="left:50%">0.5</span><span style="left:100%">1</span>
      </div></div>`;
    plot.querySelectorAll(".dp-dot").forEach((el) => { el._v = decodeURIComponent(el.dataset.v); });
  }

  function esc(s) {
    return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;",
      '"': "&quot;", "'": "&#39;" }[c]));
  }

  // tooltip (textContent only)
  const tip = document.createElement("div");
  tip.className = "dist-tip";
  tip.hidden = true;
  document.body.appendChild(tip);
  function showTip(dot) {
    const f = D[+dot.dataset.i];
    const p = f.pts.find((q) => q.v === dot._v);
    tip.textContent = "";
    const b = document.createElement("strong");
    b.textContent = p.v;
    tip.append(b, ` · ${f.short}: ${p.l === "can't go" ? "can't go" : p.l + " place"}, score ${p.s.toFixed(2)}`);
    tip.hidden = false;
    const r = dot.getBoundingClientRect(), pad = 8;
    tip.style.left = Math.min(Math.max(pad, r.left + r.width / 2 - tip.offsetWidth / 2),
                              window.innerWidth - tip.offsetWidth - pad) + "px";
    tip.style.top = Math.max(pad, r.top - tip.offsetHeight - 8) + "px";
  }
  const hideTip = () => { tip.hidden = true; };

  // ---------- ballot table ----------
  const table = $(".ballot-table");
  const trs = table ? [...table.tBodies[0].rows].filter((r) => r.dataset.voter) : [];
  trs.forEach((r) => { r._code = JSON.parse(r.dataset.code || "{}"); });
  const search = document.getElementById("ballot-search");
  const filterLine = document.getElementById("ballot-filter");
  const count = document.getElementById("ballot-count");
  const ballotsSec = document.getElementById("ballots");
  const voterLine = document.getElementById("voter-line");
  const labelOf = (fid) => $(`.fest-pill[data-fid="${fid}"]`)?.dataset.label || "";

  function matches(r) {
    const q = search ? search.value.trim().toLowerCase() : "";
    if (q && !r.dataset.voter.includes(q)) return false;
    if (!filter) return true;
    const c = r._code[filter.fid];
    return filter.key === "un" ? c === undefined : c === filter.key;
  }

  // ---------- render all state ----------
  function apply() {
    let shown = 0;
    trs.forEach((r) => {
      const ok = matches(r);
      r.hidden = !ok; shown += ok;
      r.classList.toggle("row-sel", r.dataset.name === voter);
    });
    if (table) table.classList.toggle("has-hl", hl !== null);
    $$(".bf").forEach((el) => el.classList.toggle("hl", el.dataset.fid === hl));
    $$(".fest-pill").forEach((el) => {
      const on = el.dataset.fid === hl;
      el.classList.toggle("active", on);
      el.setAttribute("aria-pressed", on);
    });
    $$(".dist-bar .seg").forEach((el) =>
      el.classList.toggle("sel", !!filter && el.dataset.fid === filter.fid &&
                                 el.dataset.key === filter.key));
    if (filterLine) {
      if (filter) {
        const n = trs.filter((r) => !r.hidden).length;
        const what = filter.key.startsWith("p")
          ? `put ${labelOf(filter.fid)} at #${filter.key.slice(1)}`
          : `${filter.key === "cg" ? "can't go to" : "didn't rank"} ${labelOf(filter.fid)}`;
        filterLine.firstElementChild.textContent = `${plural(n, "voter")} ${what}.`;
      }
      filterLine.classList.toggle("hidden", !filter);
    }
    if (count) count.textContent = `Showing ${shown} of ${plural(trs.length, "ballot")}.`;

    // dot plot: selected voter
    if (plot) {
      plot.classList.toggle("has-sel", voter !== null);
      plot.querySelectorAll(".dp-dot").forEach((el) =>
        el.classList.toggle("sel", el._v === voter));
      $$(".voter-pick").forEach((el) => el.classList.toggle("active", el.dataset.voter === voter));
      if (voterLine) {
        if (voter) {
          const parts = D.map((f) => {
            const p = f.pts.find((q) => q.v === voter);
            return p ? { f, p } : null;
          }).filter(Boolean);
          const ranked = parts.filter((x) => x.p.l !== "can't go")
            .sort((a, b) => a.p.l.localeCompare(b.p.l, undefined, { numeric: true }))
            .map((x) => `${x.p.l} ${x.f.short}`);
          const cg = parts.filter((x) => x.p.l === "can't go").map((x) => x.f.short);
          voterLine.firstElementChild.textContent = `${voter}: ` +
            [ranked.join(" · "), cg.length ? `can't go: ${cg.join(", ")}` : ""]
              .filter(Boolean).join(" · ") || `${voter}: no ballot`;
        }
        voterLine.classList.toggle("hidden", !voter);
      }
    }
  }

  function pickVoter(name, scroll) {
    voter = voter === name ? null : name;
    apply();
    if (voter && scroll && plot) {
      const r = plot.getBoundingClientRect();
      if (r.bottom < 0 || r.top > window.innerHeight)
        document.getElementById("scores").scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }

  // ---------- events ----------
  document.addEventListener("click", (e) => {
    const dot = e.target.closest(".dp-dot");
    if (dot) { pickVoter(dot._v, false); showTip(dot); return; }
    const vp = e.target.closest(".voter-pick");
    if (vp) { pickVoter(vp.dataset.voter, true); return; }
    const seg = e.target.closest(".dist-bar .seg");
    if (seg) {
      const same = filter && filter.fid === seg.dataset.fid && filter.key === seg.dataset.key;
      filter = same ? null : { fid: seg.dataset.fid, key: seg.dataset.key };
      hl = same ? null : seg.dataset.fid;
      apply();
      if (!same && ballotsSec && ballotsSec.getBoundingClientRect().top > window.innerHeight * 0.6)
        ballotsSec.scrollIntoView({ behavior: "smooth", block: "start" });
      return;
    }
    const pick = e.target.closest(".fest-pick");
    if (pick) { hl = hl === pick.dataset.fid ? null : pick.dataset.fid; apply(); return; }
    hideTip();
  });
  document.addEventListener("pointerover", (e) => {
    const dot = e.target.closest(".dp-dot");
    if (dot) showTip(dot);
  });
  document.addEventListener("pointerout", (e) => { if (e.target.closest(".dp-dot")) hideTip(); });
  document.addEventListener("focusin", (e) => {
    if (e.target.matches(".dp-dot")) showTip(e.target); else hideTip();
  });
  window.addEventListener("scroll", hideTip, { passive: true });
  document.addEventListener("keydown", (e) => {
    if ((e.key === "Enter" || e.key === " ") && e.target.matches(".dist-bar .seg, .dp-dot")) {
      e.preventDefault(); e.target.click();
    }
    if (e.key === "Escape") { filter = null; hl = null; voter = null; hideTip(); apply(); }
  });
  document.getElementById("ballot-clear")?.addEventListener("click", () => { filter = null; apply(); });
  document.getElementById("voter-clear")?.addEventListener("click", () => { voter = null; apply(); });
  search?.addEventListener("input", apply);

  drawPlot();
  apply();
})();

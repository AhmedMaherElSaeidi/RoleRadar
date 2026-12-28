"use strict";
/*
 * RoleRadar UI: talks to this server's own /v1 API. No build step, no dependencies.
 * Everything that comes from a job posting is untrusted, so it is only ever written with
 * textContent / setAttribute (never innerHTML), and links are only followed when they are http(s).
 */
(() => {
  // ---------- tiny helpers ----------
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

  /** h("div", { class: "x", onclick }, "text", childNode) */
  function h(tag, props = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
      if (value === false || value == null) continue;
      if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
      else if (key === "text") node.textContent = value;
      else node.setAttribute(key, value === true ? "" : value);
    }
    for (const child of children.flat()) {
      if (child == null || child === false) continue;
      node.append(child.nodeType ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  const storage = {
    get(area, key) { try { return area.getItem(key); } catch { return null; } },
    set(area, key, value) { try { area.setItem(key, value); } catch { /* private mode: ignore */ } },
    remove(area, key) { try { area.removeItem(key); } catch { /* ignore */ } },
  };

  const KEY_NAME = "roleradar.key";
  const HISTORY_NAME = "roleradar.history";
  const THEME_NAME = "roleradar.theme";
  const FINISHED = new Set(["succeeded", "partial", "failed", "cancelled"]);
  const STATUS_TEXT = { idle: "Idle", queued: "Queued", running: "Searching", succeeded: "Done", partial: "Done, with problems", failed: "Failed", cancelled: "Cancelled" };
  const MAX_BLIPS = 120;
  const BLOCK_HELP =
    "A site refused or throttled the agent. That is the site protecting itself, not a fault in your search, and the agent " +
    "now leaves that site alone for a couple of minutes by itself. It helps to wait a few minutes, search fewer queries at " +
    "once, turn off “Open every posting”, and use the other sources meanwhile. “Check sources” (in the Agent box) shows which " +
    "sites answer right now.";

  const state = {
    key: "",
    authless: false,
    sources: [],
    pacing: 1.25, // seconds between two requests to one site (the agent tells us its real value)
    checks: {}, // result of "Check sources", by source name
    run: null, // { id, info, jobs, offset, newIds, polling, token }
    view: { text: "", source: "all", sort: "arrival", page: 1, pageSize: 25 },
  };

  // ---------- API ----------
  class ApiError extends Error {
    constructor(status, message) { super(message); this.status = status; }
  }

  async function readError(res) {
    try {
      const data = await res.json();
      if (Array.isArray(data.detail)) {
        return data.detail.map((d) => `${(d.loc || []).filter((p) => p !== "body").join(".")}: ${d.msg}`).join("; ");
      }
      if (data.detail) return String(data.detail);
    } catch { /* not JSON */ }
    return `The agent answered HTTP ${res.status}.`;
  }

  async function api(path, { method = "GET", body } = {}) {
    const headers = { Accept: "application/json" };
    if (state.key) headers.Authorization = `Bearer ${state.key}`;
    if (body !== undefined) headers["Content-Type"] = "application/json";
    let res;
    try {
      res = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body), cache: "no-store" });
    } catch {
      throw new ApiError(0, "Can't reach the agent. Check that it is running.");
    }
    if (!res.ok) throw new ApiError(res.status, await readError(res));
    return res.json();
  }

  // ---------- small UI utilities ----------
  let toastTimer = 0;
  function toast(message) {
    const el = $("#toast");
    el.textContent = message;
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.hidden = true; }, 3500);
  }

  function showNote(el, message) {
    el.textContent = message || "";
    el.hidden = !message;
  }

  const safeUrl = (value) => {
    try {
      const url = new URL(String(value), location.href);
      return url.protocol === "http:" || url.protocol === "https:" ? url.href : "";
    } catch { return ""; }
  };

  function formatClock(ms) {
    const total = Math.max(0, Math.round(ms / 1000));
    return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
  }

  const relative = new Intl.RelativeTimeFormat("en", { numeric: "auto" });
  function ago(ms) {
    const diff = ms - Date.now();
    const units = [["day", 86400000], ["hour", 3600000], ["minute", 60000]];
    for (const [unit, size] of units) if (Math.abs(diff) >= size) return relative.format(Math.round(diff / size), unit);
    return "just now";
  }

  /** "2026-12-20" or a full ISO datetime -> milliseconds, or NaN when the text is not a date. */
  const whenOf = (text) => (/^\d{4}-\d{2}-\d{2}/.test(text || "") ? Date.parse(text) : NaN);

  // ---------- theme ----------
  function applyTheme(mode) {
    const root = document.documentElement;
    if (mode === "light" || mode === "dark") root.setAttribute("data-theme", mode);
    else root.removeAttribute("data-theme");
    $("#theme-btn").textContent = mode[0].toUpperCase() + mode.slice(1);
    $("#theme-btn").setAttribute("aria-label", `Colour theme: ${mode}. Click to change.`);
  }
  function initTheme() {
    let mode = storage.get(localStorage, THEME_NAME) || "auto";
    applyTheme(mode);
    $("#theme-btn").addEventListener("click", () => {
      mode = mode === "auto" ? "light" : mode === "light" ? "dark" : "auto";
      storage.set(localStorage, THEME_NAME, mode);
      applyTheme(mode);
    });
  }

  // ---------- connection ----------
  function setConnected(on, label) {
    const chip = $("#conn-chip");
    chip.dataset.state = on === true ? "ok" : on === false ? "bad" : "off";
    chip.textContent = label;
  }

  function showGate(message) {
    stopPolling();
    $("#app").hidden = true;
    $("#gate").hidden = false;
    $("#disconnect-btn").hidden = true;
    setConnected(message ? false : null, "Not connected"); // red only when something went wrong
    showNote($("#connect-msg"), message);
    $("#key-input").focus();
    $("#key-input").select(); // after a rejected key, typing replaces it
  }

  async function enterApp() {
    $("#gate").hidden = true;
    $("#app").hidden = false;
    $("#disconnect-btn").hidden = state.authless;
    setConnected(true, "Connected");
    $("#conn-chip").title = state.authless ? "This agent does not require an API key" : "";
    renderSources();
    renderHistory();
    updatePreview();
    refreshAgent();
  }

  /** Tries the current key. Resolves true when the agent accepts it. */
  async function connect() {
    try {
      state.sources = await api("/v1/sources");
      state.authless = !state.key;
      return true;
    } catch (error) {
      if (error.status === 401) {
        const hadKey = Boolean(state.key);
        storage.remove(localStorage, KEY_NAME);
        storage.remove(sessionStorage, KEY_NAME);
        state.key = "";
        showGate(hadKey ? "The agent rejected that key." : "");
      } else {
        showGate(error.message);
      }
      return false;
    }
  }

  async function boot() {
    initTheme();
    bindStatic();
    state.key = storage.get(localStorage, KEY_NAME) || storage.get(sessionStorage, KEY_NAME) || "";
    if (await connect()) await enterApp();
  }

  function bindStatic() {
    $("#connect-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      const key = $("#key-input").value.trim();
      if (!key) return;
      const button = $("#connect-btn");
      button.disabled = true;
      state.key = key;
      if (await connect()) {
        const remember = $("#remember").checked;
        storage.remove(remember ? sessionStorage : localStorage, KEY_NAME);
        storage.set(remember ? localStorage : sessionStorage, KEY_NAME, key);
        $("#key-input").value = "";
        await enterApp();
      }
      button.disabled = false;
    });

    $("#disconnect-btn").addEventListener("click", () => {
      storage.remove(localStorage, KEY_NAME);
      storage.remove(sessionStorage, KEY_NAME);
      state.key = "";
      state.run = null;
      resetRunView();
      showGate("");
    });

    $("#add-query").addEventListener("click", () => addQuery());
    $("#search-form").addEventListener("submit", onSubmit);
    $("#search-form").addEventListener("input", updatePreview);
    $("#work-types").addEventListener("click", (event) => {
      const pick = event.target.closest(".pick");
      if (!pick) return;
      pick.setAttribute("aria-pressed", pick.getAttribute("aria-pressed") === "true" ? "false" : "true");
      updatePreview();
    });
    $("#copy-preview").addEventListener("click", copyPreview);
    $("#cancel-btn").addEventListener("click", cancelRun);
    $("#edit-btn").addEventListener("click", () => { if (state.run) fillForm(state.run.info.request); });
    $("#refresh-agent").addEventListener("click", refreshAgent);
    $("#check-sources").addEventListener("click", checkSources);
    $("#dl-json").addEventListener("click", downloadJson);
    $("#dl-csv").addEventListener("click", downloadCsv);

    $("#filter-text").addEventListener("input", (e) => { state.view.text = e.target.value; state.view.page = 1; renderResults(); });
    $("#filter-source").addEventListener("change", (e) => { state.view.source = e.target.value; state.view.page = 1; renderResults(); });
    $("#sort").addEventListener("change", (e) => { state.view.sort = e.target.value; state.view.page = 1; renderResults(); });
    $("#page-size").addEventListener("change", (e) => { state.view.pageSize = Number(e.target.value); state.view.page = 1; renderResults(); });

    document.addEventListener("visibilitychange", () => { if (!document.hidden && state.run?.polling) pollNow(); });
  }

  // ---------- search form ----------
  function addQuery(values = {}) {
    const list = $("#query-list");
    if (list.children.length >= 20) { toast("A search can hold up to 20 queries."); return; }
    const row = $("#tpl-query").content.firstElementChild.cloneNode(true);
    $(".q-keywords", row).value = values.keywords || "";
    $(".q-location", row).value = values.location || "";
    $(".q-remove", row).addEventListener("click", () => {
      if (list.children.length > 1) row.remove();
      else { $(".q-keywords", row).value = ""; $(".q-location", row).value = ""; }
      updatePreview();
    });
    list.append(row);
    updatePreview();
  }

  function renderSources() {
    const box = $("#source-list");
    box.replaceChildren();
    for (const source of state.sources) {
      const input = h("input", { type: "checkbox", value: source.name, checked: true });
      box.append(h("label", { class: "source" }, input, h("span", {}, h("b", { text: source.label }), h("small", { text: source.notes || "" }))));
    }
    if (!$("#query-list").children.length) addQuery();
  }

  function selectedSources() {
    return $$("#source-list input:checked").map((i) => i.value);
  }

  /** The exact request body the form describes (only fields that differ from the API defaults are included). */
  function buildRequest() {
    const queries = $$("#query-list .query")
      .map((row) => ({ keywords: $(".q-keywords", row).value.trim(), location: $(".q-location", row).value.trim() }))
      .filter((q) => q.keywords)
      .map((q) => (q.location ? q : { keywords: q.keywords }));
    const body = { queries };
    const sources = selectedSources();
    if (sources.length && sources.length < state.sources.length) body.sources = sources;
    const within = $("#posted-within").value;
    if (within) body.postedWithinSeconds = Number(within);
    body.limitPerQuery = $("#limit").value.trim() === "" ? NaN : Number($("#limit").value);
    const types = $$("#work-types .pick[aria-pressed='true']").map((b) => b.dataset.value);
    if (types.length) body.workTypes = types;
    body.fetchDetails = $("#fetch-details").checked;
    return body;
  }

  function validate(body) {
    if (!body.queries.length) return "Add at least one keyword to search for.";
    if (!selectedSources().length) return "Pick at least one source.";
    if (!(Number.isInteger(body.limitPerQuery) && body.limitPerQuery >= 1 && body.limitPerQuery <= 1000)) return "Jobs per query must be between 1 and 1000.";
    return "";
  }

  function updatePreview() {
    if ($("#app").hidden) return;
    const body = buildRequest();
    const sources = body.sources?.length || selectedSources().length || 0;
    const ceiling = body.queries.length * sources * body.limitPerQuery;
    $("#limit-hint").textContent = ceiling
      ? `At most ${ceiling.toLocaleString()} jobs (${body.queries.length} ${body.queries.length === 1 ? "query" : "queries"} × ${sources} ${sources === 1 ? "source" : "sources"} × ${body.limitPerQuery}). The agent also caps one search at its own limit.`
      : "";
    renderEstimate(body);
    $("#api-preview").textContent =
      `curl -X POST ${location.origin}/v1/searches \\\n` +
      `  -H "Authorization: Bearer $ROLERADAR_KEY" \\\n` +
      `  -H "Content-Type: application/json" \\\n` +
      `  -d '${JSON.stringify(body, null, 2).replace(/'/g, "'\\''")}'`;
  }

  const LINKEDIN_PAGE = 10; // postings on one LinkedIn results page

  function duration(seconds) {
    if (seconds < 90) return `${Math.max(1, Math.round(seconds))} seconds`;
    const minutes = Math.round(seconds / 60);
    return minutes < 90 ? `${minutes} minutes` : `${(minutes / 60).toFixed(1)} hours`;
  }

  /**
   * How long LinkedIn will take. The agent sends one request at a time to a site, a few seconds apart on purpose,
   * and different sites run side by side, so LinkedIn (the one that opens every posting) decides how long a search takes.
   */
  function renderEstimate(body) {
    const hint = $("#eta-hint");
    const chosen = body.sources || state.sources.map((s) => s.name);
    const valid = body.queries.length && Number.isInteger(body.limitPerQuery) && body.limitPerQuery >= 1;
    if (!chosen.includes("linkedin") || !valid || state.pacing < 0.2) { hint.hidden = true; return; }
    const lists = Math.ceil(body.limitPerQuery / LINKEDIN_PAGE);
    const full = body.queries.length * (lists + (body.fetchDetails ? body.limitPerQuery : 0)) * state.pacing;
    const quick = body.queries.length * lists * state.pacing;
    hint.hidden = false;
    hint.textContent = body.fetchDetails
      ? `LinkedIn: up to about ${duration(full)}, because every posting is opened one at a time. Without descriptions: about ${duration(quick)}. Postings already cached are skipped.`
      : `LinkedIn: about ${duration(quick)} (results lists only, no descriptions).`;
  }

  async function copyPreview() {
    const text = $("#api-preview").textContent;
    try {
      await navigator.clipboard.writeText(text);
      toast("Copied. Replace $ROLERADAR_KEY with your key.");
    } catch {
      const range = document.createRange();
      range.selectNodeContents($("#api-preview"));
      getSelection().removeAllRanges();
      getSelection().addRange(range);
      toast("Select and copy the text (clipboard is not available here).");
    }
  }

  function fillForm(request) {
    const list = $("#query-list");
    list.replaceChildren();
    for (const q of request.queries) addQuery(q);
    const wanted = request.sources?.length ? request.sources : state.sources.map((s) => s.name);
    for (const input of $$("#source-list input")) input.checked = wanted.includes(input.value);
    $("#posted-within").value = request.postedWithinSeconds ? String(request.postedWithinSeconds) : "";
    if ($("#posted-within").selectedIndex === -1) $("#posted-within").value = ""; // a window the menu does not offer
    $("#limit").value = request.limitPerQuery ?? 50;
    for (const pick of $$("#work-types .pick")) pick.setAttribute("aria-pressed", String((request.workTypes || []).includes(pick.dataset.value)));
    $("#fetch-details").checked = request.fetchDetails !== false;
    updatePreview();
    $("#h-search").scrollIntoView({ block: "nearest" });
    toast("Search loaded into the form.");
  }

  async function onSubmit(event) {
    event.preventDefault();
    const body = buildRequest();
    const problem = validate(body);
    showNote($("#form-msg"), problem);
    if (problem) return;
    const button = $("#start-btn");
    button.disabled = true;
    try {
      const info = await api("/v1/searches", { method: "POST", body });
      beginRun(info);
      saveHistory(info);
    } catch (error) {
      if (error.status === 401) showGate("Your key was rejected. Connect again.");
      else showNote($("#form-msg"), error.message);
    } finally {
      button.disabled = false;
    }
  }

  // ---------- run lifecycle ----------
  function resetRunView() {
    stopPolling();
    $("#radar").replaceChildren();
    $("#radar").dataset.running = "false";
    $("#run-card").dataset.status = "idle";
    setStatus("idle");
    $("#run-message").textContent = "Start a search and the jobs appear here as the agent finds them.";
    $("#run-figures").hidden = true;
    $("#progress").replaceChildren();
    $("#run-errors").hidden = true;
    $("#run-hint").hidden = true;
    $("#run-actions").hidden = true;
    $("#results-card").hidden = true;
  }

  function beginRun(info) {
    stopPolling();
    state.run = { id: info.id, info, jobs: [], offset: 0, newIds: new Set(), polling: true, failures: 0, blips: 0, timer: 0, tick: 0 };
    state.view = { ...state.view, text: "", source: "all", page: 1 };
    $("#filter-text").value = "";
    $("#radar").replaceChildren();
    $("#results-card").hidden = false;
    renderRun();
    renderResults();
    startTicking();
    pollNow();
    renderHistory();
    // on a phone the form fills the screen, so bring the new search into view
    if (matchMedia("(max-width: 960px)").matches) $("#run-card").scrollIntoView({ block: "start", behavior: "smooth" });
  }

  function stopPolling() {
    if (state.run) { state.run.polling = false; clearTimeout(state.run.timer); clearInterval(state.run.tick); }
  }

  function startTicking() {
    clearInterval(state.run.tick);
    state.run.tick = setInterval(renderClock, 1000);
  }

  function pollNow() {
    const run = state.run;
    if (!run || !run.polling) return;
    clearTimeout(run.timer);
    poll(run);
  }

  async function poll(run) {
    if (run.busy) return; // one cycle at a time (a tab switch can ask for an early one)
    run.busy = true;
    let again = true;
    try {
      let last;
      // read every page that is ready (a page holds up to 500 jobs)
      do {
        last = await api(`/v1/searches/${run.id}/jobs?offset=${run.offset}&limit=500`);
        if (state.run !== run) return;
        run.newIds = new Set();
        for (const job of last.items) { run.jobs.push(job); run.newIds.add(job.id); }
        run.offset += last.count;
      } while (last.count === 500);
      run.info = await api(`/v1/searches/${run.id}`);
      if (state.run !== run) return;
      run.failures = 0;
      renderRun();
      renderResults();
      if (last.done && FINISHED.has(run.info.status)) {
        again = false;
        finishRun(run);
      }
    } catch (error) {
      if (state.run !== run) return;
      if (error.status === 401) { again = false; showGate("Your key was rejected. Connect again."); }
      else if (error.status === 404) {
        again = false;
        stopPolling();
        $("#run-message").textContent = "The agent no longer has this search. Results are kept for about an hour after a search finishes.";
        forgetHistory(run.id);
      } else {
        run.failures += 1;
        if (run.failures >= 5) {
          again = false;
          stopPolling();
          $("#run-message").textContent = `Lost contact with the agent: ${error.message}`;
        }
      }
    } finally {
      run.busy = false;
    }
    if (again && run.polling && state.run === run) {
      run.timer = setTimeout(() => poll(run), document.hidden ? 4000 : 1000 * Math.min(4, 1 + run.failures));
    }
  }

  function finishRun(run) {
    stopPolling();
    renderRun();
    renderClock();
    updateHistoryEntry(run.info);
    refreshAgent();
  }

  async function cancelRun() {
    const run = state.run;
    if (!run) return;
    $("#cancel-btn").disabled = true;
    try {
      run.info = await api(`/v1/searches/${run.id}`, { method: "DELETE" });
      $("#run-message").textContent = "Stopping. Jobs found so far are kept.";
      pollNow();
    } catch (error) {
      toast(error.message);
      $("#cancel-btn").disabled = false;
    }
  }

  async function openFromHistory(id) {
    stopPolling();
    try {
      const info = await api(`/v1/searches/${id}`);
      beginRun(info);
    } catch (error) {
      if (error.status === 404) { forgetHistory(id); toast("That search has expired on the agent."); }
      else if (error.status === 401) showGate("Your key was rejected. Connect again.");
      else toast(error.message);
    }
  }

  // ---------- rendering: run ----------
  function setStatus(status) {
    const el = $("#run-status");
    el.dataset.status = status;
    el.textContent = STATUS_TEXT[status] || status;
  }

  function summary(info) {
    const n = info.jobCount;
    const jobs = `${n} ${n === 1 ? "job" : "jobs"}`;
    switch (info.status) {
      case "queued": return "Waiting for a free slot. The agent runs a few searches at a time.";
      case "running": return n ? `Found ${jobs} so far. More are on the way.` : "Looking. The first jobs show up in a moment.";
      case "succeeded": return n ? `Finished: ${jobs} found, every source answered.` : "Finished, but nothing matched. Try other keywords, a wider place or a longer time window.";
      case "partial": return `Finished with ${jobs}, but at least one source failed or was blocked, so the list may be incomplete.`;
      case "failed": return "Nothing found. Every source failed or was blocked. See the errors below.";
      case "cancelled": return `Stopped. ${jobs} found before it was cancelled.`;
      default: return "";
    }
  }

  function renderRun() {
    const run = state.run;
    if (!run) return;
    const { info } = run;
    const live = info.status === "queued" || info.status === "running";
    $("#run-card").dataset.status = info.status;
    setStatus(info.status);
    $("#run-message").textContent = summary(info);
    $("#radar").dataset.running = String(live);
    $("#run-figures").hidden = false;
    $("#fig-jobs").textContent = info.jobCount.toLocaleString();
    $("#fig-id").textContent = info.id;
    renderClock();

    const list = $("#progress");
    list.replaceChildren();
    for (const [name, p] of Object.entries(info.progress)) {
      const label = state.sources.find((s) => s.name === name)?.label || name;
      const share = p.queriesTotal ? Math.round((p.queriesDone / p.queriesTotal) * 100) : 0;
      const bar = h("div", { class: "bar" }, h("i", {}));
      bar.firstElementChild.style.setProperty("--w", `${p.status === "done" ? 100 : share}%`);
      list.append(h("li", { "data-status": p.status },
        h("div", { class: "line" }, h("span", { class: "name", text: label }), h("span", { class: "muted mono", text: `${p.status} · ${p.queriesDone}/${p.queriesTotal} queries · ${p.jobs} jobs` })),
        bar));
    }

    const errors = $("#run-errors");
    errors.replaceChildren(...info.errors.map((e) => h("li", {}, h("b", { text: e.source }), e.query ? ` (${e.query})` : "", ": ", e.message)));
    errors.hidden = !info.errors.length;
    const blocked = info.errors.some((e) => /^blocked/i.test(e.message));
    $("#run-hint").textContent = blocked ? BLOCK_HELP : "";
    $("#run-hint").hidden = !blocked;

    $("#run-actions").hidden = false;
    $("#cancel-btn").hidden = !live;
    $("#cancel-btn").disabled = false;
    addBlips(run, live);
  }

  function renderClock() {
    const run = state.run;
    if (!run) return;
    const { info } = run;
    const start = Date.parse(info.startedAt || info.createdAt);
    const end = info.finishedAt ? Date.parse(info.finishedAt) : Date.now();
    $("#fig-time").textContent = formatClock(end - start);
  }

  function hash(text) {
    let x = 2166136261;
    for (let i = 0; i < text.length; i++) { x ^= text.charCodeAt(i); x = Math.imul(x, 16777619); }
    return x >>> 0;
  }

  /** One dot on the radar per job found, at a stable place derived from its id. */
  function addBlips(run, live) {
    const radar = $("#radar");
    while (run.blips < Math.min(run.jobs.length, MAX_BLIPS)) {
      const job = run.jobs[run.blips++];
      const seed = hash(job.id);
      const angle = ((seed % 3600) / 3600) * Math.PI * 2;
      const radius = Math.sqrt(((seed >>> 12) % 1000) / 1000) * 0.88;
      const dot = h("span", { class: live ? "blip fresh" : "blip" });
      dot.style.setProperty("--x", `${50 + Math.cos(angle) * radius * 50}%`);
      dot.style.setProperty("--y", `${50 + Math.sin(angle) * radius * 50}%`);
      radar.append(dot);
    }
  }

  // ---------- rendering: results ----------
  function visibleJobs() {
    const run = state.run;
    if (!run) return [];
    const { text, source, sort } = state.view;
    const words = text.toLowerCase().split(/\s+/).filter(Boolean);
    let jobs = run.jobs.filter((job) => {
      if (source !== "all" && job.source !== source) return false;
      if (!words.length) return true;
      const hay = `${job.title} ${job.companyName} ${job.location} ${job.descriptionText}`.toLowerCase();
      return words.every((w) => hay.includes(w));
    });
    if (sort !== "arrival") {
      const when = (j) => { const t = whenOf(j.postedAt); return Number.isNaN(t) ? -Infinity : t; };
      const text2 = (a, b) => a.localeCompare(b, undefined, { sensitivity: "base" });
      const cmp = { newest: (a, b) => when(b) - when(a), company: (a, b) => text2(a.companyName, b.companyName), title: (a, b) => text2(a.title, b.title) }[sort];
      jobs = jobs.map((job, i) => ({ job, i })).sort((a, b) => cmp(a.job, b.job) || a.i - b.i).map((x) => x.job);
    }
    return jobs;
  }

  function renderSourceFilter() {
    const select = $("#filter-source");
    const present = [...new Set(state.run.jobs.map((j) => j.source))];
    const signature = present.join("|");
    if (select.dataset.sig !== signature) {
      select.dataset.sig = signature;
      select.replaceChildren(h("option", { value: "all", text: "All sources" }), ...present.map((name) => h("option", { value: name, text: state.sources.find((s) => s.name === name)?.label || name })));
    }
    select.value = present.includes(state.view.source) ? state.view.source : "all";
    if (select.value === "all") state.view.source = "all";
  }

  function jobCard(job, fresh) {
    const link = safeUrl(job.link);
    const title = link
      ? h("a", { href: link, target: "_blank", rel: "noopener noreferrer", text: job.title })
      : h("span", { text: job.title });
    const label = state.sources.find((s) => s.name === job.source)?.label || job.source;
    const when = whenOf(job.postedAt);
    const meta = [
      job.companyName && h("span", { text: job.companyName }),
      job.location && h("span", { text: job.location }),
      job.postedAt && h("span", { title: job.postedAt, text: Number.isNaN(when) ? job.postedAt : ago(when) }),
    ];
    const tags = [job.employmentType, job.seniorityLevel, job.applicantsCount && `${job.applicantsCount} ${job.applicantsCount === "1" ? "applicant" : "applicants"}`].filter(Boolean);
    const card = h("li", { class: fresh ? "job is-new" : "job" },
      h("div", { class: "job-top" }, h("div", { class: "job-title" }, title), h("span", { class: "badge", text: label })),
      h("div", { class: "job-meta" }, meta),
      tags.length ? h("div", { class: "tags" }, tags.map((t) => h("span", { class: "tag", text: t }))) : null);
    if (job.descriptionText) {
      const details = h("details", {}, h("summary", { text: "Description" }));
      details.addEventListener("toggle", () => {
        if (details.open && !details.querySelector(".desc")) details.append(h("pre", { class: "desc", text: job.descriptionText }));
      });
      card.append(details);
    }
    return card;
  }

  function renderPager(info) {
    const pager = $("#pager");
    pager.replaceChildren();
    if (info.pageCount <= 1) return;
    const go = (n) => { state.view.page = n; renderResults(); $("#results-card").scrollIntoView({ block: "start" }); };
    pager.append(h("button", { type: "button", text: "Previous", disabled: info.page === 1, onclick: () => go(info.page - 1) }));
    const pages = [...new Set([1, info.page - 1, info.page, info.page + 1, info.pageCount])].filter((n) => n >= 1 && n <= info.pageCount).sort((a, b) => a - b);
    pages.forEach((n, i) => {
      if (i > 0 && n - pages[i - 1] > 1) pager.append(h("span", { class: "gap", text: "…" }));
      pager.append(h("button", { type: "button", text: n, "aria-label": `Page ${n}`, "aria-current": n === info.page ? "page" : null, onclick: () => go(n) }));
    });
    pager.append(h("button", { type: "button", text: "Next", disabled: info.page === info.pageCount, onclick: () => go(info.page + 1) }));
  }

  function renderResults() {
    const run = state.run;
    if (!run) return;
    renderSourceFilter();
    const all = visibleJobs();
    const { pageSize } = state.view;
    const pageCount = Math.max(1, Math.ceil(all.length / pageSize));
    const page = Math.min(Math.max(1, state.view.page), pageCount);
    state.view.page = page;
    const start = (page - 1) * pageSize;
    const slice = all.slice(start, start + pageSize);

    const filtered = all.length !== run.jobs.length;
    $("#results-count").textContent = filtered ? `${all.length} of ${run.jobs.length}` : String(run.jobs.length);
    $("#jobs").replaceChildren(...slice.map((job) => jobCard(job, run.newIds.has(job.id))));

    const empty = $("#jobs-empty");
    if (!slice.length) {
      empty.hidden = false;
      empty.textContent = run.jobs.length
        ? "No jobs match the filter."
        : FINISHED.has(run.info.status) ? "No jobs were found." : "Waiting for the first jobs…";
    } else empty.hidden = true;

    $("#range").textContent = all.length ? `Showing ${start + 1} to ${start + slice.length} of ${all.length}` : "";
    $("#dl-json").disabled = $("#dl-csv").disabled = !run.jobs.length;
    renderPager({ page, pageCount });
  }

  // ---------- downloads ----------
  function save(filename, text, type) {
    const url = URL.createObjectURL(new Blob([text], { type: `${type};charset=utf-8` }));
    const link = h("a", { href: url, download: filename });
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function downloadJson() {
    const run = state.run;
    if (!run) return;
    const data = { id: run.id, status: run.info.status, exportedAt: new Date().toISOString(), request: run.info.request, errors: run.info.errors, jobs: run.jobs };
    save(`roleradar-${run.id}.json`, JSON.stringify(data, null, 2), "application/json");
  }

  const CSV_COLUMNS = ["id", "source", "title", "companyName", "location", "postedAt", "seniorityLevel", "employmentType", "applicantsCount", "link", "descriptionText"];
  function csvCell(value) {
    let text = String(value ?? "");
    if (/^[=+\-@\t\r]/.test(text)) text = `'${text}`; // a spreadsheet would run this as a formula
    return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
  }
  function downloadCsv() {
    const run = state.run;
    if (!run) return;
    const lines = [CSV_COLUMNS.join(",")];
    for (const job of run.jobs) lines.push(CSV_COLUMNS.map((c) => csvCell(job[c])).join(","));
    save(`roleradar-${run.id}.csv`, `\uFEFF${lines.join("\r\n")}`, "text/csv");
  }

  // ---------- history ----------
  function readHistory() {
    try { return JSON.parse(storage.get(localStorage, HISTORY_NAME) || "[]"); } catch { return []; }
  }
  const writeHistory = (list) => storage.set(localStorage, HISTORY_NAME, JSON.stringify(list.slice(0, 12)));

  function labelOf(request) {
    const first = request.queries[0];
    const base = first.location ? `${first.keywords} in ${first.location}` : first.keywords;
    return request.queries.length > 1 ? `${base} (+${request.queries.length - 1})` : base;
  }

  function saveHistory(info) {
    const list = readHistory().filter((item) => item.id !== info.id);
    list.unshift({ id: info.id, label: labelOf(info.request), at: Date.parse(info.createdAt), status: info.status, count: info.jobCount });
    writeHistory(list);
    renderHistory();
  }
  function updateHistoryEntry(info) {
    writeHistory(readHistory().map((item) => (item.id === info.id ? { ...item, status: info.status, count: info.jobCount } : item)));
    renderHistory();
  }
  function forgetHistory(id) {
    writeHistory(readHistory().filter((item) => item.id !== id));
    renderHistory();
  }

  function renderHistory() {
    const list = readHistory();
    $("#history-empty").hidden = list.length > 0;
    $("#history").replaceChildren(...list.map((item) => h("li", {},
      h("button", { type: "button", "aria-current": state.run?.id === item.id ? "true" : null, onclick: () => openFromHistory(item.id) },
        h("span", { class: "l1", text: item.label }),
        h("span", { class: "l2", text: `${STATUS_TEXT[item.status] || item.status} · ${item.count} jobs · ${ago(item.at)}` })))));
  }

  // ---------- agent panel ----------
  function renderAgentSources() {
    $("#agent-sources").replaceChildren(...state.sources.map((s) => {
      const check = state.checks[s.name];
      return h("p", {}, h("b", { text: s.label }), `: ${s.notes}`,
        check ? h("span", { class: "src-check", "data-state": check.state, text: check.text }) : null);
    }));
  }

  /** What a finished one-request test search says about a site. */
  function verdict(info) {
    if (!FINISHED.has(info.status)) return { state: "bad", text: "Still waiting after a minute. Try again." };
    const error = info.errors[0];
    if (error) {
      const blocked = /^blocked/i.test(error.message);
      return { state: blocked ? "blocked" : "bad", text: `${blocked ? "Blocked right now" : "Failed"}: ${error.message.replace(/^blocked:\s*/i, "")}` };
    }
    return info.jobCount
      ? { state: "ok", text: `Working: it answered and found ${info.jobCount} ${info.jobCount === 1 ? "job" : "jobs"}.` }
      : { state: "ok", text: "Reachable, but it found nothing for “developer”." };
  }

  /** One tiny search per site (a single keyword, one job, no posting pages), to see who answers right now. */
  async function checkSources() {
    const button = $("#check-sources");
    button.disabled = true;
    state.checks = {};
    try {
      for (const source of state.sources) {
        state.checks[source.name] = { state: "checking", text: "Checking…" };
        renderAgentSources();
        try {
          let info = await api("/v1/searches", { method: "POST", body: { queries: [{ keywords: "developer" }], sources: [source.name], limitPerQuery: 1, fetchDetails: false } });
          for (let i = 0; i < 90 && !FINISHED.has(info.status); i++) {
            await new Promise((r) => setTimeout(r, 700));
            info = await api(`/v1/searches/${info.id}`);
          }
          state.checks[source.name] = verdict(info);
        } catch (error) {
          if (error.status === 401) return showGate("Your key was rejected. Connect again.");
          state.checks[source.name] = { state: "bad", text: error.message };
        }
        renderAgentSources();
      }
    } finally {
      button.disabled = false;
    }
  }

  async function refreshAgent() {
    const stats = $("#agent-stats");
    try {
      const [data, sources] = await Promise.all([api("/v1/stats"), api("/v1/sources")]);
      state.sources = sources;
      if (data.pacingSeconds) state.pacing = data.pacingSeconds;
      updatePreview();
      const rows = [["Cached postings", data.cachedJobs]];
      for (const [name, count] of Object.entries(data.runs)) rows.push([`Searches ${name}`, count]);
      for (const [name, count] of Object.entries(data.requests)) rows.push([`Requests: ${name}`, count]);
      stats.replaceChildren(...rows.flatMap(([k, v]) => [h("dt", { text: k }), h("dd", { text: String(v) })]));
      renderAgentSources();
    } catch (error) {
      if (error.status === 401) return showGate("Your key was rejected. Connect again.");
      stats.replaceChildren(h("dt", { text: "Status" }), h("dd", { text: error.message }));
    }
  }

  boot();
})();

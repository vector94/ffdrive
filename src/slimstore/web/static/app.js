"use strict";

const $ = (selector) => document.querySelector(selector);
const RECORDING_STEPS = ["check", "speech", "slides", "link", "package"];
const STEP_NAMES = {
  check: "Check", speech: "Speech to text", slides: "Slides", link: "Link", package: "Package", pages: "Pages",
};

// Builds an element. Text always goes in as text, never as HTML, so file names and transcripts are safe.
function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function size(bytes) {
  if (bytes === null || bytes === undefined) return "–";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let n = bytes, i = 0;
  while (n >= 1000 && i < units.length - 1) { n /= 1000; i += 1; }
  return `${n.toFixed(1)} ${units[i]}`;
}

function clock(seconds) {
  const s = Math.floor(seconds), h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
  const mm = String(m).padStart(2, "0"), ss = String(r).padStart(2, "0");
  return h ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}

function saved(before, after) {
  if (!before || after === null || after === undefined) return "–";
  return `${((1 - after / before) * 100).toFixed(1)}%`;
}

async function api(method, url, body) {
  const options = { method };
  if (body instanceof FormData) options.body = body;
  else if (body !== undefined) {
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(body);
  }
  const reply = await fetch(url, options);
  const data = await reply.json().catch(() => ({}));
  if (!reply.ok) throw new Error(data.detail || `${reply.status} ${reply.statusText}`);
  return data;
}

// ---- Adding files ---------------------------------------------------------------------------

function note(text, error = false) {
  const n = $("#add-note");
  n.textContent = text;
  n.classList.toggle("error", error);
}

function queuedText(reply) {
  const parts = [`${reply.queued.length} file(s) queued.`];
  if (reply.skipped && reply.skipped.length) {
    parts.push(`Not processed yet (other file types): ${reply.skipped.join(", ")}.`);
  }
  return parts.join(" ");
}

$("#path-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    note(queuedText(await api("POST", "/api/add", { path: $("#path").value.trim() })));
    $("#path").value = "";
    poll();
  } catch (e) { note(e.message, true); }
});

$("#upload-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const files = $("#files").files;
  if (!files.length) { note("Choose one or more files first.", true); return; }
  const form = new FormData();
  for (const file of files) form.append("files", file);
  note(`Uploading ${files.length} file(s)…`);
  try {
    note(queuedText(await api("POST", "/api/upload", form)));
    $("#files").value = "";
    poll();
  } catch (e) { note(e.message, true); }
});

// ---- Progress -------------------------------------------------------------------------------

let pollTimer = null;
let finishedCount = -1;

async function poll() {
  clearTimeout(pollTimer);
  let jobs = [];
  try { jobs = await api("GET", "/api/jobs"); } catch { /* the app was stopped */ }
  renderJobs(jobs);
  const finished = jobs.filter((j) => j.status === "done" || j.status === "failed").length;
  if (finished !== finishedCount) { finishedCount = finished; loadLibrary(); loadStorage(); }
  if (jobs.some((j) => j.status === "waiting" || j.status === "working")) pollTimer = setTimeout(poll, 1000);
}

function stepClass(job, step, index, steps) {
  const current = steps.indexOf(job.step);
  if (job.status === "done") return "step past";
  if (index < current) return "step past";
  if (index === current) return job.status === "failed" ? "step failed" : "step now";
  return "step";
}

function stateText(job) {
  if (job.status === "waiting") return "waiting";
  if (job.status === "working") return `${STEP_NAMES[job.step] || "Starting"}…`;
  if (job.status === "failed") return job.message;
  if (job.kind === "pdf") return `done · ${job.message}`;
  return `done · ${size(job.size_before)} → ${size(job.size_after)} (${saved(job.size_before, job.size_after)} saved)`;
}

function progressLine(job) {
  const parts = [];
  if (job.status === "working" && job.fraction !== null && job.fraction !== undefined) {
    parts.push(`${Math.floor(job.fraction * 100)}%`);
  }
  if (job.status === "working" && job.detail) parts.push(job.detail);
  if (job.started) {
    const end = job.finished || Date.now() / 1000;
    parts.push(job.finished ? `took ${clock(end - job.started)}` : `${clock(end - job.started)} elapsed`);
  }
  return parts.join(" · ");
}

function progressBar(job) {
  if (job.status === "waiting") return null;
  const known = job.fraction !== null && job.fraction !== undefined;
  const width = job.status === "done" ? 100 : known ? Math.round(job.fraction * 100) : 30;
  const moving = job.status === "working" && !known;  // a short step: the bar moves without a share
  return el("div", { class: `bar ${job.status}${moving ? " unknown" : ""}` },
    el("div", { style: `width: ${width}%` }));
}

function renderJobs(jobs) {
  $("#progress-card").hidden = jobs.length === 0;
  const list = $("#jobs");
  list.replaceChildren();
  for (const job of jobs) {
    const steps = job.kind === "pdf" ? ["pages"] : RECORDING_STEPS;
    list.append(el("li", { class: `job ${job.status}` },
      el("span", { class: "name", title: job.path }, job.name),
      el("span", { class: "steps" }, steps.map((s, i) => el("span", { class: stepClass(job, s, i, steps) },
        STEP_NAMES[s]))),
      el("span", { class: "state" }, stateText(job)),
      progressBar(job),
      el("span", { class: "detail" }, progressLine(job))));
  }
}

// ---- Storage --------------------------------------------------------------------------------

const PLACE_KINDS = {
  shared_site: "Shared site", personal_drive: "Personal drive", recording_platform: "Recording platform",
  folder: "Folder",
};
const CONTENT_KINDS = { pdf: "PDF", pptx: "PowerPoint", recording: "Recording", other: "Other" };

function scanNote(text, error = false) {
  const n = $("#scan-note");
  n.textContent = text;
  n.classList.toggle("error", error);
}

function fileCount(n) {
  return n === 1 ? "1 file" : `${n} files`;
}

// What the command line prints after a scan, then each folder that could not be opened.
function scanText(report) {
  return [
    `${report.place_name}: ${fileCount(report.files)} (${report.new} new, ${report.changed} changed, ` +
      `${report.removed} removed), ${report.empty} empty, ${report.unreadable} unreadable`,
    ...report.unopened_folders.map((folder) => `cannot open folder: ${folder.path} (${folder.reason})`),
  ].join("\n");
}

$("#scan-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const body = { path: $("#scan-path").value.trim(), name: $("#scan-name").value.trim() };
  if ($("#scan-kind").value) body.kind = $("#scan-kind").value;  // none sent: a known place keeps its kind
  $("#scan-button").disabled = true;
  scanNote(`Scanning ${body.path}…`);
  try {
    scanNote(scanText(await api("POST", "/api/scan", body)));
    event.target.reset();
    loadStorage();
  } catch (e) {
    scanNote(e.message, true);
  } finally {
    $("#scan-button").disabled = false;
  }
});

let storageError = "";  // why the Storage card could not be loaded, while its status line says so

async function loadStorage() {
  let places, savings, groups;
  try {
    [places, savings, groups] = await Promise.all(
      [api("GET", "/api/places"), api("GET", "/api/savings"), api("GET", "/api/duplicates")]);
  } catch (e) {  // such as the database being down: the numbers below are no longer current
    storageError = e.message;
    scanNote(storageError, true);
    return;
  }
  if (storageError && $("#scan-note").textContent === storageError) scanNote("");  // it loads again
  storageError = "";
  $("#no-places").hidden = places.length > 0;
  $("#storage").hidden = places.length === 0;
  renderSavings(savings);
  renderPlaces(places);
  renderDuplicates(groups);
}

function renderSavings(report) {
  // The share as it is: below 0 when Slimstore's own data takes more than it saves.
  $("#savings").textContent = `Before ${size(report.before_bytes)} → after ${size(report.after_bytes)}, ` +
    `${(report.saved_share * 100).toFixed(1)}% saved`;
  $("#causes").replaceChildren(
    ...Object.entries(report.by_cause).map(([cause, bytes]) =>
      el("li", {}, `${cause[0].toUpperCase()}${cause.slice(1)}: ${size(bytes)} saved`)),
    el("li", {}, `Slimstore's own data: ${size(report.own_data_bytes)}, counted in "after"`));
}

// The totals by kind of file, the largest first, as the command line lists them.
function kindTotals(byKind) {
  return Object.entries(byKind)
    .sort(([kindA, a], [kindB, b]) => b.bytes - a.bytes || kindA.localeCompare(kindB))
    .map(([kind, t]) => el("div", {}, `${CONTENT_KINDS[kind] || kind}: ${fileCount(t.files)}, ${size(t.bytes)}`));
}

function renderPlaces(places) {
  $("#places tbody").replaceChildren(...places.flatMap((place) => {
    const flags = [];
    if (place.empty) flags.push(`${place.empty} empty`);
    if (place.unreadable) flags.push(`${place.unreadable} cannot be read`);
    const row = el("tr", { class: place.flagged.length ? "with-flagged" : null },
      el("td", {}, place.name),
      el("td", {}, PLACE_KINDS[place.kind] || place.kind),
      el("td", { class: "num" }, place.files, flags.length ? el("div", { class: "flags" }, flags.join(", ")) : null),
      el("td", { class: "num" }, size(place.bytes)),
      el("td", { class: "kinds" }, kindTotals(place.by_kind)),
      el("td", { class: "actions" },
        el("button", { class: "danger", onclick: () => forgetPlace(place) }, "Forget")));
    return place.flagged.length ? [row, flaggedRow(place.flagged)] : [row];
  }));
}

// Under a place: each empty file and each file that cannot be read, with why, by path (8.8).
function flaggedRow(flagged) {
  return el("tr", { class: "flagged" }, el("td", { colspan: 6 }, el("ul", {}, flagged.map((file) => el("li", {},
    el("span", { class: "why" }, file.state === "empty" ? "empty" : `cannot be read: ${file.note}`),
    el("span", { class: "path" }, file.path))))));
}

async function forgetPlace(place) {
  if (!confirm(`Forget the place ${place.name}?\n\nSlimstore forgets what it found there. ` +
    "The files themselves stay where they are.")) return;
  try {
    const reply = await api("DELETE", `/api/places/${encodeURIComponent(place.name)}`);
    scanNote(`Forgot the place '${reply.forgotten}' and its ${fileCount(reply.files)}. ` +
      "The files on disk are untouched.");
    loadStorage();
  } catch (e) { scanNote(e.message, true); }
}

function renderDuplicates(groups) {
  $("#no-duplicates").hidden = groups.length > 0;
  $("#duplicates").replaceChildren(...groups.map((group) => el("li", {},
    el("div", { class: "group" }, `${group.keep.path.split("/").pop()}: ${group.copies.length} copies, ` +
      `${size(group.extra_bytes)} extra`),
    el("ul", { class: "copies" }, group.copies.map((copy) => el("li", {},
      el("span", { class: copy.keep ? "tag keep" : "tag" }, copy.keep ? "keep" : "copy"),
      el("span", {}, copy.place_name),
      el("span", { class: "path" }, copy.path)))))));
}

// ---- Library --------------------------------------------------------------------------------

async function loadLibrary() {
  let items;
  try { items = await api("GET", "/api/items"); } catch { return; }
  $("#empty").hidden = items.length > 0;
  $("#library").hidden = items.length === 0;
  const body = $("#library tbody");
  body.replaceChildren();
  for (const item of items) {
    const pdf = item.kind === "pdf";
    const length = pdf ? `${item.pages} pages` : item.duration_s != null ? clock(item.duration_s) : "–";
    body.append(el("tr", {},
      el("td", {}, el("a", { href: `#item/${item.id}` }, item.name), el("div", { class: "path" }, item.path)),
      el("td", {}, pdf ? "PDF" : "Recording"),
      el("td", {}, length),
      el("td", { class: "num" }, size(item.size_before)),
      el("td", { class: "num" }, pdf ? "kept" : size(item.size_after)),
      el("td", { class: "num" }, pdf ? "–" : saved(item.size_before, item.size_after)),
      el("td", { class: "actions" },
        el("a", { href: `#item/${item.id}`, class: "button" }, "Open"),
        el("button", { class: "danger", onclick: () => removeItem(item) }, "Delete"))));
  }
}

async function removeItem(item) {
  if (!confirm(`Delete Slimstore's results for ${item.name}?\n\nThe file itself stays where it is.`)) return;
  try {
    await api("DELETE", `/api/items/${item.id}`);
    loadLibrary();
    loadStorage();
  } catch (e) { alert(`Could not delete ${item.name}: ${e.message}`); }
}

// ---- Document -------------------------------------------------------------------------------

function slideLabel(section) {
  if (section.kind === "speaker_only") return "Speaker only";
  if (section.kind === "none") return "No slide on screen";
  const source = section.slide.source;
  return source.pdf ? `Slide · ${source.pdf}, page ${source.page}` : "Slide · new picture";
}

function sentenceList(sentences) {
  if (!sentences.length) return el("p", { class: "note" }, "Nothing said.");
  return el("ol", { class: "sentences" }, sentences.map((x) => el("li",
    { class: x.unsure ? "unsure" : null, title: x.unsure ? "Speech to text was unsure about this sentence" : null },
    el("span", { class: "t" }, clock(x.start)), x.speaker ? el("b", {}, `${x.speaker}: `) : null, x.text)));
}

function renderRecording(doc, body) {
  const showings = doc.sections.filter((s) => s.kind === "slide").length;
  const said = doc.sections.reduce((n, s) => n + s.sentences.length, 0);
  $("#doc-info").textContent = `Recording · ${showings} slide showings · ${said} sentences, in the order they happened`;
  if (!doc.sections.length) body.append(el("p", { class: "note" }, "Nothing was found in this recording."));
  for (const s of doc.sections) {
    let picture = null;
    if (s.kind === "slide") picture = el("img", { src: s.slide.image, alt: "slide", loading: "lazy" });
    else if (s.thumbnail) picture = el("img", { src: s.thumbnail, alt: "speaker", loading: "lazy" });
    body.append(el("article", { class: `section ${s.kind}` },
      el("div", { class: "when" }, `${clock(s.start)}–${clock(s.end)}`, el("div", { class: "label" }, slideLabel(s))),
      el("div", { class: "content" },
        picture,
        s.kind === "slide" && s.slide.text.trim()
          ? el("details", {}, el("summary", {}, "Text read from the slide"), el("pre", { class: "text" }, s.slide.text.trim()))
          : null,
        sentenceList(s.sentences))));
  }
}

function renderPdf(doc, body) {
  $("#doc-info").textContent = `PDF · ${doc.pages.length} pages`;
  for (const p of doc.pages) {
    body.append(el("article", { class: "section" },
      el("div", { class: "when" }, `Page ${p.page}`),
      el("div", { class: "content" },
        el("img", { src: p.image, alt: `page ${p.page}`, loading: "lazy" }),
        el("pre", { class: "text" }, p.text.trim()))));
  }
}

async function showDocument(id) {
  $("#home-view").hidden = true;
  $("#document-view").hidden = false;
  const body = $("#doc-body");
  $("#doc-title").textContent = "";
  $("#doc-info").textContent = "";
  body.replaceChildren(el("p", { class: "note" }, "Loading…"));
  let doc;
  try { doc = await api("GET", `/api/items/${id}`); } catch (e) {
    body.replaceChildren(el("p", { class: "note error" }, e.message));
    return;
  }
  $("#doc-title").textContent = doc.name;
  document.title = `${doc.name} · Slimstore`;
  body.replaceChildren();
  if (doc.kind === "pdf") renderPdf(doc, body); else renderRecording(doc, body);
  window.scrollTo(0, 0);
}

// ---- Pages ----------------------------------------------------------------------------------

function route() {
  const match = location.hash.match(/^#item\/(\d+)$/);
  if (match) { showDocument(Number(match[1])); return; }
  $("#document-view").hidden = true;
  $("#home-view").hidden = false;
  document.title = "Slimstore";
  loadLibrary();
  loadStorage();
}

window.addEventListener("hashchange", route);
route();
poll();

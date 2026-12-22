"use strict";
// FinePrint Doctor UI. All dynamic text is set via textContent (no innerHTML
// with user/LLM content).

const $ = (id) => document.getElementById(id);
let sessionId = null;
let sessionStatus = null;
let pollTimer = null;
let recorder = null;
let mediaStream = null;
let audioUrl = null;
let qaSeq = 0;
let qaInFlight = false;
const SESSION_STORAGE_KEY = "fineprint_session_id";

function setSession(id) {
  sessionId = id;
  sessionStatus = id ? sessionStatus : null;
  try {
    if (id) localStorage.setItem(SESSION_STORAGE_KEY, id);
    else localStorage.removeItem(SESSION_STORAGE_KEY);
  } catch (e) { /* storage unavailable (private mode) — in-memory only */ }
  $("delete-session").hidden = !id;
  updateVoiceControls();
}

function updateVoiceControls() {
  const ready = sessionStatus === "done" && !qaInFlight;
  for (const id of ["record", "send-voice-file", "text-question", "ask-text"]) {
    const node = $(id);
    if (node) node.disabled = !ready;
  }
  for (const chip of document.querySelectorAll(".chip")) chip.disabled = !ready;
}

function resetView() {
  if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
  sessionStatus = null;
  qaSeq += 1;
  qaInFlight = false;
  $("findings-body").textContent = "";
  $("explanation").textContent = "";
  $("lender-questions").textContent = "";
  $("doc-progress").textContent = "";
  $("total-impact").textContent = "";
  $("findings-wrap").hidden = true;
  const empty = $("findings-empty");
  empty.hidden = false;
  empty.textContent = "No findings yet. Run a check to see mismatches with page citations and rupee impact.";
  renderMetrics({ status: "pending", metrics: {} });
  $("transcript").textContent = "";
  $("answer-text").textContent = "";
  const audio = $("answer-audio");
  audio.hidden = true;
  audio.removeAttribute("src");
  if (audioUrl) { URL.revokeObjectURL(audioUrl); audioUrl = null; }
  $("voice-status").textContent = "";
  $("cached-badge").hidden = true;
  setStatus("");
  updateVoiceControls();
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

function formatINR(value) {
  if (value === null || value === undefined || value === "") return "—";
  const num = Number(value);
  if (Number.isNaN(num)) return "—";
  return new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    maximumFractionDigits: 2,
  }).format(num);
}

function formatMs(value) {
  if (value === null || value === undefined) return "—";
  return `${Math.round(Number(value))} ms`;
}

async function fetchJson(url, options) {
  const resp = await fetch(url, options);
  if (!resp.ok) {
    let detail = `Request failed (${resp.status})`;
    try {
      const body = await resp.json();
      if (body && body.detail) detail = String(body.detail);
    } catch (e) { /* keep default */ }
    throw new Error(detail);
  }
  return resp.json();
}

function setStatus(text) {
  $("upload-status").textContent = text || "";
}

function selectedFiles() {
  const files = [];
  for (const id of ["file-sanction", "file-agreement", "file-third"]) {
    const input = $(id);
    if (input.files && input.files[0]) files.push(input.files[0]);
  }
  return files;
}

function renderDocuments(state) {
  const list = $("doc-progress");
  list.textContent = "";
  for (const doc of state.documents || []) {
    let status = doc.status || "pending";
    if (state.status === "running" && status === "pending") status = "extracting…";
    let label = `${doc.filename} — ${status}`;
    if (doc.doc_type) label += ` (${doc.doc_type.replace(/_/g, " ")})`;
    const li = el("li", null, label);
    list.appendChild(li);
  }
}

function renderFindings(state) {
  const body = $("findings-body");
  body.textContent = "";
  const findings = state.findings || [];
  const done = state.status === "done";
  const failed = state.status === "failed";
  $("findings-empty").hidden = !(failed || (done && findings.length === 0));
  if (failed) {
    $("findings-empty").textContent = "This check could not finish. Your documents are listed above with their status — clear the file inputs or load samples, then press Check again.";
  } else if (done && findings.length === 0) {
    $("findings-empty").textContent = "No mismatches found in the extracted values. Still read the documents yourself before signing.";
  }
  $("findings-wrap").hidden = findings.length === 0;

  for (const finding of findings) {
    const tr = document.createElement("tr");

    const sevTd = document.createElement("td");
    sevTd.appendChild(el("span", `badge sev-${finding.severity}`, finding.severity));
    tr.appendChild(sevTd);

    const titleTd = document.createElement("td");
    titleTd.appendChild(el("strong", null, finding.title));
    const details = document.createElement("details");
    details.appendChild(el("summary", null, "Details"));
    details.appendChild(el("p", null, finding.detail));
    titleTd.appendChild(details);
    tr.appendChild(titleTd);

    tr.appendChild(el("td", null, formatINR(finding.impact_inr)));

    const citeTd = document.createElement("td");
    for (const cite of finding.citations || []) {
      const name = cite.filename || cite.doc_id || "document";
      const label = cite.page_num ? `${name} p.${cite.page_num}` : name;
      if (cite.doc_id) {
        const link = el("a", "citation", label);
        if (Array.isArray(cite.bbox_norm) && cite.bbox_norm.length === 4) {
          link.title = "Open source page with the cited region highlighted";
          const bbox = cite.bbox_norm.map((n) => Number(n).toFixed(4)).join(",");
          link.href = `/sessions/${state.id}/documents/${cite.doc_id}/page-image?page=${cite.page_num || 1}&bbox=${bbox}`;
        } else {
          link.href = `/sessions/${state.id}/documents/${cite.doc_id}/file#page=${cite.page_num || 1}`;
        }
        link.target = "_blank";
        link.rel = "noopener";
        citeTd.appendChild(link);
      } else {
        citeTd.appendChild(el("span", "citation", label));
      }
    }
    if (!(finding.citations || []).length) citeTd.textContent = "—";
    tr.appendChild(citeTd);

    body.appendChild(tr);
  }

  const total = state.total_impact_inr;
  if (done && Number(total) > 0) {
    $("total-impact").textContent = `Estimated total impact: ${formatINR(total)} (estimated, based on extracted values)`;
  } else if (done) {
    $("total-impact").textContent = "No estimated ₹ impact from high/medium findings.";
  } else {
    $("total-impact").textContent = "";
  }

  const box = $("explanation");
  box.textContent = "";
  if (state.explanation) {
    box.appendChild(el("h3", null, state.explanation.headline));
    box.appendChild(el("p", null, state.explanation.explanation_hinglish));
  }

  const list = $("lender-questions");
  list.textContent = "";
  const seen = new Set();
  const questions = [
    ...(state.lender_questions || []),
    ...(((state.explanation || {}).lender_questions) || []),
  ];
  for (const q of questions) {
    if (!q || seen.has(q)) continue;
    seen.add(q);
    list.appendChild(el("li", null, q));
  }
}

function renderMetrics(state) {
  const box = $("metrics");
  box.textContent = "";
  const summary = state.metrics || {};
  const stages = Object.keys(summary);
  if (stages.length) {
    const ul = el("ul", "plain-list");
    for (const stage of stages) {
      const s = summary[stage];
      const indicative = s.count < 5 ? " (indicative, small sample)" : "";
      ul.appendChild(el("li", null,
        `${stage}: p50 ${formatMs(s.p50_ms)}, p95 ${formatMs(s.p95_ms)} (${s.count} runs${indicative})`));
    }
    box.appendChild(ul);
  }
  if (state.cost_total_inr !== undefined && state.cost_total_inr !== null) {
    box.appendChild(el("p", null, `Extraction cost for this document set: ${formatINR(state.cost_total_inr)}`));
  }
  if (!stages.length && state.status !== "done") {
    box.textContent = "Run a check to see measured stage timings (p50/p95) and extraction cost.";
  }
}

function renderState(state) {
  sessionStatus = state.status;
  $("delete-session").hidden = !sessionId;
  $("cached-badge").hidden = !state.cached_demo;
  renderDocuments(state);
  renderFindings(state);
  renderMetrics(state);
  updateVoiceControls();
}

let pollInFlight = false;

async function pollSession() {
  if (!sessionId || pollInFlight) return;
  const sid = sessionId;
  pollInFlight = true;
  try {
    const status = await fetchJson(`/sessions/${sid}/status`);
    if (sid !== sessionId) return;
    sessionStatus = status.status;
    if (status.status === "done" || status.status === "failed") {
      const state = await fetchJson(`/sessions/${sid}`);
      if (sid !== sessionId) return;
      sessionStatus = state.status;
      renderState(state);
      clearInterval(pollTimer);
      pollTimer = null;
      $("check").disabled = false;
      setStatus(state.status === "done" ? "Check complete." : "This check could not finish — see the message in Findings, then press Check again.");
    } else {
      $("cached-badge").hidden = !status.cached_demo;
      renderDocuments({ status: status.status, documents: status.documents });
    }
  } catch (err) {
    if (sid === sessionId) setStatus(`Could not load session: ${err.message}`);
  } finally {
    pollInFlight = false;
    if (sid === sessionId) updateVoiceControls();
  }
}

function startPolling() {
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = setInterval(pollSession, 2000);
  pollSession();
}

async function startRun() {
  const body = await fetchJson(`/sessions/${sessionId}/run`, { method: "POST" });
  setStatus(body.status === "done" ? "Check complete." : "Checking your documents — extraction can take a minute…");
  startPolling();
}

$("load-sample").addEventListener("click", async () => {
  try {
    $("check").disabled = true;
    setStatus("Loading sample documents…");
    const created = await fetchJson("/sessions/sample", { method: "POST" });
    resetView();
    setSession(created.session_id);
    $("check").disabled = false;
    setStatus("Sample documents loaded. Press “Check my documents”.");
    await pollSession();
  } catch (err) {
    $("check").disabled = false;
    setStatus(`Could not load samples: ${err.message}`);
  }
});

$("load-cached").addEventListener("click", async () => {
  try {
    $("check").disabled = true;
    setStatus("Loading cached demo data (no API calls)…");
    const created = await fetchJson("/sessions/sample?mode=cached", { method: "POST" });
    resetView();
    setSession(created.session_id);
    await pollSession();
    if (sessionId === created.session_id) {
      setStatus("Cached demo loaded — findings above are precomputed from a real extraction. Ask a question by voice or text.");
    }
  } catch (err) {
    $("check").disabled = false;
    setStatus(`Could not load cached demo: ${err.message}`);
  }
});

$("send-voice-file").addEventListener("click", async () => {
  const input = $("voice-file");
  if (!input.files || !input.files[0]) {
    $("voice-status").textContent = "Choose an audio clip first.";
    return;
  }
  await askVoice(input.files[0]);
});

$("check").addEventListener("click", async () => {
  try {
    const files = selectedFiles();
    for (const file of files) {
      const ext = (file.name.split(".").pop() || "").toLowerCase();
      if (!["pdf", "jpg", "jpeg", "png"].includes(ext)) {
        setStatus(`"${file.name}" is not a PDF/JPG/PNG file.`);
        return;
      }
      if (file.size > 25 * 1024 * 1024) {
        setStatus(`"${file.name}" is over 25 MB.`);
        return;
      }
    }
    if (files.length) {
      $("check").disabled = true;
      setStatus("Uploading documents…");
      const form = new FormData();
      for (const file of files) form.append("files", file);
      const created = await fetchJson("/sessions", { method: "POST", body: form });
      for (const id of ["file-sanction", "file-agreement", "file-third"]) $(id).value = "";
      resetView();
      setSession(created.session_id);
    } else if (!sessionId) {
      setStatus("Select documents above, or load the sample documents.");
      return;
    }
    $("check").disabled = true;
    await startRun();
  } catch (err) {
    $("check").disabled = false;
    setStatus(`Error: ${err.message}`);
  }
});

function renderAnswer(data, seq) {
  if (seq !== undefined && seq !== qaSeq) return;
  const transcript = $("transcript");
  transcript.textContent = "";
  if (data.transcript) {
    transcript.appendChild(el("div", "bubble user", `You: ${data.transcript}`));
  }
  const answer = $("answer-text");
  answer.textContent = "";
  if (data.answer_text) {
    answer.appendChild(el("div", "bubble answer", data.answer_text));
  }
  const audio = $("answer-audio");
  if (data.audio_wav_base64) {
    const binary = atob(data.audio_wav_base64);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
    if (audioUrl) URL.revokeObjectURL(audioUrl);
    audioUrl = URL.createObjectURL(new Blob([bytes], { type: "audio/wav" }));
    audio.src = audioUrl;
    audio.hidden = false;
  } else {
    audio.hidden = true;
  }
  const status = $("voice-status");
  const parts = [];
  if (data.cached_demo) parts.push("Cached demo answer — precomputed, no live API call.");
  if (data.error_stage) {
    parts.push(`Answer text is ready, but the ${data.error_stage} step failed. Please try again.`);
  } else {
    const spans = data.spans_ms || {};
    const bits = Object.keys(spans).map((k) => `${k} ${formatMs(spans[k])}`);
    if (bits.length) parts.push(`Timings: ${bits.join(" · ")}`);
  }
  status.textContent = parts.join(" ");
}

function qaReady() {
  if (!sessionId || sessionStatus !== "done") {
    $("voice-status").textContent = "Run a document check first and wait for it to finish, then ask a question.";
    return false;
  }
  return true;
}

async function askText(question) {
  if (!qaReady() || qaInFlight) return;
  const mySeq = ++qaSeq;
  qaInFlight = true;
  updateVoiceControls();
  $("voice-status").textContent = "Thinking…";
  try {
    const data = await fetchJson("/text/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: sessionId, question }),
    });
    renderAnswer(data, mySeq);
  } catch (err) {
    if (mySeq === qaSeq) $("voice-status").textContent = `Error: ${err.message}`;
  } finally {
    if (mySeq === qaSeq) { qaInFlight = false; updateVoiceControls(); }
  }
}

async function askVoice(blob) {
  if (!qaReady() || qaInFlight) return;
  const mySeq = ++qaSeq;
  qaInFlight = true;
  updateVoiceControls();
  $("voice-status").textContent = "Sending your question…";
  const form = new FormData();
  form.append("session_id", sessionId);
  form.append("audio", blob, "question.webm");
  try {
    const data = await fetchJson("/voice/ask", { method: "POST", body: form });
    renderAnswer(data, mySeq);
  } catch (err) {
    if (mySeq === qaSeq) $("voice-status").textContent = `Error: ${err.message}`;
  } finally {
    if (mySeq === qaSeq) { qaInFlight = false; updateVoiceControls(); }
  }
}

$("text-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const q = $("text-question").value.trim();
  if (q) askText(q);
});

for (const chip of document.querySelectorAll(".chip")) {
  chip.addEventListener("click", () => askText(chip.dataset.q));
}

$("record").addEventListener("click", async () => {
  const btn = $("record");
  if (recorder && recorder.state === "recording") {
    recorder.stop();
    return;
  }
  try {
    mediaStream = await navigator.mediaDevices.getUserMedia({ audio: true });
    recorder = new MediaRecorder(mediaStream);
    const rec = recorder;
    const chunks = [];
    rec.ondataavailable = (event) => { if (event.data.size) chunks.push(event.data); };
    rec.onstop = () => {
      btn.textContent = "Record question (max 30s)";
      btn.classList.remove("recording");
      $("record-state").textContent = "";
      if (mediaStream) mediaStream.getTracks().forEach((t) => t.stop());
      mediaStream = null;
      const blob = new Blob(chunks, { type: rec.mimeType || "audio/webm" });
      askVoice(blob);
    };
    rec.start();
    btn.textContent = "Stop recording";
    btn.classList.add("recording");
    setTimeout(() => {
      if (rec.state === "recording") {
        $("record-state").textContent = "30 seconds — stopping.";
        rec.stop();
      }
    }, 30000);
  } catch (err) {
    $("voice-status").textContent = `Microphone unavailable (${err.message}). Type your question instead.`;
  }
});

async function loadHealthAndEval() {
  try {
    const health = await fetchJson("/health");
    $("health").textContent = health.sarvam_key_present
      ? `API key configured · SDK ${health.sdk_version}`
      : "API key not configured on the server.";
  } catch (err) {
    $("health").textContent = "API health check failed.";
  }
  try {
    const evalData = await fetchJson("/evals/latest");
    if (evalData.available && evalData.report) {
      const report = evalData.report;
      const overall = report.overall || {};
      const box = $("eval-summary");
      box.textContent = "";
      const p = document.createElement("p");
      let text = `Latest eval run: ${report.cases_run}/${report.cases_total} cases`;
      if (overall.precision !== undefined && overall.precision !== null) {
        text += ` · precision ${Number(overall.precision).toFixed(2)}, recall ${Number(overall.recall).toFixed(2)}`;
      }
      p.textContent = text;
      box.appendChild(p);
    }
  } catch (err) { /* metrics strip still shows session timings after a run */ }
}

$("delete-session").addEventListener("click", async () => {
  if (!sessionId) return;
  const id = sessionId;
  try {
    await fetchJson(`/sessions/${id}`, { method: "DELETE" });
    setSession(null);
    resetView();
    setStatus("Session deleted.");
  } catch (err) {
    setStatus(`Could not delete session: ${err.message}`);
  }
});

async function restoreSession() {
  let saved = null;
  try { saved = localStorage.getItem(SESSION_STORAGE_KEY); } catch (e) { /* ignore */ }
  if (!saved) return;
  try {
    const status = await fetchJson(`/sessions/${saved}/status`);
    setSession(saved);
    sessionStatus = status.status;
    if (status.status === "done" || status.status === "failed") {
      const state = await fetchJson(`/sessions/${saved}`);
      sessionStatus = state.status;
      renderState(state);
    } else {
      startPolling();
    }
    setStatus("Restored your last session.");
  } catch (err) {
    try { localStorage.removeItem(SESSION_STORAGE_KEY); } catch (e) { /* ignore */ }
  }
}

updateVoiceControls();
loadHealthAndEval();
restoreSession();

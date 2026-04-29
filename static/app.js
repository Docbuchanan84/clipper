const form = document.querySelector("#jobForm");
const urlInput = document.querySelector("#urlInput");
const submitButton = document.querySelector("#submitButton");
const statusPill = document.querySelector("#statusPill");
const statusText = document.querySelector("#statusText");
const jobId = document.querySelector("#jobId");
const logList = document.querySelector("#logList");
const resultPanel = document.querySelector("#resultPanel");
const outputDir = document.querySelector("#outputDir");
const outputRows = document.querySelector("#outputRows");
const openFolderButton = document.querySelector("#openFolderButton");
const copyFolderButton = document.querySelector("#copyFolderButton");
const resetScreenButton = document.querySelector("#resetScreenButton");
const closeAppButton = document.querySelector("#closeAppButton");
const downloadFullVideoInput = document.querySelector("#downloadFullVideoInput");
const saveMetadataInput = document.querySelector("#saveMetadataInput");
const captureTranscriptInput = document.querySelector("#captureTranscriptInput");
const createSummaryInput = document.querySelector("#createSummaryInput");
const outputParentInput = document.querySelector("#outputParentInput");
const videoQualityInput = document.querySelector("#videoQualityInput");
const audioQualityInput = document.querySelector("#audioQualityInput");
const savePreferencesButton = document.querySelector("#savePreferencesButton");
const transcriptSourceInput = document.querySelector("#transcriptSourceInput");
const runRecord = document.querySelector("#runRecord");
const outputHint = document.querySelector("#outputHint");

let pollTimer = null;
let currentJob = null;

downloadFullVideoInput.checked = true;
saveMetadataInput.checked = true;
captureTranscriptInput.checked = true;
createSummaryInput.checked = true;
transcriptSourceInput.value = "auto";
syncDependentOptions();
loadPreferences().then(loadLatestRun);

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  syncDependentOptions();
  if (!hasAnyOutput()) {
    setLogs(["choose at least one output before starting"]);
    return;
  }

  setBusy(true);
  setStatus("queued");
  setLogs(["queueing"]);
  resultPanel.classList.add("hidden");
  currentJob = null;

  try {
    const response = await fetch("/api/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        url: urlInput.value,
        clip_ranges: [],
        clips_only: !downloadFullVideoInput.checked,
        save_metadata: saveMetadataInput.checked,
        capture_transcript: captureTranscriptInput.checked,
        create_summary: captureTranscriptInput.checked && createSummaryInput.checked,
        output_parent: outputParentInput.value.trim(),
        video_quality: videoQualityInput.value,
        audio_quality: audioQualityInput.value,
        transcript_mode: transcriptSourceInput.value,
      }),
    });
    const payload = await response.json();
    if (!response.ok) {
      throw new Error(payload.detail || "Unable to start job.");
    }
    renderJob(payload);
    window.clearInterval(pollTimer);
    pollTimer = window.setInterval(() => pollJob(payload.id), 1600);
  } catch (error) {
    setStatus("failed");
    setLogs([error.message]);
    setBusy(false);
  }
});

for (const input of [downloadFullVideoInput, saveMetadataInput, captureTranscriptInput, createSummaryInput]) {
  input.addEventListener("change", syncDependentOptions);
}
savePreferencesButton.addEventListener("click", savePreferences);
openFolderButton.addEventListener("click", () => openPath(openFolderButton));
copyFolderButton.addEventListener("click", () => copyPath(copyFolderButton));
resetScreenButton.addEventListener("click", resetScreen);
closeAppButton.addEventListener("click", closeApp);

async function loadPreferences() {
  try {
    const response = await fetch("/api/preferences");
    const prefs = await response.json();
    outputParentInput.value = prefs.output_parent || "";
    videoQualityInput.value = prefs.video_quality || "best";
    audioQualityInput.value = prefs.audio_quality || "best";
    saveMetadataInput.checked = prefs.save_metadata !== false;
    captureTranscriptInput.checked = prefs.capture_transcript !== false;
    createSummaryInput.checked = prefs.create_summary !== false;
    transcriptSourceInput.value = prefs.transcript_mode || "auto";
    syncDependentOptions();
  } catch {
    setLogs(["preferences unavailable"]);
  }
}

async function savePreferences() {
  savePreferencesButton.disabled = true;
  try {
    const response = await fetch("/api/preferences", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        output_parent: outputParentInput.value.trim(),
        video_quality: videoQualityInput.value,
        audio_quality: audioQualityInput.value,
        save_metadata: saveMetadataInput.checked,
        capture_transcript: captureTranscriptInput.checked,
        create_summary: captureTranscriptInput.checked && createSummaryInput.checked,
        transcript_mode: transcriptSourceInput.value,
      }),
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.detail || "Unable to save preferences.");
    flashButton(savePreferencesButton, "Saved");
  } catch (error) {
    setLogs([error.message]);
  } finally {
    savePreferencesButton.disabled = false;
  }
}

async function loadLatestRun() {
  try {
    const response = await fetch("/api/latest-run");
    if (!response.ok) return;
    const latest = await response.json();
    if (!currentJob) renderJob(latest);
  } catch {
    // The latest run panel is a convenience; the app can start without it.
  }
}

async function pollJob(id) {
  const response = await fetch(`/api/jobs/${id}`);
  const payload = await response.json();
  renderJob(payload);
  if (payload.status === "completed" || payload.status === "failed") {
    window.clearInterval(pollTimer);
    pollTimer = null;
    setBusy(false);
  }
}

function renderJob(job) {
  currentJob = job;
  const label = compactJobLabel(job);
  jobId.textContent = label === "latest" ? "Latest run" : `Job ${label}`;
  setStatus(job.status);
  renderRunRecord(job);
  setLogs(job.logs.length ? job.logs : [job.status]);

  if (job.output_dir || Object.keys(job.files || {}).length) {
    resultPanel.classList.remove("hidden");
    outputDir.textContent = job.output_dir || "";
    wireActionButton(openFolderButton, job.output_dir, "folder");
    wireActionButton(copyFolderButton, job.output_dir, "folder");
    renderOutputs(job);
  }
}

function renderRunRecord(job) {
  const parts = [];
  parts.push(compactJobLabel(job) ? `Run ${compactJobLabel(job)}` : "Run pending");
  if (job.updated_at) parts.push(`updated ${formatDateTime(job.updated_at)}`);
  if (job.transcript_source) parts.push(`transcript ${sourceLabel(job.transcript_source)}`);
  if (job.transcript_word_count) parts.push(`${job.transcript_word_count.toLocaleString()} words`);
  runRecord.textContent = parts.join(" | ");
}

function compactJobLabel(job) {
  if (!job?.id) return "";
  return job.id.length > 24 ? "latest" : job.id;
}

function renderOutputs(job) {
  outputRows.innerHTML = "";
  const rows = [];
  addRow(rows, "Metadata", job.files.metadata);
  addRow(rows, "Video", job.files.video);
  addRows(rows, "Clip", job.files.clips);
  addRows(rows, "Clip metadata", job.files.clip_metadata);
  addRow(rows, "Transcript", job.files.transcript);
  addRow(rows, "Summary", job.files.summary);
  addRow(rows, "Run manifest", job.files.run);

  for (const row of rows) {
    outputRows.appendChild(createOutputRow(row.label, row.path, currentJob));
  }
}

function addRow(rows, label, path) {
  if (path) rows.push({ label, path });
}

function addRows(rows, label, paths = []) {
  for (const [index, path] of paths.entries()) {
    rows.push({ label: `${label} ${index + 1}`, path });
  }
}

function createOutputRow(label, path, job) {
  const row = document.createElement("div");
  row.className = "output-row";

  const labelNode = document.createElement("div");
  labelNode.className = "output-label";
  labelNode.textContent = label;

  const pathNode = document.createElement("div");
  pathNode.className = "output-path";
  pathNode.textContent = path;
  pathNode.title = path;

  const actions = document.createElement("div");
  actions.className = "action-group row-actions";

  const copyButton = document.createElement("button");
  copyButton.className = "link-button";
  copyButton.type = "button";
  copyButton.textContent = "Copy Path";
  wireActionButton(copyButton, path, "file");
  copyButton.addEventListener("click", () => copyPath(copyButton));

  const openButton = document.createElement("button");
  openButton.className = "link-button";
  openButton.type = "button";
  openButton.textContent = "Open File";
  wireActionButton(openButton, path, "file");
  openButton.addEventListener("click", () => openPath(openButton));

  const openFolderButton = document.createElement("button");
  openFolderButton.className = "link-button";
  openFolderButton.type = "button";
  openFolderButton.textContent = "Open Folder";
  wireActionButton(openFolderButton, path, "folder");
  openFolderButton.addEventListener("click", () => openPath(openFolderButton));

  actions.append(copyButton, openButton, openFolderButton);

  if (label === "Video" && job?.output_dir) {
    const createClipsButton = document.createElement("button");
    createClipsButton.className = "link-button create-clips-button";
    createClipsButton.type = "button";
    createClipsButton.textContent = "Create Clips";
    createClipsButton.addEventListener("click", () => openMpvClipper(createClipsButton, job.output_dir, path));
    actions.appendChild(createClipsButton);
  }

  row.append(labelNode, pathNode, actions);
  return row;
}

async function openMpvClipper(button, outputPath, videoPath) {
  button.disabled = true;
  try {
    const response = await fetch("/api/picker/open", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        output_dir: outputPath,
        video_path: videoPath,
      }),
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.detail || "Unable to open mpv.");
    flashButton(button, "Opened");
  } catch (error) {
    setLogs([...(currentJob?.logs || []), error.message]);
  } finally {
    button.disabled = false;
  }
}

function setStatus(status) {
  statusPill.className = `status-pill ${status}`;
  statusText.textContent = status.charAt(0).toUpperCase() + status.slice(1);
}

function setBusy(isBusy) {
  submitButton.disabled = isBusy || !hasAnyOutput();
  urlInput.disabled = isBusy;
  downloadFullVideoInput.disabled = isBusy;
  saveMetadataInput.disabled = isBusy;
  captureTranscriptInput.disabled = isBusy;
  createSummaryInput.disabled = isBusy || !captureTranscriptInput.checked;
  transcriptSourceInput.disabled = isBusy || !captureTranscriptInput.checked;
}

function syncDependentOptions() {
  if (!captureTranscriptInput.checked) {
    createSummaryInput.checked = false;
  }
  createSummaryInput.disabled = !captureTranscriptInput.checked;
  transcriptSourceInput.disabled = !captureTranscriptInput.checked;
  const valid = hasAnyOutput();
  outputHint.textContent = valid ? "Ready." : "Choose at least one.";
  outputHint.classList.toggle("warning", !valid);
  submitButton.disabled = !valid;
}

function hasAnyOutput() {
  return downloadFullVideoInput.checked || saveMetadataInput.checked || captureTranscriptInput.checked;
}

function setLogs(logs) {
  logList.innerHTML = "";
  for (const line of logs) {
    const item = document.createElement("li");
    item.textContent = compactLog(line);
    logList.appendChild(item);
  }
  logList.scrollTop = logList.scrollHeight;
}

function wireActionButton(button, path, kind) {
  button.disabled = !path;
  button.dataset.path = path || "";
  button.dataset.kind = kind;
}

async function openPath(button) {
  const path = button.dataset.path;
  const kind = button.dataset.kind;
  if (!path || !kind) return;

  button.disabled = true;
  try {
    const response = await fetch("/api/open", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path, kind }),
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.detail || "Unable to open output.");
  } catch (error) {
    setLogs([...(currentJob?.logs || []), error.message]);
  } finally {
    button.disabled = false;
  }
}

async function copyPath(button) {
  const path = button.dataset.path;
  if (!path) return;
  try {
    await navigator.clipboard.writeText(path);
    flashButton(button, "Copied");
  } catch {
    setLogs([...(currentJob?.logs || []), "Copy failed."]);
  }
}

function resetScreen() {
  window.clearInterval(pollTimer);
  pollTimer = null;
  currentJob = null;
  urlInput.value = "";
  resultPanel.classList.add("hidden");
  outputRows.innerHTML = "";
  outputDir.textContent = "";
  runRecord.textContent = "Ready.";
  jobId.textContent = "No job started";
  setStatus("idle");
  setLogs(["ready"]);
  setBusy(false);
}

async function closeApp() {
  closeAppButton.disabled = true;
  try {
    const response = await fetch("/api/shutdown", { method: "POST" });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.detail || "Unable to close app.");
    setLogs(["stopping clipper"]);
  } catch (error) {
    setLogs([...(currentJob?.logs || []), error.message]);
    closeAppButton.disabled = false;
  }
}

function flashButton(button, text) {
  const original = button.textContent;
  button.textContent = text;
  window.setTimeout(() => {
    button.textContent = original;
  }, 1100);
}

function compactLog(line) {
  return line.replace(/^\d{2}:\d{2}:\d{2}\s+/, "").replace(/\.$/, "").toLowerCase();
}

function formatDateTime(value) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString([], {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

function sourceLabel(value) {
  return value.replaceAll("_", " ");
}

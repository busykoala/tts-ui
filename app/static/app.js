"use strict";
const $ = (id) => document.getElementById(id);
async function apiFetch(url, options) {
  const response = await fetch(url, options);
  if (response.status === 401) {
    saveDraft();
    window.location.assign("/login");
    // Preserve the current job and history while the browser leaves the page.
    return new Promise(() => {});
  }
  return response;
}
let voices = [],
  selectedVoice = null,
  candidateVoice = null;
let busy = false,
  cancelling = false,
  activeJob = null,
  polling = false,
  loadingVoices = false;
let selection = [0, 0],
  results = [],
  statusAction = null;
let recordingNumber = 0;
const storage = {
  get(key, local = false) {
    try {
      return JSON.parse((local ? localStorage : sessionStorage).getItem(key));
    } catch {
      return null;
    }
  },
  set(key, value, local = false) {
    try {
      const target = local ? localStorage : sessionStorage;
      if (value === null) target.removeItem(key);
      else target.setItem(key, JSON.stringify(value));
    } catch {
      /* The app also works without browser storage. */
    }
  },
};

function pauseOthers(player) {
  document.querySelectorAll("audio").forEach((audio) => {
    if (audio !== player) audio.pause();
  });
}
function icon(path) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("class", "icon");
  svg.setAttribute("aria-hidden", "true");
  const line = document.createElementNS("http://www.w3.org/2000/svg", "path");
  line.setAttribute("d", path);
  svg.append(line);
  return svg;
}
function setStatus(
  message,
  {
    kind = "info",
    detail = "",
    action = null,
    label = "",
    progress = null,
  } = {},
) {
  $("status").hidden = !message;
  $("status").classList.toggle("sr-only", kind === "success");
  $("status").dataset.kind = kind;
  $("status-text").setAttribute("role", kind === "error" ? "alert" : "status");
  if ($("status-message").textContent !== message)
    $("status-message").textContent = message;
  if ($("status-detail").textContent !== detail)
    $("status-detail").textContent = detail;
  $("status-detail").hidden = !detail;
  statusAction = action;
  $("status-action").hidden = !action;
  $("status-action").textContent = label;
  $("generation-progress").hidden = progress === null;
  if (progress) {
    $("generation-progress").max = progress.total;
    $("generation-progress").value = progress.completed;
  } else $("generation-progress").removeAttribute("value");
  updateControls();
}
async function errorText(response, fallback) {
  try {
    const body = await response.json();
    if (typeof body.detail === "string") return body.detail;
    if (Array.isArray(body.detail))
      return (
        body.detail
          .map((item) => (item.msg || "").replace(/^Value error, /, ""))
          .join(" · ") || fallback
      );
  } catch {
    /* A gateway may return a non-JSON error. */
  }
  return fallback;
}
function updateControls() {
  const length = Array.from($("text-input").value).length;
  const valid =
    selectedVoice && $("text-input").value.trim() && length <= 20000;
  const hasSelection = selection[0] < selection[1];
  $("generate").disabled = busy || !valid;
  $("generate").textContent = hasSelection
    ? "Auswahl erstellen"
    : "Audio erstellen";
  $("cancel").hidden = !busy;
  $("cancel").disabled = !activeJob?.id || cancelling;
  $("char-count").textContent = hasSelection
    ? `${Array.from($("text-input").value.slice(...selection)).length.toLocaleString("de-DE")} Zeichen markiert`
    : `${length.toLocaleString("de-DE")} / 20.000 Zeichen`;
  $("char-count").parentElement.classList.toggle("invalid", length > 20000);
  $("char-count").parentElement.classList.toggle("near-limit", length >= 18000);
  $("text-input").setAttribute("aria-invalid", String(length > 20000));
}
function saveDraft() {
  storage.set(
    "qwen-draft-v1",
    {
      text: $("text-input").value,
      voiceId: selectedVoice,
    },
    true,
  );
}
function rememberJob(job) {
  activeJob = job;
  storage.set("qwen-job-v1", job);
}
function setBusy(value) {
  busy = value;
  updateControls();
}
function captureSelection() {
  selection = [$("text-input").selectionStart, $("text-input").selectionEnd];
  updateControls();
}
function applyVoice(id, persist = true) {
  const voice = voices.find((item) => item.id === id);
  if (!voice) return;
  selectedVoice = id;
  $("current-voice").textContent = voice.name;
  $("voice-trigger").setAttribute("aria-label", `Stimme: ${voice.name}`);
  updateControls();
  if (persist) saveDraft();
}
function previewVoice(id) {
  const voice = voices.find((item) => item.id === id);
  if (!voice) return;
  candidateVoice = id;
  document.querySelectorAll("[name=voice]").forEach((radio) => {
    radio.checked = radio.value === id;
  });
  $("selected-name").textContent = voice.name;
  $("preview-error").hidden = true;
  const audio = $("preview-audio");
  audio.pause();
  audio.src = `/api/voices/${encodeURIComponent(id)}/preview`;
  audio.load();
  audio.setAttribute("aria-label", `Originale Stimmprobe von ${voice.name}`);
  $("voice-apply").disabled = false;
}
function renderVoices() {
  const query = $("voice-search").value.trim().toLocaleLowerCase("de");
  const matches = voices.filter((voice) =>
    voice.name.toLocaleLowerCase("de").includes(query),
  );
  $("voices-list").replaceChildren();
  for (const voice of matches) {
    const label = document.createElement("label");
    label.className = "voice-option";
    const radio = document.createElement("input");
    radio.type = "radio";
    radio.name = "voice";
    radio.value = voice.id;
    radio.checked = voice.id === candidateVoice;
    radio.addEventListener("change", () => previewVoice(voice.id));
    const name = document.createElement("span");
    name.textContent = voice.name;
    label.append(radio, name);
    $("voices-list").append(label);
  }
  $("search-empty").hidden = matches.length > 0;
}
function openVoices() {
  $("voice-search").value = "";
  candidateVoice = selectedVoice;
  renderVoices();
  if (candidateVoice) previewVoice(candidateVoice);
  $("voice-dialog").showModal();
  $("voice-trigger").setAttribute("aria-expanded", "true");
  if (voices.length) {
    $("voice-search").focus({ preventScroll: true });
    $("voices-list")
      .querySelector("input:checked")
      ?.closest("label")
      .scrollIntoView({ block: "nearest" });
  } else $("voice-close").focus({ preventScroll: true });
}
async function loadVoices() {
  if (loadingVoices) return;
  loadingVoices = true;
  $("voice-loading").hidden = false;
  $("voice-error").hidden = true;
  $("voice-empty").hidden = true;
  try {
    const response = await apiFetch("/api/voices", {
      signal: AbortSignal.timeout(15000),
    });
    if (!response.ok) throw new Error();
    voices = (await response.json()).sort((a, b) =>
      a.name.localeCompare(b.name, "de"),
    );
    $("voice-content").hidden = !voices.length;
    if (!voices.length) {
      $("voice-empty").hidden = false;
      $("current-voice").textContent = "Keine verfügbar";
      return;
    }
    const saved = storage.get("qwen-draft-v1", true);
    applyVoice(
      voices.find((voice) => voice.id === (selectedVoice || saved?.voiceId))
        ?.id ||
        voices.find((voice) => voice.id === "ref_2037")?.id ||
        voices[0].id,
    );
    candidateVoice = selectedVoice;
    renderVoices();
    if ($("voice-dialog").open) previewVoice(candidateVoice);
  } catch {
    $("voice-error").hidden = false;
    if (!selectedVoice) $("current-voice").textContent = "Auswählen";
  } finally {
    loadingVoices = false;
    $("voice-loading").hidden = true;
    updateControls();
  }
}

function saveResults() {
  storage.set(
    "qwen-results-v1",
    results.slice(0, 2).map(({ url, view, ...item }) => item),
  );
}
function filename(item) {
  return (
    ((item.title || `Aufnahme ${item.voiceName || ""}`)
      .toLocaleLowerCase("de")
      .replace(/[^\p{L}\p{N}]+/gu, "-")
      .replace(/^-|-$/g, "") || "aufnahme") + ".mp3"
  );
}
function resultView(item) {
  const root = document.createElement("article");
  root.className = "recording";
  const title = document.createElement("h2");
  title.textContent = "Deine Aufnahme";
  title.className = "sr-only";
  const toggle = document.createElement("button");
  toggle.type = "button";
  toggle.className = "previous-toggle";
  toggle.hidden = true;
  const toggleLabel = document.createElement("span");
  toggleLabel.textContent = "Vorherige Aufnahme";
  toggle.append(icon("m9 6 6 6-6 6"), toggleLabel);
  toggle.setAttribute("aria-expanded", "false");
  const body = document.createElement("div");
  body.className = "recording-body";
  body.id = `recording-${++recordingNumber}`;
  toggle.setAttribute("aria-controls", body.id);
  const voice = document.createElement("p");
  voice.className = "recording-voice";
  voice.textContent = `${item.voiceName || "Aufnahme"}${item.selection ? " · Textauswahl" : ""}`;
  const audio = document.createElement("audio");
  audio.controls = true;
  audio.preload = "metadata";
  audio.src = item.url;
  audio.setAttribute(
    "aria-label",
    `Aufnahme mit ${item.voiceName || "der gewählten Stimme"}`,
  );
  audio.addEventListener("play", () => pauseOthers(audio));
  audio.addEventListener("pause", pruneResults);
  audio.addEventListener("ended", pruneResults);
  const playbackError = document.createElement("p");
  playbackError.className = "playback-error";
  playbackError.hidden = true;
  playbackError.setAttribute("role", "status");
  audio.addEventListener("error", () => {
    playbackError.hidden = false;
    playbackError.textContent =
      "Wiedergabe fehlgeschlagen. Bitte den Download versuchen oder die Aufnahme erneut erstellen.";
  });
  const download = document.createElement("a");
  download.className = "download";
  download.href = item.url;
  download.download = filename(item);
  download.setAttribute(
    "aria-label",
    `MP3 mit ${item.voiceName || "der gewählten Stimme"} herunterladen`,
  );
  download.textContent = "MP3 herunterladen";
  download.append(icon("M12 4v16m-6-6 6 6 6-6"));
  const heading = document.createElement("div");
  heading.className = "recording-heading";
  heading.append(voice, download);
  body.append(heading, audio, playbackError);
  root.append(title, toggle, body);
  const view = {
    root,
    title,
    toggle,
    toggleLabel,
    body,
    audio,
    expanded: false,
  };
  toggle.addEventListener("click", () => {
    view.expanded = !view.expanded;
    if (!view.expanded) audio.pause();
    body.hidden = !view.expanded;
    toggle.setAttribute("aria-expanded", String(view.expanded));
  });
  return view;
}
function renderResults() {
  $("results").hidden = !results.length;
  for (const [index, item] of results.entries()) {
    const view = item.view;
    const previous = index > 0;
    view.root.classList.toggle("previous", previous);
    view.title.hidden = previous;
    view.toggle.hidden = !previous;
    if (previous && !view.audio.paused) view.expanded = true;
    view.body.hidden = previous && !view.expanded;
    view.toggle.setAttribute("aria-expanded", String(!view.body.hidden));
    view.toggleLabel.textContent =
      index > 1 ? "Frühere Aufnahme" : "Vorherige Aufnahme";
  }
  updateControls();
}
function pruneResults() {
  // Never interrupt a playing recording when another generation completes.
  for (let index = results.length - 1; index >= 2; index--) {
    const item = results[index];
    if (!item.view.audio.paused) continue;
    item.view.root.remove();
    URL.revokeObjectURL(item.url);
    results.splice(index, 1);
  }
  saveResults();
}
async function addResult(context, audioUrl, restoring = false) {
  if (results.some((item) => item.audioUrl === audioUrl)) return;
  const response = await apiFetch(audioUrl, {
    signal: AbortSignal.timeout(60000),
  });
  if (!response.ok)
    throw new Error(
      await errorText(
        response,
        "Die fertige Aufnahme konnte nicht geladen werden.",
      ),
    );
  const blob = await response.blob();
  if (
    !blob.size ||
    !response.headers.get("Content-Type")?.startsWith("audio/mpeg")
  )
    throw new Error("Der Server lieferte keine vollständige MP3-Aufnahme.");
  if (results.some((item) => item.audioUrl === audioUrl)) return;
  const item = {
    voiceName: context.voiceName,
    title: context.title,
    selection: Boolean(context.selection),
    audioUrl,
    url: URL.createObjectURL(blob),
  };
  item.view = resultView(item);
  if (restoring) {
    results.push(item);
    $("results").append(item.view.root);
  } else {
    results.unshift(item);
    $("results").prepend(item.view.root);
  }
  pruneResults();
  renderResults();
}

function progress(job) {
  const labels = {
    queued: "Audio wartet auf die Erstellung …",
    generating: "Audio wird erstellt …",
    retrying: "Sprachserver ist beschäftigt …",
    encoding: "Aufnahme wird fertiggestellt …",
  };
  const parts =
    job.total_chunks > 0 && job.state === "generating"
      ? ` · Abschnitt ${Math.min(job.completed_chunks + 1, job.total_chunks)} von ${job.total_chunks}`
      : "";
  setStatus(labels[job.state] || "Aufnahme wird vorbereitet …", {
    detail: `${activeJob?.voiceName || ""}${parts}`,
    progress:
      job.state === "queued" || job.state === "retrying"
        ? false
        : {
            total: job.total_chunks + 1,
            completed: job.completed_chunks,
          },
  });
}
function showFailure(message, context) {
  setStatus(message, {
    kind: "error",
    action: () => submit(context),
    label: "Erneut versuchen",
  });
}
async function submit(context) {
  if (busy) return;
  rememberJob({ ...context });
  setBusy(true);
  progress({ state: "queued", completed_chunks: 0, total_chunks: 1 });
  const body = {
    text: context.text,
    voice_id: context.voiceId,
    format: "mp3",
  };
  if (context.selection)
    [body.selection_start, body.selection_end] = context.selection;
  try {
    const response = await apiFetch("/api/syntheses", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(15000),
    });
    if (!response.ok)
      throw new Error(
        await errorText(
          response,
          "Die Aufnahme konnte nicht gestartet werden.",
        ),
      );
    const job = await response.json();
    rememberJob({ ...activeJob, id: job.id });
    progress(job);
  } catch (error) {
    rememberJob(null);
    setBusy(false);
    showFailure(
      error.name === "Error"
        ? error.message
        : "Start konnte nicht bestätigt werden. Bitte Verbindung prüfen. Vor einem erneuten Versuch kann die Aufnahme bereits gestartet sein.",
      context,
    );
    return;
  }
  await pollJob();
}
function generate(selected = false) {
  if (busy) return;
  if (!selectedVoice || !$("text-input").value.trim()) return;
  const text = $("text-input").value;
  const range =
    selected && selection[0] < selection[1]
      ? selection.map((position) => Array.from(text.slice(0, position)).length)
      : null;
  if (selected && !range) return;
  saveDraft();
  const voiceName = voices.find((voice) => voice.id === selectedVoice)?.name;
  submit({
    text,
    voiceId: selectedVoice,
    voiceName,
    selection: range,
    title: `Aufnahme ${voiceName}`,
  });
}
async function pollJob() {
  if (polling || !activeJob?.id) return;
  polling = true;
  let reconnect = false;
  try {
    while (activeJob?.id) {
      const context = activeJob;
      const response = await apiFetch(`/api/syntheses/${context.id}`, {
        cache: "no-store",
        signal: AbortSignal.timeout(15000),
      });
      if (context !== activeJob) {
        reconnect = Boolean(activeJob?.id);
        return;
      }
      if (response.status === 404) {
        rememberJob(null);
        setBusy(false);
        showFailure(
          "Die Aufnahme ist abgelaufen oder der Server wurde neu gestartet. Dein Text bleibt gespeichert; bitte die Aufnahme erneut erstellen.",
          context,
        );
        return;
      }
      if (!response.ok)
        throw new Error(
          "Status konnte nicht geladen werden. Die Aufnahme läuft möglicherweise weiter.",
        );
      const job = await response.json();
      if (job.state === "failed" || job.state === "cancelled") {
        rememberJob(null);
        setBusy(false);
        if (job.state === "failed")
          showFailure(job.error || "Die Aufnahme ist fehlgeschlagen.", context);
        else setStatus("Aufnahme abgebrochen.");
        return;
      }
      if (job.state === "completed") {
        await addResult(context, job.audio_url);
        if (context !== activeJob) {
          reconnect = Boolean(activeJob?.id);
          return;
        }
        rememberJob(null);
        setBusy(false);
        setStatus("Aufnahme fertig.", { kind: "success" });
        return;
      }
      progress(job);
      await new Promise((resolve) => setTimeout(resolve, 2000));
    }
  } catch (error) {
    if (activeJob?.id)
      setStatus(
        error.name === "Error"
          ? error.message
          : "Verbindung unterbrochen. Deine Aufnahme läuft möglicherweise weiter.",
        {
          kind: "error",
          action: pollJob,
          label: "Verbindung wiederherstellen",
        },
      );
  } finally {
    polling = false;
    if (reconnect) setTimeout(pollJob, 0);
  }
}
async function cancel() {
  const context = activeJob;
  if (!context?.id || cancelling) return;
  cancelling = true;
  updateControls();
  try {
    const response = await apiFetch(`/api/syntheses/${context.id}`, {
      method: "DELETE",
      signal: AbortSignal.timeout(15000),
    });
    if (context !== activeJob) return;
    if (!response.ok && response.status !== 404) throw new Error();
    if (response.ok && (await response.json()).state === "completed") {
      await pollJob();
      return;
    }
    rememberJob(null);
    setBusy(false);
    setStatus("Aufnahme abgebrochen.");
  } catch {
    if (context === activeJob)
      setStatus(
        "Abbruch konnte nicht bestätigt werden. Bitte erneut versuchen oder den Status laden.",
        {
          kind: "error",
          action: pollJob,
          label: "Status laden",
        },
      );
  } finally {
    cancelling = false;
    updateControls();
  }
}

$("text-input").addEventListener("input", () => {
  captureSelection();
  saveDraft();
});
["select", "keyup", "pointerup", "focus"].forEach((event) =>
  $("text-input").addEventListener(event, captureSelection),
);
$("voice-trigger").addEventListener("click", openVoices);
$("voice-close").addEventListener("click", () => $("voice-dialog").close());
$("voice-dialog").addEventListener("keydown", (event) => {
  // Search inputs otherwise consume Escape to clear their query first.
  if (event.key === "Escape") {
    event.preventDefault();
    $("voice-dialog").close();
  }
});
$("voice-dialog").addEventListener("close", () => {
  $("voice-trigger").setAttribute("aria-expanded", "false");
  $("preview-audio").pause();
  candidateVoice = selectedVoice;
  $("voice-trigger").focus({ preventScroll: true });
});
$("voice-apply").addEventListener("click", () => {
  applyVoice(candidateVoice);
  $("voice-dialog").close();
});
$("voice-search").addEventListener("input", renderVoices);
$("voice-retry").addEventListener("click", loadVoices);
$("preview-retry").addEventListener("click", () =>
  previewVoice(candidateVoice),
);
$("preview-audio").addEventListener("play", () =>
  pauseOthers($("preview-audio")),
);
$("preview-audio").addEventListener("error", () => {
  if ($("preview-audio").getAttribute("src")) $("preview-error").hidden = false;
});
$("generate").addEventListener("click", () =>
  generate(selection[0] < selection[1]),
);
$("cancel").addEventListener("click", cancel);
$("status-action").addEventListener("click", () => statusAction?.());

(async function initialize() {
  const saved = storage.get("qwen-draft-v1", true);
  if (saved && typeof saved.text === "string") {
    $("text-input").value = saved.text;
  }
  const pending = storage.get("qwen-job-v1");
  if (
    pending &&
    /^[a-f0-9]{32}$/.test(pending.id) &&
    typeof pending.text === "string"
  ) {
    rememberJob(pending);
    setBusy(true);
    setStatus("Verbindung zur laufenden Aufnahme wird hergestellt …", {
      detail: pending.voiceName || "",
    });
  }
  updateControls();
  const restoreResults = async () => {
    const history = storage.get("qwen-results-v1");
    let unavailable = false;
    if (Array.isArray(history))
      for (const item of history.slice(0, 2)) {
        if (
          !item ||
          !/^\/api\/syntheses\/[a-f0-9]{32}\/audio$/.test(item.audioUrl)
        )
          continue;
        try {
          await addResult(item, item.audioUrl, true);
        } catch {
          unavailable = true;
        }
      }
    saveResults();
    if (unavailable && !busy && !results.length)
      setStatus(
        "Eine frühere Aufnahme ist abgelaufen oder nicht erreichbar. Dein Text bleibt gespeichert.",
      );
  };
  // Reconnect independently of old downloads or the voice catalog.
  await Promise.allSettled([
    loadVoices(),
    restoreResults(),
    activeJob?.id ? pollJob() : Promise.resolve(),
  ]);
})();

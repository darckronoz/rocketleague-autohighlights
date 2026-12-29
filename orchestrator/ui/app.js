"use strict";

// How often the page asks the server where the run is.
const POLL_MS = 3000;
// The text settings written over several lines.
const MULTILINE = new Set(["metadata.learning", "metadata.shorts.caption", "metadata.top.call"]);
const STAGE_LABELS = {
  downloader: "Matches waiting for download",
  renderer: "Matches waiting for render",
  editor: "Videos waiting for edit",
  metadata: "Videos waiting for thumbnail and title",
  uploader: "Videos waiting for upload",
};
const OTHER_LABELS = [
  ["processing", "Videos processing on YouTube"],
  ["uploaded", "Videos uploaded, files not cleaned yet"],
  ["cleaned", "Videos cleaned"],
  ["waiting_for_user", "Videos waiting for you"],
  ["incomplete", "Videos that lost a match, waiting for another"],
  ["failed_videos", "Videos failed"],
  ["failed_matches", "Matches failed"],
  ["unused_replays", "Replays saved until their player has enough for a video"],
];

const SHORT_LABELS = [
  ["pending", "Waiting to be made, before their video's edit"],
  ["rendered", "Waiting for their text and package"],
  ["ready", "Waiting for their upload to YouTube"],
  ["processing", "Processing on YouTube"],
  ["uploaded", "Uploaded to YouTube"],
  ["blocked", "Blocked: never made, and their video is past its edit"],
];
const SKIP_LABELS = {
  no_eligible_goals: "Skipped: no goal of the player's to show",
  under_min_length: "Skipped: too short",
  no_trustworthy_goals: "Skipped: goals not captured",
};
const FAILED_LABELS = {
  render: "Failed while being made",
  metadata: "Failed while getting their text and package",
  upload: "Failed while being uploaded to YouTube",
};

const TOP_NEEDS = {
  record: "its clips recorded",
  edit: "its video made",
  metadata: "its thumbnail and title",
  upload: "its upload to YouTube",
  goals: "more goals: too few are left to replace those dropped",
};

const page = {
  connection: document.getElementById("connection"),
  checkState: document.getElementById("check-state"),
  checkStart: document.getElementById("check-start"),
  checkFound: document.getElementById("check-found"),
  checkProblems: document.getElementById("check-problems"),
  runState: document.getElementById("run-state"),
  runDetails: document.getElementById("run-details"),
  question: document.getElementById("question"),
  dbError: document.getElementById("db-error"),
  startForm: document.getElementById("start-form"),
  videos: document.getElementById("videos"),
  start: document.getElementById("start"),
  startProblems: document.getElementById("start-problems"),
  counts: document.getElementById("counts"),
  shorts: document.getElementById("shorts"),
  shortsCounts: document.getElementById("shorts-counts"),
  shortsReady: document.getElementById("shorts-ready"),
  shortsPackages: document.getElementById("shorts-packages"),
  tops: document.getElementById("tops"),
  topsState: document.getElementById("tops-state"),
  topsCounts: document.getElementById("tops-counts"),
  settingsNew: document.getElementById("settings-new"),
  settingsRunning: document.getElementById("settings-running"),
  settingsMessage: document.getElementById("settings-message"),
  settingsProblems: document.getElementById("settings-problems"),
  settingsForm: document.getElementById("settings-form"),
  settingsFields: document.getElementById("settings-fields"),
  save: document.getElementById("save"),
  reload: document.getElementById("reload"),
};

// The settings form: the schema it was drawn from, and the version of settings.toml it was loaded from.
const form = { schema: null, version: "", dirty: false };
let runState = "idle";

async function api(method, path, body) {
  const options = { method, headers: {} };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  let data = null;
  try {
    data = await response.json();
  } catch {
    // An answer that isn't JSON, such as an unexpected server error: the status says enough.
  }
  return { ok: response.ok, status: response.status, data };
}

// What a failed answer says, as a list of problems.
function problemsOf(answer) {
  const detail = answer.data && answer.data.detail;
  if (typeof detail === "string") return [detail];
  if (detail && Array.isArray(detail.problems)) return detail.problems;
  if (Array.isArray(detail)) return detail.map((error) => `${error.loc.slice(1).join(".")}: ${error.msg}`);
  return [`The server answered ${answer.status}.`];
}

function showList(list, items) {
  list.replaceChildren(...items.map((item) => element("li", item)));
  list.hidden = items.length === 0;
}

function showText(node, text) {
  node.textContent = text || "";
  node.hidden = !text;
}

function element(tag, text) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  return node;
}

function duration(since) {
  const seconds = Math.max(0, Math.round((Date.now() - new Date(since).getTime()) / 1000));
  const hours = Math.floor(seconds / 3600);
  const minutes = String(Math.floor((seconds % 3600) / 60)).padStart(2, "0");
  return `${hours}:${minutes}:${String(seconds % 60).padStart(2, "0")}`;
}

function clockTime(when) {
  return new Date(when).toLocaleString();
}

// Start and Check: either starts something only while nothing is in progress.
function disableStarts(disabled) {
  page.start.disabled = disabled;
  page.checkStart.disabled = disabled;
}

// Ask the server to start what `path` starts, and show the problems in `problems` if it refuses.
async function launch(path, problems, body) {
  disableStarts(true);
  showList(problems, []);
  try {
    const answer = await api("POST", path, body);
    if (answer.ok) {
      showStatus(answer.data);
      return;
    }
    showList(problems, problemsOf(answer));
  } catch (error) {
    showList(problems, [`Can't reach the page's server: ${error.message}`]);
  }
  disableStarts(runState !== "idle");
}

// --- Whether everything is ready ------------------------------------------------------------------------------------

function describeCheck(check) {
  const at = check.checked_at ? new Date(check.checked_at).toLocaleTimeString() : "";
  if (check.state === "checking") return "Checking that everything is ready…";
  if (check.state === "ready") return `Ready: everything passed the check at ${at}.`;
  if (check.state === "attention" && check.cause === "check") {
    return `Needs attention: the check at ${at} found what's below. Fix it, then run the check again.`;
  }
  if (check.state === "attention") {
    return "Needs attention: the last run from this page had a problem. Run the check again to see what's wrong.";
  }
  return "Not checked since the page's server started.";
}

function showCheck(check) {
  page.checkState.dataset.state = check.state;
  page.checkState.textContent = describeCheck(check);
  showList(page.checkFound, check.problems);
}

page.checkStart.addEventListener("click", () => launch("/api/checks", page.checkProblems));

// --- Where the run is -------------------------------------------------------------------------------------------

function describeState(status) {
  const run = status.run;
  if (status.state === "idle") return "Idle: no run in progress.";
  if (status.state === "starting") return "Starting: checking the settings, Docker and the DB.";
  if (!run) return "A run, check or job is in progress.";
  if (run.mode === "check") return run.job ? `Check of the ${run.job} in progress.` : "Check in progress.";
  if (run.mode === "job") return `Job ${run.job} in progress.`;
  return "Run in progress.";
}

function showRun(status) {
  runState = status.state;
  page.runState.dataset.state = status.state;
  page.runState.textContent = describeState(status);

  const run = status.run;
  const details = [];
  if (run) {
    details.push(["Started", `${clockTime(run.started_at)} (${duration(run.started_at)} ago)`]);
    if (run.videos !== null) details.push(["Videos on YouTube", `${run.videos_made ?? 0} of ${run.videos}`]);
    if (run.batch !== null) details.push(["Batch", String(run.batch)]);
    if (run.step) details.push(["Step", `${run.step} (for ${duration(run.step_started_at)})`]);
  }
  page.runDetails.replaceChildren(...details.flatMap(([term, value]) => [element("dt", term), element("dd", value)]));
  page.runDetails.hidden = details.length === 0;

  showText(page.question, run && run.question
    ? `Waiting for your answer in a pop-up on the desktop:\n${run.question}` : "");
  showText(page.dbError, status.db_error);
  disableStarts(status.state !== "idle");
  page.settingsRunning.hidden = status.state === "idle";
}

function showRows(table, rows) {
  table.replaceChildren(...rows.map(([label, count]) => {
    const row = element("tr");
    // A count the server can't give, such as the replays saved while the scraper's settings have a problem.
    row.append(element("td", label), element("td", count === null ? "—" : String(count)));
    return row;
  }));
}

function showCounts(counts) {
  if (!counts) {
    page.counts.replaceChildren();
    return;
  }
  showRows(page.counts, [
    ...counts.stages.map((stage) => [STAGE_LABELS[stage.job] || stage.job, stage.waiting]),
    ...OTHER_LABELS.map(([key, label]) => [label, counts[key]]),
  ]);
}

function showShorts(shorts) {
  page.shorts.hidden = !shorts;
  if (!shorts) return;
  const byReason = (labels, counts) => Object.entries(counts).map(([key, count]) => [labels[key] || key, count]);
  showRows(page.shortsCounts, [
    ...SHORT_LABELS.map(([key, label]) => [label, shorts[key]]),
    ...byReason(SKIP_LABELS, shorts.skipped),
    ...byReason(FAILED_LABELS, shorts.failed),
  ]);
  const packages = shorts.packages || [];
  page.shortsReady.hidden = packages.length === 0;
  page.shortsPackages.replaceChildren(
    ...packages.flatMap((each) => [element("dt", each.title), element("dd", each.folder)]));
}

function describeTops(tops) {
  const off = tops.enabled === false ? " The runs don't make tops: top.enabled is off." : "";
  if (tops.enabled === null) return "The settings of the tops have a problem.";
  if (tops.in_progress) return `Top ${tops.in_progress.number} needs ${TOP_NEEDS[tops.in_progress.needs]}.${off}`;
  return `The next top is made once ${tops.goals_needed} goals wait for it.${off}`;
}

function showTops(tops) {
  page.tops.hidden = !tops;
  if (!tops) return;
  page.topsState.textContent = describeTops(tops);
  const needed = tops.goals_needed === null ? "" : ` of ${tops.goals_needed}`;
  showRows(page.topsCounts, [
    ["Goals waiting for the next top", `${tops.goals_waiting}${needed}`],
    ["Tops processing on YouTube", tops.processing],
    ["Tops uploaded to YouTube", tops.uploaded],
    ["Tops YouTube could not process", tops.failed],
  ]);
}

function showStatus(status) {
  showCheck(status.check);
  showRun(status);
  showCounts(status.counts);
  showShorts(status.shorts);
  showTops(status.tops);
}

async function poll() {
  try {
    const answer = await api("GET", "/api/status");
    if (!answer.ok) throw new Error(problemsOf(answer).join(" "));
    showStatus(answer.data);
    showText(page.connection, "");
  } catch (error) {
    disableStarts(true);
    showText(page.connection, `Can't reach the page's server: ${error.message}. Is ui_server.py running?`);
  } finally {
    setTimeout(poll, POLL_MS);
  }
}

page.startForm.addEventListener("submit", (event) => {
  event.preventDefault();
  launch("/api/runs", page.startProblems, { videos: Number(page.videos.value) });
});

// --- Settings ---------------------------------------------------------------------------------------------------

function resolve(schema) {
  if (!schema.$ref) return schema;
  return form.schema.$defs[schema.$ref.split("/").pop()];
}

function inputFor(path, schema, value) {
  let input;
  if (schema.type === "boolean") {
    input = element("input");
    input.type = "checkbox";
    input.checked = value === true;
  } else if (schema.type === "integer" || schema.type === "number") {
    input = element("input");
    input.type = "number";
    input.step = schema.type === "integer" ? "1" : "any";
    if (schema.minimum !== undefined) input.min = schema.minimum;
    if (schema.maximum !== undefined) input.max = schema.maximum;
    input.value = value ?? "";
  } else if (schema.type === "array") {
    input = element("textarea");
    const items = Array.isArray(value) ? value : [];
    input.rows = Math.min(Math.max(items.length, 2), 12);
    input.value = items.join("\n");
  } else if (schema.enum) {
    input = element("select");
    input.append(...schema.enum.map((option) => element("option", option)));
    input.value = value ?? "";
  } else if (MULTILINE.has(path)) {
    input = element("textarea");
    input.rows = 4;
    input.value = value ?? "";
  } else {
    input = element("input");
    input.type = "text";
    input.value = value ?? "";
  }
  input.id = `setting-${path}`;
  input.dataset.path = path;
  return input;
}

function fieldFor(path, key, schema, value) {
  const field = element("div");
  field.className = "field";
  const label = element("label", key);
  label.htmlFor = `setting-${path}`;
  field.append(label, inputFor(path, schema, value));
  if (schema.type === "array") field.append(Object.assign(element("span", "One per line."), { className: "hint" }));
  return field;
}

function fieldsetFor(path, schema, values) {
  const fieldset = element("fieldset");
  fieldset.append(element("legend", path));
  const nested = [];
  for (const [key, property] of Object.entries(schema.properties)) {
    const resolved = resolve(property);
    const childPath = `${path}.${key}`;
    const value = values ? values[key] : undefined;
    if (resolved.type === "object") nested.push(fieldsetFor(childPath, resolved, value));
    else fieldset.append(fieldFor(childPath, key, resolved, value));
  }
  fieldset.append(...nested);
  return fieldset;
}

function drawSettings(answer) {
  form.schema = answer.json_schema;
  form.version = answer.version;
  form.dirty = false;
  const values = answer.values || {};
  page.settingsFields.replaceChildren(...Object.entries(form.schema.properties).map(
    ([section, property]) => fieldsetFor(section, resolve(property), values[section])));
  page.settingsNew.hidden = answer.exists;
  page.settingsForm.hidden = false;
  const videoCount = values.run && values.run.video_count;
  if (!page.videos.value && Number.isInteger(videoCount)) page.videos.value = videoCount;
}

function readInput(schema, input) {
  if (schema.type === "boolean") return input.checked;
  if (schema.type === "integer" || schema.type === "number") return input.value === "" ? null : Number(input.value);
  if (schema.type === "array") {
    const lines = input.value.split("\n").filter((line) => line.trim() !== "");
    const numbers = ["integer", "number"].includes(resolve(schema.items || {}).type);
    return numbers ? lines.map((line) => Number(line.trim())) : lines;
  }
  return input.value;
}

function readSettings(path, schema) {
  const values = {};
  for (const [key, property] of Object.entries(schema.properties)) {
    const resolved = resolve(property);
    const childPath = path ? `${path}.${key}` : key;
    if (resolved.type === "object") {
      values[key] = readSettings(childPath, resolved);
    } else {
      values[key] = readInput(resolved, document.getElementById(`setting-${childPath}`));
    }
  }
  return values;
}

async function loadSettings() {
  showText(page.settingsMessage, "");
  showList(page.settingsProblems, []);
  try {
    const answer = await api("GET", "/api/settings");
    if (answer.ok) {
      drawSettings(answer.data);
    } else {
      page.settingsForm.hidden = true;
      showList(page.settingsProblems, problemsOf(answer));
    }
  } catch (error) {
    showList(page.settingsProblems, [`Can't reach the page's server: ${error.message}`]);
  }
}

page.settingsForm.addEventListener("input", () => {
  form.dirty = true;
});

page.settingsForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  page.save.disabled = true;
  showText(page.settingsMessage, "");
  showList(page.settingsProblems, []);
  try {
    const answer = await api("PUT", "/api/settings", { values: readSettings("", form.schema), version: form.version });
    if (answer.ok) {
      form.version = answer.data.version;
      form.dirty = false;
      page.settingsNew.hidden = true;
      showText(page.settingsMessage, `Saved at ${new Date().toLocaleTimeString()}.`);
    } else {
      showList(page.settingsProblems, problemsOf(answer));
    }
  } catch (error) {
    showList(page.settingsProblems, [`Can't reach the page's server: ${error.message}`]);
  } finally {
    page.save.disabled = false;
  }
});

page.reload.addEventListener("click", () => {
  if (form.dirty && !window.confirm("Discard the changes you haven't saved?")) return;
  loadSettings();
});

window.addEventListener("beforeunload", (event) => {
  if (form.dirty) event.preventDefault();
});

poll();
loadSettings();

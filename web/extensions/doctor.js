import { app } from "/scripts/app.js";
import { api } from "/scripts/api.js";

const PANEL_ID = "comfyui-doctor-panel";
const OUTPUT_ID = "comfyui-doctor-output";
const PRO_KEY = "comfyui-doctor-pro-enabled";
const PRO_ACTIONS_ID = "comfyui-doctor-pro-actions";
const PRO_PROGRESS_ID = "comfyui-doctor-progress";
const PRO_PROGRESS_BAR_ID = "comfyui-doctor-progress-bar";
const PRO_PROGRESS_LABEL_ID = "comfyui-doctor-progress-label";
const PRO_ACTIONS_ROW_ID = "comfyui-doctor-pro-action-row";
const PRO_DETAILS_ID = "comfyui-doctor-pro-details";
const PRO_STRUCTURE_ID = "comfyui-doctor-pro-structure";
const PRO_CURRENT_ID = "comfyui-doctor-pro-current";
const DEV_LEASE_KEY = "comfyui-doctor-dev-lease-enabled";
const DEV_LAST_PACKAGE_KEY = "comfyui-doctor-last-package-id";
const DEV_SECTION_ID = "comfyui-doctor-dev-lease";
const DEV_BODY_ID = "comfyui-doctor-dev-body";
const DEV_TOGGLE_ID = "doctor-dev-toggle";
const DEV_PACKAGE_ID = "doctor-dev-package-id";
const DEV_EXPIRES_ID = "doctor-dev-expires-at";
const DEV_KEY_ID = "doctor-dev-key";
const DEV_LIST_ID = "doctor-dev-package-list";
const PENDING_WORKFLOW_KEY = "doctor_pending_workflow";
let currentJobId = null;
let currentExportJobId = null;
let currentFile = null;
let currentUploadToken = null;
let pollingTimer = null;
let exportPollingTimer = null;
let lastJobLogLen = 0;
const IMPORT_PROGRESS_WEIGHTS = {
  PLAN_UPLOAD: 20,
  APPLY_UPLOAD: 10,
};
let importProgress = null;

function ensureStyles() {
  if (document.getElementById("comfyui-doctor-style")) {
    return;
  }
  const link = document.createElement("link");
  link.id = "comfyui-doctor-style";
  link.rel = "stylesheet";
  const cssUrl = new URL("../doctor.css", import.meta.url).toString();
  link.href = cssUrl;
  document.head.appendChild(link);
}

function ensurePanel() {
  let panel = document.getElementById(PANEL_ID);
  if (panel) {
    return panel;
  }

  panel = document.createElement("div");
  panel.id = PANEL_ID;
  panel.innerHTML = `
    <div class="doctor-header">
      <span>ComfyUI Doctor</span>
      <label class="doctor-pro-toggle">
        <span class="doctor-pro-pill">PRO</span>
        <input type="checkbox" id="doctor-pro-toggle" />
        <span class="doctor-pro-slider"></span>
      </label>
      <button id="doctor-close">×</button>
    </div>
    <div class="doctor-actions">
      <button data-action="analyze">Analyze</button>
      <button data-action="lock">Lockfile</button>
      <button data-action="pack">Export Pack</button>
      <button data-action="preflight">Preflight</button>
    </div>
    <div class="doctor-actions doctor-pro-actions" id="${PRO_ACTIONS_ID}">
      <button data-action="pro-import">Импорт/Загрузить</button>
      <button data-action="pro-export">Экспорт/Сохранить</button>
    </div>
    <div class="doctor-dev" id="${DEV_SECTION_ID}">
      <label class="doctor-dev-toggle">
        <span>Activate (Dev)</span>
        <input type="checkbox" id="${DEV_TOGGLE_ID}" />
        <span class="doctor-dev-slider"></span>
      </label>
      <div class="doctor-dev-body" id="${DEV_BODY_ID}">
        <label>package_id</label>
        <input id="${DEV_PACKAGE_ID}" placeholder="package id" list="${DEV_LIST_ID}" />
        <datalist id="${DEV_LIST_ID}"></datalist>
        <label>expires_at</label>
        <input id="${DEV_EXPIRES_ID}" placeholder="DD.MM.YYYY,HH:MM" />
        <label>key</label>
        <input id="${DEV_KEY_ID}" placeholder="hex key" />
        <div class="doctor-dev-actions">
          <button data-action="dev-refresh">Refresh</button>
          <button data-action="dev-save">Save</button>
        </div>
      </div>
    </div>
    <div class="doctor-progress" id="${PRO_PROGRESS_ID}">
      <div class="doctor-progress-bar" id="${PRO_PROGRESS_BAR_ID}"></div>
      <span class="doctor-progress-label" id="${PRO_PROGRESS_LABEL_ID}">0%</span>
    </div>
    <div class="doctor-pro-details" id="${PRO_DETAILS_ID}">
      <div class="doctor-pro-structure">
        <div class="doctor-pro-label">Contents</div>
        <ul id="${PRO_STRUCTURE_ID}"></ul>
      </div>
      <div class="doctor-pro-current" id="${PRO_CURRENT_ID}">Now: —</div>
    </div>
    <div class="doctor-actions doctor-pro-actions" id="${PRO_ACTIONS_ROW_ID}">
      <button data-action="pro-cancel">Отменить</button>
      <button data-action="pro-fix">Исправить проблемы</button>
    </div>
    <pre id="${OUTPUT_ID}">{}</pre>
  `;
  document.body.appendChild(panel);

  panel.querySelector("#doctor-close").addEventListener("click", () => {
    panel.classList.remove("open");
  });

  const proToggle = panel.querySelector("#doctor-pro-toggle");
  if (proToggle) {
    proToggle.addEventListener("change", (event) => {
      const enabled = event.target.checked;
      setProEnabled(enabled);
      updateProUI(panel, enabled);
    });
  }

  const devToggle = panel.querySelector(`#${DEV_TOGGLE_ID}`);
  if (devToggle) {
    devToggle.addEventListener("change", (event) => {
      const enabled = event.target.checked;
      setDevLeaseEnabled(enabled);
      updateDevUI(panel, enabled);
    });
  }

  return panel;
}

function setOutput(data) {
  const pre = document.getElementById(OUTPUT_ID);
  if (!pre) return;
  pre.textContent = typeof data === "string" ? data : JSON.stringify(data, null, 2);
}

function appendOutput(message) {
  log(message);
}

function ts() {
  const now = new Date();
  return now.toTimeString().split(" ")[0];
}

function resetLog(title) {
  const pre = document.getElementById(OUTPUT_ID);
  if (!pre) return;
  pre.textContent = `[${ts()}] ${title}\n`;
}

function log(line) {
  const pre = document.getElementById(OUTPUT_ID);
  if (!pre) return;
  const hasTimestamp = line.startsWith("[");
  const prefix = pre.textContent
    ? pre.textContent.endsWith("\n")
      ? pre.textContent
      : `${pre.textContent}\n`
    : "";
  pre.textContent = `${prefix}${hasTimestamp ? line : `[${ts()}] ${line}`}\n`;
}

function logJson(label, obj) {
  log(label);
  log(JSON.stringify(obj, null, 2));
}

function getProEnabled() {
  return localStorage.getItem(PRO_KEY) === "true";
}

function setProEnabled(value) {
  localStorage.setItem(PRO_KEY, value ? "true" : "false");
}

function getDevLeaseEnabled() {
  return localStorage.getItem(DEV_LEASE_KEY) === "true";
}

function setDevLeaseEnabled(value) {
  localStorage.setItem(DEV_LEASE_KEY, value ? "true" : "false");
}

function getLastPackageId() {
  return localStorage.getItem(DEV_LAST_PACKAGE_KEY) || "";
}

function setLastPackageId(value) {
  if (!value) return;
  localStorage.setItem(DEV_LAST_PACKAGE_KEY, value);
}

function sanitizeWorkflowName(name) {
  if (!name) return "workflow";
  const cleaned = name.replace(/[\\/:*?"<>|]/g, "_").trim().replace(/[. ]+$/g, "");
  return cleaned.slice(0, 80) || "workflow";
}

function bytesToHex(bytes) {
  return Array.from(bytes)
    .map((b) => b.toString(16).padStart(2, "0"))
    .join(" ");
}

function bytesToAsciiSafe(bytes) {
  return Array.from(bytes)
    .map((b) => (b >= 32 && b <= 126 ? String.fromCharCode(b) : "."))
    .join("");
}

function firstNonWhitespaceByte(bytes) {
  for (const b of bytes) {
    if (b === 9 || b === 10 || b === 13 || b === 32) {
      continue;
    }
    return b;
  }
  return null;
}

const DOCTOR_MAGIC_V2 = "COMFYUI_DOCTOR";
const DOCTOR_MAGIC_V1 = "COMFYUI_DOCTO";

function startsWithMagic(bytes, magic) {
  if (bytes.length < magic.length) return false;
  const magicBytes = new TextEncoder().encode(magic);
  return magicBytes.every((b, idx) => bytes[idx] === b);
}

function detectMagic(bytes) {
  const startsWithMagicV2 = startsWithMagic(bytes, DOCTOR_MAGIC_V2);
  const startsWithMagicV1 = startsWithMagic(bytes, DOCTOR_MAGIC_V1);
  return {
    startsWithMagicV2,
    startsWithMagicV1,
    detected: startsWithMagicV2 ? "v2" : startsWithMagicV1 ? "v1" : null,
  };
}

async function sha256Hex(buffer) {
  const digest = await crypto.subtle.digest("SHA-256", buffer);
  const bytes = new Uint8Array(digest);
  return Array.from(bytes)
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

function getWorkflowName() {
  const selectors = [
    "#workflow-name",
    ".workflow-name",
    ".comfyui-workflow-name",
    "[data-testid='workflow-name']",
  ];
  for (const selector of selectors) {
    const el = document.querySelector(selector);
    if (el && el.textContent) {
      return sanitizeWorkflowName(el.textContent);
    }
  }
  return "workflow";
}

function setProgress(percent, label) {
  const progress = document.getElementById(PRO_PROGRESS_ID);
  const bar = document.getElementById(PRO_PROGRESS_BAR_ID);
  const text = document.getElementById(PRO_PROGRESS_LABEL_ID);
  if (!progress) return;
  const clamped = Math.max(0, Math.min(100, Math.round(percent)));
  progress.classList.add("visible");
  if (bar) {
    bar.style.width = `${clamped}%`;
  }
  if (text) {
    text.textContent = label ? `${label} (${clamped}%)` : `${clamped}%`;
  }
}

function hideProgress() {
  const progress = document.getElementById(PRO_PROGRESS_ID);
  if (!progress) return;
  progress.classList.remove("visible");
}

function initImportProgress() {
  importProgress = {
    active: true,
    stage: "plan_upload",
    planUploadPercent: 0,
    applyUploadPercent: 0,
    jobPercent: 0,
    lastOverallPercent: 0,
    hasApplyUpload: false,
    baseForJob: IMPORT_PROGRESS_WEIGHTS.PLAN_UPLOAD,
  };
}

function clearImportProgress() {
  importProgress = null;
}

function computeImportOverall(progress) {
  if (!progress) return 0;
  const planWeight = IMPORT_PROGRESS_WEIGHTS.PLAN_UPLOAD;
  const applyWeight = progress.hasApplyUpload ? IMPORT_PROGRESS_WEIGHTS.APPLY_UPLOAD : 0;
  const baseForJob = progress.baseForJob ?? planWeight + applyWeight;
  let computed = 0;
  if (progress.stage === "plan_upload") {
    computed = Math.round((progress.planUploadPercent * planWeight) / 100);
  } else if (progress.stage === "plan_analyze") {
    computed = planWeight;
  } else if (progress.stage === "apply_upload") {
    computed = planWeight + Math.round((progress.applyUploadPercent * applyWeight) / 100);
  } else if (progress.stage === "job" || progress.stage === "done") {
    computed =
      baseForJob + Math.round((progress.jobPercent * (100 - baseForJob)) / 100);
  }
  progress.lastOverallPercent = Math.max(progress.lastOverallPercent, computed);
  return progress.lastOverallPercent;
}

function updateImportProgress(label) {
  if (!importProgress) return;
  const overall = computeImportOverall(importProgress);
  setProgress(overall, label);
}

function updateStructurePreview(lines) {
  const list = document.getElementById(PRO_STRUCTURE_ID);
  if (!list) return;
  list.innerHTML = "";
  if (!lines || !lines.length) {
    const li = document.createElement("li");
    li.textContent = "—";
    list.appendChild(li);
    return;
  }
  for (const line of lines) {
    const li = document.createElement("li");
    li.textContent = line;
    list.appendChild(li);
  }
}

function updateCurrentItem(name, percent) {
  const current = document.getElementById(PRO_CURRENT_ID);
  if (!current) return;
  if (!name) {
    current.textContent = "Now: —";
    return;
  }
  const suffix = Number.isFinite(percent) ? ` ${percent}%` : "";
  current.textContent = `Now: ${name}${suffix}`;
}

function getDevField(id) {
  return document.getElementById(id);
}

function getDevValues() {
  return {
    packageId: getDevField(DEV_PACKAGE_ID)?.value.trim() || "",
    expiresAt: getDevField(DEV_EXPIRES_ID)?.value.trim() || "",
    key: getDevField(DEV_KEY_ID)?.value.trim() || "",
  };
}

function setDevValues(lease) {
  if (!lease) return;
  const packageInput = getDevField(DEV_PACKAGE_ID);
  const expiresInput = getDevField(DEV_EXPIRES_ID);
  const keyInput = getDevField(DEV_KEY_ID);
  if (packageInput && lease.package_id) {
    packageInput.value = lease.package_id;
  }
  if (expiresInput && lease.expires_at) {
    expiresInput.value = lease.expires_at;
  }
  if (keyInput && lease.key) {
    keyInput.value = lease.key;
  }
}

function updateDevUI(panel, enabled) {
  const section = panel.querySelector(`#${DEV_SECTION_ID}`);
  const body = panel.querySelector(`#${DEV_BODY_ID}`);
  const toggle = panel.querySelector(`#${DEV_TOGGLE_ID}`);
  if (toggle) {
    toggle.checked = enabled;
  }
  if (section) {
    section.style.display = getProEnabled() ? "grid" : "none";
  }
  if (body) {
    body.style.display = enabled ? "grid" : "none";
  }
}

function updateProUI(panel, enabled) {
  const toggle = panel.querySelector("#doctor-pro-toggle");
  if (toggle) {
    toggle.checked = enabled;
  }
  const proActions = panel.querySelector(`#${PRO_ACTIONS_ID}`);
  const proRow = panel.querySelector(`#${PRO_ACTIONS_ROW_ID}`);
  if (proActions) {
    proActions.style.display = enabled ? "grid" : "none";
  }
  if (proRow) {
    proRow.style.display = "none";
  }
  if (!enabled) {
    hideProgress();
  }
  updateStructurePreview([]);
  updateCurrentItem(null, null);
  updateDevUI(panel, getDevLeaseEnabled());
}

function resolveApiUrl(path) {
  if (api?.apiURL && typeof api.apiURL === "function") {
    return api.apiURL(path);
  }
  if (api?.apiRoot) {
    const normalized = path.startsWith("/") ? path.slice(1) : path;
    return `${api.apiRoot}${normalized}`;
  }
  return path;
}

function postFormWithUploadProgress(path, formData, onProgress) {
  const url = resolveApiUrl(path);
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url);
    xhr.responseType = "json";
    xhr.upload.onprogress = (event) => {
      if (!onProgress || !event.lengthComputable) {
        return;
      }
      const percent = Math.min(
        100,
        Math.max(0, Math.floor((event.loaded / event.total) * 100))
      );
      onProgress(percent, event.loaded, event.total);
    };
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        if (xhr.response && typeof xhr.response === "object") {
          resolve(xhr.response);
          return;
        }
        try {
          resolve(JSON.parse(xhr.responseText));
        } catch (error) {
          reject(new Error("Invalid JSON response"));
        }
        return;
      }
      reject(new Error(xhr.responseText || `Request failed: ${xhr.status}`));
    };
    xhr.onerror = () => reject(new Error("Network error"));
    xhr.send(formData);
  });
}

async function postJson(path, payload) {
  const response = await api.fetchApi(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    const text = await response.text();
    throw new Error(text || `Request failed: ${response.status}`);
  }
  return response.json();
}

async function fetchDevLease(packageId) {
  const response = await api.fetchApi(
    `/doctor/pro/lease/dev/${encodeURIComponent(packageId)}`
  );
  if (!response.ok) {
    const text = await response.text();
    throw new Error(text || `Request failed: ${response.status}`);
  }
  return response.json();
}

async function saveDevLease(packageId, expiresAt, key) {
  return postJson(`/doctor/pro/lease/dev/${encodeURIComponent(packageId)}`, {
    expires_at: expiresAt,
    key,
  });
}

async function refreshProtectedList() {
  const response = await api.fetchApi("/doctor/pro/protected/list");
  if (!response.ok) {
    return [];
  }
  const data = await response.json();
  return data.packages || [];
}

async function updateProtectedDatalist() {
  const list = document.getElementById(DEV_LIST_ID);
  if (!list) return;
  const packages = await refreshProtectedList();
  list.innerHTML = "";
  for (const item of packages) {
    const option = document.createElement("option");
    option.value = item;
    list.appendChild(option);
  }
}

function extractWorkflow(parsed) {
  if (!parsed || typeof parsed !== "object") {
    return null;
  }
  const workflow = parsed.workflow_json ?? parsed.workflow ?? parsed;
  if (!workflow || typeof workflow !== "object") {
    return null;
  }
  return workflow;
}

async function loadWorkflowFromFile(file) {
  try {
    const text = await file.text();
    const parsed = JSON.parse(text);
    return extractWorkflow(parsed);
  } catch (error) {
    return null;
  }
}

async function handleAction(action) {
  try {
    if (action === "dev-refresh") {
      const values = getDevValues();
      const packageId = values.packageId || getLastPackageId();
      if (!packageId) {
        log("Введите package_id для Refresh.");
        return;
      }
      setLastPackageId(packageId);
      const data = await fetchDevLease(packageId);
      if (data.lease) {
        setDevValues(data.lease);
        log(`Dev lease loaded for ${packageId}`);
      } else {
        log(`Dev lease not found for ${packageId}`);
      }
      return;
    }
    if (action === "dev-save") {
      const { packageId, expiresAt, key } = getDevValues();
      if (!packageId || !expiresAt || !key) {
        log("Заполните package_id, expires_at и key.");
        return;
      }
      const data = await saveDevLease(packageId, expiresAt, key);
      if (data.lease) {
        setDevValues(data.lease);
        setLastPackageId(packageId);
        log(`Dev lease saved for ${packageId}`);
      }
      return;
    }
    if (action === "pro-export") {
      clearImportProgress();
      const wf = app.graph.serialize();
      resetLog("PRO Export started");
      const workflowName = getWorkflowName();
      log(`workflowName=${workflowName}`);
      log(`nodes=${wf.nodes?.length ?? 0}, links=${wf.links?.length ?? 0}`);
      const response = await api.fetchApi(
        `/doctor/pro/export/start?name=${encodeURIComponent(workflowName)}`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(wf),
        }
      );
      log(`response.status=${response.status}`);
      if (!response.ok) {
        const text = await response.text();
        throw new Error(text || `Request failed: ${response.status}`);
      }
      const data = await response.json();
      currentExportJobId = data.job_id;
      log(`Export job started: ${currentExportJobId}`);
      setProgress(0, "Starting");
      startExportPolling();
      return;
    }
    if (action === "pro-import") {
      const picker = document.createElement("input");
      picker.type = "file";
      picker.accept = ".doctor,.json";
      picker.addEventListener("change", async () => {
        if (!picker.files || !picker.files[0]) return;
        try {
          initImportProgress();
          resetLog("PRO Import started");
          currentFile = picker.files[0];
          currentUploadToken = null;
          updateStructurePreview(["Analyzing package…"]);
          updateCurrentItem(`Uploading: ${currentFile.name}`, 0);
          updateImportProgress("Uploading");
          log(
            `file=${currentFile.name} size=${currentFile.size} type=${
              currentFile.type || "n/a"
            }`
          );
          const headerBuffer = await currentFile.slice(0, 4096).arrayBuffer();
          const headerBytes = new Uint8Array(headerBuffer);
          const head64 = headerBytes.slice(0, 64);
          const headerStr = new TextDecoder().decode(headerBytes);
          const trimmedHeader = headerStr.trimStart();
          const isJsonHeader =
            trimmedHeader.startsWith("{") || trimmedHeader.startsWith("[");
          const magicResult = detectMagic(headerBytes);
          const isZipHeader = headerBytes[0] === 0x50 && headerBytes[1] === 0x4b;
          const isGzipHeader =
            headerBytes[0] === 0x1f &&
            headerBytes[1] === 0x8b &&
            headerBytes[2] === 0x08;
          log(`first64_hex=${bytesToHex(head64)}`);
          log(`first64_ascii=${bytesToAsciiSafe(head64)}`);
          log(
            `detected: magic=${magicResult.detected || "none"}, zip=${isZipHeader}, json=${isJsonHeader}, gzip=${isGzipHeader}`
          );
          try {
            const fileBuf = await currentFile.arrayBuffer();
            const fileSha = await sha256Hex(fileBuf);
            log(`sha256=${fileSha}`);
          } catch (error) {
            log("sha256=unavailable");
          }

          if (isJsonHeader) {
            log("Detected JSON workflow -> loading directly");
            const workflow = await loadWorkflowFromFile(currentFile);
            if (!workflow) {
              throw new Error("Invalid JSON workflow file.");
            }
            await loadWorkflow(workflow);
            clearImportProgress();
            hideProgress();
            const proRow = document.getElementById(PRO_ACTIONS_ROW_ID);
            if (proRow) {
              proRow.style.display = "none";
            }
            log(
              "Loaded workflow from JSON (legacy .doctor/json)."
            );
            log("Detected: JSON workflow");
            log(
              "Похоже, это JSON workflow, а не encrypted .doctor package — загрузил напрямую."
            );
            log(
              "Fix недоступен: это legacy workflow-only файл, без doctor-пакета и без плана исправлений."
            );
            log("----- SUMMARY -----");
            log("Import completed: JSON workflow loaded.");
            return;
          }

          log("Sending file to /doctor/pro/import/plan ...");
          if (magicResult.detected) {
            log(`Detected: encrypted .doctor package (${magicResult.detected})`);
            log("Распознан encrypted .doctor package — импорт через планирование (plan).");
          }
          const formData = new FormData();
          formData.append("file", currentFile);
          const data = await postFormWithUploadProgress(
            "/doctor/pro/import/plan",
            formData,
            (percent) => {
              if (importProgress) {
                importProgress.planUploadPercent = percent;
                updateImportProgress("Uploading");
              } else {
                setProgress(percent, "Uploading");
              }
              updateCurrentItem(`Uploading: ${currentFile.name}`, percent);
            }
          );
          log(`response.status=200`);
          logJson("Plan response", data);
          if (!data.ok && String(data.error || "").includes("Invalid doctor magic")) {
            const workflow = await loadWorkflowFromFile(currentFile);
            if (workflow) {
              await loadWorkflow(workflow);
              const proRow = document.getElementById(PRO_ACTIONS_ROW_ID);
              if (proRow) {
                proRow.style.display = "none";
              }
              log("Loaded workflow from JSON (legacy .doctor/json).");
              log("Detected: JSON workflow");
              log(
                "Server rejected doctor magic, but file looks like JSON workflow — loaded directly."
              );
              log(
                "Fix недоступен: это legacy workflow-only файл, без doctor-пакета и без плана исправлений."
              );
              log("----- SUMMARY -----");
              log("Import completed: JSON workflow loaded.");
              return;
            }
            log("Server: Invalid doctor magic. Showing debug + local signature.");
            if (data.debug) {
              logJson("Server debug", data.debug);
            }
            log("Файл не распознан как doctor/zip/json. См. debug.");
          }
          if (data.structure_preview) {
            updateStructurePreview(data.structure_preview);
          }
          updateCurrentItem("Ready to import", null);
          if (importProgress) {
            importProgress.planUploadPercent = 100;
            importProgress.stage = "plan_analyze";
            updateImportProgress("Analyzing");
          }
          currentUploadToken = data.upload_token || null;
            if (data.package_id) {
              setLastPackageId(data.package_id);
              const packageInput = getDevField(DEV_PACKAGE_ID);
              if (packageInput) {
                packageInput.value = data.package_id;
              }
            }
            if (data.ok) {
              log("Starting full restore job...");
              const protectModels = getDevLeaseEnabled();
              const protectQuery = protectModels ? "?protect_models=1" : "";
              if (importProgress) {
                importProgress.stage = "plan_analyze";
                updateImportProgress("Starting");
              }
              let applyData = null;
              if (data.upload_token) {
                if (importProgress) {
                  importProgress.hasApplyUpload = false;
                  importProgress.baseForJob = IMPORT_PROGRESS_WEIGHTS.PLAN_UPLOAD;
                  importProgress.stage = "job";
                  updateImportProgress("Starting");
                }
                applyData = await postJson(`/doctor/pro/import/apply${protectQuery}`, {
                  upload_token: data.upload_token,
                  mode: "full",
                  protect_models: protectModels,
                });
                currentUploadToken = null;
              } else {
                const applyForm = new FormData();
                applyForm.append("file", currentFile);
              if (importProgress) {
                importProgress.hasApplyUpload = true;
                importProgress.baseForJob =
                  IMPORT_PROGRESS_WEIGHTS.PLAN_UPLOAD +
                  IMPORT_PROGRESS_WEIGHTS.APPLY_UPLOAD;
                importProgress.stage = "apply_upload";
              }
                const applyQuery = protectModels ? "&protect_models=1" : "";
                applyData = await postFormWithUploadProgress(
                  `/doctor/pro/import/apply?mode=full${applyQuery}`,
                  applyForm,
                  (percent) => {
                    if (importProgress) {
                    importProgress.applyUploadPercent = percent;
                    updateImportProgress("Uploading");
                  } else {
                    setProgress(percent, "Uploading");
                  }
                  updateCurrentItem(`Uploading: ${currentFile.name}`, percent);
                }
              );
            }
            currentJobId = applyData.job_id;
            if (importProgress) {
              importProgress.stage = "job";
              importProgress.jobPercent = 0;
              updateImportProgress("Starting");
            }
            log(`can_fix=${data.can_fix}`);
            const proRow = document.getElementById(PRO_ACTIONS_ROW_ID);
            if (proRow) {
              proRow.style.display = "grid";
              const fixButton = proRow.querySelector("[data-action='pro-fix']");
              if (fixButton) {
                fixButton.disabled = true;
              }
            }
            startPolling();
            return;
          }
          log("----- SUMMARY -----");
          log("Import completed with errors.");
          clearImportProgress();
          return;
        } catch (error) {
          log(`ERROR: ${error?.message || String(error)}`);
          clearImportProgress();
        }
      });
      picker.click();
      return;
    }
    if (action === "pro-fix") {
      clearImportProgress();
      if (!currentFile && !currentUploadToken) {
        setOutput({ error: "No doctor file selected." });
        return;
      }
      resetLog("Applying doctor package");
      log("Starting job...");
      setProgress(0, "Starting");
      let data = null;
      if (currentUploadToken) {
        const protectModels = getDevLeaseEnabled();
        const protectQuery = protectModels ? "?protect_models=1" : "";
        data = await postJson(`/doctor/pro/import/apply${protectQuery}`, {
          upload_token: currentUploadToken,
          mode: "full",
          protect_models: protectModels,
        });
        currentUploadToken = null;
      } else {
        const formData = new FormData();
        formData.append("file", currentFile);
        const protectModels = getDevLeaseEnabled();
        const protectQuery = protectModels ? "&protect_models=1" : "";
        data = await postFormWithUploadProgress(
          `/doctor/pro/import/apply?mode=full${protectQuery}`,
          formData,
          (percent) => {
            setProgress(percent, "Uploading");
            updateCurrentItem(`Uploading: ${currentFile.name}`, percent);
          }
        );
      }
      currentJobId = data.job_id;
      const proRow = document.getElementById(PRO_ACTIONS_ROW_ID);
      if (proRow) {
        proRow.style.display = "grid";
        const fixButton = proRow.querySelector("[data-action='pro-fix']");
        if (fixButton) {
          fixButton.disabled = true;
        }
      }
      startPolling();
      return;
    }
    if (action === "pro-cancel") {
      if (!currentJobId) {
        hideProgress();
        const proRow = document.getElementById(PRO_ACTIONS_ROW_ID);
        if (proRow) {
          proRow.style.display = "none";
        }
        return;
      }
      await api.fetchApi(`/doctor/pro/job/${currentJobId}/cancel`, {
        method: "POST",
      });
      appendOutput("Cancel requested.");
      return;
    }
    if (action === "analyze") {
      const wf = app.graph.serialize();
      const data = await postJson("/doctor/analyze", wf);
      setOutput(data);
      return;
    }
    if (action === "lock") {
      const wf = app.graph.serialize();
      resetLog("Lockfile started");
      const data = await postJson("/doctor/lock", wf);
      setOutput(data);
      return;
    }
    if (action === "pack") {
      const wf = app.graph.serialize();
      resetLog("Export pack started");
      const response = await api.fetchApi("/doctor/pack", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(wf),
      });
      if (!response.ok) {
        const text = await response.text();
        throw new Error(text || `Request failed: ${response.status}`);
      }
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = "comfyui-repro-pack.zip";
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
      log("Export pack downloaded.");
      return;
    }
    if (action === "preflight") {
      const wf = app.graph.serialize();
      resetLog("Preflight started");
      const response = await api.fetchApi("/doctor/preflight", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(wf),
      });
      if (response.status === 404) {
        const fallback = await api.fetchApi("/doctor/preflight");
        if (!fallback.ok) {
          const text = await fallback.text();
          throw new Error(text || `Request failed: ${fallback.status}`);
        }
        const data = await fallback.json();
        setOutput(data);
        return;
      }
      if (!response.ok) {
        const text = await response.text();
        throw new Error(text || `Request failed: ${response.status}`);
      }
      const data = await response.json();
      setOutput(data);
    }
  } catch (error) {
    const pre = document.getElementById(OUTPUT_ID);
    if (pre && pre.textContent) {
      log(`ERROR: ${error?.message || String(error)}`);
    } else {
      setOutput({ error: error?.message || String(error) });
    }
  }
}

function stopPolling() {
  if (pollingTimer) {
    clearInterval(pollingTimer);
    pollingTimer = null;
  }
}

function stopExportPolling() {
  if (exportPollingTimer) {
    clearInterval(exportPollingTimer);
    exportPollingTimer = null;
  }
}

async function loadWorkflow(data) {
  if (app?.loadGraphData) {
    await app.loadGraphData(data);
    return;
  }
  if (app?.graph?.configure) {
    app.graph.configure(data);
    app.graph.setDirtyCanvas(true, true);
  }
}

function restorePendingWorkflow() {
  const raw = sessionStorage.getItem(PENDING_WORKFLOW_KEY);
  if (!raw) {
    return;
  }
  let payload = null;
  try {
    payload = JSON.parse(raw);
  } catch (error) {
    console.warn("[ComfyUI-Doctor] Failed to parse saved workflow", error);
    sessionStorage.removeItem(PENDING_WORKFLOW_KEY);
    return;
  }
  let attempts = 0;
  const maxAttempts = 12;
  const attemptLoad = async () => {
    attempts += 1;
    try {
      await loadWorkflow(payload);
      sessionStorage.removeItem(PENDING_WORKFLOW_KEY);
      console.log("[ComfyUI-Doctor] Restored workflow after restart");
    } catch (error) {
      if (attempts >= maxAttempts) {
        console.warn("[ComfyUI-Doctor] Unable to restore workflow", error);
        return;
      }
      setTimeout(attemptLoad, 500);
    }
  };
  setTimeout(attemptLoad, 500);
}

function startPolling() {
  stopPolling();
  lastJobLogLen = 0;
  log("=== JOB LOGS ===");
  pollingTimer = setInterval(async () => {
    if (!currentJobId) return;
    const response = await api.fetchApi(`/doctor/pro/job/${currentJobId}`);
    if (!response.ok) {
      appendOutput(`Job status error: ${response.status}`);
      return;
    }
    const data = await response.json();
    if (!data.ok) {
      appendOutput(`Job error: ${data.error}`);
      return;
    }
    const percent = data.percent ?? 0;
    if (importProgress?.active) {
      importProgress.stage = "job";
      importProgress.jobPercent = percent;
      updateImportProgress(data.phase || "working");
    } else {
      setProgress(percent, data.phase || "working");
    }
    if (data.structure_preview) {
      updateStructurePreview(data.structure_preview);
    }
    if (data.current_item_name) {
      updateCurrentItem(data.current_item_name, data.current_item_percent);
    }
    if (data.logs && data.logs.length) {
      const newLogs = data.logs.slice(lastJobLogLen);
      for (const entry of newLogs) {
        log(entry);
      }
      lastJobLogLen = data.logs.length;
    }
    if (data.done) {
      stopPolling();
      if (importProgress?.active) {
        importProgress.jobPercent = 100;
        importProgress.stage = "done";
        updateImportProgress(data.phase || "Done");
        importProgress.active = false;
      }
      const proRow = document.getElementById(PRO_ACTIONS_ROW_ID);
      if (proRow) {
        proRow.style.display = "none";
      }
      if (data.error) {
        appendOutput(`Error: ${data.error}`);
        return;
      }
      if (data.result?.inputs_written?.length) {
        appendOutput(
          `Restored ${data.result.inputs_written.length} input file(s) into ComfyUI/input.`
        );
      }
      if (data.result?.package_id) {
        setLastPackageId(data.result.package_id);
        const packageInput = getDevField(DEV_PACKAGE_ID);
        if (packageInput) {
          packageInput.value = data.result.package_id;
        }
      }
      if (data.result?.workflow_json) {
        await loadWorkflow(data.result.workflow_json);
        appendOutput("Workflow loaded successfully.");
      }
      if (data.result?.restart_required) {
        if (data.result?.workflow_json) {
          sessionStorage.setItem(
            PENDING_WORKFLOW_KEY,
            JSON.stringify(data.result.workflow_json)
          );
        }
        appendOutput("Restarting ComfyUI to load new nodes...");
        try {
          await api.fetchApi("/doctor/pro/restart", { method: "POST" });
        } catch (error) {
          appendOutput(
            `Restart request failed: ${error?.message || String(error)}`
          );
        }
        setTimeout(() => window.location.reload(), 800);
      }
    }
  }, 700);
}

function startExportPolling() {
  stopExportPolling();
  lastJobLogLen = 0;
  log("=== EXPORT LOGS ===");
  exportPollingTimer = setInterval(async () => {
    if (!currentExportJobId) return;
    const response = await api.fetchApi(
      `/doctor/pro/export/job/${currentExportJobId}`
    );
    if (!response.ok) {
      appendOutput(`Export status error: ${response.status}`);
      return;
    }
    const data = await response.json();
    if (!data.ok) {
      appendOutput(`Export error: ${data.error}`);
      return;
    }
    const percent = data.percent ?? 0;
    setProgress(percent, data.phase || "working");
    if (data.structure_preview) {
      updateStructurePreview(data.structure_preview);
    }
    if (data.current_item_name) {
      updateCurrentItem(data.current_item_name, data.current_item_percent);
    }
    if (data.logs && data.logs.length) {
      const newLogs = data.logs.slice(lastJobLogLen);
      for (const entry of newLogs) {
        log(entry);
      }
      lastJobLogLen = data.logs.length;
    }
    if (data.done) {
      stopExportPolling();
      if (data.error) {
        appendOutput(`Error: ${data.error}`);
        if (data.result) {
          logJson("Export details", data.result);
        }
        return;
      }
      const downloadUrl = `/doctor/pro/export/download/${currentExportJobId}`;
      currentExportJobId = null;
      log(`Download ready: ${downloadUrl}`);
      setProgress(100, "Downloading");
      window.location = downloadUrl;
      appendOutput("Export ready: download started.");
    }
  }, 700);
}

function attachActions(panel) {
  panel.querySelectorAll("button[data-action]").forEach((button) => {
    button.addEventListener("click", () => handleAction(button.dataset.action));
  });
}

function addTopbarButton() {
  const button = document.createElement("button");
  button.id = "comfyui-doctor-fab";
  button.type = "button";
  button.textContent = "DOCTOR";
  button.className = "comfyui-doctor-fab";
  button.addEventListener("click", () => {
    const panel = ensurePanel();
    panel.classList.add("open");
  });

  document.body.appendChild(button);
}

function ensureFloatingButton() {
  if (document.getElementById("comfyui-doctor-fab")) {
    return;
  }
  addTopbarButton();
}

app.registerExtension({
  name: "ComfyUI.Doctor",
  setup() {
    console.log("[ComfyUI-Doctor] UI loaded", import.meta.url);
    window.__COMFYUI_DOCTOR_UI_LOADED__ = true;
    ensureStyles();
    const panel = ensurePanel();
    attachActions(panel);
    updateProUI(panel, getProEnabled());
    const packageInput = getDevField(DEV_PACKAGE_ID);
    if (packageInput) {
      packageInput.value = getLastPackageId();
    }
    updateProtectedDatalist();
    ensureFloatingButton();
    setInterval(ensureFloatingButton, 2000);
    restorePendingWorkflow();
  },
});

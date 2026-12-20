// DocTranslateFR — Interactive WYSIWYG Document Translation Studio

const PT_TO_PX = 96 / 72; // 1.3333 px per PDF point at 100% zoom

const DEFAULT_SETTINGS = {
  provider: "native",
  quality_tier: "fast",
  base_url: "http://127.0.0.1:1234/v1",
  model: "",
  source_lang: "auto",
  tone: "faithful",
  preserve_inline_styles: true,
  auto_fit: true,
};

const state = {
  project: null,
  currentPage: 0,
  selectedBoxId: null,
  selectedBoxIds: new Set(),
  editingBoxId: null,
  viewMode: "edit", // "edit" | "original" | "split"
  zoom: 1.0,
  settings: loadSettings(),
  engines: null,
  undoStack: [],
  redoStack: [],
  translateAbort: null,
  activeTab: "pages",
  searchQuery: "",
};

// ---- Helpers ----
const $ = (id) => document.getElementById(id);

function loadSettings() {
  try {
    const raw = localStorage.getItem("doctranslatefr_settings");
    return raw ? { ...DEFAULT_SETTINGS, ...JSON.parse(raw) } : { ...DEFAULT_SETTINGS };
  } catch {
    return { ...DEFAULT_SETTINGS };
  }
}

function saveSettingsLocal() {
  localStorage.setItem("doctranslatefr_settings", JSON.stringify(state.settings));
}

function toast(msg, kind = "") {
  const el = $("toast");
  el.textContent = msg;
  el.className = "toast" + (kind ? ` ${kind}` : "");
  el.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => {
    el.hidden = true;
  }, 3400);
}

function setLoading(show, text = "Chargement…") {
  $("loadingText").textContent = text;
  $("loadingOverlay").hidden = !show;
}

function currentPageModel() {
  if (!state.project) return null;
  return state.project.pages[state.currentPage] || null;
}

function findBox(boxId) {
  if (!state.project) return null;
  for (const p of state.project.pages) {
    for (const b of p.boxes) {
      if (b.id === boxId) return b;
    }
  }
  return null;
}

function pxPerPt() {
  return PT_TO_PX * state.zoom;
}

function fontStack(fam) {
  const f = (fam || "Arial").replace(/"/g, "");
  const l = f.toLowerCase();
  if (/(times|georgia|cambria|garamond|palatino|serif|antiqua)/.test(l)) {
    return `"${f}", Georgia, serif`;
  }
  if (/(courier|consolas|mono)/.test(l)) {
    return `"${f}", "Courier New", monospace`;
  }
  return `"${f}", Arial, sans-serif`;
}

function cloneBox(box) {
  return JSON.parse(JSON.stringify(box));
}

function pushUndo(box) {
  state.undoStack.push({ entries: [{ boxId: box.id, snapshot: cloneBox(box) }] });
  if (state.undoStack.length > 80) state.undoStack.shift();
  state.redoStack = [];
  updateUndoRedoButtons();
}

function pushUndoBatch(boxes) {
  if (!boxes.length) return;
  state.undoStack.push({ entries: boxes.map((b) => ({ boxId: b.id, snapshot: cloneBox(b) })) });
  if (state.undoStack.length > 80) state.undoStack.shift();
  state.redoStack = [];
  updateUndoRedoButtons();
}

function updateUndoRedoButtons() {
  $("btnUndo").disabled = state.undoStack.length === 0;
  $("btnRedo").disabled = state.redoStack.length === 0;
}

async function apiJson(url, opts = {}) {
  const res = await fetch(url, opts);
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const data = await res.json();
      detail = data.detail || detail;
    } catch {}
    throw new Error(detail);
  }
  return res.json();
}

// Debounced PATCH per box
const _patchTimers = new Map();
function saveBoxDebounced(boxId, delay = 220) {
  clearTimeout(_patchTimers.get(boxId));
  _patchTimers.set(
    boxId,
    setTimeout(() => {
      _patchTimers.delete(boxId);
      saveBoxNow(boxId);
    }, delay)
  );
}

function clearPendingTimers() {
  for (const t of _patchTimers.values()) clearTimeout(t);
  _patchTimers.clear();
  if (typeof _bulkMoveTimer !== "undefined" && _bulkMoveTimer) {
    clearTimeout(_bulkMoveTimer);
    _bulkMoveTimer = null;
  }
}

async function flushPendingSaves() {
  const pendingIds = Array.from(_patchTimers.keys());
  for (const id of pendingIds) {
    clearTimeout(_patchTimers.get(id));
    _patchTimers.delete(id);
    await saveBoxNow(id);
  }
}

async function saveBoxNow(boxId) {
  if (!state.project) return;
  const box = findBox(boxId);
  if (!box) return;
  try {
    await apiJson(`/api/projects/${state.project.id}/boxes/${boxId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        x: box.x,
        y: box.y,
        w: box.w,
        h: box.h,
        html: box.html,
        translated_text: box.translated_text,
        font: box.font,
        font_size: box.font_size,
        color: box.color,
        bg_color: box.bg_color,
        clear_bg_color: box.bg_color === null,
        bold: box.bold,
        italic: box.italic,
        underline: box.underline,
        align: box.align,
        line_height: box.line_height,
        letter_spacing: box.letter_spacing,
        visible: box.visible,
        keep_original: !!box.keep_original,
        status: box.status,
      }),
    });
  } catch (err) {
    toast("Erreur de sauvegarde : " + err.message, "err");
  }
}

// ---- Engine Probing ----
async function refreshEngines(silent = true) {
  try {
    const info = await apiJson("/api/engines");
    state.engines = info;
    updateEngineUI(info, silent);
    return info;
  } catch {
    return null;
  }
}

function updateEngineUI(info, silent) {
  const pill = $("btnEngineStatus");
  const txt = $("engineStatusText");
  const banner = $("engineBanner");

  let activeLabel = "";
  let online = false;

  const prov = state.settings.provider;
  const nativeLangs = info.native?.languages || [];

  if (prov === "cloud") {
    const cnt = info.cloud?.count || 0;
    if (cnt > 0) {
      online = true;
      activeLabel =
        cnt === 1
          ? `IA · ${info.cloud.primary}`
          : `IA · ${info.cloud.primary} (+${cnt - 1} secours)`;
    } else {
      online = false;
      activeLabel = "IA Cloud (ajouter une clé)";
    }
  } else if (prov === "native" && info.native?.available) {
    const tier = state.settings.quality_tier || "fast";
    const tiers = info.native.tiers || {};
    if (tier === "quality") {
      online = !!tiers.quality?.installed;
      activeLabel = online ? "Natif · Qualité max (OPUS Big)" : "Qualité max (à installer)";
    } else if (tier === "balanced") {
      online = !!tiers.balanced?.installed;
      activeLabel = online ? "Natif · Équilibré (NLLB)" : "Équilibré (à installer)";
    } else if (nativeLangs.length > 0) {
      online = true;
      activeLabel =
        nativeLangs.length === 1
          ? `Natif · Rapide (${nativeLangs[0].name})`
          : `Natif · Rapide (${nativeLangs.length} langues)`;
    } else {
      online = false;
      activeLabel = "Natif (installer une langue)";
    }
  } else if (prov === "lmstudio" && info.lmstudio?.available) {
    online = info.lmstudio.models.length > 0;
    activeLabel = online
      ? `LM Studio · ${shortModel(info.lmstudio.models[0])}`
      : "LM Studio (aucun modèle)";
  } else if (prov === "ollama" && info.ollama?.available) {
    online = info.ollama.models.length > 0;
    activeLabel = online
      ? `Ollama · ${shortModel(info.ollama.models[0])}`
      : "Ollama (aucun modèle)";
  } else if (info.recommended?.provider === "native" && nativeLangs.length > 0) {
    state.settings.provider = "native";
    online = true;
    activeLabel =
      nativeLangs.length === 1
        ? `Natif · ${nativeLangs[0].name} → FR`
        : `Natif · ${nativeLangs.length} langues → FR`;
    saveSettingsLocal();
  } else if (info.recommended?.provider === "lmstudio" && info.lmstudio.models.length) {
    state.settings.provider = "lmstudio";
    state.settings.base_url = info.lmstudio.url;
    if (!state.settings.model) state.settings.model = info.lmstudio.models[0];
    online = true;
    activeLabel = `LM Studio · ${shortModel(info.lmstudio.models[0])}`;
    saveSettingsLocal();
  } else if (info.recommended?.provider === "ollama" && info.ollama.models.length) {
    state.settings.provider = "ollama";
    state.settings.base_url = info.ollama.url;
    if (!state.settings.model) state.settings.model = info.ollama.models[0];
    online = true;
    activeLabel = `Ollama · ${shortModel(info.ollama.models[0])}`;
    saveSettingsLocal();
  } else {
    activeLabel = "Moteur local inactif";
  }

  pill.classList.toggle("online", online);
  pill.classList.toggle("offline", !online);
  txt.textContent = activeLabel;
  banner.hidden = online;
  if (!online && info.native?.available) {
    $("engineBannerTitle").textContent = "Aucun pack de langue natif installé";
    $("engineBannerDesc").innerHTML = "Cliquez sur <strong>Configurer</strong> pour télécharger un pack (ex. Anglais → Français) en un clic.";
  }

  if (!silent) {
    const msgEl = $("engineProbeMsg");
    if (online) {
      msgEl.textContent = `Connecté : ${activeLabel}`;
      msgEl.className = "probe-msg ok";
    } else {
      msgEl.textContent =
        "Aucun serveur LLM détecté. Utilisez le traducteur natif intégré ou démarrez LM Studio / Ollama.";
      msgEl.className = "probe-msg err";
    }
  }

  populateModelSuggestions(info);
}

function shortModel(name) {
  if (!name) return "";
  const clean = name.split("/").pop();
  return clean.length > 22 ? clean.slice(0, 20) + "…" : clean;
}

function populateModelSuggestions(info) {
  const dl = $("modelSuggestions");
  dl.innerHTML = "";
  const prov = $("setProvider").value;
  const list =
    prov === "lmstudio"
      ? info?.lmstudio?.models || []
      : prov === "ollama"
      ? info?.ollama?.models || []
      : [];
  for (const m of list) {
    const opt = document.createElement("option");
    opt.value = m;
    dl.appendChild(opt);
  }
}

// ---- Recent Projects ----
async function loadRecentProjects() {
  try {
    const list = await apiJson("/api/projects");
    const section = $("recentSection");
    const container = $("recentList");
    if (!list.length) {
      section.hidden = true;
      return;
    }
    section.hidden = false;
    container.innerHTML = "";
    for (const p of list) {
      const card = document.createElement("div");
      card.className = "recent-item";
      const typeLabel = p.file_type === "pdf" ? "PDF" : "Word";
      card.innerHTML = `
        <div style="min-width:0">
          <div class="recent-name" title="${escapeAttr(p.filename)}">${escapeHtml(p.filename)}</div>
          <div class="recent-meta">${typeLabel} · ${p.page_count} page${p.page_count > 1 ? "s" : ""}</div>
        </div>
        <button class="recent-del" title="Supprimer">✕</button>
      `;
      card.addEventListener("click", (e) => {
        if (e.target.closest(".recent-del")) return;
        openProject(p.id);
      });
      card.querySelector(".recent-del").addEventListener("click", async (e) => {
        e.stopPropagation();
        if (!confirm(`Supprimer « ${p.filename} » ?`)) return;
        await apiJson(`/api/projects/${p.id}`, { method: "DELETE" });
        loadRecentProjects();
      });
      container.appendChild(card);
    }
  } catch {}
}

function escapeHtml(s) {
  return String(s || "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function escapeAttr(s) {
  return escapeHtml(s);
}

// Strict client-side HTML allowlist sanitizer (defense-in-depth alongside backend html_safe.py)
const _SAFE_TAGS = new Set(["B", "STRONG", "I", "EM", "U", "BR", "SPAN"]);
const _DROP_TAGS = new Set(["SCRIPT", "STYLE", "IFRAME", "OBJECT", "EMBED", "SVG", "MATH", "TEMPLATE"]);
function sanitizeHtmlFragment(fragment) {
  if (!fragment) return "";
  const tpl = document.createElement("template");
  tpl.innerHTML = String(fragment);
  const cleanNode = (node) => {
    if (node.nodeType === Node.TEXT_NODE) return document.createTextNode(node.nodeValue || "");
    if (node.nodeType !== Node.ELEMENT_NODE) return document.createDocumentFragment();
    const tag = node.tagName.toUpperCase();
    if (_DROP_TAGS.has(tag)) return document.createDocumentFragment();
    if (!_SAFE_TAGS.has(tag)) {
      const frag = document.createDocumentFragment();
      for (const ch of node.childNodes) frag.appendChild(cleanNode(ch));
      return frag;
    }
    if (tag === "BR") return document.createElement("br");
    const el = document.createElement(tag.toLowerCase());
    if (tag === "SPAN") {
      const rawStyle = node.getAttribute("style") || "";
      const safe = [];
      for (const part of rawStyle.split(";")) {
        const idx = part.indexOf(":");
        if (idx < 0) continue;
        const prop = part.slice(0, idx).trim().toLowerCase();
        const val = part.slice(idx + 1).trim();
        if (prop === "color" && (/^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/.test(val) || /^rgba?\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}(?:\s*,\s*[0-9.]+)?\s*\)$/i.test(val))) {
          safe.push(`color:${val}`);
        } else if (prop === "font-size" && /^\d{1,3}(?:\.\d{1,2})?pt$/i.test(val)) {
          safe.push(`font-size:${val}`);
        } else if (prop === "font-family") {
          const cleanFont = val.split(",")[0].replace(/[^a-zA-Z0-9 _\-]/g, "").trim().slice(0, 48);
          if (cleanFont) safe.push(`font-family:'${cleanFont}'`);
        } else if (prop === "font-weight" && /^(normal|bold|bolder|lighter|[1-9]00)$/i.test(val)) {
          safe.push(`font-weight:${val.toLowerCase()}`);
        } else if (prop === "font-style" && /^(normal|italic|oblique)$/i.test(val)) {
          safe.push(`font-style:${val.toLowerCase()}`);
        } else if (prop === "text-decoration" && /underline/i.test(val)) {
          safe.push("text-decoration:underline");
        }
      }
      if (safe.length) el.setAttribute("style", safe.join(";"));
    }
    for (const ch of node.childNodes) el.appendChild(cleanNode(ch));
    return el;
  };
  const out = document.createElement("div");
  for (const ch of tpl.content.childNodes) out.appendChild(cleanNode(ch));
  return out.innerHTML;
}

// ---- Upload & Open ----
async function handleUploadFile(file) {
  if (!file) return;
  if (file.size === 0) {
    toast("Le fichier sélectionné est vide.", "err");
    return;
  }
  const name = file.name || "document.pdf";
  const lower = name.toLowerCase();
  const mime = (file.type || "").toLowerCase();
  const looksKnown =
    lower.endsWith(".pdf") ||
    lower.endsWith(".docx") ||
    mime.includes("pdf") ||
    mime.includes("wordprocessingml") ||
    mime.includes("msword");

  // Always let the backend verify real magic bytes (%PDF- / PK) for PDFs without extension
  // (e.g. "Firefox PDF Document" saved without .pdf suffix or dragged from browser).
  if (!looksKnown && mime && !mime.startsWith("application/octet-stream")) {
    toast(`Type détecté inhabituel (${mime}) — vérification du contenu…`, "");
  }

  setLoading(true, `Analyse de « ${name} » (extraction mise en page, images, polices)…`);
  try {
    const fd = new FormData();
    fd.append("file", file, name);
    const proj = await apiJson("/api/projects/upload", { method: "POST", body: fd });
    setProject(proj);
    toast("Document importé avec succès !", "ok");
  } catch (err) {
    toast("Erreur d'import : " + err.message, "err");
    console.error("Upload failed:", err);
  } finally {
    setLoading(false);
    $("fileInput").value = "";
  }
}

async function openProject(id) {
  setLoading(true, "Ouverture du projet…");
  try {
    const proj = await apiJson(`/api/projects/${id}`);
    setProject(proj);
  } catch (err) {
    toast("Impossible d'ouvrir ce projet : " + err.message, "err");
  } finally {
    setLoading(false);
  }
}

function clearSelection() {
  state.selectedBoxIds.clear();
  state.selectedBoxId = null;
  state.editingBoxId = null;
}

function syncPrimarySelection() {
  if (state.selectedBoxIds.size === 0) {
    state.selectedBoxId = null;
  } else if (!state.selectedBoxId || !state.selectedBoxIds.has(state.selectedBoxId)) {
    state.selectedBoxId = Array.from(state.selectedBoxIds)[state.selectedBoxIds.size - 1];
  }
}

function updateBulkBar() {
  const count = state.selectedBoxIds.size;
  const bar = $("bulkBar");
  if (count >= 2 && state.project) {
    $("bulkBarCount").textContent = `${count} zones`;
    bar.hidden = false;
  } else {
    bar.hidden = true;
  }
}

function setProject(proj) {
  if (state.translateAbort) {
    state.translateAbort.abort();
    state.translateAbort = null;
  }
  clearPendingTimers();
  state.project = proj;
  state.currentPage = 0;
  clearSelection();
  state.undoStack = [];
  state.redoStack = [];
  updateUndoRedoButtons();

  $("welcomeView").hidden = true;
  $("editorView").hidden = false;
  $("editorControls").hidden = false;
  $("translateGroup").hidden = false;
  $("exportGroup").hidden = false;
  $("docTitle").textContent = proj.filename;
  $("docTitle").title = proj.filename;
  $("actExportDocx").hidden = proj.file_type !== "docx";

  populateFontSelect(proj.available_fonts || []);
  fitZoomToViewport();
  renderAll();
}

function showHome() {
  if (state.translateAbort) {
    state.translateAbort.abort();
    state.translateAbort = null;
  }
  clearPendingTimers();
  state.project = null;
  clearSelection();
  $("bulkBar").hidden = true;
  $("welcomeView").hidden = false;
  $("editorView").hidden = true;
  $("editorControls").hidden = true;
  $("translateGroup").hidden = true;
  $("exportGroup").hidden = true;
  $("docTitle").textContent = "";
  loadRecentProjects();
}

function populateFontSelect(fonts) {
  const sel = $("inspFont");
  sel.innerHTML = "";
  const list = fonts.length ? fonts : ["Arial", "Calibri", "Times New Roman", "Georgia", "Verdana", "Courier New"];
  for (const f of list) {
    const opt = document.createElement("option");
    opt.value = f;
    opt.textContent = f;
    opt.style.fontFamily = fontStack(f);
    sel.appendChild(opt);
  }
}

// ---- Zoom ----
function fitZoomToViewport() {
  const page = currentPageModel();
  if (!page) return;
  const vp = $("canvasViewport");
  const availW = Math.max(360, vp.clientWidth - (state.viewMode === "split" ? 96 : 72));
  const targetW = state.viewMode === "split" ? availW / 2 : availW;
  const z = Math.min(1.6, Math.max(0.35, targetW / (page.width * PT_TO_PX)));
  state.zoom = Math.round(z * 100) / 100;
  $("btnZoomFit").textContent = `${Math.round(state.zoom * 100)}%`;
}

function setZoom(z) {
  state.zoom = Math.min(3.0, Math.max(0.25, Math.round(z * 100) / 100));
  $("btnZoomFit").textContent = `${Math.round(state.zoom * 100)}%`;
  renderCanvas();
}

// ---- Rendering ----
function renderAll() {
  renderSidebar();
  renderCanvas();
  renderInspector();
  updateProgressSummary();
}

function updateProgressSummary() {
  if (!state.project) return;
  let total = 0;
  let done = 0;
  for (const p of state.project.pages) {
    for (const b of p.boxes) {
      if (!b.visible) continue;
      total++;
      if (b.status === "translated" || b.status === "edited") done++;
    }
  }
  $("progressSummary").textContent = `${done} / ${total} zone${total > 1 ? "s" : ""} traitée${done > 1 ? "s" : ""}`;
}

function renderSidebar() {
  if (!state.project) return;
  // Pages thumbnails
  const thumbs = $("pageThumbs");
  thumbs.innerHTML = "";
  for (const p of state.project.pages) {
    const item = document.createElement("div");
    item.className = "thumb-item" + (p.index === state.currentPage ? " active" : "");
    const done = p.boxes.filter((b) => b.status === "translated" || b.status === "edited").length;
    const previewHtml = p.orig_image
      ? `<img src="${escapeAttr(p.orig_image)}" alt="Page ${p.index + 1}" loading="lazy" />`
      : `<span>Word · ${Number(p.boxes.length)} bloc${p.boxes.length > 1 ? "s" : ""}</span>`;
    item.innerHTML = `
      <div class="thumb-preview" style="aspect-ratio:${Number(p.width) || 1}/${Number(p.height) || 1}">${previewHtml}</div>
      <div class="thumb-caption"><span>Page ${p.index + 1}</span><span>${done}/${p.boxes.length}</span></div>
    `;
    item.addEventListener("click", () => {
      state.currentPage = p.index;
      clearSelection();
      renderAll();
    });
    thumbs.appendChild(item);
  }

  // Zones list
  const bl = $("boxList");
  bl.innerHTML = "";
  const q = state.searchQuery.trim().toLowerCase();
  const page = currentPageModel();
  if (!page) return;
  for (const b of page.boxes) {
    const text = b.translated_text || b.original_text || "";
    if (q && !text.toLowerCase().includes(q) && !(b.original_text || "").toLowerCase().includes(q)) continue;
    const row = document.createElement("div");
    row.className = "box-list-item" + (state.selectedBoxIds.has(b.id) ? " active" : "");
    const statusLabel = b.keep_original
      ? "Original intact"
      : b.status === "translated"
      ? "Traduit"
      : b.status === "edited"
      ? "Édité"
      : "Original";
    row.innerHTML = `
      <div class="box-list-text">${escapeHtml(text)}</div>
      <div class="box-list-meta"><span>${statusLabel}</span><span>${b.font_size} pt</span></div>
    `;
    row.addEventListener("click", (e) => {
      selectBox(b.id, e.shiftKey || e.ctrlKey || e.metaKey);
      const el = document.querySelector(`.tbox[data-id="${CSS.escape(b.id)}"]`);
      el?.scrollIntoView({ behavior: "smooth", block: "center" });
    });
    bl.appendChild(row);
  }
}

function renderCanvas() {
  const page = currentPageModel();
  if (!page) return;

  const scale = pxPerPt();
  const pwPx = page.width * scale;
  const phPx = page.height * scale;

  $("scannedBanner").hidden = !page.has_scanned_warning;

  const sheet = $("pageSheet");
  sheet.style.width = `${pwPx}px`;
  sheet.style.height = `${phPx}px`;

  // Split / original modes
  const origPane = $("origPagePane");
  const editBadge = $("editPaneBadge");
  const pageOrigOverlay = $("pageOrigImg");
  const bgImg = $("pageBgImg");

  if (state.viewMode === "split") {
    origPane.hidden = false;
    editBadge.hidden = false;
    origPane.style.width = `${pwPx}px`;
    origPane.style.height = `${phPx}px`;
    if (page.orig_image) {
      $("origPaneImg").src = page.orig_image;
      $("origPaneImg").hidden = false;
      $("origDocxPlaceholder").hidden = true;
    } else {
      $("origPaneImg").hidden = true;
      $("origDocxPlaceholder").hidden = false;
    }
    pageOrigOverlay.hidden = true;
  } else if (state.viewMode === "original") {
    origPane.hidden = true;
    editBadge.hidden = true;
    if (page.orig_image) {
      pageOrigOverlay.src = page.orig_image;
      pageOrigOverlay.hidden = false;
    } else {
      pageOrigOverlay.hidden = true;
    }
  } else {
    origPane.hidden = true;
    editBadge.hidden = true;
    pageOrigOverlay.hidden = true;
  }

  if (page.bg_image) {
    bgImg.src = page.bg_image;
    bgImg.hidden = false;
  } else {
    bgImg.hidden = true;
  }

  // Embedded DOCX images
  const imgLayer = $("imageLayer");
  imgLayer.innerHTML = "";
  if (state.viewMode !== "original" || !page.orig_image) {
    for (const im of page.images || []) {
      const img = document.createElement("img");
      img.className = "doc-img";
      img.src = im.src;
      img.style.left = `${im.x * scale}px`;
      img.style.top = `${im.y * scale}px`;
      img.style.width = `${im.w * scale}px`;
      img.style.height = `${im.h * scale}px`;
      imgLayer.appendChild(img);
    }
  }

  // Text boxes
  const boxLayer = $("boxLayer");
  boxLayer.innerHTML = "";
  if (state.viewMode === "original" && page.orig_image) {
    return;
  }

  for (const box of page.boxes) {
    const el = buildBoxElement(box, scale);
    boxLayer.appendChild(el);
  }
  requestAnimationFrame(checkAllOverflows);
}

function isUntouchedOriginal(box) {
  if (box.keep_original) return true;
  if (!box.visible) return false;
  if (box.status !== "original") return false;
  return (
    Math.abs(box.x - box.orig_x) < 0.25 &&
    Math.abs(box.y - box.orig_y) < 0.25 &&
    Math.abs(box.w - box.orig_w) < 0.25 &&
    Math.abs(box.h - box.orig_h) < 0.25 &&
    Math.abs(box.font_size - box.orig_font_size) < 0.1 &&
    !box.bg_color
  );
}

function isBoxSingleLine(box) {
  if (typeof box.single_line === "boolean" && box.single_line) return true;
  const txt = (box.original_text || "").trim();
  if (!txt || txt.includes("\n")) return false;
  return box.orig_h < box.orig_font_size * 1.95;
}

function buildBoxElement(box, scale) {
  const el = document.createElement("div");
  el.className = "tbox";
  el.dataset.id = box.id;
  if (state.selectedBoxIds.has(box.id)) el.classList.add("selected");
  if (box.id === state.editingBoxId) el.classList.add("editing");
  if (box.status === "translated" || box.status === "edited") el.classList.add("translated");
  if (box.keep_original) el.classList.add("keep-original");
  if (!box.visible) el.classList.add("hidden-box");
  if (isBoxSingleLine(box)) el.classList.add("single-line");

  applyBoxStyleToEl(el, box, scale);

  // For ANY untouched PDF box (original OR explicitly locked keep_original), display the EXACT
  // original rendered pixels from page_N_orig.png so before translation the canvas is 100.00%
  // pixel-for-pixel identical to the imported PDF (zero font substitution, zero overlap!).
  const page = currentPageModel();
  const useOrigCrop =
    box.id !== state.editingBoxId &&
    box.visible &&
    page?.orig_image &&
    isUntouchedOriginal(box);

  if (useOrigCrop) {
    el.classList.add("has-orig-crop");
    el.style.left = `${box.orig_x * scale}px`;
    el.style.top = `${box.orig_y * scale}px`;
    el.style.width = `${box.orig_w * scale}px`;
    el.style.height = `${box.orig_h * scale}px`;
    el.style.backgroundImage = `url("${page.orig_image}")`;
    el.style.backgroundSize = `${page.width * scale}px ${page.height * scale}px`;
    el.style.backgroundPosition = `${-box.orig_x * scale}px ${-box.orig_y * scale}px`;
    el.style.backgroundColor = "transparent";
  }

  const content = document.createElement("div");
  content.className = "tbox-content";
  content.innerHTML = sanitizeHtmlFragment(
    state.viewMode === "original" || box.keep_original
      ? box.original_html || escapeHtml(box.original_text)
      : box.html || escapeHtml(box.translated_text || box.original_text)
  );

  if (box.id === state.editingBoxId) {
    content.contentEditable = "true";
    content.spellcheck = true;
    content.addEventListener("input", () => {
      box.html = content.innerHTML;
      box.translated_text = content.innerText;
      box.status = "edited";
      checkBoxOverflow(el, box);
      saveBoxDebounced(box.id);
      updateProgressSummary();
    });
    content.addEventListener("blur", () => {
      if (state.editingBoxId === box.id) {
        // Commit and keep selection if blur wasn't from inspector button
        setTimeout(() => {
          const active = document.activeElement;
          if (active && active.closest(".sidebar-right")) return;
          if (state.editingBoxId === box.id) {
            state.editingBoxId = null;
            renderCanvas();
            renderInspector();
            renderSidebar();
          }
        }, 120);
      }
    });
    content.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        state.editingBoxId = null;
        renderCanvas();
        renderInspector();
      }
    });
  }

  el.appendChild(content);

  // Selection & drag
  el.addEventListener("pointerdown", (e) => {
    if (e.target.classList.contains("handle")) return;
    if (state.editingBoxId === box.id) {
      e.stopPropagation();
      return;
    }
    e.stopPropagation();
    const additive = e.shiftKey || e.ctrlKey || e.metaKey;
    if (additive) {
      selectBox(box.id, true);
      return;
    }
    // If clicking a box already inside a multi-selection: start group drag immediately
    // WITHOUT collapsing selection (only collapse on mouseup if user didn't drag!)
    if (state.selectedBoxIds.size > 1 && state.selectedBoxIds.has(box.id)) {
      if (state.viewMode === "original") return;
      startGroupDrag(e, box.id);
      return;
    }
    selectBox(box.id, false);
    if (state.viewMode === "original" || box.keep_original) return;
    startDrag(e, box, el);
  });

  el.addEventListener("dblclick", (e) => {
    if (state.viewMode === "original") return;
    if (box.keep_original) {
      toast("Bloc verrouillé en forme originale. Cliquez sur « Réactiver l'édition » à droite pour le modifier.", "");
      return;
    }
    e.stopPropagation();
    enterInlineEdit(box.id);
  });

  // Resize handles only when a single editable box is selected
  if (state.selectedBoxIds.size === 1 && box.id === state.selectedBoxId && box.id !== state.editingBoxId && !box.keep_original) {
    for (const dir of ["nw", "n", "ne", "e", "se", "s", "sw", "w"]) {
      const h = document.createElement("div");
      h.className = `handle ${dir}`;
      h.addEventListener("pointerdown", (e) => {
        e.stopPropagation();
        startResize(e, box, el, dir);
      });
      el.appendChild(h);
    }
  }

  return el;
}

function applyBoxStyleToEl(el, box, scale) {
  el.style.left = `${box.x * scale}px`;
  el.style.top = `${box.y * scale}px`;
  el.style.width = `${box.w * scale}px`;
  el.style.height = `${box.h * scale}px`;
  el.style.fontFamily = fontStack(box.font);
  el.style.fontSize = `${box.font_size * scale}px`;
  el.style.color = box.color || "#000000";
  el.style.backgroundColor = box.bg_color || "transparent";
  el.style.fontWeight = box.bold ? "700" : "400";
  el.style.fontStyle = box.italic ? "italic" : "normal";
  el.style.textDecoration = box.underline ? "underline" : "none";
  el.style.textAlign = box.align || "left";
  el.style.lineHeight = String(box.line_height || 1.2);
  el.style.letterSpacing = box.letter_spacing ? `${box.letter_spacing * scale}px` : "normal";
}

function checkBoxOverflow(el, box) {
  if (box.keep_original || el.classList.contains("has-orig-crop")) {
    el.classList.remove("overflow");
    if (box.id === state.selectedBoxId) $("overflowAlert").hidden = true;
    return false;
  }
  const content = el.querySelector(".tbox-content");
  if (!content) return false;
  const isOver = content.scrollHeight > el.clientHeight + 2 || content.scrollWidth > el.clientWidth + 2;
  el.classList.toggle("overflow", isOver);
  if (box.id === state.selectedBoxId) {
    $("overflowAlert").hidden = !isOver;
  }
  return isOver;
}

function checkAllOverflows() {
  const page = currentPageModel();
  if (!page) return;
  for (const box of page.boxes) {
    const el = document.querySelector(`.tbox[data-id="${CSS.escape(box.id)}"]`);
    if (el) checkBoxOverflow(el, box);
  }
}

// ---- Drag & Resize with Smart Snapping ----
function startDrag(e, box, el) {
  const page = currentPageModel();
  if (!page) return;
  const scale = pxPerPt();
  const startX = e.clientX;
  const startY = e.clientY;
  const origX = box.x;
  const origY = box.y;
  let moved = false;

  const snapThresholdPt = 4;
  const snapV = $("snapV");
  const snapH = $("snapH");

  function onMove(ev) {
    const dx = (ev.clientX - startX) / scale;
    const dy = (ev.clientY - startY) / scale;
    if (!moved && Math.hypot(ev.clientX - startX, ev.clientY - startY) < 3) return;
    if (!moved) {
      pushUndo(box);
      moved = true;
    }

    let nx = origX + dx;
    let ny = origY + dy;

    // Smart snap to page center & other boxes
    let showV = null;
    let showH = null;
    const pageCenterX = page.width / 2;
    const boxCenterX = nx + box.w / 2;
    if (Math.abs(boxCenterX - pageCenterX) < snapThresholdPt) {
      nx = pageCenterX - box.w / 2;
      showV = pageCenterX;
    }
    for (const other of page.boxes) {
      if (other.id === box.id || !other.visible) continue;
      if (Math.abs(nx - other.x) < snapThresholdPt) {
        nx = other.x;
        showV = other.x;
      }
      if (Math.abs(ny - other.y) < snapThresholdPt) {
        ny = other.y;
        showH = other.y;
      }
    }

    snapV.hidden = showV === null;
    if (showV !== null) snapV.style.left = `${showV * scale}px`;
    snapH.hidden = showH === null;
    if (showH !== null) snapH.style.top = `${showH * scale}px`;

    // Remove orig-crop immediately once user moves or edits box so live styled text shows
    el.classList.remove("has-orig-crop");
    el.style.backgroundImage = "";
    box.x = Math.round(Math.max(0, Math.min(page.width - 10, nx)) * 10) / 10;
    box.y = Math.round(Math.max(0, Math.min(page.height - 8, ny)) * 10) / 10;
    applyBoxStyleToEl(el, box, scale);
    updateGeomInputs(box);
  }

  function onUp() {
    window.removeEventListener("pointermove", onMove);
    window.removeEventListener("pointerup", onUp);
    snapV.hidden = true;
    snapH.hidden = true;
    if (moved) saveBoxNow(box.id);
  }

  window.addEventListener("pointermove", onMove);
  window.addEventListener("pointerup", onUp);
}

// Atomic bulk move save (debounced or immediate)
let _bulkMoveTimer = null;
async function saveBulkMoveNow(boxes) {
  if (!state.project || !boxes.length) return;
  try {
    await apiJson(`/api/projects/${state.project.id}/boxes/move-bulk`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        items: boxes.map((b) => ({ id: b.id, x: b.x, y: b.y })),
      }),
    });
  } catch (err) {
    toast("Erreur de sauvegarde du déplacement groupé : " + err.message, "err");
  }
}

function saveBulkMoveDebounced(boxes, delay = 200) {
  clearTimeout(_bulkMoveTimer);
  _bulkMoveTimer = setTimeout(() => saveBulkMoveNow(boxes), delay);
}

function startGroupDrag(e, clickedBoxId) {
  const page = currentPageModel();
  if (!page) return;
  const scale = pxPerPt();
  const startX = e.clientX;
  const startY = e.clientY;

  const allSelected = Array.from(state.selectedBoxIds)
    .map((id) => findBox(id))
    .filter(Boolean);
  const movable = allSelected.filter((b) => !b.keep_original);

  if (!movable.length) {
    toast("Les blocs sélectionnés sont verrouillés en forme originale.", "");
    return;
  }

  // Record starting coordinates and group bounding box so relative alignment stays exact near edges!
  const origins = movable.map((b) => ({
    box: b,
    el: document.querySelector(`.tbox[data-id="${CSS.escape(b.id)}"]`),
    origX: b.x,
    origY: b.y,
  }));
  const grpMinX = Math.min(...origins.map((o) => o.origX));
  const grpMinY = Math.min(...origins.map((o) => o.origY));
  const grpMaxX = Math.max(...origins.map((o) => o.origX + o.box.w));
  const grpMaxY = Math.max(...origins.map((o) => o.origY + o.box.h));
  const minDx = -grpMinX;
  const minDy = -grpMinY;
  const maxDx = Math.max(minDx, page.width - grpMaxX);
  const maxDy = Math.max(minDy, page.height - grpMaxY);

  // Snap guides relative to group edges / center
  const snapThresholdPt = 4;
  const snapV = $("snapV");
  const snapH = $("snapH");
  const grpCenterX = (grpMinX + grpMaxX) / 2;

  let moved = false;

  function onMove(ev) {
    let dx = (ev.clientX - startX) / scale;
    let dy = (ev.clientY - startY) / scale;
    if (!moved && Math.hypot(ev.clientX - startX, ev.clientY - startY) < 3) return;
    if (!moved) {
      pushUndoBatch(movable);
      moved = true;
      for (const o of origins) {
        if (o.el) {
          o.el.classList.remove("has-orig-crop");
          o.el.style.backgroundImage = "";
        }
      }
    }

    // Clamp whole group together so relative spacing never breaks!
    dx = Math.max(minDx, Math.min(maxDx, dx));
    dy = Math.max(minDy, Math.min(maxDy, dy));

    // Gentle snap of group center to page center
    let showV = null;
    if (Math.abs((grpCenterX + dx) - page.width / 2) < snapThresholdPt) {
      dx = page.width / 2 - grpCenterX;
      showV = page.width / 2;
    }
    snapV.hidden = showV === null;
    if (showV !== null) snapV.style.left = `${showV * scale}px`;
    snapH.hidden = true;

    for (const o of origins) {
      o.box.x = Math.round((o.origX + dx) * 10) / 10;
      o.box.y = Math.round((o.origY + dy) * 10) / 10;
      if (o.el) applyBoxStyleToEl(o.el, o.box, scale);
    }
  }

  function onUp() {
    window.removeEventListener("pointermove", onMove);
    window.removeEventListener("pointerup", onUp);
    snapV.hidden = true;
    snapH.hidden = true;
    if (moved) {
      saveBulkMoveNow(movable);
      if (movable.length < allSelected.length) {
        toast(`${movable.length} bloc(s) déplacé(s) (${allSelected.length - movable.length} verrouillé(s) en original).`, "");
      }
    } else {
      // Plain click on a box inside multi-selection -> collapse selection to just that box
      selectBox(clickedBoxId, false);
    }
  }

  window.addEventListener("pointermove", onMove);
  window.addEventListener("pointerup", onUp);
}

function startResize(e, box, el, dir) {
  const page = currentPageModel();
  if (!page) return;
  const scale = pxPerPt();
  const startX = e.clientX;
  const startY = e.clientY;
  const orig = { x: box.x, y: box.y, w: box.w, h: box.h };
  pushUndo(box);

  function onMove(ev) {
    const dx = (ev.clientX - startX) / scale;
    const dy = (ev.clientY - startY) / scale;
    let { x, y, w, h } = orig;

    if (dir.includes("e")) w = Math.max(14, orig.w + dx);
    if (dir.includes("s")) h = Math.max(10, orig.h + dy);
    if (dir.includes("w")) {
      const nw = Math.max(14, orig.w - dx);
      x = orig.x + (orig.w - nw);
      w = nw;
    }
    if (dir.includes("n")) {
      const nh = Math.max(10, orig.h - dy);
      y = orig.y + (orig.h - nh);
      h = nh;
    }

    el.classList.remove("has-orig-crop");
    el.style.backgroundImage = "";
    box.x = Math.round(x * 10) / 10;
    box.y = Math.round(y * 10) / 10;
    box.w = Math.round(w * 10) / 10;
    box.h = Math.round(h * 10) / 10;
    applyBoxStyleToEl(el, box, scale);
    checkBoxOverflow(el, box);
    updateGeomInputs(box);
  }

  function onUp() {
    window.removeEventListener("pointermove", onMove);
    window.removeEventListener("pointerup", onUp);
    saveBoxNow(box.id);
  }

  window.addEventListener("pointermove", onMove);
  window.addEventListener("pointerup", onUp);
}

function selectBox(boxId, additive = false) {
  if (additive) {
    if (state.selectedBoxIds.has(boxId)) {
      state.selectedBoxIds.delete(boxId);
    } else {
      state.selectedBoxIds.add(boxId);
    }
    state.editingBoxId = null;
    syncPrimarySelection();
    renderCanvas();
    renderInspector();
    renderSidebar();
    updateBulkBar();
    return;
  }
  if (state.selectedBoxIds.size === 1 && state.selectedBoxId === boxId) return;
  state.selectedBoxIds = new Set([boxId]);
  state.selectedBoxId = boxId;
  state.editingBoxId = null;
  renderCanvas();
  renderInspector();
  renderSidebar();
  updateBulkBar();
}

function enterInlineEdit(boxId) {
  const box = findBox(boxId);
  if (!box) return;
  pushUndo(box);
  state.selectedBoxIds = new Set([boxId]);
  state.selectedBoxId = boxId;
  state.editingBoxId = boxId;
  updateBulkBar();
  renderCanvas();
  renderInspector();
  requestAnimationFrame(() => {
    const content = document.querySelector(`.tbox[data-id="${CSS.escape(boxId)}"] .tbox-content`);
    if (content) {
      content.focus();
      const range = document.createRange();
      range.selectNodeContents(content);
      range.collapse(false);
      const sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(range);
    }
  });
}

// ---- Smart Auto-Fit (Expand into free space FIRST, then tighten line-height & shrink font) ----
function computeFreeHorizontalBounds(box, page) {
  const gutter = 10;
  const margin = Math.max(16, Math.min(36, box.orig_x));
  let maxRight = page.width - margin;
  let minLeft = margin;

  for (const other of page.boxes) {
    if (other.id === box.id || !other.visible) continue;
    // Check vertical band overlap
    const vOverlap = Math.min(box.y + box.h, other.y + other.h) - Math.max(box.y, other.y);
    if (vOverlap <= -2) continue;

    if (other.x >= box.x + box.w - 4) {
      maxRight = Math.min(maxRight, other.x - gutter);
    } else if (other.x + other.w <= box.x + 4) {
      minLeft = Math.max(minLeft, other.x + other.w + gutter);
    }
  }
  return {
    minLeft: Math.min(box.x, minLeft),
    maxRight: Math.max(box.x + box.w, maxRight),
  };
}

function autoFitBox(boxId, silent = false) {
  const box = findBox(boxId);
  const page = currentPageModel();
  if (!box || !page || box.keep_original) return false;
  const el = document.querySelector(`.tbox[data-id="${CSS.escape(boxId)}"]`);
  if (!el) return false;
  if (!checkBoxOverflow(el, box)) return false;

  pushUndo(box);
  const scale = pxPerPt();
  const { minLeft, maxRight } = computeFreeHorizontalBounds(box, page);
  const origRight = box.x + box.w;
  const isShortSingleLineOrig = box.orig_h < box.orig_font_size * 1.9;
  // Only keep width tight if the user explicitly set a pill background color
  const isPillLike = Boolean(box.bg_color) && isShortSingleLineOrig && box.orig_w < 130;

  // Step 1: Expand horizontally into empty space so headings ("Les étiquettes", "Cinq choses...") stay on 1 crisp line!
  if (!isPillLike) {
    if (box.align === "right" && box.x > minLeft + 4) {
      let w = box.w;
      const maxW = origRight - minLeft;
      while (w < maxW && checkBoxOverflow(el, box)) {
        w = Math.min(maxW, w + 12);
        box.w = Math.round(w * 10) / 10;
        box.x = Math.round((origRight - box.w) * 10) / 10;
        applyBoxStyleToEl(el, box, scale);
      }
    } else if (box.align === "left" && origRight < maxRight - 4) {
      let w = box.w;
      const maxW = maxRight - box.x;
      while (w < maxW && checkBoxOverflow(el, box)) {
        w = Math.min(maxW, w + 12);
        box.w = Math.round(w * 10) / 10;
        applyBoxStyleToEl(el, box, scale);
      }
    } else if (box.align === "center") {
      const cx = box.x + box.w / 2;
      const maxHalf = Math.min(cx - minLeft, maxRight - cx);
      let w = box.w;
      while (w < maxHalf * 2 && checkBoxOverflow(el, box)) {
        w = Math.min(maxHalf * 2, w + 16);
        box.w = Math.round(w * 10) / 10;
        box.x = Math.round((cx - box.w / 2) * 10) / 10;
        applyBoxStyleToEl(el, box, scale);
      }
    }
  }

  // Step 2: Slightly tighten line-height on multi-line paragraphs if still overflowing
  if (checkBoxOverflow(el, box) && (box.line_height || 1.2) > 1.12) {
    box.line_height = Math.max(1.08, Math.round(((box.line_height || 1.2) - 0.08) * 100) / 100);
    applyBoxStyleToEl(el, box, scale);
  }

  // Step 3: Gently reduce letter-spacing on wide-tracked uppercase labels before shrinking font
  if (checkBoxOverflow(el, box) && (box.letter_spacing || 0) > 0.2) {
    let ls = box.letter_spacing;
    while (ls > 0 && checkBoxOverflow(el, box)) {
      ls = Math.max(0, Math.round((ls - 0.25) * 100) / 100);
      box.letter_spacing = ls;
      applyBoxStyleToEl(el, box, scale);
    }
  }

  // Step 4: Shrink font_size cleanly until nothing spills out of its box!
  let size = box.font_size;
  const minSize = Math.max(4.5, box.orig_font_size * 0.48);
  while (size > minSize && checkBoxOverflow(el, box)) {
    size = Math.round((size - 0.4) * 10) / 10;
    box.font_size = size;
    applyBoxStyleToEl(el, box, scale);
  }

  saveBoxNow(box.id);
  if (state.selectedBoxId === box.id) renderInspector();
  if (!silent) toast(`Zone ajustée (${box.font_size} pt, L=${box.w} pt).`, "ok");
  return true;
}

function autoFitAllOnPage() {
  const page = currentPageModel();
  if (!page) return;
  let count = 0;
  for (const box of page.boxes) {
    if (!box.visible || box.keep_original) continue;
    if (autoFitBox(box.id, true)) count++;
  }
  toast(count ? `${count} zone${count > 1 ? "s" : ""} ajustée${count > 1 ? "s" : ""} sans chevauchement.` : "Aucune zone ne déborde.", "ok");
}

// ---- Inspector ----
function renderInspector() {
  const selCount = state.selectedBoxIds.size;
  updateBulkBar();
  if (selCount >= 2) {
    $("inspectorEmpty").hidden = true;
    $("inspectorForm").hidden = true;
    $("multiInspectorForm").hidden = false;
    $("multiCountLabel").textContent = `${selCount} zones sélectionnées`;
    return;
  }
  $("multiInspectorForm").hidden = true;
  const box = state.selectedBoxId ? findBox(state.selectedBoxId) : null;
  $("inspectorEmpty").hidden = !!box;
  $("inspectorForm").hidden = !box;
  if (!box) return;

  const badge = $("inspStatus");
  if (box.keep_original) {
    badge.className = "status-badge kept";
    badge.textContent = "Original intact";
  } else {
    badge.className = "status-badge " + box.status;
    badge.textContent = box.status === "translated" ? "Traduit" : box.status === "edited" ? "Modifié" : "Original";
  }
  $("btnKeepOriginal").textContent = box.keep_original ? "Réactiver l'édition" : "Garder l'original";
  $("btnKeepOriginal").className = box.keep_original ? "btn btn-primary btn-xs" : "btn btn-secondary btn-xs";
  $("keepOriginalBanner").hidden = !box.keep_original;
  $("btnToggleVisible").textContent = box.visible ? "Masquer" : "Afficher";
  $("btnRetranslateBox").disabled = !!box.keep_original;
  $("btnAutoFitBox").disabled = !!box.keep_original;
  $("btnStartInlineEdit").disabled = !!box.keep_original;
  $("inspOriginal").textContent = box.original_text;

  // Ensure box font exists in select
  const sel = $("inspFont");
  if (![...sel.options].some((o) => o.value === box.font)) {
    const opt = document.createElement("option");
    opt.value = box.font;
    opt.textContent = box.font;
    sel.appendChild(opt);
  }
  sel.value = box.font;

  $("inspSize").value = box.font_size;
  $("inspLineHeight").value = box.line_height || 1.2;
  $("inspColor").value = normalizeHex(box.color || "#000000");
  $("inspBgColor").value = normalizeHex(box.bg_color || "#ffffff");

  $("btnBold").classList.toggle("active", !!box.bold);
  $("btnItalic").classList.toggle("active", !!box.italic);
  $("btnUnderline").classList.toggle("active", !!box.underline);
  document.querySelectorAll(".align-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.align === box.align);
  });

  updateGeomInputs(box);

  const el = document.querySelector(`.tbox[data-id="${CSS.escape(box.id)}"]`);
  $("overflowAlert").hidden = el ? !el.classList.contains("overflow") : true;
}

function updateGeomInputs(box) {
  $("inspX").value = Math.round(box.x * 10) / 10;
  $("inspY").value = Math.round(box.y * 10) / 10;
  $("inspW").value = Math.round(box.w * 10) / 10;
  $("inspH").value = Math.round(box.h * 10) / 10;
}

function normalizeHex(c) {
  if (/^#[0-9a-f]{6}$/i.test(c)) return c;
  return "#000000";
}

function updateSelectedBox(mutator, reRenderInspector = true) {
  const box = state.selectedBoxId ? findBox(state.selectedBoxId) : null;
  if (!box) return;
  pushUndo(box);
  mutator(box);
  const el = document.querySelector(`.tbox[data-id="${CSS.escape(box.id)}"]`);
  if (el) {
    el.classList.remove("has-orig-crop");
    el.style.backgroundImage = "";
    applyBoxStyleToEl(el, box, pxPerPt());
    checkBoxOverflow(el, box);
  }
  saveBoxDebounced(box.id, 120);
  if (reRenderInspector) renderInspector();
}

function applyInlineOrBoxFormat(cmd, prop) {
  const box = state.selectedBoxId ? findBox(state.selectedBoxId) : null;
  if (!box) return;
  if (state.editingBoxId === box.id) {
    const sel = window.getSelection();
    if (sel && !sel.isCollapsed) {
      document.execCommand(cmd, false, null);
      const content = document.querySelector(`.tbox[data-id="${CSS.escape(box.id)}"] .tbox-content`);
      if (content) {
        box.html = content.innerHTML;
        box.translated_text = content.innerText;
        box.status = "edited";
        saveBoxDebounced(box.id);
      }
      return;
    }
  }
  updateSelectedBox((b) => {
    b[prop] = !b[prop];
  });
}

// ---- Undo / Redo (supports single & batch snapshots!) ----
function performUndo() {
  if (!state.undoStack.length) return;
  const batch = state.undoStack.pop();
  const entries = batch.entries || [batch];
  const redoEntries = [];
  for (const entry of entries) {
    const box = findBox(entry.boxId);
    if (!box) continue;
    redoEntries.push({ boxId: box.id, snapshot: cloneBox(box) });
    Object.assign(box, entry.snapshot);
    saveBoxNow(box.id);
  }
  state.redoStack.push({ entries: redoEntries });
  updateUndoRedoButtons();
  renderCanvas();
  renderInspector();
  renderSidebar();
  updateProgressSummary();
}

function performRedo() {
  if (!state.redoStack.length) return;
  const batch = state.redoStack.pop();
  const entries = batch.entries || [batch];
  const undoEntries = [];
  for (const entry of entries) {
    const box = findBox(entry.boxId);
    if (!box) continue;
    undoEntries.push({ boxId: box.id, snapshot: cloneBox(box) });
    Object.assign(box, entry.snapshot);
    saveBoxNow(box.id);
  }
  state.undoStack.push({ entries: undoEntries });
  updateUndoRedoButtons();
  renderCanvas();
  renderInspector();
  renderSidebar();
  updateProgressSummary();
}

async function applyBulkKeepOriginal(keep) {
  if (!state.project || state.selectedBoxIds.size === 0) return;
  const ids = Array.from(state.selectedBoxIds);
  const boxes = ids.map((id) => findBox(id)).filter(Boolean);
  pushUndoBatch(boxes);
  try {
    const updatedList = await apiJson(`/api/projects/${state.project.id}/boxes/keep-original-bulk`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ box_ids: ids, keep }),
    });
    for (const u of updatedList) {
      const target = findBox(u.id);
      if (target) Object.assign(target, u);
    }
    state.editingBoxId = null;
    renderCanvas();
    renderInspector();
    renderSidebar();
    updateProgressSummary();
    toast(
      keep
        ? `${updatedList.length} zone${updatedList.length > 1 ? "s" : ""} repassée${updatedList.length > 1 ? "s" : ""} en forme originale (verrouillées).`
        : `Édition réactivée sur ${updatedList.length} zone${updatedList.length > 1 ? "s" : ""}.`,
      "ok"
    );
  } catch (err) {
    toast("Erreur : " + err.message, "err");
  }
}

// ---- Translation (SSE Streaming) ----
async function runTranslation({ boxIds = null, pageIndex = null, onlyUntranslated = false } = {}) {
  if (!state.project) return;
  if (state.translateAbort) state.translateAbort.abort();

  const controller = new AbortController();
  state.translateAbort = controller;

  $("progressModal").hidden = false;
  $("progressError").hidden = true;
  $("progressProvider").hidden = true;
  $("progressProvider").textContent = "";
  $("progressBar").style.width = "0%";
  $("progressLabel").textContent = "Connexion au moteur…";

  try {
    const resp = await fetch(`/api/projects/${state.project.id}/translate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      signal: controller.signal,
      body: JSON.stringify({
        settings: state.settings,
        box_ids: boxIds,
        page_index: pageIndex,
        only_untranslated: onlyUntranslated,
      }),
    });

    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);

    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let total = 0;
    let doneCount = 0;
    let errMsg = "";
    const autoFitted = [];

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split("\n\n");
      buffer = parts.pop() || "";

      for (const chunk of parts) {
        const line = chunk.trim();
        if (!line.startsWith("data:")) continue;
        const ev = JSON.parse(line.slice(5).trim());

        if (ev.type === "start") {
          total = ev.total;
          $("progressLabel").textContent = `0 / ${total} zone${total > 1 ? "s" : ""}…`;
        } else if (ev.type === "active_provider") {
          $("progressProvider").textContent = `IA active : ${ev.name}`;
          $("progressProvider").hidden = false;
        } else if (ev.type === "provider_switch") {
          const msg = `Limite atteinte sur ${ev.from} → bascule auto vers ${ev.to} !`;
          $("progressProvider").textContent = msg;
          $("progressProvider").hidden = false;
          toast(msg, "");
        } else if (ev.type === "box") {
          const box = findBox(ev.box_id);
          if (box) {
            box.translated_text = ev.translated_text;
            box.html = ev.html;
            box.status = ev.status;
            if (ev.page === state.currentPage) {
              const el = document.querySelector(`.tbox[data-id="${CSS.escape(box.id)}"]`);
              if (el) {
                el.classList.remove("has-orig-crop");
                el.style.backgroundImage = "";
                const content = el.querySelector(".tbox-content");
                if (content) content.innerHTML = sanitizeHtmlFragment(box.html);
                el.classList.add("translated");
                if (state.settings.auto_fit && checkBoxOverflow(el, box)) {
                  autoFitted.push(box.id);
                }
              }
            }
          }
          doneCount++;
          const pct = total ? Math.round((ev.current / total) * 100) : 100;
          $("progressBar").style.width = `${pct}%`;
          $("progressLabel").textContent = `${ev.current} / ${total} zone${total > 1 ? "s" : ""} traduite${doneCount > 1 ? "s" : ""}…`;
        } else if (ev.type === "error") {
          errMsg = ev.message;
          $("progressError").textContent = ev.message;
          $("progressError").hidden = false;
        } else if (ev.type === "done") {
          // Run smart expand + shrink across ALL newly translated boxes on the current page
          if (state.settings.auto_fit) {
            renderCanvas();
            requestAnimationFrame(() => {
              const curPage = currentPageModel();
              if (curPage) {
                for (const b of curPage.boxes) {
                  if (b.visible && !b.keep_original && (b.status === "translated" || autoFitted.includes(b.id))) {
                    autoFitBox(b.id, true);
                  }
                }
              }
              renderInspector();
            });
          } else {
            for (const bid of autoFitted) autoFitBox(bid, true);
          }
          renderSidebar();
          renderInspector();
          updateProgressSummary();
          if (ev.errors > 0 && ev.translated === 0) {
            $("progressLabel").textContent = "Traduction impossible — vérifiez votre moteur local.";
            toast(errMsg || "Moteur local indisponible.", "err");
          } else {
            $("progressModal").hidden = true;
            toast(
              `${ev.translated} zone${ev.translated > 1 ? "s" : ""} traduite${ev.translated > 1 ? "s" : ""} en français !`,
              "ok"
            );
          }
        }
      }
    }
  } catch (err) {
    if (err.name === "AbortError") {
      toast("Traduction interrompue.", "");
    } else {
      $("progressError").textContent = err.message;
      $("progressError").hidden = false;
      toast("Erreur de traduction : " + err.message, "err");
    }
  } finally {
    if (state.translateAbort === controller) {
      state.translateAbort = null;
    }
  }
}

// ---- Export ----
async function triggerExport(fmt) {
  if (!state.project) return;
  await flushPendingSaves();
  toast(`Génération du fichier ${fmt.toUpperCase()}…`, "");
  window.location.href = `/api/projects/${encodeURIComponent(state.project.id)}/export/${encodeURIComponent(fmt)}`;
}

// ---- Event Wiring ----
function wireEvents() {
  $("btnHome").addEventListener("click", showHome);
  $("fileInput").addEventListener("change", (e) => handleUploadFile(e.target.files[0]));

  // Drag & Drop upload
  const dz = $("dropZone");
  dz.addEventListener("click", () => $("fileInput").click());
  ["dragenter", "dragover"].forEach((ev) =>
    dz.addEventListener(ev, (e) => {
      e.preventDefault();
      dz.classList.add("drag-over");
    })
  );
  ["dragleave", "drop"].forEach((ev) =>
    dz.addEventListener(ev, (e) => {
      e.preventDefault();
      dz.classList.remove("drag-over");
    })
  );
  dz.addEventListener("drop", (e) => {
    e.preventDefault();
    e.stopPropagation();
    const f = e.dataTransfer?.files?.[0];
    if (f) {
      handleUploadFile(f);
    } else {
      toast("Aucun fichier détecté. Essayez via le bouton « Importer ».", "err");
    }
  });

  // Global window drag & drop so dropping outside the dashed box doesn't open the PDF in the browser tab
  window.addEventListener("dragover", (e) => {
    if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files")) {
      e.preventDefault();
    }
  });
  window.addEventListener("drop", (e) => {
    if (e.target.closest("#dropZone")) return;
    if (e.dataTransfer?.files?.length) {
      e.preventDefault();
      handleUploadFile(e.dataTransfer.files[0]);
    }
  });

  // View mode
  document.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".seg-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.viewMode = btn.dataset.mode;
      fitZoomToViewport();
      renderCanvas();
    });
  });

  // Sidebar tabs
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.activeTab = btn.dataset.tab;
      $("pagesPanel").hidden = state.activeTab !== "pages";
      $("boxesPanel").hidden = state.activeTab !== "boxes";
    });
  });
  $("boxSearch").addEventListener("input", (e) => {
    state.searchQuery = e.target.value;
    renderSidebar();
  });

  // Canvas click deselect & marquee drag-selection rectangle
  $("canvasViewport").addEventListener("pointerdown", (e) => {
    if (e.target.closest(".tbox") || e.target.closest(".handle") || e.target.closest(".bulk-bar")) return;
    if (e.button !== 0 || !state.project || state.viewMode === "original") return;

    const page = currentPageModel();
    const sheet = $("pageSheet");
    const marquee = $("marqueeRect");
    if (!page || !sheet || !marquee) return;

    const additive = e.shiftKey || e.ctrlKey || e.metaKey;
    const baseSelection = additive ? new Set(state.selectedBoxIds) : new Set();
    const rect = sheet.getBoundingClientRect();
    const scale = pxPerPt();
    const startX = e.clientX - rect.left;
    const startY = e.clientY - rect.top;
    let dragging = false;

    function onMove(ev) {
      const curX = ev.clientX - rect.left;
      const curY = ev.clientY - rect.top;
      if (!dragging && Math.hypot(curX - startX, curY - startY) < 5) return;
      dragging = true;
      const x0 = Math.min(startX, curX);
      const y0 = Math.min(startY, curY);
      const x1 = Math.max(startX, curX);
      const y1 = Math.max(startY, curY);
      marquee.hidden = false;
      marquee.style.left = `${x0}px`;
      marquee.style.top = `${y0}px`;
      marquee.style.width = `${x1 - x0}px`;
      marquee.style.height = `${y1 - y0}px`;

      // Highlight boxes intersecting rectangle (in PDF pt)
      const ptX0 = x0 / scale;
      const ptY0 = y0 / scale;
      const ptX1 = x1 / scale;
      const ptY1 = y1 / scale;
      const nextSel = new Set(baseSelection);
      for (const b of page.boxes) {
        if (!b.visible) continue;
        const bx = b.keep_original ? b.orig_x : b.x;
        const by = b.keep_original ? b.orig_y : b.y;
        const bw = b.keep_original ? b.orig_w : b.w;
        const bh = b.keep_original ? b.orig_h : b.h;
        const hits = bx < ptX1 && bx + bw > ptX0 && by < ptY1 && by + bh > ptY0;
        if (hits) nextSel.add(b.id);
      }
      state.selectedBoxIds = nextSel;
      syncPrimarySelection();
      document.querySelectorAll(".tbox").forEach((el) => {
        el.classList.toggle("selected", nextSel.has(el.dataset.id));
      });
      updateBulkBar();
    }

    function onUp() {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      marquee.hidden = true;
      if (!dragging) {
        if (!additive && (state.selectedBoxIds.size > 0 || state.editingBoxId)) {
          clearSelection();
          renderCanvas();
          renderInspector();
          renderSidebar();
          updateBulkBar();
        }
      } else {
        state.editingBoxId = null;
        renderCanvas();
        renderInspector();
        renderSidebar();
        updateBulkBar();
      }
    }

    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
  });

  // Zoom & Undo/Redo
  $("btnZoomIn").addEventListener("click", () => setZoom(state.zoom + 0.15));
  $("btnZoomOut").addEventListener("click", () => setZoom(state.zoom - 0.15));
  $("btnZoomFit").addEventListener("click", () => {
    fitZoomToViewport();
    renderCanvas();
  });
  $("btnUndo").addEventListener("click", performUndo);
  $("btnRedo").addEventListener("click", performRedo);
  $("btnAutoFitAll").addEventListener("click", autoFitAllOnPage);

  // Dropdowns
  $("btnTranslateMenu").addEventListener("click", (e) => {
    e.stopPropagation();
    $("translateDropdown").hidden = !$("translateDropdown").hidden;
    $("exportDropdown").hidden = true;
  });
  $("btnExport").addEventListener("click", (e) => {
    e.stopPropagation();
    $("exportDropdown").hidden = !$("exportDropdown").hidden;
    $("translateDropdown").hidden = true;
  });
  document.addEventListener("click", () => {
    $("translateDropdown").hidden = true;
    $("exportDropdown").hidden = true;
  });

  // Translation actions
  $("btnTranslateAll").addEventListener("click", () => runTranslation());
  $("actTranslatePage").addEventListener("click", () => runTranslation({ pageIndex: state.currentPage }));
  $("actTranslateRemaining").addEventListener("click", () => runTranslation({ onlyUntranslated: true }));
  $("btnCancelTranslate").addEventListener("click", () => {
    state.translateAbort?.abort();
    $("progressModal").hidden = true;
  });

  // Export actions
  $("actExportPdf").addEventListener("click", () => triggerExport("pdf"));
  $("actExportDocx").addEventListener("click", () => triggerExport("docx"));

  // Multi-selection bulk controls (right inspector + floating bottom bar)
  const bulkClear = () => {
    clearSelection();
    renderCanvas();
    renderInspector();
    renderSidebar();
    updateBulkBar();
  };
  const bulkRetranslate = () => {
    const ids = Array.from(state.selectedBoxIds);
    if (ids.length) runTranslation({ boxIds: ids });
  };
  $("btnBulkKeepOriginal").addEventListener("click", () => applyBulkKeepOriginal(true));
  $("barKeepOriginal").addEventListener("click", () => applyBulkKeepOriginal(true));
  $("btnBulkUnlockOriginal").addEventListener("click", () => applyBulkKeepOriginal(false));
  $("barUnlockOriginal").addEventListener("click", () => applyBulkKeepOriginal(false));
  $("btnBulkRetranslate").addEventListener("click", bulkRetranslate);
  $("barRetranslate").addEventListener("click", bulkRetranslate);
  $("btnBulkAutoFit").addEventListener("click", () => {
    let n = 0;
    for (const id of state.selectedBoxIds) {
      if (autoFitBox(id, true)) n++;
    }
    toast(n ? `${n} zone${n > 1 ? "s" : ""} ajustée${n > 1 ? "s" : ""}.` : "Aucune zone sélectionnée ne déborde.", "ok");
  });
  $("btnBulkClearSelection").addEventListener("click", bulkClear);
  $("barClear").addEventListener("click", bulkClear);

  // Inspector controls
  $("btnKeepOriginal").addEventListener("click", async () => {
    if (!state.project || !state.selectedBoxId) return;
    const box = findBox(state.selectedBoxId);
    if (!box) return;
    const nextVal = !box.keep_original;
    pushUndo(box);
    const updated = await apiJson(
      `/api/projects/${state.project.id}/boxes/${box.id}/keep-original?keep=${nextVal}`,
      { method: "POST" }
    );
    Object.assign(box, updated);
    state.editingBoxId = null;
    renderCanvas();
    renderInspector();
    renderSidebar();
    updateProgressSummary();
    toast(
      nextVal
        ? "Forme originale restaurée et verrouillée (ne sera plus modifiée à l'export ni retraduite)."
        : "Édition réactivée sur ce bloc.",
      "ok"
    );
  });
  $("btnRetranslateBox").addEventListener("click", () => {
    if (state.selectedBoxId) runTranslation({ boxIds: [state.selectedBoxId] });
  });
  $("btnAutoFitBox").addEventListener("click", () => {
    if (state.selectedBoxId) autoFitBox(state.selectedBoxId);
  });
  $("btnToggleVisible").addEventListener("click", () => {
    updateSelectedBox((b) => (b.visible = !b.visible));
    renderCanvas();
    updateProgressSummary();
  });
  $("btnResetBox").addEventListener("click", async () => {
    if (!state.project || !state.selectedBoxId) return;
    const box = findBox(state.selectedBoxId);
    if (!box) return;
    pushUndo(box);
    const updated = await apiJson(`/api/projects/${state.project.id}/boxes/${box.id}/reset`, { method: "POST" });
    Object.assign(box, updated);
    renderCanvas();
    renderInspector();
    renderSidebar();
    updateProgressSummary();
    toast("Zone restaurée à l'original.", "ok");
  });
  $("btnStartInlineEdit").addEventListener("click", () => {
    if (state.selectedBoxId) enterInlineEdit(state.selectedBoxId);
  });

  $("inspFont").addEventListener("change", (e) => updateSelectedBox((b) => (b.font = e.target.value)));
  $("inspSize").addEventListener("input", (e) => {
    const v = parseFloat(e.target.value);
    if (!isNaN(v) && v >= 4 && v <= 144) updateSelectedBox((b) => (b.font_size = v), false);
  });
  $("btnSizeDown").addEventListener("click", () =>
    updateSelectedBox((b) => (b.font_size = Math.max(4, Math.round((b.font_size - 0.5) * 10) / 10)))
  );
  $("btnSizeUp").addEventListener("click", () =>
    updateSelectedBox((b) => (b.font_size = Math.min(144, Math.round((b.font_size + 0.5) * 10) / 10)))
  );
  $("inspLineHeight").addEventListener("input", (e) => {
    const v = parseFloat(e.target.value);
    if (!isNaN(v) && v >= 0.8 && v <= 3) updateSelectedBox((b) => (b.line_height = v), false);
  });
  $("btnBold").addEventListener("click", () => applyInlineOrBoxFormat("bold", "bold"));
  $("btnItalic").addEventListener("click", () => applyInlineOrBoxFormat("italic", "italic"));
  $("btnUnderline").addEventListener("click", () => applyInlineOrBoxFormat("underline", "underline"));
  document.querySelectorAll(".align-btn").forEach((b) => {
    b.addEventListener("click", () => updateSelectedBox((box) => (box.align = b.dataset.align)));
  });

  $("inspColor").addEventListener("input", (e) => updateSelectedBox((b) => (b.color = e.target.value), false));
  $("inspBgColor").addEventListener("input", (e) => updateSelectedBox((b) => (b.bg_color = e.target.value), false));
  $("btnClearBg").addEventListener("click", () => updateSelectedBox((b) => (b.bg_color = null), false));

  for (const [id, prop, min] of [
    ["inspX", "x", 0],
    ["inspY", "y", 0],
    ["inspW", "w", 10],
    ["inspH", "h", 8],
  ]) {
    $(id).addEventListener("input", (e) => {
      const v = parseFloat(e.target.value);
      if (!isNaN(v) && v >= min) updateSelectedBox((b) => (b[prop] = v), false);
    });
  }

  // Settings Modal
  const openSettings = async () => {
    $("setProvider").value = state.settings.provider;
    $("setBaseUrl").value = state.settings.base_url;
    $("setModel").value = state.settings.model;
    $("setSourceLang").value = state.settings.source_lang;
    $("setTone").value = state.settings.tone;
    $("setPreserveStyles").checked = state.settings.preserve_inline_styles;
    $("setAutoFit").checked = state.settings.auto_fit;
    toggleSettingsFields();
    $("settingsModal").hidden = false;
    await refreshEngines(false);
    if ($("setProvider").value === "cloud") {
      loadCloudAiConfig();
    } else if ($("setProvider").value === "native") {
      await loadNativeTiers();
      loadNativePacks(false);
    }
  };
  $("btnEngineStatus").addEventListener("click", openSettings);
  $("btnBannerSettings").addEventListener("click", openSettings);
  $("actOpenSettings").addEventListener("click", openSettings);
  $("closeSettings").addEventListener("click", () => ($("settingsModal").hidden = true));
  $("setProvider").addEventListener("change", () => {
    const p = $("setProvider").value;
    if (p === "lmstudio") $("setBaseUrl").value = "http://127.0.0.1:1234/v1";
    else if (p === "ollama") $("setBaseUrl").value = "http://127.0.0.1:11434";
    toggleSettingsFields();
    populateModelSuggestions(state.engines);
    if (p === "cloud") {
      loadCloudAiConfig();
    } else if (p === "native") {
      loadNativeTiers();
      loadNativePacks(false);
    }
  });
  $("aiPresetSelect").addEventListener("change", applySelectedAiPreset);
  $("btnToggleKeyVis").addEventListener("click", () => {
    const inp = $("aiNewKey");
    inp.type = inp.type === "password" ? "text" : "password";
  });
  $("btnAddAiKey").addEventListener("click", addAiKeyFromForm);
  $("aiFallbackNative").addEventListener("change", async (e) => {
    try {
      await apiJson("/api/ai/options", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ fallback_to_native: e.target.checked }),
      });
    } catch {}
  });
  document.querySelectorAll(".tier-card").forEach((card) => {
    card.addEventListener("click", () => {
      state.settings.quality_tier = card.dataset.tier;
      renderTierCards();
      toggleSettingsFields();
    });
  });
  $("btnInstallTier").addEventListener("click", () => installSelectedTier());
  $("btnDeleteTier").addEventListener("click", () => deleteSelectedTier());
  $("btnRefreshCatalog").addEventListener("click", () => loadNativePacks(true));
  $("packSearch").addEventListener("input", () => renderNativePacks());
  $("btnRefreshEngines").addEventListener("click", () => refreshEngines(false));
  $("saveSettings").addEventListener("click", () => {
    state.settings.provider = $("setProvider").value;
    state.settings.base_url = $("setBaseUrl").value.trim();
    state.settings.model = $("setModel").value.trim();
    state.settings.source_lang = $("setSourceLang").value;
    state.settings.tone = $("setTone").value;
    state.settings.preserve_inline_styles = $("setPreserveStyles").checked;
    state.settings.auto_fit = $("setAutoFit").checked;
    saveSettingsLocal();
    $("settingsModal").hidden = true;
    refreshEngines(true);
    toast("Paramètres enregistrés.", "ok");
  });

  // Keyboard shortcuts
  window.addEventListener("keydown", (e) => {
    const inInput = ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName);
    if (state.editingBoxId || inInput) return;

    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") {
      e.preventDefault();
      if (e.shiftKey) performRedo();
      else performUndo();
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "y") {
      e.preventDefault();
      performRedo();
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "a") {
      const page = currentPageModel();
      if (page && state.viewMode !== "original") {
        e.preventDefault();
        state.selectedBoxIds = new Set(page.boxes.filter((b) => b.visible).map((b) => b.id));
        syncPrimarySelection();
        renderCanvas();
        renderInspector();
        renderSidebar();
        updateBulkBar();
      }
      return;
    }
    if (e.key === "Escape" && state.selectedBoxIds.size > 0) {
      clearSelection();
      renderCanvas();
      renderInspector();
      renderSidebar();
      updateBulkBar();
      return;
    }
    if (!state.selectedBoxId) return;
    const step = e.shiftKey ? 10 : 1;

    // Group arrow-key nudge when 2+ boxes are selected
    if (state.selectedBoxIds.size > 1 && ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(e.key)) {
      e.preventDefault();
      const page = currentPageModel();
      if (!page) return;
      const movable = Array.from(state.selectedBoxIds)
        .map((id) => findBox(id))
        .filter((b) => b && !b.keep_original);
      if (!movable.length) return;
      let dx = e.key === "ArrowLeft" ? -step : e.key === "ArrowRight" ? step : 0;
      let dy = e.key === "ArrowUp" ? -step : e.key === "ArrowDown" ? step : 0;
      const minDx = -Math.min(...movable.map((b) => b.x));
      const minDy = -Math.min(...movable.map((b) => b.y));
      const maxDx = Math.max(minDx, page.width - Math.max(...movable.map((b) => b.x + b.w)));
      const maxDy = Math.max(minDy, page.height - Math.max(...movable.map((b) => b.y + b.h)));
      dx = Math.max(minDx, Math.min(maxDx, dx));
      dy = Math.max(minDy, Math.min(maxDy, dy));
      pushUndoBatch(movable);
      const scale = pxPerPt();
      for (const b of movable) {
        b.x = Math.round((b.x + dx) * 10) / 10;
        b.y = Math.round((b.y + dy) * 10) / 10;
        const el = document.querySelector(`.tbox[data-id="${CSS.escape(b.id)}"]`);
        if (el) {
          el.classList.remove("has-orig-crop");
          el.style.backgroundImage = "";
          applyBoxStyleToEl(el, b, scale);
        }
      }
      saveBulkMoveDebounced(movable);
      return;
    }

    if (state.selectedBoxIds.size > 1) return;
    const selBox = findBox(state.selectedBoxId);
    if (selBox?.keep_original && ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Enter", "Delete"].includes(e.key)) {
      return;
    }
    if (["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(e.key)) {
      e.preventDefault();
      updateSelectedBox((b) => {
        if (e.key === "ArrowLeft") b.x = Math.max(0, b.x - step);
        if (e.key === "ArrowRight") b.x += step;
        if (e.key === "ArrowUp") b.y = Math.max(0, b.y - step);
        if (e.key === "ArrowDown") b.y += step;
      });
    } else if (e.key === "Enter") {
      e.preventDefault();
      enterInlineEdit(state.selectedBoxId);
    } else if (e.key === "Escape") {
      state.selectedBoxId = null;
      renderCanvas();
      renderInspector();
    } else if (e.key === "Delete") {
      updateSelectedBox((b) => (b.visible = !b.visible));
      renderCanvas();
    }
  });

  window.addEventListener("resize", () => {
    if (state.project) {
      fitZoomToViewport();
      renderCanvas();
    }
  });
}

function toggleSettingsFields() {
  const prov = $("setProvider").value;
  const isCloud = prov === "cloud";
  const isNative = prov === "native";
  const isFast = (state.settings.quality_tier || "quality") === "fast";
  $("cloudAiGroup").hidden = !isCloud;
  $("nativeTierGroup").hidden = !isNative;
  $("nativePacksGroup").hidden = !(isNative && isFast);
  $("urlGroup").hidden = isNative || isCloud;
  $("modelGroup").hidden = isNative || isCloud;
}

// ---- Cloud AI API Key Manager & Failover Chain ----
let _aiConfigCache = null;

async function loadCloudAiConfig() {
  try {
    const cfg = await apiJson("/api/ai/config");
    _aiConfigCache = cfg;
    $("aiFallbackNative").checked = !!cfg.fallback_to_native;
    populateAiPresets(cfg.presets || []);
    renderAiChainList(cfg.providers || []);
  } catch (err) {
    toast("Erreur chargement clés IA : " + err.message, "err");
  }
}

function populateAiPresets(presets) {
  const sel = $("aiPresetSelect");
  const prev = sel.value;
  sel.innerHTML = "";
  for (const p of presets) {
    const opt = document.createElement("option");
    opt.value = p.preset;
    opt.textContent = p.is_free_tier ? `${p.name} (gratuit)` : p.name;
    sel.appendChild(opt);
  }
  if (prev && presets.some((p) => p.preset === prev)) sel.value = prev;
  applySelectedAiPreset();
}

function applySelectedAiPreset() {
  const presetKey = $("aiPresetSelect").value;
  const p = (_aiConfigCache?.presets || []).find((x) => x.preset === presetKey);
  if (!p) return;
  $("aiNewName").value = p.name;
  $("aiNewModel").value = p.default_model || "";
  $("aiNewUrl").value = p.base_url || "";
  $("aiPresetNote").textContent = p.note || "";
  const link = $("aiKeyPortalLink");
  if (p.key_url) {
    link.href = p.key_url;
    link.hidden = false;
  } else {
    link.hidden = true;
  }
}

function renderAiChainList(providers) {
  const listEl = $("aiChainList");
  listEl.innerHTML = "";
  if (!providers.length) {
    listEl.innerHTML = `<div class="probe-msg" style="padding:8px;border:1px dashed var(--border-strong);border-radius:8px">Aucune clé IA ajoutée. Ajoutez par exemple <strong>Google Gemini</strong> + <strong>Groq</strong> + <strong>DeepL Free</strong> ci-dessous : l'app basculera automatiquement de l'une à l'autre dès qu'un quota est atteint !</div>`;
    return;
  }
  providers.forEach((p, idx) => {
    const row = document.createElement("div");
    row.className = "ai-row" + (p.enabled ? "" : " disabled");
    const statusHint = p.in_cooldown
      ? `<span style="color:#fcd34d"> · pause ${p.cooldown_seconds}s</span>`
      : p.last_error
      ? `<span style="color:#fca5a5" title="${escapeAttr(p.last_error)}"> · erreur</span>`
      : "";
    row.innerHTML = `
      <div class="ai-row-left">
        <span class="ai-order-badge" title="Priorité de bascule">#${idx + 1}</span>
        <input type="checkbox" ${p.enabled ? "checked" : ""} data-toggle="${escapeAttr(p.id)}" title="Activer/désactiver" />
        <div style="min-width:0;flex:1">
          <div style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis">
            <strong>${escapeHtml(p.name)}</strong>
            ${p.is_free_tier ? '<span class="ai-free-pill">Gratuit</span>' : ""}
          </div>
          <div class="ai-key-tag">${escapeHtml(p.model || p.preset)} · ${escapeHtml(p.masked_key || "clé ok")}${statusHint}</div>
        </div>
      </div>
      <div class="ai-row-actions">
        <button type="button" class="icon-btn" data-up="${escapeAttr(p.id)}" title="Monter" ${idx === 0 ? "disabled" : ""}>↑</button>
        <button type="button" class="icon-btn" data-down="${escapeAttr(p.id)}" title="Descendre" ${idx === providers.length - 1 ? "disabled" : ""}>↓</button>
        <button type="button" class="btn btn-secondary btn-xs" data-test="${escapeAttr(p.id)}">Tester</button>
        ${p.from_env ? "" : `<button type="button" class="icon-btn" data-del="${escapeAttr(p.id)}" title="Supprimer">✕</button>`}
      </div>
    `;
    row.querySelector("[data-toggle]").addEventListener("change", async (e) => {
      _aiConfigCache = await apiJson(`/api/ai/providers/${p.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: e.target.checked }),
      });
      renderAiChainList(_aiConfigCache.providers);
      refreshEngines(true);
    });
    row.querySelector("[data-up]")?.addEventListener("click", () => moveAiProvider(idx, -1));
    row.querySelector("[data-down]")?.addEventListener("click", () => moveAiProvider(idx, 1));
    row.querySelector("[data-test]").addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      btn.textContent = "…";
      try {
        const res = await apiJson(`/api/ai/providers/${p.id}/test`, { method: "POST" });
        if (res.ok) {
          toast(`${p.name} OK (${res.latency_ms} ms) : « ${res.sample} »`, "ok");
        } else {
          toast(`${p.name} : ${res.error}`, "err");
        }
      } catch (err) {
        toast("Erreur test : " + err.message, "err");
      } finally {
        btn.disabled = false;
        btn.textContent = "Tester";
      }
    });
    row.querySelector("[data-del]")?.addEventListener("click", async () => {
      if (!confirm(`Supprimer « ${p.name} » ?`)) return;
      _aiConfigCache = await apiJson(`/api/ai/providers/${p.id}`, { method: "DELETE" });
      renderAiChainList(_aiConfigCache.providers);
      refreshEngines(true);
    });
    listEl.appendChild(row);
  });
}

async function moveAiProvider(idx, delta) {
  const list = (_aiConfigCache?.providers || []).slice();
  const targetIdx = idx + delta;
  if (targetIdx < 0 || targetIdx >= list.length) return;
  const [moved] = list.splice(idx, 1);
  list.splice(targetIdx, 0, moved);
  _aiConfigCache = await apiJson("/api/ai/providers/reorder", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ordered_ids: list.map((x) => x.id) }),
  });
  renderAiChainList(_aiConfigCache.providers);
  refreshEngines(true);
}

async function addAiKeyFromForm() {
  const preset = $("aiPresetSelect").value;
  const presetMeta = (_aiConfigCache?.presets || []).find((x) => x.preset === preset);
  const name = $("aiNewName").value.trim() || preset;
  const apiKey = $("aiNewKey").value.trim();
  const model = $("aiNewModel").value.trim();
  const baseUrl = $("aiNewUrl").value.trim();
  if (!apiKey) {
    toast("Collez d'abord votre clé API.", "err");
    return;
  }
  try {
    _aiConfigCache = await apiJson("/api/ai/providers", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        preset,
        name,
        api_key: apiKey,
        model,
        base_url: baseUrl,
        enabled: true,
        is_free_tier: !!presetMeta?.is_free_tier,
      }),
    });
    $("aiNewKey").value = "";
    renderAiChainList(_aiConfigCache.providers);
    await refreshEngines(true);
    toast(`Clé « ${name} » ajoutée à la chaîne de bascule auto !`, "ok");
  } catch (err) {
    toast("Erreur ajout clé : " + err.message, "err");
  }
}

// ---- Native 3-Tier Quality Selector (Rapide / Équilibré / Qualité max) ----
let _nativeTiersCache = null;

async function loadNativeTiers() {
  try {
    _nativeTiersCache = await apiJson("/api/native/tiers");
    renderTierCards();
  } catch {}
}

function renderTierCards() {
  const activeTier = state.settings.quality_tier || "fast";
  document.querySelectorAll(".tier-card").forEach((c) => {
    c.classList.toggle("active", c.dataset.tier === activeTier);
  });

  const info = _nativeTiersCache;
  if (!info) return;

  for (const [key, badgeId] of [
    ["fast", "tierBadgeFast"],
    ["balanced", "tierBadgeBalanced"],
    ["quality", "tierBadgeQuality"],
  ]) {
    const el = $(badgeId);
    const t = info[key];
    if (!el || !t) continue;
    el.textContent = t.installed ? "Prêt" : "À installer";
    el.className = "tier-badge" + (t.installed ? " ready" : "");
  }

  const row = $("tierActionRow");
  const msg = $("tierActionMsg");
  const btnInst = $("btnInstallTier");
  const btnDel = $("btnDeleteTier");
  if (activeTier === "fast") {
    row.hidden = true;
    return;
  }
  const cur = info[activeTier];
  if (!cur) return;
  row.hidden = false;
  if (cur.installed) {
    msg.textContent = `${cur.engine} installé (${cur.size_mb} Mo) — prêt hors-ligne !`;
    msg.className = "probe-msg ok grow";
    btnInst.hidden = true;
    btnDel.hidden = false;
  } else {
    msg.textContent = `${cur.engine} non installé (${cur.approx_size}).`;
    msg.className = "probe-msg grow";
    btnInst.hidden = false;
    btnInst.textContent = `Installer (${cur.approx_size})`;
    btnDel.hidden = true;
  }
}

async function installSelectedTier() {
  const tier = state.settings.quality_tier || "balanced";
  if (tier === "fast") return;
  const wrap = $("tierInstallProgress");
  const bar = $("tierProgressBar");
  const txt = $("tierProgressText");
  wrap.hidden = false;
  bar.style.width = "0%";
  txt.textContent = "Démarrage du téléchargement…";
  txt.className = "probe-msg";
  $("btnInstallTier").disabled = true;

  try {
    const resp = await fetch(`/api/native/tiers/install/${tier}`, { method: "POST" });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split("\n\n");
      buffer = parts.pop() || "";

      for (const chunk of parts) {
        const line = chunk.trim();
        if (!line.startsWith("data:")) continue;
        const ev = JSON.parse(line.slice(5).trim());
        if (ev.type === "progress") {
          if (ev.total > 0) {
            const pct = Math.min(99, Math.round((ev.done / ev.total) * 100));
            bar.style.width = `${pct}%`;
            txt.textContent = `${ev.message} ${pct}% (${(ev.done / 1048576).toFixed(1)} / ${(ev.total / 1048576).toFixed(1)} Mo)`;
          } else {
            txt.textContent = ev.message;
          }
        } else if (ev.type === "error") {
          txt.textContent = "Erreur : " + ev.message;
          txt.className = "probe-msg err";
          toast("Échec installation : " + ev.message, "err");
        } else if (ev.type === "done") {
          bar.style.width = "100%";
          txt.textContent = `Installé avec succès (${ev.info.size_mb} Mo) — prêt hors-ligne !`;
          txt.className = "probe-msg ok";
          toast("Moteur installé et prêt !", "ok");
          await loadNativeTiers();
          await refreshEngines(true);
        }
      }
    }
  } catch (err) {
    txt.textContent = "Erreur : " + err.message;
    txt.className = "probe-msg err";
  } finally {
    $("btnInstallTier").disabled = false;
  }
}

async function deleteSelectedTier() {
  const tier = state.settings.quality_tier;
  if (tier !== "balanced" && tier !== "quality") return;
  if (!confirm(`Supprimer le modèle « ${tier === "balanced" ? "Équilibré (NLLB-200)" : "Qualité max (OPUS-MT Big EN→FR)"} » ?`)) return;
  try {
    await apiJson(`/api/native/tiers/${tier}`, { method: "DELETE" });
    toast("Modèle supprimé.", "ok");
    $("tierInstallProgress").hidden = true;
    await loadNativeTiers();
    await refreshEngines(true);
  } catch (err) {
    toast("Erreur : " + err.message, "err");
  }
}

// ---- Native Language Packs Manager ----
let _nativeCatalogCache = null;

async function loadNativePacks(refresh = false) {
  const listEl = $("nativePacksList");
  listEl.innerHTML = `<div class="probe-msg" style="padding:8px">Chargement du catalogue…</div>`;
  try {
    const data = await apiJson(`/api/native/models${refresh ? "?refresh=true" : ""}`);
    _nativeCatalogCache = data;
    renderNativePacks();
  } catch (err) {
    listEl.innerHTML = `<div class="probe-msg err" style="padding:8px">Erreur : ${escapeHtml(err.message)}</div>`;
  }
}

function renderNativePacks() {
  const listEl = $("nativePacksList");
  const data = _nativeCatalogCache;
  if (!data) return;

  const q = ($("packSearch").value || "").trim().toLowerCase();
  const installedMap = new Map((data.installed || []).map((m) => [m.id, m]));
  let rows = (data.catalog || []).slice();

  // Installed first
  rows.sort((a, b) => (b.installed ? 1 : 0) - (a.installed ? 1 : 0));
  if (q) {
    rows = rows.filter(
      (r) =>
        (r.label || "").toLowerCase().includes(q) ||
        (r.from_name || "").toLowerCase().includes(q) ||
        (r.from_code || "").toLowerCase().includes(q)
    );
  }

  if (!rows.length) {
    listEl.innerHTML = data.catalog_error
      ? `<div class="probe-msg" style="padding:8px">Catalogue en ligne indisponible (${(data.installed || []).length} pack(s) déjà installés).</div>`
      : `<div class="probe-msg" style="padding:8px">Aucune langue trouvée.</div>`;
    return;
  }

  listEl.innerHTML = "";
  for (const item of rows) {
    const inst = installedMap.get(item.id);
    const row = document.createElement("div");
    row.className = "pack-row";
    const meta = inst
      ? `Installé · ${inst.size_mb} Mo`
      : item.direct
      ? "Modèle direct (hors-ligne)"
      : "Via Anglais (hors-ligne)";
    row.innerHTML = `
      <div style="min-width:0">
        <div><strong>${escapeHtml(item.label)}</strong> ${inst ? '<span class="pack-badge">Prêt</span>' : ""}</div>
        <div class="pack-meta">${escapeHtml(meta)}</div>
      </div>
      <div style="flex-shrink:0">
        ${
          inst
            ? `<button class="btn btn-ghost btn-xs" data-del="${escapeAttr(item.from_code)}:${escapeAttr(item.to_code)}">Supprimer</button>`
            : `<button class="btn btn-secondary btn-xs" data-inst="${escapeAttr(item.from_code)}:${escapeAttr(item.to_code)}">Installer</button>`
        }
      </div>
    `;
    const btnInst = row.querySelector("[data-inst]");
    if (btnInst) {
      btnInst.addEventListener("click", () => {
        const [fc, tc] = btnInst.dataset.inst.split(":");
        installNativePack(fc, tc);
      });
    }
    const btnDel = row.querySelector("[data-del]");
    if (btnDel) {
      btnDel.addEventListener("click", async () => {
        const [fc, tc] = btnDel.dataset.del.split(":");
        if (!confirm(`Supprimer le pack ${fc.toUpperCase()} → ${tc.toUpperCase()} ?`)) return;
        await apiJson(`/api/native/models/${fc}/${tc}`, { method: "DELETE" });
        toast("Pack supprimé.", "ok");
        await loadNativePacks(false);
        await refreshEngines(true);
      });
    }
    listEl.appendChild(row);
  }
}

async function installNativePack(fromCode, toCode) {
  const box = $("packInstallStatus");
  const bar = $("packProgressBar");
  const txt = $("packProgressText");
  box.hidden = false;
  bar.style.width = "0%";
  txt.textContent = `Préparation de ${fromCode.toUpperCase()} → ${toCode.toUpperCase()}…`;
  txt.className = "probe-msg";

  try {
    const resp = await fetch(`/api/native/models/install/${fromCode}/${toCode}`, { method: "POST" });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split("\n\n");
      buffer = parts.pop() || "";

      for (const chunk of parts) {
        const line = chunk.trim();
        if (!line.startsWith("data:")) continue;
        const ev = JSON.parse(line.slice(5).trim());
        if (ev.type === "status") {
          txt.textContent = ev.message;
        } else if (ev.type === "progress") {
          if (ev.phase === "extract") {
            bar.style.width = "100%";
            txt.textContent = "Extraction du modèle local…";
          } else if (ev.total > 0) {
            const pct = Math.min(99, Math.round((ev.done / ev.total) * 100));
            bar.style.width = `${pct}%`;
            txt.textContent = `Téléchargement… ${pct}% (${(ev.done / 1048576).toFixed(1)} / ${(ev.total / 1048576).toFixed(1)} Mo)`;
          }
        } else if (ev.type === "error") {
          txt.textContent = ev.message;
          txt.className = "probe-msg err";
          toast("Échec installation : " + ev.message, "err");
        } else if (ev.type === "done") {
          bar.style.width = "100%";
          txt.textContent = `Pack installé (${ev.model.size_mb} Mo) — prêt hors-ligne !`;
          txt.className = "probe-msg ok";
          toast("Pack de langue installé !", "ok");
          await loadNativePacks(false);
          await refreshEngines(true);
        }
      }
    }
  } catch (err) {
    txt.textContent = "Erreur : " + err.message;
    txt.className = "probe-msg err";
  }
}

// ---- Boot ----
wireEvents();
loadRecentProjects();
refreshEngines(true);

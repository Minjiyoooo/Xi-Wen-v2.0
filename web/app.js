'use strict';

/* =========================================================================
 * 析文 · 前端应用
 * ========================================================================= */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const LS = {
  library: 'xiwen.library',
  selection: (id) => `xiwen.selection.${id}`,
  chat: (id) => `xiwen.chat.${id}`,
};

const state = {
  health: null,
  libraries: [],
  libraryId: null,
  documents: [],
  selected: new Set(),
  filter: '',
  openDocId: null,
  openDoc: null,
  analysis: null,
  analysisStatus: 'none',
  analysisError: null,
  embeddingMatch: true,
  sourceExcerpt: null,
  insightTab: 'doc',
  libraryOverview: null,
  libraryOverviewStatus: 'none',
  libraryOverviewError: null,
  libraryOverviewStale: false,
  messages: [],
  streaming: false,
  abort: null,
  chatToken: 0,
  currentStreamIndex: null,
  uploadBusy: false,
  pollTimer: null,
  polling: false,
  lastStreamRender: 0,
  streamTimer: null,
  streamIndex: null,
};

/* ------------------------------------------------------------------ 基础工具 */
function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[ch]));
}

const icon = (name, cls = '') => `<svg class="${cls}" aria-hidden="true"><use href="#i-${name}"/></svg>`;

function lsGet(key, fallback) {
  try {
    const raw = localStorage.getItem(key);
    return raw == null ? fallback : JSON.parse(raw);
  } catch { return fallback; }
}
function lsSet(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* ignore */ }
}
function lsRemove(key) {
  try { localStorage.removeItem(key); } catch { /* ignore */ }
}

function formatSize(bytes) {
  const n = Number(bytes) || 0;
  if (n < 1024) return `${Math.round(n)} B`;
  const units = ['KB', 'MB', 'GB'];
  let value = n / 1024;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) { value /= 1024; index += 1; }
  return `${value.toFixed(value >= 10 ? 0 : 1)} ${units[index]}`;
}

function formatNumber(n) {
  const value = Number(n) || 0;
  return value.toLocaleString('zh-CN');
}

function formatDate(iso) {
  if (!iso) return '—';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '—';
  const now = new Date();
  const opts = { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false };
  if (date.getFullYear() !== now.getFullYear()) opts.year = 'numeric';
  return date.toLocaleString('zh-CN', opts);
}

function formatTime(ts) {
  if (!ts) return '';
  const date = new Date(ts);
  if (Number.isNaN(date.getTime())) return '';
  return date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false });
}

function formatDuration(seconds) {
  const value = Number(seconds) || 0;
  return value < 10 ? `${value.toFixed(1)}s` : `${Math.round(value)}s`;
}

function extLabel(ext) {
  const value = String(ext || '').replace('.', '').toUpperCase();
  return value === 'MARKDOWN' ? 'MD' : value || 'FILE';
}

function readyDocs() {
  return state.documents.filter((doc) => doc.status === 'ready');
}

function visibleDocs() {
  const keyword = state.filter.trim().toLowerCase();
  if (!keyword) return state.documents;
  return state.documents.filter((doc) => {
    const haystack = `${doc.title || ''} ${doc.name || ''} ${extLabel(doc.ext)}`.toLowerCase();
    return haystack.includes(keyword);
  });
}

/* ------------------------------------------------------------------ API */
function apiErrorMessage(payload, fallback) {
  if (!payload) return fallback;
  const detail = payload.detail;
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) {
    const parts = detail.map((item) => item?.msg || '').filter(Boolean);
    if (parts.length) return parts.join('；');
  }
  return fallback;
}

async function api(path, { method = 'GET', body = null, headers = {} } = {}) {
  const options = { method, headers: { ...headers } };
  if (body !== null && body !== undefined) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  const response = await fetch(`/api${path}`, options);
  const text = await response.text();
  let data = null;
  if (text) {
    try { data = JSON.parse(text); } catch { data = text; }
  }
  if (!response.ok) {
    throw new Error(apiErrorMessage(data, `请求失败（HTTP ${response.status}）`));
  }
  return data;
}

/* ------------------------------------------------------------------ Toast / Modal */
function toast(message, type = 'info', duration = 4200) {
  const stack = $('#toastStack');
  if (!stack || !message) return;
  const el = document.createElement('div');
  el.className = `toast ${type}`;
  const iconName = type === 'error' ? 'alert' : type === 'success' ? 'check' : 'spark';
  el.innerHTML = `${icon(iconName)}<span>${esc(message)}</span>`;
  stack.appendChild(el);
  const timer = setTimeout(() => {
    el.classList.add('leaving');
    setTimeout(() => el.remove(), 260);
  }, duration);
  el.addEventListener('click', () => {
    clearTimeout(timer);
    el.classList.add('leaving');
    setTimeout(() => el.remove(), 260);
  });
}

let modalActions = [];

function openModal({ title, body = '', actions = [], onMount = null }) {
  const root = $('#modalRoot');
  $('#modalTitle').textContent = title || '';
  $('#modalBody').innerHTML = body || '';
  modalActions = actions;
  const foot = $('#modalFoot');
  foot.innerHTML = actions.map((action, index) => (
    `<button type="button" class="${action.kind || 'secondary-btn'}" data-modal-action="${index}">${esc(action.label)}</button>`
  )).join('');
  foot.onclick = async (event) => {
    const button = event.target.closest('[data-modal-action]');
    if (!button) return;
    const action = modalActions[Number(button.dataset.modalAction)];
    if (!action) return;
    if (!action.onClick) { closeModal(); return; }
    const original = button.innerHTML;
    button.disabled = true;
    button.innerHTML = '处理中…';
    try {
      const result = await action.onClick();
      if (result !== false) closeModal();
    } catch (error) {
      toast(error.message || '操作失败', 'error');
    } finally {
      button.disabled = false;
      button.innerHTML = original;
    }
  };
  root.hidden = false;
  if (onMount) onMount(root);
  const input = root.querySelector('input, textarea, [data-autofocus]');
  const primary = foot.querySelector('.primary-btn');
  requestAnimationFrame(() => {
    if (input) input.focus();
    else if (primary) primary.focus();
    else $('#modalClose').focus();
  });
  const field = root.querySelector('input');
  if (field) {
    field.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') {
        event.preventDefault();
        const button = foot.querySelector('.primary-btn');
        if (button) button.click();
      }
    });
  }
}

function closeModal() {
  $('#modalRoot').hidden = true;
  $('#modalBody').innerHTML = '';
  $('#modalFoot').innerHTML = '';
  modalActions = [];
}

/* ------------------------------------------------------------------ 健康状态 */
async function loadHealth() {
  try {
    state.health = await api('/health');
  } catch (error) {
    state.health = null;
    renderHealth();
    toast(`无法连接析文服务：${error.message}`, 'error', 6000);
    return;
  }
  renderHealth();
  if (!state.health.llm?.configured) {
    setTimeout(() => toast('尚未配置 DEEPSEEK_API_KEY，问答与分析功能不可用。', 'error', 7000), 600);
  }
}

function renderHealth() {
  const health = state.health;
  const dot = $('#llmDot');
  const llmStatus = $('#llmStatus');
  const embedStatus = $('#embedStatus');
  const reindexBtn = $('#btnReindex');
  if (!health) {
    dot.className = 'dot bad';
    llmStatus.textContent = '服务连接失败';
    embedStatus.textContent = '检索：—';
    reindexBtn.hidden = true;
    return;
  }
  const configured = Boolean(health.llm?.configured);
  dot.className = `dot ${configured ? '' : 'bad'}`;
  llmStatus.textContent = configured ? `DeepSeek · ${health.model}` : '未配置 API Key';
  llmStatus.title = configured ? health.llm.base_url : '请在 .env 中填写 DEEPSEEK_API_KEY';

  const embedding = health.embedding || {};
  const incompatible = Number(embedding.incompatible_documents) || 0;
  const mode = embedding.kind === 'api' ? 'BGE-M3 语义向量' : '离线向量 + BM25';
  embedStatus.textContent = `检索：${mode}${incompatible ? ` · ${incompatible} 篇待重建` : ''}`;
  embedStatus.title = embedding.notice || embedding.model || '';
  reindexBtn.hidden = incompatible === 0;
  if (incompatible) {
    reindexBtn.innerHTML = `${icon('refresh')} 重建语义索引（${incompatible} 篇）`;
  }

  const limits = health.limits || {};
  const exts = (limits.supported_extensions || ['.pdf', '.docx', '.doc', '.txt', '.md'])
    .filter((ext) => ext !== '.markdown')
    .map((ext) => ext.replace('.', '').toUpperCase())
    .join(' · ');
  $('#uploadHint').textContent = `${exts} · ≤${limits.upload_max_mb || 50}MB`;
  updateComposer();
}

/* ------------------------------------------------------------------ 文库 */
async function loadLibraries() {
  const data = await api('/libraries');
  state.libraries = data.libraries || [];
  if (!state.libraries.some((lib) => lib.id === state.libraryId)) {
    const stored = lsGet(LS.library, null);
    const next = state.libraries.find((lib) => lib.id === stored) || state.libraries[0];
    state.libraryId = next ? next.id : null;
  }
  if (state.libraryId) lsSet(LS.library, state.libraryId);
  renderLibraries();
}

function renderLibraries() {
  const select = $('#librarySelect');
  if (!state.libraries.length) {
    select.innerHTML = '<option value="">暂无文档库</option>';
    select.disabled = true;
  } else {
    select.disabled = false;
    select.innerHTML = state.libraries.map((lib) => (
      `<option value="${esc(lib.id)}" ${lib.id === state.libraryId ? 'selected' : ''}>${esc(lib.name)}</option>`
    )).join('');
  }
  $('#btnNewChat').disabled = !state.libraryId;
  $('#btnLibraryOverview').disabled = !state.libraryId;
}

function currentLibrary() {
  return state.libraries.find((lib) => lib.id === state.libraryId) || null;
}

async function switchLibrary(id) {
  if (!id) return;
  cancelStreamingForSwitch();
  state.libraryId = id;
  lsSet(LS.library, id);
  state.documents = [];
  state.selected = new Set(lsGet(LS.selection(id), []));
  state.filter = '';
  const filterInput = $('#docFilter');
  if (filterInput) filterInput.value = '';
  state.openDocId = null;
  state.openDoc = null;
  state.analysis = null;
  state.analysisStatus = 'none';
  state.analysisError = null;
  state.sourceExcerpt = null;
  state.insightTab = 'doc';
  state.libraryOverview = null;
  state.libraryOverviewStatus = 'none';
  state.libraryOverviewError = null;
  state.libraryOverviewStale = false;
  restoreChat();
  renderLibraries();
  renderDocList();
  renderDocCount();
  renderScopeChips();
  updateScopeLabel();
  renderMessages();
  renderInsight();
  updateComposer();
  closeSidebar();
  closeInsightPanel();
  await loadDocuments();
  await loadLibraryOverview(true);
}

/* ------------------------------------------------------------------ 文档列表 */
async function loadDocuments(silent = false) {
  if (!state.libraryId) return;
  const libraryId = state.libraryId;
  try {
    const data = await api(`/libraries/${libraryId}/documents`);
    if (libraryId !== state.libraryId) return;
    state.documents = data.documents || [];
    pruneSelection();
    renderDocList();
    renderDocCount();
    renderScopeChips();
    updateScopeLabel();
    updateComposer();
    const open = state.openDocId ? state.documents.find((doc) => doc.id === state.openDocId) : null;
    if (state.openDocId && !open) {
      state.openDocId = null;
      state.openDoc = null;
      state.analysis = null;
      state.analysisStatus = 'none';
      renderInsight();
    } else if (open && (open.status !== state.openDoc?.status || open.analysis_status !== state.analysisStatus)) {
      refreshOpenDoc(true);
    }
    schedulePoll();
  } catch (error) {
    if (!silent) toast(error.message, 'error');
    if (error.message.includes('文档库不存在')) {
      try { await loadLibraries(); await switchLibrary(state.libraryId); } catch { /* ignore */ }
    }
  }
}

function pruneSelection() {
  const allowed = new Set(readyDocs().map((doc) => doc.id));
  let changed = false;
  for (const id of Array.from(state.selected)) {
    if (!allowed.has(id)) { state.selected.delete(id); changed = true; }
  }
  if (changed) persistSelection();
}

function renderDocCount() {
  $('#docCount').textContent = String(state.documents.length);
}

function docMetaText(doc) {
  if (doc.status === 'failed') return '<span class="err">解析失败</span>';
  if (doc.status === 'processing' || doc.status === 'indexing') {
    const stage = doc.stage || (doc.status === 'indexing' ? '重建索引' : '解析中');
    return `<span class="pulse"></span>${esc(stage)} ${Number(doc.progress) || 0}%`;
  }
  const bits = [formatSize(doc.size), `${formatNumber(doc.chars)} 字`, `${doc.chunks || 0} 块`];
  if (doc.analysis_status === 'processing') bits.push('<span class="pulse"></span>分析中');
  return bits.map((bit) => (bit.startsWith('<span') ? bit : esc(bit))).join(' · ');
}

function renderDocList() {
  const list = $('#docList');
  if (!list) return;
  const scrollTop = list.scrollTop;
  const docs = visibleDocs();
  if (!docs.length) {
    const hasAny = state.documents.length > 0;
    list.innerHTML = hasAny
      ? `<div class="empty-docs"><strong>没有匹配的文档</strong>换个关键词试试</div>`
      : `<div class="empty-docs"><strong>还没有文档</strong>上传 PDF、Word 或 Markdown 开始分析</div>`;
    return;
  }
  list.innerHTML = docs.map((doc) => {
    const active = doc.id === state.openDocId ? 'active' : '';
    const failed = doc.status === 'failed' ? 'failed' : '';
    const ready = doc.status === 'ready';
    const checked = state.selected.has(doc.id) ? 'checked' : '';
    const disabled = ready ? '' : 'disabled';
    const progress = Number(doc.progress) || 0;
    const processing = doc.status === 'processing' || doc.status === 'indexing';
    return `
      <div class="doc-item ${active} ${failed}" data-id="${esc(doc.id)}" role="button" tabindex="0" title="${esc(doc.name || doc.title)}">
        <input class="doc-check" type="checkbox" ${checked} ${disabled} data-check="${esc(doc.id)}" aria-label="选择文档">
        <div class="doc-type" data-ext="${esc((doc.ext || '').replace('.', '').toLowerCase())}">${esc(extLabel(doc.ext))}</div>
        <div class="doc-main">
          <div class="doc-name">${esc(doc.title || doc.name || '未命名文档')}</div>
          <div class="doc-meta">${docMetaText(doc)}</div>
        </div>
        <button class="doc-del" data-delete="${esc(doc.id)}" title="删除文档" aria-label="删除文档">${icon('trash')}</button>
        ${processing ? `<div class="doc-progress"><span style="width:${Math.max(2, Math.min(100, progress))}%"></span></div>` : ''}
      </div>`;
  }).join('');
  list.scrollTop = scrollTop;
}

function mergeDocUpdate(doc) {
  const index = state.documents.findIndex((item) => item.id === doc.id);
  if (index >= 0) state.documents[index] = { ...state.documents[index], ...doc };
}

/* ------------------------------------------------------------------ 选择范围 */
function persistSelection() {
  if (!state.libraryId) return;
  const ids = Array.from(state.selected);
  if (ids.length) lsSet(LS.selection(state.libraryId), ids);
  else lsRemove(LS.selection(state.libraryId));
}

function toggleSelected(docId, checked) {
  if (checked) state.selected.add(docId);
  else state.selected.delete(docId);
  persistSelection();
  renderScopeChips();
  updateScopeLabel();
  updateComposer();
  if (!state.messages.length) renderMessages();
}

function selectedDocs() {
  return readyDocs().filter((doc) => state.selected.has(doc.id));
}

function scopeIds() {
  return state.selected.size ? Array.from(state.selected) : null;
}

function renderScopeChips() {
  const wrap = $('#scopeChips');
  if (!wrap) return;
  const ready = readyDocs();
  const chosen = selectedDocs();
  if (!chosen.length) {
    wrap.innerHTML = `<span class="scope-all">范围：${ready.length ? `当前文档库全部 ${ready.length} 篇文档` : '暂无已就绪文档'}</span>`;
    return;
  }
  const chips = chosen.slice(0, 4).map((doc) => `
    <span class="scope-chip">
      <span title="${esc(doc.title || doc.name)}">${esc(doc.title || doc.name)}</span>
      <button type="button" data-remove-doc="${esc(doc.id)}" title="移出范围">${icon('close')}</button>
    </span>`).join('');
  const extra = chosen.length > 4 ? `<span class="scope-all">+${chosen.length - 4} 篇</span>` : '';
  wrap.innerHTML = chips + extra;
}

function updateScopeLabel() {
  const ready = readyDocs();
  const chosen = selectedDocs();
  const label = chosen.length
    ? `已选 ${chosen.length} 篇文档`
    : `全部文档 · ${ready.length} 篇`;
  $('#scopeValue').textContent = label;
  const placeholder = $('#input');
  if (placeholder) {
    placeholder.placeholder = chosen.length
      ? `就选中的 ${chosen.length} 篇文档提问…`
      : '向析文提问，例如：总结这批文档的核心结论…';
  }
}

/* ------------------------------------------------------------------ 上传 */
function uploadZoneBusy(busy) {
  state.uploadBusy = busy;
  $('#uploadZone').classList.toggle('uploading', busy);
  $('#uploadProgress').hidden = !busy;
  if (!busy) {
    $('#uploadBar').style.width = '0%';
    $('#uploadLabel').textContent = '上传中 0%';
  }
}

async function uploadFiles(fileList) {
  const files = Array.from(fileList || []);
  if (!files.length || state.uploadBusy) return;
  if (!state.libraryId) { toast('请先创建或选择一个文档库', 'error'); return; }

  const limits = state.health?.limits || {};
  const allowed = new Set((limits.supported_extensions || ['.doc', '.docx', '.pdf', '.txt', '.md']).map((ext) => ext.toLowerCase()));
  const maxBytes = (limits.upload_max_mb || 50) * 1024 * 1024;
  const maxFiles = 10;
  const valid = [];
  for (const file of files) {
    const ext = `.${file.name.split('.').pop().toLowerCase()}`;
    if (!allowed.has(ext)) { toast(`「${file.name}」格式不支持`, 'error'); continue; }
    if (file.size > maxBytes) { toast(`「${file.name}」超过 ${limits.upload_max_mb || 50}MB 限制`, 'error'); continue; }
    valid.push(file);
  }
  if (!valid.length) return;
  if (valid.length > maxFiles) {
    toast(`单次最多上传 ${maxFiles} 个文件，已截取前 ${maxFiles} 个`, 'info');
    valid.length = maxFiles;
  }

  const libraryId = state.libraryId;
  const form = new FormData();
  valid.forEach((file) => form.append('files', file, file.name));
  uploadZoneBusy(true);
  $('#uploadLabel').textContent = `上传中 0%`;

  const xhr = new XMLHttpRequest();
  xhr.open('POST', `/api/libraries/${libraryId}/documents`);
  xhr.upload.onprogress = (event) => {
    if (!event.lengthComputable) return;
    const pct = Math.round((event.loaded / event.total) * 100);
    $('#uploadBar').style.width = `${pct}%`;
    $('#uploadLabel').textContent = `上传中 ${pct}%`;
  };
  xhr.onerror = () => {
    uploadZoneBusy(false);
    toast('上传失败，请检查网络后重试', 'error');
  };
  xhr.onload = async () => {
    let payload = null;
    try { payload = JSON.parse(xhr.responseText || '{}'); } catch { /* ignore */ }
    if (xhr.status < 200 || xhr.status >= 300) {
      uploadZoneBusy(false);
      toast(apiErrorMessage(payload, `上传失败（HTTP ${xhr.status}）`), 'error', 6000);
      return;
    }
    $('#uploadBar').style.width = '100%';
    $('#uploadLabel').textContent = '已上传，正在后台解析…';
    const added = payload?.documents?.length || 0;
    const errors = payload?.errors || [];
    if (added) toast(`已接收 ${added} 个文件，正在解析与建立索引`, 'success');
    if (errors.length) {
      const text = errors.slice(0, 2).map((item) => `${item.filename}：${item.error}`).join('；');
      toast(errors.length > 2 ? `${text}；另有 ${errors.length - 2} 个文件失败` : text, 'error', 8000);
    }
    setTimeout(() => uploadZoneBusy(false), 900);
    if (libraryId === state.libraryId) {
      await loadDocuments(true);
      await loadLibraryOverview(true);
      schedulePoll();
    }
  };
  xhr.send(form);
}

/* ------------------------------------------------------------------ 文档洞察 */
async function openDocument(docId, options = {}) {
  if (!docId) return;
  state.openDocId = docId;
  state.insightTab = 'doc';
  if (!options.silent) {
    state.sourceExcerpt = options.excerpt || null;
    state.openDoc = null;
    state.analysis = null;
    state.analysisStatus = 'none';
    state.analysisError = null;
  }
  renderDocList();
  updateInsightTabs();
  openInsightPanel();
  if (!options.silent) renderInsight();
  try {
    const data = await api(`/documents/${docId}`);
    if (state.openDocId !== docId) return;
    state.openDoc = data.document;
    state.analysis = data.analysis;
    state.analysisStatus = data.analysis_status || (data.analysis ? 'ready' : 'none');
    state.analysisError = data.analysis_error;
    state.embeddingMatch = data.embedding_match !== false;
    if (options.excerpt) state.sourceExcerpt = options.excerpt;
    mergeDocUpdate({ ...data.document, analysis_status: state.analysisStatus });
    renderDocList();
    renderInsight();
    schedulePoll();
  } catch (error) {
    if (state.openDocId === docId) {
      toast(error.message, 'error');
      state.openDocId = null;
      state.openDoc = null;
      state.analysis = null;
      state.analysisStatus = 'none';
      state.sourceExcerpt = null;
      renderDocList();
      renderInsight();
    }
  }
}

async function refreshOpenDoc(silent = true) {
  if (!state.openDocId) return;
  const docId = state.openDocId;
  try {
    const data = await api(`/documents/${docId}`);
    if (state.openDocId !== docId) return;
    state.openDoc = data.document;
    state.analysis = data.analysis;
    state.analysisStatus = data.analysis_status || (data.analysis ? 'ready' : 'none');
    state.analysisError = data.analysis_error;
    state.embeddingMatch = data.embedding_match !== false;
    mergeDocUpdate({ ...data.document, analysis_status: state.analysisStatus });
    renderDocList();
    if (state.insightTab === 'doc' || !silent) renderInsight();
    schedulePoll();
  } catch (error) {
    if (!silent) toast(error.message, 'error');
  }
}

function renderInsight() {
  updateInsightTabs();
  if (state.insightTab === 'library') {
    renderLibraryPanel();
    return;
  }
  renderDocPanel();
}

function updateInsightTabs() {
  $$('.insight-tab').forEach((tab) => {
    tab.classList.toggle('active', tab.dataset.tab === state.insightTab);
  });
}

function renderDocPanel() {
  const body = $('#insightBody');
  if (!state.libraryId) {
    body.innerHTML = emptyInsight('还没有文档库', '先创建一个文档库，再上传文档开始分析。');
    return;
  }
  if (!state.openDocId) {
    const ready = readyDocs();
    if (!ready.length) {
      const hasDocs = state.documents.length > 0;
      body.innerHTML = `
        <div class="insight-empty">
          <div class="seal">${icon(hasDocs ? 'alert' : 'upload')}</div>
          <h3>${hasDocs ? '文档还在准备中' : '先上传一份文档'}</h3>
          <p>${hasDocs ? '文档正在解析与建立索引，完成后即可生成摘要并参与问答。' : '析文会自动解析文档、分块索引，并生成摘要与关键词。'}</p>
          <button class="primary-btn" data-action="upload">${icon('upload')} 上传文档</button>
        </div>`;
      return;
    }
    body.innerHTML = `
      <div class="insight-empty">
        <div class="seal">${icon('book')}</div>
        <h3>从左侧选择一篇文档</h3>
        <p>查看摘要、关键词与文档信息；也可以直接生成整个文库的概览。</p>
        <button class="secondary-btn" data-action="open-library">${icon('book')} 查看文库概览</button>
      </div>`;
    return;
  }
  if (!state.openDoc) {
    body.innerHTML = `<div class="analysis-state"><div class="spinner-lg"></div><span>正在读取文档信息…</span></div>`;
    return;
  }

  const doc = state.openDoc;
  const analysis = state.analysis;
  const status = state.analysisStatus;
  const type = extLabel(doc.ext);
  const category = analysis?.category ? `<span class="category-badge">${esc(analysis.category)}</span>` : '';
  const metaBits = [
    formatSize(doc.size),
    `${formatNumber(doc.chars)} 字`,
    doc.pages ? `${doc.pages} 页` : null,
    `${doc.chunks || 0} 个分块`,
    formatDate(doc.created_at),
  ].filter(Boolean).map((bit) => esc(bit)).join('<i></i>');

  const hasAnalysis = Boolean(analysis);
  const processingAnalysis = status === 'processing';
  const analyzingDoc = doc.status === 'processing' || doc.status === 'indexing';
  const analyzeLabel = processingAnalysis ? '正在分析…' : (hasAnalysis ? '重新分析' : '生成摘要');

  let actionRow = '';
  if (doc.status === 'ready') {
    actionRow += `<button class="primary-btn" data-action="analyze" data-force="${hasAnalysis ? 'true' : 'false'}" ${processingAnalysis ? 'disabled' : ''}>${icon('spark')} ${analyzeLabel}</button>`;
    actionRow += `<button class="secondary-btn" data-action="focus-doc">${icon('eye')} 就这篇提问</button>`;
  }
  actionRow += `<button class="secondary-btn" data-action="download">${icon('download')} 下载</button>`;
  actionRow += `<button class="danger-btn" data-action="delete-doc">${icon('trash')} 删除</button>`;

  let content = '';
  if (doc.warnings?.length) {
    content += `<div class="warning-card">${icon('alert')}<div>${doc.warnings.map((item) => esc(item)).join('<br>')}</div></div>`;
  }
  if (doc.status === 'ready' && state.embeddingMatch === false) {
    content += `<div class="warning-card">${icon('refresh')}<div>该文档的向量由旧嵌入模型生成，语义检索暂不可用；可在左下角重建索引。</div></div>`;
  }
  if (doc.status === 'failed') {
    content += `<div class="error-card">${icon('alert')}<div><strong>文档解析失败</strong><br>${esc(doc.error || '未知错误')}</div></div>`;
    content += `<div class="insight-empty" style="padding:22px 10px"><p>请删除该文档后重新上传，或先将文件另存为其他格式。</p></div>`;
  } else if (analyzingDoc) {
    content += `
      <div class="section-card">
        <div class="analysis-state">
          <div class="spinner-lg"></div>
          <span>${esc(doc.stage || '正在处理')} · ${Number(doc.progress) || 0}%</span>
          <span style="font-size:10px;color:var(--muted)">文档解析与索引在后台进行，完成后可生成摘要</span>
        </div>
      </div>`;
  } else {
    if (processingAnalysis) {
      content += `<div class="warning-card">${icon('spark')}<div>正在生成摘要与关键词…${hasAnalysis ? '以下为上一次的分析结果。' : ''}</div></div>`;
    }
    if (status === 'failed' && state.analysisError) {
      content += `<div class="error-card">${icon('alert')}<div><strong>分析失败</strong><br>${esc(state.analysisError)}</div></div>`;
    }
    if (hasAnalysis) {
      content += renderAnalysis(analysis, doc);
    } else if (processingAnalysis) {
      content += `
        <div class="section-card">
          <div class="skeleton w60"></div><div class="skeleton"></div><div class="skeleton"></div>
          <div class="skeleton w80"></div><div class="skeleton w40"></div>
        </div>
        <div class="analysis-state" style="padding-top:2px"><span>析文正在阅读全文并提炼关键信息…</span></div>`;
    } else {
      content += `
        <div class="section-card">
          <div class="analysis-state">
            ${icon('spark')}
            <span>尚未生成摘要与关键词</span>
            <span style="font-size:10px;color:var(--muted)">析文会阅读全文，提取摘要、关键词、关键要点与实体信息。</span>
            <button class="primary-btn" data-action="analyze" data-force="false" style="margin-top:4px">${icon('spark')} 生成文档摘要</button>
          </div>
        </div>`;
    }
  }

  const excerpt = state.sourceExcerpt;
  const excerptHtml = excerpt ? `
    <div class="excerpt-card">
      <div class="excerpt-label">${icon('quote')} ${esc(excerpt.label || '引用片段')}${excerpt.sourceId ? ` · ${esc(excerpt.sourceId)}` : ''}</div>
      <div class="excerpt-text">${esc(cleanExcerptText(excerpt.text || ''))}</div>
    </div>` : '';

  body.innerHTML = `
    <div class="detail-head">
      <span class="detail-type">${esc(type)}</span> ${category}
      <h2 class="detail-title">${esc(doc.title || doc.name || '未命名文档')}</h2>
      <div class="detail-meta">${metaBits}</div>
    </div>
    <div class="action-row">${actionRow}</div>
    ${excerptHtml}
    ${content}
    <div class="section-card" style="margin-top:14px">
      <div class="section-label">${icon('file')} 文档信息</div>
      <dl class="stats-grid">
        <div class="stat-cell"><dt>文件大小</dt><dd>${esc(formatSize(doc.size))}</dd></div>
        <div class="stat-cell"><dt>正文 / 分块</dt><dd>${formatNumber(doc.chars)} 字 · ${doc.chunks || 0}</dd></div>
        <div class="stat-cell"><dt>页数</dt><dd>${doc.pages || '—'}</dd></div>
        <div class="stat-cell"><dt>上传时间</dt><dd style="font-size:10.5px">${esc(formatDate(doc.created_at))}</dd></div>
      </dl>
    </div>`;
}

function renderAnalysis(analysis, doc) {
  const keywords = (analysis.keywords || []).filter((item) => item?.term);
  const points = analysis.key_points || [];
  const entities = analysis.entities || {};
  const entityGroups = [
    ['people', '人物'],
    ['organizations', '组织/机构'],
    ['locations', '地点'],
    ['dates', '时间'],
  ].filter(([key]) => (entities[key] || []).length);
  const stats = analysis.stats || {};
  const methodMap = { 'single-pass': '单次分析', 'map-reduce': '分段综合分析', 'map-reduce-fallback': '分段分析（兜底）' };

  let html = `
    <div class="section-card">
      <div class="section-label">${icon('quote')} 核心概要</div>
      ${analysis.one_liner ? `<p class="one-liner">${esc(analysis.one_liner)}</p>` : ''}
      ${analysis.summary ? `<div class="summary-text" style="margin-top:${analysis.one_liner ? '12px' : '0'}">${esc(analysis.summary)}</div>` : ''}
    </div>`;

  if (keywords.length) {
    html += `
      <div class="section-card">
        <div class="section-label">${icon('spark')} 关键词</div>
        <div class="keyword-cloud">
          ${keywords.map((item, index) => `<span class="keyword" data-strong="${index < 2}" title="权重 ${esc(item.weight)}">${esc(item.term)}</span>`).join('')}
        </div>
      </div>`;
  }

  if (points.length) {
    html += `
      <div class="section-card">
        <div class="section-label">${icon('check')} 关键要点</div>
        <ol class="point-list">
          ${points.map((point, index) => `
            <li><span class="point-index">${String(index + 1).padStart(2, '0')}</span><span>${esc(point)}</span></li>`).join('')}
        </ol>
      </div>`;
  }

  if (entityGroups.length) {
    html += `
      <div class="section-card">
        <div class="section-label">${icon('eye')} 主要实体</div>
        ${entityGroups.map(([key, label]) => `
          <div class="entity-row"><span class="entity-label">${label}</span><span class="entity-values">${entities[key].map((v) => esc(v)).join('、')}</span></div>`).join('')}
      </div>`;
  }

  html += `
    <div class="section-card">
      <div class="section-label">${icon('file')} 分析信息</div>
      <dl class="stats-grid">
        <div class="stat-cell"><dt>文档类别</dt><dd style="font-size:11px">${esc(analysis.category || doc?.category || '—')}</dd></div>
        <div class="stat-cell"><dt>分析方式</dt><dd style="font-size:11px">${esc(methodMap[analysis.method] || analysis.method || '—')}</dd></div>
        <div class="stat-cell"><dt>阅读时长</dt><dd>约 ${stats.reading_time_minutes || Math.max(1, Math.round((stats.chars || doc?.chars || 0) / 500))} 分钟</dd></div>
        <div class="stat-cell"><dt>生成时间</dt><dd style="font-size:10.5px">${esc(formatDate(analysis.generated_at))}</dd></div>
      </dl>
    </div>`;
  return html;
}

function emptyInsight(title, text) {
  return `
    <div class="insight-empty">
      <div class="seal">${icon('book')}</div>
      <h3>${esc(title)}</h3>
      <p>${esc(text)}</p>
    </div>`;
}

async function startAnalysis(force = false) {
  const docId = state.openDocId;
  if (!docId || state.analysisStatus === 'processing') return;
  state.analysisStatus = 'processing';
  state.analysisError = null;
  const local = state.documents.find((doc) => doc.id === docId);
  if (local) local.analysis_status = 'processing';
  renderDocList();
  renderInsight();
  schedulePoll();
  try {
    const result = await api(`/documents/${docId}/analyze`, { method: 'POST', body: { force } });
    if (state.openDocId !== docId) return;
    if (result.status === 'ready' && result.analysis) {
      state.analysis = result.analysis;
      state.analysisStatus = 'ready';
      state.analysisError = null;
      if (local) local.analysis_status = 'ready';
      renderDocList();
      renderInsight();
      toast('摘要与关键词已生成', 'success');
      loadLibraryOverview(true);
    } else {
      schedulePoll();
    }
  } catch (error) {
    if (state.openDocId === docId) {
      state.analysisStatus = 'failed';
      state.analysisError = error.message;
      if (local) local.analysis_status = 'failed';
      renderInsight();
      toast(error.message, 'error', 6000);
    }
  } finally {
    schedulePoll();
  }
}

async function focusDocScope() {
  if (!state.openDocId) return;
  state.selected = new Set([state.openDocId]);
  persistSelection();
  renderDocList();
  renderScopeChips();
  updateScopeLabel();
  updateComposer();
  closeInsightPanel();
  $('#input').focus();
  toast('问答范围已切换为当前文档', 'info');
}

function confirmDeleteDoc(doc) {
  if (!doc) return;
  openModal({
    title: '删除文档',
    body: `<p>即将删除《${esc(doc.title || doc.name)}》及其分块、向量索引与分析结果。</p><p style="color:var(--danger)">此操作不可撤销。</p>`,
    actions: [
      { label: '取消', kind: 'secondary-btn' },
      {
        label: '确认删除',
        kind: 'danger-btn',
        onClick: async () => {
          await api(`/documents/${doc.id}`, { method: 'DELETE' });
          if (state.openDocId === doc.id) {
            state.openDocId = null;
            state.openDoc = null;
            state.analysis = null;
            state.analysisStatus = 'none';
            state.sourceExcerpt = null;
            renderInsight();
          }
          state.selected.delete(doc.id);
          persistSelection();
          toast('文档已删除', 'success');
          await loadDocuments(true);
          await loadLibraryOverview(true);
        },
      },
    ],
  });
}

/* ------------------------------------------------------------------ 文库概览 */
async function switchInsightTab(tab, { open = true } = {}) {
  state.insightTab = tab === 'library' ? 'library' : 'doc';
  updateInsightTabs();
  if (state.insightTab === 'library') {
    if (open) openInsightPanel();
    await loadLibraryOverview(true);
    renderInsight();
  } else {
    renderInsight();
    if (open) openInsightPanel();
  }
}

async function loadLibraryOverview(silent = false) {
  if (!state.libraryId) return;
  const libraryId = state.libraryId;
  try {
    const data = await api(`/libraries/${libraryId}/analysis`);
    if (libraryId !== state.libraryId) return;
    state.libraryOverviewStatus = data.status || (data.analysis ? 'ready' : 'none');
    state.libraryOverview = data.analysis || null;
    state.libraryOverviewError = data.error || null;
    state.libraryOverviewStale = Boolean(data.stale);
    if (state.insightTab === 'library') renderInsight();
    schedulePoll();
  } catch (error) {
    if (!silent) toast(error.message, 'error');
  }
}

async function generateLibraryOverview(force = false) {
  if (!state.libraryId) return;
  if (!readyDocs().length) { toast('当前文档库还没有已就绪的文档', 'error'); return; }
  state.insightTab = 'library';
  state.libraryOverviewStatus = 'processing';
  state.libraryOverviewError = null;
  updateInsightTabs();
  openInsightPanel();
  renderInsight();
  schedulePoll();
  try {
    const result = await api(`/libraries/${state.libraryId}/analysis`, { method: 'POST', body: { force } });
    if (result.status === 'ready' && result.analysis) {
      state.libraryOverview = result.analysis;
      state.libraryOverviewStatus = 'ready';
      state.libraryOverviewStale = false;
      renderInsight();
      toast('文库概览已生成', 'success');
    }
  } catch (error) {
    state.libraryOverviewStatus = 'failed';
    state.libraryOverviewError = error.message;
    renderInsight();
    toast(error.message, 'error', 6000);
  } finally {
    schedulePoll();
  }
}

function renderLibraryPanel() {
  const body = $('#insightBody');
  const library = currentLibrary();
  if (!library) {
    body.innerHTML = emptyInsight('还没有文档库', '先创建一个文档库并上传文档。');
    return;
  }
  const ready = readyDocs();
  const status = state.libraryOverviewStatus;
  const analysis = state.libraryOverview;

  if (status === 'processing') {
    body.innerHTML = `
      <div class="overview-top">
        <div><div class="overview-title">${esc(library.name)}</div><div class="overview-sub">${ready.length} 篇文档 · 正在生成概览</div></div>
      </div>
      ${analysis ? renderLibraryOverviewContent(analysis, { processing: true }) : `
        <div class="section-card">
          <div class="skeleton w60"></div><div class="skeleton"></div><div class="skeleton w80"></div>
          <div class="skeleton"></div><div class="skeleton w40"></div>
        </div>
        <div class="analysis-state"><div class="spinner-lg"></div><span>析文正在阅读全部文档并归纳主题…</span></div>`}
    `;
    return;
  }

  if (status === 'failed') {
    body.innerHTML = `
      <div class="overview-top">
        <div><div class="overview-title">${esc(library.name)}</div><div class="overview-sub">${ready.length} 篇文档</div></div>
      </div>
      <div class="error-card">${icon('alert')}<div><strong>文库概览生成失败</strong><br>${esc(state.libraryOverviewError || '未知错误')}</div></div>
      <div class="analysis-state">
        <button class="primary-btn" data-action="regen-overview" data-force="true">${icon('refresh')} 重试</button>
      </div>`;
    return;
  }

  if (!ready.length) {
    body.innerHTML = `
      <div class="overview-top">
        <div><div class="overview-title">${esc(library.name)}</div><div class="overview-sub">暂无已就绪文档</div></div>
      </div>
      <div class="insight-empty">
        <div class="seal">${icon('upload')}</div>
        <h3>文库还是空的</h3>
        <p>先上传文档，析文可以概括整个文库的主题、共同点与差异。</p>
        <button class="primary-btn" data-action="upload">${icon('upload')} 上传文档</button>
      </div>`;
    return;
  }

  if (!analysis) {
    body.innerHTML = `
      <div class="overview-top">
        <div><div class="overview-title">${esc(library.name)}</div><div class="overview-sub">${ready.length} 篇文档 · ${formatNumber(ready.reduce((sum, doc) => sum + (doc.chars || 0), 0))} 字</div></div>
      </div>
      <div class="insight-empty">
        <div class="seal">${icon('book')}</div>
        <h3>生成文库概览</h3>
        <p>析文会综合所有文档，归纳整体主题、跨文档发现与建议关注的问题。</p>
        <button class="primary-btn" data-action="generate-overview">${icon('spark')} 生成文库概览</button>
      </div>`;
    return;
  }

  body.innerHTML = renderLibraryOverviewContent(analysis, {});
}

function renderLibraryOverviewContent(analysis, options = {}) {
  const library = currentLibrary();
  const stats = analysis.stats || {};
  const themes = analysis.themes || [];
  const insights = analysis.insights || [];
  const suggestions = analysis.suggested_questions || [];
  const docs = analysis.documents || [];
  const staleBanner = state.libraryOverviewStale ? `
    <div class="stale-banner">
      <span>文档有更新，当前概览可能已过时。</span>
      <button type="button" data-action="regen-overview" data-force="true">重新生成</button>
    </div>` : '';

  let html = `
    <div class="overview-top">
      <div>
        <div class="overview-title">${esc(library?.name || '文库概览')}</div>
        <div class="overview-sub">${stats.documents || docs.length} 篇文档 · ${formatNumber(stats.chars)} 字 · ${stats.chunks || 0} 个分块</div>
      </div>
      <button class="secondary-btn" data-action="regen-overview" data-force="true" ${options.processing ? 'disabled' : ''}>${icon('refresh')} 重新生成</button>
    </div>
    ${options.processing ? `<div class="warning-card">${icon('spark')}<div>正在更新文库概览，以下为上一次结果。</div></div>` : ''}
    ${staleBanner}
    <div class="section-card">
      <div class="section-label">${icon('book')} 整体综述</div>
      <div class="overview-text">${esc(analysis.overview || '—')}</div>
    </div>`;

  if (themes.length) {
    html += `
      <div class="section-card">
        <div class="section-label">${icon('spark')} 核心主题</div>
        ${themes.map((theme) => `
          <div class="theme-card">
            <div class="theme-title">${icon('chevron')} ${esc(theme.title)}</div>
            <div class="theme-desc">${esc(theme.description || '')}</div>
            ${(theme.documents || []).length ? `<div class="theme-docs">涉及：${theme.documents.map((name) => esc(name)).join('、')}</div>` : ''}
          </div>`).join('')}
      </div>`;
  }

  if (insights.length) {
    html += `
      <div class="section-card">
        <div class="section-label">${icon('eye')} 跨文档发现</div>
        <ol class="point-list">
          ${insights.map((item, index) => `<li><span class="point-index">${String(index + 1).padStart(2, '0')}</span><span>${esc(item)}</span></li>`).join('')}
        </ol>
      </div>`;
  }

  if (suggestions.length) {
    html += `
      <div class="section-card">
        <div class="section-label">${icon('spark')} 建议追问</div>
        ${suggestions.map((question) => `
          <button class="suggest-btn" type="button" data-suggest="${esc(question)}">${icon('chevron')}<span>${esc(question)}</span></button>`).join('')}
      </div>`;
  }

  if (docs.length) {
    html += `
      <div class="section-card">
        <div class="section-label">${icon('file')} 文档地图</div>
        <div class="doc-map">
          ${docs.map((doc, index) => `
            <button class="doc-map-item" type="button" data-doc-id="${esc(doc.document_id || '')}">
              <span class="mini-type">${String(index + 1).padStart(2, '0')}</span>
              <span class="doc-map-main">
                <span class="doc-map-title">${esc(doc.title || '文档')}</span>
                <span class="doc-map-line">${esc(doc.one_liner || doc.summary || '')}</span>
              </span>
            </button>`).join('')}
        </div>
      </div>`;
  }

  html += `
    <div class="analysis-state" style="padding:10px 0 0;font-size:9.5px;color:#a6aba3">
      由 ${esc(analysis.model || 'DeepSeek')} 生成 · ${esc(formatDate(analysis.generated_at))}
    </div>`;
  return html;
}

/* ------------------------------------------------------------------ 对话 */
function configureMarked() {
  if (window.marked && typeof window.marked.setOptions === 'function') {
    window.marked.setOptions({ gfm: true, breaks: true });
  }
}

function renderMarkdown(text) {
  if (window.marked && window.DOMPurify) {
    try {
      const raw = window.marked.parse(text || '');
      return window.DOMPurify.sanitize(raw, {
        USE_PROFILES: { html: true },
        ADD_ATTR: ['target', 'rel'],
      });
    } catch (error) {
      console.warn('Markdown render failed', error);
    }
  }
  return `<p>${esc(text || '').replace(/\n/g, '<br>')}</p>`;
}

function linkCitations(container) {
  const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT);
  const nodes = [];
  while (walker.nextNode()) {
    const node = walker.currentNode;
    if (!/\[S\d+\]/.test(node.nodeValue)) continue;
    const parent = node.parentElement;
    if (parent && parent.closest('code, pre, a, button')) continue;
    nodes.push(node);
  }
  for (const node of nodes) {
    const text = node.nodeValue;
    const fragment = document.createDocumentFragment();
    const regex = /\[(S\d+)\]/g;
    let lastIndex = 0;
    let match;
    while ((match = regex.exec(text))) {
      if (match.index > lastIndex) fragment.appendChild(document.createTextNode(text.slice(lastIndex, match.index)));
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'cite';
      button.dataset.cite = match[1];
      button.textContent = match[1];
      button.title = `查看来源 ${match[1]}`;
      fragment.appendChild(button);
      lastIndex = regex.lastIndex;
    }
    if (lastIndex < text.length) fragment.appendChild(document.createTextNode(text.slice(lastIndex)));
    node.parentNode.replaceChild(fragment, node);
  }
}

function enhanceMarkdown(root) {
  root.querySelectorAll('.md').forEach((md) => linkCitations(md));
  root.querySelectorAll('.md a').forEach((anchor) => {
    anchor.target = '_blank';
    anchor.rel = 'noopener noreferrer';
  });
}

function sourceLocation(source) {
  if (source.kind === 'library') return '文库综述';
  if (source.kind === 'analysis') return '结构化分析';
  const bits = [];
  if (source.page) bits.push(`第 ${source.page} 页`);
  if (source.heading) bits.push(source.heading);
  if (source.chunk_index !== null && source.chunk_index !== undefined) bits.push(`片段 ${Number(source.chunk_index) + 1}`);
  if (source.kind === 'document') bits.push('正文');
  return bits.join(' · ') || '文档片段';
}

function cleanExcerptText(text) {
  return String(text || '')
    .replace(/^#{1,6}\s*/gm, '')
    .replace(/^\s*[-*_]{3,}\s*$/gm, '')
    .replace(/\|/g, ' ')
    .replace(/\*\*([^*]+)\*\*/g, '$1')
    .replace(/`{1,3}/g, '')
    .replace(/[ \t]+\n/g, '\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
}

function renderSources(msg) {
  const sources = msg.sources || [];
  if (!sources.length) return '';
  const cited = new Set();
  const regex = /\[(S\d+)\]/g;
  let match;
  while ((match = regex.exec(msg.content || ''))) cited.add(match[1]);
  const open = Boolean(msg.sourcesOpen);
  return `
    <div class="sources ${open ? 'open' : ''}">
      <button class="sources-toggle" type="button" data-action="toggle-sources" aria-expanded="${open}">
        <span class="sources-title">${icon('book')} 参考来源 · ${sources.length} 条</span>
        <span class="sources-chevron">${icon('chevron')}</span>
      </button>
      <div class="source-list">
        ${sources.map((source) => `
          <div class="source-card ${cited.has(source.id) ? 'cited' : ''}" data-source="${esc(source.id)}" role="button" tabindex="0">
            <div class="source-id">${esc(source.id)}</div>
            <div class="source-main">
              <div class="source-title">${esc(source.document_title || '文档')}</div>
              <div class="source-snippet">${esc(source.snippet || '')}</div>
              <div class="source-loc">${esc(sourceLocation(source))}</div>
            </div>
          </div>`).join('')}
      </div>
    </div>`;
}

function renderToolStrip(tools) {
  if (!tools || !tools.length) return '';
  return `<div class="tool-strip">${tools.map((tool) => {
    const done = tool.status === 'done';
    const fail = tool.status === 'fail';
    const marker = fail ? icon('alert') : done ? icon('check') : '';
    return `
      <div class="tool-chip ${done ? 'done' : ''} ${fail ? 'fail' : ''}">
        <span class="spinner">${marker}</span>
        <span class="tool-name">${esc(tool.label || tool.name || '工具')}</span>
        ${tool.summary ? `<span class="tool-summary">· ${esc(tool.summary)}</span>` : ''}
      </div>`;
  }).join('')}</div>`;
}

function assistantInner(msg, index) {
  const showCopy = !msg.streaming && Boolean(msg.content);
  const status = (!msg.content && msg.streaming)
    ? `<div class="assistant-status"><span class="thinking-dots"><i></i><i></i><i></i></span><span>${esc(msg.status || '正在思考…')}</span></div>`
    : '';
  const content = msg.content
    ? `<div class="md">${renderMarkdown(msg.content)}${msg.streaming ? '<span class="stream-caret"></span>' : ''}</div>`
    : (!msg.streaming && !msg.error ? '<div class="md"><p style="color:var(--muted)">（没有返回内容）</p></div>' : '');
  const error = msg.error
    ? `<div class="msg-error">${icon('alert')}<div>${esc(msg.error)}<button type="button" class="mini-link" data-action="retry" data-index="${index}" style="color:inherit;text-decoration:underline;margin-left:8px">重试</button></div></div>`
    : '';
  const meta = (!msg.streaming && (msg.meta?.elapsed || msg.meta?.tool_calls))
    ? `<div class="msg-meta">
        ${msg.meta?.elapsed ? `<span>用时 ${formatDuration(msg.meta.elapsed)}</span>` : ''}
        ${msg.meta?.tool_calls ? `<span>${msg.meta.tool_calls} 次工具调用</span>` : ''}
        ${msg.meta?.usage?.total_tokens ? `<span>${formatNumber(msg.meta.usage.total_tokens)} tokens</span>` : ''}
      </div>`
    : '';
  return `
    <div class="assistant-head">
      <div class="assistant-avatar">析</div>
      <span class="assistant-name">析文</span>
      <span class="assistant-time">${esc(formatTime(msg.time))}</span>
      ${showCopy ? `<button class="copy-btn" type="button" data-action="copy" title="复制回答">${icon('copy')}</button>` : ''}
    </div>
    ${renderToolStrip(msg.tools)}
    ${status}
    ${content}
    ${renderSources(msg)}
    ${error}
    ${meta}`;
}

function messageHtml(msg, index) {
  if (msg.role === 'user') {
    return `<div class="msg msg-user" data-index="${index}"><div class="bubble">${esc(msg.content)}</div></div>`;
  }
  return `<div class="msg msg-assistant" data-index="${index}"><div class="assistant-card">${assistantInner(msg, index)}</div></div>`;
}

function welcomeHtml() {
  const hidden = state.health && !state.health.llm?.configured;
  const ready = readyDocs();
  const chosen = selectedDocs();
  const library = currentLibrary();
  const chunkCount = ready.reduce((sum, doc) => sum + (doc.chars || 0), 0);
  const noDocs = ready.length === 0;
  const prompts = noDocs
    ? [
        { action: 'upload', text: '上传第一份文档，开始分析' },
        { prompt: '析文可以怎样帮我分析文档？' },
        { prompt: '支持哪些文件格式？' },
        { prompt: '扫描版 PDF 可以处理吗？' },
      ]
    : [
        { prompt: chosen.length ? `总结我选中的 ${chosen.length} 篇文档，并提取关键词` : '总结这个文档库的核心内容，给我一份整体概览' },
        { prompt: '提取所有文档的关键结论、重要数据与风险点' },
        { prompt: '对比这些文档之间的观点差异' },
        { prompt: '根据文档内容，列出我需要进一步关注的问题' },
      ];

  return `
    <div class="welcome">
      <div class="welcome-kicker">${icon('spark')} DOCUMENT INTELLIGENCE AGENT</div>
      <h2>${noDocs ? '把文档交给我，<em>让信息浮现</em>' : '让文档<em>开口说话</em>'}</h2>
      <p class="lead">
        ${noDocs
          ? '上传 PDF、Word、TXT 或 Markdown，析文会解析全文、建立索引，生成摘要与关键词，并基于文档内容回答问题、标注来源。'
          : `《${esc(library?.name || '文档库')}》已有 ${ready.length} 篇文档，约 ${formatNumber(chunkCount)} 字。析文会检索相关片段，结合上下文作答，并为每条结论标注来源。`}
      </p>
      <div class="prompt-grid">
        ${prompts.map((item) => item.action
          ? `<button class="prompt-card" type="button" data-action="${item.action}">${icon('upload')}<span>${esc(item.text)}</span></button>`
          : `<button class="prompt-card" type="button" data-prompt="${esc(item.prompt)}">${icon('spark')}<span>${esc(item.prompt)}</span></button>`).join('')}
      </div>
      ${hidden ? `<div class="warning-card" style="margin-top:16px">${icon('alert')}<div>尚未配置 DeepSeek API Key，问答与文档分析不可用。请在 <code>.env</code> 中填写后重启服务。</div></div>` : ''}
      <div class="welcome-foot"><span class="dot"></span><span>回答会标注文档来源，点击 [S1] 即可核对原文</span></div>
    </div>`;
}

function renderMessages() {
  const box = $('#messages');
  if (!box) return;
  const near = isNearBottom();
  if (!state.messages.length) {
    box.innerHTML = welcomeHtml();
    return;
  }
  box.innerHTML = state.messages.map((msg, index) => messageHtml(msg, index)).join('');
  enhanceMarkdown(box);
  if (near) scrollToBottom();
}

function updateAssistantMessage(index) {
  const msg = state.messages[index];
  if (!msg || msg.role !== 'assistant') return;
  const el = document.querySelector(`.msg-assistant[data-index="${index}"]`);
  if (!el) { renderMessages(); return; }
  const card = el.querySelector('.assistant-card');
  if (!card) return;
  const near = isNearBottom();
  card.innerHTML = assistantInner(msg, index);
  enhanceMarkdown(card);
  if (near) scrollToBottom();
}

function scheduleStreamUpdate(index) {
  state.streamIndex = index;
  const now = performance.now();
  const elapsed = now - state.lastStreamRender;
  if (elapsed >= 70) {
    state.lastStreamRender = now;
    updateAssistantMessage(index);
    return;
  }
  if (!state.streamTimer) {
    state.streamTimer = setTimeout(() => {
      state.streamTimer = null;
      state.lastStreamRender = performance.now();
      if (state.streamIndex !== null) updateAssistantMessage(state.streamIndex);
    }, 70 - elapsed);
  }
}

function isNearBottom() {
  const chat = $('#chat');
  if (!chat) return true;
  return chat.scrollHeight - chat.scrollTop - chat.clientHeight < 140;
}

function scrollToBottom(force = false) {
  const chat = $('#chat');
  if (!chat) return;
  if (force || isNearBottom()) chat.scrollTop = chat.scrollHeight;
}

function restoreChat() {
  if (!state.libraryId) { state.messages = []; return; }
  const raw = lsGet(LS.chat(state.libraryId), []);
  if (!Array.isArray(raw)) { state.messages = []; return; }
  state.messages = raw.slice(-40)
    .filter((msg) => msg
      && (msg.role === 'user' || msg.role === 'assistant')
      && typeof msg.content === 'string'
      && !(msg.role === 'assistant' && !msg.content && !msg.error))
    .map((msg) => ({
      role: msg.role,
      content: msg.content,
      sources: Array.isArray(msg.sources) ? msg.sources : [],
      tools: Array.isArray(msg.tools) ? msg.tools : [],
      error: msg.error || '',
      meta: msg.meta || null,
      time: msg.time || null,
      streaming: false,
      status: '',
    }));
}

function persistChat() {
  if (!state.libraryId) return;
  const payload = state.messages.slice(-40).map((msg) => ({
    role: msg.role,
    content: msg.content || '',
    sources: (msg.sources || []).slice(0, 10),
    tools: (msg.tools || []).map((tool) => ({ label: tool.label, summary: tool.summary, status: tool.status })),
    error: msg.error || '',
    meta: msg.meta || null,
    time: msg.time || Date.now(),
  }));
  if (payload.length) lsSet(LS.chat(state.libraryId), payload);
  else lsRemove(LS.chat(state.libraryId));
}

function newChat() {
  cancelStreamingForSwitch();
  state.messages = [];
  if (state.libraryId) lsRemove(LS.chat(state.libraryId));
  renderMessages();
  scrollToBottom(true);
  $('#input').focus();
}

async function consumeSSE(response, onEvent) {
  if (!response.body) throw new Error('浏览器不支持流式响应');
  const reader = response.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';
  const flushBlock = (block) => {
    if (!block.trim()) return;
    let event = 'message';
    const dataLines = [];
    for (const line of block.split(/\r?\n/)) {
      if (line.startsWith(':')) continue;
      if (line.startsWith('event:')) event = line.slice(6).trim();
      else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim());
    }
    if (!dataLines.length) return;
    let data = null;
    try { data = JSON.parse(dataLines.join('\n')); } catch { return; }
    onEvent(event, data);
  };
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let index;
    while ((index = buffer.indexOf('\n\n')) >= 0) {
      const block = buffer.slice(0, index);
      buffer = buffer.slice(index + 2);
      flushBlock(block);
    }
  }
  buffer += decoder.decode();
  if (buffer.trim()) flushBlock(buffer);
}

async function sendMessage(textOverride) {
  const input = $('#input');
  const text = String(textOverride ?? input.value).trim();
  if (!text) return;
  if (state.streaming) { toast('请等待当前回答完成，或点击停止', 'info'); return; }
  if (!state.libraryId) { toast('请先选择文档库', 'error'); return; }
  if (state.health && !state.health.llm?.configured) {
    toast('尚未配置 DEEPSEEK_API_KEY，请在 .env 中填写后重启服务', 'error', 6000);
    return;
  }

  const history = state.messages
    .filter((msg) => msg.content && !msg.error)
    .slice(-10)
    .map((msg) => ({ role: msg.role, content: msg.content }));

  const libraryId = state.libraryId;
  const token = ++state.chatToken;
  const userMessage = { role: 'user', content: text, time: Date.now() };
  const assistant = {
    role: 'assistant',
    content: '',
    sources: [],
    tools: [],
    status: '正在理解问题…',
    error: '',
    meta: null,
    time: Date.now(),
    streaming: true,
  };
  state.messages.push(userMessage, assistant);
  const assistantIndex = state.messages.length - 1;
  state.currentStreamIndex = assistantIndex;
  input.value = '';
  autoResizeInput();
  state.streaming = true;
  state.abort = new AbortController();
  renderMessages();
  scrollToBottom(true);
  updateSendButton();
  persistChat();

  const onEvent = (event, data) => {
    if (token !== state.chatToken) return;
    if (event === 'status') {
      assistant.status = data.message || '';
      scheduleStreamUpdate(assistantIndex);
    } else if (event === 'delta') {
      assistant.content += data.content || '';
      assistant.status = '';
      scheduleStreamUpdate(assistantIndex);
    } else if (event === 'reset') {
      assistant.content = '';
      scheduleStreamUpdate(assistantIndex);
    } else if (event === 'tool_start') {
      assistant.tools.push({
        name: data.name,
        label: data.label || data.name,
        summary: data.args?.query ? `「${data.args.query}」` : '',
        status: 'running',
      });
      assistant.status = `${data.label || '工具'}中…`;
      scheduleStreamUpdate(assistantIndex);
    } else if (event === 'tool_end') {
      const tool = [...assistant.tools].reverse().find((item) => item.name === data.name && item.status === 'running');
      if (tool) {
        tool.status = data.ok === false ? 'fail' : 'done';
        tool.summary = data.summary || '';
      }
      scheduleStreamUpdate(assistantIndex);
    } else if (event === 'sources') {
      assistant.sources = Array.isArray(data.sources) ? data.sources : [];
      scheduleStreamUpdate(assistantIndex);
    } else if (event === 'done') {
      assistant.meta = { elapsed: data.elapsed, tool_calls: data.tool_calls, usage: data.usage };
      assistant.streaming = false;
      assistant.status = '';
      state.streaming = false;
      state.abort = null;
      updateSendButton();
      if (state.streamTimer) { clearTimeout(state.streamTimer); state.streamTimer = null; }
      renderMessages();
      persistChat();
      scrollToBottom(true);
      schedulePoll();
      refreshAfterAnswer(libraryId);
    } else if (event === 'error') {
      assistant.error = data.message || '回答失败';
      assistant.streaming = false;
      assistant.status = '';
      state.streaming = false;
      state.abort = null;
      updateSendButton();
      if (state.streamTimer) { clearTimeout(state.streamTimer); state.streamTimer = null; }
      renderMessages();
      persistChat();
      toast(assistant.error, 'error', 6500);
    }
  };

  try {
    const response = await fetch('/api/chat/stream', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        message: text,
        library_id: libraryId,
        document_ids: scopeIds(),
        history,
      }),
      signal: state.abort.signal,
    });
    if (!response.ok) {
      let payload = null;
      try { payload = await response.json(); } catch { /* ignore */ }
      throw new Error(apiErrorMessage(payload, `请求失败（HTTP ${response.status}）`));
    }
    await consumeSSE(response, onEvent);
  } catch (error) {
    if (token !== state.chatToken) return;
    if (error.name === 'AbortError') {
      assistant.streaming = false;
      assistant.status = '';
      if (!assistant.content) assistant.content = '（已停止生成）';
      else assistant.content += '\n\n*（已停止生成）*';
    } else {
      assistant.error = error.message || '对话失败';
      assistant.streaming = false;
      assistant.status = '';
      toast(assistant.error, 'error', 6500);
    }
  } finally {
    if (token === state.chatToken) {
      state.streaming = false;
      state.abort = null;
      state.currentStreamIndex = null;
      assistant.streaming = false;
      if (state.streamTimer) { clearTimeout(state.streamTimer); state.streamTimer = null; }
      updateSendButton();
      renderMessages();
      persistChat();
      schedulePoll();
    }
  }
}

function refreshAfterAnswer(libraryId) {
  setTimeout(async () => {
    if (libraryId !== state.libraryId) return;
    await loadDocuments(true);
    if (state.openDocId) await refreshOpenDoc(true);
    if (state.insightTab === 'library') await loadLibraryOverview(true);
  }, 350);
}

function stopStreaming() {
  if (state.abort) state.abort.abort();
}

function cancelStreamingForSwitch() {
  state.chatToken += 1;
  if (state.abort) state.abort.abort();
  if (state.currentStreamIndex !== null && state.messages[state.currentStreamIndex]) {
    const msg = state.messages[state.currentStreamIndex];
    msg.streaming = false;
    msg.status = '';
    if (!msg.content && !msg.error) msg.content = '（已停止生成）';
  }
  if (state.messages.length) persistChat();
  state.streaming = false;
  state.abort = null;
  state.currentStreamIndex = null;
  if (state.streamTimer) { clearTimeout(state.streamTimer); state.streamTimer = null; }
  updateSendButton();
}

async function openSource(source) {
  if (!source) return;
  if (source.kind === 'library') {
    await switchInsightTab('library', { open: true });
    return;
  }
  if (!source.document_id) return;
  const excerpt = {
    label: source.kind === 'analysis' ? '引用摘要' : '引用原文',
    text: source.snippet || '',
    sourceId: source.id,
  };
  if (source.kind === 'chunk' && source.chunk_index !== null && source.chunk_index !== undefined) {
    try {
      const data = await api(`/documents/${source.document_id}/chunks/${source.chunk_index}`);
      if (data?.chunk?.text) excerpt.text = data.chunk.text;
    } catch { /* fallback to snippet */ }
  }
  await openDocument(source.document_id, { excerpt });
  requestAnimationFrame(() => {
    const card = document.querySelector('#insightBody .excerpt-card');
    if (card) card.scrollIntoView({ behavior: 'smooth', block: 'start' });
  });
}

/* ------------------------------------------------------------------ 轮询 */
function schedulePoll() {
  const busyDocs = state.documents.some((doc) => (
    doc.status === 'processing' || doc.status === 'indexing' || doc.analysis_status === 'processing'
  ));
  const busyDetail = Boolean(state.openDocId && (
    state.analysisStatus === 'processing'
    || (state.openDoc && (state.openDoc.status === 'processing' || state.openDoc.status === 'indexing'))
  ));
  const busyOverview = state.libraryOverviewStatus === 'processing';
  if (!busyDocs && !busyDetail && !busyOverview) {
    if (state.pollTimer) { clearTimeout(state.pollTimer); state.pollTimer = null; }
    return;
  }
  if (state.pollTimer) clearTimeout(state.pollTimer);
  state.pollTimer = setTimeout(pollTick, 1800);
}

async function pollTick() {
  state.pollTimer = null;
  if (state.polling) return;
  state.polling = true;
  try {
    await loadDocuments(true);
    if (state.openDocId) await refreshOpenDoc(true);
    if (state.libraryOverviewStatus === 'processing') await loadLibraryOverview(true);
  } finally {
    state.polling = false;
  }
  schedulePoll();
}

/* ------------------------------------------------------------------ 事件绑定 */
function bindEvents() {
  // 文库
  $('#librarySelect').addEventListener('change', (event) => switchLibrary(event.target.value));
  $('#btnNewLibrary').addEventListener('click', showNewLibraryModal);
  $('#btnLibraryMenu').addEventListener('click', showLibraryMenu);

  // 侧边栏
  $('#btnOpenSidebar').addEventListener('click', openSidebar);
  $('#btnCloseSidebar').addEventListener('click', closeSidebar);
  $('#sidebarScrim').addEventListener('click', closeSidebar);

  // 洞察面板
  $('#btnCloseInsight').addEventListener('click', closeInsightPanel);
  $('#insightScrim').addEventListener('click', closeInsightPanel);
  $$('.insight-tab').forEach((tab) => {
    tab.addEventListener('click', () => switchInsightTab(tab.dataset.tab));
  });
  $('#btnLibraryOverview').addEventListener('click', () => switchInsightTab('library', { open: true }));
  $('#insightBody').addEventListener('click', handleInsightClick);

  // 上传
  const zone = $('#uploadZone');
  const fileInput = $('#fileInput');
  zone.addEventListener('click', () => { if (!state.uploadBusy) fileInput.click(); });
  zone.addEventListener('keydown', (event) => {
    if ((event.key === 'Enter' || event.key === ' ') && !state.uploadBusy) {
      event.preventDefault();
      fileInput.click();
    }
  });
  fileInput.addEventListener('change', () => {
    uploadFiles(fileInput.files);
    fileInput.value = '';
  });
  ['dragenter', 'dragover'].forEach((name) => zone.addEventListener(name, (event) => {
    event.preventDefault();
    zone.classList.add('drag');
  }));
  ['dragleave', 'dragend'].forEach((name) => zone.addEventListener(name, () => zone.classList.remove('drag')));
  zone.addEventListener('drop', (event) => {
    event.preventDefault();
    zone.classList.remove('drag');
    if (event.dataTransfer?.files?.length) uploadFiles(event.dataTransfer.files);
  });
  window.addEventListener('dragover', (event) => event.preventDefault());
  window.addEventListener('drop', (event) => event.preventDefault());

  // 文档列表
  $('#docList').addEventListener('change', (event) => {
    const checkbox = event.target.closest('.doc-check');
    if (!checkbox) return;
    toggleSelected(checkbox.dataset.check, checkbox.checked);
  });
  $('#docList').addEventListener('click', (event) => {
    const del = event.target.closest('[data-delete]');
    if (del) {
      event.stopPropagation();
      const doc = state.documents.find((item) => item.id === del.dataset.delete);
      if (doc) confirmDeleteDoc(doc);
      return;
    }
    if (event.target.closest('.doc-check')) return;
    const item = event.target.closest('.doc-item');
    if (item) {
      openDocument(item.dataset.id);
      closeSidebar();
    }
  });
  $('#docList').addEventListener('keydown', (event) => {
    if (event.key !== 'Enter' && event.key !== ' ') return;
    const item = event.target.closest('.doc-item');
    if (item && event.target === item) {
      event.preventDefault();
      openDocument(item.dataset.id);
    }
  });
  $('#docFilter').addEventListener('input', (event) => {
    state.filter = event.target.value;
    renderDocList();
  });
  $('#btnSelectAll').addEventListener('click', () => {
    visibleDocs().filter((doc) => doc.status === 'ready').forEach((doc) => state.selected.add(doc.id));
    persistSelection();
    renderDocList();
    renderScopeChips();
    updateScopeLabel();
    updateComposer();
    if (!state.messages.length) renderMessages();
  });
  $('#btnClearSelection').addEventListener('click', () => {
    state.selected.clear();
    persistSelection();
    renderDocList();
    renderScopeChips();
    updateScopeLabel();
    updateComposer();
    if (!state.messages.length) renderMessages();
  });
  $('#scopeChips').addEventListener('click', (event) => {
    const button = event.target.closest('[data-remove-doc]');
    if (!button) return;
    toggleSelected(button.dataset.removeDoc, false);
    renderDocList();
  });

  // 对话
  $('#btnNewChat').addEventListener('click', newChat);
  $('#btnSend').addEventListener('click', () => {
    if (state.streaming) stopStreaming();
    else sendMessage();
  });
  const input = $('#input');
  input.addEventListener('input', () => { autoResizeInput(); updateSendButton(); });
  input.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      if (state.streaming) return;
      sendMessage();
    }
  });
  $('#messages').addEventListener('click', handleMessageClick);
  $('#messages').addEventListener('keydown', (event) => {
    if (event.key !== 'Enter' && event.key !== ' ') return;
    const sourceCard = event.target.closest('.source-card');
    if (sourceCard) {
      event.preventDefault();
      openSourceById(sourceCard);
    }
  });

  // 重建索引
  $('#btnReindex').addEventListener('click', showReindexModal);

  // 模态框
  $('#modalClose').addEventListener('click', closeModal);
  $('#modalRoot').addEventListener('click', (event) => {
    if (event.target.matches('.modal-backdrop') || event.target.dataset.close === 'true') closeModal();
  });

  // 快捷键
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      if (!$('#modalRoot').hidden) { closeModal(); return; }
      closeSidebar();
      closeInsightPanel();
    }
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
      event.preventDefault();
      openSidebar();
      $('#docFilter').focus();
    }
  });
}

function handleMessageClick(event) {
  const cite = event.target.closest('[data-cite]');
  if (cite) {
    openSourceById(cite);
    return;
  }
  const sourceCard = event.target.closest('.source-card');
  if (sourceCard) {
    openSourceById(sourceCard);
    return;
  }
  const prompt = event.target.closest('[data-prompt]');
  if (prompt) {
    sendMessage(prompt.dataset.prompt);
    return;
  }
  const upload = event.target.closest('[data-action="upload"]');
  if (upload) {
    $('#fileInput').click();
    return;
  }
  const toggle = event.target.closest('[data-action="toggle-sources"]');
  if (toggle) {
    const msgEl = toggle.closest('.msg');
    const index = Number(msgEl?.dataset.index);
    const msg = state.messages[index];
    if (msg) {
      msg.sourcesOpen = !msg.sourcesOpen;
      updateAssistantMessage(index);
      persistChat();
    }
    return;
  }
  const copy = event.target.closest('[data-action="copy"]');
  if (copy) {
    const msgEl = copy.closest('.msg');
    const msg = state.messages[Number(msgEl?.dataset.index)];
    if (msg?.content) copyText(msg.content);
    return;
  }
  const retry = event.target.closest('[data-action="retry"]');
  if (retry) {
    const index = Number(retry.dataset.index);
    let userText = '';
    for (let i = index - 1; i >= 0; i -= 1) {
      if (state.messages[i]?.role === 'user') { userText = state.messages[i].content; break; }
    }
    if (userText) sendMessage(userText);
  }
}

function openSourceById(element) {
  const msgEl = element.closest('.msg');
  const msg = state.messages[Number(msgEl?.dataset.index)];
  const id = element.dataset.cite || element.dataset.source;
  if (!msg || !id) return;
  const source = (msg.sources || []).find((item) => item.id === id);
  if (source) openSource(source);
}

function handleInsightClick(event) {
  const actionEl = event.target.closest('[data-action]');
  if (actionEl) {
    const action = actionEl.dataset.action;
    if (action === 'analyze') { startAnalysis(actionEl.dataset.force === 'true'); return; }
    if (action === 'download') {
      if (state.openDocId) window.location.href = `/api/documents/${state.openDocId}/file`;
      return;
    }
    if (action === 'delete-doc') { if (state.openDoc) confirmDeleteDoc(state.openDoc); return; }
    if (action === 'focus-doc') { focusDocScope(); return; }
    if (action === 'upload') { $('#fileInput').click(); return; }
    if (action === 'open-library') { switchInsightTab('library', { open: true }); return; }
    if (action === 'generate-overview') { generateLibraryOverview(false); return; }
    if (action === 'regen-overview') { generateLibraryOverview(true); return; }
  }
  const suggest = event.target.closest('[data-suggest]');
  if (suggest) { sendMessage(suggest.dataset.suggest); return; }
  const docButton = event.target.closest('[data-doc-id]');
  if (docButton) { openDocument(docButton.dataset.docId); }
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast('已复制到剪贴板', 'success', 1800);
  } catch {
    const area = document.createElement('textarea');
    area.value = text;
    document.body.appendChild(area);
    area.select();
    try { document.execCommand('copy'); toast('已复制到剪贴板', 'success', 1800); }
    catch { toast('复制失败，请手动选择文本', 'error'); }
    area.remove();
  }
}

function autoResizeInput() {
  const input = $('#input');
  if (!input) return;
  input.style.height = 'auto';
  input.style.height = `${Math.min(input.scrollHeight, 180)}px`;
}

function updateComposer() {
  updateSendButton();
  updateScopeLabel();
}

function updateSendButton() {
  const button = $('#btnSend');
  if (!button) return;
  const configured = !state.health || Boolean(state.health.llm?.configured);
  if (state.streaming) {
    button.classList.add('streaming');
    button.disabled = false;
    button.title = '停止生成';
    button.setAttribute('aria-label', '停止生成');
    return;
  }
  button.classList.remove('streaming');
  const hasText = Boolean($('#input')?.value.trim());
  button.disabled = !state.libraryId || !configured || !hasText;
  button.title = '发送';
  button.setAttribute('aria-label', '发送');
}

/* ------------------------------------------------------------------ 侧栏 / 面板 / 模态 */
function openSidebar() { document.body.classList.add('sidebar-open'); }
function closeSidebar() { document.body.classList.remove('sidebar-open'); }
function openInsightPanel() { document.body.classList.add('insight-open'); }
function closeInsightPanel() { document.body.classList.remove('insight-open'); }

function showNewLibraryModal() {
  openModal({
    title: '新建文档库',
    body: `
      <p>用一个名字归类一批文档，例如某个项目、主题或客户。</p>
      <input id="newLibraryName" maxlength="40" placeholder="例如：市场研究 2026" autocomplete="off">
      <div class="field-hint">最多 40 个字符，之后可以随时重命名。</div>`,
    actions: [
      { label: '取消', kind: 'secondary-btn' },
      {
        label: '创建文档库',
        kind: 'primary-btn',
        onClick: async () => {
          const name = $('#newLibraryName')?.value.trim();
          if (!name) { toast('请输入文档库名称', 'error'); return false; }
          const result = await api('/libraries', { method: 'POST', body: { name } });
          toast('文档库已创建', 'success');
          await loadLibraries();
          await switchLibrary(result.library.id);
        },
      },
    ],
  });
}

function showLibraryMenu() {
  const library = currentLibrary();
  if (!library) return;
  openModal({
    title: '管理文档库',
    body: `
      <p>当前文档库包含 ${state.documents.length} 篇文档。</p>
      <input id="libraryNameInput" maxlength="40" value="${esc(library.name)}" autocomplete="off">
      <div class="field-hint">修改名称不会影响文档内容与索引。</div>`,
    actions: [
      {
        label: '删除文档库',
        kind: 'danger-btn',
        onClick: async () => {
          closeModal();
          confirmDeleteLibrary(library);
          return false;
        },
      },
      { label: '取消', kind: 'secondary-btn' },
      {
        label: '保存名称',
        kind: 'primary-btn',
        onClick: async () => {
          const name = $('#libraryNameInput')?.value.trim();
          if (!name) { toast('名称不能为空', 'error'); return false; }
          if (name === library.name) return;
          await api(`/libraries/${library.id}`, { method: 'PATCH', body: { name } });
          toast('名称已更新', 'success');
          await loadLibraries();
          updateScopeLabel();
          if (state.insightTab === 'library') renderInsight();
        },
      },
    ],
  });
}

function confirmDeleteLibrary(library) {
  openModal({
    title: '删除文档库？',
    body: `
      <p>即将删除《${esc(library.name)}》以及其中的 <strong>${state.documents.length}</strong> 篇文档、全部分块、向量索引和分析结果。</p>
      <p style="color:var(--danger)">此操作不可撤销。</p>`,
    actions: [
      { label: '取消', kind: 'secondary-btn' },
      {
        label: '确认删除',
        kind: 'danger-btn',
        onClick: async () => {
          await api(`/libraries/${library.id}`, { method: 'DELETE' });
          toast('文档库已删除', 'success');
          state.libraryId = null;
          await loadLibraries();
          if (state.libraryId) await switchLibrary(state.libraryId);
          else {
            state.documents = [];
            state.messages = [];
            state.openDocId = null;
            state.openDoc = null;
            renderDocList();
            renderDocCount();
            renderMessages();
            renderInsight();
            renderScopeChips();
            updateComposer();
          }
        },
      },
    ],
  });
}

function showReindexModal() {
  const count = state.health?.embedding?.incompatible_documents || 0;
  openModal({
    title: '重建语义索引',
    body: `
      <p>检测到 <strong>${count}</strong> 篇文档的向量索引与当前嵌入模型不一致。</p>
      <p>重建会重新向量化这些文档的文本块，不会重新解析原文；关键词检索在重建期间仍可使用。</p>
      <div class="field-hint">文档较多时可能需要几分钟，可在左侧查看进度。</div>`,
    actions: [
      { label: '取消', kind: 'secondary-btn' },
      {
        label: '开始重建',
        kind: 'primary-btn',
        onClick: async () => {
          const result = await api('/reindex', { method: 'POST', body: { force: false } });
          if (result.queued) {
            toast(`已排队重建 ${result.queued} 篇文档的索引`, 'success');
            $('#btnReindex').hidden = true;
            const ids = new Set(result.documents || []);
            state.documents.forEach((doc) => {
              if (ids.has(doc.id)) {
                doc.status = 'indexing';
                doc.stage = '重建索引';
                doc.progress = 0;
              }
            });
            renderDocList();
            await loadDocuments(true);
            schedulePoll();
            setTimeout(() => loadHealth(), 4000);
          } else {
            toast('没有需要重建的文档', 'info');
          }
        },
      },
    ],
  });
}

/* ------------------------------------------------------------------ 初始化 */
async function init() {
  configureMarked();
  bindEvents();
  renderMessages();
  renderInsight();
  updateSendButton();

  await loadHealth();
  try {
    await loadLibraries();
  } catch (error) {
    toast(`加载文档库失败：${error.message}`, 'error');
  }
  if (state.libraryId) {
    state.selected = new Set(lsGet(LS.selection(state.libraryId), []));
    restoreChat();
    updateInsightTabs();
    renderMessages();
    await loadDocuments();
    await loadLibraryOverview(true);
  }
  renderAll();
  scrollToBottom(true);
  $('#input').focus();
}

function renderAll() {
  renderLibraries();
  renderDocList();
  renderDocCount();
  renderScopeChips();
  updateScopeLabel();
  renderMessages();
  renderInsight();
  updateComposer();
  renderHealth();
}

document.addEventListener('DOMContentLoaded', init);

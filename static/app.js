'use strict';
(() => {
  // ------------------------------------------------------------ helpers
  const $ = (sel, el = document) => el.querySelector(sel);
  function h(tag, props, ...kids) {
    const el = document.createElement(tag);
    if (props) {
      for (const [k, v] of Object.entries(props)) {
        if (v == null || v === false) continue;
        if (k === 'class') el.className = v;
        else if (k === 'text') el.textContent = v;
        else if (k === 'value') el.value = v;
        else if (k === 'dataset') Object.assign(el.dataset, v);
        else if (k === 'style') Object.assign(el.style, v);
        else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2), v);
        else el.setAttribute(k, v === true ? '' : v);
      }
    }
    for (const c of kids.flat(Infinity)) {
      if (c == null || c === false) continue;
      el.append(c.nodeType ? c : String(c));
    }
    return el;
  }
  const store = {
    get(k, d) { try { const v = localStorage.getItem('nb.' + k); return v == null ? d : JSON.parse(v); } catch (e) { return d; } },
    set(k, v) { try { localStorage.setItem('nb.' + k, JSON.stringify(v)); } catch (e) { /* ignore */ } },
  };
  const pad2 = (n) => String(n).padStart(2, '0');
  // Project instants into the site calendar. UTC date arithmetic below works on
  // civil dates, so a 23- or 25-hour day still advances by exactly one date.
  let formatter;
  function siteParts(ms = Date.now()) {
    return Object.fromEntries(formatter.formatToParts(ms).map(p => [p.type, p.value]));
  }
  function dayOf(p) { return p.year + '-' + p.month + '-' + p.day; }
  function shiftedDay(day, amount) {
    return new Date(Date.parse(day + 'T00:00:00Z') + amount * 86400000).toISOString().slice(0, 10);
  }
  function fmtTime(ts) {
    const d = siteParts(ts * 1000), n = siteParts();
    const hm = d.hour + ':' + d.minute;
    if (dayOf(d) === dayOf(n)) return hm;
    if (dayOf(d) === shiftedDay(dayOf(n), -1)) return '昨天 ' + hm;
    if (d.year === n.year) return Number(d.month) + '月' + Number(d.day) + '日 ' + hm;
    return d.year + '/' + Number(d.month) + '/' + Number(d.day) + ' ' + hm;
  }
  function debounce(fn, ms) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }

  class ApiErr extends Error { constructor(status, msg, data) { super(msg); this.status = status; this.data = data; } }
  // Last GET answer per path (in memory only). Polls send its ETag; a 304 means nothing changed, and the copy is
  // returned again, marked .unchanged so a view can skip re-rendering.
  const etags = new Map();
  async function api(method, path, body) {
    const opt = { method, headers: {}, credentials: 'same-origin', cache: 'no-store' };
    if (method !== 'GET') opt.headers['X-Notebook'] = '1';
    if (body !== undefined) { opt.headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(body); }
    const cached = method === 'GET' ? etags.get(path) : null;
    if (cached) opt.headers['If-None-Match'] = cached.tag;
    let res;
    try { res = await fetch(path, opt); } catch (e) { throw new ApiErr(0, '网络连接失败'); }
    if (res.status === 304 && cached) {
      const copy = JSON.parse(cached.text);
      Object.defineProperty(copy, 'unchanged', { value: true });
      return copy;
    }
    let text = '', data = null;
    try { text = await res.text(); data = text ? JSON.parse(text) : null; } catch (e) { /* not json */ }
    if (res.status === 401 && path !== '/api/login') { showLogin(); throw new ApiErr(401, '请先登录'); }
    if (!res.ok) throw new ApiErr(res.status, (data && data.error) || ('请求失败（' + res.status + '）'), data);
    const tag = method === 'GET' && data && typeof data === 'object' ? res.headers.get('ETag') : null;
    etags.delete(path);
    if (tag) {
      const limit = path === '/api/me' ? data.rules.cache_entries : App.rules.cache_entries;
      if (limit) etags.set(path, { tag, text });
      while (etags.size > limit) etags.delete(etags.keys().next().value);
    }
    return data;
  }

  function toast(msg, err) {
    const el = h('div', { class: 'toast' + (err ? ' err' : ''), text: msg });
    $('#toast-root').append(el);
    setTimeout(() => el.remove(), err ? App.rules.error_ms : App.rules.toast_ms);
  }

  let closeMenu = null;
  function menu(anchor, items) {
    if (closeMenu) closeMenu();
    const m = h('div', { class: 'menu' });
    for (const it of items) {
      if (it === '-') { m.append(h('hr')); continue; }
      m.append(h('button', { class: it.danger ? 'danger' : '', text: it.label, onclick: () => { close(); it.action(); } }));
    }
    document.body.append(m);
    const r = anchor.getBoundingClientRect();
    const w = m.offsetWidth, ht = m.offsetHeight;
    m.style.left = Math.max(8, Math.min(r.right - w, window.innerWidth - w - 8)) + 'px';
    m.style.top = (r.bottom + 4 + ht > window.innerHeight ? Math.max(8, r.top - ht - 4) : r.bottom + 4) + 'px';
    const off = (e) => { if (!m.contains(e.target)) close(); };
    function close() { m.remove(); document.removeEventListener('pointerdown', off, true); closeMenu = null; }
    setTimeout(() => document.addEventListener('pointerdown', off, true));
    closeMenu = close;
  }

  function modal(title, body, foot, opts = {}) {
    const ov = h('div', { class: 'overlay' });
    const close = () => { ov.remove(); document.removeEventListener('keydown', onKey); if (opts.onClose) opts.onClose(); };
    const onKey = (e) => { if (e.key === 'Escape') close(); };
    const box = h('div', { class: 'modal' + (opts.wide ? ' wide' : '') },
      h('div', { class: 'modal-head' }, h('h3', { text: title }), ...(opts.headExtra || []), h('button', { class: 'icon-btn', text: '✕', title: '关闭', onclick: close })),
      h('div', { class: 'modal-body' + (opts.flush ? ' flush' : '') }, body),
      foot ? h('div', { class: 'modal-foot' }, foot) : null);
    ov.append(box);
    ov.addEventListener('pointerdown', (e) => { if (e.target === ov) ov.dataset.down = '1'; });
    ov.addEventListener('click', (e) => { if (e.target === ov && ov.dataset.down) close(); delete ov.dataset.down; });
    document.addEventListener('keydown', onKey);
    $('#modal-root').append(ov);
    return { close, box };
  }
  function confirmBox(title, text, okLabel, danger) {
    return new Promise((resolve) => {
      let done = false;
      const m = modal(title, h('div', { class: 'hint', text }), [
        h('button', { class: 'btn', text: '取消', onclick: () => m.close() }),
        h('button', { class: danger ? 'btn btn-danger' : 'btn-primary btn', text: okLabel || '确定', onclick: () => { done = true; m.close(); } }),
      ], { onClose: () => resolve(done) });
    });
  }
  function promptBox(title, initial, okLabel, max = App.rules.folder_chars) {
    return new Promise((resolve) => {
      let value = null;
      const input = h('input', { type: 'text', value: initial || '', maxlength: max });
      const ok = () => { if (input.value.trim()) { value = input.value.trim(); m.close(); } };
      input.addEventListener('keydown', (e) => { if (e.key === 'Enter') ok(); });
      const m = modal(title, input, [
        h('button', { class: 'btn', text: '取消', onclick: () => m.close() }),
        h('button', { class: 'btn btn-primary', text: okLabel || '确定', onclick: ok }),
      ], { onClose: () => resolve(value) });
      setTimeout(() => { input.focus(); input.select(); });
    });
  }
  async function copyText(text) {
    try { await navigator.clipboard.writeText(text); return true; } catch (e) {
      const ta = h('textarea', { value: text, style: { position: 'fixed', opacity: '0' } });
      document.body.append(ta); ta.select();
      let ok = false; try { ok = document.execCommand('copy'); } catch (e2) { ok = false; }
      ta.remove(); return ok;
    }
  }
  function lightbox(src) {
    const lb = h('div', { class: 'lightbox', onclick: () => lb.remove() }, h('img', { src, alt: '图片' }));
    document.body.append(lb);
  }

  // ------------------------------------------------------------ rich text (plain text + inline images)
  const TOKEN_RE = /!\[[^\]\n]*\]\((?:nbimg:(n\/[0-9]{4}\/[0-9]{2}\/[0-9a-f]{32}\.[a-z0-9]{2,5})|(https:\/\/[^\s()]+))\)/g;
  function trustedImage(value) {
    try {
      const url = new URL(value);
      return !url.username && !url.password && App.imageSources.has(url.origin);
    } catch (e) { return false; }
  }
  function imageText(img) {
    return img.dataset.markdown || (img.dataset.key ? tokenFor(img.dataset.key) : '');
  }
  const tokenFor = (key) => '![图片](nbimg:' + key + ')';
  function makeImg(key) {
    const img = h('img', { alt: '图片', draggable: 'false', loading: 'lazy' });
    if (key) { img.dataset.key = key; img.src = '/img/' + key; }
    img.addEventListener('error', () => { img.alt = '图片加载失败（点按重试）'; img.classList.add('broken'); });
    img.addEventListener('load', () => img.classList.remove('broken'));
    return img;
  }
  function renderText(el, text) {
    el.textContent = '';
    const frag = document.createDocumentFragment();
    let last = 0, m;
    TOKEN_RE.lastIndex = 0;
    while ((m = TOKEN_RE.exec(text))) {
      if (m.index > last) frag.append(document.createTextNode(text.slice(last, m.index)));
      if (m[1]) frag.append(makeImg(m[1]));
      else if (trustedImage(m[2])) {
        const img = makeImg(null);
        img.dataset.markdown = m[0];
        img.referrerPolicy = 'no-referrer';
        img.src = m[2];
        frag.append(img);
      } else frag.append(document.createTextNode(m[0]));
      last = m.index + m[0].length;
    }
    if (last < text.length) frag.append(document.createTextNode(text.slice(last)));
    if (text.endsWith('\n')) frag.append(h('br', { 'data-sentinel': '1' }));
    el.append(frag);
  }
  function nodeLen(n) {
    if (n.nodeType === 3) return n.data.length;
    if (n.nodeName === 'IMG') return imageText(n).length;
    if (n.nodeName === 'BR') return n.dataset && n.dataset.sentinel ? 0 : 1;
    let s = 0; for (const c of n.childNodes) s += nodeLen(c); return s;
  }
  function serialize(root, whole) {
    let out = '';
    const walk = (node, isRoot) => {
      const kids = node.childNodes;
      for (let i = 0; i < kids.length; i++) {
        const ch = kids[i];
        if (ch.nodeType === 3) { out += ch.data; continue; }
        if (ch.nodeType !== 1) continue;
        if (ch.nodeName === 'BR') {
          const trailing = isRoot && i === kids.length - 1;
          if (ch.dataset.sentinel && trailing) continue;
          if (trailing && (out === '' || out.endsWith('\n'))) continue;
          out += '\n';
        } else if (ch.nodeName === 'IMG') {
          out += imageText(ch);
        } else if (ch.nodeName === 'DIV' || ch.nodeName === 'P') {
          if (out && !out.endsWith('\n')) out += '\n';
          walk(ch, false);
          if (!out.endsWith('\n')) out += '\n';
        } else walk(ch, false);
      }
    };
    walk(root, true);
    // In pre-wrap a single trailing "\n" draws nothing, so the browser keeps one extra placeholder "\n"
    // after a final line break. Drop that placeholder so the text matches what is visible.
    const lastNode = root.lastChild;
    if (whole && lastNode && lastNode.nodeType === 3 && lastNode.data.endsWith('\n') && out.endsWith('\n')) out = out.slice(0, -1);
    return out;
  }

  class Rich {
    constructor(el, opts = {}) {
      this.el = el;
      this.opts = opts;
      el.classList.add('rich');
      if (opts.placeholder) el.dataset.placeholder = opts.placeholder;
      el.addEventListener('click', (e) => {
        if (e.target.nodeName === 'IMG' && e.target.classList.contains('broken') && e.target.dataset.key) {
          e.target.src = '/img/' + e.target.dataset.key + '?r=' + Date.now(); return;
        }
        if (e.target.nodeName === 'IMG' && e.target.src && (opts.readOnly || e.detail >= 2)) lightbox(e.target.src);
      });
      if (opts.readOnly) return;
      el.contentEditable = 'plaintext-only';
      if (el.contentEditable !== 'plaintext-only') el.contentEditable = 'true';
      el.spellcheck = false;
      el.addEventListener('input', () => this.changed());
      el.addEventListener('paste', (e) => this.onPaste(e));
      el.addEventListener('dragover', (e) => { if (e.dataTransfer && [...e.dataTransfer.types].includes('Files')) e.preventDefault(); });
      el.addEventListener('drop', (e) => this.onDrop(e));
    }
    changed() {
      if (this.el.childNodes.length === 1 && this.el.firstChild.nodeName === 'BR') this.el.textContent = '';
      if (this.opts.onChange) this.opts.onChange();
    }
    setText(text) { renderText(this.el, text || ''); }
    getText() { return serialize(this.el, true); }
    pending() { return this.el.querySelector('img.uploading') != null; }
    caret() {
      const sel = window.getSelection();
      if (!sel.rangeCount || !this.el.contains(sel.focusNode)) return null;
      const r = document.createRange();
      r.setStart(this.el, 0);
      r.setEnd(sel.focusNode, sel.focusOffset);
      const div = document.createElement('div');
      div.append(r.cloneContents());
      return serialize(div).length;
    }
    setCaret(offset) {
      if (offset == null) return;
      let remain = offset;
      const walker = (node) => {
        for (const ch of node.childNodes) {
          const len = nodeLen(ch);
          if (ch.nodeType === 3 && remain <= len) return [ch, remain];
          if (ch.nodeType === 1 && ch.childNodes.length && remain <= len) return walker(ch);
          if (remain < len || (remain === len && ch.nodeType === 1)) {
            const idx = [...node.childNodes].indexOf(ch);
            return [node, remain < len ? idx : idx + 1];
          }
          remain -= len;
        }
        return [node, node.childNodes.length];
      };
      try {
        const [n, o] = walker(this.el);
        const sel = window.getSelection();
        const r = document.createRange();
        r.setStart(n, o); r.collapse(true);
        sel.removeAllRanges(); sel.addRange(r);
      } catch (e) { /* ignore */ }
    }
    insertText(text) {
      this.el.focus();
      if (!document.execCommand('insertText', false, text)) {
        const sel = window.getSelection();
        if (!sel.rangeCount) { this.el.append(text); this.changed(); return; }
        const r = sel.getRangeAt(0);
        r.deleteContents();
        const node = document.createTextNode(text);
        r.insertNode(node);
        r.setStartAfter(node); r.collapse(true);
        sel.removeAllRanges(); sel.addRange(r);
        this.changed();
      }
    }
    onPaste(e) {
      const dt = e.clipboardData;
      if (!dt) return;
      const files = [...(dt.files || [])].filter((f) => f.type.startsWith('image/'));
      if (!files.length) {
        for (const it of dt.items || []) if (it.kind === 'file' && it.type.startsWith('image/')) { const f = it.getAsFile(); if (f) files.push(f); }
      }
      e.preventDefault();
      if (files.length) { files.forEach((f) => this.insertImage(f)); return; }
      const text = dt.getData('text/plain');
      if (text) this.insertText(text.replace(/\r\n?/g, '\n'));
    }
    onDrop(e) {
      const files = [...((e.dataTransfer && e.dataTransfer.files) || [])].filter((f) => f.type.startsWith('image/'));
      if (!files.length) return;
      e.preventDefault();
      if (document.caretRangeFromPoint) {
        const r = document.caretRangeFromPoint(e.clientX, e.clientY);
        if (r && this.el.contains(r.startContainer)) { const s = window.getSelection(); s.removeAllRanges(); s.addRange(r); }
      }
      files.forEach((f) => this.insertImage(f));
    }
    textBefore(range) {
      const r = document.createRange();
      r.setStart(this.el, 0); r.setEnd(range.startContainer, range.startOffset);
      const d = document.createElement('div'); d.append(r.cloneContents()); return serialize(d);
    }
    textAfter(range) {
      const r = document.createRange();
      r.setStart(range.endContainer, range.endOffset); r.setEnd(this.el, this.el.childNodes.length);
      const d = document.createElement('div'); d.append(r.cloneContents()); return serialize(d);
    }
    async insertImage(file) {
      if (!App.imagesEnabled) { toast('图片上传已关闭', true); return; }
      const img = makeImg(null);
      img.classList.add('uploading');
      img.src = URL.createObjectURL(file);
      this.el.querySelectorAll('br[data-sentinel]').forEach((b) => b.remove());
      const sel = window.getSelection();
      let range;
      if (sel.rangeCount && this.el.contains(sel.getRangeAt(0).startContainer)) range = sel.getRangeAt(0);
      else { range = document.createRange(); range.selectNodeContents(this.el); range.collapse(false); }
      range.deleteContents();
      const before = this.textBefore(range), after = this.textAfter(range);
      const frag = document.createDocumentFragment();
      if (before && !before.endsWith('\n')) frag.append(document.createTextNode('\n'));
      frag.append(img);
      const tail = document.createTextNode('\n');
      if (!after.startsWith('\n')) frag.append(tail);
      range.insertNode(frag);
      const lastNode = this.el.lastChild;
      if (lastNode && lastNode.nodeType === 3 && lastNode.data.endsWith('\n')) this.el.append(h('br', { 'data-sentinel': '1' }));
      const r2 = document.createRange();
      if (tail.parentNode) r2.setStart(tail, 1);
      else if (img.nextSibling && img.nextSibling.nodeType === 3) r2.setStart(img.nextSibling, 1);
      else r2.setStartAfter(img);
      r2.collapse(true); sel.removeAllRanges(); sel.addRange(r2);
      try {
        const key = await uploadImage(file);
        img.dataset.key = key;
        img.classList.remove('uploading');
      } catch (err) {
        img.remove();
        toast('图片上传失败：' + err.message, true);
      }
      this.changed();
    }
  }

  async function uploadImage(file) {
    if (file.size > App.rules.image_mib * 1024 * 1024) throw new Error('图片不能超过 ' + App.rules.image_mib + ' MiB');
    const t = await api('POST', '/api/images/upload-token', { mime: file.type, size: file.size });
    let res;
    try {
      if (t.method === 'PUT') {
        res = await fetch(t.upload_path, { method: 'PUT', body: file, redirect: 'error',
          headers: { 'X-Upload-Token': t.token, 'Content-Type': file.type } });
      } else {
        const fd = new FormData();
        fd.append('token', t.token);
        fd.append('key', t.key);
        fd.append('file', file, 'image');
        res = await fetch(t.upload_url, { method: 'POST', body: fd });
      }
    } catch (e) { throw new Error('无法连接图片上传服务'); }
    if (!res.ok) {
      let msg = ''; try { msg = (await res.json()).error; } catch (e) { /* ignore */ }
      throw new Error(msg || ('HTTP ' + res.status));
    }
    return t.key;
  }
  function pickImages(rich) {
    const input = h('input', { type: 'file', accept: 'image/*', multiple: true, style: { display: 'none' } });
    input.addEventListener('change', () => { [...input.files].forEach((f) => rich.insertImage(f)); input.remove(); });
    document.body.append(input);
    input.click();
  }

  // ------------------------------------------------------------ doc controller (load / autosave / sync)
  class DocCtl {
    constructor({ rich, title, status, conflict, onMeta }) {
      Object.assign(this, { rich, titleEl: title, statusEl: status, conflictEl: conflict, onMeta });
      this.id = null; this.rev = 0; this.dirty = false; this.saving = false; this.seq = 0; this.again = false; this.conflictDoc = null;
      this.rich.opts.onChange = () => this.markDirty();
      if (this.titleEl) this.titleEl.addEventListener('input', () => this.markDirty());
    }
    status(text, warn) { if (this.statusEl) { this.statusEl.textContent = text; this.statusEl.classList.toggle('warn', !!warn); } }
    apply(doc, keepCaret) {
      const caret = keepCaret ? this.rich.caret() : null;
      this.id = doc.id; this.rev = doc.rev;
      if (this.titleEl && this.titleEl.value !== doc.title) this.titleEl.value = doc.title;
      this.rich.setText(doc.content);
      if (caret != null) this.rich.setCaret(caret);
      this.dirty = false;
      this.savedStatus(doc);
    }
    savedStatus(doc) {
      const who = doc.editor_is_agent ? ' · ' + doc.editor_name + ' 编辑' : '';
      this.status((doc.updated_at ? '已保存 ' + fmtTime(doc.updated_at) : '') + who);
    }
    async open(id) {
      this.hideConflict();
      this.id = id;
      const doc = await api('GET', '/api/docs/' + encodeURIComponent(id));
      if (this.id !== id) return null;
      this.apply(doc);
      return doc;
    }
    markDirty() {
      if (!this.id) return;
      this.dirty = true; this.seq++;
      this.status('编辑中…');
      clearTimeout(this.timer);
      this.timer = setTimeout(() => this.save(), App.rules.save_ms);
    }
    body() {
      const b = { content: this.rich.getText(), base_rev: this.rev };
      if (this.titleEl) b.title = this.titleEl.value;
      return b;
    }
    async save() {
      clearTimeout(this.timer);
      if (!this.dirty || !this.id || this.conflictDoc) return;
      if (this.saving) { this.again = true; return; }
      if (this.rich.pending()) { this.status('图片上传中…'); this.timer = setTimeout(() => this.save(), App.rules.pending_ms); return; }
      this.saving = true;
      const seq = this.seq, id = this.id;
      try {
        const r = await api('PUT', '/api/docs/' + encodeURIComponent(id), this.body());
        if (this.id !== id) return;
        this.rev = r.rev;
        if (seq === this.seq) { this.dirty = false; this.savedStatus(r); }
        if (this.onMeta) this.onMeta(r, this.body());
      } catch (e) {
        if (this.id !== id) return;
        if (e.status === 409 && e.data && e.data.doc) this.showConflict(e.data.doc);
        else if (e.status !== 401) { this.status('保存失败：' + e.message + '，稍后自动重试', true); this.timer = setTimeout(() => this.save(), App.rules.retry_ms); }
      } finally {
        this.saving = false;
        if (this.again) { this.again = false; this.save(); }
      }
    }
    async flush() { clearTimeout(this.timer); if (this.dirty) await this.save(); }
    flushBeacon() {
      if (!this.dirty || !this.id || this.conflictDoc || this.rich.pending()) return;
      try {
        fetch('/api/docs/' + encodeURIComponent(this.id), {
          method: 'PUT', keepalive: true, credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json', 'X-Notebook': '1' }, body: JSON.stringify(this.body()),
        });
      } catch (e) { /* ignore */ }
    }
    showConflict(doc) {
      this.conflictDoc = doc;
      this.status('有冲突，未保存', true);
      const el = this.conflictEl;
      el.hidden = false;
      el.textContent = '';
      el.append(
        h('span', { text: (doc.editor_is_agent ? '「' + doc.editor_name + '」' : '你在另一个窗口或设备上') + '在 ' + fmtTime(doc.updated_at) + ' 修改了这份内容，这里的改动还没保存。' }),
        h('button', { class: 'btn', text: '载入对方的版本', onclick: () => { this.hideConflict(); this.apply(doc); } }),
        h('button', { class: 'btn btn-primary', text: '保留我的并覆盖', onclick: () => { this.rev = doc.rev; this.hideConflict(); this.dirty = true; this.save(); } }));
    }
    hideConflict() { this.conflictDoc = null; if (this.conflictEl) { this.conflictEl.hidden = true; this.conflictEl.textContent = ''; } }
    async poll() {
      if (!this.id || this.dirty || this.saving || this.conflictDoc) return;
      const id = this.id;
      try {
        const m = await api('GET', '/api/docs/' + encodeURIComponent(id) + '?meta=1');
        if (m.rev === this.rev || this.id !== id || this.dirty) return;
        const doc = await api('GET', '/api/docs/' + encodeURIComponent(id));
        if (this.id !== id || this.dirty || this.saving) return;
        this.apply(doc, true);
        if (doc.editor_is_agent) toast('已载入 ' + doc.editor_name + ' 的修改');
        if (this.onMeta) this.onMeta(doc, doc);
      } catch (e) { /* offline; try later */ }
    }
  }

  // ------------------------------------------------------------ app state
  const App = {
    imagesEnabled: true,
    view: store.get('view', 'pad'),
    folder: store.get('folder', 'all'),
    noteId: store.get('noteId', null),
    pane: 'list',
    tree: null,
    trash: null,
    select: false,
    picked: new Set(),
    search: '',
    results: null,
    ctl: null,
    dragNote: null,
    dragFolder: null,
  };

  function showLogin() {
    if ($('.login')) return;
    App.ctl = null;
    etags.clear();
    const app = $('#app');
    app.textContent = '';
    const user = h('input', { type: 'text', autocomplete: 'username', autocapitalize: 'off', spellcheck: 'false' });
    const pass = h('input', { type: 'password', autocomplete: 'current-password' });
    const err = h('div', { class: 'err' });
    const btn = h('button', { class: 'btn btn-primary', type: 'submit', text: '登录' });
    const form = h('form', { class: '', onsubmit: async (e) => {
      e.preventDefault();
      err.textContent = ''; btn.disabled = true;
      try { await api('POST', '/api/login', { username: user.value.trim(), password: pass.value }); start(); }
      catch (e2) { err.textContent = e2.message; btn.disabled = false; }
    } },
    h('h1', { text: document.title }), h('p', { text: '登录后 ' + document.body.dataset.sessionDays + ' 天内免登录，除非主动退出。' }),
    h('label', { text: '账号' }), user, h('label', { text: '密码' }), pass, btn, err);
    app.append(h('div', { class: 'login' }, form));
    setTimeout(() => user.focus());
  }

  function applySite(me) {
    App.imagesEnabled = !!me.images;
    document.title = me.title;
    App.rules = me.rules;
    App.workdays = me.workdays;
    App.quickDays = me.quick_days;
    App.timedAlerts = me.timed_alerts;
    App.dayAlerts = me.day_alerts;
    App.deliveryDays = me.delivery_days;
    App.timezone = me.timezone;
    App.alldayTime = me.allday_time;
    formatter = new Intl.DateTimeFormat('en-GB', { timeZone: App.timezone, hourCycle: 'h23',
      year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
    App.imageSources = new Set((me.image_sources || []).map(s => new URL(s).origin));
    App.sourceLabels = new Map(Object.entries(me.source_labels || {}));
  }

  function openSettings() {
    window.openNotebookSettings({ h, api, toast, applied: async (values, patch) => {
      applySite({ ...values, images: values.storage !== 'disabled' });
      scheduleRefresh();
      etags.clear();
      // An open page retains its Content-Security-Policy. Reload only when needed
      // and never throw away a draft just because a setting changed.
      const refresh = ['title', 'rules', 'storage', 'new_profile', 'delivery', 'image_sources', 'image_base_url', 'domains'].some(k => k in patch);
      const draft = (App.ctl && (App.ctl.dirty || App.ctl.saving || App.ctl.rich.pending() || App.ctl.conflictDoc))
        || $('.todo-input')?.value || $('.todo-opts:not([hidden])') || $('.search')?.value;
      if (refresh && !draft) {
        location.reload();
        return;
      }
      if (App.view === 'todos' && !draft) renderTodos();
      toast(refresh || draft ? '设置已保存，完成编辑后刷新页面即可应用全部更改' : '设置已保存');
    } });
  }

  async function start() {
    try {
      const me = await api('GET', '/api/me');
      applySite(me);
      App.todoOpen = me.todo_open || 0;
      App.agBadge = (me.approvals || 0) + (me.inbox_unread || 0);
    } catch (e) { if (e.status !== 401) { $('#app').textContent = '无法连接服务器：' + e.message; } return; }
    scheduleRefresh();
    renderShell();
  }

  // ------------------------------------------------------------ shell
  function renderShell() {
    const app = $('#app');
    app.textContent = '';
    const tabs = h('div', { class: 'tabs' },
      h('button', { class: App.view === 'pad' ? 'on' : '', text: '速记', onclick: () => switchView('pad') }),
      h('button', { class: App.view === 'notes' ? 'on' : '', text: '笔记', onclick: () => switchView('notes') }),
      h('button', { class: App.view === 'todos' ? 'on' : '', onclick: () => switchView('todos') },
        '提醒', h('span', { class: 'badge', text: App.todoOpen ? String(App.todoOpen) : '' })),
      h('button', { class: App.view === 'agents' ? 'on' : '', onclick: () => switchView('agents') },
        'Agent', h('span', { class: 'badge ag-badge', text: App.agBadge ? String(App.agBadge) : '' })));
    const moreBtn = h('button', { class: 'icon-btn', text: '⋯', title: '更多' });
    moreBtn.addEventListener('click', () => menu(moreBtn, [
      { label: '系统设置', action: openSettings },
      '-',
      { label: 'Agent 连接管理', action: openConnections },
      { label: '查看 Agent 接口说明', action: () => window.open('/api/agent/guide', '_blank', 'noopener') },
      '-',
      { label: '退出登录', danger: true, action: logout },
    ]));
    const top = h('div', { class: 'topbar' },
      h('div', { class: 'brand' }, h('img', { src: '/static/icon.svg', alt: '' }), h('span', { text: document.title })),
      tabs, h('div', { class: 'spacer' }),
      moreBtn);
    const main = h('div', { class: 'main', id: 'main' });
    app.append(h('div', { class: 'shell' }, top, main));
    if (App.view === 'notes') renderNotes(); else if (App.view === 'todos') renderTodos(); else if (App.view === 'agents') renderAgents(); else renderPad();
  }

  async function switchView(v) {
    if (App.ctl) await App.ctl.flush();
    if (App.view !== v) App.pane = 'list';
    App.view = v; store.set('view', v);
    renderShell();
  }

  async function logout() {
    if (App.ctl) await App.ctl.flush();
    try { await api('POST', '/api/logout'); } catch (e) { /* ignore */ }
    showLogin();
  }

  // ------------------------------------------------------------ pad
  function renderPad() {
    const main = $('#main');
    main.textContent = '';
    const status = h('div', { class: 'status', text: '载入中…' });
    const conflict = h('div', { class: 'conflict', hidden: true });
    const richEl = h('div');
    const rich = new Rich(richEl, { placeholder: '随手记下任何东西，自动保存。可以直接粘贴图片。' });
    const ctl = new DocCtl({ rich, status, conflict });
    App.ctl = ctl;
    const bar = h('div', { class: 'editor-bar' }, status, h('div', { class: 'spacer' }),
      h('button', { class: 'icon-btn', text: '图片', title: '插入图片', onclick: () => pickImages(rich) }),
      h('button', { class: 'icon-btn', text: '历史', title: '历史备份', onclick: () => openHistory(ctl) }),
      h('button', { class: 'icon-btn on', text: '分享给 Agent', onclick: () => openShare(['pad']) }));
    main.append(h('div', { class: 'editor-wrap pad-view' }, bar,
      h('div', { class: 'editor-scroll' }, h('div', { class: 'editor-inner' }, conflict, richEl))));
    ctl.open('pad').then(() => { if (window.innerWidth > 820) richEl.focus(); }).catch((e) => status.textContent = '载入失败：' + e.message);
  }

  // ------------------------------------------------------------ notes
  function notesInView() {
    if (!App.tree) return [];
    if (App.folder === 'all') return App.tree.notes;
    return App.tree.notes.filter((n) => n.folder_id === App.folder);
  }
  function folderById(id) { return App.tree && App.tree.folders.find((f) => f.id === id); }
  function childrenOf(pid) {
    return App.tree.folders.filter((f) => (f.parent_id || null) === (pid || null)).sort((a, b) => a.position - b.position);
  }
  function descendants(id) {
    const out = [id];
    for (let i = 0; i < out.length; i++) for (const f of App.tree.folders) if (f.parent_id === out[i] && !out.includes(f.id)) out.push(f.id);
    return out;
  }
  function folderName(id) {
    if (id === 'all') return '全部笔记';
    if (id === 'trash') return '最近删除';
    const f = folderById(id); return f ? f.name : '全部笔记';
  }

  function setPane(p, push) {
    App.pane = p;
    const layout = $('.notes-layout');
    if (layout) layout.dataset.pane = p;
    if (push && window.innerWidth <= 820) history.pushState({ pane: p }, '');
  }
  window.addEventListener('popstate', (e) => {
    if (App.view !== 'notes' && App.view !== 'agents') return;
    const p = (e.state && e.state.pane) || (App.pane === 'editor' ? 'list' : 'folders');
    if (App.view === 'notes' && App.pane === 'editor' && App.ctl) App.ctl.flush();
    setPane(p, false);
  });

  async function loadTree() {
    App.tree = await api('GET', '/api/tree');
    if (App.folder !== 'all' && App.folder !== 'trash' && !folderById(App.folder)) App.folder = 'all';
  }

  function renderNotes() {
    const main = $('#main');
    main.textContent = '';
    const layout = h('div', { class: 'notes-layout', 'data-pane': App.pane },
      h('section', { class: 'pane folders-pane', id: 'folders-pane' }),
      h('section', { class: 'pane list-pane', id: 'list-pane' }),
      h('section', { class: 'pane editor-pane', id: 'editor-pane' }));
    main.append(layout);
    App.ctl = null;
    loadTree().then(() => {
      renderFolders(); renderList();
      if (App.folder === 'trash') { App.noteId = null; loadTrash(); }
      if (App.noteId && App.tree.notes.some((n) => n.id === App.noteId)) openNote(App.noteId, false);
      else { App.noteId = null; renderEditorPane(); }
      if (window.innerWidth <= 820 && App.pane === 'editor' && !App.noteId) setPane('list');
    }).catch((e) => toast('载入失败：' + e.message, true));
  }

  function renderFolders() {
    const pane = $('#folders-pane');
    if (!pane || !App.tree) return;
    pane.textContent = '';
    const tree = h('ul', { class: 'folder-tree' });
    const counts = {};
    for (const n of App.tree.notes) if (n.folder_id) counts[n.folder_id] = (counts[n.folder_id] || 0) + 1;
    tree.append(folderRow({ id: 'all', name: '全部笔记' }, 0, App.tree.notes.length, '▤'));
    const walk = (pid, depth) => {
      for (const f of childrenOf(pid)) { tree.append(folderRow(f, depth, counts[f.id] || 0, '▸')); walk(f.id, depth + 1); }
    };
    walk(null, 0);
    tree.append(h('li', { class: 'folder-sep' }));
    tree.append(folderRow({ id: 'trash', name: '最近删除' }, 0, App.tree.trash_count, '🗑'));
    pane.append(
      h('div', { class: 'pane-head' }, h('h2', { text: '文件夹' }),
        h('button', { class: 'icon-btn', text: '＋', title: '新建文件夹', onclick: () => newFolder(null) })),
      h('div', { class: 'pane-body' }, tree,
        h('div', { class: 'new-folder' }, h('button', { class: 'btn', text: '＋ 新建文件夹', onclick: () => newFolder(null) }))));
  }

  function folderRow(f, depth, count, ico) {
    const special = f.id === 'all' || f.id === 'trash';
    const row = h('li', { class: 'folder-row' + (App.folder === f.id ? ' on' : ''), dataset: { id: f.id } },
      h('span', { class: 'ico', text: ico }), h('span', { class: 'name', text: f.name }),
      h('span', { class: 'count', text: count ? String(count) : '' }));
    row.style.paddingLeft = (8 + depth * 16) + 'px';
    if (!special) {
      const more = h('button', { class: 'more', text: '⋯', title: '文件夹操作' });
      more.addEventListener('click', (e) => { e.stopPropagation(); folderMenu(more, f); });
      row.append(more);
      row.draggable = true;
      row.addEventListener('dragstart', (e) => {
        App.dragFolder = f.id;
        e.dataTransfer.effectAllowed = 'move';
        try { e.dataTransfer.setData('text/plain', f.name); } catch (e2) { /* ignore */ }
      });
      row.addEventListener('dragend', () => { App.dragFolder = null; clearDropMarks(); });
    }
    row.addEventListener('click', () => selectFolder(f.id));
    if (f.id !== 'trash') {
      row.addEventListener('dragover', (e) => {
        const zone = dropZone(e, row, f);
        if (!zone) return;
        e.preventDefault();
        clearDropMarks();
        row.classList.add('drop-' + zone);
      });
      row.addEventListener('dragleave', () => row.classList.remove('drop-into', 'drop-before', 'drop-after'));
      row.addEventListener('drop', (e) => {
        const zone = dropZone(e, row, f);
        clearDropMarks();
        if (!zone) return;
        e.preventDefault();
        if (App.dragNote) moveNotes([App.dragNote], f.id === 'all' ? null : f.id);
        else if (App.dragFolder) dropFolder(App.dragFolder, f, zone);
      });
    }
    return row;
  }
  function clearDropMarks() { document.querySelectorAll('.drop-into,.drop-before,.drop-after').forEach((el) => el.classList.remove('drop-into', 'drop-before', 'drop-after')); }
  function dropZone(e, row, f) {
    if (App.dragNote) return 'into';
    if (!App.dragFolder) return null;
    if (f.id === 'all') return 'into';
    if (descendants(App.dragFolder).includes(f.id)) return null;
    const r = row.getBoundingClientRect();
    const y = (e.clientY - r.top) / r.height;
    return y < 0.28 ? 'before' : y > 0.72 ? 'after' : 'into';
  }
  async function dropFolder(dragId, target, zone) {
    try {
      if (target.id === 'all') await api('PATCH', '/api/folders/' + dragId, { parent_id: null });
      else if (zone === 'into') await api('PATCH', '/api/folders/' + dragId, { parent_id: target.id });
      else {
        const parent = target.parent_id || null;
        const ids = childrenOf(parent).map((x) => x.id).filter((x) => x !== dragId);
        const idx = ids.indexOf(target.id) + (zone === 'after' ? 1 : 0);
        ids.splice(idx, 0, dragId);
        await api('POST', '/api/folders/reorder', { parent_id: parent, ids });
      }
      await refreshTree();
    } catch (e) { toast(e.message, true); }
  }
  function folderMenu(anchor, f) {
    menu(anchor, [
      { label: '新建子文件夹', action: () => newFolder(f.id) },
      { label: '重命名', action: async () => {
        const name = await promptBox('重命名文件夹', f.name, '保存');
        if (!name) return;
        try { await api('PATCH', '/api/folders/' + f.id, { name }); await refreshTree(); } catch (e) { toast(e.message, true); }
      } },
      { label: '移动到…', action: () => moveFolderDialog(f) },
      { label: '上移', action: () => shiftFolder(f, -1) },
      { label: '下移', action: () => shiftFolder(f, 1) },
      '-',
      { label: '删除文件夹', danger: true, action: async () => {
        const n = descendants(f.id).reduce((s, id) => s + App.tree.notes.filter((x) => x.folder_id === id).length, 0);
        const ok = await confirmBox('删除文件夹', '删除「' + f.name + '」及其子文件夹。' + (n ? '里面的 ' + n + ' 份笔记会移到「最近删除」，' + App.rules.trash_days + ' 天内可以恢复。' : '里面没有笔记。'), '删除', true);
        if (!ok) return;
        try {
          await api('DELETE', '/api/folders/' + f.id);
          if (descendants(f.id).includes(App.folder)) App.folder = 'all';
          await refreshTree(); toast('已删除文件夹');
        } catch (e) { toast(e.message, true); }
      } },
    ]);
  }
  async function shiftFolder(f, delta) {
    const ids = childrenOf(f.parent_id || null).map((x) => x.id);
    const i = ids.indexOf(f.id), j = i + delta;
    if (i < 0 || j < 0 || j >= ids.length) return;
    [ids[i], ids[j]] = [ids[j], ids[i]];
    try { await api('POST', '/api/folders/reorder', { parent_id: f.parent_id || null, ids }); await refreshTree(); } catch (e) { toast(e.message, true); }
  }
  async function newFolder(parent) {
    const name = await promptBox(parent ? '新建子文件夹' : '新建文件夹', '', '创建');
    if (!name) return;
    try {
      const f = await api('POST', '/api/folders', { name, parent_id: parent });
      await refreshTree();
      selectFolder(f.id);
    } catch (e) { toast(e.message, true); }
  }
  async function selectFolder(id) {
    App.folder = id; store.set('folder', id);
    App.search = ''; App.results = null; App.select = false; App.picked.clear();
    renderFolders(); renderList();
    if (id === 'trash') { await closeNote(); loadTrash(); }
    setPane('list', true);
  }

  async function refreshTree() {
    if (!$('#list-pane')) return;
    try { await loadTree(); } catch (e) { return; }
    renderFolders();
    if (!App.dragNote) renderList();
  }

  let sortable = null;
  function renderList() {
    const pane = $('#list-pane');
    if (!pane || !App.tree) return;
    const scroll = pane.querySelector('.pane-body');
    const keepScroll = scroll ? scroll.scrollTop : 0;
    const hadFocus = document.activeElement && document.activeElement.classList.contains('search');
    pane.textContent = '';
    if (sortable) { sortable.destroy(); sortable = null; }
    const isTrash = App.folder === 'trash';
    const head = h('div', { class: 'pane-head' },
      h('button', { class: 'icon-btn back-btn', text: '‹ 文件夹', onclick: () => { setPane('folders'); } }),
      h('h2', { text: folderName(App.folder) }));
    if (isTrash) {
      head.append(h('button', { class: 'icon-btn', text: '清空', onclick: emptyTrash }));
    } else {
      head.append(
        h('button', { class: 'icon-btn' + (App.select ? ' on' : ''), text: App.select ? '完成' : '选择', onclick: () => { App.select = !App.select; App.picked.clear(); renderList(); } }),
        h('button', { class: 'icon-btn on', text: '＋ 新建', onclick: newNote }));
    }
    pane.append(head);
    if (!isTrash) {
      const search = h('input', { class: 'search', type: 'search', placeholder: '搜索全部笔记和速记', value: App.search });
      search.addEventListener('input', debounce(() => { App.search = search.value.trim(); runSearch(); }, App.rules.search_ms));
      pane.append(h('div', { class: 'pane-head' }, search));
      if (hadFocus) setTimeout(() => { search.focus(); search.setSelectionRange(search.value.length, search.value.length); });
    }
    const list = h('ul', { class: 'note-list' });
    let items;
    if (isTrash) items = App.trash || [];
    else if (App.search && App.results) items = App.results;
    else items = notesInView();
    for (const n of items) list.append(noteItem(n, isTrash));
    const body = h('div', { class: 'pane-body' });
    if (!items.length) {
      body.append(h('div', { class: 'empty', text: isTrash ? '没有已删除的笔记。删除的笔记会在这里保留 ' + App.rules.trash_days + ' 天。'
        : App.search ? '没有找到相关内容。' : '这里还没有笔记。\n点右上角「新建」开始写。' }));
    } else body.append(list);
    pane.append(body);
    body.scrollTop = keepScroll;
    if (App.select) {
      pane.append(h('div', { class: 'select-bar' },
        h('span', { class: 'n', text: '已选 ' + App.picked.size + ' 份' }),
        h('button', { class: 'btn', text: '全选', onclick: () => { items.forEach((n) => n.kind === 'note' && App.picked.add(n.id)); renderList(); } }),
        h('button', { class: 'btn', text: '分享', disabled: !App.picked.size, onclick: () => openShare([...App.picked], { askPad: true }) }),
        h('button', { class: 'btn', text: '移动', disabled: !App.picked.size, onclick: () => moveDialog([...App.picked]) }),
        h('button', { class: 'btn btn-danger', text: '删除', disabled: !App.picked.size, onclick: () => trashNotes([...App.picked]) })));
    }
    if (!isTrash && !App.search && !App.select && items.length > 1 && window.Sortable) {
      let lastPoint = null;
      const folderAt = (p) => {
        if (!p) return null;
        const el = document.elementFromPoint(p.x, p.y);
        const row = el && el.closest('.folder-row');
        return row && row.dataset.id !== 'trash' ? row : null;
      };
      const track = (e) => {
        const t = e.touches ? e.touches[0] : e;
        if (!t) return;
        lastPoint = { x: t.clientX, y: t.clientY };
        const row = folderAt(lastPoint);
        document.querySelectorAll('.folder-row.drop-into').forEach((r) => { if (r !== row) r.classList.remove('drop-into'); });
        if (row) row.classList.add('drop-into');
      };
      sortable = window.Sortable.create(list, {
        animation: 150, delay: 300, delayOnTouchOnly: true, touchStartThreshold: 6,
        forceFallback: true, fallbackOnBody: true, fallbackTolerance: 4,
        onStart: (e) => {
          App.dragNote = e.item.dataset.id;
          lastPoint = null;
          document.addEventListener('mousemove', track, true);
          document.addEventListener('touchmove', track, true);
        },
        onEnd: async (e) => {
          document.removeEventListener('mousemove', track, true);
          document.removeEventListener('touchmove', track, true);
          const noteId = App.dragNote;
          App.dragNote = null;
          const row = folderAt(lastPoint);
          clearDropMarks();
          if (row) {
            const fid = row.dataset.id === 'all' ? null : row.dataset.id;
            await moveNotes([noteId], fid);
            return;
          }
          const ids = [...list.children].map((li) => li.dataset.id);
          const before = notesInView().map((n) => n.id);
          if (ids.join() === before.join()) return;
          try { await api('POST', '/api/notes/reorder', { ids }); } catch (e) { toast(e.message, true); }
          refreshTree();
        },
      });
    }
  }

  function noteItem(n, isTrash) {
    const isPad = n.kind === 'pad';
    const title = isPad ? '速记' : (n.title || '无标题');
    const meta = isTrash ? '删除于 ' + fmtTime(n.deleted_at) : fmtTime(n.updated_at);
    const li = h('li', { class: 'note-item' + (App.noteId === n.id ? ' on' : '') + (App.picked.has(n.id) ? ' picked' : ''), dataset: { id: n.id } },
      App.select ? h('span', { class: 'check' }) : null,
      h('div', { class: 'body' },
        h('div', { class: 't' }, title, n.editor_is_agent && !isTrash ? h('span', { class: 'agent-tag', text: n.editor_name }) : null),
        h('div', { class: 's' }, h('b', { text: meta }), n.snippet || '（空）')));
    li.addEventListener('click', () => {
      if (App.select) {
        if (App.picked.has(n.id)) App.picked.delete(n.id); else App.picked.add(n.id);
        renderList(); return;
      }
      if (isPad) { switchView('pad'); return; }
      if (isTrash) { openTrashNote(n); return; }
      openNote(n.id, true);
    });
    return li;
  }

  async function runSearch() {
    if (!App.search) { App.results = null; renderList(); return; }
    const q = App.search;
    try {
      const r = await api('GET', '/api/search?q=' + encodeURIComponent(q));
      if (q === App.search) { App.results = r.results; renderList(); }
    } catch (e) { toast(e.message, true); }
  }

  async function newNote() {
    if (App.ctl) await App.ctl.flush();
    try {
      const folder = App.folder === 'all' || App.folder === 'trash' ? null : App.folder;
      const n = await api('POST', '/api/notes', { folder_id: folder, title: '', content: '' });
      App.search = ''; App.results = null;
      await loadTree();
      renderFolders(); renderList();
      await openNote(n.id, true);
      const t = $('#editor-pane .title-input'); if (t) t.focus();
    } catch (e) { toast(e.message, true); }
  }

  async function closeNote() {
    if (App.ctl) await App.ctl.flush();
    App.ctl = null; App.noteId = null; store.set('noteId', null);
    renderEditorPane();
  }

  function updateListItem(id, title, content, doc) {
    const li = document.querySelector('.note-item[data-id="' + id + '"]');
    const n = App.tree && App.tree.notes.find((x) => x.id === id);
    const snip = content.replace(TOKEN_RE, (s, key, url) => key || trustedImage(url) ? '[图片]' : s).replace(/\s+/g, ' ').trim().slice(0, App.rules.snippet_chars);
    if (n) { n.title = title; n.snippet = snip; if (doc) { n.editor_is_agent = doc.editor_is_agent; n.editor_name = doc.editor_name; } }
    if (!li) return;
    const t = li.querySelector('.t'); if (t && t.firstChild) t.firstChild.textContent = title || '无标题';
    if (t && doc) {
      const tag = t.querySelector('.agent-tag');
      if (tag) tag.remove();
      if (doc.editor_is_agent) t.append(h('span', { class: 'agent-tag', text: doc.editor_name }));
    }
    const s = li.querySelector('.s'); if (s && s.lastChild && s.lastChild.nodeType === 3) s.lastChild.textContent = snip || '（空）';
  }

  function renderEditorPane() {
    const pane = $('#editor-pane');
    if (!pane) return null;
    pane.textContent = '';
    if (!App.noteId) {
      pane.append(h('div', { class: 'placeholder-pane', text: App.folder === 'trash' ? '选择一份已删除的笔记查看' : '选择或新建一份笔记' }));
      return null;
    }
    const status = h('div', { class: 'status' });
    const conflict = h('div', { class: 'conflict', hidden: true });
    const title = h('input', { class: 'title-input', type: 'text', placeholder: '标题', maxlength: App.rules.title_chars });
    const richEl = h('div');
    const rich = new Rich(richEl, { placeholder: '正文…可以直接粘贴图片' });
    title.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); richEl.focus(); } });
    const ctl = new DocCtl({ rich, title, status, conflict, onMeta: (r, b) => updateListItem(r.id, b.title != null ? b.title : r.title, b.content || '', r) });
    const id = App.noteId;
    const bar = h('div', { class: 'editor-bar' },
      h('button', { class: 'icon-btn back-btn', text: '‹ 返回', onclick: async () => { await ctl.flush(); history.length > 1 && window.innerWidth <= 820 && history.state && history.state.pane === 'editor' ? history.back() : setPane('list'); } }),
      status, h('div', { class: 'spacer' }),
      h('button', { class: 'icon-btn', text: '图片', onclick: () => pickImages(rich) }),
      h('button', { class: 'icon-btn', text: '历史', onclick: () => openHistory(ctl) }),
      h('button', { class: 'icon-btn on', text: '分享', onclick: () => openShare([id]) }));
    const more = h('button', { class: 'icon-btn', text: '⋯' });
    more.addEventListener('click', () => menu(more, [
      { label: '发送给 Agent…', action: async () => { await ctl.flush(); openSendDialog({ id, title: title.value, owner: { id: 'me', kind: 'user' } }); } },
      { label: '移动到文件夹…', action: () => moveDialog([id]) },
      { label: '立即备份当前内容', action: async () => { await ctl.flush(); const r = await api('POST', '/api/docs/' + id + '/snapshot', { reason: '手动备份' }); toast(r.snapshot_id ? '已备份' : '内容与最近的备份相同'); } },
      '-',
      { label: '删除笔记', danger: true, action: () => trashNotes([id]) },
    ]));
    bar.append(more);
    pane.append(h('div', { class: 'editor-wrap' }, bar,
      h('div', { class: 'editor-scroll' }, h('div', { class: 'editor-inner' }, conflict, title, richEl))));
    App.ctl = ctl;
    return ctl;
  }

  async function openNote(id, user) {
    if (App.ctl && App.ctl.id !== id) await App.ctl.flush();
    App.noteId = id; store.set('noteId', id);
    document.querySelectorAll('.note-item.on').forEach((el) => el.classList.remove('on'));
    const li = document.querySelector('.note-item[data-id="' + id + '"]'); if (li) li.classList.add('on');
    const ctl = renderEditorPane();
    if (user) setPane('editor', true);
    try { await ctl.open(id); } catch (e) { toast(e.message, true); }
  }

  async function moveNotes(ids, folderId) {
    try {
      await api('POST', '/api/notes/move', { ids, folder_id: folderId });
      toast('已移动到「' + (folderId ? folderName(folderId) : '全部笔记（不在文件夹中）') + '」');
      App.picked.clear(); App.select = false;
      await refreshTree();
    } catch (e) { toast(e.message, true); }
  }

  function folderPicker(onPick, disabled, rootLabel) {
    const box = h('div', { class: 'move-tree' });
    box.append(h('button', { text: rootLabel, onclick: () => onPick(null) }));
    const walk = (pid, depth) => {
      for (const f of childrenOf(pid)) {
        const b = h('button', { text: '▸ ' + f.name, disabled: disabled && disabled.includes(f.id), onclick: () => onPick(f.id) });
        b.style.paddingLeft = (10 + (depth + 1) * 16) + 'px';
        box.append(b); walk(f.id, depth + 1);
      }
    };
    walk(null, 0);
    return box;
  }
  function moveDialog(ids) {
    const m = modal('移动 ' + ids.length + ' 份笔记到', folderPicker((fid) => { m.close(); moveNotes(ids, fid); }, null, '不放入文件夹'));
  }
  function moveFolderDialog(f) {
    const m = modal('把「' + f.name + '」移动到', folderPicker(async (pid) => {
      m.close();
      try { await api('PATCH', '/api/folders/' + f.id, { parent_id: pid }); await refreshTree(); } catch (e) { toast(e.message, true); }
    }, descendants(f.id), '顶层'));
  }

  async function trashNotes(ids) {
    const ok = await confirmBox('删除笔记', '把 ' + ids.length + ' 份笔记移到「最近删除」？' + App.rules.trash_days + ' 天内可以恢复。', '删除', true);
    if (!ok) return;
    try {
      if (App.ctl && ids.includes(App.ctl.id)) { await App.ctl.flush(); App.ctl = null; App.noteId = null; store.set('noteId', null); renderEditorPane(); setPane('list'); }
      await api('POST', '/api/notes/trash', { ids });
      App.picked.clear(); App.select = false;
      await refreshTree(); toast('已移到最近删除');
    } catch (e) { toast(e.message, true); }
  }

  async function loadTrash() {
    try { App.trash = (await api('GET', '/api/trash')).notes; } catch (e) { App.trash = []; toast(e.message, true); }
    renderList();
  }
  async function openTrashNote(n) {
    const pane = $('#editor-pane');
    pane.textContent = '';
    App.noteId = null;
    const doc = await api('GET', '/api/docs/' + n.id);
    const richEl = h('div');
    const rich = new Rich(richEl, { readOnly: true });
    rich.setText(doc.content);
    pane.append(h('div', { class: 'editor-wrap' },
      h('div', { class: 'editor-bar' },
        h('button', { class: 'icon-btn back-btn', text: '‹ 返回', onclick: () => setPane('list') }),
        h('div', { class: 'status', text: '删除于 ' + fmtTime(doc.deleted_at) }), h('div', { class: 'spacer' }),
        h('button', { class: 'btn', text: '恢复', onclick: async () => { await api('POST', '/api/trash/restore', { ids: [n.id] }); toast('已恢复'); await refreshTree(); loadTrash(); pane.textContent = ''; setPane('list'); } }),
        h('button', { class: 'btn btn-danger', text: '永久删除', onclick: async () => {
          if (!await confirmBox('永久删除', '永久删除这份笔记和它的全部历史备份，不能撤销。', '永久删除', true)) return;
          await api('POST', '/api/trash/purge', { ids: [n.id] }); toast('已永久删除'); await refreshTree(); loadTrash(); pane.textContent = ''; setPane('list');
        } })),
      h('div', { class: 'editor-scroll' }, h('div', { class: 'editor-inner' },
        h('div', { class: 'readonly-note', text: '这份笔记在「最近删除」中，只能查看。恢复后可以继续编辑。' }),
        h('div', { class: 'title-input', text: doc.title || '无标题' }), richEl))));
    setPane('editor', true);
  }
  async function emptyTrash() {
    if (!App.trash || !App.trash.length) return;
    if (!await confirmBox('清空最近删除', '永久删除这里的 ' + App.trash.length + ' 份笔记和它们的历史备份，不能撤销。', '清空', true)) return;
    try { await api('POST', '/api/trash/purge', { all: true }); toast('已清空'); await refreshTree(); loadTrash(); $('#editor-pane').textContent = ''; } catch (e) { toast(e.message, true); }
  }

  // ------------------------------------------------------------ todos
  const Todo = { data: null, sig: '', editing: false, dragging: false, sortable: null, byDate: store.get('todoByDate', false) };
  const typing = (e) => e.isComposing || e.keyCode === 229;
  const WD = '日一二三四五六';
  function repeatPresets() {
    const options = [['', '不重复'], ['FREQ=DAILY;INTERVAL=1', '每天']];
    if (App.workdays.length) options.push(['FREQ=WEEKLY;INTERVAL=1;BYDAY=' + App.workdays.join(','), '工作日']);
    options.push(['FREQ=WEEKLY;INTERVAL=1', '每周']);
    if (App.rules.repeat_interval >= 2) options.push(['FREQ=WEEKLY;INTERVAL=2', '每两周']);
    options.push(['FREQ=MONTHLY;INTERVAL=1', '每月'], ['FREQ=YEARLY;INTERVAL=1', '每年'], ['custom', '自定义…']);
    return options;
  }
  function timedAlerts() {
    return [[null, '不提醒'], [0, '到时提醒'], ...App.timedAlerts.map(n => [n, '提前 ' +
      (n % 1440 === 0 ? (n / 1440) + ' 天' : n % 60 === 0 ? (n / 60) + ' 小时' : n + ' 分钟')])];
  }
  function dayAlerts() {
    const t = App.alldayTime;
    return [[null, '不提醒'], [0, '当天 ' + t + ' 提醒'], ...App.dayAlerts.map(n => [n * 1440, '提前 ' + n + ' 天 ' + t])];
  }
  function dayDiff(dateStr) {
    return (Date.parse(dateStr) - Date.parse(dayOf(siteParts()))) / 86400000;
  }
  function dateLabel(dateStr) {
    const [y, m, d] = dateStr.split('-').map(Number);
    const diff = dayDiff(dateStr);
    if (diff === 0) return '今天';
    if (diff === 1) return '明天';
    if (diff === 2) return '后天';
    if (diff === -1) return '昨天';
    if (diff > 2 && diff < 7) return '周' + WD[new Date(dateStr).getUTCDay()];
    return (y === Number(siteParts().year) ? '' : y + '年') + m + '月' + d + '日';
  }
  function dueLabel(t) { return t.due_date ? dateLabel(t.due_date) + (t.due_time ? ' ' + t.due_time : '') : ''; }
  function alertLabel(t) {
    if (!t.due_date || t.alert_minutes == null) return '';
    const list = t.due_time ? timedAlerts() : dayAlerts();
    const hit = list.find(([v]) => v === t.alert_minutes);
    return hit ? hit[1] : '提前 ' + t.alert_minutes + ' 分钟';
  }

  function setTodoBadge(n) {
    App.todoOpen = n;
    const b = $('.tabs .badge'); if (b) b.textContent = n ? String(n) : '';
  }

  // Date / time / repeat / reminder controls, shared by the add panel and the editor.
  function scheduleFields(init) {
    const v = Object.assign({ due_date: null, due_time: null, rrule: null, alert_minutes: null }, init || {});
    const date = h('input', { type: 'date', value: v.due_date || '', 'aria-label': '日期' });
    const tm = h('input', { type: 'time', value: v.due_time || '', 'aria-label': '时间（留空为全天）' });
    const repeats = repeatPresets();
    const rep = h('select', { 'aria-label': '重复' });
    const alert = h('select', { 'aria-label': '提醒' });
    const cust = h('div', { class: 'sched-custom' });
    const n = h('input', { type: 'number', min: '1', max: App.rules.repeat_interval, value: '1', 'aria-label': '间隔' });
    const unit = h('select', { 'aria-label': '单位' }, ...[['DAILY', '天'], ['WEEKLY', '周'], ['MONTHLY', '个月'], ['YEARLY', '年']].map(([k, l]) => h('option', { value: k, text: l })));
    const days = WD.split('').map((c, i) => h('label', { class: 'wd' }, h('input', { type: 'checkbox', value: ['SU', 'MO', 'TU', 'WE', 'TH', 'FR', 'SA'][i] }), c));
    const daysBox = h('span', { class: 'wds' }, ...days.slice(1), days[0]);
    cust.append('每', n, unit, daysBox);
    let custom = null; // rrule text that matches no preset
    const fillRepeat = (rr) => {
      rep.textContent = '';
      const preset = repeats.some(([k]) => k === (rr || ''));
      custom = preset ? null : rr;
      for (const [k, l] of repeats) rep.append(h('option', { value: k, text: l }));
      if (custom) {
        rep.insertBefore(h('option', { value: '__cur', text: '当前：' + (init && init.repeat_label || custom) }), rep.options[repeats.length - 1]);
        rep.value = '__cur';
      } else rep.value = rr || '';
    };
    const defaultAlert = () => {
      const amount = tm.value ? App.rules.timed_default : App.rules.day_default * 1440;
      return amount < 0 ? null : amount;
    };
    const fillAlert = (val) => {
      alert.textContent = '';
      const list = tm.value ? timedAlerts() : dayAlerts();
      const opts = list.filter(([x]) => x == null || x <= App.rules.max_alert);
      if (val != null && !opts.some(([x]) => x === val)) opts.push([val, '提前 ' + val + ' 分钟']);
      for (const [x, l] of opts) alert.append(h('option', { value: x == null ? '' : String(x), text: l }));
      alert.value = val == null ? '' : String(val);
    };
    const sync = () => {
      const has = !!date.value;
      tm.disabled = rep.disabled = alert.disabled = !has;
      cust.hidden = rep.value !== 'custom' || !has;
      daysBox.hidden = unit.value !== 'WEEKLY';
      clear.hidden = !has;
    };
    v._alertTouched = !!v.due_date;
    const clear = h('button', { class: 'icon-btn', type: 'button', text: '清除', onclick: () => {
      date.value = ''; tm.value = ''; v._alertTouched = false; fillRepeat(null); fillAlert(null); sync();
    } });
    const quick = (off) => h('button', { class: 'btn chip-btn', type: 'button',
      text: ['今天', '明天', '后天'][off] || off + ' 天后', onclick: () => {
        if (!date.value) fillAlert(defaultAlert());
        date.value = shiftedDay(dayOf(siteParts()), off);
        sync();
      } });
    date.addEventListener('change', () => {
      if (!date.value) v._alertTouched = false;
      if (!v._alertTouched) fillAlert(date.value ? defaultAlert() : null);
      sync();
    });
    tm.addEventListener('change', () => {
      const cur = alert.value === '' ? null : Number(alert.value);
      fillAlert(v._alertTouched ? cur : defaultAlert()); sync();
    });
    alert.addEventListener('change', () => { v._alertTouched = true; });
    rep.addEventListener('change', () => {
      if (rep.value === 'custom' && date.value) {
        const wd = new Date(date.value).getUTCDay();
        days.forEach((d, i) => { d.firstChild.checked = i === wd; });
      }
      sync();
    });
    unit.addEventListener('change', sync);
    fillRepeat(v.rrule); fillAlert(v.alert_minutes);
    const el = h('div', { class: 'sched' },
      h('div', { class: 'sched-row' }, ...App.quickDays.map(quick), date, tm, clear, h('small', { class: 'muted', text: App.timezone })),
      h('div', { class: 'sched-row' }, h('span', { class: 'sched-lab', text: '重复' }), rep, h('span', { class: 'sched-lab', text: '提醒' }), alert),
      cust);
    sync();
    return {
      el,
      get() {
        if (!date.value) return { due_date: null };
        let rrule = rep.value;
        if (rrule === '__cur') rrule = custom;
        else if (rrule === 'custom') {
          if (!n.value || !n.checkValidity()) {
            toast('重复间隔应为 1 到 ' + App.rules.repeat_interval + ' 的整数', true);
            n.focus();
            return null;
          }
          rrule = 'FREQ=' + unit.value + ';INTERVAL=' + n.valueAsNumber;
          const sel = days.filter((d) => d.firstChild.checked).map((d) => d.firstChild.value);
          if (unit.value === 'WEEKLY' && sel.length) rrule += ';BYDAY=' + sel.join(',');
        }
        return { due_date: date.value, due_time: tm.value || null, rrule: rrule || null, alert_minutes: alert.value === '' ? null : Number(alert.value) };
      },
      reset() { date.value = ''; tm.value = ''; v._alertTouched = false; fillRepeat(null); fillAlert(null); sync(); },
      hasDate() { return !!date.value; },
    };
  }

  function renderTodos() {
    const main = $('#main');
    main.textContent = '';
    App.ctl = null;
    Todo.data = null; Todo.sig = ''; Todo.editing = false;
    const input = h('input', { class: 'todo-input', type: 'text', placeholder: '添加待办，回车保存', maxlength: App.rules.todo_chars, enterkeyhint: 'done' });
    const sched = scheduleFields();
    const opts = h('div', { class: 'todo-opts', hidden: true }, sched.el);
    const optBtn = h('button', { class: 'btn todo-opt-btn', type: 'button', title: '日期、时间、重复', 'aria-label': '日期、时间、重复', text: '日期' });
    optBtn.addEventListener('click', () => { opts.hidden = !opts.hidden; optBtn.classList.toggle('on', !opts.hidden); });
    const add = async () => {
      const text = input.value.trim();
      if (!text) return;
      const values = opts.hidden ? {} : sched.get();
      if (!values) return;
      const body = Object.assign({ title: text }, values);
      input.value = '';
      try {
        await api('POST', '/api/todos', body);
        sched.reset(); opts.hidden = true; optBtn.classList.remove('on');
        await loadTodos(true);
      } catch (e) { if (!input.value) input.value = text; toast(e.message, true); }
    };
    input.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !typing(e)) { e.preventDefault(); add(); } });
    const sortBtn = h('button', { class: 'icon-btn' + (Todo.byDate ? ' on' : ''), text: '按日期', title: '按日期排列待办（关闭后恢复手动顺序）' });
    sortBtn.addEventListener('click', () => {
      Todo.byDate = !Todo.byDate; store.set('todoByDate', Todo.byDate);
      sortBtn.classList.toggle('on', Todo.byDate); renderTodoLists();
    });
    const bar = h('div', { class: 'editor-bar' }, h('div', { class: 'status', text: '载入中…' }), h('div', { class: 'spacer' }),
      sortBtn,
      h('button', { class: 'icon-btn', text: '日历', title: '订阅到 Apple 日历等', onclick: openCalendarFeed }),
      h('button', { class: 'icon-btn', text: '已归档', title: '已归档和最近删除的待办', onclick: openTodoArchive }),
      h('button', { class: 'icon-btn on', text: '分享给 Agent', onclick: () => openShare(['todos']) }));
    main.append(h('div', { class: 'editor-wrap todo-view' }, bar,
      h('div', { class: 'editor-scroll' }, h('div', { class: 'todo-inner' },
        h('div', { class: 'todo-add' }, input, optBtn, h('button', { class: 'btn btn-primary', text: '添加', onclick: add })),
        opts,
        h('div', { id: 'todo-lists' })))));
    loadTodos(true).then(() => { if (window.innerWidth > 820) input.focus(); });
  }

  async function loadTodos(force) {
    if (!$('#todo-lists')) return;
    let d;
    try { d = await api('GET', '/api/todos'); } catch (e) { if (force) toast('载入失败：' + e.message, true); return; }
    setTodoBadge(d.open_count);
    if (!force && d.unchanged && Todo.data) return;
    delete d.now;
    const sig = JSON.stringify(d);
    if (!force && sig === Todo.sig) return;
    if (!force && (Todo.editing || Todo.dragging)) return; // picked up on the next poll
    Todo.sig = sig; Todo.data = d;
    renderTodoLists();
  }

  function dateBucket(t) {
    if (!t.due_date) return ['none', '无日期'];
    if (t.overdue) return ['over', '已过期'];
    const diff = dayDiff(t.due_date);
    if (diff <= 0) return ['today', '今天'];
    if (diff === 1) return ['tomorrow', '明天'];
    if (diff < App.rules.upcoming_days) return ['week', '未来 ' + App.rules.upcoming_days + ' 天'];
    return ['later', '以后'];
  }

  function renderTodoLists() {
    const box = $('#todo-lists');
    if (!box || !Todo.data) return;
    const d = Todo.data;
    if (Todo.sortable) { Todo.sortable.destroy(); Todo.sortable = null; }
    Todo.editing = false;
    box.textContent = '';
    let open = d.items.filter((t) => !t.done);
    const done = d.items.filter((t) => t.done);
    const st = $('.todo-view .status');
    if (st) st.textContent = open.length ? open.length + ' 项待办' + (d.needs_review_count ? ' · ' + d.needs_review_count + ' 项待确认' : '') : '没有待办';
    let ul = null;
    if (!open.length) box.append(h('div', { class: 'empty', text: done.length ? '待办都完成了。' : '还没有待办。\n在上面输入一条，回车保存。' }));
    else if (Todo.byDate) {
      const key = (t) => t.due_at ? t.due_at : '9999';
      open = open.slice().sort((a, b) => key(a) < key(b) ? -1 : key(a) > key(b) ? 1 : a.position - b.position);
      let cur = null, list = null;
      for (const t of open) {
        const [k, label] = dateBucket(t);
        if (k !== cur) {
          cur = k;
          box.append(h('div', { class: 'todo-sec' + (k === 'over' ? ' over' : ''), text: label }));
          list = h('ul', { class: 'todo-list by-date' });
          box.append(list);
        }
        list.append(todoItem(t));
      }
    } else {
      ul = h('ul', { class: 'todo-list' }, open.map(todoItem));
      box.append(ul);
    }
    if (done.length) {
      box.append(
        h('div', { class: 'todo-sec' }, h('span', { text: '已完成 ' + done.length }), h('div', { class: 'spacer' }),
          h('button', { class: 'btn', text: '全部归档', onclick: archiveDoneTodos })),
        h('ul', { class: 'todo-list' }, done.map(todoItem)));
    }
    if (d.archived_count || d.deleted_count) {
      box.append(h('button', { class: 'todo-more', onclick: openTodoArchive,
        text: '已归档 ' + d.archived_count + (d.deleted_count ? ' · 最近删除 ' + d.deleted_count : '') + ' ›' }));
    }
    if (ul && open.length > 1 && window.Sortable) {
      Todo.sortable = window.Sortable.create(ul, {
        handle: '.grip', animation: 150, forceFallback: true, fallbackOnBody: true, fallbackTolerance: 3,
        onStart: () => { Todo.dragging = true; },
        onEnd: async () => {
          Todo.dragging = false;
          const ids = [...ul.children].map((li) => li.dataset.id);
          if (ids.join() === open.map((t) => t.id).join()) return;
          try { await api('POST', '/api/todos/reorder', { ids }); } catch (e) { toast(e.message, true); }
          loadTodos(true);
        },
      });
    }
  }

  function todoItem(t) {
    const text = h('div', { class: 'todo-text', text: t.title, title: '点按修改' });
    const chips = [];
    if (t.due_date) {
      const cls = t.done ? '' : t.overdue ? ' over' : dayDiff(t.due_date) === 0 ? ' today' : '';
      chips.push(h('span', { class: 'chip' + cls, text: dueLabel(t), title: dueLabel(t) + ' · ' + (alertLabel(t) || '不提醒') }));
    }
    if (t.repeat_label && !t.done) chips.push(h('span', { class: 'chip', text: '↻ ' + t.repeat_label }));
    if (t.needs_review && !t.done) chips.push(h('span', { class: 'chip review', text: '待确认', title: '待确认' + (t.review_note ? '：' + t.review_note : '') }));
    const meta = [];
    if (t.done && t.done_at) meta.push('完成于 ' + fmtTime(t.done_at));
    if (t.editor_is_agent) meta.push(t.editor_name);
    const chipRow = chips.length || meta.length ? h('div', { class: 'todo-chips' }, chips, meta.length ? h('span', { class: 'todo-meta', text: meta.join(' · ') }) : null) : null;
    if (chipRow) chipRow.addEventListener('click', (e) => { if (e.target.classList.contains('chip')) openTodoEditor(t); });
    const notes = t.notes ? h('div', { class: 'todo-notes', text: t.notes.split('\n')[0] }) : null;
    if (notes) notes.addEventListener('click', () => openTodoEditor(t));
    const draggable = !t.done && !Todo.byDate;
    const li = h('li', { class: 'todo' + (t.done ? ' is-done' : ''), dataset: { id: t.id } },
      draggable ? h('span', { class: 'grip', title: '拖动排序', 'aria-hidden': 'true' }) : null,
      h('button', { class: 'todo-check', title: t.done ? '标记为未完成' : '完成', 'aria-label': t.done ? '标记为未完成' : '完成',
        onclick: () => completeTodo(t) }),
      h('div', { class: 'todo-body' }, text, notes, chipRow),
      h('div', { class: 'todo-acts' },
        h('button', { class: 'icon-btn', text: '编辑', onclick: () => openTodoEditor(t) }),
        t.done ? h('button', { class: 'icon-btn', text: '归档', onclick: () => patchTodo(t.id, { archived: true }) }) : null,
        h('button', { class: 'icon-btn del', text: '删除', onclick: () => deleteTodo(t.id) })));
    text.addEventListener('click', () => editTodo(t, text));
    return li;
  }

  function editTodo(t, textEl) {
    if (Todo.editing) return;
    Todo.editing = true;
    const inp = h('input', { class: 'todo-edit', type: 'text', value: t.title, maxlength: App.rules.todo_chars, enterkeyhint: 'done' });
    textEl.replaceWith(inp);
    inp.focus();
    inp.setSelectionRange(inp.value.length, inp.value.length);
    let ended = false;
    const finish = async (save) => {
      if (ended) return;
      ended = true;
      const v = inp.value.trim();
      if (save && v && v !== t.title) {
        try { await api('PATCH', '/api/todos/' + t.id, { title: v, version: t.version }); } catch (e) { conflictToast(e); }
      }
      Todo.editing = false;
      loadTodos(true);
    };
    inp.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !typing(e)) { e.preventDefault(); finish(true); }
      else if (e.key === 'Escape') finish(false);
    });
    inp.addEventListener('blur', () => finish(true));
  }

  function conflictToast(e) {
    if (e.status === 409 && e.data && e.data.item) toast('这条待办刚被「' + (e.data.item.editor_name || '其他人') + '」改过，已载入最新内容，请再改一次', true);
    else toast(e.message, true);
  }

  async function completeTodo(t) {
    try {
      const r = await api('PATCH', '/api/todos/' + t.id, { done: !t.done });
      if (r.completed_occurrence) toast('已完成这一次，下次：' + dueLabel(r));
    } catch (e) { toast(e.message, true); }
    await loadTodos(true);
  }
  async function patchTodo(id, body) {
    try { await api('PATCH', '/api/todos/' + id, body); } catch (e) { toast(e.message, true); }
    await loadTodos(true);
  }
  async function deleteTodo(id) {
    try { await api('DELETE', '/api/todos/' + id); toast('已删除，' + App.rules.trash_days + ' 天内可在「已归档 › 最近删除」恢复'); } catch (e) { toast(e.message, true); }
    await loadTodos(true);
  }
  async function archiveDoneTodos() {
    try { const r = await api('POST', '/api/todos/archive-done'); toast('已归档 ' + r.archived + ' 项'); } catch (e) { toast(e.message, true); }
    await loadTodos(true);
  }

  const ACTION_LABEL = { create: '新建', update: '修改', complete: '完成', repeat: '完成一次', occurrence: '完成记录', reopen: '取消完成',
    archive: '归档', delete: '删除', restore: '恢复', revert: '撤销', migrate: '拆出日期' };
  const FIELD_LABEL = { title: '标题', notes: '备注', due_date: '日期', due_time: '时间', rrule: '重复', alert_minutes: '提醒',
    needs_review: '待确认', review_note: '待确认说明', external_ids: '外部关联', source: '来源', source_text: '原话',
    done_at: '完成', archived_at: '归档', deleted_at: '删除', series_id: '所属重复事项' };

  function openTodoEditor(t) {
    const title = h('input', { type: 'text', value: t.title, maxlength: App.rules.todo_chars });
    const notes = h('textarea', { class: 'todo-notes-input', rows: '3', placeholder: '备注（可选）', maxlength: App.rules.notes_chars, value: t.notes || '' });
    const sched = scheduleFields(t);
    const review = h('input', { type: 'checkbox' }); review.checked = !!t.needs_review;
    const src = [];
    if (t.source && (t.source !== 'web' || App.sourceLabels.has('web'))) src.push('来源：' + (App.sourceLabels.get(t.source) || t.source));
    if (t.created_by) src.push('由 ' + t.created_by + ' 创建于 ' + fmtTime(t.created_at));
    const hist = h('div', { class: 'todo-hist', hidden: true });
    const body = h('div', { class: 'todo-form' },
      h('label', { text: '标题' }), title,
      h('label', { text: '备注' }), notes,
      h('label', { text: '日期与提醒' }), sched.el,
      t.needs_review || t.review_note ? h('div', { class: 'review-box' },
        h('label', { class: 'check-line' }, review, '待确认'),
        t.review_note ? h('div', { class: 'hint', text: t.review_note }) : null) : null,
      t.source_text ? h('div', { class: 'hint src', text: '原话：“' + t.source_text + '”' }) : null,
      src.length ? h('div', { class: 'hint', text: src.join(' · ') }) : null,
      hist);
    const loadHist = async () => {
      hist.textContent = '载入中…';
      let r;
      try { r = await api('GET', '/api/todos/' + t.id + '/history'); } catch (e) { hist.textContent = '载入失败：' + e.message; return; }
      hist.textContent = '';
      if (!r.items.length) { hist.append(h('div', { class: 'hint', text: '没有修改记录。' })); return; }
      hist.append(h('div', { class: 'todo-hist-head', text: '修改记录' }));
      const latest = r.items[0].version_after;
      for (const e of r.items) {
        const fields = Object.keys(e.changes).map((k) => FIELD_LABEL[k] || k).join('、');
        // only the newest change can be undone without overwriting later edits
        const canUndo = e.version_after === latest && !['revert', 'occurrence', 'create'].includes(e.action);
        hist.append(h('div', { class: 'todo-hist-row' },
          h('div', { class: 'grow' }, h('div', { text: fmtTime(e.at) + ' · ' + (e.editor_name || '') + ' ' + (ACTION_LABEL[e.action] || e.action) }),
            fields && e.action !== 'create' ? h('div', { class: 'hint', text: fields }) : null),
          canUndo ? h('button', { class: 'btn', text: '撤销', onclick: async () => {
            try {
              const rv = await api('POST', '/api/todos/revert', { group_id: e.group_id });
              const bad = rv.results.filter((x) => !x.ok);
              toast(bad.length ? bad[0].error : '已撤销', !!bad.length);
            } catch (err) { toast(err.message, true); }
            m.close(); loadTodos(true);
          } }) : null));
      }
    };
    const save = async () => {
      const v = title.value.trim();
      if (!v) { toast('标题不能为空', true); return; }
      const s = sched.get();
      if (!s) return;
      const patch = { version: t.version };
      if (v !== t.title) patch.title = v;
      if (notes.value.trim() !== (t.notes || '')) patch.notes = notes.value;
      if (s.due_date !== t.due_date) patch.due_date = s.due_date;
      if (s.due_date) {
        if (s.due_time !== t.due_time) patch.due_time = s.due_time;
        if ((s.rrule || null) !== (t.rrule || null)) patch.rrule = s.rrule;
        if (s.alert_minutes !== t.alert_minutes) patch.alert_minutes = s.alert_minutes;
      }
      if (review.checked !== !!t.needs_review) patch.needs_review = review.checked;
      if (Object.keys(patch).length === 1) { m.close(); return; }
      try {
        await api('PATCH', '/api/todos/' + t.id, patch);
        m.close(); loadTodos(true);
      } catch (e) {
        conflictToast(e);
        if (e.status === 409 && e.data && e.data.item) { m.close(); loadTodos(true); openTodoEditor(e.data.item); }
      }
    };
    title.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !typing(e)) { e.preventDefault(); save(); } });
    const m = modal('编辑待办', body, [
      h('button', { class: 'btn', text: '修改记录', onclick: () => { hist.hidden = !hist.hidden; if (!hist.hidden) loadHist(); } }),
      h('div', { class: 'spacer' }),
      h('button', { class: 'btn', text: '取消', onclick: () => m.close() }),
      h('button', { class: 'btn btn-primary', text: '保存', onclick: save }),
    ]);
  }

  async function openCalendarFeed() {
    const body = h('div');
    const m = modal('订阅到日历', body);
    const render = (info) => {
      body.textContent = '';
      body.append(h('div', { class: 'hint', text: '把有日期的待办以只读日历的形式订阅到 Apple 日历（iPhone、iPad、Mac）或其他支持订阅的日历；包含提醒和重复。日历里的改动不会同步回记事本。' }));
      if (!info.enabled) {
        body.append(h('div', { class: 'cal-actions' }, h('button', { class: 'btn btn-primary', text: '生成订阅地址', onclick: () => act('POST') })));
        return;
      }
      const url = h('input', { type: 'text', readonly: true, value: info.url });
      url.addEventListener('focus', () => url.select());
      body.append(
        h('div', { class: 'cal-url' }, url),
        h('div', { class: 'cal-actions' },
          h('button', { class: 'btn btn-primary', text: '复制地址', onclick: async () => toast(await copyText(info.url) ? '已复制' : '请手动复制', false) }),
          h('a', { class: 'btn', href: info.webcal, text: '在本机日历中打开' })),
        h('div', { class: 'hint', text: 'iPhone：设置 › 日历 › 账户 › 添加账户 › 其他 › 添加已订阅的日历，粘贴地址。Mac：日历 › 文件 › 新建日历订阅。' }),
        h('div', { class: 'hint', text: '地址就是访问凭证，请不要公开。泄露后点「重置地址」，旧地址立即失效。' }),
        h('div', { class: 'cal-actions' },
          h('button', { class: 'btn', text: '重置地址', onclick: async () => { if (await confirmBox('重置订阅地址', '旧地址会立即失效，已订阅的设备需要用新地址重新订阅。', '重置')) act('POST'); } }),
          h('button', { class: 'btn btn-danger', text: '停用订阅', onclick: async () => { if (await confirmBox('停用日历订阅', '订阅地址会失效，已订阅的日历将不再更新。', '停用', true)) act('DELETE'); } })));
    };
    const act = async (method) => {
      try { render(await api(method, '/api/todos/calendar')); } catch (e) { toast(e.message, true); }
    };
    try { render(await api('GET', '/api/todos/calendar')); } catch (e) { body.textContent = '载入失败：' + e.message; }
    return m;
  }

  function openTodoArchive() {
    let tab = 'archived';
    const tabs = h('div', { class: 'tabs' });
    const headEnd = h('div', { class: 'arch-head-end' });
    const body = h('div');
    modal('已归档的待办', h('div', {}, h('div', { class: 'arch-head' }, tabs, headEnd), body));
    const act = async (method, path, payload) => {
      try { await api(method, path, payload); } catch (e) { toast(e.message, true); }
      load(); loadTodos(true);
    };
    const purge = async (payload, title, text) => {
      if (!await confirmBox(title, text, title === '清空最近删除' ? '清空' : '永久删除', true)) return;
      act('POST', '/api/todos/deleted/purge', payload);
    };
    const load = async () => {
      tabs.textContent = '';
      headEnd.textContent = '';
      for (const [k, label] of [['archived', '已归档'], ['deleted', '最近删除']]) {
        tabs.append(h('button', { class: tab === k ? 'on' : '', text: label, onclick: () => { tab = k; load(); } }));
      }
      let r;
      try { r = await api('GET', '/api/todos/' + tab); } catch (e) { body.textContent = '载入失败：' + e.message; return; }
      body.textContent = '';
      if (tab === 'deleted' && r.items.length) {
        headEnd.append(h('button', { class: 'btn btn-danger', text: '清空', onclick: () => purge({ all: true }, '清空最近删除',
          '永久删除这里的 ' + r.items.length + ' 条待办和它们的修改记录，不能撤销。') }));
      }
      if (!r.items.length) {
        body.append(h('div', { class: 'empty', text: tab === 'archived' ? '没有已归档的待办。' : '没有删除的待办。\n删除的待办在这里保留 ' + App.rules.trash_days + ' 天。' }));
        return;
      }
      body.append(h('ul', { class: 'todo-list arch' }, r.items.map((t) => h('li', { class: 'todo is-done' },
        h('div', { class: 'todo-body' }, h('div', { class: 'todo-text', text: t.title }),
          h('div', { class: 'todo-meta', text: (t.due_date ? dueLabel(t) + ' · ' : '') + (tab === 'archived'
            ? '完成于 ' + fmtTime(t.done_at) + ' · 归档于 ' + fmtTime(t.archived_at)
            : '删除于 ' + fmtTime(t.deleted_at) + (t.editor_is_agent ? ' · ' + t.editor_name : '')) })),
        h('div', { class: 'todo-acts' }, tab === 'archived'
          ? [h('button', { class: 'btn', text: '移回清单', onclick: () => act('PATCH', '/api/todos/' + t.id, { archived: false }) }),
            h('button', { class: 'btn btn-danger', text: '删除', onclick: () => act('DELETE', '/api/todos/' + t.id) })]
          : [h('button', { class: 'btn', text: '恢复', onclick: () => act('POST', '/api/todos/' + t.id + '/restore') }),
            h('button', { class: 'btn btn-danger', text: '删除', onclick: () => purge({ ids: [t.id] }, '永久删除',
              '永久删除「' + t.title + '」和它的修改记录，不能撤销。') })])))));
    };
    load();
  }

  // ------------------------------------------------------------ agents (notebooks, deliveries, approvals)
  const AG = { list: null, approvalsCount: 0, inboxUnread: 0, approver: '', sel: store.get('agSel', 'approvals'), sec: store.get('agSec', 'notes'),
    approvals: null, inbox: null, inboxTab: 'open', book: null, noteId: null, sendId: null };
  const INTAKE = {
    ask: ['每次询问', '别的 Agent 发来的都先等你批准；你发给它的、你长期授权过的直接收下。'],
    auto: ['自动', '在「每次询问」之外，它参与过的往来里的回复也直接收下；新的话题仍要批准。'],
    open: ['完全允许', '谁发来的都直接收下，不再请示。'],
  };
  const RC_STATUS = { pending: '待批准', accepted: '已接收', declined: '已拒收' };
  const SEND_STATUS = { revoked: '已撤回', expired: '已过期', scheduled: '未开始', active: '' };
  const VIS = { private: '私有', shared: '已共享', public: '公开' };
  const shortName = (p) => p?.name || '?';
  const partyName = (p) => (!p ? '?' : p.kind === 'agent' && p.handle ? p.name + ' @' + p.handle : shortName(p));
  const agentById = (id) => AG.list && AG.list.find((a) => a.id === id);
  function decidedLabel(by) {
    if (!by || by === 'user-inbox' || by === 'everyone') return '';
    if (by === 'from-user') return '你发送的';
    if (by === 'user') return '你批准的';
    if (by.startsWith('grant:')) return '长期授权';
    if (by === 'mode:open') return '完全允许';
    if (by === 'mode:auto') return '往来中的回复';
    if (by.startsWith('relay:')) return 'Agent 转述你的同意';
    if (by.startsWith('approver:')) return '审批 Agent';
    if (by.startsWith('self:')) return 'Agent 自己拒收';
    return '';
  }
  function rcLabel(r) {
    if (r.to && r.to.kind === 'everyone') return r.revoked_at ? '已撤回' : '公开';
    if (r.revoked_at) return '已撤回';
    let t = RC_STATUS[r.status] || r.status;
    const why = decidedLabel(r.decided_by);
    if (r.status !== 'pending' && why) t += ' · ' + why;
    if (r.read_at) t += ' · 已读';
    return t;
  }
  function windowLabel(s) {
    const parts = [];
    if (s.starts_at && s.starts_at > s.created_at + 60) parts.push(fmtTime(s.starts_at) + ' 起');
    parts.push(s.expires_at ? '至 ' + fmtTime(s.expires_at) : '长期');
    return parts.join(' ');
  }
  function grantSource(g) {
    const by = g.created_by || '';
    if (by === 'user') return '你设定的';
    if (by.startsWith('relay:')) return 'Agent 转述你的授权';
    if (by.startsWith('approver:')) return '审批 Agent 记住的';
    if (by.startsWith('request:')) return g.status === 'requested' ? '申请中，等待批准' : (g.decided_by || '').startsWith('approver:') ? '审批 Agent 批准的申请' : '你批准的申请';
    return '';
  }
  function setAgentBadge(n) {
    App.agBadge = n;
    const b = $('.tabs .ag-badge'); if (b) b.textContent = n ? String(n) : '';
  }
  // an agent note open for editing uses App.ctl (autosave, polling, flush on leave); save it before switching away
  function agDropCtl() { const c = App.ctl; App.ctl = null; return c ? c.flush() : Promise.resolve(); }
  const agBack = () => (agDropCtl(), history.state && history.state.pane === 'editor' && window.innerWidth <= 820 ? history.back() : setPane('list'));

  function renderAgents() {
    const main = $('#main');
    main.textContent = '';
    App.ctl = null;
    if (App.pane === 'editor' && !AG.noteId && !AG.sendId) App.pane = 'list';
    main.append(h('div', { class: 'notes-layout agents-layout', 'data-pane': App.pane },
      h('section', { class: 'pane folders-pane', id: 'ag-side' }),
      h('section', { class: 'pane list-pane', id: 'ag-list' }),
      h('section', { class: 'pane editor-pane', id: 'ag-view' })));
    renderAgView();
    refreshAgents(true);
  }
  function renderAgView() {
    const pane = $('#ag-view'); if (!pane) return;
    pane.textContent = '';
    pane.append(h('div', { class: 'placeholder-pane', text: '选择一篇笔记或一封投递查看' }));
    if (AG.noteId) openAgNote(AG.noteId, false); else if (AG.sendId) openInboxItem(AG.sendId, false);
  }
  async function refreshAgents(first) {
    let r;
    try { r = await api('GET', '/api/agents'); } catch (e) { if (first) toast('载入失败：' + e.message, true); return; }
    AG.list = r.agents; AG.approvalsCount = r.approvals; AG.inboxUnread = r.inbox_unread; AG.approver = r.approver;
    setAgentBadge(r.approvals + r.inbox_unread);
    if (!$('#ag-side')) return;
    if (AG.sel !== 'approvals' && AG.sel !== 'inbox' && !agentById(AG.sel)) AG.sel = 'approvals';
    renderAgSide();
    await loadAgList(!first);
  }
  function renderAgSide() {
    const pane = $('#ag-side'); if (!pane) return;
    pane.textContent = '';
    const ul = h('ul', { class: 'folder-tree' });
    const row = (id, ico, name, count, sub, hot) => {
      const li = h('li', { class: 'folder-row' + (AG.sel === id ? ' on' : ''), dataset: { id } },
        h('span', { class: 'ico', text: ico }), h('span', { class: 'name' }, name, sub ? h('small', { class: 'handle', text: sub }) : null),
        h('span', { class: 'count' + (hot && count ? ' hot' : ''), text: count ? String(count) : '' }));
      li.addEventListener('click', () => selectAg(id));
      return li;
    };
    ul.append(row('approvals', '⏳', '待批准', AG.approvalsCount, null, true), row('inbox', '✉', '我的收件箱', AG.inboxUnread, null, true));
    ul.append(h('li', { class: 'folder-sep' }));
    for (const a of AG.list || []) ul.append(row(a.id, a.approver ? '★' : '◆', a.name, a.notes, '@' + a.handle));
    pane.append(
      h('div', { class: 'pane-head' }, h('h2', { text: 'Agent' }), h('button', { class: 'icon-btn', text: '连接', title: 'Agent 连接管理', onclick: openConnections })),
      h('div', { class: 'pane-body' }, ul,
        (AG.list || []).length ? null : h('div', { class: 'hint ag-empty', text: '还没有 Agent 接入。点下面的「添加 Agent」生成接入文案发给它，接入后它会有自己的记事本。' }),
        h('div', { class: 'new-folder' }, h('button', { class: 'btn', text: '＋ 添加 Agent', onclick: () => openShare([], { addAgent: true }) }))));
  }
  function selectAg(id) {
    agDropCtl();
    AG.sel = id; store.set('agSel', id); AG.noteId = null; AG.sendId = null;
    AG.approvals = AG.inbox = AG.book = null;
    renderAgSide(); renderAgList(); renderAgView();
    loadAgList(false);
    setPane('list', true);
  }
  async function loadAgList(quiet) {
    const sel = AG.sel;
    try {
      if (sel === 'approvals') AG.approvals = await api('GET', '/api/approvals');
      else if (sel === 'inbox') AG.inbox = await api('GET', '/api/inbox?status=' + AG.inboxTab);
      else AG.book = await api('GET', '/api/agents/' + sel + '/notebook');
    } catch (e) { if (!quiet) toast(e.message, true); return; }
    if (sel === AG.sel) renderAgList();
  }
  function renderAgList() {
    const pane = $('#ag-list'); if (!pane) return;
    const sc = pane.querySelector('.pane-body'); const keep = sc ? sc.scrollTop : 0;
    pane.textContent = '';
    const back = h('button', { class: 'icon-btn back-btn', text: '‹ Agent', onclick: () => setPane('folders') });
    const body = h('div', { class: 'pane-body' });
    if (AG.sel === 'approvals') renderApprovals(pane, back, body);
    else if (AG.sel === 'inbox') renderMyInbox(pane, back, body);
    else renderBook(pane, back, body);
    pane.append(body);
    body.scrollTop = keep;
  }
  function chips(...xs) { return h('div', { class: 'todo-chips' }, xs.filter(Boolean).map((x) => (typeof x === 'string' ? h('span', { class: 'chip', text: x }) : x))); }

  function renderApprovals(pane, back, body) {
    pane.append(h('div', { class: 'pane-head' }, back, h('h2', { text: '待批准' }),
      h('button', { class: 'icon-btn', text: '代审设置', onclick: openApproverSettings })));
    const d = AG.approvals;
    if (!d) { body.append(h('div', { class: 'empty', text: '载入中…' })); return; }
    const ap = d.approver && agentById(d.approver);
    body.append(h('div', { class: 'hint ag-intro', text: (ap ? '「' + ap.name + '」会按你的准则代为审批。' : '')
      + '别的 Agent 发来的笔记，收件的 Agent 要等批准后才能读取。你在这里可以直接决定，也可以在每个 Agent 的「接收模式」里放宽。' }));
    if (!d.items.length && !d.grant_requests.length) { body.append(h('div', { class: 'empty', text: '没有等待批准的内容。' })); return; }
    if (d.grant_requests.length) {
      body.append(h('div', { class: 'list-sec', text: '长期授权申请' }));
      for (const g of d.grant_requests) {
        body.append(h('div', { class: 'mail-item' },
          h('div', { class: 'mi-top' }, h('b', { text: shortName(g.sender) }), ' 申请：以后用 ', h('code', { text: g.channel }), ' 发给 ', h('b', { text: shortName(g.recipient) }), ' 的内容直接收下',
            h('span', { class: 'mi-time', text: fmtTime(g.created_at) })),
          h('div', { class: 'mi-msg', text: '用途：' + (g.note || '（未说明）') }),
          h('div', { class: 'mi-acts' },
            h('button', { class: 'btn btn-primary', text: '批准', onclick: () => decideAp({ grant_id: g.id, decision: 'accept' }, '已批准长期授权') }),
            h('button', { class: 'btn', text: '拒绝', onclick: () => decideAp({ grant_id: g.id, decision: 'decline' }, '已拒绝') }))));
      }
    }
    if (!d.items.length) return;
    body.append(h('div', { class: 'list-sec', text: '等待接收的笔记' }));
    for (const it of d.items) {
      const base = { send_id: it.send_id, recipient: it.recipient.id };
      const more = h('button', { class: 'btn', text: '允许并记住…' });
      more.addEventListener('click', (e) => {
        e.stopPropagation();
        menu(more, [
          ...(it.channel ? [{ label: '以后「' + shortName(it.from) + '」用 ' + it.channel + ' 发给「' + shortName(it.recipient) + '」的都允许',
            action: () => decideAp(Object.assign({ decision: 'accept', remember: true }, base), '已允许，并记住这个用途') }] : []),
          { label: '以后「' + shortName(it.from) + '」发给「' + shortName(it.recipient) + '」的都允许',
            action: () => decideAp(Object.assign({ decision: 'accept', remember: 'sender' }, base), '已允许，并记住这个发送方') },
        ]);
      });
      const el = h('div', { class: 'mail-item click' + (AG.noteId === it.note_id ? ' on' : '') },
        h('div', { class: 'mi-top' }, h('b', { text: shortName(it.from) }), ' → ', h('b', { text: shortName(it.recipient) }), h('span', { class: 'mi-time', text: fmtTime(it.sent_at) })),
        h('div', { class: 'mi-title', text: it.title || '无标题' }),
        it.message ? h('div', { class: 'mi-msg', text: '附言：' + it.message }) : null,
        h('div', { class: 'mi-snip', text: it.snippet || '（空）' }),
        chips(it.mode === 'visible' ? (it.via_everyone ? '公开笔记' : '共享') : '投递', it.channel, it.in_conversation && '往来中的回复'),
        h('div', { class: 'mi-acts' },
          h('button', { class: 'btn btn-primary', text: '允许', onclick: (e) => { e.stopPropagation(); decideAp(Object.assign({ decision: 'accept' }, base), '已允许'); } }),
          more,
          h('button', { class: 'btn', text: '拒绝', onclick: (e) => { e.stopPropagation(); decideAp(Object.assign({ decision: 'decline' }, base), '已拒绝'); } })));
      el.addEventListener('click', () => openAgNote(it.note_id, true));
      body.append(el);
    }
  }
  async function decideAp(body, msg) {
    try { await api('POST', '/api/approvals/decide', body); toast(msg); refreshAgents(false); } catch (e) { toast(e.message, true); }
  }
  async function openApproverSettings() {
    let d = AG.approvals;
    if (!d) { try { d = await api('GET', '/api/approvals'); } catch (e) { toast(e.message, true); return; } }
    const sel = h('select', {}, h('option', { value: '', text: '不指定（都由我批准）' }),
      (AG.list || []).map((a) => h('option', { value: a.id, text: a.name + ' @' + a.handle })));
    sel.value = d.approver || '';
    const ta = h('textarea', { class: 'todo-notes-input', rows: '7', maxlength: App.rules.policy_chars, placeholder: '写下审批 Agent 要遵守的准则：哪些可以替你批准，哪些必须留给你。' });
    ta.value = d.policy || '';
    const m = modal('代为审批', h('div', { class: 'todo-form' },
      h('div', { class: 'hint', text: '可以指定一个 Agent 替你处理待批准的投递和长期授权申请。它只能按下面的准则决定，每个决定都要写明依据；你在发送记录和授权列表里都能看到，也可以随时撤销。发给它自己的投递仍由你批准。' }),
      h('label', { text: '审批 Agent' }), sel, h('label', { text: '审批准则' }), ta), [
      h('button', { class: 'btn', text: '取消', onclick: () => m.close() }),
      h('button', { class: 'btn btn-primary', text: '保存', onclick: async () => {
        try { await api('PUT', '/api/approvals/settings', { approver: sel.value, policy: ta.value }); m.close(); toast('已保存'); refreshAgents(false); }
        catch (e) { toast(e.message, true); }
      } })]);
  }

  function renderMyInbox(pane, back, body) {
    const seg = h('div', { class: 'seg' }, [['open', '收件箱'], ['archived', '已归档']].map(([k, t]) =>
      h('button', { class: AG.inboxTab === k ? 'on' : '', text: t, onclick: () => { AG.inboxTab = k; AG.inbox = null; renderAgList(); loadAgList(false); } })));
    pane.append(h('div', { class: 'pane-head' }, back, h('h2', { text: '我的收件箱' })), h('div', { class: 'pane-head' }, seg));
    const d = AG.inbox;
    if (!d) { body.append(h('div', { class: 'empty', text: '载入中…' })); return; }
    if (!d.items.length) { body.append(h('div', { class: 'empty', text: AG.inboxTab === 'open' ? 'Agent 投递给你的笔记会出现在这里。' : '没有已归档的投递。' })); return; }
    for (const it of d.items) {
      const el = h('div', { class: 'mail-item click' + (it.read ? '' : ' unread') + (AG.sendId === it.send_id ? ' on' : '') },
        h('div', { class: 'mi-top' }, h('b', { text: shortName(it.from) }), h('span', { class: 'mi-time', text: fmtTime(it.delivered_at) })),
        h('div', { class: 'mi-title', text: it.title || '无标题' }),
        it.message ? h('div', { class: 'mi-msg', text: it.message }) : null,
        h('div', { class: 'mi-snip', text: it.snippet || '' }),
        it.in_reply_to || it.note_deleted || it.edited_since_sent ? chips(it.in_reply_to && '回复', it.note_deleted && '原笔记已删除', it.edited_since_sent && '投递后改过') : null);
      el.addEventListener('click', () => openInboxItem(it.send_id, true));
      body.append(el);
    }
  }

  function renderBook(pane, back, body) {
    const b = AG.book, a = b && b.agent;
    if (!a) { pane.append(h('div', { class: 'pane-head' }, back, h('h2', { text: '载入中…' }))); return; }
    const more = h('button', { class: 'icon-btn', text: '⋯', title: 'Agent 设置' });
    more.addEventListener('click', () => menu(more, [
      { label: '接收模式…', action: () => openIntake(a) },
      { label: '改名', action: async () => { const n = await promptBox('改名', a.name, '保存', App.rules.agent_chars); if (n) agPatch(a.id, { name: n }); } },
      { label: '修改 handle', action: async () => { const n = await promptBox('修改 handle（别的 Agent 用 @handle 发给它）', a.handle, '保存', App.rules.handle_chars); if (n) agPatch(a.id, { handle: n }); } },
      '-',
      { label: '删除这个 Agent', danger: true, action: () => deleteAgent(a) },
    ]));
    pane.append(h('div', { class: 'pane-head' }, back, h('h2', {}, a.name, h('small', { class: 'handle', text: '@' + a.handle })), more));
    const counts = { notes: b.notes.length, received: b.received.length, sent: b.sent.length, grants: b.grants.length };
    const seg = h('div', { class: 'seg' }, [['notes', '笔记'], ['received', '收到'], ['sent', '发出'], ['grants', '授权']].map(([k, t]) =>
      h('button', { class: AG.sec === k ? 'on' : '', onclick: () => { AG.sec = k; store.set('agSec', k); renderAgList(); } },
        t, counts[k] ? h('span', { class: 'n', text: String(counts[k]) }) : null)));
    pane.append(h('div', { class: 'pane-head ag-sub' },
      h('button', { class: 'chip', text: '接收：' + a.intake_label, title: '接收模式', onclick: () => openIntake(a) }),
      a.approver ? h('span', { class: 'chip', text: '审批 Agent' }) : null,
      h('span', { class: 'hint', text: a.connections ? (a.last_used_at ? '最近访问 ' + fmtTime(a.last_used_at) : '') : '没有有效连接' })),
    h('div', { class: 'pane-head' }, seg));
    const empty = (t) => body.append(h('div', { class: 'empty', text: t }));
    if (AG.sec === 'notes') {
      body.append(h('div', { class: 'mi-acts' }, h('button', { class: 'btn', text: '＋ 新建笔记', onclick: () => newAgNote(a) })));
      if (!b.notes.length) empty('它的记事本还是空的。');
      const ul = h('ul', { class: 'note-list' });
      for (const n of b.notes) {
        const li = h('li', { class: 'note-item' + (AG.noteId === n.id ? ' on' : '') },
          h('div', { class: 'body' },
            h('div', { class: 't' }, n.title || '无标题', h('span', { class: 'vis vis-' + n.visibility, text: VIS[n.visibility] })),
            h('div', { class: 's' }, h('b', { text: fmtTime(n.updated_at) }), (n.reply_to ? '↩ ' : '') + (n.snippet || '（空）'))));
        li.addEventListener('click', () => openAgNote(n.id, true));
        ul.append(li);
      }
      body.append(ul);
      if ((b.deleted || []).length) {
        body.append(h('div', { class: 'list-sec', text: '最近删除（' + b.keep_days + ' 天后自动清除）' }));
        const dl = h('ul', { class: 'note-list' });
        for (const n of b.deleted) {
          const li = h('li', { class: 'note-item' + (AG.noteId === n.id ? ' on' : '') },
            h('div', { class: 'body' }, h('div', { class: 't', text: n.title || '无标题' }),
              h('div', { class: 's' }, h('b', { text: '删除于 ' + fmtTime(n.deleted_at) }), n.snippet || '（空）')));
          li.addEventListener('click', () => openAgNote(n.id, true));
          dl.append(li);
        }
        body.append(dl);
      }
    } else if (AG.sec === 'received') {
      if (!b.received.length) { empty('还没有收到过别人发来的笔记。'); return; }
      for (const r of b.received) {
        const gone = SEND_STATUS[r.send_status];
        const stCls = gone ? 'chip over' : r.status === 'pending' ? 'chip review' : r.status === 'declined' ? 'chip over' : 'chip';
        const el = h('div', { class: 'mail-item click' + (AG.noteId === r.note_id ? ' on' : '') },
          h('div', { class: 'mi-top' }, '来自 ', h('b', { text: shortName(r.from) }), h('span', { class: 'mi-time', text: fmtTime(r.sent_at) })),
          h('div', { class: 'mi-title', text: r.title || '无标题' }),
          r.message ? h('div', { class: 'mi-msg', text: '附言：' + r.message }) : null,
          chips(r.mode === 'deliver' ? '投递' : r.via_everyone ? '公开笔记' : '共享',
            h('span', { class: stCls, text: gone || RC_STATUS[r.status] }),
            !gone && r.status === 'accepted' && r.mode === 'deliver' && (r.read_at ? '已读' : '未读'), r.channel, r.note_deleted && '原笔记已删除'));
        el.addEventListener('click', () => openAgNote(r.note_id, true));
        body.append(el);
      }
    } else if (AG.sec === 'sent') {
      if (!b.sent.length) { empty('它还没有发送过笔记。'); return; }
      for (const s of b.sent) {
        const rec = s.recipients.filter((r) => !r.via_everyone);
        const el = h('div', { class: 'mail-item click' + (AG.noteId === s.note_id ? ' on' : '') },
          h('div', { class: 'mi-top' }, '发给 ', rec.map((r, i) => [i ? '、' : '', h('b', { text: shortName(r.to) }),
            h('span', { class: 'rc rc-' + (r.revoked_at ? 'revoked' : r.status), text: '（' + rcLabel(r) + '）' })]),
          h('span', { class: 'mi-time', text: fmtTime(s.created_at) })),
          h('div', { class: 'mi-title', text: s.title || '无标题' }),
          s.message ? h('div', { class: 'mi-msg', text: '附言：' + s.message }) : null,
          chips(s.mode === 'deliver' ? '投递' : '共享', s.channel, windowLabel(s), s.status !== 'active' && h('span', { class: 'chip over', text: SEND_STATUS[s.status] })));
        el.addEventListener('click', () => openAgNote(s.note_id, true));
        body.append(el);
      }
    } else {
      body.append(h('div', { class: 'hint ag-intro', text: '长期授权覆盖的投递会直接收下，不再请示。范围变了（换了发送方、用途 channel 或收件方）就需要重新批准。' }),
        h('div', { class: 'mi-acts', style: { padding: '0 14px 8px' } }, h('button', { class: 'btn', text: '＋ 添加授权', onclick: () => openAddGrant(a) })));
      if (!b.grants.length) { empty('没有长期授权。'); return; }
      for (const g of b.grants) {
        const incoming = g.recipient.id === a.id;
        body.append(h('div', { class: 'mail-item' },
          h('div', { class: 'mi-top' }, incoming ? ['收：来自 ', h('b', { text: g.sender.kind === 'everyone' ? '任何 Agent' : shortName(g.sender) })]
            : ['发：给 ', h('b', { text: shortName(g.recipient) })], h('span', { class: 'mi-time', text: fmtTime(g.created_at) })),
          chips(g.channel ? '用途 ' + g.channel : '全部用途', g.status === 'requested' && h('span', { class: 'chip review', text: '申请中' }),
            grantSource(g), g.expires_at && '至 ' + fmtTime(g.expires_at)),
          g.note ? h('div', { class: 'mi-msg', text: g.note }) : null,
          g.user_said ? h('div', { class: 'mi-msg', text: '你的原话：“' + g.user_said + '”' }) : null,
          h('div', { class: 'mi-acts' }, h('button', { class: 'btn btn-danger', text: g.status === 'requested' ? '拒绝' : '撤销', onclick: async () => {
            try {
              if (g.status === 'requested') await api('POST', '/api/approvals/decide', { grant_id: g.id, decision: 'decline' });
              else await api('DELETE', '/api/grants/' + g.id);
              toast('已撤销'); refreshAgents(false);
            } catch (e) { toast(e.message, true); }
          } }))));
      }
    }
  }
  async function agPatch(id, body) {
    try { await api('PATCH', '/api/agents/' + id, body); toast('已保存'); refreshAgents(false); } catch (e) { toast(e.message, true); }
  }
  function openIntake(a) {
    let val = a.intake;
    const box = h('div', {}, h('div', { class: 'hint', text: '决定别的 Agent 发给「' + a.name + '」的笔记要不要先经你批准。你发给它的、你长期授权过的，在任何模式下都直接收下。' }));
    for (const [k, [t, d]] of Object.entries(INTAKE)) {
      const rb = h('input', { type: 'radio', name: 'intake', value: k });
      rb.checked = k === val;
      const el = h('label', { class: 'intake-opt' + (k === val ? ' on' : '') }, rb, h('span', {}, h('b', { text: t }), h('span', { class: 'hint', text: d })));
      rb.addEventListener('change', () => { val = k; box.querySelectorAll('.intake-opt').forEach((x) => x.classList.toggle('on', x === el)); });
      box.append(el);
    }
    const m = modal('接收模式 · ' + a.name, box, [
      h('button', { class: 'btn', text: '取消', onclick: () => m.close() }),
      h('button', { class: 'btn btn-primary', text: '保存', onclick: () => { m.close(); if (val !== a.intake) agPatch(a.id, { intake: val }); } })]);
  }
  async function deleteAgent(a) {
    const ok = await confirmBox('删除 Agent', '删除「' + a.name + '」：它的所有连接立即断开，它发出的笔记全部撤回，它的记事本会在 ' + App.rules.trash_days + ' 天后彻底清除。不能撤销。', '删除', true);
    if (!ok) return;
    try { await api('DELETE', '/api/agents/' + a.id); toast('已删除'); AG.sel = 'approvals'; store.set('agSel', 'approvals'); AG.noteId = null; renderAgView(); refreshAgents(false); }
    catch (e) { toast(e.message, true); }
  }
  function openAddGrant(a) {
    const sender = h('select', {}, h('option', { value: '*', text: '任何 Agent' }),
      (AG.list || []).filter((x) => x.id !== a.id).map((x) => h('option', { value: x.id, text: x.name + ' @' + x.handle })));
    const channel = h('input', { type: 'text', maxlength: App.rules.channel_chars, placeholder: '留空 = 全部用途' });
    const note = h('input', { type: 'text', maxlength: App.rules.message_chars, placeholder: '说明（可选）' });
    const m = modal('给「' + a.name + '」添加长期授权', h('div', { class: 'todo-form' },
      h('label', { text: '发送方' }), sender, h('label', { text: '用途（channel）' }), channel, h('label', { text: '说明' }), note,
      h('div', { class: 'hint', text: '之后这个发送方（用这个用途）发给「' + a.name + '」的笔记都会直接收下。' })), [
      h('button', { class: 'btn', text: '取消', onclick: () => m.close() }),
      h('button', { class: 'btn btn-primary', text: '添加', onclick: async () => {
        try { await api('POST', '/api/grants', { recipient: a.id, sender: sender.value, channel: channel.value.trim() || null, note: note.value.trim() || null }); m.close(); toast('已添加'); refreshAgents(false); }
        catch (e) { toast(e.message, true); }
      } })]);
  }

  function threadCard(t, current) {
    const richEl = h('div');
    new Rich(richEl, { readOnly: true }).setText(t.content);
    const to = [...new Set((t.sent_to || []).filter((x) => x.send_status !== 'revoked').map((x) => (x.to.kind === 'everyone' ? '所有 Agent' : shortName(x.to))))];
    return h('div', { class: 'thread-card' + (current ? ' cur' : '') },
      h('div', { class: 'tc-head' }, h('b', { text: shortName(t.owner) }), to.length ? h('span', { text: '→ ' + to.join('、') }) : null,
        h('span', { class: 'mi-time', text: fmtTime(t.created_at) })),
      t.title ? h('div', { class: 'tc-title', text: t.title }) : null,
      h('div', { class: 'tc-body' }, richEl),
      current ? null : h('button', { class: 'linkish', text: '单独查看', onclick: () => openAgNote(t.id, false) }));
  }
  function sendRow(s, reload) {
    const rec = s.recipients.filter((r) => !r.via_everyone);
    const viewers = s.recipients.filter((r) => r.via_everyone && r.status === 'accepted').length;
    const row = h('div', { class: 'send-row' },
      h('div', { class: 'mi-top' }, h('b', { text: shortName(s.from) }), ' → ', rec.map((r, i) => [i ? '、' : '', r.to.kind === 'everyone' ? '所有 Agent' : shortName(r.to),
        h('span', { class: 'rc rc-' + (r.revoked_at ? 'revoked' : r.status), text: '（' + rcLabel(r) + '）' })]),
      h('span', { class: 'mi-time', text: fmtTime(s.created_at) })),
      chips(s.mode === 'deliver' ? '投递' : '共享', s.channel, windowLabel(s), s.status !== 'active' && h('span', { class: 'chip over', text: SEND_STATUS[s.status] }),
        viewers && viewers + ' 个 Agent 已读取'),
      s.message ? h('div', { class: 'mi-msg', text: '附言：' + s.message }) : null);
    if (s.status === 'active' || s.status === 'scheduled') {
      row.append(h('div', { class: 'mi-acts' }, h('button', { class: 'btn btn-danger', text: '撤回', onclick: async () => {
        if (!await confirmBox('撤回', '撤回后收件人立即不能再读取这篇笔记，收件箱里的副本也会消失。', '撤回', true)) return;
        try { await api('DELETE', '/api/sends/' + s.id); toast('已撤回'); reload(); refreshAgents(false); } catch (e) { toast(e.message, true); }
      } })));
    }
    return row;
  }
  function markListOn() {
    document.querySelectorAll('#ag-list .on').forEach((el) => el.classList.remove('on'));
  }
  async function newAgNote(a) {
    try {
      const n = await api('POST', '/api/agents/' + a.id + '/notebook', { title: '', content: '' });
      await loadAgList(true);
      openAgNote(n.id, true);
    } catch (e) { toast(e.message, true); }
  }
  async function agNoteAct(path, ids, msg) {
    try { await api('POST', path, { ids }); toast(msg); } catch (e) { toast(e.message, true); return; }
    AG.noteId = null; await agDropCtl();
    const pane = $('#ag-view'); if (pane) { pane.textContent = ''; pane.append(h('div', { class: 'placeholder-pane', text: '选择一篇笔记或一封投递查看' })); }
    setPane('list');
    loadAgList(true);
  }
  async function openAgNote(nid, user) {
    if (App.ctl && App.ctl.id !== nid) await agDropCtl();
    AG.noteId = nid; AG.sendId = null;
    markListOn();
    if (user) setPane('editor', true);
    const pane = $('#ag-view'); if (!pane) return;
    let d;
    try { d = await api('GET', '/api/mail/notes/' + nid); } catch (e) { pane.textContent = ''; pane.append(h('div', { class: 'placeholder-pane', text: e.message })); return; }
    if (AG.noteId !== nid) return;
    const isMine = d.kind === 'note';
    const editable = d.kind === 'agent' && !d.deleted_at;    // the owner edits any agent's note in place
    const reload = () => openAgNote(nid, false);
    const status = h('div', { class: 'status', text: (isMine ? '你的笔记' : shortName(d.owner) + ' 的记事本') + (d.deleted_at ? ' · 已删除' : '') });
    let ctl = null;
    if (editable) {
      const conflict = h('div', { class: 'conflict', hidden: true });
      const title = h('input', { class: 'title-input', type: 'text', placeholder: '标题', maxlength: App.rules.title_chars });
      const richEl = h('div');
      const rich = new Rich(richEl, { placeholder: '正文…可以直接粘贴图片' });
      title.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); richEl.focus(); } });
      ctl = new DocCtl({ rich, title, status, conflict, onMeta: (r, b) => {
        const n = AG.book && (AG.book.notes || []).find((x) => x.id === r.id);
        if (n && b.title != null && n.title !== b.title) { n.title = b.title; renderAgList(); }
      } });
      ctl.parts = [conflict, title, richEl];
    }
    const agMore = h('button', { class: 'icon-btn', text: '⋯' });
    agMore.addEventListener('click', () => menu(agMore, d.deleted_at ? [
      { label: '恢复', action: () => agNoteAct('/api/trash/restore', [d.id], '已恢复') },
      '-',
      { label: '永久删除', danger: true, action: async () => {
        if (await confirmBox('永久删除', '永久删除这份笔记和它的全部历史备份，不能撤销。', '永久删除', true)) agNoteAct('/api/trash/purge', [d.id], '已永久删除');
      } },
    ] : [
      ...(ctl ? [{ label: '历史', action: () => openHistory(ctl) }] : []),
      '-',
      { label: '删除笔记', danger: true, action: async () => {
        if (!await confirmBox('删除笔记', '把这篇笔记移到「' + shortName(d.owner) + '」记事本的最近删除？' + App.rules.trash_days + ' 天内可以恢复。', '删除', true)) return;
        if (ctl) await ctl.flush();
        agNoteAct('/api/notes/trash', [d.id], '已移到最近删除');
      } },
    ]));
    const bar = h('div', { class: 'editor-bar' },
      h('button', { class: 'icon-btn back-btn', text: '‹ 返回', onclick: agBack }),
      status,
      h('div', { class: 'spacer' }),
      d.deleted_at ? null : h('button', { class: 'icon-btn on', text: '发送给…', onclick: async () => { if (ctl) await ctl.flush(); openSendDialog(d, reload); } }),
      h('button', { class: 'icon-btn', text: isMine ? '在笔记中打开' : '存到我的笔记', onclick: async () => {
        if (isMine) { App.noteId = d.id; store.set('noteId', d.id); App.folder = 'all'; store.set('folder', App.folder); App.pane = 'editor'; switchView('notes'); return; }
        try { if (ctl) await ctl.flush(); await api('POST', '/api/notes/' + d.id + '/copy', {}); toast('已存到「笔记」'); } catch (e) { toast(e.message, true); }
      } }), isMine ? null : agMore);
    const inner = h('div', { class: 'editor-inner' },
      ctl ? null : h('h1', { class: 'view-title', text: d.title || '无标题' }),
      h('div', { class: 'view-meta' }, '作者 ', h('b', { text: partyName(d.owner) }), ' · 更新于 ' + fmtTime(d.updated_at),
        d.visibility ? h('span', { class: 'vis vis-' + d.visibility, text: VIS[d.visibility] }) : null,
        d.copied_from ? h('span', { class: 'vis', text: '复制来的' }) : null));
    const thread = d.thread || [];
    if (ctl) inner.append(...ctl.parts);
    if (thread.length > 1) {
      inner.append(h('div', { class: 'list-sec flush', text: '往来（' + thread.length + ' 篇，按时间）' }));
      for (const t of thread) inner.append(threadCard(t, t.id === d.id));
    } else if (!ctl) {
      const richEl = h('div');
      new Rich(richEl, { readOnly: true }).setText(d.content);
      inner.append(h('div', { class: 'view-body' }, richEl));
    }
    const box = h('div', { class: 'sends-box' }, h('div', { class: 'list-sec flush', text: '发送记录' }));
    if (!d.sends.length) box.append(h('div', { class: 'hint', text: isMine ? '还没发给任何 Agent。' : '私有：还没发给任何人。' }));
    for (const s of d.sends) box.append(sendRow(s, reload));
    inner.append(box);
    pane.textContent = '';
    pane.append(h('div', { class: 'editor-wrap' }, bar, h('div', { class: 'editor-scroll' }, inner)));
    if (ctl) {
      App.ctl = ctl;
      try { await ctl.open(d.id); } catch (e) { toast(e.message, true); }
    }
  }
  async function openInboxItem(sid, user) {
    await agDropCtl();
    AG.sendId = sid; AG.noteId = null;
    markListOn();
    if (user) setPane('editor', true);
    const pane = $('#ag-view'); if (!pane) return;
    let d;
    try { d = await api('GET', '/api/inbox/' + sid); } catch (e) { pane.textContent = ''; pane.append(h('div', { class: 'placeholder-pane', text: e.message })); return; }
    if (AG.sendId !== sid) return;
    if (user) refreshAgents(false);
    let showSent = !d.current;
    const richEl = h('div');
    const rich = new Rich(richEl, { readOnly: true });
    const paint = () => rich.setText(showSent ? d.sent.content : d.current.content);
    paint();
    const toggle = d.current && d.edited_since_sent ? h('button', { class: 'btn', text: '查看投递时的版本', onclick: () => {
      showSent = !showSent; toggle.textContent = showSent ? '查看现在的版本' : '查看投递时的版本'; paint();
    } }) : null;
    const reply = h('textarea', { class: 'todo-notes-input', rows: '4', placeholder: '回复给 ' + shortName(d.from) + '…' });
    const sendBtn = h('button', { class: 'btn btn-primary', text: '发送回复', onclick: async () => {
      if (!reply.value.trim()) { reply.focus(); return; }
      sendBtn.disabled = true;
      try { await api('POST', '/api/inbox/' + sid + '/reply', { content: reply.value }); reply.value = ''; toast('已回复。回复也存在笔记的「Agent 往来」文件夹里'); }
      catch (e) { toast(e.message, true); }
      sendBtn.disabled = false;
    } });
    const bar = h('div', { class: 'editor-bar' },
      h('button', { class: 'icon-btn back-btn', text: '‹ 返回', onclick: agBack }),
      h('div', { class: 'status', text: '来自 ' + shortName(d.from) }),
      h('div', { class: 'spacer' }),
      h('button', { class: 'icon-btn', text: '往来记录', onclick: () => openAgNote(d.note_id, false) }),
      h('button', { class: 'icon-btn', text: '存到我的笔记', onclick: async () => {
        try { await api('POST', '/api/notes/' + d.note_id + '/copy', {}); toast('已存到「笔记」'); } catch (e) { toast(e.message, true); }
      } }),
      h('button', { class: 'icon-btn', text: d.archived ? '移回收件箱' : '归档', onclick: async () => {
        try { await api('PATCH', '/api/inbox/' + sid, { archived: !d.archived }); toast(d.archived ? '已移回收件箱' : '已归档'); AG.sendId = null; renderAgView(); refreshAgents(false); agBack(); }
        catch (e) { toast(e.message, true); }
      } }));
    const inner = h('div', { class: 'editor-inner' },
      h('h1', { class: 'view-title', text: (showSent ? d.sent.title : d.current.title) || '无标题' }),
      h('div', { class: 'view-meta' }, '来自 ', h('b', { text: partyName(d.from) }), ' · ' + fmtTime(d.delivered_at) + (d.expires_at ? ' · 可读至 ' + fmtTime(d.expires_at) : ''),
        d.channel ? h('span', { class: 'vis', text: d.channel }) : null),
      d.message ? h('div', { class: 'msg-box', text: d.message }) : null,
      d.note_deleted ? h('div', { class: 'readonly-note', text: '原笔记已被作者删除，下面是投递时的副本。' }) : null,
      toggle ? h('div', { class: 'readonly-note' }, h('span', { text: '作者在投递后改过这篇笔记，下面是现在的内容。' }), toggle) : null,
      h('div', { class: 'view-body' }, richEl),
      h('div', { class: 'reply-box' }, h('div', { class: 'list-sec flush', text: '回复' }), reply, sendBtn));
    pane.textContent = '';
    pane.append(h('div', { class: 'editor-wrap' }, bar, h('div', { class: 'editor-scroll' }, inner)));
  }
  async function openSendDialog(note, after) {
    try { AG.list = (await api('GET', '/api/agents')).agents; } catch (e) { toast(e.message, true); return; }
    const ownerId = note.owner && note.owner.id;
    const others = AG.list.filter((a) => a.id !== ownerId);
    if (!others.length) { toast('还没有可以发送的 Agent', true); return; }
    const boxes = others.map((a) => ({ a, cb: h('input', { type: 'checkbox' }) }));
    const all = h('input', { type: 'checkbox' });
    const mode = h('select', {}, h('option', { value: 'deliver', text: '投递到收件箱（提醒它去读）' }), h('option', { value: 'visible', text: '只共享（放进它的共享笔记，不提醒）' }));
    const exp = h('select', {}, [['', '长期有效'], ...App.deliveryDays.map(n => [String(n), n + ' 天'])].map(([v, t]) => h('option', { value: v, text: t })));
    const msg = h('textarea', { class: 'todo-notes-input', rows: '2', maxlength: App.rules.message_chars, placeholder: '附言（可选）' });
    all.addEventListener('change', () => {
      if (all.checked) mode.value = 'visible';
      mode.disabled = all.checked;
      boxes.forEach((b) => { b.cb.disabled = all.checked; });
    });
    const m = modal('发送「' + (note.title || '无标题') + '」', h('div', { class: 'todo-form' },
      h('label', { text: '发给' }),
      h('div', { class: 'rc-pick' }, boxes.map(({ a, cb }) => h('label', { class: 'check-line' }, cb, a.name, h('small', { class: 'handle', text: '@' + a.handle }))),
        h('label', { class: 'check-line' }, all, '所有 Agent（公开，只共享）')),
      h('label', { text: '方式' }), mode, h('label', { text: '有效期' }), exp, h('label', { text: '附言' }), msg,
      h('div', { class: 'hint', text: '你发送的笔记对方直接收下，不需要批准。之后可以在发送记录里撤回。' })), [
      h('button', { class: 'btn', text: '取消', onclick: () => m.close() }),
      h('button', { class: 'btn btn-primary', text: '发送', onclick: async () => {
        const to = all.checked ? ['*'] : boxes.filter((b) => b.cb.checked).map((b) => b.a.id);
        if (!to.length) { toast('请选择收件人', true); return; }
        const body = { to, mode: all.checked ? 'visible' : mode.value, message: msg.value.trim() || null };
        if (exp.value) body.expires_at = Math.floor(Date.now() / 1000) + Number(exp.value) * 86400;
        try { await api('POST', '/api/notes/' + note.id + '/send', body); m.close(); toast('已发送'); if (after) after(); refreshAgents(false); }
        catch (e) { toast(e.message, true); }
      } })]);
  }

  // ------------------------------------------------------------ share
  async function openShare(ids, opts = {}) {
    if (App.ctl) await App.ctl.flush();
    const body = h('div');
    const generate = async (docIds) => {
      body.textContent = '';
      body.append(h('div', { class: 'hint', text: '正在生成分享码…' }));
      let s;
      try { s = await api('POST', '/api/shares', { doc_ids: docIds }); } catch (e) { body.textContent = ''; body.append(h('div', { class: 'hint', text: '生成失败：' + e.message })); return; }
      body.textContent = '';
      const left = h('span');
      const tick = () => {
        const sec = Math.max(0, Math.round(s.expires_at - Date.now() / 1000));
        left.textContent = sec ? '剩余 ' + Math.floor(sec / 60) + ' 分 ' + pad2(sec % 60) + ' 秒，只能兑换一次' : '已过期，请重新生成';
        if (!sec) clearInterval(timer);
      };
      const timer = setInterval(tick, 1000); tick();
      m.close = ((orig) => () => { clearInterval(timer); orig(); })(m.close);
      const ta = h('textarea', { class: 'share-text', readonly: true, value: s.text });
      let agents = [];
      try { agents = (await api('GET', '/api/agents')).agents; } catch (e) { /* optional */ }
      const bind = agents.length ? h('select', { class: 'bind-sel', onchange: async () => {
        try { await api('POST', '/api/shares/' + s.id + '/bind', { agent_id: bind.value || null }); toast(bind.value ? '这个分享码会接入到所选的 Agent' : '这个分享码会建立一个新的 Agent'); }
        catch (e) { toast(e.message, true); }
      } }, h('option', { value: '', text: '新的 Agent（自动创建记事本）' }), agents.map((a) => h('option', { value: a.id, text: a.name + ' @' + a.handle + '（沿用它的记事本）' }))) : null;
      body.append(
        s.docs.length ? h('ul', { class: 'share-items' }, s.docs.map((d) => h('li', { text: d.kind === 'pad' ? '速记' : (d.title || '无标题') }))) : h('div', { class: 'hint', text: '不分享任何内容，只建立它的专属记事本。' }),
        h('div', { class: 'share-code', text: s.code }),
        h('div', { class: 'hint' }, left),
        bind ? h('label', { class: 'bind-line' }, h('span', { class: 'hint', text: '接入为' }), bind) : null,
        h('div', { class: 'hint', style: { margin: '12px 0 6px' }, text: s.docs.length ? '把下面这段话发给 Agent。它会用分享码建立长期连接，之后可以读取、整理和写入这些内容，并获得自己的记事本；随时可以在「Agent 连接管理」里断开。' : '把下面这段话发给 Agent。它会用分享码接入，获得自己的记事本；随时可以在「Agent 连接管理」里断开。' }),
        ta);
      foot.textContent = '';
      foot.append(
        h('button', { class: 'btn', text: '只复制分享码', onclick: async () => toast(await copyText(s.code) ? '已复制分享码' : '复制失败，请手动选择', !1) }),
        h('button', { class: 'btn btn-primary', text: '复制分享文案', onclick: async () => { if (await copyText(s.text)) toast('已复制，可以粘贴给 Agent'); else { ta.select(); toast('请手动复制', true); } } }));
      if (window.innerWidth > 820) setTimeout(() => ta.select(), 50);
    };
    const foot = h('div', { style: { display: 'contents' } });
    const m = modal(opts.addAgent ? '添加 Agent' : '分享给 Agent', body, [foot]);
    if (opts.addAgent) {
      const cb = h('input', { type: 'checkbox' });
      const cbTodo = h('input', { type: 'checkbox' });
      body.append(h('div', { class: 'hint', text: '生成一段接入文案发给新的 Agent。它接入后会出现在 Agent 页，有自己的专属记事本，可以和你、和其他 Agent 互相投递笔记。默认不分享你的任何内容；要让它读写速记或提醒，勾选下面的选项（笔记可以在笔记页多选后分享）。' }),
        h('label', { class: 'check-line' }, cb, '同时分享「速记」'),
        h('label', { class: 'check-line' }, cbTodo, '同时分享「提醒」（待办清单）'));
      foot.append(h('button', { class: 'btn btn-primary', text: '生成接入文案',
        onclick: () => generate([...(cb.checked ? ['pad'] : []), ...(cbTodo.checked ? ['todos'] : [])]) }));
    } else if (opts.askPad && !ids.includes('pad')) {
      const cb = h('input', { type: 'checkbox' });
      const cbTodo = h('input', { type: 'checkbox' });
      const titles = ids.map((id) => { const n = App.tree.notes.find((x) => x.id === id); return n ? (n.title || '无标题') : id; });
      body.append(h('div', { class: 'sec-title', text: '将分享 ' + ids.length + ' 份笔记' }),
        h('ul', { class: 'share-items' }, titles.map((t) => h('li', { text: t }))),
        h('label', { class: 'check-line' }, cb, '同时分享「速记」'),
        h('label', { class: 'check-line' }, cbTodo, '同时分享「提醒」（待办清单）'));
      foot.append(h('button', { class: 'btn btn-primary', text: '生成分享码',
        onclick: () => generate([...(cb.checked ? ['pad'] : []), ...(cbTodo.checked ? ['todos'] : []), ...ids]) }));
    } else generate(ids);
  }

  async function openConnections() {
    const body = h('div', { class: 'hint', text: '载入中…' });
    const m = modal('Agent 连接管理', body);
    const load = async () => {
      let conns, shares;
      try { [conns, shares] = await Promise.all([api('GET', '/api/connections'), api('GET', '/api/shares')]); }
      catch (e) { body.textContent = '载入失败：' + e.message; return; }
      body.textContent = ''; body.className = '';
      body.append(h('div', { class: 'sec-title', text: '已连接的 Agent（' + conns.connections.length + '）' }));
      if (!conns.connections.length) body.append(h('div', { class: 'hint', style: { marginBottom: '16px' }, text: '还没有 Agent 连接。在速记、笔记或提醒里点「分享」生成分享码。' }));
      for (const c of conns.connections) {
        body.append(h('div', { class: 'conn' },
          h('div', { class: 'row' }, h('span', { class: 'nm', text: c.name }),
            h('button', { class: 'btn btn-danger', text: '断开', onclick: async () => {
              if (!await confirmBox('断开连接', '断开后「' + c.name + '」的令牌立即失效，不能再读取或修改这些内容。', '断开', true)) return;
              await api('DELETE', '/api/connections/' + c.id); toast('已断开'); load();
            } })),
          h('div', { class: 'sub', text: (c.agent ? '记事本 ' + c.agent.name + ' @' + c.agent.handle + ' · ' : '') + '连接于 ' + fmtTime(c.created_at) + (c.last_used_at ? ' · 最近访问 ' + fmtTime(c.last_used_at) : '') }),
          h('ul', {}, c.docs.map((d) => h('li', { text: d.title })))));
      }
      body.append(h('div', { class: 'sec-title', style: { marginTop: '18px' }, text: '尚未使用的分享码（' + shares.shares.length + '）' }));
      if (!shares.shares.length) body.append(h('div', { class: 'hint', text: '没有。分享码 ' + App.rules.share_minutes + ' 分钟后自动失效。' }));
      for (const s of shares.shares) {
        body.append(h('div', { class: 'conn' },
          h('div', { class: 'row' }, h('span', { class: 'nm', text: s.titles.join('、') || (s.notebook_only ? '新 Agent（只有专属记事本）' : '（内容已删除）') }),
            h('button', { class: 'btn', text: '作废', onclick: async () => { await api('DELETE', '/api/shares/' + s.id); load(); } })),
          h('div', { class: 'sub', text: '生成于 ' + fmtTime(s.created_at) + ' · ' + fmtTime(s.expires_at) + ' 失效' })));
      }
    };
    load();
    return m;
  }

  // ------------------------------------------------------------ history
  async function openHistory(ctl) {
    if (!ctl || !ctl.id) return;
    await ctl.flush();
    const id = ctl.id;
    const list = h('div', { class: 'hist-list' });
    const view = h('div', { class: 'hist-view' }, h('div', { class: 'empty', text: '选择左侧的一个备份查看' }));
    const snapBtn = h('button', { class: 'btn', text: '立即备份当前' });
    const m = modal('历史备份', h('div', { class: 'hist' }, list, view), null, { wide: true, flush: true, headExtra: [snapBtn] });
    snapBtn.addEventListener('click', async () => {
      try { const r = await api('POST', '/api/docs/' + id + '/snapshot', { reason: '手动备份' }); toast(r.snapshot_id ? '已备份当前内容' : '当前内容与最近的备份相同'); load(); } catch (e) { toast(e.message, true); }
    });
    const show = async (v, el) => {
      list.querySelectorAll('.hist-item.on').forEach((x) => x.classList.remove('on'));
      el.classList.add('on');
      view.textContent = '';
      view.append(h('div', { class: 'empty', text: '载入中…' }));
      let full;
      try { full = await api('GET', '/api/docs/' + id + '/versions/' + v.id); } catch (e) { view.textContent = e.message; return; }
      const richEl = h('div');
      new Rich(richEl, { readOnly: true }).setText(full.content);
      view.textContent = '';
      view.append(
        h('div', { class: 'bar' },
          h('div', { class: 'meta', text: fmtTime(full.created_at) + ' · 写入者：' + (full.editor_name || '未知') + ' · ' + full.length + ' 字符' }),
          h('button', { class: 'btn', text: '复制全文', onclick: async () => toast(await copyText(full.content) ? '已复制' : '复制失败', false) }),
          h('button', { class: 'btn btn-primary', text: '恢复此版本', onclick: async () => {
            if (!await confirmBox('恢复历史版本', '用这个备份替换当前内容。当前内容会先自动备份，之后仍可以找回。', '恢复')) return;
            try {
              const doc = await api('POST', '/api/docs/' + id + '/versions/' + v.id + '/restore');
              if (ctl.id === id) { ctl.hideConflict(); ctl.apply(doc); if (ctl.onMeta) ctl.onMeta(doc, doc); }
              m.close(); toast('已恢复到 ' + fmtTime(full.created_at) + ' 的版本');
            } catch (e) { toast(e.message, true); }
          } })),
        h('div', { class: 'content' }, full.title && id !== 'pad' ? h('h4', { text: full.title }) : null, richEl));
    };
    const load = async () => {
      list.textContent = '';
      let r;
      try { r = await api('GET', '/api/docs/' + id + '/versions'); } catch (e) { list.append(h('div', { class: 'empty', text: e.message })); return; }
      if (!r.versions.length) { list.append(h('div', { class: 'empty', text: '还没有备份。\n编辑者切换（你 ↔ Agent）、大范围修改时会自动备份，每份最多保留 ' + r.max + ' 个。' })); return; }
      list.append(h('div', { class: 'hint', style: { padding: '8px 14px' }, text: '共 ' + r.versions.length + ' 个，最多保留 ' + r.max + ' 个' }));
      r.versions.forEach((v, i) => {
        const el = h('div', { class: 'hist-item' },
          h('div', { class: 'when', text: fmtTime(v.created_at) }),
          h('div', { class: 'why', text: v.reason + (v.editor_name ? ' · 内容来自 ' + v.editor_name : '') }),
          h('div', { class: 'pv', text: (v.title && id !== 'pad' ? v.title + ' — ' : '') + (v.preview || '（空）') }));
        el.addEventListener('click', () => show(v, el));
        list.append(el);
        if (i === 0 && window.innerWidth > 820) show(v, el);
      });
    };
    load();
  }

  // ------------------------------------------------------------ global events
  const refreshTimers = [];
  function scheduleRefresh() {
    refreshTimers.splice(0).forEach(clearInterval);
    const repeat = (fn, seconds) => refreshTimers.push(setInterval(fn, seconds * 1000));
    repeat(() => {
      if (document.visibilityState !== 'visible') return;
      if (App.ctl) App.ctl.poll();
      else if (App.view === 'todos') loadTodos(false);
    }, App.rules.poll_seconds);
    repeat(() => {
      if (document.visibilityState === 'visible' && App.view === 'notes' && !App.dragNote && !App.dragFolder && !App.select && $('#list-pane')) refreshTree();
    }, App.rules.tree_seconds);
    repeat(async () => {
      if (document.visibilityState !== 'visible' || !$('.tabs')) return;
      if (App.view === 'agents') { if (!document.querySelector('.overlay, .menu')) refreshAgents(false); return; }
      try { const me = await api('GET', '/api/me'); setAgentBadge((me.approvals || 0) + (me.inbox_unread || 0)); } catch (e) { /* offline */ }
    }, App.rules.badge_seconds);
  }
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden') { if (App.ctl) App.ctl.flushBeacon(); }
    else if (App.ctl) { App.ctl.poll(); if (App.view === 'notes') refreshTree(); }
    else if (App.view === 'todos') loadTodos(false);
  });
  window.addEventListener('pagehide', () => { if (App.ctl) App.ctl.flushBeacon(); });
  window.addEventListener('beforeunload', (e) => {
    if (App.ctl && App.ctl.dirty) { App.ctl.flushBeacon(); }
    if (App.ctl && (App.ctl.rich.pending() || App.ctl.conflictDoc)) { e.preventDefault(); e.returnValue = ''; }
  });
  document.addEventListener('keydown', (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') { e.preventDefault(); if (App.ctl) App.ctl.flush().then(() => App.ctl && !App.ctl.dirty && toast('已保存')); }
  });

  window.__nb = App;
  start();
})();

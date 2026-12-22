'use strict';

// Owned by the signed-in human. Secrets for existing providers are never sent to this page.
window.openNotebookSettings = async function ({ h, api, toast, applied }) {
  if (document.querySelector('.site-settings')) return;
  let settings;
  try { settings = await api('GET', '/api/settings'); }
  catch (e) { toast(e.message, true); return; }
  if (document.querySelector('.site-settings')) return;
  const v = settings.values;
  const button = (text, onclick, cls = 'btn') => h('button', { type: 'button', class: cls, text, onclick });
  const field = (text, control, hint) => h('label', { class: 'pref-field' },
    h('span', { text }), control, hint ? note(hint) : null);
  const note = text => h('small', { class: 'pref-note', text });
  const entry = (value = '', placeholder = '', type = 'text') =>
    h('input', { type, value, placeholder, spellcheck: 'false', autocomplete: type === 'password' ? 'new-password' : 'off' });
  const choice = (options, selected) => {
    const select = h('select', {}, ...options.map(([value, text]) => h('option', { value, text })));
    select.value = selected;
    return select;
  };
  const group = (...children) => h('div', { class: 'pref-group' }, ...children);
  const heading = text => h('h3', { text });
  const panel = (...children) => h('section', { class: 'pref-panel', hidden: true }, ...children);
  const line = (name, text) => h('div', { class: 'pref-detail' }, h('dt', { text: name }), h('dd', { text }));
  const names = { local: '本地存储', disabled: '关闭上传' };
  const label = p => p.display_name || names[p.name] || (p.name === 'qiniu' && p.bucket) || p.name;
  const profiles = settings.profiles;
  const storage = choice([...profiles.map(p => [p.name, label(p)]), ['disabled', names.disabled]], v.storage);
  const details = h('div');
  const gc = h('input', { type: 'checkbox', role: 'switch', checked: v.image_gc, 'aria-label': '自动清理图片' });
  const adding = h('div', { class: 'pref-adding', hidden: true });
  const provider = choice([['', '请选择接入协议'], ['s3', 'S3 兼容存储'], ['http', 'HTTP 图床'], ['qiniu', '七牛 Kodo 直传']], '');
  const extra = h('div');
  const providerName = entry('', '例如 photos');
  const add = button('＋ 添加存储', () => {
    adding.hidden = false;
    add.hidden = true;
    existing.hidden = true;
    providerName.focus();
    sync();
  });
  const cancelAdd = button('取消添加', () => {
    adding.hidden = true;
    existing.hidden = false;
    add.hidden = false;
    providerName.value = '';
    provider.value = '';
    buildProvider();
    sync();
  }, 'icon-btn');
  const existing = h('div', {}, field('新图片保存到', storage), details);
  function showProfile() {
    const p = profiles.find(row => row.name === storage.value);
    details.replaceChildren();
    if (!p) {
      details.append(note('关闭上传后，仍可查看旧图。自动清理也会暂停。'));
    } else if (p.type === 'local') {
      details.append(note('图片保存在记事本服务器上，使用登录会话或限时链接访问。'));
    } else {
      const list = h('dl', { class: 'pref-details' });
      if (p.bucket) list.append(line('存储桶', p.bucket), line('区域', p.region));
      if (p.prefix) list.append(line('前缀', p.prefix));
      if (p.upload_url) list.append(line('上传地址', p.upload_url));
      if (p.type === 'http') list.append(line('上传方式', p.method), line('下载来源', p.download_base));
      list.append(line('下载方式', p.type === 'http' ? (p.public ? '公开链接' : '本站代理') :
        p.domain ? (p.type === 'qiniu' ? '私有 CDN 签名' : '公开 CDN') : 'S3 限时签名'));
      if (p.type !== 'http') list.append(line('访问凭据', '已配置'));
      details.append(list);
    }
    gc.disabled = !p;
  }
  const inputs = new Map();
  function buildProvider() {
    inputs.clear();
    extra.replaceChildren();
    function input(key, title, placeholder, value = '', secret = false) {
      const control = entry(value, placeholder, secret ? 'password' : 'text');
      inputs.set(key, control);
      return field(title, control);
    }
    const kind = provider.value;
    if (!kind) return;
    if (kind === 's3' && !settings.s3_available) {
      extra.append(note('服务器需要安装 boto3 才能使用 S3。'));
      return;
    }
    if (kind === 'http') {
      const method = choice([['POST', 'POST · 表单上传'], ['PUT', 'PUT · 按路径上传']], 'POST');
      inputs.set('method', method);
      const postFields = group(input('file_field', '文件字段', '', 'file'), input('url_field', '返回地址字段', '', 'data.url'));
      method.onchange = () => { postFields.hidden = method.value !== 'POST'; };
      const visibility = choice([['0', '通过记事本访问'], ['1', '返回图床公开地址']], '0');
      inputs.set('public', visibility);
      extra.append(field('上传方式', method), postFields,
        input('upload_url', '上传地址', 'https://upload.example.org/api/images'),
        input('download_base', '下载地址前缀', 'https://images.example.org/uploads'),
        input('delete_base', '删除地址前缀（选填）', '留空由图床管理删除'),
        field('读取方式', visibility),
        input('authorization', '上传与删除认证头（选填）', 'Authorization 的完整值', '', true),
        input('read_authorization', '下载认证头（选填）', 'Authorization 的完整值', '', true));
    } else {
      const q = kind === 'qiniu';
      extra.append(group(input('bucket', '存储桶', 'Bucket'), input('region', '区域', 'Region', q ? 'cn-east-1' : 'us-east-1')));
      if (q) {
        extra.append(input('upload_url', '七牛上传地址', '', 'https://upload-z0.qiniup.com'),
          input('download_base', '私有下载域名（选填）', '留空使用 S3 限时签名'));
      } else {
        const style = choice([['auto', '自动'], ['path', '路径式'], ['virtual', '虚拟主机式']], 'auto');
        inputs.set('addressing_style', style);
        extra.append(input('endpoint', '服务地址（选填）', '留空使用 AWS 默认端点'),
          group(input('prefix', '对象前缀（选填）', 'notebook'), field('地址风格', style)),
          input('public_base', '公开 CDN 前缀（选填）', '仅用于允许公开访问的图片'));
      }
      extra.append(input('access_key', '访问密钥', 'Access Key', '', true), input('secret_key', '私密密钥', 'Secret Key', '', true));
    }
  }
  buildProvider();
  adding.append(group(field('存储类型', provider), field('配置名', providerName)), extra,
    note('保存后启用新配置，已有图片继续从原位置读取。'), cancelAdd);
  provider.addEventListener('change', buildProvider);
  storage.addEventListener('change', showProfile);
  showProfile();
  const images = panel(h('div', { class: 'pref-title' }, heading('图片存储'), add), existing, adding,
    note('切换存储只影响新上传的图片，不会搬动已有文件。'),
    h('label', { class: 'pref-toggle' }, h('span', {}, '自动清理图片', note('清理上传超过两天、且笔记与历史版本都不再引用的图片。')), gc));

  const cdn = panel(heading('CDN 与图源'));
  const domains = new Map();
  for (const p of profiles.filter(p => ['s3', 'qiniu'].includes(p.type))) {
    const input = entry(p.domain, 'https://images.example.org');
    domains.set(p.name, { input, before: p.domain });
    cdn.append(field(label(p) + (p.type === 'qiniu' ? '私有下载域名' : '公开 CDN 前缀'), input,
      p.type === 'qiniu' ? '使用已绑定该桶的七牛私有域名。留空使用 S3 限时签名。' : '填写后将返回公开地址，留空使用私有签名。'));
  }
  const base = entry(v.image_base_url, '默认使用本站地址');
  const sources = h('textarea', { rows: '3', spellcheck: 'false', placeholder: 'https://media.example.org', value: v.image_sources.join('\n') });
  cdn.append(field('本地与代理图片域名', base, '该域名需将 /api/images/file/ 转发至本站并保留签名参数。'),
    field('允许展示的外部图片源', sources, '每行一个 HTTPS 来源。仅加载这些来源的 Markdown 图片，留空不显示外链图片。'));

  const tz = entry(v.timezone, 'Asia/Shanghai');
  tz.setAttribute('list', 'pref-zones');
  const options = new Set(['Asia/Shanghai', 'Asia/Hong_Kong', 'Asia/Tokyo', 'America/New_York', 'Europe/London', 'UTC',
    ...((Intl.supportedValuesOf && Intl.supportedValuesOf('timeZone')) || [])]);
  const zones = h('datalist', { id: 'pref-zones' }, ...[...options].map(value => h('option', { value })));
  const time = entry(v.allday_time, '', 'time');
  const preview = h('div', { class: 'pref-preview' });
  function previewTime() {
    try {
      const current = new Intl.DateTimeFormat('zh-CN', { timeZone: tz.value.trim(), month: 'long', day: 'numeric',
        weekday: 'short', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).format(new Date());
      preview.replaceChildren(note('站点当前时间'), h('strong', { text: current }), note('全天事项将在当地时间 ' + (time.value || '—') + ' 提醒。'));
    } catch (e) { preview.replaceChildren(note('请从列表选择有效时区。')); }
  }
  previewTime();
  tz.addEventListener('input', previewTime);
  time.addEventListener('input', previewTime);
  const reminders = panel(heading('提醒时间'), preview, field('站点时区', tz), zones, field('全天事项提醒时间', time),
    note('变更时区会保留原日期和钟表时间，实际提醒时刻会随时区改变。日历订阅和 Agent 也会使用这里的设置。'));

  const url = entry(v.public_url, 'https://notes.example.org');
  const rows = h('div', { class: 'pref-rows' });
  function addLabel(k, title) {
    const key = entry(k, '来源标识');
    const text = entry(title, '显示名称');
    key.setAttribute('aria-label', '来源标识');
    text.setAttribute('aria-label', '显示名称');
    const remove = button('移除', () => { row.remove(); sync(); }, 'icon-btn');
    const row = h('div', { class: 'pref-row' }, key, text, remove);
    rows.append(row);
    return key;
  }
  Object.entries(v.source_labels).forEach(([key, title]) => addLabel(key, title));
  const general = panel(heading('站点与来源'), field('公开访问地址', url,
    '用于 Agent 邀请和日历订阅。请先配置好新域名和 HTTPS，修改这里不会切换服务器域名。'),
    h('div', { class: 'pref-title pref-sub' }, h('strong', { text: '提醒来源名称' }),
      button('＋ 添加来源', () => { addLabel('', '').focus(); sync(); }, 'icon-btn')),
    rows, note('左侧是写入方使用的来源标识，右侧是网页显示的名称。未设置时显示原标识。'));

  const sections = [images, cdn, reminders, general];
  const nav = h('nav', { 'aria-label': '设置分类' });
  const main = h('div', { class: 'pref-content' }, ...sections);
  function select(i) {
    sections.forEach((s, index) => {
      s.hidden = index !== i;
      nav.children[index].setAttribute('aria-pressed', String(index === i));
    });
    main.scrollTop = 0;
  }
  ['图片存储', 'CDN 与图源', '提醒时间', '站点与来源'].forEach((text, i) => {
    nav.append(button(text, () => select(i), 'pref-tab'));
  });
  select(0);
  const error = h('div', { class: 'pref-error', role: 'alert' });
  const password = entry('', '当前登录密码', 'password');
  password.autocomplete = 'current-password';
  password.setAttribute('aria-label', '当前登录密码');
  const verify = h('div', { class: 'pref-verify', hidden: true }, note('更改存储或访问地址需验证身份'), password);
  const save = button('保存设置', submit, 'btn btn-primary');
  const cancel = button('取消', close);
  const dismiss = button('✕', close, 'icon-btn');
  dismiss.setAttribute('aria-label', '关闭设置');
  const dialog = h('dialog', { class: 'site-settings', 'aria-labelledby': 'pref-title' },
    h('div', { class: 'pref-head' }, h('h2', { id: 'pref-title', text: '系统设置' }), dismiss),
    h('div', { class: 'pref-body' }, nav, main), verify, error,
    h('div', { class: 'pref-actions' }, cancel, save));
  let busy = false;
  function changes(validate) {
    const changed = {};
    const record = (key, value) => {
      if (JSON.stringify(value) !== JSON.stringify(v[key])) changed[key] = value;
    };
    if (!adding.hidden) {
      if (validate && !provider.value) throw new Error('请选择接入协议');
      const profile = { name: providerName.value.trim(), type: provider.value };
      for (const [key, input] of inputs) profile[key] = input.value.trim();
      changed.new_profile = profile;
    } else record('storage', storage.value);
    record('image_gc', gc.checked);
    record('public_url', url.value.trim());
    record('allday_time', time.value);
    record('timezone', tz.value.trim());
    record('image_base_url', base.value.trim());
    record('image_sources', sources.value.split(/\s+/).filter(Boolean));
    for (const [key, { input, before }] of domains) {
      if (before === input.value.trim()) continue;
      if (!changed.domains) changed.domains = {};
      changed.domains[key] = input.value.trim();
    }
    const labels = new Map();
    for (const row of rows.children) {
      const [key, title] = [...row.querySelectorAll('input')].map(input => input.value.trim());
      if (validate && (!key || !title || labels.has(key))) {
        select(3);
        throw new Error('请填写来源标识和显示名称，标识不能重复。');
      }
      labels.set(key, title);
    }
    record('source_labels', Object.fromEntries(labels));
    if (validate && 'timezone' in changed) {
      try { new Intl.DateTimeFormat('zh-CN', { timeZone: changed.timezone }); }
      catch (e) { select(2); throw new Error('请选择浏览器支持的时区。'); }
    }
    return changed;
  }
  function sync() {
    const patch = changes(false);
    verify.hidden = !['new_profile', 'domains', 'public_url', 'image_base_url'].some(key => key in patch);
    save.disabled = busy || !Object.keys(patch).length ||
      (!adding.hidden && provider.value === 's3' && !settings.s3_available);
    error.textContent = '';
  }
  function close() {
    if (busy || (Object.keys(changes(false)).length && !window.confirm('放弃尚未保存的设置？'))) return;
    dialog.close();
  }
  async function submit() {
    if (save.disabled || busy) return;
    try {
      const patch = changes(true);
      if (!verify.hidden && !password.value) {
        password.focus();
        throw new Error('请输入当前登录密码。');
      }
      busy = true;
      save.disabled = true;
      save.textContent = '保存中…';
      main.inert = true;
      const response = await api('PUT', '/api/settings', { version: settings.version, changes: patch,
        password: verify.hidden ? undefined : password.value });
      dialog.close();
      await applied(response.values, patch);
    } catch (e) {
      if (e.status === 401) dialog.close();
      error.textContent = e.message;
      password.value = '';
    } finally {
      busy = false;
      main.inert = false;
      save.textContent = '保存设置';
      save.disabled = !Object.keys(changes(false)).length;
    }
  }
  dialog.addEventListener('cancel', e => { e.preventDefault(); close(); });
  dialog.addEventListener('close', () => dialog.remove(), { once: true });
  dialog.addEventListener('input', sync);
  dialog.addEventListener('change', sync);
  dialog.addEventListener('keydown', e => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
      e.stopPropagation(); e.preventDefault(); submit();
    }
    if (e.key === 'Enter' && e.target === password) { e.preventDefault(); submit(); }
  });
  sync();
  document.body.append(dialog);
  dialog.showModal();
};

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
  const profiles = settings.profiles;
  const protocols = new Map(settings.protocols.map(p => [p.id, p]));
  const aliases = new Map(profiles.map(p => [p.name, p.display_name]));
  const label = p => aliases.get(p.name);
  const items = profiles.map(p => [p.name, label(p)]);
  const storage = choice([...items, ['disabled', '关闭上传']], v.storage);
  const target = choice(items, v.storage === 'disabled' ? profiles[0].name : v.storage);
  const displayName = entry('', '自定义名称，支持中文');
  const naming = field('存储名称', displayName);
  const delivery = new Map(profiles.map(p => [p.name,
    JSON.parse(JSON.stringify(settings.delivery[p.name] || { selected: null, routes: [] }))]));
  function updateNames() {
    aliases.set(storage.value, displayName.value);
    for (const list of [storage, target]) {
      for (const opt of list.options) {
        if (aliases.has(opt.value)) opt.textContent = aliases.get(opt.value) || '未命名';
      }
    }
  }
  displayName.addEventListener('input', updateNames);
  const details = h('div');
  const credentials = h('details', { class: 'pref-origin', hidden: true });
  const renewal = new Map();
  let renewalFor;
  function authFields(addInput, profile = {}) {
    return [
      group(addInput('authorization_name', '上传与删除认证头', '请求头名称', profile.auth_header || 'Authorization'),
        addInput('authorization', '上传与删除认证值', '选填', '', true)),
      group(addInput('read_authorization_name', '下载认证头', '请求头名称', profile.read_header || 'Authorization'),
        addInput('read_authorization', '下载认证值', '选填', '', true)),
    ];
  }
  function keyFields(addInput, protocol) {
    const fields = [addInput('access_key', '访问密钥', 'Access Key', '', true),
      addInput('secret_key', '私密密钥', 'Secret Key', '', true)];
    if (protocol === 's3') fields.push(addInput('session_token', '临时会话令牌（选填）', 'Session Token', '', true));
    return fields;
  }
  function prepareRenewal(profile) {
    if (renewalFor === profile?.name) return;
    renewalFor = profile?.name;
    renewal.clear();
    credentials.open = false;
    credentials.hidden = !profile?.managed;
    credentials.replaceChildren();
    if (!profile?.managed) return;
    const inputField = (key, title, placeholder, value = '', secret = false) => {
      const control = entry(value, placeholder, secret ? 'password' : 'text');
      renewal.set(key, control);
      return field(title, control);
    };
    credentials.append(h('summary', { text: '更新访问凭据' }),
      note(profile.type === 'http' ? '认证值留空会保留原凭据，填写新值时同时确认请求头名称。' :
        '请填写一对新密钥，旧值不会显示。临时令牌留空表示使用长期密钥。'),
      ...(profile.type === 'http' ? authFields(inputField, profile) : keyFields(inputField, profile.type)));
    if (profile.type === 'http') {
      const clear = h('input', { type: 'checkbox' });
      renewal.set('clear', clear);
      credentials.append(h('label', { class: 'check-line' }, clear, '清除本配置的上传和下载认证'));
      clear.onchange = () => {
        for (const control of renewal.values()) if (control !== clear) control.disabled = clear.checked;
      };
    }
  }
  const gc = h('input', { type: 'checkbox', role: 'switch', checked: v.image_gc, 'aria-label': '自动清理图片' });
  const adding = h('div', { class: 'pref-adding', hidden: true });
  const provider = choice([['', '请选择接入协议'], ...settings.protocols.map(p => [p.id, p.title])], '');
  const extra = h('div');
  const providerName = entry('', '例如 工作室相册');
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
  const existing = h('div', {}, group(field('新图片保存到', storage), naming), details, credentials);
  function showProfile() {
    const p = profiles.find(row => row.name === storage.value);
    prepareRenewal(p);
    details.replaceChildren();
    naming.hidden = !p;
    displayName.value = p ? label(p) : '';
    const cfg = p && delivery.get(p.name);
    const route = cfg && cfg.routes[cfg.selected];
    if (!p) {
      details.append(note('关闭上传后，仍可查看旧图。自动清理也会暂停。'));
    } else if (p.type === 'local') {
      details.append(note('图片保存在记事本服务器上，使用登录会话或限时链接访问。'));
      if (route) details.append(line('分发线路', route.label));
    } else {
      const list = h('dl', { class: 'pref-details' });
      list.append(line('接入协议', protocols.get(p.type).title));
      if (p.bucket) list.append(line('存储桶', p.bucket), line('区域', p.region));
      if (p.prefix) list.append(line('前缀', p.prefix));
      if (p.upload_url) list.append(line('上传地址', p.upload_url));
      if (p.type === 'http') list.append(line('上传方式', p.method), line('下载来源', p.download_base));
      list.append(line('下载方式', route ? route.label : p.type === 'http' ? (p.public ? '公开链接' : '本站代理') :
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
    const defaults = protocols.get(kind);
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
        ...authFields(input));
    } else {
      const q = kind === 'qiniu';
      extra.append(group(input('bucket', '存储桶', 'Bucket'), input('region', '区域', 'Region', defaults.region)));
      if (q) {
        extra.append(input('upload_url', '直传地址', '', defaults.upload_url),
          input('download_base', '私有下载域名（选填）', '留空使用 S3 限时签名'));
      } else {
        const style = choice([['auto', '自动'], ['path', '路径式'], ['virtual', '虚拟主机式']], 'auto');
        inputs.set('addressing_style', style);
        extra.append(input('endpoint', '服务地址（选填）', '留空使用 AWS 默认端点'),
          group(input('prefix', '对象前缀（选填）', 'notebook'), field('地址风格', style)),
          input('public_base', '公开 CDN 前缀（选填）', '仅用于允许公开访问的图片'));
      }
      extra.append(...keyFields(input, kind));
    }
  }
  buildProvider();
  adding.append(group(field('存储名称', providerName), field('接入协议', provider)), extra,
    note('保存后启用新配置，已有图片继续从原位置读取。'), cancelAdd);
  provider.addEventListener('change', buildProvider);
  storage.addEventListener('change', () => {
    showProfile();
    if (storage.value !== 'disabled') { target.value = storage.value; showDelivery(); }
  });
  showProfile();
  const images = panel(h('div', { class: 'pref-title' }, heading('图片存储'), add), existing, adding,
    note('切换存储只影响新上传的图片，不会搬动已有文件。'),
    h('label', { class: 'pref-toggle' }, h('span', {}, '自动清理图片', note('清理上传超过 ' + v.rules.orphan_days + ' 天且不再被引用的图片。保留时间可在「使用规则」修改。')), gc));

  const domains = new Map();
  for (const p of profiles.filter(p => 'domain' in p)) {
    domains.set(p.name, { input: entry(p.domain, 'https://images.example.org'), before: p.domain });
  }
  const base = entry(v.image_base_url, '默认使用本站地址');
  const routeChoice = h('select');
  const routeEditor = h('div');
  const original = h('details', { class: 'pref-origin' });
  const addRoute = button('＋ 添加 CDN', () => {
    const cfg = delivery.get(target.value);
    cfg.routes.push({ label: '', mode: 'proxy', base: '' });
    cfg.selected = cfg.routes.length - 1;
    showDelivery();
    routeEditor.querySelector('input').focus();
    sync();
  });
  const cdn = panel(h('div', { class: 'pref-title' }, heading('CDN 与图源'), addRoute),
    group(field('图片所属存储', target), field('当前分发线路', routeChoice)), routeEditor, original);
  function showDelivery() {
    const key = target.value;
    const p = profiles.find(x => x.name === key);
    const cfg = delivery.get(key);
    routeChoice.replaceChildren(h('option', { value: '', text: '原存储下载方式' }),
      ...cfg.routes.map((r, i) => h('option', { value: String(i), text: r.label || '新线路（待命名）' })));
    routeChoice.value = cfg.selected == null ? '' : String(cfg.selected);
    routeEditor.replaceChildren();
    original.replaceChildren(h('summary', { text: '原存储下载设置' }));
    original.hidden = !domains.has(key) && p.type !== 'local' && !(p.type === 'http' && !p.public);
    if (domains.has(key)) {
      const domain = domains.get(key);
      original.append(field(p.type === 'qiniu' ? '原协议私有下载域名' : '原存储公开 CDN 前缀', domain.input,
        p.type === 'qiniu' ? '仅用于已绑定存储桶的原协议签名域名。留空使用 S3 限时签名。' :
          '仅用于公开对象。留空使用 S3 限时签名。'));
    } else if (!original.hidden) {
      original.append(field('本地与代理图片共用域名', base, '独立线路优先。留空使用本站地址。'));
    }
    if (cfg.selected == null) {
      routeEditor.append(note('当前使用原有下载方式。可添加多条 CDN 线路，随时切换，不影响上传位置。'));
      return;
    }
    const r = cfg.routes[cfg.selected];
    const routeName = entry(r.label, '例如 国内加速');
    const endpoint = entry(r.base, 'https://cdn.example.org');
    const opts = [['proxy', '签名回源 · 私有图片']];
    if (p.type !== 'local') opts.push(['public', '对象直连 · 公开图片']);
    const mode = choice(opts, r.mode);
    const tip = note('');
    function describeRoute() {
      tip.textContent = r.mode === 'proxy' ?
        'CDN 回源到记事本 /api/images/file/，保留签名查询参数并关闭共享缓存。若填写路径前缀，回源时需去掉前缀。' :
        '直接拼接对象路径，不带签名。仅用于允许公开访问的内容，无法用于未开放的私有桶。';
    }
    routeName.oninput = () => {
      r.label = routeName.value.trim();
      routeChoice.selectedOptions[0].textContent = r.label || '新线路（待命名）';
    };
    endpoint.oninput = () => { r.base = endpoint.value.trim(); };
    mode.onchange = () => { r.mode = mode.value; describeRoute(); };
    const remove = button('移除线路', () => {
      cfg.routes.splice(cfg.selected, 1);
      cfg.selected = null;
      showDelivery();
      sync();
    }, 'icon-btn');
    describeRoute();
    routeEditor.append(group(field('CDN 名称', routeName), field('访问方式', mode)),
      field('CDN 地址', endpoint), tip, remove);
  }
  target.onchange = showDelivery;
  routeChoice.onchange = () => {
    delivery.get(target.value).selected = routeChoice.value === '' ? null : Number(routeChoice.value);
    showDelivery();
  };
  showDelivery();
  const sources = h('textarea', { rows: '3', spellcheck: 'false', placeholder: 'https://media.example.org', value: v.image_sources.join('\n') });
  cdn.append(field('允许展示的外部图片源', sources, '每行一个 HTTPS 来源。仅加载这些来源的 Markdown 图片，留空不显示外链图片。'));

  const tz = entry(v.timezone, 'IANA 时区名称');
  tz.setAttribute('list', 'pref-zones');
  const options = new Set([v.timezone, 'UTC',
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
  const presets = new Map();
  const preset = (key, label, hint = '多个数值用逗号分隔，留空移除这些预设。') => {
    const input = entry(v[key].join(', '));
    presets.set(key, input);
    return field(label, input, hint);
  };
  const workdays = ['MO','TU','WE','TH','FR','SA','SU'].map(day =>
    h('input', { type: 'checkbox', value: day, checked: v.workdays.includes(day) }));
  const workweek = h('fieldset', { class: 'pref-workdays' }, h('legend', { text: '工作日' }),
    h('div', {}, workdays.map((box, i) => h('label', {}, box, '周' + '一二三四五六日'[i]))),
    note('用于新建重复提醒。留空隐藏“工作日”选项，已有提醒的日期不变。'));
  const reminders = panel(heading('提醒时间'), preview, field('站点时区', tz), zones, field('全天事项提醒时间', time),
    workweek, preset('quick_days', '快捷日期（天）', '0 是今天，1 是明天。用逗号分隔，范围为 0 到 365，留空隐藏快捷按钮。'),
    preset('timed_alerts', '定时事项提前提醒（分钟）'), preset('day_alerts', '全天事项提前提醒（天）'),
    note('超出最大提前时间的预设不会出现在选项里。变更时区会保留原日期和钟表时间，实际提醒时刻会随时区改变。日历订阅和 Agent 也会使用这里的设置。'));

  const title = entry(v.title, '站点名称');
  const ownerName = entry(v.owner_name, '编辑者显示名');
  const replyFolder = entry(v.mail_folder, '新建回复文件夹的默认名称');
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
  const general = panel(heading('站点与来源'), field('站点名称', title),
    group(field('主人显示名', ownerName), field('回复文件夹默认名', replyFolder, '只在新建时使用，已有文件夹保留原名。')),
    field('公开访问地址', url,
    '用于 Agent 邀请和日历订阅。请先配置好新域名和 HTTPS，修改这里不会切换服务器域名。'),
    preset('delivery_days', '投递有效期选项（天）'),
    h('div', { class: 'pref-title pref-sub' }, h('strong', { text: '提醒来源名称' }),
      button('＋ 添加来源', () => { addLabel('', '').focus(); sync(); }, 'icon-btn')),
    rows, note('左侧是写入方使用的来源标识，右侧是网页显示的名称。未设置时显示原标识。'));

  const rules = panel(heading('使用规则'),
    note('缩短保留时间或减少版本数后，后续清理或保存会按新值执行，已清理的内容无法在网页恢复。'));
  const ruleFields = new Map();
  const groups = new Map();
  for (const rule of settings.rule_schema) {
    if (!groups.has(rule.group)) {
      const body = h('div', { class: 'pref-group pref-limits' });
      const section = h('details', { class: 'pref-rule', open: !groups.size },
        h('summary', { text: rule.group }), body);
      rules.append(section);
      groups.set(rule.group, body);
    }
    const control = entry(v.rules[rule.key], '', 'number');
    control.min = rule.minimum;
    control.max = rule.maximum;
    control.required = true;
    control.step = 1;
    groups.get(rule.group).append(field(rule.label + '（' + rule.unit + '）', control));
    ruleFields.set(rule.key, control);
  }
  const sections = [images, cdn, reminders, general, rules];
  const nav = h('nav', { 'aria-label': '设置分类' });
  const main = h('div', { class: 'pref-content' }, ...sections);
  function select(i) {
    if (i === 0) showProfile();
    sections.forEach((s, index) => {
      s.hidden = index !== i;
      nav.children[index].setAttribute('aria-pressed', String(index === i));
    });
    main.scrollTop = 0;
  }
  ['图片存储', 'CDN 与图源', '提醒时间', '站点与来源', '使用规则'].forEach((text, i) => {
    nav.append(button(text, () => select(i), 'pref-tab'));
  });
  select(0);
  const error = h('div', { class: 'pref-error', role: 'alert' });
  const password = entry('', '当前登录密码', 'password');
  password.autocomplete = 'current-password';
  password.setAttribute('aria-label', '当前登录密码');
  const verify = h('div', { class: 'pref-verify', hidden: true }, note('请验证身份以保存敏感设置'), password);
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
      if (validate && (!providerName.value.trim() || !provider.value)) {
        select(0); throw new Error('请填写存储名称并选择接入协议。');
      }
      const profile = { display_name: providerName.value.trim(), type: provider.value };
      for (const [key, input] of inputs) profile[key] = input.value.trim();
      changed.new_profile = profile;
    } else {
      record('storage', storage.value);
      const clear = renewal.get('clear')?.checked;
      if (renewalFor && (clear || [...renewal.values()].some(ctrl => ctrl.type === 'password' && ctrl.value))) {
        changed.credentials = { name: renewalFor };
        if (clear) changed.credentials.clear = '1';
        else for (const [key, ctrl] of renewal) if (key !== 'clear') changed.credentials[key] = ctrl.value.trim();
      }
    }
    for (const p of profiles) {
      if (label(p).trim() !== p.display_name) {
        if (!changed.aliases) changed.aliases = {};
        changed.aliases[p.name] = label(p).trim();
      }
      const cfg = delivery.get(p.name);
      const before = settings.delivery[p.name] || { selected: null, routes: [] };
      if (validate) {
        const invalid = cfg.routes.findIndex(r => !r.label || !r.base);
        if (invalid !== -1) {
          target.value = p.name;
          cfg.selected = invalid;
          showDelivery();
          select(1);
          throw new Error('请补全 CDN 名称和地址，或移除未使用的线路。');
        }
      }
      if (JSON.stringify(cfg) !== JSON.stringify(before)) {
        if (!changed.delivery) changed.delivery = {};
        changed.delivery[p.name] = cfg;
      }
    }
    record('image_gc', gc.checked);
    record('title', title.value.trim());
    record('owner_name', ownerName.value.trim());
    record('mail_folder', replyFolder.value.trim());
    record('public_url', url.value.trim());
    for (const [key, control] of ruleFields) {
      if (validate && !control.checkValidity()) {
        select(sections.indexOf(rules));
        control.closest('details').open = true;
        control.focus();
        throw new Error('请填写 ' + control.min + ' 至 ' + control.max + ' 之间的整数。');
      }
      if (control.valueAsNumber !== v.rules[key]) {
        if (!changed.rules) changed.rules = {};
        changed.rules[key] = control.valueAsNumber;
      }
    }
    record('allday_time', time.value);
    record('workdays', workdays.filter(box => box.checked).map(box => box.value));
    for (const [key, input] of presets) {
      const durations = input.value.split(/[，,、；;\s]+/).filter(Boolean).map(Number);
      const quick = key === 'quick_days';
      if (validate && durations.some(n => !Number.isSafeInteger(n) || (quick ? n < 0 || n > 365 : n < 1))) {
        select(key === 'delivery_days' ? 3 : 2);
        input.focus();
        throw new Error(quick ? '快捷日期请填写 0 到 365 之间的整数。' : '提醒和投递预设请填写正整数。');
      }
      record(key, [...new Set(durations)].sort((a, b) => a - b));
    }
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
    verify.hidden = !['credentials', 'rules', 'new_profile', 'delivery', 'domains', 'public_url', 'image_base_url'].some(key => key in patch);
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

'use strict';
const $ = id => document.getElementById(id);
function node(tag, cls = '', text = '') {
  const el = document.createElement(tag);
  el.className = cls;
  el.textContent = text;
  return el;
}
const paths = {
  pulse: 'M2 12h5l3-9 4 18 3-9h5', up:'M12 20V4m-7 7 7-7 7 7',
  inbox:'M3 4h18v16H3zM3 14h5l2 3h4l2-3h5', chat:'M3 4h18v13H9l-6 4V4ZM7 9h10m-10 4h6',
  sail: 'M11 3 3 16h8V3Zm3 4v9h6L14 7ZM2 19l3 2h14l3-2H2Z',
  refresh: 'M20 10a8 8 0 1 0-1 7M20 4v6h-6', logout: 'M10 4H4v16h6M10 12h11m-5-5 5 5-5 5',
  right: 'm9 5 7 7-7 7', left: 'm15 5-7 7 7 7', down: 'm6 9 6 6 6-6',
  people: 'M2 20v-2a5 5 0 0 1 5-5h4a5 5 0 0 1 5 5v2M5.5 7a3.5 3.5 0 1 0 7 0 3.5 3.5 0 1 0-7 0M16 4a3.5 3.5 0 0 1 0 7m2 3q4 1 4 6',
  clock: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 7v5l3 2',
  check: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M8 12l3 3 5-6',
  search: 'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0m-2 5 6 6',
  filter: 'M3 5h18l-7 8v5l-4 2v-7L3 5Z', lines: 'M4 5h16M4 12h16M4 19h10',
  copy: 'M9 9h11v12H9zM15 6V3H4v12h2', external: 'M10 4H4v16h16v-6M13 3h8v8M21 3 10 14'
};
function icon(name) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  const path = document.createElementNS(ns, 'path');
  for (const [key, value] of Object.entries({viewBox:'0 0 24 24', fill:'none', stroke:'currentColor',
    'stroke-width':'1.8', 'stroke-linecap':'round', 'stroke-linejoin':'round', 'aria-hidden':'true'})) svg.setAttribute(key, value);
  path.setAttribute('d', paths[name]);
  svg.append(path);
  return svg;
}
document.querySelectorAll('[data-icon]').forEach(el => el.append(icon(el.dataset.icon)));
function button(text, action, cls = 'link') {
  const el = node('button', cls, text);
  el.type = 'button';
  el.onclick = action;
  return el;
}
const lanes = [...$('lanes').children];
lanes.forEach(el => el.append(node('small')));
const depth = new Map(), details = new Map(), pending = new Set();
const pageSize = 15;
let people = [], csrf = '', lane = 'all', page = 1, epoch = 0, timer, refreshing = false;
function toast(message, undo) {
  clearTimeout(timer);
  $('toast').textContent = message;
  if (undo) $('toast').append(button('撤销', () => { $('toast').hidden = true; undo(); }));
  $('toast').hidden = false;
  timer = setTimeout(() => $('toast').hidden = true, 5500);
}
function showLogin(message = '') {
  epoch++;
  csrf = '';
  resetMonitor();
  people = [];
  depth.clear(); details.clear(); pending.clear();
  $('rows').replaceChildren();
  $('query').value = '';
  $('key').value = '';
  $('state').value = lane = 'all';
  $('depth').value = '0'; page = 1;
  $('desk').hidden = $('tools').hidden = $('loading').hidden = $('toast').hidden = true;
  $('login').hidden = false;
  $('error').textContent = message;
  $('key').focus();
}
async function api(path, body) {
  const version = epoch;
  const headers = {'X-Panel':'1'};
  if (csrf) headers['X-CSRF'] = csrf;
  let response;
  try {
    response = await fetch('/api/' + path, {method:body === undefined ? 'GET' : 'POST', body, headers,
      signal:AbortSignal.timeout(20000), cache:'no-store'});
  } catch { throw Error('连接中断，请刷新重试'); }
  if (response.status === 401 && path !== 'login') {
    if (epoch === version) showLogin(csrf ? '登录已过期，请重新输入访问码' : '');
    throw Error('');
  }
  if (!response.ok) throw Error(({401:'访问码不正确', 403:'请刷新页面后重试', 404:'联系人已变更，请刷新',
    429:'尝试次数较多，请稍后再试'})[response.status] || '暂时无法读取名单，请稍后重试');
  return response.json();
}
function busy() {
  $('refresh').disabled = $('logout').disabled = refreshing || pending.size > 0;
  document.querySelectorAll('.mark input').forEach(input => input.disabled = refreshing || pending.has(+input.value));
}
async function refresh() {
  if (refreshing || pending.size) return;
  const version = epoch;
  refreshing = true; busy();
  try {
    const result = await api('people');
    if (version !== epoch) return;
    epoch++;
    details.clear();
    csrf = result.csrf;
    people = result.people;
    selectView(location.hash === '#status');
    updateStatus();
    $('login').hidden = $('loading').hidden = $('toast').hidden = true;
    $('desk').hidden = $('tools').hidden = false;
    render();
  } catch (e) {
    if (version !== epoch) return;
    if (csrf) toast(e.message);
    else {
      $('login').hidden = true;
      $('loading').hidden = false;
      $('loading').replaceChildren(e.message, button('重试', refresh));
    }
  } finally { refreshing = false; busy(); }
}
$('sign').onsubmit = async event => {
  event.preventDefault();
  const submit = $('sign').querySelector('button');
  submit.disabled = true; $('error').textContent = '';
  try {
    await api('login', $('key').value.trim());
    $('key').value = '';
    await refresh();
  } catch (e) { $('error').textContent = e.message; }
  finally { submit.disabled = false; }
};
$('refresh').onclick = () => $('monitor').hidden ? refresh() : updateStatus();
$('logout').onclick = async () => {
  refreshing = true; busy();
  try { await api('logout', ''); showLogin(); }
  catch (e) { if (csrf) toast('退出失败，请重试'); }
  finally { refreshing = false; busy(); }
};
function renderDetail(box, person, data, level, expand) {
  const meta = node('div', 'meta');
  meta.append(node('span', '', '#' + String(person.number).padStart(2, '0')));
  if (data.username) {
    const handle = '@' + data.username;
    const copy = button(handle, async () => {
      try { await navigator.clipboard.writeText(handle); toast('已复制用户名'); }
      catch { window.prompt('请手动复制用户名', handle); }
    });
    copy.title = '复制用户名'; copy.append(icon('copy'));
    const link = node('a', '', '打开 Telegram');
    link.href = 'https://t.me/' + encodeURIComponent(data.username);
    link.target = '_blank'; link.rel = 'noopener noreferrer';
    meta.append(copy, link);
  } else meta.append('无公开用户名');
  box.replaceChildren(meta);
  if (!data.notes.length) box.append(node('p', 'note', '历史联系人，暂无留存证据'));
  for (const [label, text] of data.notes) {
    const note = node('p', 'note');
    note.append(node('span', label === '下游客户' ? 'tag down' : 'tag', label), text);
    box.append(note);
  }
  if (!data.fields.length && !data.sources.length) return;
  if (level === 1) {
    box.append(button('展开详情与来源', () => expand(2)));
    return;
  }
  if (data.fields.length) {
    const facts = node('div', 'facts');
    for (const [label, value, kind, time] of data.fields) {
      const fact = node('div', 'fact');
      fact.append(node('strong', '', label + '　'), value, node('small', '', [kind,time].filter(Boolean).join(' · ')));
      facts.append(fact);
    }
    box.append(facts);
  }
  if (data.sources.length) box.append(node('h3', '', `来源与原话 · ${data.sources.length}`));
  for (const item of data.sources) {
    const quote = node('div', 'quote', item.quote || '暂无原话');
    const info = node('small', '', [item.lane, item.group, item.kind, item.time].filter(Boolean).join(' · '));
    if (/^https:\/\/t\.me\/[a-zA-Z0-9_]+\/\d+$/.test(item.link)) {
      const link = node('a', '', '打开原消息');
      link.href = item.link; link.target = '_blank'; link.rel = 'noopener noreferrer';
      link.append(icon('external')); info.append(link);
    }
    quote.append(info); box.append(quote);
  }
  box.append(button('收起详情', () => expand(1)));
}
function rowFor(person) {
  const id = person.number;
  const card = node('article', 'person');
  card.classList.toggle('contacted', person.contacted);
  const row = node('div', 'row'), box = node('div', 'detail');
  const toggle = button('', () => expand(box.hidden ? 2 : 0), 'toggle');
  const avatar = node('span', 'avatar a' + id % 6, Array.from(person.name)[0]);
  avatar.setAttribute('aria-hidden', 'true');
  toggle.append(icon('right'), avatar, node('span', 'nickname', person.name));
  toggle.title = person.name; box.id = 'detail-' + id;
  toggle.setAttribute('aria-controls', box.id);
  const mark = node('label', 'mark'), input = node('input');
  input.type = 'checkbox'; input.value = id; input.checked = person.contacted;
  input.disabled = refreshing || pending.has(id);
  input.setAttribute('aria-label', person.name + ' 已联系');
  input.onchange = () => change(person, input.checked);
  mark.append(input); row.append(toggle, mark); card.append(row, box);
  let revision = 0;
  async function expand(level) {
    const current = ++revision;
    depth.set(id, level);
    card.classList.toggle('open', !!level);
    toggle.setAttribute('aria-expanded', String(!!level));
    box.hidden = !level;
    if (!level) return;
    box.textContent = '正在读取详情…';
    if (!details.has(id)) details.set(id, api('people/' + id));
    const request = details.get(id);
    try {
      const data = await request;
      if (current === revision && box.isConnected) renderDetail(box, person, data, level, expand);
    } catch (e) {
      if (details.get(id) === request) details.delete(id);
      if (current === revision && box.isConnected) box.replaceChildren(e.message, button('重试', () => expand(level)));
    }
  }
  const initial = depth.get(id) ?? Number($('depth').value);
  expand(initial);
  return card;
}
function stats() {
  $('total').textContent = people.length;
  const done = people.filter(p => p.contacted).length;
  $('done').textContent = done; $('todo').textContent = people.length - done;
}
async function change(person, value) {
  if (pending.has(person.number) || refreshing || !csrf) return;
  const version = epoch;
  pending.add(person.number); busy();
  try {
    const result = await api(`people/${person.number}/${value ? 'contact' : 'restore'}`, '');
    if (version !== epoch) return;
    person.contacted = result.contacted;
    if ($('state').value === 'all') stats();
    else render();
    toast(value ? '已标为已联系' : '已恢复为未联系', () => change(person, !value));
  } catch (e) { if (version === epoch) toast('保存未确认，请刷新核对'); }
  finally {
    if (version === epoch) {
      const input = $('rows').querySelector(`input[value="${person.number}"]`);
      if (input) {
        input.checked = person.contacted;
        input.closest('.person').classList.toggle('contacted', person.contacted);
      }
      pending.delete(person.number); busy();
    }
  }
}
function render() {
  stats();
  for (const el of lanes) {
    const key = el.dataset.lane;
    el.setAttribute('aria-pressed', String(key === lane));
    el.lastElementChild.textContent = people.filter(p => key === 'all' || p[key]).length;
  }
  const q = $('query').value.trim().toLowerCase(), state = $('state').value;
  const matches = people.filter(p => (lane === 'all' || p[lane]) && (state === 'all' || p.contacted === (state === 'done')) &&
    (p.name.toLowerCase().includes(q) || (p.username && ('@' + p.username).toLowerCase().includes(q))));
  const n = matches.length, pages = Math.max(1, Math.ceil(n / pageSize));
  page = Math.max(1, Math.min(page, pages));
  const start = (page - 1) * pageSize;
  $('count').textContent = `联系人 · ${n} 人`;
  $('range').textContent = n ? `${start + 1} – ${Math.min(start + pageSize,n)} / ${n} 人` : '0 人';
  $('prev').disabled = page === 1; $('next').disabled = page === pages;
  $('page').textContent = `${page} / ${pages}`;
  $('rows').replaceChildren(...matches.slice(start,start + pageSize).map(rowFor));
  if (!n) {
    const empty = node('div', 'empty', people.length ? '没有符合条件的联系人' : '还没有联系人');
    if (people.length) empty.append(button('清空筛选', () => { lane = $('state').value = 'all'; $('query').value = ''; filter(); }));
    $('rows').append(empty);
  }
}
function filter() { page = 1; render(); }
lanes.forEach(el => el.onclick = () => { lane = el.dataset.lane; filter(); });
$('query').oninput = $('state').onchange = filter;
$('depth').onchange = () => { depth.clear(); render(); };
function go(delta) {
  page += delta; render();
  document.querySelector('.book').scrollIntoView({block:'start'});
  $('rows').querySelector('.toggle')?.focus({preventScroll:true});
}
$('prev').onclick = () => go(-1); $('next').onclick = () => go(1);
const modes = {
  stopped: ['已按指令停止','没有采集群消息或发送通知。联系名单仍可使用。','quiet'],
  offline: ['未运行','没有检测到运行中的机器人，也没有可核对的停机记录。','quiet'],
  unexpected: ['疑似异常退出','检测不到机器人进程，也没有收到停止指令的记录。','danger'],
  stale: ['疑似卡住','进程仍在，但心跳超过 15 分钟未更新。','danger'],
  stopping: ['正在停止','已收到停止指令，正在等待后台任务结束。','warn'],
  unknown: ['状态待核实','进程仍在，暂时读不到有效的心跳。','warn'],
  paused: ['筛选已暂停','机器人进程仍在，群消息筛选已暂停。','warn'],
  starting: ['正在启动','','quiet'], degraded: ['部分环节异常','','warn'], healthy: ['运行正常','','good']
};
let monitoring = null;
function resetMonitor() {
  monitoring = null;
  for (const id of ['activity','heartbeat','checked','metrics','alerts','events','bot']) $(id).replaceChildren();
  $('condition').textContent = '正在读取…';
  $('readings').hidden = true;
}
function selectView(status) {
  $('monitor').hidden = !status;
  $('contacts').hidden = status;
  $('contactsTab').setAttribute('aria-pressed', String(!status));
  $('statusTab').setAttribute('aria-pressed', String(status));
  document.title = (status ? '运行状态' : '联系名单') + ' · tgdsh';
}
$('statusTab').onclick = $('bot').onclick = () => {location.hash = 'status'; selectView(true); updateStatus();};
$('contactsTab').onclick = () => {location.hash = 'contacts'; selectView(false);};
window.addEventListener('hashchange', () => selectView(location.hash === '#status'));
function formatTime(value) {
  return value ? new Date(value * 1000).toLocaleString('zh-CN', {hour12:false}) : '暂无记录';
}
function renderMonitor(s) {
  const [label, reason, tone] = modes[s.state];
  const historical = ['unexpected','stopped','offline','stale','unknown'].includes(s.state);
  $('bot').textContent = $('condition').textContent = label;
  $('monitor').dataset.tone = $('bot').dataset.tone = tone;
  $('checked').textContent = '检查于 ' + formatTime(s.checked).split(' ').pop();
  $('activity').textContent = reason || (s.phase + (s.upstreamBusy ? ' · 上游正在检查队列' : ''));
  $('heartbeat').textContent = '最近心跳　' + formatTime(s.heartbeat);
  $('readings').hidden = !s.heartbeat;
  if (!s.heartbeat) return;
  $('scope').textContent = historical ? '最后一次运行记录' : '任务概览';
  const count = n => n == null ? '—' : n.toLocaleString('zh-CN');
  const enabled = val => val == null ? '未知' : val ? '已启用' : '已关闭';
  function tile(symbol, title, value, name, lines) {
    const el = node('div','metric'), head = node('div','metricTitle',title);
    head.prepend(icon(symbol));
    el.append(head,node('b','',count(value)),node('span','',name));
    for (const [key,val] of lines) {
      const row = node('div','measure',key);
      row.append(node('strong','',val)); el.append(row);
    }
    return el;
  }
  $('metrics').replaceChildren(
    tile('inbox','群消息采集',s.groups,'个群',[['监听异常',count(s.failedGroups)],['最近补读消息',count(s.stored)]]),
    tile('up','上游筛选',s.upPending,'条待处理',[['筛选开关',enabled(s.upstream)],['其中处理失败',count(s.upFailed)],['此前 24 小时复核',count(s.upReviewed)]]),
    tile('down','下游筛选',s.jevPending,'条待初筛',[['筛选开关',enabled(s.downstream)],['待模型复核',count(s.reviewPending)],['最近一批消息',count(s.batch)]]),
    tile('chat','运营私聊',s.chatPending,'条待回复',[['私聊入口',enabled(s.operator)],['上批新增下游通知',count(s.leads)]])
  );
  $('alerts').hidden = !s.issues.length;
  $('alerts').replaceChildren(node('h2','',historical ? '上次记录的异常' : '需要留意'),...s.issues.map(issue=>node('p','',issue)));
  const events = [[s.started,'机器人启动'],[s.lastGroup,'实时群消息入库'],[s.lastHistory,'完成群历史补读检查'],
    [s.lastBatch,'完成下游批次处理'],[s.lastUpstream,'处理上游线索'],[s.phaseSince,s.phase]]
    .filter(([when])=>when).sort((a,b)=>b[0]-a[0]);
  $('events').hidden = !events.length;
  $('events').replaceChildren(node('h2','','最近活动'),...events.map(([when,desc])=>{
    const row = node('div','event',desc);row.append(node('time','',formatTime(when)));return row;
  }));
}
async function updateStatus() {
  const version = epoch;
  if (!csrf || monitoring === version) return;
  monitoring = version;
  try {
    const data = await api('status');
    if (version === epoch) renderMonitor(data);
  } catch (e) {
    if (version !== epoch) return;
    $('bot').textContent = $('condition').textContent = '状态不可用';
    $('monitor').dataset.tone = $('bot').dataset.tone = 'warn';
    $('activity').textContent = '无法连接状态服务，稍后自动重试。';
    $('heartbeat').textContent = $('checked').textContent = '';
    $('readings').hidden = true;
  } finally { if (monitoring === version) monitoring = null; }
}
setInterval(() => { if (!document.hidden) updateStatus(); }, 10000);
document.addEventListener('visibilitychange', () => { if (!document.hidden) updateStatus(); });
refresh();

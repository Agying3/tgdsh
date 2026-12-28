'use strict';
const $ = id => document.getElementById(id);
function node(tag, cls = '', text = '') {
  const el = document.createElement(tag);
  el.className = cls;
  el.textContent = text;
  return el;
}
const paths = {
  sun:'M17 12a5 5 0 1 1-10 0 5 5 0 0 1 10 0M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5',
  moon:'M20.5 14A9 9 0 0 1 10 3.5 9 9 0 1 0 20.5 14ZM17 3v5m-2.5-2.5h5',
  plane:'M2 10 22 3l-4 18-8-6-4 3 1-5 11-7-9 8z',
  qr:'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h3v3h4v4h-3m-4-3v3m7-7v1',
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
// Original 16 × 16 desktop sprites. Only fixed paths enter SVG, never model output.
const spritePaths = {
  folder: ['M1 2h6v1h1v1h7v10H1z','M2 3h4v1h1v1h7v8H2z','M2 6h12v7H2z','M3 7h10v1H3z','M8 9h2v1h1V9h2v2h-1v1h-1v1h-1v-1H9v-1H8z'],
  pulse: ['M2 1h12v1h1v10h-1v1H9v1h3v1H4v-1h3v-1H2v-1H1V2h1z','M2 2h12v10H2z','M3 3h10v7H3z','M3 3h1v6H3zM4 3h8v1H4z','M3 7h3V5h1V4h1v2h1v2h1V7h3v1h-2v1H9V8H8V6H7v2H3z'],
  mail: ['M0 3h16v11H0z','M1 4h14v9H1z','M1 6h2v1h2v1h2v1h2V8h2V7h2V6h2v7H1z','M1 4h14v1H1z','M1 5h2v1h2v1h2v1h2V7h2V6h2V5h2v1h-2v1h-2v1H9v1H7V8H5V7H3V6H1z'],
  bin: ['M6 1h4v2h5v2h-1v1h-1v8h-1v1H4v-1H3V6H2V5H1V3h5z','M2 4h12v1H2zM4 6h8v8H4z','M5 7h7v7H5z','M5 7h1v6H5z','M7 7h1v6H7zM10 7h1v6h-1z'],
  copy: ['M1 1h10v3h3v1h1v10H5v-3H1z','M2 2h8v9H2zM6 5h8v9H6z','M3 3h6v1H5v6H3zM7 6h6v7H7z','M7 6h5v1H7z','M8 8h4v1H8zM8 10h3v1H8z'],
  bolt: ['M9 0h4v2h-1v2h-1v2h4v2h-2v2h-2v2H9v2H7v2H3v-2h1v-2h1v-2H1V8h2V6h2V4h2V2h2z','M9 2h2v2h-1v3h3v1h-1v1h-2v2H8v2H6v1H5v-2h1V9H3V8h1V7h2V5h2V3h1z','M7 8h5v1h-2v2H8v2H6v-1h1z','M9 3h1v2H9zM7 5h2v1H7z'],
  chat: ['M2 1h12v1h2v10h-2v1H7v1H5v1H2v-3H0V2h2z','M2 2h12v1h1v8h-1v1H6v1H4v1H3v-3H1V3h1z','M2 3h12v8H2z','M3 4h2v1H3z','M5 5h2v1h2V5h2v3h-1v1H9v1H7V9H6V8H5z'],
  disk: ['M1 1h12v1h1v1h1v12H1z','M2 2h10v1h1v1h1v10H2z','M2 6h12v8H2z','M4 2h7v4H4zM4 9h8v5H4z','M8 2h2v3H8zM5 10h6v1H5zM5 12h4v1H5z']
};
function sprite(name) {
  const ns = 'http://www.w3.org/2000/svg', svg = document.createElementNS(ns,'svg');
  const colors = ['#4c335f','#fffaff',name === 'bolt' ? '#ffc635' : 'var(--sprite-fill,#ffb4da)','#fff','#75438b'];
  svg.setAttribute('viewBox','0 0 16 16'); svg.setAttribute('aria-hidden','true');
  svg.setAttribute('class','deskSprite');
  spritePaths[name].forEach((d,i) => {
    const path = document.createElementNS(ns,'path');
    path.setAttribute('d',d); path.setAttribute('fill',colors[i]); svg.append(path);
  });
  return svg;
}
document.querySelectorAll('[data-sprite]').forEach(el => el.replaceWith(sprite(el.dataset.sprite)));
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
// 菜单放在浏览器顶层，避免被详情滚动区和通知弹窗裁掉。
function choicePicker(label, entries, value, onChange) {
  const picker = node('div','picker');
  const trigger = button('', null, 'choiceTrigger');
  const caption = node('span'), arrow = node('i','chevron');
  arrow.setAttribute('aria-hidden','true');
  trigger.append(caption,arrow);
  const menu = node('div','identity-menu choiceMenu');
  menu.popover = 'auto';
  menu.id = 'choices-' + (++choiceId);
  menu.setAttribute('role','listbox');
  menu.setAttribute('aria-label',label);
  trigger.setAttribute('aria-haspopup','listbox');
  trigger.setAttribute('aria-controls',menu.id);
  trigger.setAttribute('aria-expanded','false');
  picker.append(trigger,menu);
  let current = Math.max(0, entries.findIndex(([key]) => key === value));
  function select(index) {
    current = index;
    caption.textContent = trigger.title = entries[index][1];
    trigger.setAttribute('aria-label',label + '，' + trigger.title);
    options.forEach((item,i) => item.setAttribute('aria-selected',String(i === index)));
  }
  const options = entries.map(([key,text],index) => {
    const item = button(text, () => {
      select(index);
      menu.hidePopover();
      trigger.focus({preventScroll:true});
      onChange(key);
    }, 'choiceOption');
    item.setAttribute('role','option');
    item.tabIndex = -1;
    menu.append(item);
    return item;
  });
  select(current);
  function position() {
    const rect = trigger.getBoundingClientRect();
    const below = innerHeight - rect.bottom - 14, above = rect.top - 14;
    const up = above > below && below < 280;
    menu.dataset.side = up ? 'above' : 'below';
    menu.style.width = rect.width + 'px';
    menu.style.left = rect.left + 'px';
    menu.style.maxHeight = Math.min(280,Math.max(above,below)) + 'px';
    menu.style.top = (up ? rect.top - menu.offsetHeight - 5 : rect.bottom + 5) + 'px';
  }
  function focusOption(index) {
    options[index].focus({preventScroll:true});
    options[index].scrollIntoView({block:'nearest'});
  }
  function open() {
    menu.showPopover({source:trigger});
    position();
    focusOption(current);
  }
  trigger.popoverTargetElement = menu;
  trigger.onclick = event => {
    event.preventDefault();
    if (menu.matches(':popover-open')) menu.hidePopover(); else open();
  };
  menu.onbeforetoggle = event => trigger.setAttribute('aria-expanded',String(event.newState === 'open'));
  picker.onkeydown = event => {
    const index = options.indexOf(event.target);
    if (event.key === 'Escape' && menu.matches(':popover-open')) {
      event.preventDefault();
      menu.hidePopover();
      trigger.focus({preventScroll:true});
    } else if (['ArrowDown','ArrowUp','Home','End'].includes(event.key)) {
      event.preventDefault();
      if (index < 0) open();
      else if (event.key === 'Home') focusOption(0);
      else if (event.key === 'End') focusOption(options.length - 1);
      else focusOption((index + (event.key === 'ArrowUp' ? -1 : 1) + options.length) % options.length);
    } else if (event.key === 'Tab' && index >= 0) {
      menu.hidePopover();
      trigger.focus({preventScroll:true});
    }
  };
  return picker;
}
let choiceId = 0;
function dismissChoices(event) {
  const menu = document.querySelector('.choiceMenu:popover-open');
  if (menu && !menu.contains(event.target instanceof Node ? event.target : null)) menu.hidePopover();
}
window.addEventListener('resize',dismissChoices);
document.addEventListener('scroll',dismissChoices,true);
function toast(message, undo) {
  clearTimeout(timer);
  if ($('toast').firstChild !== message) $('toast').replaceChildren(message);
  if (undo) {
    const action = button('撤销', () => {
      if (saving || refreshing || $('toast').hidden || !action.isConnected) return;
      const seal = $('toast').querySelector('.contactStamp');
      if (seal && !reduced.matches) {
        const lift = seal.animate([{opacity:1,transform:'rotate(-4deg)'},
          {opacity:0,transform:'translateY(-10px) scale(1.14) rotate(-10deg)'}],{duration:140,easing:'ease-in',fill:'forwards'});
        action.disabled = true;
        lift.onfinish = () => { if (action.isConnected) $('toast').hidden = true; };
      } else $('toast').hidden = true;
      undo();
    });
    // 左滑后立刻轻点，移动浏览器可能只派发触摸事件。仅接管按钮内的单指轻触。
    let start;
    action.ontouchstart = e => { start = e.touches.length === 1 ? e.touches[0] : null; };
    action.addEventListener('touchend', e => {
      const end = e.changedTouches[0];
      if (!start || e.touches.length || start.identifier !== end.identifier ||
          Math.hypot(end.clientX-start.clientX,end.clientY-start.clientY) > 10 ||
          document.elementFromPoint(end.clientX,end.clientY) !== action) return;
      if (e.cancelable) e.preventDefault();
      action.click();
    }, {passive:false});
    $('toast').append(action);
  }
  $('toast').hidden = false;
  timer = setTimeout(() => $('toast').hidden = true, 5500);
}
async function api(path, body) {
  const version = epoch;
  const headers = {'X-Panel':'1'};
  if (path === 'people') headers['X-Roster-Snapshot'] = '1';
  if (csrf) headers['X-CSRF'] = csrf;
  let response;
  try {
    response = await fetch('/api/' + path, {method:body === undefined ? 'GET' : 'POST', body,
      headers:{...headers,...(body !== undefined && typeof body === 'string' ? {'Content-Type':'application/json'} : {})},
      signal:AbortSignal.timeout(20000), cache:'no-store'});
  } catch { throw Error('连接中断，请刷新重试'); }
  if (response.status === 401 && path !== 'login') {
    if (epoch === version) showLogin(csrf ? '登录已过期，请重新登录' : '');
    throw Error('');
  }
  if (!response.ok) {
    let detail = {}; try { detail = await response.json(); } catch {}
    throw Error(detail.error || ({401:'用户名或密码不正确', 403:'当前账号无权执行此操作', 404:'联系人已变更，请刷新',
      429:'尝试次数较多，请稍后再试'})[response.status] || '暂时无法完成操作，请稍后重试');
  }
  return response.json();
}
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
let monitoring = null, savedMode = null, controlling = false;
let policyRequest = null, lastStatus = null, awaitingControl = null, syncTimer;
const modeNames = {both:'上下游同时筛选',upstream:'只找上游',downstream:'只找下游'};
const upCheck = $('findUpstream'), downCheck = $('findDownstream');
function directionMode(up, down) {
  return up ? (down ? 'both' : 'upstream') : (down ? 'downstream' : '');
}
function chosenMode() { return directionMode(upCheck.checked, downCheck.checked); }
function updateDirections() {
  const mode = chosenMode(), pending = mode !== savedMode;
  const locked = role !== 'admin' || controlling || startRequested;
  upCheck.disabled = downCheck.disabled = locked;
  $('tgLogin').disabled = locked;
  $('startBot').disabled = locked || !mode;
  $('applyMode').disabled = locked || !mode || !pending;
  $('stopBot').disabled = controlling;
  const hint = $('directionHint');
  hint.classList.toggle('warning', !mode);
  hint.textContent = !mode ? '请至少勾选一个方向。' : pending ?
    ($('startBot').hidden ? '方向尚未应用，点击「应用方向」即时切换。' : '可先保存方向，也可以直接按所选方向启动。') :
    ($('startBot').hidden ? '可同时勾选，应用后无需重启。' : '可同时勾选，启动时按所选方向筛选。');
}
upCheck.onchange = downCheck.onchange = updateDirections;
function resetMonitor() {
  monitoring = savedMode = policyRequest = lastStatus = awaitingControl = null;
  clearTimeout(syncTimer);
  $('prefilter').hidden = true;
  $('runtimeSync').hidden = $('reconnect').hidden = $('policyPanel').hidden = true;
  for (const id of ['policyVersion','policyCards','policyRelay','runtimeSync']) $(id).replaceChildren();
  upCheck.checked = downCheck.checked = false;
  controlling = startRequested = false;
  $('runtimeControls').hidden = $('telegramLink').hidden = $('runtimeConfig').hidden = true;
  $('tgState').textContent = '启动时检查登录';
  for (const id of ['activity','heartbeat','checked','metrics','alerts','events','bot']) $(id).replaceChildren();
  $('condition').textContent = '正在读取…';
  $('readings').hidden = $('taskPixels').hidden = true;
  $('monitor').classList.remove('powerOn');
}
function formatTime(value) {
  return value ? new Date(value * 1000).toLocaleString('zh-CN', {hour12:false}) : '暂无记录';
}
function renderPrefilter(s) {
  const box = $('prefilter'), rules = s?.prefilter;
  if (rules) {
    box.hidden = false;
    $('repeatRule').textContent = `同日同账号的相同文案，普通长文至少 ${rules.minLength} 字符，产品明确的独立供求文案至少 12 字符。模型、策略和上下文须一致。无上下文的供求文案可跨群复用。上下游同时开启且范围重合时，同一条无上下文消息可一次取两分，各自复核。`;
    $('priorityRule').querySelector('.watermarks').replaceChildren(
      node('b','',`≥ ${rules.high} 条开启`), node('b','',`≤ ${rules.low} 条关闭`));
    $('priorityRule').querySelector('.queueRule').textContent = `上下游独立计算：${rules.high} 条开启优先处理，降至 ${rules.low} 条关闭。优先模式从最近 ${rules.window} 条中挑选业务消息，最多占可用名额的 ${rules.percent}%，其余按排队顺序处理。待初筛达到 ${(rules.pressure ?? 5000).toLocaleString()} 条时，额外跳过正文和已有上下文均无产品或供求信号的闲聊。保留短询价、数字报价和行业词。低于此值关闭额外过滤。超过 7 天的待办仍按原规则跳过。`;
  }
  for (const [lane, id, title] of [['upstream','priorityUp','上游'],['downstream','priorityDown','下游']]) {
    const badge = $(id), mode = rules?.[lane], enabled = s?.reportedMode?.[lane];
    let label = '待确认';
    if (!s) label = '连接中断';
    else if (s.running === false) label = '未运行';
    else if (s.state === 'paused') label = '已暂停';
    else if (s.state === 'stopping') label = '停止中';
    else if (s.running && ['healthy','degraded'].includes(s.state)) {
      if (enabled === false) label = '方向已关闭';
      else if (enabled && typeof mode === 'boolean') label = mode ? '优先处理已开启' : '按常规顺序';
    }
    badge.textContent = `${title} · ${label}`;
    badge.classList.toggle('on', label === '优先处理已开启');
  }
}
function renderPolicy(p) {
  const panel = $('policyPanel');
  if (!p?.version || !p.upstream || !p.downstream) throw Error('策略数据不完整');
  panel.hidden = false;
  $('policyVersion').textContent = `配置版本 ${p.version}`;
  const cards = [];
  for (const [key, title] of [['upstream','上游供货'],['downstream','下游采购']]) {
    const item = p[key]; if (!item) continue;
    const card = node('article','policyCard');
    const heading = node('h3','',`${title} · `);
    const enabled = p.effective?.[key];
    heading.prepend(sprite('folder'));
    heading.append(node('span',enabled ? 'on' : '',enabled ? '已启用' : '已关闭'));
    card.append(heading);
    card.append(node('p','policyMeta',`JEV 分数 > ${Number((Number(item.threshold) * 100).toFixed(6))}% · 前后各最多 ${item.contextMessages} 条`));
    if (item.rubric?.length) {
      const bands = node('ul');
      bands.append(...item.rubric.map(text => node('li','',text)));
      card.append(node('strong','','JEV 评分档位'), bands);
    }
    card.append(node('strong','', '纳入'));
    const include = node('ul');
    include.replaceChildren(...(item.include || []).map(x => node('li','',x)));
    card.append(include);
    card.append(node('strong','', '排除'));
    const exclude = node('ul');
    exclude.replaceChildren(...(item.exclude || []).map(x => node('li','',x)));
    card.append(exclude);
    card.append(node('p','policyReview',item.review || ''));
    cards.push(card);
  }
  $('policyCards').replaceChildren(...cards);
  $('policyRelay').replaceChildren(node('b','','代发规则'),node('span','',p.relay || '未记录'),
    node('code','',`JEV · ${p.models?.jev || '未知'}`),node('code','',`复核 · ${p.models?.review || '未知'}`));
}

// 旧版本只上报整条上游队列，不能从总数推算分阶段积压。
function renderQueueLanes(s, scope) {
  const box = $('queueLanes');
  if (!box) return;
  box.replaceChildren();
  const fmt = n => Number.isSafeInteger(n) ? n.toLocaleString('zh-CN') : '—';
  function estimate(q) {
    if (scope.includes('连接中断') || !s.running || !['healthy','degraded'].includes(s.state)) return '暂停估算';
    if (q.local_pending == null) return '未记录';
    if (q.eta_minutes === 0) return '无积压';
    if (q.eta_minutes == null) return q.seconds ? '积压未减少' : '采样中';
    const m = q.eta_minutes;
    return m < 60 ? `约 ${m} 分` : `约 ${(m / 60).toFixed(1)} 小时`;
  }
  for (const [key, label] of [['upstream','上游'], ['downstream','下游']]) {
    const q = s?.queues?.[key];
    if (!q || s[key] === false || q.local_pending == null) continue;
    const lane = node('div','queueLane');
    const head = node('strong','',label);
    head.prepend(icon(key === 'upstream' ? 'up' : 'down'));
    lane.append(head);
    for (const [title,value] of [['待预筛',fmt(q.local_pending)], ['已过滤',fmt(q.local_skipped)],
      ['已复用',fmt(q.jev_reused)], ['待 JEV',fmt(q.ready)],
      ['待复核',fmt(key === 'upstream' ? q.review_pending : s.reviewPending)],
      [key === 'upstream' ? '上游预计清空' : '初筛预计清空',estimate(q)]]) {
      const cell = node('span','',title);
      cell.append(node('b','',value));
      lane.append(cell);
    }
    box.append(lane);
  }
  if (!box.childElementCount) return;
  const down = s.queues.downstream;
  let note = '同一条消息可能同时排在上下游，待 JEV 数量不能直接相加。已过滤、已复用按当前范围累计。预计时间按近 10 分钟净减少量估算，至少采样 2 分钟。';
  if (s.downstream && (down?.replayed || down?.exhausted)) {
    note += ` 下游历史失败已回队 ${fmt(down.replayed)} 条，重试耗尽 ${fmt(down.exhausted)} 条。`;
  }
  box.append(node('small','',note));
}
let activeStage = -1;
function renderPipeline(s, scope) {
  const fmt = (n,unit=' 条') => Number.isSafeInteger(n) ? n.toLocaleString('zh-CN') + unit : '未记录';
  const users = people.filter(p => !p.contacted);
  renderQueueLanes(s, scope);
  const stages = [
    ['JEV 初筛', '下游待筛',fmt(s?.jevPending), `下游最近一批：${fmt(s?.batch)}。上游队列待处理：${fmt(s?.upPending)}（含初筛与复核）。`],
    ['LLM 复核','下游待复核',fmt(s?.reviewPending), `上游近 24 小时复核：${fmt(s?.upReviewed)}。上游处理失败：${fmt(s?.upFailed)}。`],
    ['目标名单','未联系',rosterReady ? fmt(users.length,' 人') : '待同步', rosterReady
      ? `当前名单：上游 ${users.filter(p=>p.up).length} 人，下游 ${users.filter(p=>p.down).length} 人，双向账号只计一次。下游上批新增通知：${fmt(s?.leads)}。`
      : '名单还未同步，当前人数未知。']
  ];
  $('flowScope').textContent = scope;
  const box = $('stages'), info = $('stageInfo');
  stages.forEach(([title,caption,value,detail],i) => {
    let stage = box.children[i];
    if (!stage) {
      stage = button('', () => {
        activeStage = activeStage === i ? -1 : i;
        renderPipeline(lastStatus,$('flowScope').textContent);
      },'stage');
      stage.setAttribute('aria-controls','stageInfo');
      stage.append(sprite(['pulse','chat','folder'][i]),node('strong','',title),node('span','',caption),node('b'));
      box.append(stage);
    }
    changeNumber(stage.lastChild,value);
    stage.setAttribute('aria-expanded',i === activeStage);
    if (i === activeStage) {
      let text = info.firstElementChild;
      if (!text) {
        text = node('span');
        info.append(text,button('查看筛选策略', () => {
          const policy = $('policyPanel');
          if (policy.hidden) { updatePolicy(true); return; }
          policy.tabIndex = -1; policy.focus({preventScroll:true}); policy.scrollIntoView({block:'nearest'});
        }));
      }
      text.textContent = detail;
    }
  });
  info.hidden = activeStage === -1;
}
function changeNumber(el,value) {
  if (el.textContent === String(value)) return;
  if (el.textContent && !reduced.matches) el.animate([{transform:'rotateX(-60deg)',opacity:.5},{transform:'none',opacity:1}],{duration:230});
  el.textContent = value;
}
const serviceNames = {telegram:'Telegram', jev:'JEV 初筛', llm:'LLM 复核'};
const serviceNodes = {};
let services = null, checking = '', expandedService = '', healthNotice = '', healthVersion = 0;
for (const [key, title] of Object.entries(serviceNames)) {
  const card = node('div','serviceCard');
  const summary = button('', () => {
    expandedService = expandedService === key ? '' : key;
    renderHealth();
  },'serviceSummary');
  const name = node('b','',title), badge = node('strong'), last = node('small'), test = node('small');
  name.prepend(sprite({telegram:'mail',jev:'pulse',llm:'chat'}[key]));
  summary.append(name, badge, last, test);
  summary.setAttribute('aria-controls','serviceDetail');
  const check = button('检查', () => checkServices(key),'serviceCheck');
  check.setAttribute('aria-label',`检查 ${title}`);
  card.append(summary, check);
  $('serviceCards').append(card);
  serviceNodes[key] = {card,summary,badge,last,test,check};
}
function renderHealth() {
  const box = $('serviceHealth'), detail = $('serviceDetail');
  box.hidden = !services;
  if (!services) return;
  const admin = role === 'admin';
  $('checkAll').hidden = !admin;
  $('checkAll').disabled = !!checking;
  $('checkAll').textContent = checking === 'all' ? '检查中…' : '立即检查全部';
  $('checkNote').textContent = healthNotice || (admin ? '点卡片看详情。手动检查使用已保存的配置，模型会产生少量用量。' : '点卡片查看最近处理和检查记录。');
  const short = at => at ? formatTime(at).replace(/^\d+\//,'') : '暂无';
  const target = {telegram:'监听',jev:'初筛',primary:'主模型',fallback:'备用'};
  const timing = t => t.ms < 1000 ? `${t.ms} ms` : `${(t.ms/1000).toFixed(2)} 秒`;
  detail.hidden = !expandedService;
  detail.replaceChildren();
  for (const [key, els] of Object.entries(serviceNodes)) {
    const row = services[key] || {}, active = expandedService === key;
    const pending = checking === 'all' || checking === key;
    els.card.dataset.state = pending ? 'idle' : row.state || 'idle';
    els.badge.textContent = pending ? '检查中…' : row.label || '状态未知';
    els.summary.setAttribute('aria-expanded',String(active));
    els.check.hidden = !admin;
    els.check.disabled = !!checking;
    els.last.textContent = key === 'telegram' ? `收信 ${short(row.received)}` : `成功 ${short(Math.max(row.up || 0,row.down || 0))}`;
    const tests = row.tests || [];
    els.test.textContent = tests.length ? `检查 ${short(tests[0].at)} · ` + tests.map(t => `${target[t.target]} ${t.state === 'ok' ? timing(t) : t.label}`).join(' · ') : '尚未手动检查';
    if (!active) continue;
    detail.append(node('b','',serviceNames[key] + ' · ' + els.badge.textContent));
    const line = text => detail.append(node('div','',text));
    if (key === 'telegram') {
      line(`最近心跳 ${formatTime(row.beat)}　最近收信 ${formatTime(row.received)}`);
      line('核对本机监听进程、群状态和收信记录，不会重新登录或发消息。');
    } else {
      line(`上游最近成功 ${formatTime(row.up)}`);
      line(`下游最近成功 ${formatTime(row.down)}`);
      if (row.failed) line(`最近失败记录 ${formatTime(row.failed)} · ${row.error}`);
      if (key === 'llm' && tests.length === 1) line('本次只检查了主模型，未配置备用模型。');
    }
    for (const t of tests) {
      line(`${target[t.target]} ${t.model || ''} · ${t.label} · ${timing(t)} · ${formatTime(t.at)} · 最近 ${t.total} 次手动检查通过 ${t.passed} 次`);
    }
  }
}
async function checkServices(key) {
  if (checking || role !== 'admin') return;
  const version = epoch;
  checking = key; healthNotice = '正在检查，请稍候…'; renderHealth();
  try {
    const data = await api('runtime/check',JSON.stringify({service:key}));
    if (version !== epoch) return;
    healthVersion++; services = data;
    const chosen = key === 'all' ? Object.keys(serviceNames) : [key];
    expandedService = chosen.find(k => data[k].state !== 'ok') || (key === 'all' ? '' : key);
    healthNotice = '检查完成 · ' + chosen.map(k => `${serviceNames[k]} ${data[k].label}`).join('　');
  } catch (error) {
    if (version === epoch) healthNotice = error.message || '检查未完成';
  } finally {
    if (version === epoch) { checking = ''; renderHealth(); }
  }
}
$('checkAll').onclick = () => checkServices('all');

function renderMonitor(s) {
  const queueOnly = s.state === 'degraded' && s.queueOnly && Object.keys(serviceNames).every(key => s.services?.[key]?.state === 'ok');
  const [label, reason, tone] = queueOnly ? ['运行中 · 队列有积压', '', 'warn'] : modes[s.state];
  $('reconnect').hidden = true;
  const historical = ['unexpected','stopped','offline','stale','unknown'].includes(s.state);
  $('bot').textContent = $('condition').textContent = label;
  if (s.running) startRequested = false;
  const startButton = $('startBot');
  const isStopped = ['stopped','offline','unexpected'].includes(s.state);
  startButton.hidden = role !== 'admin' || !(startRequested || isStopped);
  startButton.textContent = startRequested ? '正在启动…' : '启动机器人';
  $('runtimeControls').hidden = $('telegramLink').hidden = role !== 'admin';
  $('runtimeConfig').hidden = role !== 'admin';
  $('tgLogin').hidden = !!s.running;
  if (s.running) $('tgState').textContent = s.state === 'healthy' ? '监听中' : '由运行器管理';
  else if (['监听中','由运行器管理'].includes($('tgState').textContent)) $('tgState').textContent = '启动时检查登录';
  $('stopBot').hidden = !s.running || s.state === 'stopping';
  // Preserve a local edit across the monitor's ten-second refresh.
  if ((savedMode === null && !chosenMode()) || chosenMode() === savedMode) {
    upCheck.checked = !!s.upstream;
    downCheck.checked = !!s.downstream;
  }
  savedMode = directionMode(s.upstream, s.downstream);
  updateDirections();
  $('pet').title = label + ' · 查看运行状态';
  $('groups').textContent = s.groups == null ? '群数未知' : `${historical ? '上次 ' : ''}${s.groups} 个群`;
  updatePet(['paused','offline','stopped','stopping'].includes(s.state) ? 'sleep' :
    ['danger','warn'].includes(tone) ? 'error' : s.state === 'starting' ? 'starting' :
    /学习|回放/.test(s.phase) ? 'learn' : s.upstreamBusy || /初筛|复核/.test(s.phase) ? 'work' : 'awake');
  $('monitor').dataset.tone = $('bot').dataset.tone = tone;
  $('checked').textContent = '检查于 ' + formatTime(s.checked).split(' ').pop();
  $('activity').textContent = reason || (s.phase + (s.upstreamBusy ? ' · 上游正在检查队列' : ''));
  $('heartbeat').textContent = '最近心跳　' + formatTime(s.heartbeat);
  const queueLabel = s.queueSource === 'database' ? '当前数据库队列' : '运行状态快照';
  renderPipeline(s,`${queueLabel} · 名单按当前统计`);
  // 只认真实状态转换。轮询刷新或刚打开已经在运行的控制台不重播开机动画。
  const active = s.running && ['healthy','degraded'].includes(s.state);
  if (!active) $('monitor').classList.remove('powerOn');
  if (active && lastStatus && ['offline','stopped','starting','unexpected'].includes(lastStatus.state)) {
    $('monitor').classList.add('powerOn');
    petGesture('wake');
  }
  const pixels = $('taskPixels');
  pixels.hidden = !(active && (s.upstreamBusy || /学习|回放|初筛|复核/.test(s.phase)));
  if (!pixels.hidden) pixels.setAttribute('aria-label', $('activity').textContent);
  $('readings').hidden = !s.heartbeat;
  if (!s.heartbeat) return;
  $('scope').textContent = historical ? '最后一次运行记录' : '任务概览';
  const count = n => n == null ? '—' : n.toLocaleString('zh-CN');
  const actual = s.reportedMode || s;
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
    tile('up','上游筛选',s.upPending,'条待处理',[['筛选开关',enabled(actual.upstream)],['其中处理失败',count(s.upFailed)],['此前 24 小时复核',count(s.upReviewed)]]),
    tile('down','下游筛选',s.jevPending,'条待初筛',[['筛选开关',enabled(actual.downstream)],['待模型复核',count(s.reviewPending)],['最近一批消息',count(s.batch)]]),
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
// 策略是独立的说明面板。旧版服务缺少此路由时，控制和心跳仍要可用。
async function updatePolicy(force) {
  if (policyRequest && !force) return;
  const ticket = policyRequest = {};
  try {
    const policy = await api('runtime/policy');
    if (ticket === policyRequest) renderPolicy(policy);
  } catch {
    if (ticket !== policyRequest) return;
    $('policyPanel').hidden = false;
    $('policyVersion').textContent = '说明暂不可用';
    $('policyCards').replaceChildren();
    $('policyRelay').textContent = '未能读取筛选策略，稍后自动重试。';
  } finally { if (ticket === policyRequest) policyRequest = null; }
}
function renderSync(s) {
  const actual = s.reportedMode;
  const fresh = s.running && s.heartbeat && !['stale','unknown','stopping'].includes(s.state);
  const reported = fresh && typeof actual?.upstream === 'boolean' && typeof actual?.downstream === 'boolean'
    ? directionMode(actual.upstream, actual.downstream) : null;
  let message = reported === null ? (s.running ? '等待机器人回报筛选方向' : '机器人已离线') :
    `机器人回报：${modeNames[reported] || '上下游均已关闭'}`;
  if (s.state === 'stopping') message = '正在等待机器人结束当前任务';
  const pending = awaitingControl;
  if (pending) {
    const confirmed = pending.action === 'stop' ? !s.running : pending.mode === savedMode &&
      ((pending.action === 'mode' && !s.running) || (reported === pending.mode && s.heartbeat >= pending.after));
    if (confirmed) {
      awaitingControl = null;
      if (pending.action === 'stop') message = '已确认机器人停止';
      else if (!s.running) message = '方向已保存，下次启动时使用';
      else message = `机器人已确认：${modeNames[reported]}`;
    } else if (Date.now() >= pending.deadline) {
      message = '暂未收到操作确认，请核对运行状态 · ' + message;
    } else {
      message = ({start:'启动请求已发送',mode:'方向已保存',stop:'停止请求已发送'})[pending.action] + '，等待机器人确认';
    }
  } else if (reported !== null && reported !== savedMode) {
    message += ` · 已保存：${modeNames[savedMode] || '均关闭'}，等待同步`;
  }
  if (s.running && !s.policyVersion) message += ' · 运行版本未回报';
  if (s.running && s.policyVersion) message += ` · 运行版本 ${s.policyVersion}`;
  $('runtimeSync').hidden = false;
  $('runtimeSync').dataset.warn = String(!!awaitingControl || (reported !== null && reported !== savedMode));
  $('runtimeSync').textContent = message;
}
function releaseStartLock() {
  if (startRequested && awaitingControl && Date.now() >= awaitingControl.deadline) {
    startRequested = false;
    $('startBot').textContent = '启动机器人';
    updateDirections();
  }
}
async function updateStatus(force = false) {
  if (!csrf || (monitoring && !force)) return;
  clearTimeout(syncTimer);
  const ticket = monitoring = {}, healthTicket = healthVersion;
  releaseStartLock();
  if (!$('monitor').hidden && (!awaitingControl || force || Date.now() >= awaitingControl.deadline)) updatePolicy(force);
  try {
    const data = await api('status');
    if (ticket !== monitoring) return;
    releaseStartLock();
    if (healthTicket === healthVersion) {
      services = data.services;
      if (!checking) healthNotice = '';
      renderHealth();
    }
    renderPrefilter(data);
    renderMonitor(data);
    renderSync(data);
    lastStatus = data;
  } catch {
    if (ticket !== monitoring) return;
    $('taskPixels').hidden = true;
    $('monitor').classList.remove('powerOn');
    renderPrefilter(null);
    services = null; renderHealth();
    $('bot').textContent = $('condition').textContent = '状态连接中断';
    $('monitor').dataset.tone = $('bot').dataset.tone = 'warn';
    updatePet('error'); $('pet').title = '状态连接中断';
    $('activity').textContent = lastStatus ? '下方是上次记录，当前运行状态待核实。' : '正在自动重试，暂时无法确认机器人是否运行。';
    $('groups').textContent = lastStatus?.groups == null ? '群数未知' : `上次 ${lastStatus.groups} 个群`;
    $('scope').textContent = '上次记录 · 暂未同步';
    renderPipeline(lastStatus,lastStatus ? '连接中断 · 上次记录' : '状态暂不可用');
    $('runtimeSync').hidden = true;
    $('reconnect').hidden = false;
    releaseStartLock();
    if (!lastStatus && role === 'admin') {
      // 首次读取失败时不猜测运行方向。启停接口会独立检查进程锁。
      $('runtimeControls').hidden = $('startBot').hidden = $('stopBot').hidden = false;
      $('telegramLink').hidden = false;
      $('tgLogin').hidden = false;
      $('runtimeConfig').hidden = role !== 'admin';
      updateDirections();
    }
  } finally {
    if (ticket === monitoring) {
      monitoring = null;
      if (awaitingControl && Date.now() < awaitingControl.deadline) {
        const delay = awaitingControl.polls++ < 5 ? 500 : 1500;
        syncTimer = setTimeout(() => updateStatus(), delay);
      }
    }
  }
}
$('reconnect').onclick = () => updateStatus(true);
setInterval(() => { if (!document.hidden) updateStatus(); }, 10000);
document.addEventListener('visibilitychange', () => { if (!document.hidden) updateStatus(); });
const lanes = [...$('lanes').children], tabs = [...$('states').children];
const actions = document.querySelector('.actions');
lanes.forEach(el => el.append(node('small')));
document.querySelectorAll('.mail').forEach(el => el.append($('envelope').content.cloneNode(true)));
let csrf = '', epoch = 0, timer, refreshing = false, saving = false, refreshQueued = false;
let revisionTimer, revisionDebounce, currentRevision = '', contactEpoch = 0, revisionChecking = false;
let rosterReady = false, rosterRetry;
const contactVersions = new Map();
let people = [], matches = [], selected, lane = 'all', state = 'todo', readVersion = 0;
let role = 'admin', username = 'operator', identityMode = 'all';
const selectedNumbers = new Set();
const newNumbers = new Set();
let petMode = 'sleep', newsTimer, news = false, startRequested = false;
function updatePet(mode) {
  petMode = mode;
  const current = news && ['work','awake','learn'].includes(mode) ? 'new' : mode;
  $('pet').dataset.mode = current;
  $('mood').textContent = ({sleep:'z', error:'?', new:'!', learn:'✎', starting:'…'})[current] || '';
}
function tick() { $('clock').textContent = new Date().toTimeString().slice(0, 5); }
tick(); setInterval(tick, 1000);
function showLogin(message = '') {
  services = null; checking = expandedService = healthNotice = ''; renderHealth();
  epoch++; readVersion++; clearTimeout(revisionTimer); clearTimeout(revisionDebounce);
  revisionTimer = revisionDebounce = null; currentRevision = ''; refreshQueued = false;
  clearTimeout(rosterRetry); rosterRetry = undefined;
  recentQueries.length = 0; setBadge(0);
  csrf = ''; rosterReady = false; people = []; matches = []; selected = null; displayed = ''; selectedNumbers.clear();
  newNumbers.clear(); resetMonitor(); clearTimeout(newsTimer); news = false; updatePet('sleep');
  activeStage = -1; $('petNote').hidden = $('stageInfo').hidden = true;
  for (const id of ['stages','stageInfo','filters','queueLanes']) $(id).replaceChildren();
  $('dialog').close();
  document.querySelectorAll('.filterExit,.rowExit').forEach(el => el.remove());
  for (const id of ['rows','detail','content','groups','sync','toast','position']) $(id).replaceChildren();
  identityMode = 'all'; updateIdentityPicker(); $('selectVisible').checked = false; $('relayNote').hidden = true;
  $('query').value = $('key').value = ''; document.querySelector('input[name=loginAccount][value=root]').checked = true; state = 'todo'; lane = 'all';
  role = 'admin'; username = 'operator'; document.body.dataset.role = '';
  $('desk').className = 'window';
  $('max').title = '最大化'; $('max').setAttribute('aria-label','最大化'); $('max').textContent = '□';
  for (const id of ['desk','tools','loading','toast','pet','restore']) $(id).hidden = true;
  $('login').hidden = false; $('error').textContent = message; document.querySelector('input[name=loginAccount]:checked').focus();
}
function selectView(status) {
  $('monitor').hidden = !status; $('contacts').hidden = status;
  $('contactsTab').setAttribute('aria-pressed', String(!status));
  $('statusTab').setAttribute('aria-pressed', String(status));
  $('caption').textContent = status ? '助手运行状态' : '线索收件箱';
  $('exe').textContent = status ? '/ monitor.exe' : '/ inbox.exe';
  document.title = $('caption').textContent + ' · tgdsh';
  if (csrf) { $('desk').hidden = false; $('restore').hidden = true; }
}
function view(status) {
  location.hash = status ? 'status' : 'contacts'; selectView(status);
  if (status) updateStatus(true);
}
$('statusTab').onclick = $('bot').onclick = () => view(true);
const reduced = matchMedia('(prefers-reduced-motion: reduce)');
let noteTimer;
function petGesture(kind) {
  if (reduced.matches || $('pet').hidden || document.hidden) return;
  const pet = $('pet'), yawn = kind === 'yawn';
  const timing = {duration:yawn ? 920 : 310, easing:'ease-in-out'};
  pet.querySelector('.head').animate([{}, {rotate:kind === 'wake' ? '0deg' : '-10deg',
    translate:yawn ? '0 1px' : '0 -1px',scale:kind === 'wake' ? '1 1.14' : '1'}, {}],timing);
  eyes.animate([{}, {scale:'1 .1'}, {}],timing);
  if (yawn) pet.querySelector('.mouth').animate([{}, {scale:'.7 1.9'}, {}],timing);
  if (kind === 'tap' && Math.random() < .28) {
    const heart = node('i','petHeart','♥'); heart.setAttribute('aria-hidden','true'); pet.append(heart);
    setTimeout(() => heart.remove(),700);
  }
}
setInterval(() => {
  if (document.body.classList.contains('night') && petMode === 'awake' && !news && Math.random() < .24) petGesture('yawn');
}, 45000);
$('pet').onclick = () => {
  petGesture('tap');
  view(true);
  const note = $('petNote');
  note.textContent = $('condition').textContent + ($('activity').textContent ? ' · ' + $('activity').textContent : '');
  note.hidden = false; clearTimeout(noteTimer); noteTimer = setTimeout(() => note.hidden = true,3600);
};
const eyes = $('pet').querySelector('.eyes');
function restEyes() { eyes.style.translate = ''; }
$('pet').onpointermove = e => {
  if (e.pointerType !== 'mouse' || reduced.matches || petMode === 'sleep') return restEyes();
  const r = $('pet').getBoundingClientRect();
  eyes.style.translate = `${2*(e.clientX-r.left)/r.width-1}px ${2*(e.clientY-r.top)/r.height-1}px`;
};
$('pet').onpointerleave = restEyes;
reduced.addEventListener('change',restEyes);
function confirmAction(title, heading, description, note, actionLabel) {
  return new Promise(resolve => {
    const card = node('section','confirmPanel');
    const mark = node('span','confirmMark','!');
    mark.setAttribute('aria-hidden','true');
    const body = node('div','confirmCopy');
    body.append(node('h2','',heading),node('p','',description),node('small','',note));
    const actions = node('div','confirmActions');
    const cancel = button(actionLabel === '停止机器人' ? '暂不停止' : '暂不启动',() => $('dialog').close('cancel'),'secondary');
    const confirm = button(actionLabel,() => $('dialog').close('confirm'),'primary');
    cancel.autofocus = true;
    actions.append(cancel,confirm);
    card.append(mark,body,actions);
    popup(title,card);
    const dialog = $('dialog');
    const finish = () => resolve(dialog.returnValue === 'confirm');
    dialog.returnValue = '';
    dialog.addEventListener('close',finish,{once:true});
    cancel.focus();
  });
}
function telegramLogin(resumeMode) {
  if (role !== 'admin' || $('dialog').open) return;
  const version = epoch, dialog = $('dialog'), card = node('section','qrPanel');
  const heading = node('h2','','正在检查 Telegram…'), canvas = node('canvas');
  const progress = node('small'), instructions = node('p','','打开手机 Telegram → 设置 → 设备 → 连接桌面设备');
  const actions = node('div','qrActions');
  const cancel = button('取消', () => dialog.close(), 'secondary');
  const retry = button('重新获取', () => request('begin'), 'primary');
  const note = node('small','',resumeMode ? '授权成功后将按已确认的方向启动机器人。' : '只登录此账号，不会启动机器人。');
  heading.setAttribute('role','status');
  canvas.setAttribute('aria-label','使用 Telegram 扫描登录二维码');
  canvas.hidden = retry.hidden = true;
  actions.append(cancel,retry); card.append(heading,canvas,instructions,progress,note,actions);
  let poll, finished = false, closed = false;
  function clearFrame() { canvas.width = 0; canvas.hidden = true; }
  function draw(rows) {
    if (!Array.isArray(rows) || rows.length < 29 || rows.length > 185 ||
        rows.some(row => typeof row !== 'string' || row.length !== rows.length || /[^01]/.test(row)))
      throw Error('二维码不完整，请重新获取。');
    canvas.width = canvas.height = rows.length * 6;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = '#fff'; ctx.fillRect(0,0,canvas.width,canvas.height);
    ctx.fillStyle = '#000';
    rows.forEach((row,y) => [...row].forEach((bit,x) => { if (bit === '1') ctx.fillRect(x*6,y*6,6,6); }));
    canvas.hidden = false;
  }
  async function request(operation) {
    if (closed || version !== epoch) return;
    retry.hidden = true;
    if (operation === 'begin') {
      heading.textContent = '正在检查 Telegram…'; progress.textContent = '请稍候';
      $('tgState').textContent = '正在连接…';
    }
    try {
      const data = await api('telegram/' + operation, '');
      if (closed || version !== epoch || !dialog.open) return;
      if (data.state === 'ready') {
        finished = true; dialog.close('ready'); return;
      }
      if (data.state === 'scan') {
        draw(data.matrix); heading.textContent = '扫码登录 Telegram'; $('tgState').textContent = '等待扫码';
      } else {
        clearFrame();
        if (!['connecting','verifying'].includes(data.state)) throw Error(data.message || '登录已结束，请重新获取二维码。');
        heading.textContent = data.state === 'verifying' ? '正在核验登录…' : '正在获取二维码…';
      }
      progress.textContent = `本次登录剩余 ${data.remaining} 秒 · 二维码自动更新`;
      poll = setTimeout(() => request('status'), 1500);
    } catch (error) {
      if (closed || version !== epoch) return;
      clearFrame(); retry.hidden = false; heading.textContent = '登录未完成';
      progress.textContent = error.message; $('tgState').textContent = '请重新连接';
    }
  }
  popup('Telegram 登录 / link.exe', card);
  dialog.addEventListener('close', () => {
    closed = true; clearTimeout(poll); clearFrame(); card.remove();
    if (version !== epoch) return;
    if (finished) {
      $('tgState').textContent = '已登录';
      if (resumeMode) controlRuntime('start', resumeMode);
      else toast('Telegram 已登录，可以启动机器人了。');
    } else {
      $('tgState').textContent = '启动时检查登录';
      api('telegram/cancel', '').catch(() => {});
    }
  }, {once:true});
  request('begin');
}
$('tgLogin').onclick = () => telegramLogin();
async function controlRuntime(action, confirmedMode) {
  const version = epoch, mode = action === 'stop' ? undefined : confirmedMode || chosenMode();
  if (role !== 'admin' || controlling || mode === '') return;
  if (action === 'start' && !confirmedMode && !await confirmAction('启动机器人',`启动并${modeNames[mode]}吗？`,
      '机器人会持续监听已配置的群聊；你可以随时停止或切换筛选方向。',
      '机器人只会向指定运营账号汇报，不会主动私聊群成员。','启动机器人')) return;
  if (action === 'stop' && !await confirmAction('停止机器人','要停止群消息监听和筛选吗？',
      '当前正在处理的任务结束后，机器人会退出。','网页控制面板仍可继续使用。','停止机器人')) return;
  if (version !== epoch) return;
  controlling = true;
  if (action === 'start') $('tgState').textContent = '正在核验登录…';
  updateDirections();
  try {
    const result = await api('runtime/control', JSON.stringify({action,mode}));
    if (version !== epoch) return;
    if (result.loginRequired) {
      $('tgState').textContent = '需要登录';
      if (confirmedMode) toast('Telegram 登录已失效，请重新扫码。');
      else telegramLogin(mode);
      return;
    }
    if (mode) savedMode = mode;
    awaitingControl = {action, mode, polls:0, after:(lastStatus?.heartbeat || 0) + 1, deadline:Date.now() + 60000};
    toast(result.message || '控制请求已完成');
    if (action === 'start') {
      $('tgState').textContent = '已登录';
      startRequested = true; $('startBot').textContent = '正在启动…';
    }
    updateStatus(true);
  } catch (error) {
    if (version === epoch) {
      if (action === 'start') $('tgState').textContent = '启动未完成';
      toast(error.message || '无法更新机器人状态');
    }
  } finally {
    if (version === epoch) { controlling = false; updateDirections(); }
  }
}
$('startBot').onclick = () => controlRuntime('start');
$('stopBot').onclick = () => controlRuntime('stop');
$('applyMode').onclick = () => controlRuntime('mode');
$('contactsTab').onclick = () => { view(false); $('desk').classList.remove('reading'); };
window.onhashchange = () => {
  const status = location.hash === '#status';
  const entering = status && $('monitor').hidden;
  selectView(status);
  if (entering) updateStatus(true);
};
// 两个元素共享同一网格中心。切换立即交还焦点，缩放只影响绘制。
$('min').onclick = () => {
  $('desk').classList.add('foldable'); $('desk').hidden = true;
  $('restore').hidden = false; $('restore').focus({preventScroll:true});
};
$('restore').onclick = () => { selectView(location.hash === '#status'); $('min').focus({preventScroll:true}); };
$('max').onclick = () => {
  const max = $('desk').classList.toggle('maximized');
  $('max').title = max ? '还原窗口' : '最大化'; $('max').setAttribute('aria-label', $('max').title);
  $('max').textContent = max ? '❐' : '□';
};
function busy() {
  $('refresh').disabled = $('close').disabled = saving || refreshing;
  $('mark').disabled = saving;
  updateBulkToolbar();
}
function enterSession(result) {
  csrf = result.csrf;
  role = result.user?.role || 'admin'; username = result.user?.username || 'operator';
  document.body.dataset.role = role;
  $('login').hidden = $('loading').hidden = true;
  $('tools').hidden = $('pet').hidden = false;
  selectView(location.hash === '#status');
  $('sync').textContent = '名单加载中…';
  $('rows').replaceChildren(node('div','empty','名单正在同步，尚未取得数据。'));
  updateStatus();
}
async function openWorkbench() {
  const version = epoch;
  try {
    const session = await api('session');
    if (epoch !== version) return;
    enterSession(session);
    await refresh();
  } catch (e) {
    if (epoch !== version) return;
    $('loading').hidden = false;
    $('loading').replaceChildren(e.message, button('重试', openWorkbench));
  }
}
async function refresh(auto = false) {
  if (refreshing || saving) { if (auto) refreshQueued = true; return; }
  const version = epoch, first = !rosterReady, contactVersionAtStart = new Map(contactVersions);
  refreshing = true; busy();
  try {
    clearTimeout(rosterRetry); rosterRetry = undefined;
    const result = await api('people');
    if (version !== epoch) return;
    const cache = result._cache;
    if (cache && (!cache.ready || cache.stale)) {
      $('sync').textContent = cache.refreshFailed ? '名单同步失败，稍后重试' : '名单加载中…';
      rosterRetry = setTimeout(() => { if (epoch === version) refresh(true); },
        Math.max(3000, cache.retryAfterMs || 3000));
      if (!cache.ready) {
        if (!rosterReady && cache.refreshFailed) {
          $('rows').replaceChildren(node('div','empty','名单同步失败，正在自动重试。'));
        }
        return;
      }
    }
    for (const p of result.people) {
      if ((contactVersions.get(p.number) || 0) > (contactVersionAtStart.get(p.number) || 0)) {
        const local = people.find(old => old.number === p.number);
        if (local) p.contacted = local.contacted;
      }
    }
    rosterReady = true;
    if (!first) {
      const known = new Set(people.map(p => p.number));
      for (const p of result.people) if (!known.has(p.number) && !p.contacted) newNumbers.add(p.number);
      const added = newNumbers.size;
      if (added) {
        news = true; updatePet(petMode); $('desk').classList.add('news');
        clearTimeout(newsTimer); newsTimer = setTimeout(() => {
          news = false; updatePet(petMode); $('desk').classList.remove('news');
        }, 5000);
        if ($('toast').hidden || $('toast').textContent.startsWith('收到')) toast(`收到 ${added} 位新线索`);
      }
    }
    if (!cache?.stale) $('sync').textContent = '名单同步 ' + new Date().toTimeString().slice(0, 8);
    updateBadge();
    $('relayNote').textContent = result.relayHiddenCount ? `已过滤疑似代发账号 ${result.relayHiddenCount} 个` : '';
    $('relayNote').hidden = !result.relayHiddenCount;
    if (!auto) updateStatus();
    if (auto && !first && JSON.stringify(people) === JSON.stringify(result.people)) {
      // 供货条件、补充材料可单独变化。相同内容不重绘，避免打断阅读或切换来源。
      const version = readVersion, person = matches.find(p => p.number === selected);
      if (person && !$('dialog').open && !$('contacts').hidden && !$('desk').hidden) {
        const data = await api('people/' + selected);
        if (version === readVersion && JSON.stringify(data) !== displayed) renderDetail(person, data);
      }
      return;
    }
    people = result.people;
    if (lastStatus) renderPipeline(lastStatus,$('flowScope').textContent);
    render(selected,false,auto); newNumbers.clear();
  } catch (e) {
    if (version !== epoch) return;
    if (csrf) { $('sync').textContent = '名单同步失败'; if (!auto) toast(e.message); }
    else {
      $('login').hidden = true; $('loading').hidden = false;
      $('loading').replaceChildren(e.message, button('重试', () => refresh()));
    }
  } finally {
    refreshing = false; busy();
    if (csrf && !revisionTimer && !revisionChecking) checkRevision();
    if (refreshQueued && csrf) { refreshQueued = false; setTimeout(() => refresh(true), 0); }
  }
}
function scheduleRevisionCheck(delay = 2000) {
  clearTimeout(revisionTimer);
  revisionTimer = csrf ? setTimeout(() => { revisionTimer = null; checkRevision(); }, delay) : null;
}
async function checkRevision() {
  if (!csrf) return;
  if (document.hidden || revisionChecking) { scheduleRevisionCheck(); return; }
  const version = epoch;
  revisionChecking = true;
  try {
    const result = await api('revision');
    if (version !== epoch) return;
    if (!currentRevision) currentRevision = result.revision;
    else if (currentRevision !== result.revision) {
      currentRevision = result.revision;
      window.dispatchEvent(new CustomEvent('tgdsh:revision', {detail:{revision:currentRevision}}));
      clearTimeout(revisionDebounce);
      revisionDebounce = setTimeout(() => refresh(true), 250);
    }
  } catch {}
  finally {
    revisionChecking = false;
    if (csrf && version === epoch) scheduleRevisionCheck();
  }
}
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && csrf) { clearTimeout(revisionTimer); revisionTimer = null; checkRevision(); }
});
$('sign').onsubmit = async event => {
  event.preventDefault(); const submit = $('sign').querySelector('button');
  submit.disabled = true; $('error').textContent = '';
  try {
    const session = await api('login', JSON.stringify({username:document.querySelector('input[name=loginAccount]:checked')?.value || '', password:$('key').value}));
    $('key').value = '';
    enterSession(session);
    refresh();
  }
  catch (e) { $('error').textContent = e.message; }
  finally { submit.disabled = false; }
};
$('refresh').onclick = () => refresh();
$('close').onclick = async () => {
  refreshing = true; busy();
  try { await api('logout', ''); showLogin(); }
  catch { if (csrf) toast('退出失败，请重试'); }
  finally { refreshing = false; busy(); }
};
function popup(title, ...children) {
  const dialog = $('dialog');
  if (!dialog.open) {
    const from = document.activeElement.getBoundingClientRect();
    dialog.style.setProperty('--from-x', (from.left + from.width/2 - innerWidth/2) * .24 + 'px');
    dialog.style.setProperty('--from-y', (from.top + from.height/2 - innerHeight/2) * .24 + 'px');
  }
  $('dialogTitle').textContent = title; $('content').replaceChildren(...children);
  $('dialog').showModal(); $('content').scrollTop = 0;
}
$('dismiss').onclick = () => $('dialog').close();
for (const key of ['night','compact']) document.body.classList.toggle(key, localStorage.getItem(key) === '1');
async function showRuntimeConfig() {
  if (role !== 'admin') return;
  let data;
  try { data = await api('runtime/config'); } catch (error) { toast(error.message || '无法读取模型配置'); return; }
  const form = document.createElement('form'); form.className = 'runtime-config-form';
  const field = (label, name, value, type='text', help='') => {
    const wrap = node('label','config-field'); wrap.append(node('span','',label));
    const input = document.createElement('input'); input.name = name; input.type = type; input.value = value || ''; input.autocomplete = type === 'password' ? 'new-password' : 'off';
    wrap.append(input); if (help) wrap.append(node('small','muted',help)); return wrap;
  };
  const fields = node('div','config-fields');
  fields.append(node('p','muted','密钥仅保存在运行机器上，留空可保留原密钥。JEV 并发和速率在下一批热加载；模型地址、模型名或密钥变更需要重启。'));
  function group(title, prefix, endpoint, model) {
    const section = node('fieldset','config-group');
    const secret = data.secrets[prefix + '_api_key'];
    section.append(node('legend','',title),
      field('API 地址',prefix + '_endpoint',data.settings[prefix + '_endpoint'] || endpoint),
      field(prefix === 'model_review' ? '主模型' : '模型名称',prefix + '_model',data.settings[prefix + '_model'] || model),
      field('API Key',prefix + '_api_key','','password',secret?.configured ? '已配置 · 末四位 ' + secret.tail : '尚未配置'));
    section.querySelector('legend').prepend(sprite(prefix === 'jev' ? 'pulse' : prefix === 'model_review' ? 'chat' : 'disk'));
    fields.append(section); return section;
  }
  group('JEV 初筛','jev','https://api.typesafe.ai/v1/systemone','jev-latest');
  const jevLimits = document.createElement('fieldset'); jevLimits.className = 'config-group';
  const limitsLegend = node('legend','','JEV 处理能力'); limitsLegend.prepend(sprite('pulse'));
  const workersField = field('并发线程','jev_workers',data.settings.jev_workers || 40,'number','每个筛选方向的并发上限为 50；并发决定同时处理数。');
  const workersInput = workersField.querySelector('input'); workersInput.min='1'; workersInput.max='50'; workersInput.step='1';
  const rateField = field('请求速率（RPM）','jev_rate_per_minute',data.settings.jev_rate_per_minute || 4800,'number','本程序限速上限为 80 次/秒（4800 RPM）；请按控制台显示的组织额度调整，并为其他客户端留出额度。429 会触发共享退避。');
  const rateInput = rateField.querySelector('input'); rateInput.min='1'; rateInput.max='4800'; rateInput.step='1';
  const rateReadout = node('small','muted'); rateReadout.setAttribute('aria-live','polite');
  function updateRateReadout() {
    const rate = Number(rateInput.value);
    rateReadout.textContent = Number.isFinite(rate) && rate > 0 ? `约 ${(rate / 60).toFixed(2)} 次/秒（最大 80 次/秒）` : '请输入 1–4800 RPM';
  }
  rateInput.addEventListener('input',updateRateReadout);
  jevLimits.append(limitsLegend,workersField,rateField,rateReadout);
  fields.append(jevLimits); updateRateReadout();
  const main = group('主供应商 · 复核与聊天','model_review','https://api.tccxy.top/v1','');
  const backup = group('兜底供应商 · 可选','model_review_fallback','','');
  backup.insertBefore(node('p','muted',data.legacyFallbackDisabled
    ? '旧版兜底已停用。请补齐地址、模型和 API Key。地址可与主模型相同，Key 必须不同。'
    : 'API 地址和模型名可与主模型相同，API Key 必须不同。主模型连续失败 2 次后切换，10 分钟后重试主模型。'),backup.children[1]);
  const clear = node('label','config-check'), checkbox = node('input');
  checkbox.type='checkbox'; checkbox.name='clear';
  clear.append(checkbox,node('span','', '清除所有已保存的密钥并关闭兜底'));
  const actions = node('div','config-actions');
  const save = button('保存配置', null, 'primary'); save.type='submit';
  save.prepend(sprite('disk'));
  actions.append(button('取消', () => $('dialog').close(), 'primary secondary'),save);
  const feedback = node('p',''); feedback.setAttribute('role','alert'); feedback.hidden = true;
  fields.append(clear);
  form.append(fields,feedback,actions);
  const keys = fields.querySelectorAll('input[type=password]');
  let clearBackup = false;
  function modelPicker(section, provider, label) {
    section.dataset.provider = provider;
    const endpoint = section.querySelector('[name$="_endpoint"]');
    const key = section.querySelector('[type=password]');
    const input = section.querySelector('[name$="_model"]');
    const status = node('small','muted'), results = node('div','model-results');
    status.setAttribute('role','status');
    let requestId = 0;
    function invalidate() {
      requestId++; results.replaceChildren(); status.textContent = '';
      input.oninput = null; fetchModels.disabled = checkbox.checked;
    }
    function showModels(models) {
      const search = node('label','config-field'), filter = node('input'), list = node('div','model-list');
      filter.type = 'search'; filter.placeholder = '搜索模型名称'; filter.setAttribute('aria-label',label + '模型搜索');
      filter.onkeydown = e => { if (e.key === 'Enter') e.preventDefault(); };
      search.append(filter); results.replaceChildren(search,list);
      function markSelection() {
        for (const row of list.querySelectorAll('.model-row')) {
          row.lastChild.setAttribute('aria-pressed',input.value === row.firstChild.textContent);
        }
      }
      function render() {
        const query = filter.value.trim().toLowerCase();
        const matches = models.filter(m => m.toLowerCase().includes(query));
        status.textContent = `匹配 ${matches.length} / ${models.length} 个模型`;
        list.replaceChildren();
        for (const model of matches.slice(0,100)) {
          const row = node('div','model-row');
          const pick = button('选择', () => {
            input.value = model; markSelection(); status.textContent = `已选${label} · ${model}`;
          },'model-pick');
          pick.setAttribute('aria-label',`${model} 设为${label}`);
          row.append(node('code','',model),pick); list.append(row);
        }
        if (matches.length > 100) list.append(node('small','muted','仅显示前 100 项，输入名称可继续筛选。'));
        markSelection(); list.scrollTop = 0;
      }
      input.oninput = markSelection; filter.oninput = render; render();
      results.scrollIntoView({block:'nearest'});
    }
    const fetchModels = button(`拉取${label}模型`,async () => {
      const current = ++requestId;
      fetchModels.disabled = true; results.replaceChildren(); status.textContent = '正在获取模型列表…';
      try {
        const result = await api('runtime/models', JSON.stringify({provider,endpoint:endpoint.value,api_key:key.value}));
        if (current === requestId && form.isConnected) showModels(result.models);
      } catch (e) {
        if (current === requestId) status.textContent = e.message;
      } finally { if (current === requestId) fetchModels.disabled = false; }
    },'model-fetch');
    const bar = node('div','model-bar'); bar.append(fetchModels,status); section.append(bar,results);
    endpoint.oninput = key.oninput = () => { invalidate(); updateClear(); };
    if (provider === 'fallback') section.addEventListener('input', () => { clearBackup = false; });
    if (provider === 'fallback') {
      bar.append(button('清空兜底', () => {
        endpoint.value = input.value = key.value = ''; clearBackup = true; invalidate();
        status.textContent = '保存后关闭兜底并清除其密钥。';
        updateClear();
      },'link'));
    }
    return invalidate;
  }
  const resetMain = modelPicker(main,'primary','主用');
  const resetBackup = modelPicker(backup,'fallback','兜底');
  checkbox.onchange = () => {
    resetMain(); resetBackup();
    for (const input of keys) input.disabled = checkbox.checked;
  };
  function updateClear() { checkbox.disabled = Array.from(keys).some(input => input.value); }
  fields.oninput = updateClear;
  form.onsubmit = async event => {
    event.preventDefault(); save.disabled = true;
    const values = new FormData(form), payload = {};
    for (const prefix of ['jev','model_review','model_review_fallback']) {
      for (const suffix of ['_endpoint','_model','_api_key']) {
        const name = prefix + suffix;
        if (suffix !== '_api_key' || values.get(name)) payload[name] = values.get(name) || '';
      }
      if (checkbox.checked) payload['clear_' + prefix + '_key'] = true;
      if (clearBackup) payload.clear_model_review_fallback_key = true;
    }
    payload.jev_workers = Number(values.get('jev_workers'));
    payload.jev_rate_per_minute = Number(values.get('jev_rate_per_minute'));
    try {
      const saved = await api('runtime/config', JSON.stringify(payload));
      $('dialog').close();
      toast(saved.restartRequired ? '模型配置有变更，请重启机器人；JEV 并发与速率会在下一批更新。'
        : saved.jevLimitsChanged ? 'JEV 并发与速率已保存，将在下一批热加载。' : '配置没有变化。');
      updateStatus(true);
    }
    catch (error) { feedback.textContent = error.message || '保存失败'; feedback.hidden = false; save.disabled=false; }
  };
  popup('JEV 与复核模型配置', form);
}
$('runtimeConfig').onclick = showRuntimeConfig;
$('settingsTab').onclick = () => {
  function setting(label, key) {
    const row = node('label','setting',label), input = node('input'); input.type = 'checkbox';
    input.checked = document.body.classList.contains(key);
    input.onchange = () => {
      if (key === 'night' && !reduced.matches) {
        const ripple = node('i','themeRipple'); row.append(ripple);
        setTimeout(() => ripple.remove(),450);
      }
      document.body.classList.toggle(key, input.checked); localStorage.setItem(key, input.checked ? '1' : '0');
    };
    if (key === 'night') {
      const sun = icon('sun'); sun.classList.add('themeSun');
      const moon = icon('moon'); moon.classList.add('themeMoon');
      const symbol = node('span','themeSymbol'); symbol.append(sun,moon); row.prepend(symbol);
    }
    row.append(input); return row;
  }
  const items = [node('small','muted',`当前账号：${username} · ${role === 'admin' ? '管理员' : '只读'}`), setting('午夜紫深色模式','night'),setting('名单仅显示昵称','compact')];
  if (role === 'admin') items.push(button('查看管理员访问记录', () => showAudit(), 'link'));
  items.push(button('退出登录', () => { $('dialog').close(); $('close').click(); },'logout'));
  popup('显示设置', ...items);
};
$('groupsTab').onclick = () => role === 'admin' ? groupDesk() : groupRank();
function sourceGroups() {
  const groups = new Map();
  for (const p of people.filter(p => p.contacted === (state === 'done'))) {
    for (const g of p.groups) groups.set(g, (groups.get(g) || 0) + 1);
  }
  const rows = [...groups].sort((a,b) => b[1]-a[1]).map(([name,n]) => {
    const row = button(name, () => {
      $('dialog').close(); view(false); lane = 'all'; $('query').value = name; filter();
    },'group');
    row.append(node('small','',n + ' 人')); return row;
  });
  popup('来源群聊 · ' + (state === 'done' ? '已联系' : '未联系'), button('返回群聊',groupDesk,'primary'), ...(rows.length ? rows : ['暂无群聊记录']));
}
function stamp(time, full = false) {
  if (!time) return '';
  const d = new Date(time), t = d.toTimeString().slice(0,5);
  if (!full && d.toDateString() === new Date().toDateString()) return t;
  const date = [d.getFullYear(), d.getMonth()+1, d.getDate()].map(x => String(x).padStart(2,'0'));
  return full ? date.join('.') + '  ' + t : date.slice(1).join('/');
}
// 只对视口内的行做位移动画。快速输入时移除上一帧的淡出层，避免堆积。
function visibleRows(rows) {
  const visible = new Map(), bounds = rows.getBoundingClientRect();
  let first = 0, end = rows.children.length;
  while (first < end) {
    const mid = (first + end) >> 1;
    if (rows.children[mid].getBoundingClientRect().bottom <= bounds.top) first = mid + 1;
    else end = mid;
  }
  for (let i = first; i < rows.children.length && visible.size < 32; i++) {
    const el = rows.children[i], rect = el.getBoundingClientRect();
    if (rect.top >= bounds.bottom || !el.classList.contains('person')) break;
    visible.set(el.querySelector('.personMain').dataset.number, {el, rect});
  }
  return visible;
}
function filter() {
  const rows = $('rows');
  rows.parentElement.querySelectorAll('.filterExit').forEach(el => el.remove());
  const before = !reduced.matches && rows.clientHeight ? visibleRows(rows) : null;
  selectedNumbers.clear();
  $('desk').classList.remove('reading'); rows.scrollTop = 0; render(null);
  if (!before) return;
  const after = visibleRows(rows), bounds = rows.getBoundingClientRect();
  for (const [id, {el,rect}] of after) {
    const prev = before.get(id);
    before.delete(id);
    const y = prev ? prev.rect.top - rect.top : 6;
    if (Math.abs(y) > .5 || !prev) el.animate([{translate:'0 '+y+'px', opacity:prev ? 1 : 0},
      {translate:'0 0',opacity:1}],{duration:175,easing:'ease-out'});
  }
  for (const {el,rect} of before.values()) {
    if (rect.bottom <= bounds.top || rect.top >= bounds.bottom) continue;
    // 淡出的是刚移出的旧节点，不能接收点击或键盘焦点。
    el.inert = true; el.classList.add('filterExit');
    Object.assign(el.style,{left:rect.left+'px',top:rect.top+'px',width:rect.width+'px',height:rect.height+'px',
      clipPath:'inset('+Math.max(0,bounds.top-rect.top)+'px 0 '+Math.max(0,rect.bottom-bounds.bottom)+'px 0)'});
    rows.parentElement.append(el);
    const fade = el.animate([{opacity:.75},{opacity:0,translate:'-9px 0'}],{duration:115,easing:'ease-out'});
    fade.onfinish = fade.oncancel = () => el.remove();
  }
}
function switchFilter(el) {
  const prev = el.parentElement.querySelector('[aria-pressed=true]');
  if (!prev || prev === el || reduced.matches) return;
  el.style.setProperty('--slide-x', (prev.offsetLeft - el.offsetLeft)+'px');
  el.style.setProperty('--slide-width', prev.offsetWidth / el.offsetWidth);
  prev.classList.remove('slideTab'); el.classList.add('slideTab');
}
lanes.forEach(el => el.onclick = () => { switchFilter(el); lane = el.dataset.lane; filter(); });
tabs.forEach(el => el.onclick = () => { switchFilter(el); state = el.dataset.state; filter(); });
$('query').oninput = filter;
function updateIdentityPicker() {
  const picker = $('identityPicker');
  picker.querySelector('#identityToggle span').textContent = ({all:'\u6240\u6709\u8eab\u4efd',username:'\u6709\u7528\u6237\u540d',nickname:'\u4ec5\u6635\u79f0'})[identityMode];
  picker.querySelectorAll('[data-identity]').forEach(option => option.setAttribute('aria-selected', String(option.dataset.identity === identityMode)));
  $('identityToggle').setAttribute('aria-expanded', String(picker.open));
}
$('identityPicker').ontoggle = updateIdentityPicker;
$('identityToggle').onkeydown = event => {
  if (event.key === 'ArrowDown' || event.key === 'Enter' || event.key === ' ') {
    event.preventDefault(); $('identityPicker').open = true;
    $('identityPicker').querySelector('[data-identity="' + identityMode + '"]').focus();
  }
};
$('identityPicker').querySelectorAll('[data-identity]').forEach(option => {
  option.onclick = () => {
    identityMode = option.dataset.identity; updateIdentityPicker(); $('identityPicker').open = false;
    $('identityToggle').focus(); filter();
  };
  option.onkeydown = event => {
    if (event.key === 'Escape') { $('identityPicker').open = false; $('identityToggle').focus(); }
  };
});
document.addEventListener('click', event => {
  if (!$('identityPicker').contains(event.target)) $('identityPicker').open = false;
});
const maxSelected = 100;
$('selectVisible').onchange = () => {
  selectedNumbers.clear();
  if ($('selectVisible').checked) matches.slice(0, maxSelected).forEach(p => selectedNumbers.add(p.number));
  updateBulkToolbar();
};
$('bulkAction').onclick = () => bulkContact();
function updateBulkToolbar() {
  const count = selectedNumbers.size;
  const limit = Math.min(matches.length, maxSelected);
  $('selectLabel').textContent = matches.length > maxSelected ? `选前 ${maxSelected} 位` : '选择当前结果';
  $('selectionCount').textContent = `已选 ${count} 位`;
  $('bulkAction').textContent = state === 'todo' ? '批量标记已联系' : '批量恢复未联系';
  $('bulkAction').disabled = saving || count === 0;
  $('selectVisible').disabled = saving || !limit;
  $('selectVisible').checked = limit > 0 && count === limit;
  $('selectVisible').indeterminate = count > 0 && count < limit;
  for (const input of $('rows').querySelectorAll('.personSelect')) {
    input.checked = selectedNumbers.has(Number(input.value));
    input.disabled = saving || (!input.checked && count >= maxSelected);
  }
}
function personRow(p, terms) {
  const row = node('div','person' + (p.contacted ? ' contacted' : ''));
  const check = node('input','personSelect'); check.type = 'checkbox'; check.value = p.number;
  check.checked = selectedNumbers.has(p.number); check.setAttribute('aria-label','选择 '+p.name);
  check.onchange = () => { if (check.checked) selectedNumbers.add(p.number); else selectedNumbers.delete(p.number); updateBulkToolbar(); };
  const main = button('',() => choose(p.number,true),'personMain'); main.dataset.number = p.number;
  const summary = lane === 'down' ? p.downSummary : p.upSummary || p.downSummary;
  const avatar = node('span','avatar c' + (p.number % 6),Array.from(p.name)[0]);
  const hit = [p.username && '@'+p.username,...p.groups].find(x => x && terms.some(t=>x.toLowerCase().includes(t)));
  main.append(avatar,highlightTerms(node('strong','',p.name),terms),highlightTerms(node('span','preview',hit || summary || '暂无摘要'),terms));
  if (newNumbers.has(p.number)) row.classList.add('fresh');
  if (role === 'admin') row.append(check);
  row.append(main,node('time','',stamp(p.time)));
  return row;
}
// 只测量变动行附近的可见节点。先更新数据和焦点，再用旧位置做过渡，动画不阻塞操作。
function rowMotion(rows, index, leaving) {
  if (reduced.matches || index < 0 || !rows.clientHeight) return;
  const box = rows.getBoundingClientRect(), positions = new Map();
  const target = rows.children[index];
  const anchor = target || rows.lastElementChild;
  if (!anchor) return;
  const rect = anchor.getBoundingClientRect();
  if (rect.bottom < box.top || rect.top > box.bottom) return;
  for (let el = anchor; el; el = el.nextElementSibling) {
    const top = el.getBoundingClientRect().top;
    positions.set(el, top);
    if (top > box.bottom) break;
  }
  for (let el = anchor.previousElementSibling; el; el = el.previousElementSibling) {
    const r = el.getBoundingClientRect();
    if (r.bottom < box.top) break;
    positions.set(el, r.top);
  }
  const timing = {duration:180, easing:'cubic-bezier(.2,.75,.25,1)'};
  return () => {
    const offsets = [];
    for (const [el,top] of positions) if (el.isConnected) offsets.push([el,top-el.getBoundingClientRect().top]);
    for (const [el,dy] of offsets) if (Math.abs(dy) > .5 && Math.abs(dy) <= rect.height*1.5) {
      el.animate([{translate:'0 '+dy+'px'},{translate:'0 0'}],timing);
    }
    if (!leaving) {
      rows.children[index]?.animate([{translate:'-26px 0',opacity:.25},{translate:'0 0',opacity:1}],timing);
    } else if (target && !target.isConnected) {
      const ghost = node('div','rowExit');
      ghost.inert = true;
      ghost.append(target.querySelector('.avatar').cloneNode(true),node('strong','',target.querySelector('strong').textContent));
      Object.assign(ghost.style,{top:rect.top+'px',left:box.left+'px',width:rect.width+'px',height:rect.height+'px',
        clipPath:'inset('+Math.max(0,box.top-rect.top)+'px 0 '+Math.max(0,rect.bottom-box.bottom)+'px 0)'});
      rows.parentElement.append(ghost);
      const x = rect.left-box.left;
      const exit = ghost.animate([{opacity:.9,translate:x+'px 0'},{opacity:0,translate:(x-42)+'px 0'}],{duration:130,easing:'ease-out'});
      exit.oncancel = exit.onfinish = () => ghost.remove();
    }
  };
}
function render(preferred, open = false, preserve = false, changed = null, preview = null) {
  if (!rosterReady) return;
  const before = matches;
  const query = $('query').value.trim().replace(/^@/, '').toLowerCase();
  const {match:searchMatch,tokens,terms} = compileSearch(query);
  searchChips(tokens);

  const pool = people.filter(p => (identityMode === 'all' || (identityMode === 'username') === Boolean(p.username)) && searchMatch(p));
  const subset = pool.filter(p => p.contacted === (state === 'done'));
  for (const el of tabs) {
    el.setAttribute('aria-pressed', el.dataset.state === state);
    changeNumber(el.querySelector('small'),pool.filter(p => p.contacted === (el.dataset.state === 'done')).length);
  }
  const inLane = key => subset.filter(p => key === 'all' || p[key]);
  for (const el of lanes) {
    el.setAttribute('aria-pressed', el.dataset.lane === lane);
    changeNumber(el.querySelector('small'),inLane(el.dataset.lane).length);
  }
  matches = inLane(lane);
  const visible = new Set(matches.map(p => p.number));
  selectedNumbers.forEach(n => { if (!visible.has(n)) selectedNumbers.delete(n); });
  // 单人标记和撤销只改变一行，保留其余节点、滚动位置和焦点。
  const rows = $('rows');
  const oldIndex = changed ? before.indexOf(changed) : -1;
  const index = changed ? matches.indexOf(changed) : -1;
  const animateRows = changed && oldIndex !== index ? rowMotion(rows, Math.max(oldIndex,index), oldIndex >= 0) : null;
  if (oldIndex >= 0 && index < 0 && matches.length && matches.length === before.length - 1) {
    rows.children[oldIndex].remove();
  } else if (oldIndex < 0 && index >= 0 && before.length && matches.length === before.length + 1) {
    rows.insertBefore(personRow(changed,terms),rows.children.item(index));
  } else {
    rows.replaceChildren(...matches.map(p => personRow(p,terms)));
  }
  if (!matches.length) {
    const empty = node('div','empty',query ? '没找到匹配的线索' : state === 'done' ? '暂无已联系记录' : '暂无未联系线索');
    const cat = $('pet').querySelector('svg').cloneNode(true); cat.classList.add('emptyCat'); empty.prepend(cat);
    if (query) empty.append(button('清除搜索', () => { $('query').value = ''; filter(); }));
    $('rows').append(empty); $('desk').classList.remove('reading');
  }
  updateBulkToolbar();
  choose(matches.some(p => p.number === preferred) ? preferred : matches[0]?.number, open, preserve, Boolean(changed), preview);
  animateRows?.();
}
function choose(number, open = false, preserve = false, advancing = false, preview = null) {
  const keep = preserve && selected === number && displayed;
  const version = ++readVersion;
  selected = number; if (!keep) displayed = '';
  const index = matches.findIndex(p => p.number === number), p = matches[index];
  actions.hidden = !p;
  for (const row of $('rows').querySelectorAll('.personMain')) {
    const pressed = String(+row.dataset.number === number);
    if (row.getAttribute('aria-pressed') !== pressed) row.setAttribute('aria-pressed',pressed);
  }
  $('mark').removeAttribute('aria-busy');
  if (!p) { $('detail').replaceChildren(node('div','empty','暂无可展示的线索')); return; }
  if (!keep) $('rows').children[index].scrollIntoView({block:'nearest'});
  if (open) $('desk').classList.add('reading');
  $('position').textContent = `${index+1} / ${matches.length}`;
  $('next').disabled = matches.length < 2;
  $('mark').hidden = role !== 'admin';
  $('mark').replaceChildren(icon(p.contacted ? 'refresh' : 'check'), p.contacted ? '恢复未联系' : '标为已联系');
  if (keep) return;
  $('detail').scrollTop = 0;
  const sheet = node('div', advancing ? 'sheet advancing' : 'sheet');
  const head = node('div','personHead'); head.append(node('h1','',p.name));
  if (p.up) head.append(node('span','tag','上游'));
  if (p.down) head.append(node('span','tag down','下游'));
  const summary = node('div');
  for (const text of [p.upSummary, p.downSummary]) if (text) summary.append(node('p','',text));
  const loading = node('div','empty loadingPixels','正在加载原文和来源…');
  loading.setAttribute('role','status');
  sheet.append(head, summary, loading);
  $('detail').replaceChildren(sheet);
  // 预览仅在这次保存中有效。实际打开时仍核对最新详情并记录访问。
  if (preview && preview.number === number) preview.load.then(data => {
    if (data && version === readVersion && !displayed && sheet?.isConnected) renderDetail(p, data, sheet);
  });
  api('people/' + number).then(data => {
    if (version === readVersion && JSON.stringify(data) !== displayed) renderDetail(p, data, sheet);
  }).catch(e => {
    if (version !== readVersion) return;
    const retry = button('重试', () => choose(number));
    if (loading.isConnected) {
      loading.classList.remove('loadingPixels');
      loading.replaceChildren(e.message || '原文和来源暂时无法加载。', retry);
    } else {
      toast(e.message || '原文和来源刷新失败');
    }
  });
}
$('back').onclick = () => { $('desk').classList.remove('reading'); $('rows').querySelector('[aria-pressed=true]')?.scrollIntoView({block:'nearest'}); };
// 保留系统边缘返回、纵向滚动、缩放和长按选字；滑动始终绑定按下时的账号。
function mobileSwipe(container, list) {
  let start;
  function reset(gesture) {
    if (!gesture?.offset) return;
    const el = gesture.el;
    el.classList.remove('swiping','swipeReady');
    el.style.translate = '';
    if (!reduced.matches && el.isConnected) {
      el.animate([{translate:gesture.offset+'px 0'}, {translate:'0 0'}],
        {duration:165,easing:'cubic-bezier(.2,.8,.3,1.15)'});
    }
  }
  function cancel() { reset(start); start = null; }
  container.addEventListener('pointerdown', e => {
    cancel();
    if (e.pointerType !== 'touch' || !e.isPrimary || innerWidth > 720 ||
        e.clientX < 32 || e.clientX > innerWidth-32 || saving ||
        e.target.closest('a,input,summary,.picker,button:not(.personMain)')) return;
    const row = e.target.closest('.personMain');
    if (list && (!row || role !== 'admin' || state !== 'todo')) return;
    const el = list ? row.closest('.person') : container.querySelector('.sheet');
    if (el) start = {el,id:e.pointerId,x:e.clientX,y:e.clientY,time:e.timeStamp,number:list ? +row.dataset.number : selected};
  });
  container.addEventListener('pointercancel',cancel);
  container.addEventListener('pointermove', e => {
    if (!start || e.pointerId !== start.id) return;
    const dx = e.clientX-start.x, dy = Math.abs(e.clientY-start.y);
    if (dy > 34 || !window.getSelection().isCollapsed || !start.el.isConnected) return cancel();
    if (role !== 'admin' || state !== 'todo' || reduced.matches) return;
    if (!start.offset && (dx > -9 || dy > -dx)) return;
    start.offset = Math.max(-112,Math.min(-1,dx));
    start.el.classList.add('swiping');
    start.el.classList.toggle('swipeReady',dx < -90);
    start.el.style.translate = start.offset+'px 0';
  });
  container.addEventListener('pointerup', e => {
    const from = start; start = null;
    if (!from) return;
    const dx = e.clientX-from.x;
    const valid = from.id === e.pointerId && from.el.isConnected && (from.offset || e.timeStamp-from.time <= 650) &&
      window.getSelection().isCollapsed && Math.abs(e.clientY-from.y) <= 34 && !saving && innerWidth <= 720;
    if (!valid || dx >= -90 || role !== 'admin' || state !== 'todo' || (!list && selected !== from.number) ||
        !matches.some(p => p.number === from.number && !p.contacted)) {
      reset(from);
      if (valid && !list && dx > 90) $('back').click();
      return;
    }
    // 保存中保持露出的提示，避免慢网时先弹回再移出。失败则恢复原位置。
    if (from.offset) from.el.classList.add('swipeSaving');
    mark(from.number,true).finally(() => {
      from.el.classList.remove('swipeSaving');
      reset(from);
    });
  });
}
mobileSwipe($('rows'),true);
mobileSwipe($('detail'),false);
function nextNumber() { return matches[(matches.findIndex(p => p.number === selected)+1) % matches.length]?.number; }
$('next').onclick = () => choose(nextNumber(), true, false, true);
// 必须是成功保存让整个未联系名单归零，空搜索、某一方向清空都不算。
function celebrateClear(changed) {
  const empty = $('rows').querySelector('.empty');
  if (!changed || !empty || state !== 'todo' || $('query').value.trim() || people.some(p => !p.contacted)) return;
  empty.classList.add('allClear');
  const flag = node('i','clearFlag'); flag.setAttribute('aria-hidden','true');
  empty.prepend(flag,node('b','clearTitle','ALL CLEAR!'));
}
async function bulkContact() {
  if (saving || !csrf) return;
  const numbers = matches.filter(p => selectedNumbers.has(p.number)).map(p => p.number);
  if (!numbers.length) return;
  const contacted = state === 'todo';
  const version = epoch;
  saving = true; busy();
  try {
    const result = await api('people/bulk', JSON.stringify({numbers,action:contacted ? 'contact' : 'restore'}));
    if (version !== epoch) return;
    const cleared = result.contacted && people.some(p => !p.contacted && result.numbers.includes(p.number));
    for (const number of result.numbers) {
      const person = people.find(p => p.number === number);
      if (person) person.contacted = result.contacted;
      selectedNumbers.delete(number);
    }
    render(selected);
    celebrateClear(cleared);
    renderPipeline(lastStatus,$('flowScope').textContent);
    toast(`已批量${contacted ? '标记' : '恢复'} ${result.numbers.length} 位`);
  } catch (e) { if (version === epoch) toast(e.message); }
  finally { saving = false; busy(); }
}
async function mark(number, contacted, undo = false) {
  if (saving || !csrf) return;
  const version = epoch, p = people.find(x => x.number === number);
  if (!p) return;
  const row = $('rows').querySelector(`[data-number="${number}"]`);
  row?.setAttribute('aria-busy','true');
  if (selected === number) $('mark').setAttribute('aria-busy','true');
  // 在请求出发时就落章，只在服务器确认后亮勾并开放撤销。
  const receipt = node('span','contactReceipt');
  const seal = node('span',contacted ? 'contactStamp' : '',contacted ? '标记中…' : '恢复中…');
  if (!undo) {
    receipt.append(node('strong','',p.name),seal);
    receipt.classList.add('pending');
    clearTimeout(timer);
    $('toast').replaceChildren(receipt); $('toast').hidden = false;
  }
  saving = true; busy();
  const next = nextNumber();
  const preview = !undo && selected === number && next && next !== number && $('detail').clientHeight ? {number:next} : null;
  try {
    const request = api(`people/${number}/${contacted ? 'contact' : 'restore'}`, '');
    if (preview) preview.load = api('people/'+next+'/preview').catch(() => null);
    const result = await request;
    if (version !== epoch) return;
    const cleared = !p.contacted && result.contacted;
    p.contacted = result.contacted;
    contactVersions.set(number, ++contactEpoch);
    // 盖章跟随本次保存的账号，切换详情不用等动画，也不会把章盖到下一位身上。
    render(undo ? number : selected === number ? nextNumber() : selected, false, true, p, preview);
    renderPipeline(lastStatus,$('flowScope').textContent);
    celebrateClear(cleared);
    if (undo) { toast('已撤销'); return; }
    receipt.classList.remove('pending');
    seal.textContent = contacted ? '已联系 ✓' : '已恢复未联系';
    toast(receipt, () => mark(number, !contacted, true));
  } catch (e) { if (version === epoch) toast(e.message); }
  finally {
    row?.removeAttribute('aria-busy'); $('mark').removeAttribute('aria-busy');
    saving = false; busy();
    if (refreshQueued && csrf) { refreshQueued = false; setTimeout(() => refresh(true), 0); }
  }
}
$('mark').onclick = () => mark(selected, state === 'todo');
function copyRow(label, value, fallback) {
  const line = node('div','identity'); line.append(node('span','',label));
  if (!value) { line.append(node('span','muted',fallback)); return line; }
  let reset;
  const copy = button(value, async () => {
    try {
      await navigator.clipboard.writeText(value);
      copy.classList.add('copied'); copy.lastChild.replaceWith(icon('check'));
      copy.setAttribute('aria-label','已复制'+label+' '+value);
      clearTimeout(reset); reset = setTimeout(() => {
        copy.classList.remove('copied'); copy.lastChild.replaceWith(icon('copy')); copy.removeAttribute('aria-label');
      },1400);
    }
    catch { window.prompt('请手动复制' + label, value); }
  },'copy');
  copy.title = '复制' + label; copy.append(icon('copy')); line.append(copy); return line;
}
function external(text, href) {
  const link = node('a','link',text); link.href = href; link.target = '_blank'; link.rel = 'noopener noreferrer';
  link.append(icon('external')); return link;
}
function evidencePopup(trigger,title,box) {
  const scroll = $('detail').scrollTop, dialog = $('dialog');
  popup(title,box);
  dialog.addEventListener('close', () => {
    if (trigger.isConnected) { trigger.focus({preventScroll:true}); $('detail').scrollTop = scroll; }
  },{once:true});
}
async function showContext(p, item, trigger) {
  const box = node('div','context','正在读取…'); evidencePopup(trigger,'群聊上下文', box);
  try {
    const data = await api(`people/${p.number}/context/${item.ref}`);
    const message = (r, active = false) => {
      const el = node('p',active ? 'highlight' : '');
      el.append(node('b','',r.sender || '匿名用户'),node('time','',stamp(r.time,true)),node('span','',r.text)); return el;
    };
    const original = message({sender:p.name,time:item.time,text:item.full},true);
    box.replaceChildren(...data.before.map(r=>message(r)),original,...data.after.map(r=>message(r)));
    if (!data.before.length && !data.after.length) box.append('没有留存相邻群消息');
    if (box.isConnected && $('dialog').open) original.scrollIntoView({block:'center'});
  } catch (e) { box.textContent = e.message; }
}
let displayed = '';
function renderDetail(p, data, sheet = node('div','sheet')) {
  displayed = JSON.stringify(data);
  const head = node('div','personHead'); head.append(node('h1','',p.name));
  for (const [label] of data.notes) {
    const down = label === '下游客户';
    head.append(node('span','tag' + (down ? ' down' : ''),down ? '下游' : label === '潜在上游' ? label : '上游'));
  }
  const sources = data.sources;
  const query = $('query').value.trim().toLowerCase();
  const wanted = lane === 'down' ? '下游' : lane === 'up' ? '上游' : '';
  const candidates = sources.filter(s => !wanted || wanted === s.lane);
  const first = candidates.find(s => query && s.group.toLowerCase().includes(query)) || candidates.find(s => s.quote) || candidates[0] || sources[0];
  const pane = node('article','letter');
  function display(item) {
    const who = copyRow('账号',data.username && '@'+data.username,role === 'readonly' ? '只读隐藏' : '无公开用户名');
    if (data.username) who.append(external('Telegram','https://t.me/'+encodeURIComponent(data.username)));
    const group = copyRow('来源群',item?.group,role === 'readonly' ? '只读隐藏' : item && !item.ref ? item.kind : '未记录群名');
    const time = node('time','',stamp(item?.time || p.time,true));
    head.querySelector('time')?.remove(); head.append(time);
    const down = item?.lane === '下游';
    const note = data.notes.find(([name]) => (name === '下游客户') === down);
    const reason = item?.reason || note?.[1] || '暂无留存证据';
    const focus = node('div','focus');
    const label = node('span','eyebrow','线索重点'); label.prepend(node('i','star','✦'));
    const [sentence, ...rest] = reason.split(/(?<=[。；！？])/u);
    const summary = sentence.length > 40 ? sentence.match(/^.{8,38}[，,、]/u)?.[0] || sentence : sentence;
    if (summary !== sentence) rest.unshift(sentence.slice(summary.length));
    const heading = node('h2','',summary.replace(/[，,、]$/, ''));
    const byline = [note?.[0], item?.kind, rest.join('')].filter(Boolean).join(' · ');
    focus.append(label,heading,node('p','',byline));
    pane.replaceChildren(who,group,focus);
    if (item) {
      const quote = node('div','quote');
      const label = node('strong','','原话'); label.prepend(node('span','','“'));
      const full = button('查看全文', () => evidencePopup(full,'消息全文',node('p','full',item.full)));
      quote.append(label); if (item.full) quote.append(full);
      quote.append(node('p','',item.quote || '暂无可展示的原话')); pane.append(quote);
      const links = node('div','links');
      if (/^https:\/\/t\.me\/[a-zA-Z0-9_]+\/\d+$/.test(item.link)) links.append(external('打开原消息',item.link));
      if (item.ref) {
        const context = button('查看上下文', () => showContext(p,item,context)); context.prepend(icon('chat')); links.append(context);
      }
      pane.append(links);
    }
    if (data.fields.length && !down) {
      const facts = node('details','facts'); facts.append(node('summary','','供货条件 · ' + data.fields.length));
      for (const [key,val,kind,when] of data.fields) {
        const row = node('p','',key+'　'+val); row.append(node('small','',[kind,when].filter(Boolean).join(' · '))); facts.append(row);
      }
      pane.append(facts);
    }
  }
  display(first);
  sheet.replaceChildren(head,pane);
  if (sources.length > 1) {
    const other = node('div','other',`全部来源 (${sources.length})`);
    const entries = sources.map((s,i) => [i,`${s.lane} · ${s.group || s.kind} · ${stamp(s.time,true)}`]);
    other.append(choicePicker('切换线索来源',entries,sources.indexOf(first),i => display(sources[i])));
    sheet.append(other);
  }
  if (!sheet.isConnected) $('detail').replaceChildren(sheet);
}
window.addEventListener('DOMContentLoaded', openWorkbench);

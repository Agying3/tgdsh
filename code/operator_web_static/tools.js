'use strict';

function openPerson(number) {
  const p = people.find(person => person.number === number);
  if (!p) { toast('该线索已不在当前名单中，请刷新'); return; }
  $('dialog').close(); view(false); state = p.contacted ? 'done' : 'todo';
  lane = 'all'; identityMode = 'all'; updateIdentityPicker(); $('query').value = '';
  selectedNumbers.clear(); render(number, true);
}

function pickSuppliers(previous = []) {
  const suppliers = people.filter(p => p.up);
  const chosen = new Set(previous.filter(n => suppliers.some(p => p.number === n)));
  const box = node('div','supplierPicker'), list = node('div','pickList'), search = node('input');
  search.type = 'search'; search.placeholder = '搜索上游昵称、账号或群名'; search.setAttribute('aria-label',search.placeholder);
  const submit = button('', () => compareSuppliers([...chosen]), 'primary');
  function update() {
    submit.textContent = '对比已选 · ' + chosen.size + ' / 4'; submit.disabled = chosen.size < 2;
    for (const check of list.querySelectorAll('input')) check.disabled = !check.checked && chosen.size >= 4;
  }
  function draw() {
    const term = search.value.trim().replace(/^@/,'').toLowerCase();
    list.replaceChildren();
    for (const p of suppliers) {
      if (![p.name,p.username,...p.groups].some(x => x?.toLowerCase().includes(term))) continue;
      const row = node('label','pick'), check = node('input'), caption = node('span','',p.name);
      check.type = 'checkbox'; check.checked = chosen.has(p.number);
      check.onchange = () => { if (check.checked) chosen.add(p.number); else chosen.delete(p.number); update(); };
      caption.append(node('small','',p.username ? '@'+p.username : p.groups[0] || '无用户名'));
      row.append(check,caption,node('small','',p.contacted ? '已联系' : '未联系')); list.append(row);
    }
    if (!list.children.length) list.append(node('p','muted','没有匹配的上游'));
    update();
  }
  search.oninput = draw; draw();
  box.append(search,list,submit); popup('上游对比 · 选 2–4 位',box);
}
$('compareTab').onclick = () => pickSuppliers();

async function compareSuppliers(ids) {
  const box = node('div','comparison'), grid = node('div','matrix'), proof = node('div','proof');
  box.append(button('重新选择',() => pickSuppliers(ids)),node('small','','高亮表示有差异，点数值查看原话'),grid,proof);
  grid.textContent = '正在读取供货条件…'; popup('上游对比 / compare.exe',box);
  try {
    const data = await Promise.all(ids.map(n => api('people/'+n)));
    if (!box.isConnected) return;
    const suppliers = ids.map(n => people.find(p => p.number === n));
    const table = node('table'), head = table.createTHead().insertRow();
    head.append(node('th','','供货条件'));
    for (const p of suppliers) {
      const th = node('th'); th.append(button(p.name,() => openPerson(p.number)),node('small','',p.username ? '@'+p.username : '编号 '+p.number)); head.append(th);
    }
    const tbody = table.createTBody();
    const labels = new Set(data.flatMap(d => d.fields.map(f => f[0])));
    for (const label of labels) {
      const values = data.map(d => d.fields.find(f => f[0] === label));
      const row = tbody.insertRow(); row.append(node('th','',label));
      row.classList.toggle('diff',new Set(values.map(f => f?.[1])).size > 1);
      values.forEach((field,i) => {
        const cell = row.insertCell();
        if (!field) { cell.append(node('span','muted','未知')); return; }
        const [,value,origin,time] = field;
        const control = button(value, () => {
          const src = data[i].proof[label];
          proof.replaceChildren(node('b','',suppliers[i].name+' · '+label),
            node('p','',src.quote || '该记录未保留原话'),node('small','',[origin,src.group,Number.isFinite(Date.parse(time)) ? stamp(time,true) : time].filter(Boolean).join(' · ')));
          for (const el of tbody.querySelectorAll('button')) el.setAttribute('aria-pressed',String(el === control));
          proof.scrollIntoView({block:'nearest'});
        });
        cell.append(control,node('small','',origin));
      });
    }
    grid.replaceChildren(labels.size ? table : node('p','muted','这些上游还没有记录供货条件。'));
  } catch (e) { grid.textContent = e.message; }
}


// Searches stay on this page. Missing or ambiguous quantities never satisfy a numeric filter.
const recentQueries = [];
function compileSearch(query) {
  const tests = [], tokens = [], original = query;
  const direct = p => [p.name,p.username,...p.groups].some(x => x?.toLowerCase().includes(original));
  query = query.normalize('NFKC').replace(/\s+/g,' ');
  query = query.replace(/(?:最近|近|过去)\s*([一二两三四五六七八九十]|\d+)\s*天|今天/g, (s,d) => {
    const days = s === '今天' ? 1 : Number(d) || ' 一二三四五六七八九十'.indexOf(d.replace('两','二'));
    const start = new Date(); start.setHours(0,0,0,0); start.setDate(start.getDate()-days+1);
    tokens.push(s);
    tests.push(p => Date.parse(p.time) >= +start); return ' ';
  });
  const comparisons = {'低于':'<','小于':'<','高于':'>','超过':'>','至少':'>=','不低于':'>=','不超过':'<=','至多':'<=','≥':'>=','≤':'<='};
  query = query.replace(/(价格|报价|单价|并发|rpm)\s*(不低于|不超过|低于|小于|高于|超过|至少|至多|[<>]=?|[≥≤=])\s*(\d+(?:\.\d+)?)/g,(_,label,op,n) => {
    tokens.push(_);
    const key = label==='rpm' ? 'rpm' : label==='并发' ? 'concurrency' : 'price';
    tests.push(p => {
      const text = (p.facts[key] || '').replace(/(\d),(?=\d{3}\b)/g,'$1');
      const value = text.match(/^(?:[￥¥$]|rpm\s*[:：]?)?\s*(\d+(?:\.\d+)?)\s*(万|k)?(?:元|美元|rpm|并发|倍|折)?(?:\s*\/[^\d]+)?$/i);
      if (!value) return false;
      const x = +value[1]*(value[2]==='万'?10000:value[2]?1000:1);
      return ({'<':x<+n,'>':x>+n,'<=':x<=+n,'>=':x>=+n,'=':x===+n})[comparisons[op] || op];
    }); return ' ';
  });
  const rules = [
    [/上游|供货方|供应商/g,p=>p.up], [/下游|采购需求|买家|客户/g,p=>p.down],
    [/0\s*注入|零注入|无注入/g,p=>/^(0注入|零注入|无注入|不注入|是|true|yes)$/i.test(p.facts.zero_injection?.replace(/\s/g,''))],
    [/现签|签名不复用/g,p=>/现签|不复用|独立签名/.test(p.facts.signature_reuse) && !/不支持现签|非现签|不是现签/.test(p.facts.signature_reuse)],
    [/自营(?:号池)?/g,p=>/^(自营|自有)/.test(p.facts.pool_relation)],
    [/不限客户端/g,p=>/^(不限|无限制|不限制)/.test(p.facts.client_limits)],
    [/先用后付/g,p=>/^(支持|是|先用后付|后付|true|yes)/i.test(p.facts.postpaid)]
  ];
  for (const [re,test] of rules) query = query.replace(re,token=>{tokens.push(token);tests.push(test);return ' ';});
  if (tests.length) query = query.replace(/帮我|找一下|找出|找|支持|并且|且|同时|的|有|和|[、,]/g,' ');
  const terms = query.trim().split(/\s+/).filter(Boolean);
  const match = p => {
    if (!original || (!tests.length && direct(p))) return true;
    if (!tests.every(test => test(p))) return false;
    const haystack = [p.name,p.username,...p.groups,p.upSummary,p.downSummary,...Object.values(p.facts)].join(' ').toLowerCase();
    return terms.every(term => haystack.includes(term));
  };
  return {match,terms,tokens:[...new Set([...tokens,...terms])]};
}
function searchChips(tokens) {
  const bar = $('filters');
  bar.hidden = !tokens.length;
  bar.replaceChildren(...tokens.map((token,index) => {
    const remove = button(token + ' ×', () => {
      $('query').value = tokens.filter(t => t !== token).join(' ');
      filter();
      (bar.children[Math.min(index,bar.children.length-1)] || $('query')).focus();
    },'chip');
    remove.setAttribute('aria-label','移除条件 '+token); return remove;
  }));
}
function highlightTerms(el,terms) {
  if (!terms.length) return el;
  const text = el.textContent;
  const literal = terms.map(term=>term.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')).join('|');
  const pieces = text.split(new RegExp('('+literal+')','iu'));
  if (pieces.length > 1) el.replaceChildren(...pieces.map((part,i)=>i%2 ? node('mark','',part) : part));
  return el;
}
function rememberQuery() {
  const q = $('query').value.trim();
  if (!q || !csrf) return;
  if (recentQueries.includes(q)) recentQueries.splice(recentQueries.indexOf(q),1);
  recentQueries.unshift(q); recentQueries.splice(8);
}
$('query').onchange = rememberQuery;
$('query').onkeydown = e => { if (e.key === 'Enter' && !e.isComposing) {rememberQuery(); $('query').blur();} };
$('smart').onclick = () => {
  const box = node('div','searchHelp'), input = node('input');
  input.type = 'search'; input.value = $('query').value; input.maxLength = 160; input.placeholder = '试试 价格低于 0.9 的上游';
  function apply() {
    $('query').value = input.value; rememberQuery(); lane = 'all'; $('dialog').close(); filter();
  }
  input.onkeydown = e => {if (e.key === 'Enter' && !e.isComposing) apply();};
  const tags = node('div','chips');
  for (const tag of ['上游','下游','最近三天','现签','0 注入','自营号池','不限客户端','先用后付','RPM≥2000','价格低于0.9']) {
    tags.append(button(tag,()=>{input.value = (input.value+' '+tag).trim(); input.focus();},'chip'));
  }
  box.append(input,tags,node('small','','按最近来源日期和已记录条件筛选。价格按原值比较，不换算币种或计费单位。'),button('应用筛选',apply,'primary'));
  if (recentQueries.length) {
    box.append(button('清空本页历史',()=>{recentQueries.length=0; $('smart').click();}));
    for (const q of recentQueries) box.append(button(q,()=>{input.value=q; apply();},'group'));
  }
  popup('智能搜索 / find.exe',box); input.focus();
};

$('statsTab').onclick = () => {
  const box = node('section','statistics'), periods = node('div','stat-periods'), content = node('div','stat-content');
  box.append(periods,content); popup('数据统计 / stats.exe',box);
  let version = 0, retryTimer = null, activeSuffix = '', renderedSuffix = null, renderedSignature = '';
  const cacheMessage = meta => {
    if (!meta) return null;
    if (!meta.ready) return node('p','stat-cache pending','正在后台计算，页面会自动更新…');
    if (meta.refreshFailed) return node('p','stat-cache failed','刷新失败，暂用旧数据；稍后自动重试。');
    if (meta.stale || meta.refreshing) return node('p','stat-cache stale','数据正在后台刷新，当前先显示最近完整快照。');
    return null;
  };
  const schedule = meta => {
    clearTimeout(retryTimer);
    if (!meta || !box.isConnected || !$('dialog').open || document.hidden || !meta.retryAfterMs) return;
    retryTimer = setTimeout(() => load(activeSuffix), Math.max(500, meta.retryAfterMs));
  };
  const onRevision = () => { if (box.isConnected && $('dialog').open) load(activeSuffix); };
  const onVisibility = () => { if (!document.hidden && box.isConnected && $('dialog').open) load(activeSuffix); };
  window.addEventListener('tgdsh:revision', onRevision);
  window.addEventListener('visibilitychange', onVisibility);
  $('dialog').addEventListener('close', () => {
    clearTimeout(retryTimer);
    window.removeEventListener('tgdsh:revision', onRevision);
    window.removeEventListener('visibilitychange', onVisibility);
  }, {once:true});
  for (const [label, suffix] of [['近 7 天',''],['近 30 天','/30'],['全部','/all']]) {
    const choice = button(label, () => load(suffix), 'period');
    choice.dataset.period = suffix.slice(1) || '7'; periods.append(choice);
  }
  async function load(suffix = activeSuffix) {
    activeSuffix = suffix; const current = ++version;
    const selected = [...periods.children].find(el => el.dataset.period === (suffix.slice(1) || '7'));
    for (const b of periods.children) b.setAttribute('aria-pressed',String(b === selected));
    if (renderedSuffix === suffix) showCacheNotice('正在更新统计…','stale');
    else content.replaceChildren(node('p','stat-loading','正在读取统计…'));
    try {
      const result = await api('statistics'+suffix);
      if (current !== version || !box.isConnected || !$('dialog').open) return;
      if (!result._cache?.ready) {
        showCacheNotice('正在后台计算，页面会自动更新…','pending');
        schedule(result._cache); return;
      }
      const signature = JSON.stringify([suffix,result.days,result.groups,result.jev,result.reviews,result.total,result.contacted,
        result.newPeople,result.newContacted,result.newWithUsername,result.groupCount,result.monthly]);
      if (signature !== renderedSignature) { renderedSignature = signature; render(result); }
      schedule(result._cache);
    } catch (e) {
      if (current === version && box.isConnected) {
        if (renderedSuffix === suffix) showCacheNotice(e.message,'failed');
        else content.replaceChildren(node('p','',e.message),button('重新读取',()=>load(activeSuffix)));
        schedule({retryAfterMs:5000});
      }
    }
  }
  function showCacheNotice(message, state) {
    const notice = node('p','stat-cache '+state,message);
    const current = content.querySelector('.stat-cache');
    if (current) current.replaceWith(notice);
    else if (renderedSuffix === activeSuffix && content.childElementCount) content.prepend(notice);
    else content.replaceChildren(notice);
  }
  function render(result) {
    renderedSuffix = activeSuffix;
    const {days,groups,jev,reviews,total,contacted,newPeople,newContacted,newWithUsername,monthly} = result;
    const cards = node('div','totals'), chart = node('div','trend'), legend = node('p','legend');
    const sum = key => days.reduce((n,d) => n+d[key],0);
    for (const [label,value] of [['入库消息',sum('messages')],['新增上游',sum('up')],['新增下游',sum('down')],
        ['新增人数 · 去重',newPeople],['其中已联系',newContacted],['其中未联系',newPeople-newContacted],
        ['其中有用户名',newWithUsername],['命中群数',result.groupCount]]) {
      const card = node('div','',label); card.append(node('strong','',value.toLocaleString())); cards.append(card);
    }
    const peak = Math.max(1,...days.flatMap(d => [d.up,d.down]));
    function inspect(d) { legend.textContent = d.day+'　入库 '+d.messages+' 条　上游 +'+d.up+'　下游 +'+d.down; }
    for (const d of days) {
      const cell = button('',() => inspect(d),'trendDay'); cell.onfocus = cell.onmouseenter = () => inspect(d);
      cell.setAttribute('aria-label',d.day+' 上游新增 '+d.up+' 下游新增 '+d.down);
      const svg = document.createElementNS('http://www.w3.org/2000/svg','svg'); svg.setAttribute('viewBox','0 0 48 78');
      for (const [key,x] of [['up',6],['down',26]]) {
        const rect = document.createElementNS(svg.namespaceURI,'rect'), h = 75*d[key]/peak;
        for (const [k,v] of Object.entries({x,y:76-h,width:16,height:h,rx:2,class:key})) rect.setAttribute(k,v); svg.append(rect);
      }
      cell.append(svg,node('small','',(monthly ? d.day.slice(2) : d.day.slice(5)).replace('-','/'))); chart.append(cell);
    }
    if (days.length) inspect(days.at(-1));
    const ranking = node('div','ranking');
    for (const [i,g] of groups.entries()) {
      const line = node('p',''), label = node('span','',g.name);
      label.append(node('small','muted',`上游 ${g.up} · 下游 ${g.down}`));
      line.append(node('b','',String(i+1).padStart(2,'0')),label,node('strong','',g.count+' 人')); ranking.append(line);
    }
    if (!groups.length) ranking.textContent = '这段时间还没有群线索';
    const usage = jev ? `JEV ${jev.requests} 次 · 输入 ${jev.inputs} / 输出 ${jev.outputs} tokens · ${jev.missingCost ? '部分历史费用未记录' : '估算 $'+jev.usd.toFixed(5)}` : 'JEV 暂无用量记录';
    const notice = cacheMessage(result._cache);
    content.replaceChildren(...(notice ? [notice] : []),node('small','muted',`${result.start} 至 ${result.end} · 按${monthly ? '月' : '日'}显示`),cards,
      node('p','stat-progress',`全部名单已联系 ${contacted} / ${total} 人`),node('h2','','新增趋势'),node('b','chartKey','■ 上游（含待判断）'),node('b','chartKey buyer','■ 下游'),chart,legend,
      node('small','','按本机留存记录的首次命中时间统计。同一人可分别计入上下游，新增人数只计一次。'),node('h2','','来源群 · 按命中人数排名'),
      button('群聊价值排行', () => groupRank(periods.querySelector('[aria-pressed=true]').dataset.period), 'model-fetch'),ranking,
      node('small','','展示前 10 个群。每个群内同一人只计一次，含老线索的新命中。'),node('h2','','模型用量'),node('p','',usage),
      node('p','',`复核结果 ${reviews} 条 · 上游 ${result.reviewCounts.up} / 下游 ${result.reviewCounts.down}`));
    chart.scrollLeft = chart.scrollWidth;
  }
  periods.firstChild.click();
};

let noticeVersion = 0;
function setBadge(n) {
  const badge = $('badge');
  badge.hidden = !n;
  if (n) changeNumber(badge,n > 99 ? '99+' : n);
  $('noticeTab').title = n ? n+' 条未读' : '通知中心';
}
async function updateBadge() {
  const v = ++noticeVersion, current = epoch;
  try {
    const result = await api('notifications', undefined, true);
    if (v === noticeVersion && current === epoch) setBadge(result.unread);
  } catch { /* The center reports connection errors when opened. */ }
}
$('noticeTab').onclick = () => {
  const box = node('div','inboxCenter','读取通知…'); popup('通知中心 / alerts.exe', box);
  const selectedEvents = new Set();
  async function load(action, target) {
    const current = epoch;
    ++noticeVersion;
    box.inert = true;
    try {
      const result = await api('notifications',action);
      if (epoch !== current) return;
      setBadge(result.unread);
      if (!box.isConnected || !$('dialog').open) return;
      if (target) { openPerson(target); return; }
      const controls = node('div','delivery');
      if (role === 'admin') {
        const modes = Object.entries({instant:'逐条提醒',priority:'仅重点提醒',hourly:'每小时整点汇总',daily:'每天 09:00 汇总',web:'仅网页显示'});
        let pending = result.mode;
        const save = button('保存',()=>load(pending),'primary'); save.disabled = true;
        const mode = choicePicker('Telegram 线索提醒',modes,pending,value => {
          pending = value;
          save.disabled = pending === result.mode;
        });
        controls.append(mode,save);
      } else controls.append(node('small','muted','只读账号不能修改提醒设置'));
      const previous = new Set([...box.querySelectorAll('.noticeItem.unread')].map(el => el.dataset.id));
      const head = node('div','noticeHead'), count = box.querySelector('.noticeHead b') || node('b');
      head.append(count); changeNumber(count,result.unread+' 条未读');
      const unreadIds = new Set(result.events.filter(e => !e.seen).map(e => e.id));
      selectedEvents.forEach(id => { if (!unreadIds.has(id)) selectedEvents.delete(id); });
      const selectUnread = button('选择未读',() => {
        if (selectedEvents.size === unreadIds.size) selectedEvents.clear();
        else unreadIds.forEach(id => selectedEvents.add(id));
        for (const check of box.querySelectorAll('.noticeSelect')) check.checked = selectedEvents.has(Number(check.value));
        syncSelection();
      });
      const readSelected = button('标记所选已读',()=>load('read:'+([...selectedEvents].join(','))));
      function syncSelection() {
        selectUnread.disabled = !unreadIds.size;
        selectUnread.textContent = unreadIds.size && selectedEvents.size === unreadIds.size ? '取消选择' : '选择未读';
        readSelected.disabled = !selectedEvents.size;
        readSelected.textContent = '标记所选已读' + (selectedEvents.size ? ` (${selectedEvents.size})` : '');
      }
      syncSelection();
      head.append(selectUnread,readSelected);
      if (result.unread) head.append(button('全部已读',()=>load('through:'+result.events[0].id)));
      box.replaceChildren(node('h2','','Telegram 线索提醒'),controls,
        node('small','','仅影响新线索。改模式会取消尚未生成的汇总。整点按机器人本机时间。重点为单渠道单模型 ≥2000 RPM 的明确上游，或采购分 ≥0.8 的确认买家。'),head);
      if (action === result.mode) controls.after(node('small','saved','已保存 · 从下一条线索生效'));
      if (!result.events.length) box.append(node('p','muted','还没有新通知'));
      for (const e of result.events) {
        const p = people.find(person => person.number === e.number);
        const item = node('div','noticeItem' + (e.seen ? '' : ' unread'));
        item.dataset.id = e.id;
        if (e.seen && previous.has(String(e.id))) item.classList.add('justRead');
        const check = node('input','noticeSelect'); check.type = 'checkbox'; check.checked = selectedEvents.has(e.id);
        check.value = e.id; check.disabled = e.seen; check.setAttribute('aria-label','选择 '+(p?.name || '该条通知')+' 并标为已读');
        check.onchange = () => { if (check.checked) selectedEvents.add(e.id); else selectedEvents.delete(e.id); syncSelection(); };
        const open = button('',()=>e.seen ? openPerson(e.number) : load('read:'+e.id,p?.number),'noticeOpen');
        open.disabled = e.seen && !p;
        const info = node('span','',p?.name || '暂无对应名单记录');
        info.append(node('small','',(e.important?'★ 重点 · ':'')+(e.lane==='up'?'上游':'下游')));
        if (e.readBy?.length) info.append(node('small','readBy','已读 · '+e.readBy.join('、')));
        open.append(info,node('time','',stamp(e.time*1000,true))); item.append(check,open);box.append(item);
      }
      if (result.events.length === 100) box.append(node('small','','展示最近 100 条，全部已读也包含更早的通知。'));
    } catch (e) {box.replaceChildren(node('p','',e.message),button('重新读取',()=>load()));}
    finally {box.inert = false;}
  }
  load();
};
async function showAudit() {
  const box = node('div','auditLog','正在读取访问记录…'); popup('管理员访问记录',box);
  try {
    const result = await api('audit');
    const labels = {'lead.detail.view':'查看线索详情','lead.detail.preview':'预加载下一位','lead.context.view':'查看群聊上下文',
      'notification.read':'读通知','notification.read_through':'批量读通知','notification.view':'打开通知中心',
      'notification.mode':'修改提醒方式'};
    if (!result.events.length) box.replaceChildren(node('p','muted','暂时没有记录'));
    else box.replaceChildren(...result.events.map(e => {
      const row = node('div','auditRow');
      row.append(node('b','',e.username),node('span','',labels[e.action] || e.action),
        node('code','',e.resource || '—'),node('time','',stamp(e.time*1000,true))); return row;
    }));
  } catch (e) { box.textContent = e.message; }
}

function groupRank(initial = '7') {
  const box = node('section','statistics groupRank'), periods = node('div','stat-periods');
  const list = node('div','gradeList'), note = node('small','muted'), status = node('div','rankStatus');
  status.setAttribute('role','status');
  const guide = node('details'), summary = node('summary','','分级依据与用量口径');
  guide.append(summary,node('p','','按入库消息计算，同群同账号只算一次。每千条确认目标 ≥5 为 A，≥1 为 B，其余为 C。少于 200 条或处理不足 80% 暂列观察。待判断不计产出。处理进度取有处理记录的方向中较低的一项，未入队和过期不算完成。'),
    node('p','','输入 Token 按请求时间归给实际发起群，缓存不重复计。历史未归属用量不摊派。手动等级跨周期保存，只调整排行，不会停采或跳过消息。'),note);
  box.append(periods,guide,status,list); popup('群聊价值排行 / rank.exe',box);
  let version = 0, saving = false, retryTimer = null, activeKey = initial, renderedKey = null, renderedSignature = '';
  const cacheMessage = meta => {
    if (!meta) return '';
    if (!meta.ready) return '正在后台计算，页面会自动更新…';
    if (meta.refreshFailed) return '刷新失败，暂用旧数据；稍后自动重试。';
    if (meta.stale || meta.refreshing) return '数据正在后台刷新，当前先显示最近完整快照。';
    return '';
  };
  const schedule = meta => {
    clearTimeout(retryTimer);
    if (!meta || !box.isConnected || !$('dialog').open || document.hidden || !meta.retryAfterMs) return;
    retryTimer = setTimeout(() => loadRank(activeKey), Math.max(500, meta.retryAfterMs));
  };
  const onRevision = () => { if (box.isConnected && $('dialog').open) loadRank(activeKey); };
  const onVisibility = () => { if (!document.hidden && box.isConnected && $('dialog').open) loadRank(activeKey); };
  window.addEventListener('tgdsh:revision', onRevision);
  window.addEventListener('visibilitychange', onVisibility);
  $('dialog').addEventListener('close', () => {
    clearTimeout(retryTimer);
    window.removeEventListener('tgdsh:revision', onRevision);
    window.removeEventListener('visibilitychange', onVisibility);
  }, {once:true});
  function draw(data, focusGroup) {
    note.textContent = `本期未归属输入 ${data.unassigned.toLocaleString()} Token · 本期无新消息的群 ${data.outside.toLocaleString()} Token`;
    list.replaceChildren();
    if (!data.groups.length) list.append(node('p','muted','这段时间没有入库消息'));
    for (const [index,g] of data.groups.entries()) {
      const card = node('article','gradeCard'), title = node('header'), badge = node('b','gradeBadge',g.grade);
      badge.dataset.grade = g.grade;
      title.append(node('small','',String(index+1).padStart(2,'0')),node('strong','',g.name),badge);
      const rate = (1000*g.targets/g.messages).toFixed(2), progress = Math.floor(g.completed*100/g.messages);
      const metrics = node('div','gradeMetrics');
      for (const [key,value] of [['消息',g.messages.toLocaleString()],['确认目标',g.targets],['每千条',rate],['处理进度',progress+'%']]) {
        const cell = node('span','',key); cell.append(node('b','',String(value))); metrics.append(cell);
      }
      const tokens = g.inputs == null ? '无归属记录' : g.inputs.toLocaleString();
      const percent = n => n == null ? '未记录' : Math.floor(n*100/g.messages)+'%';
      card.append(title,metrics,node('small','',`上游 ${g.up} · 下游 ${g.down} · 待判断 ${g.pending}`),
        node('small','',`处理进度　上游 ${percent(g.doneUp)} / 下游 ${percent(g.doneDown)}`),
        node('small','',`本地过滤　上游 ${g.skippedUp} / 下游 ${g.skippedDown}　·　输入 Token ${tokens}`));
      const controls = node('div','gradeControls');
      controls.append(node('small','',g.manual ? `人工评级 · 自动 ${g.auto}` : '自动评级'));
      if (role === 'admin') for (const grade of ['auto','A','B','C']) {
        const active = (g.manual || 'auto') === grade;
        const change = button(grade === 'auto' ? '自动' : grade, async () => {
          if (active || saving) return;
          saving = true; status.textContent = '正在保存…';
          for (const el of box.querySelectorAll('button')) el.disabled = true;
          try {
            await api('group-grade',JSON.stringify({group:g.group,grade}));
            g.manual = grade === 'auto' ? null : grade; g.grade = g.manual || g.auto;
            const order = ['A','B','C','观察'];
            data.groups.sort((a,b) => order.indexOf(a.grade)-order.indexOf(b.grade) || b.targets/b.messages-a.targets/a.messages || b.messages-a.messages);
            draw(data,g.group); status.textContent = `${g.name} · 已保存`;
          } catch (e) { status.textContent = e.message; }
          finally { saving = false; for (const el of box.querySelectorAll('button')) el.disabled = false; }
        },'model-pick');
        change.setAttribute('aria-label',g.name+' '+(grade === 'auto' ? '恢复自动' : grade+' 级'));
        change.setAttribute('aria-pressed',String(active)); controls.append(change);
      }
      card.append(controls); list.append(card);
      if (focusGroup && g.group === focusGroup) controls.querySelector('[aria-pressed=true]')?.focus();
    }
  }
  async function loadRank(key = activeKey) {
    activeKey = key; const current = ++version;
    const selected = [...periods.children].find(el => el.dataset.period === key);
    for (const el of periods.children) el.setAttribute('aria-pressed',String(el === selected));
    const hasCurrentView = renderedKey === key;
    status.textContent = hasCurrentView ? '正在更新排行…' : '正在读取排行…';
    if (!hasCurrentView) { list.replaceChildren(); note.textContent = ''; }
    try {
      const data = await api('group-rank/'+key);
      if (current !== version || !box.isConnected || !$('dialog').open) return;
      const meta = data._cache;
      if (!meta?.ready) { status.textContent = '正在后台计算，页面会自动更新…'; schedule(meta); return; }
      const message = cacheMessage(meta);
      status.textContent = `${message ? message+'　' : ''}共 ${data.groups.length} 个群 · 同等级按每千条产出排序`;
      const signature = JSON.stringify([key,data.groups,data.unassigned,data.outside]);
      if (signature !== renderedSignature) { renderedSignature = signature; draw(data); }
      renderedKey = key; schedule(meta);
    } catch (e) {
      if (current === version && box.isConnected) {
        status.textContent = e.message;
        if (!hasCurrentView) list.replaceChildren(button('重新读取',()=>loadRank(activeKey)));
        schedule({retryAfterMs:5000});
      }
    }
  }
  for (const [key,label] of [['7','近 7 天'],['30','近 30 天'],['all','全部']]) {
    const choice = button(label,() => loadRank(key),'period'); choice.dataset.period = key; periods.append(choice);
  }
  periods.querySelector(`[data-period="${initial}"]`).click();
}

// @ADR-0007 Keep edits keyed by the original cursor, independent of search, folder and rank.
function groupDesk() {
  const desk = node('section','groupDesk'), top = node('div','gdTop'), counters = node('div','gdCounters');
  const controls = node('div','gdControls'), periods = node('div','stat-periods'), query = node('input');
  const folders = node('div','gdFolders'), list = node('div','gdList'), foot = node('div','gdFoot');
  const status = node('span','gdState','正在读取群目录…'), note = node('div','gdNote');
  const save = button('保存设置',commit,'primary'), reset = button('撤销更改',discard,'model-pick');
  const refresh = button('刷新目录',discover,'model-pick');
  refresh.prepend(icon('refresh'));
  const rank = button('群聊价值排行',()=>groupRank(period),'link');
  const sources = button('按来源找人',sourceGroups,'link');
  let period = '7', folder = '', mode = 'all', data, serial = 0, timer, busy = false, conflict = false, filterTimer, renderedSignature = '';
  const changes = new Map();
  const open = () => desk.isConnected && $('dialog').open;
  const current = g => changes.get(g.peer) || g;
  const format = n => n == null ? '—' : n.toLocaleString();
  const time = n => stamp(n*1000,true);
  const live = () => ['queued','running'].includes(data?.inventoryRefresh?.status);
  const folderChoices = node('div','gdFolderChoices');
  const followBar=node('div','gdFollow'), followSlot=node('div','gdFollowSlot'), hint=node('small');
  followBar.append(node('strong','','自动跟随'),followSlot,hint);
  let followDraft;
  const editedFollow=()=>followDraft!==undefined && followDraft!==(data?.followFolder?.id ?? null);
  const dirty=()=>changes.size>0 || editedFollow();
  function drawFollow(){
    const selected=followDraft===undefined?(data.followFolder?.id ?? null):followDraft;
    const entries=[[null,'手动选择'],...(data.followOptions||[]).map(f=>[f.id,f.title+' · '+f.count+' 群'])];
    if(data.followFolder && !entries.some(([id])=>id===data.followFolder.id))
      entries.push([data.followFolder.id,data.followFolder.title+' · 待核实']);
    const picker=choicePicker('自动跟随文件夹',entries,selected,id=>{
      followDraft=id; drawFollow(); summary();
      followSlot.querySelector('button').focus({preventScroll:true});
    });
    picker.querySelector('button').disabled=busy;
    followSlot.replaceChildren(picker);
    const last=data.inventoryRefresh;
    hint.textContent=!selected?(entries.length===1?'刷新目录获取可跟随的文件夹':'只监听手动勾选的群'):
      editedFollow()?'保存后跟随新群，保留手动停用':
      last.status==='failed'?'同步失败 · 保留原监听范围':
      live()?'正在核对群成员…':
      (data.running?'运行中每 15 分钟同步':'下次启动同步')+
      (last.folderId===selected?' · 上次新增 '+last.added+'，移出 '+last.removed:'');
  }
  const filters = choicePicker('显示范围',[['all','全部群聊'],['on','已勾选'],['off','未勾选'],['low','低产出 · C 级']],
    mode,key=>{mode=key; filterRows();});
  query.type='search'; query.placeholder='搜索群名或 @账号'; query.setAttribute('aria-label',query.placeholder);
  query.oninput=()=>{clearTimeout(filterTimer);filterTimer=setTimeout(filterRows,60);};
  for (const [key,label] of [['7','7 天'],['30','30 天'],['all','全部']]) {
    const item = button(label,()=>{if (key!==period) load(key);},'period');
    item.dataset.period=key; periods.append(item);
  }
  status.setAttribute('role','status'); save.prepend(sprite('disk'));
  top.append(counters,refresh);
  controls.append(query,filters,periods);
  folders.append(sprite('folder'),folderChoices);
  foot.append(status,reset,save);
  const links=node('div','gdLinks');
  links.append(rank,sources);
  const help=node('details','gdHelp');
  help.append(node('summary','','筛选说明'),node('div','','文件夹标签只切换视图。开启跟随后，新增群自动监听，移出的群自动停用，手动停用优先。切回手动保留当前勾选。仅可跟随成员明确且完整可读的文件夹。少于 200 条或完成不足 80% 时先观察。C 级可勾选严格，优先在本地过滤无关闲聊。评级本身不会停采。'));
  links.append(help);
  desk.append(top,controls,folders,followBar,links,note,list,foot);
  popup('群聊工作台 / groups.exe',desk);
  $('dialog').addEventListener('close',()=>{clearTimeout(timer); serial++;},{once:true});
  function summary(message='') {
    const edited = dirty();
    reset.hidden=!edited; reset.disabled=busy;
    save.disabled=!edited || busy || conflict; sources.disabled=rank.disabled=busy || edited;
    refresh.disabled=busy || edited || (!!data && live() && Date.now()/1000-data.inventoryRefresh.updated_at<120);
    if (!data) {status.textContent=message || '正在读取群目录…';return;}
    const changed = data.groups.filter(g=>current(g).enabled);
    const observed = data.groups.filter(g=>g.listening==='监听中').length;
    const stats=[['可读群',data.inventoryAt?data.inventoryCount:'—'],['已勾选',changed.length],['已收信',observed],['严格',changed.filter(g=>current(g).strict_prefilter).length]];
    counters.replaceChildren(...stats.map(([label,n])=>{
      const cell=node('span','',label);cell.append(node('b','',String(n)));return cell;
    }));
    const reload=data.configReload?.status;
    status.textContent=message || (conflict?'配置已变化，请撤销后重新读取':editedFollow()?'跟随设置待保存':edited?'有 '+changes.size+' 个群待保存':
      live()?'正在同步 Telegram…':!data.running?'已停机 · 下次启动生效':reload==='failed'?'应用失败 · 保留原监听，稍后重试':
      reload==='applied'?'已应用 · '+(data.inventoryAt?time(data.inventoryAt):'未同步目录'):'等待机器人应用');
  }
  function filterRows() {
    const term=query.value.trim().toLowerCase().replace(/^@/,'');
    let count=0;
    for (const el of list.querySelectorAll('.gdRow')) {
      const g=el.groupData, on=current(g).enabled;
      el.hidden=!!((folder && !g.folders.includes(folder)) || (term && !el.search.includes(term)) ||
        (mode==='on'&&!on) || (mode==='off'&&on) || (mode==='low'&&g.grade!=='C'));
      if (!el.hidden) count++;
    }
    const empty=list.querySelector('.gdEmpty');
    if (empty) empty.hidden=count>0;
  }
  function draw() {
    drawFollow();
    const old=list.scrollTop, fragment=document.createDocumentFragment();
    if (!data.folders.includes(folder)) folder='';
    const choices=[['','全部文件夹'],...data.folders.map(title=>{
      const count=data.groups.filter(g=>g.folders.includes(title)).length;
      return [title,title+' · '+(count || (data.membershipKnown?'0':'归属未知'))];
    })];
    folderChoices.replaceChildren(...choices.map(([key,label])=>{
      const option=button(label,()=>{
        folder=key;
        for(const b of folderChoices.children)b.setAttribute('aria-pressed',String(b===option));
        filterRows();
      },'gdTab');
      option.setAttribute('aria-pressed',String(key===folder));
      if (key && !data.membershipKnown && !data.groups.some(g=>g.folders.includes(key))) option.disabled=true;
      return option;
    }));
    const notes=[];
    if(data.inventoryRefresh.status==='failed') notes.push('目录刷新失败，保留上次结果。请检查 Telegram 登录和代理。');
    if(!data.inventoryAt) notes.push('仅显示原配置，请刷新目录。');
    else if(!data.membershipKnown) notes.push('文件夹成员未实时同步。带日期的是历史记录，可打开本机 Telegram Web 后刷新。');
    if(data._cache?.refreshFailed) notes.push('排行更新失败，稍后重试。');
    else if(!data._cache?.ready || data._cache.stale) notes.push('正在更新排行…');
    note.textContent=notes.join(' '); note.hidden=!notes.length;
    const ready=data._cache?.ready;
    for (const [index,g] of data.groups.entries()) {
      const row=node('article','gdRow'), header=node('div','gdName'), info=node('div','gdInfo'), switches=node('div','gdSwitches');
      row.groupData=g;row.search=(g.name+' '+(g.username||'')).toLowerCase();
      const grade=node('span','gradeBadge',ready?g.grade:'…');grade.dataset.grade=g.grade;
      const name=node('strong','',g.name); name.title=g.name;
      header.append(node('small','',ready?String(index+1).padStart(2,'0'):'–'),name,grade);
      const scan=g.lastScan?(g.lastScan.ok?'补读成功 ':'补读失败 ')+time(g.lastScan.at):'';
      const liveState=node('small','gdWatch',[g.listening,g.scans.join(' / '),scan,!g.readable?'目录未核实':''].filter(Boolean).join(' · '));
      info.append(header,liveState);
      const metrics=node('div','gdMetrics');
      for (const [label,val] of [['消息',format(g.messages)],['目标',format(g.targets)],['每千条',g.messages?(1000*g.targets/g.messages).toFixed(2):'—'],['完成',g.messages?Math.floor(100*g.completed/g.messages)+'%':'—']]) {
        const item=node('span','',label); item.append(node('b','',ready?val:'—'));metrics.append(item);
      }
      const why=node('small','gdMeta',ready?'上游 '+g.up+' · 下游 '+g.down+' · 待判断 '+g.pending+'　/　输入 '+format(g.inputs)+' Token　/　本地过滤 ↑'+g.skippedUp+' ↓'+g.skippedDown:'等待统计');
      const edit={peer:g.peer,enabled:current(g).enabled,strict_prefilter:current(g).strict_prefilter};
      function check(label,key) {
        const el=node('label'), input=node('input');input.type='checkbox';input.checked=edit[key];
        input.setAttribute('aria-label',g.name+' '+label); el.append(input,label); switches.append(el);
        input.onchange=()=>{
          edit[key]=input.checked;
          if(edit.enabled===g.enabled && edit.strict_prefilter===g.strict_prefilter) changes.delete(g.peer);
          else changes.set(g.peer,edit);
          sync();summary();filterRows();
        };
        return input;
      }
      const on=check('监听','enabled'), strict=check('严格','strict_prefilter');
      function sync(){
        on.disabled=busy || (!g.readable && !g.enabled);
        strict.disabled=busy || !edit.enabled;
        row.classList.toggle('gdEdited',changes.has(g.peer)); row.classList.toggle('gdOff',!edit.enabled);
      }
      sync();row.append(info,metrics,switches,why);fragment.append(row);
    }
    fragment.append(node('div','gdEmpty',data.groups.length?'没有匹配的群聊':'暂无目录，请点击刷新目录'));
    list.replaceChildren(fragment);filterRows();list.scrollTop=old;summary();
  }
  function renderSignature(next,key) {
    return JSON.stringify([key,next.revision,next.folders,next.followFolder,next.followOptions,next._cache?.ready,
      next.groups.map(g=>[g.peer,g.enabled,g.strict_prefilter,g.listening,g.scans,g.messages,g.targets,g.completed,
        g.grade,g.lastScan,g.folders])]);
  }
  async function load(key=period) {
    clearTimeout(timer);
    const ticket=++serial;
    if (!data || key!==period) summary('正在更新…');
    try {
      const next=await api('groups?period='+key);
      if (!open() || ticket!==serial) return;
      if (dirty() && next.revision!==data.revision) {conflict=true; summary(); return;}
      data=next;period=key;
      for (const b of periods.children)b.setAttribute('aria-pressed',String(b.dataset.period===key));
      const signature=renderSignature(next,key);
      if (signature!==renderedSignature) { renderedSignature=signature; draw(); }
      if (live() || data._cache?.retryAfterMs || !dirty()) {
        timer=setTimeout(()=>{if(open() && !busy) load();},data._cache?.retryAfterMs || (live() || (data.running && !data.configReload?.status)?5000:15000));
      }
    } catch (e) {
      if (open() && ticket===serial) {
        summary(e.message);
        if(!data) list.replaceChildren(button('重新读取',()=>load(),'model-pick'));
        return e.message;
      }
    }
  }
  function discard(){ changes.clear();followDraft=undefined;conflict=false;draw();load(); }
  async function discover(){
    busy=true;serial++;clearTimeout(timer);if(data)draw();summary('正在请求刷新…');
    let message;
    try {await api('groups/refresh','{}');if(open()) message=await load();}
    catch(e) {message=e.message;}
    finally {busy=false;if(open()){if(data)draw();summary(message);}}
  }
  async function commit(){
    busy=true;serial++;clearTimeout(timer);draw(); summary('正在保存…');
    let message;
    try {
      const groups=data.groups.map(g=>{
        const {peer,enabled,strict_prefilter}=current(g);
        return {peer,enabled,strict_prefilter};
      });
      await api('groups/config',JSON.stringify({revision:data.revision,groups,followFolder:followDraft}));
      for(const [index,row] of data.groups.entries())Object.assign(row,groups[index]);
      changes.clear();followDraft=undefined;
      if(open() && await load()) message='已保存，状态刷新失败，请重新打开群聊核实';
    } catch(e) {message=e.message;}
    finally {busy=false;if(open()){draw();if(message)summary(message);}}
  }
  summary();load();
}

'use strict';

function openPerson(number) {
  const p = people.find(person => person.number === number);
  if (!p) return;
  $('dialog').close(); view(false); state = p.contacted ? 'done' : 'todo';
  lane = 'all'; $('query').value = ''; render(number); choose(number, true);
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
            node('p','',src.quote || '该记录未保留原话'),node('small','',[origin,src.group,time].filter(Boolean).join(' · ')));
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
  const tests = [], original = query;
  const direct = p => [p.name,p.username,...p.groups].some(x => x?.toLowerCase().includes(original));
  query = query.normalize('NFKC').replace(/\s+/g,' ');
  query = query.replace(/(?:最近|近|过去)\s*([一二两三四五六七八九十]|\d+)\s*天|今天/g, (s,d) => {
    const days = s === '今天' ? 1 : Number(d) || ' 一二三四五六七八九十'.indexOf(d.replace('两','二'));
    const start = new Date(); start.setHours(0,0,0,0); start.setDate(start.getDate()-days+1);
    tests.push(p => Date.parse(p.time) >= +start); return ' ';
  });
  const comparisons = {'低于':'<','小于':'<','高于':'>','超过':'>','至少':'>=','不低于':'>=','不超过':'<=','至多':'<=','≥':'>=','≤':'<='};
  query = query.replace(/(价格|报价|单价|并发|rpm)\s*(不低于|不超过|低于|小于|高于|超过|至少|至多|[<>]=?|[≥≤=])\s*(\d+(?:\.\d+)?)/g,(_,label,op,n) => {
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
  for (const [re,test] of rules) query = query.replace(re,()=>{tests.push(test);return ' ';});
  if (tests.length) query = query.replace(/帮我|找一下|找出|找|支持|且|并且|同时|的|有|和|[、,]/g,' ');
  const terms = query.trim().split(/\s+/).filter(Boolean);
  return p => {
    if (!original || direct(p)) return true;
    if (!tests.every(test => test(p))) return false;
    const haystack = [p.name,p.username,...p.groups,p.upSummary,p.downSummary,...Object.values(p.facts)].join(' ').toLowerCase();
    return terms.every(term => haystack.includes(term));
  };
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

$('statsTab').onclick = async () => {
  const box = node('section','statistics','正在汇总最近七天…'); popup('数据统计 / stats.exe',box);
  try {
    const result = await api('statistics');
    if (!box.isConnected) return;
    const {days,groups,jev,reviews,total,contacted} = result;
    const cards = node('div','totals'), chart = node('div','trend'), legend = node('p','legend');
    const sum = key => days.reduce((n,d) => n+d[key],0);
    for (const [label,value] of [['今日入库',days.at(-1).messages],['新增上游',sum('up')],['新增下游',sum('down')],['累计已联系',contacted+' / '+total]]) {
      const card = node('div','',label); card.append(node('strong','',value)); cards.append(card);
    }
    const peak = Math.max(1,...days.flatMap(d => [d.up,d.down]));
    function inspect(d) {legend.textContent = d.day.slice(5)+'　入库 '+d.messages+' 条　上游 +'+d.up+'　下游 +'+d.down;}
    for (const d of days) {
      const cell = button('',() => inspect(d),'trendDay'); cell.onfocus = cell.onmouseenter = () => inspect(d);
      cell.setAttribute('aria-label',d.day+' 上游新增 '+d.up+' 下游新增 '+d.down);
      const svg = document.createElementNS('http://www.w3.org/2000/svg','svg');
      svg.setAttribute('viewBox','0 0 48 78');
      for (const [key,x] of [['up',6],['down',26]]) {
        const rect = document.createElementNS(svg.namespaceURI,'rect'), h = 75*d[key]/peak;
        for (const [k,v] of Object.entries({x,y:76-h,width:16,height:h,rx:2,class:key})) rect.setAttribute(k,v);
        svg.append(rect);
      }
      cell.append(svg,node('small','',d.day.slice(5).replace('-','/'))); chart.append(cell);
    }
    inspect(days.at(-1));
    const ranking = node('div','ranking');
    for (const [i,g] of groups.entries()) {
      const line = node('p',''); line.append(node('b','',String(i+1).padStart(2,'0')),node('span','',g.name),node('strong','',g.count+' 人')); ranking.append(line);
    }
    if (!groups.length) ranking.textContent = '这七天还没有群线索';
    const usage = jev ? 'JEV 已记录 '+jev.requests+' 次 · 输入 '+jev.inputs+' / 输出 '+jev.outputs+' tokens · 估算 $'+jev.usd.toFixed(5) : 'JEV 暂无用量记录';
    box.replaceChildren(node('h2','','近七天 · 含今天'),cards,node('b','chartKey','■ 上游（含待判断）'),node('b','chartKey buyer','■ 下游'),chart,legend,
      node('small','','按保留记录首次命中的日期计数，同一人可分别计入上下游。'),node('h2','','来源群 · 按命中人数排名'),ranking,
      node('small','','每个群内同一人只计一次，含老线索的新命中。'),node('h2','','模型用量'),node('p','',usage),node('p','','复核结果 '+reviews+' 条 · 复核费用未记录'));
  } catch (e) {box.textContent=e.message;}
};
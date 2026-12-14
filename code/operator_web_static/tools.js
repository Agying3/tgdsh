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
  const box = node('div','picker'), list = node('div','pickList'), search = node('input');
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

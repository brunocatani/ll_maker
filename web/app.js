'use strict';
const $ = id => document.getElementById(id);
const token = location.hash.slice(1);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let state = {}, page = 'source', kind = 'WEAP', offset = 0, selected = '', detail = null, edit = null, editRevision = 0, dirty = false, previewRevision = null;
let toastTimer, catalogRequest = 0, detailRequest = 0;

async function api(path, body) {
  const response = await fetch('/api/' + path, {headers: {'Authorization':'Bearer ' + token, 'Content-Type':'application/json'}, ...(body === undefined ? {} : {method:'POST',body:JSON.stringify(body)})});
  const value = await response.json();
  if (!response.ok) throw new Error(value.error || response.statusText);
  return value;
}
function error(err) { $('notice').textContent = err.message || String(err); $('notice').hidden = false; }
function toast(message) { $('toast').textContent = message; $('toast').hidden = false; clearTimeout(toastTimer); toastTimer = setTimeout(() => $('toast').hidden = true, 6500); }
async function action(fn) { $('notice').hidden = true; try { await fn(); } catch (err) { error(err); } }
function mayLeave() { return !dirty || window.confirm('Discard unapplied edits in this list editor? Applied draft rules remain saved in the session.'); }

function renderState(next) {
  const wasReady = state.status?.phase === 'ready';
  state = {...state, ...next};
  const ready = state.status?.phase === 'ready';
  $('phase').textContent = (state.status?.phase || 'idle').toUpperCase();
  $('draft-count').textContent = state.changed || 0;
  $('profile-label').textContent = state.context?.profile ? `${state.context.profile} · ${state.context.mode === 'virtual' ? 'MO2 virtual Data' : 'offline inspection'}` : 'No profile loaded';
  $('progress').max = state.status?.total || 1;
  $('progress').value = state.status?.done || 0;
  $('progress-label').textContent = state.status?.message || '';
  $('scan').disabled = state.status?.phase === 'scanning';
  $('cancel').disabled = state.status?.phase !== 'scanning';
  for (const id of ['save','load','undo','discard']) $(id).disabled = !ready;
  const counts = state.counts || {};
  $('stats').innerHTML = [[counts.WEAP || 0,'Weapons'],[counts.LVLI || 0,'Leveled item lists'],[state.plugins?.length || 0,'Source plugins'],[state.changed || 0,'Draft list changes']].map(([n,label]) => `<div class="stat"><b>${n.toLocaleString()}</b><span>${label}</span></div>`).join('');
  $('coverage').textContent = state.coverage || '';
  $('source-issues').innerHTML = (state.context?.excluded?.length ? `<p class="explain">Excluded prior LL Maker output: ${esc(state.context.excluded.join(', '))}</p>` : '') + (state.issues?.length ? `<div class="callout">${state.issues.length} script records could not be fully read. Their distribution effects remain unresolved.</div><details><summary>Inspect script parsing limitations</summary>${state.issues.map(i=>`<p class="mono">${esc(i.record)} — ${esc(i.message)}</p>`).join('')}</details>` : '');
  $('plugins').innerHTML = (state.plugins || []).map(p => `<div class="plugin-row"><span>${esc(p.name)} ${p.light ? '<span class="tag">LIGHT</span>' : ''}</span><code>${esc(p.path)}</code></div>`).join('');
  $('activity').innerHTML = (state.events || []).slice().reverse().map(e => `<p class="mono">${e.revision} · ${esc(e.message)}</p>`).join('');
  if (state.status?.phase === 'error') error(state.status.message);
  if (ready && !wasReady && (page === 'weapons' || page === 'lists')) action(loadCatalog);
  if (detail && editRevision !== state.revision && dirty) {
    const note = $('editor-state');
    if (note) note.textContent = 'The shared session changed. Reload this record before applying your edits.';
  }
}

async function navigate(target) {
  if (!mayLeave()) return;
  dirty = false;
  page = target;
  document.querySelectorAll('nav button').forEach(b => b.classList.toggle('active', b.dataset.page === page));
  $('source-page').hidden = page !== 'source';
  $('browser-page').hidden = !['weapons','lists'].includes(page);
  $('preview-page').hidden = page !== 'preview';
  $('page-title').textContent = {source:'Know what reaches your game.',weapons:'Follow the weapon.',lists:'Give every pool a purpose.',preview:'See exactly what will change.'}[page];
  if (page === 'weapons' || page === 'lists') { kind = page === 'weapons' ? 'WEAP' : 'LVLI'; offset = 0; selected = ''; detail = null; $('search').value = ''; $('detail').innerHTML = '<div class="empty"><span class="large-arrow">↖</span><h2>Select a record to inspect its source.</h2></div>'; if (state.status?.phase === 'ready') await loadCatalog(); }
  if (page === 'preview') await loadPreview();
}

async function loadCatalog() {
  const request = ++catalogRequest;
  const result = await api('catalog?' + new URLSearchParams({kind,query:$('search').value,offset}));
  if (request !== catalogRequest) return;
  $('catalog-count').textContent = `${result.total.toLocaleString()} records · ${result.total ? offset + 1 : 0}–${Math.min(offset+150,result.total)}`;
  $('previous').disabled = offset === 0; $('next').disabled = offset+150 >= result.total;
  $('catalog').innerHTML = result.items.map(r=>`<button class="record ${r.key===selected?'selected':''}" data-key="${esc(r.key)}"><strong>${esc(r.name)}</strong><small>${esc(r.winner)}</small><small>${r.parents} direct consumers · ${r.overrides} record versions</small>${r.removed?`<span class="tag warn">${r.removed} removed by last override</span>`:''}${r.changed?'<span class="tag">DRAFT</span>':''}${r.scripts?`<span class="tag warn">${r.scripts} script references</span>`:''}</button>`).join('') || '<p class="muted">No matching records.</p>';
  $('catalog').querySelectorAll('[data-key]').forEach(b=>b.onclick=()=>action(()=>selectRecord(b.dataset.key)));
}

async function selectRecord(key, automatic = false) {
  if (automatic ? dirty : !mayLeave()) return;
  const request = ++detailRequest;
  const [record, latest] = await Promise.all([api('detail?'+new URLSearchParams({key})), api('state')]);
  if (request !== detailRequest || (automatic && dirty)) return;
  renderState(latest);
  selected = key; detail = record; edit = record.draft ? structuredClone(record.draft) : null; editRevision = record.revision; dirty = false;
  renderDetail();
  document.querySelectorAll('.record').forEach(b=>b.classList.toggle('selected',b.dataset.key===key));
}

function pathsHTML(record) {
  return `<div class="detail-section"><h3>Distribution paths <span class="tag">STATIC REFERENCES</span></h3><p class="explain">Read from left to right: this record is used by the next record. Template links are conditional. A terminal record is the end of this index, not proof of a world spawn.</p>${record.paths.slice(0,20).map(path=>`<div class="path">${path.map((r,i)=>`${i?'<span class="arrow">←</span>':''}<button data-open="${esc(r.key)}"><small>${esc(r.kind)} ${esc(r.via||'')}</small>${esc(r.name)}</button>`).join('')}</div>`).join('')}${record.truncated || record.paths.length>20?'<p class="explain">Path display is bounded. Inspect an intermediate list to continue tracing.</p>':''}${record.parents.length===0?'<p class="callout">No indexed static consumer. This weapon may use scripts, quest aliases, placed references, or distribution not covered by this index.</p>':''}</div>`;
}
function scriptsHTML(record) {
  return `<div class="detail-section"><h3>Script property references <span class="tag warn">NEEDS INTERPRETATION</span></h3><p class="explain">Properties may be used for injection, conditions, rewards or other logic. Related weapons/lists below are properties of the same script instance, not a proven distribution connection. This view does not execute scripts or inspect their bytecode.</p>${record.scripts.length?(record.script_contexts||[]).map(s=>`<details><summary>${esc(s.script)} · ${esc(s.record)}</summary>${s.related.map(r=>`<button class="record" data-open="${esc(r.key)}"><strong>${esc(r.name)}</strong><small>${esc(r.kind)} · property ${esc(r.property)}</small></button>`).join('')||'<p class="explain">No other weapon/list properties in this script instance.</p>'}</details>`).join(''):'<p class="muted">No main-script property references found. This does not rule out runtime injection.</p>'}</div>`;
}
function renderDetail() {
  const r = detail;
  $('detail').innerHTML = `<div class="section-heading"><span class="eyebrow">${esc(r.kind)} / RECORD INSPECTOR</span><button id="reload-record" class="subtle">Reload record</button></div><h2>${esc(r.name)}</h2><div class="detail-meta"><code>${esc(r.key)}</code><p class="explain">Winning record: <strong>${esc(r.winner)}</strong></p></div>${r.kind==='LVLI'?editorHTML():''}${pathsHTML(r)}${scriptsHTML(r)}`;
  $('reload-record').onclick=()=>action(()=>selectRecord(selected));
  $('detail').querySelectorAll('[data-open]').forEach(b=>b.onclick=()=>action(()=>selectRecord(b.dataset.open)));
  if (edit) wireEditor();
}
function editorHTML() {
  return `<div class="callout">A shared list affects every consumer above it. Changing this pool is not limited to the enemy or vendor you searched for.</div><div class="detail-section"><h3>Override history</h3><p class="explain">Compare removals before restoring anything. Replacers may deliberately remove vanilla weapons.</p>${detail.history.map((h,i)=>`<div class="history-row"><div><strong>${esc(h.plugin)} ${i===detail.history.length-1?'<span class="tag">WINNER</span>':''}</strong><small>${h.entries.length} entries · ${h.added} added · ${h.removed} removed versus previous version</small></div><button data-restore="${i}">Use these entries</button></div>`).join('')}</div>
  <div class="detail-section"><div class="section-heading"><h3>Draft list</h3><span id="editor-state" class="explain">${state.changed?'Shared draft session':'No unapplied edits'}</span></div>${detail.advanced.length?`<div class="callout">Advanced source fields: ${esc(detail.advanced.join(', '))}. They are preserved. Globals and keyword filters may change the result beyond this preview.</div>`:''}
  <div class="list-options"><label>List chance of nothing (%)<input id="list-chance" type="number" min="0" max="100" value="${edit.chance}"></label><label class="check"><input type="checkbox" id="all-levels" ${edit.flags&1?'checked':''}> All eligible levels</label><label class="check"><input type="checkbox" id="each-item" ${edit.flags&2?'checked':''}> Recalculate each item</label><label class="check"><input type="checkbox" id="use-all" ${edit.flags&4?'checked':''}> Use all entries</label></div>
  <div class="table-wrap"><table><thead><tr><th>Weapon / nested list</th><th>Min. level</th><th>Quantity</th><th>None %</th><th></th></tr></thead><tbody id="entries"></tbody></table></div>
  <p class="explain">Quantity changes the amount awarded. Duplicating an entry adds a selection ticket in a single-choice list; it is not a guaranteed world percentage. “Use all” has different semantics.</p>
  <div class="entry-tools"><input id="add-query" placeholder="Find a weapon or LVLI by name / plugin"><button id="find-entry">Find entries</button></div><div id="entry-results"></div>
  <div class="actions"><button id="apply-rule" class="primary">Apply to draft</button><button id="reset-rule">Use winning source</button></div>
  <div class="detail-section"><h3>Explore a level</h3><div class="eligible"><label>Evaluation level<input id="level" type="number" min="0" max="65535" value="25"></label><button id="eligibility">Show eligible entries</button></div><div id="eligibility-result"></div></div></div>`;
}
function markDirty() { dirty = true; $('editor-state').textContent='Unapplied edits — apply to share with the app and MCP'; }
function renderEntries() {
  $('entries').innerHTML=edit.entries.map((e,i)=>`<tr><td><span class="target-name">${esc(detail.references[e.target]?.name || e.target)}</span><small class="mono">${esc(e.target)}</small>${e.extra?'<span class="tag">OWNERSHIP PRESERVED</span>':''}</td><td><input aria-label="Minimum level row ${i+1}" data-field="level" data-index="${i}" type="number" min="0" max="65535" value="${e.level}"></td><td><input aria-label="Quantity row ${i+1}" data-field="count" data-index="${i}" type="number" min="1" max="65535" value="${e.count}"></td><td><input aria-label="Chance none row ${i+1}" data-field="chance" data-index="${i}" type="number" min="0" max="100" value="${e.chance}"></td><td><button data-duplicate="${i}" title="Duplicate entry">+1 ticket</button><button data-remove="${i}" class="danger" aria-label="Remove row ${i+1}">×</button></td></tr>`).join('');
  $('entries').querySelectorAll('[data-field]').forEach(input=>input.oninput=()=>{edit.entries[Number(input.dataset.index)][input.dataset.field]=Number(input.value);markDirty();});
  $('entries').querySelectorAll('[data-remove]').forEach(b=>b.onclick=()=>{edit.entries.splice(Number(b.dataset.remove),1);markDirty();renderEntries();});
  $('entries').querySelectorAll('[data-duplicate]').forEach(b=>b.onclick=()=>{edit.entries.splice(Number(b.dataset.duplicate)+1,0,structuredClone(edit.entries[Number(b.dataset.duplicate)]));markDirty();renderEntries();});
}
function wireEditor() {
  renderEntries();
  $('list-chance').oninput=()=>{edit.chance=Number($('list-chance').value);markDirty();};
  for (const [id,bit] of [['all-levels',1],['each-item',2],['use-all',4]]) $(id).onchange=()=>{edit.flags=$(id).checked?edit.flags|bit:edit.flags&~bit;markDirty();};
  document.querySelectorAll('[data-restore]').forEach(b=>b.onclick=()=>{edit.entries=structuredClone(detail.history[Number(b.dataset.restore)].entries);markDirty();renderEntries();});
  $('reset-rule').onclick=()=>{edit=structuredClone(detail.base);renderDetail();markDirty();};
  $('apply-rule').onclick=()=>action(async()=>{await api('rule',{key:selected,rule:edit,revision:editRevision});dirty=false;await selectRecord(selected);await loadCatalog();toast('Rule applied to the shared draft. No plugin written.');});
  $('find-entry').onclick=()=>action(async()=>{
    const query=$('add-query').value;
    const results=await Promise.all(['WEAP','LVLI'].map(kind=>api('catalog?'+new URLSearchParams({kind,query}))));
    const rows=results.flatMap(r=>r.items).slice(0,25);
    $('entry-results').innerHTML=rows.map((r,i)=>`<button class="record" data-add="${i}"><strong>${esc(r.name)}</strong><small>${esc(r.key)} · ${esc(r.kind)}</small></button>`).join('') || '<p>No matching records.</p>';
    $('entry-results').querySelectorAll('[data-add]').forEach(b=>b.onclick=()=>{const r=rows[Number(b.dataset.add)];detail.references[r.key]=r;edit.entries.push({target:r.key,level:1,count:1,chance:0,extra:'',source:''});markDirty();renderEntries();$('entry-results').innerHTML='';});
  });
  $('eligibility').onclick=()=>action(async()=>{
    if(dirty) throw new Error('Apply your list edits to the draft before previewing eligibility.');
    const result=await api('eligibility?'+new URLSearchParams({key:selected,level:$('level').value}));
    $('eligibility-result').innerHTML=`<p class="explain">${esc(result.explanation)}</p>`+result.entries.map(e=>`<p class="mono">${esc(e.name)} · level ${e.level} · quantity ${e.count} · none ${e.chance}%</p>`).join('')+(result.entries.length?'':'<p>No eligible entries at this evaluation level.</p>');
  });
}

async function loadPreview() {
  if(state.status?.phase!=='ready') { $('preview-content').innerHTML='<div class="empty"><h2>Scan a source profile first.</h2></div>';return; }
  const preview=await api('preview');previewRevision=preview.revision;
  const describe=rule=>`${rule.flags&1?'All eligible levels':'Highest eligible level'} · ${rule.flags&4?'Use all entries':'Single selection'}${rule.flags&2?' · Recalculate each item':''}\nList chance of nothing: ${rule.chance}%\n\n`+rule.entries.map(e=>`${preview.references?.[e.target]?.name || e.target}\n  ${e.target}\n  Level ${e.level} · Quantity ${e.count} · None ${e.chance}%${e.extra?' · Ownership retained':''}`).join('\n');
  $('preview-content').innerHTML=`<div class="callout">${esc(preview.warning)}</div><p class="explain">Required masters: ${esc(preview.masters.join(', ')||'None — no changes')}</p>`+preview.changes.map(c=>`<article class="panel preview-card"><span class="eyebrow">${esc(c.key)}</span><h2>${esc(c.name)}</h2><div class="diff-count"><span>+ ${c.added} entries</span><span class="danger">− ${c.removed} entries</span><span>${c.consumers} direct consumers</span></div><div class="preview-columns"><div><h3>Winning source · ${esc(c.winner)}</h3><pre>${esc(describe(c.before))}</pre></div><div><h3>Your draft</h3><pre>${esc(describe(c.after))}</pre></div></div><button data-review="${esc(c.key)}">Inspect this list</button></article>`).join('')+(preview.changes.length?`<div class="export-bar"><div><strong>${preview.changes.length} list overrides ready for review</strong><p>Full ESP · workspace output · install and activate through MO2 yourself</p></div><button id="export" class="primary">Export reviewed patch →</button></div>`:'<div class="empty"><h2>Your source is unchanged.</h2><p>Apply a list rule to see its before/after comparison here.</p></div>');
  document.querySelectorAll('[data-review]').forEach(b=>b.onclick=()=>action(async()=>{await navigate('lists');await selectRecord(b.dataset.review);}));
  if($('export')) $('export').onclick=()=>action(async()=>{const result=await api('export',{revision:previewRevision});toast('Exported: '+result.path);await loadPreview();});
}

document.querySelectorAll('nav button').forEach(b=>b.onclick=()=>action(()=>navigate(b.dataset.page)));
$('source-form').onsubmit=event=>{event.preventDefault();action(async()=>{if(!mayLeave())return;dirty=false;await api('scan',{instance:$('instance').value,profile:$('profile').value,mode:$('mode').value});});};
$('cancel').onclick=()=>action(()=>api('cancel',{}));
$('search-button').onclick=()=>action(async()=>{offset=0;await loadCatalog();});
$('search').onkeydown=e=>{if(e.key==='Enter')$('search-button').click();};
$('previous').onclick=()=>action(async()=>{offset=Math.max(0,offset-150);await loadCatalog();});
$('next').onclick=()=>action(async()=>{offset+=150;await loadCatalog();});
$('save').onclick=()=>action(async()=>{if(dirty)throw new Error('Apply your list edits before saving the draft.');const result=await api('save',{revision:state.revision});toast('Saved: '+result.path);});
for(const name of ['load','undo','discard']) $(name).onclick=()=>action(async()=>{if(!mayLeave())return;if(name==='discard'&&!window.confirm('Discard all applied draft changes? Original plugins remain unchanged.'))return;const result=await api(name,{revision:state.revision});dirty=false;renderState(result);if(selected)await selectRecord(selected);if(page==='preview')await loadPreview();toast(name==='load'?'Saved draft loaded. Review it against the current source.':name==='undo'?'Last draft change undone.':'Draft changes discarded.');});
$('stop').onclick=()=>action(async()=>{if((dirty||state.changed)&&!window.confirm('Stop LL Maker? Save any draft changes you want to keep first.'))return;await api('stop',{});events.close();$('phase').textContent='STOPPED';toast('LL Maker stopped. You can close this tab.');});
window.addEventListener('beforeunload',e=>{if(dirty){e.preventDefault();e.returnValue='';}});
let events;
action(async()=>{
  if(!token)throw new Error('Open the session URL launched by LL Maker. This tab has no session token.');
  const initial=await api('state');renderState(initial);$('instance').value=initial.defaults.instance;$('profile').value=initial.defaults.profile;
  events=new EventSource('/api/events?'+new URLSearchParams({token}));
  events.onmessage=e=>{const next=JSON.parse(e.data);const changed=next.revision!==state.revision;renderState(next);if(changed&&!dirty&&selected&&['weapons','lists'].includes(page))action(()=>selectRecord(selected,true));if(changed&&page==='preview')action(loadPreview);};
  events.onerror=()=>{$('phase').textContent='CONNECTION LOST';};
});

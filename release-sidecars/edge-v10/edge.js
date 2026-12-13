'use strict';

const $ = id => document.getElementById(id);
const sections = new Set(['overview','theater','desktop','workers','campaigns','telemetry','models','shadow','health']);
const ranges = {'1h':'1 hour','6h':'6 hours','24h':'24 hours','7d':'7 days','30d':'30 days',all:'All available'};
const colors = ['#69e4ff','#68edd3','#bbadfa','#f2c27d','#ff9c9c'];
const state = {view:'overview', range:'24h', node:'pi', worker:'', live:null, science:null, telemetry:null, desktop:null,
  histories:{}, pending:new Map(), open:new Set(), filters:{}, last:0};
const missing = '—';
const count = v => Number.isFinite(v) ? new Intl.NumberFormat().format(v) : missing;
const num = (v,places=2) => Number.isFinite(v) ? v.toFixed(places) : missing;
const title = value => String(value || '').replace(/[-_]/g,' ').replace(/^./, x => x.toUpperCase());
const esc = input => String(input ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const when = (t,short=false) => Number.isFinite(t) && t>0 ? new Intl.DateTimeFormat(undefined,short ?
  {hour:'2-digit',minute:'2-digit',hour12:false} :
  {month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'}).format(new Date(t*1000)) : missing;
const ago = t => {
  if (!Number.isFinite(t) || t<=0) return 'No timestamp';
  const d=Math.max(0,Math.round(Date.now()/1000-t));
  return d<60 ? d+' s ago' : d<3600 ? Math.floor(d/60)+' min ago' : d<86400 ? Math.floor(d/3600)+' h ago' : Math.floor(d/86400)+' d ago';
};
const compactAge = t => {
  const seconds=Math.max(0,Math.round(Date.now()/1000-t));
  return seconds<60?seconds+'s':seconds<3600?Math.floor(seconds/60)+'m':
    seconds<86400?Math.floor(seconds/3600)+'h':Math.floor(seconds/86400)+'d';
};
const sourceName = s => ({tessie_api:'REST live',tessie_battery:'Battery API',tessie_history:'Stored history',
  tessie_reconciled:'Reconciled history',tessie_fleet:'Fleet stream'}[s] || title(s));
const deviceName = d => d==='SM-S938U1' ? 'Galaxy S25 Ultra' : d || 'Enrolled EDGE';
const mib = n => Number.isFinite(n) ? num(n/1048576,1)+' MiB' : missing;
const empty = text => '<p class="empty">'+esc(text)+'</p>';
const badge = text => '<span class="tag">'+esc(text)+'</span>';
const dot = (good,down=false) => '<i class="status-dot '+(good?'up':down?'down':'')+'" aria-hidden="true"></i>';
const unit = (n,u,p) => Number.isFinite(n) ? num(n,p)+' '+u : missing;
const table = (labels,rows) => rows.length ? '<div class="table-wrap" tabindex="0" aria-label="'+esc(labels.join(', '))+'"><table><thead><tr>'+
  labels.map(x=>'<th scope="col">'+esc(x)+'</th>').join('')+'</tr></thead><tbody>'+
  rows.map(row=>'<tr>'+row.map(x=>'<td>'+esc(x ?? missing)+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>' : empty('No matching retained records.');
const facts = rows => '<dl class="metrics">'+rows.map(([key,v])=>'<div><dt>'+esc(key)+'</dt><dd>'+esc(v ?? missing)+'</dd></div>').join('')+'</dl>';
function spark(rows,key){
  const points=rows.filter(r=>Number.isFinite(r[key]));
  if(points.length<2)return '';
  const values=points.map(r=>r[key]);
  const a=Math.min(...values), b=Math.max(...values), start=points[0].at, stop=points.at(-1).at;
  const d=points.map((r,i)=>(i?'L':'M')+(1+55*(r.at-start)/(stop-start||1))+' '+(20-18*(r[key]-a)/(b-a||1))).join(' ');
  return '<svg class="spark" viewBox="0 0 58 22" aria-hidden="true"><path d="'+d+'"/></svg>';
}
const card = (label,note,value,accent='',trend='') => '<article class="kpi '+accent+'"><div class="kpi-label">'+esc(label)+'</div><div class="kpi-value">'+
  esc(value)+trend+'</div><p>'+esc(note)+'</p></article>';
const filterOptions = (element, values, selected, first) => {
  element.replaceChildren(...(first ? [['',first],...values] : values).map(([key,text])=>new Option(text,key)));
  element.value = selected;
};
const replace = (id,html) => {
  const element=$(id);
  if (element.dataset.drawn !== html) {
    element.innerHTML=html;
    element.dataset.drawn=html;
  }
  return element;
};

function chart(rows, series, options={}) {
  const time = options.time !== false;
  const points = rows.filter(row=>Number.isFinite(row.at));
  const depths = points.flatMap(row=>series.map(s=>row[s[0]])).filter(Number.isFinite);
  if (!depths.length) return empty(options.empty || 'No measurements in the selected window.');
  const w=720,h=options.height||188,l=56,r=703,top=16,b=h-25;
  const low=Math.min(options.zero ? 0 : Infinity,...depths), high=Math.max(options.zero?0:-Infinity,...depths);
  const ymax=high===low ? high+Math.max(1,Math.abs(high)*.1) : high+(high-low)*.09;
  const min=options.start ?? Math.min(...points.map(x=>x.at));
  const max=options.end ?? Math.max(...points.map(x=>x.at));
  const sx=x=>l+(r-l)*(x-min)/(max-min || 1);
  const sy=y=>b-(b-top)*(y-low)/(ymax-low);
  let shapes='';
  for(let i=0;i<=4;i++){
    const y=top+i*(b-top)/4;
    shapes+='<path class="grid" d="M '+l+' '+y+' H '+r+'"/><text class="tick" x="'+(l-5)+'" y="'+(y+4)+'" text-anchor="end">'+
      esc(num(ymax-(ymax-low)*i/4,options.valuePrecision ?? (high-low>15?0:1)))+'</text>';
  }
  for(let i=0;i<=4;i++){
    const at=min+(max-min)*i/4;
    const x=sx(at);
    shapes+='<text class="tick" x="'+x+'" y="'+(h-5)+'" text-anchor="'+(i===0?'start':i===4?'end':'middle')+'">'+
      esc(time ? when(at,max-min<86400) : (options.integerAxis ? count(Math.round(at)) : num(at,options.axisPrecision ?? 0)))+'</text>';
  }
  series.forEach(([key,label,c],k)=>{
    const color=c||colors[k%colors.length];
    let path='', last=null;
    for(const row of points){
      const value=row[key];
      if(!Number.isFinite(value)){last=null;continue;}
      const x=sx(row.at), y=sy(value);
      if(options.gap && last!==null && row.at-last>options.gap) last=null;
      if(options.join && last!==null) path+=' L '+x+' '+y;
      else path+=' M '+x+' '+y;
      shapes+='<circle class="point" fill="'+color+'" cx="'+x+'" cy="'+y+'" r="3"><title>'+esc(label+' '+num(value,3))+'</title></circle>';
      last=row.at;
    }
    if(options.join) shapes+='<path class="series" stroke="'+color+'" d="'+path+'"/>';
  });
  const focus = points.map(row=>({position:(sx(row.at)/w), label:(row.label || (time?when(row.at):row.at))+' · '+
    series.filter(([key])=>Number.isFinite(row[key])).map(([key,label])=>label+' '+num(row[key],3)).join(' · ')}));
  return '<figure class="chart"><svg viewBox="0 0 '+w+' '+h+'" role="img" tabindex="0" aria-label="'+
    esc(options.label || 'Interactive chart. Use arrow keys to inspect observations.')+'" data-points="'+esc(JSON.stringify(focus))+'">'+shapes+
    '<path class="crosshair" d="M 0 '+top+' V '+b+'"/></svg><div class="chart-legend">'+series.map(([,label,c],i)=>
    '<span class="legend-item"><svg width="10" height="8" viewBox="0 0 10 8" aria-hidden="true"><path d="M0 4 H10" stroke="'+(c||colors[i%colors.length])+'" stroke-width="2"/></svg>'+esc(label)+'</span>').join('')+
    '</div><div class="chart-readout" aria-live="polite">Hover or use arrow keys to inspect observed values.</div></figure>';
}
function eventHtml(items){
  return items.length ? items.map(x=>'<div class="event"><span aria-hidden="true">'+esc(x.icon||'◇')+'</span><div><strong>'+
    esc(x.name)+'</strong><small>'+esc(x.detail)+'</small></div><time>'+esc(when(x.at,true))+'</time></div>').join('') :
    empty('No retained research events.');
}
function eventItems(live){
  const entries=live.activity.map(x=>({at:x.submitted,name:x.validation==='PI_RIDGE_CERTIFIED'?'Ridge result certified':
    x.validation==='PI_REPLAY_VERIFIED'?'Replay independently verified':'Candidate result accepted',
    detail:[x.worker,x.backend,title(x.kind)].filter(Boolean).join(' · '), icon:'◇'}));
  for(const job of live.jobs.filter(x=>x.state==='leased')){
    const worker=live.workers.find(x=>x.id===job.worker);
    if (worker && !worker.stale) entries.push({at:worker.seen,name:'Worker lease reported',detail:worker.id+' · '+title(job.kind),icon:'↗'});
  }
  const desktop=live.desktop;
  if(desktop.seen) entries.push({at:desktop.seen,name:'Desktop bridge heartbeat',detail:'TITAN X · '+title(desktop.state),icon:'◈'});
  const source=live.telemetry?.fleet;
  if(source?.last_measurement) entries.push({at:source.last_measurement,name:'Fleet measurement accepted',
    detail:(source.fields_seen||[]).map(title).join(' · '),icon:'≋'});
  for(const model of state.science?.models?.slice(0,3)||[]) entries.push({at:model.registered,name:'Shadow candidate registered',
    detail:title(model.scope)+' · '+model.horizon+' · '+title(model.family),icon:'◇'});
  return entries.sort((a,b)=>b.at-a.at).slice(0,12);
}
function liveJobs(live){
  return live.jobs.filter(job=>job.state==='leased' && live.workers.some(w=>w.id===job.worker&&!w.stale));
}
function workerState(worker,live){
  if(worker.state) return title(worker.state);
  if(worker.stale) return 'Stale heartbeat';
  const job=liveJobs(live).find(j=>j.worker===worker.id);
  if(job && worker.monitoring?.phase) return worker.monitoring.phase;
  if(job) return 'Lease active';
  if(worker.tier===0) return worker.monitoring?.reason || 'Ineligible under device policy';
  if(!live.counts.queued) return 'Idle · no eligible work queued';
  return 'Waiting for an eligible job';
}
function renderNetwork(live){
  const eligible=live.workers.filter(w=>!w.stale);
  const jobs=liveJobs(live);
  const fleet=live.telemetry?.fleet||{};
  const sampled=live.telemetry?.updated_at;
  const fresh=sampled && live.at-sampled<240;
  const desk=live.desktop;
  const pending=live.shadow.PENDING||0;
  const nodes=[
    ['tessie','Tessie Telemetry',fresh?'Registry current':'Registry waiting','node-a',fresh,'Last registry update '+ago(sampled)+'. Fleet measurement '+ago(fleet.last_measurement)+'.'],
    ['titan','TITAN X',title(desk.state),'node-b',!desk.stale,'Desktop bridge '+ago(desk.seen)+'. '+(desk.reason||'')],
    ['pi','Raspberry Pi 5','Intelligence Core','node-c',true,'Pi owns assignment, result certification and forecast publication. Latest science cycle '+ago(Number(live.pipeline.at))+'.'],
    ['edge',live.workers.length===1?deviceName(live.workers[0].device):'EDGE Workers',eligible.length?eligible.length+' connected':live.workers.length?'Heartbeat stale':'No heartbeat',
      'node-d',eligible.length>0, live.workers.map(w=>deviceName(w.device)+' · '+workerState(w,live)+' · '+ago(w.seen)).join(' | ')||'No enrolled worker has reported.'],
    ['governance','Model Governance',pending?pending+' pending':'Shadow evaluation','node-e',Boolean(live.pipeline.at),
      pending?pending+' frozen predictions await authoritative outcomes.':'No frozen issue is waiting on an outcome.']
  ];
  const paths=[['M20 22 L28 22 L50 50',fleet.last_measurement && live.at-fleet.last_measurement<35],
    ['M80 22 L72 22 L50 50',!desk.stale && ['active','running'].includes(desk.state)],
    ['M20 78 L28 78 L50 50',jobs.length>0],['M80 78 L72 78 L50 50',
      live.activity.some(x=>live.at-x.submitted<35) || Number(live.pipeline.scored)>0]];
  const wire='<svg class="wires" aria-hidden="true" viewBox="0 0 100 100" preserveAspectRatio="none">'+
    paths.map(([path,active])=>'<path class="wire '+(active?'active':'')+'" d="'+path+'"/>').join('')+'</svg>';
  replace('network',wire+nodes.map(([id,name,label,cls,good])=>'<button type="button" class="node '+cls+(id==='pi'?' central':'')+'" data-node="'+id+
    '" aria-pressed="'+(state.node===id)+'"><strong>'+esc(name)+'</strong><span class="node-label">'+dot(good)+esc(label)+'</span></button>').join(''));
  $('network-detail').textContent=nodes.find(n=>n[0]===state.node)?.[5]||'Select a node to inspect availability.';
  $('network-state').textContent=jobs.length?jobs.length+' ACTIVE LEASES':'MONITORING';
}
function renderOverview(live,history){
  const s=state.science, c=live.counts, active=live.workers.filter(x=>!x.stale);
  const last=live.activity[0]?.submitted;
  const age=live.at-Number(live.pipeline.at);
  $('overview-pipeline').textContent=age<120?'Pipeline operating':Number.isFinite(age)?'Science cycle stale':'Awaiting first cycle';
  replace('overview-kpis',[
    card('EDGE workers',active.filter(w=>w.tier>0).length+' eligible · TITAN X '+title(live.desktop.state),active.length,'teal'),
    card('Research queue',(c.leased||0)+' running · '+live.active_campaigns.length+' campaigns',c.queued||0,'',spark(history?.samples||[],'queued')),
    card('Completed jobs',(c.failed||0)+' failed · '+(c.cancelled||0)+' cancelled',count(c.finished||0),'',spark(history?.events||[],'jobs')),
    card('Certified fits',s ? count(s.predictions)+' predictions verified':'Pi verification ledger',count(s?.fits),'teal'),
    card('Shadow models',(live.shadow.PENDING||0)+' pending · '+(live.shadow.SCORED||0)+' scored',count(s?.registered),'violet'),
    card('Last research',last?when(last):'No result submitted',last?compactAge(last):missing)
  ].join(''));
  renderNetwork(live);
  replace('activity',eventHtml(eventItems(live)));
  if(history) replace('overview-history',chart(history.events,[['jobs','Completed jobs'],['fits','Certified fits'],['predictions','Verified predictions']],
    {start:history.start,end:history.at,zero:true,empty:'No completed research in this range. Choose 7 days or All available to review retained results.'})+
    chart(history.events,[['cpu','ARM CPU jobs'],['gpu','OpenGL GPU jobs'],['campaigns','Study batches created'],
      ['candidates','Shadow registrations'],['scored','Prospective scores']],
      {start:history.start,end:history.at,zero:true})+
    chart(history.samples,[['queued','Queued'],['running','Running']],{start:history.start,end:history.at,zero:true,join:true,gap:history.step*2,
      empty:'Queue history starts with the V2.0 deployment.'}));
}
function art(neural,active){
  const layers=neural?[[62,90,118],[40,61,82,103,124,145],[92]]:[[58,93,128],[93],[58,93,128]];
  const xs=[112,283,454], links=[], nodes=[];
  layers.forEach((layer,i)=>layer.forEach(y=>{
    if(i<layers.length-1) for(const next of layers[i+1]) links.push('<path class="wire '+(active?'active':'')+'" d="M'+xs[i]+' '+y+' L'+xs[i+1]+' '+next+'"/>');
    nodes.push(neural?'<circle cx="'+xs[i]+'" cy="'+y+'" r="7" fill="#123447" stroke="#6de8ef"/>':
      '<rect x="'+(xs[i]-10)+'" y="'+(y-7)+'" width="20" height="14" rx="3" fill="#123447" stroke="#6de8ef"/>');
  }));
  const labels=neural?['3 residual inputs','6 ReLU units','Residual output']:['Approved feature rows','Ridge solve','Pi certificate'];
  return '<div class="model-art"><svg viewBox="0 0 565 193" role="img" aria-label="'+esc(labels.join(', '))+'">'+links.join('')+nodes.join('')+
    labels.map((txt,i)=>'<text x="'+xs[i]+'" y="180" text-anchor="middle" fill="#9abbd1" font-size="13">'+txt+'</text>').join('')+'</svg></div>';
}
function renderTheater(live){
  const job=liveJobs(live)[0];
  const recent=live.activity[0];
  const worker=job && live.workers.find(x=>x.id===job.worker);
  const executing=Boolean(worker?.monitoring?.phase==='Computing');
  const neural=Boolean(job?.kind==='train'||job?.kind==='replay');
  const phase=job ? (worker?.monitoring?.phase || 'Active lease') : 'Idle';
  const jobTitle=job ? title(job.campaign || job.kind) : 'No active research lease';
  const archived=state.science?.records?.filter(x=>x.job.state==='finished')||[];
  const ridge=archived.find(x=>x.job.kind==='study');
  const neuralArchive=archived.find(x=>x.job.kind==='train'||x.job.kind==='replay');
  const references=[['ridge',ridge,'Ridge residual study'],['relu',neuralArchive,'Six-unit ReLU replay model']].filter(x=>x[1]);
  const chosen=references.find(x=>x[0]===state.filters.theaterReference)||references[0];
  const reference=chosen ? '<div class="filters"><label>Retained architecture<select id="archive-architecture" data-filter="theaterReference">'+
    references.map(([key,_,label])=>'<option value="'+key+'"'+(key===chosen[0]?' selected':'')+'>'+label+'</option>').join('')+
    '</select></label></div>'+art(chosen[0]==='relu',false)+facts([
      ['Source job',chosen[1].job.id.slice(0,16)],['Accepted',when(chosen[1].job.submitted)],
      ['Architecture state','Archived verification'],['Measured result',title(chosen[1].receipt.validation)]
    ]) : empty('No verified model architecture is available for inspection.');
  replace('theater-content','<div class="split"><section class="panel"><header><div><div class="eyebrow">MODEL EXECUTION</div><h2>'+
    esc(jobTitle)+'</h2></div>'+badge(phase)+'</header>'+(job ? art(neural,executing) :
    reference)+
    (job?facts([['Model',neural?'Six-unit ReLU residual on a physical baseline':'Regularized ridge residual'],
      ['Worker',job.worker],['Backend',worker?.monitoring?.active_backend || (neural?'Awaiting execution report':'ARM CPU')],
      ['Checkpoint',count(job.checkpoint)+' / '+count(job.progress_total)],['Batch rows',count(job.batch_rows)],
      ['Feature inputs',(job.required||[]).map(title).join(', ')||'Protocol base features'],
      ['Gradient / loss',neural?'Live gradients are not exported':'Closed-form solve'],['Lease expires',when(job.expires)]])+
      (job.progress_total?'<progress class="progress" aria-label="Reported checkpoint" value="'+job.checkpoint+'" max="'+job.progress_total+'"></progress>':''):
      facts([['Latest verification',recent?.validation?title(recent.validation):missing],['Last result',when(recent?.submitted)]]))+
    '</section><section class="panel"><header><h2>Live research events</h2></header><div class="activity">'+eventHtml(eventItems(live))+'</div></section></div>');
}


function genesisNeuralPanel(g, models=false){
  if(!g)return '';
  const leaders=(g.leaders||[]).map(r=>[r.parent,r.horizon,r.backend,JSON.stringify(r.variant),num(r.mae_f,4),num(r.parent_mae_f,4),num(r.baseline_mae_f,4),count(r.observations),count(r.days)]);
  const backends=Object.entries(g.backends||{}).map(([k,r])=>[k,count(r.jobs),count(r.inferences),unit(r.compute_ns/1e9,'s',3),r.invoke_ns?unit(r.invoke_ns/1e9,'s',3):missing]);
  return '<section class="panel"><header><h2>GENESIS · Continuous neural model discovery</h2></header>'+facts([
    ['Status',g.state],['Queued candidates',count(g.counts?.queued||0)],['Leased',count(g.counts?.leased||0)],['Accepted',count(g.counts?.finished||0)]])+
    (models?table(['Matched parent','Horizon','Reported backend','Variant','Day-balanced MAE °F','Original neural MAE °F','Physical baseline °F','Windows','Days'],leaders):
    table(['Reported backend','Accepted jobs','Numerically checked rows','End-to-end time','HTP invoke time'],backends)+
    chart(g.history||[],[['cpu','CPU rows'],['gpu','GPU rows'],['npu','NPU rows']],{join:true,zero:true,label:'Accepted candidate inference rows · hourly · 24h'}))+
    '<p class="caption">Tier A development only. Repeated benchmarks excluded. HTP backend is reported by the enrolled device; Pi checks every output. Dedicated-chip utilization is not measured. Best candidates require fresh independent validation.</p></section>';
}
function renderWorkers(live,history){
  const acceptance=state.science?.accelerator_acceptance;
  const cards=live.workers.map(w=>{
    const m=w.monitoring||{};
    const known=w.device==='SM-S938U1';
    const work=liveJobs(live).find(x=>x.worker===w.id);
    const latest=live.activity.find(x=>x.worker===w.id);
    return '<section class="panel"><header><div><div class="eyebrow">'+(w.training==='CUDA'?'DESKTOP CUDA':w.intelligence_class==='desktop'?'DESKTOP CPU':'MOBILE EDGE')+'</div><h2>'+esc(deviceName(w.device))+
      '</h2></div>'+badge(workerState(w,live))+'</header>'+facts([
      ['Enrollment',w.id],['Model',w.device],['Processor',m.soc||(known?'Snapdragon 8 Elite · device audit':missing)],
      ['GPU',w.training==='CUDA'?w.device:known?'Adreno 830 · hardware verified':missing],['Dedicated accelerator',known?'Qualcomm HTP · probe verified':missing],
      ['Active backend',work?(m.active_backend||'Lease issued'): 'Idle'],['GPU execution',m.gpu_dispatch?'Dispatch observed at last sample':'No active dispatch reported'],
      ['HTP research',known&&acceptance?'DSP execution verified in comparative replay; experimental dispatch tracked below':'Device report only'],
      ['Last accepted backend',latest?.backend],['Frameworks',known?'OpenGL ES / QNN / '+(w.accelerators?.split(';')[0]||'NNAPI'):w.accelerators?.split(';')[0]],
      ['Assignment',w.current_job?.purpose||work?.question],
      ['Progress',w.current_job?.progress_total?(count(w.current_job.checkpoint)+' / '+count(w.current_job.progress_total)):missing],
      ['Next eligible workload',w.next_eligible?.purpose||w.next_eligible?.campaign],
      ['Next when available',w.next_when_available?.purpose||w.next_when_available?.campaign],
      ['Idle or policy reason',w.idle_reason],['Assigned rows',work?.batch_rows?count(work.batch_rows):missing],
      ['GPU utilization',unit(m.gpu_utilization_pct,'%',0)],['GPU temperature',unit(m.gpu_temp_c == null ? null : m.gpu_temp_c * 1.8 + 32,'°F',0)],['GPU power',unit(m.gpu_power_w,'W',1)],['GPU memory',unit(m.gpu_memory_mib,'MiB',0)],['NPU utilization',unit(m.npu_utilization_pct,'%',0)],
      ['Last certified result',when(w.last_successful_result?.at)],
      ['Contribution',Number.isFinite(w.last_successful_result?.paired_mae_gain)
        ?(w.last_successful_result.paired_mae_gain.toFixed(3)+' '+(w.last_successful_result.comparison_units||'')+' MAE improvement versus '+(w.last_successful_result.reference_baseline||'reference'))
        :w.last_successful_result?.validation],
      ['Battery',unit(m.battery_pct,'%',0)],['Charge state',m.charging],['Battery temperature',unit(m.battery_f,'°F',1)],
      ['Net battery current',unit(m.current_ma,'mA',1)],['Net battery power',unit(m.power_w,'W',2)],
      ['App CPU · one core',unit(m.cpu_pct,'%',1)],['Available RAM',unit(m.ram_available_mib,'MiB',0)],['App memory',unit(m.pss_mib,'MiB',0)],
      ['Thermal status',Number.isFinite(m.thermal)?(['None','Light','Moderate','Severe','Critical','Emergency','Shutdown'][m.thermal]||missing):missing],
      ['Operating profile',m.profile?title(m.profile.toLowerCase()):missing],['Eligibility tier',w.tier],['Policy reason',m.reason],
      ['Request latency',unit(m.latency_ms,'ms',0)],['Last heartbeat',ago(w.seen)],['Feature schema',w.feature_schema]
    ])+'</section>';
  });
  const d=live.desktop;
  cards.push('<section class="panel"><header><div><div class="eyebrow">DESKTOP RESEARCH</div><h2>TITAN X</h2></div>'+badge(title(d.state))+
    '</header>'+facts([['Last bridge heartbeat',ago(d.seen)],['Worker timestamp',when(d.worker_seen)],['GPU',d.gpu],['Driver',d.driver],
      ['GPU utilization at sample',unit(d.gpu_utilization_pct,'%',0)],['Hardware snapshot',when(d.hardware_at)],['Last CUDA execution',when(d.last_cuda_at)],
      ['CPU utilization at sample',unit(d.cpu_pct,'%',0)],
      ['Current job',d.current_job?.objective||d.current_job?.kind],
      ['Progress',d.current_job?.total?(count(d.current_job.done)+' / '+count(d.current_job.total)):missing],
      ['Next eligible workload',d.next_eligible?.objective||d.next_eligible?.kind],
      ['Last successful result',when(d.last_successful_result)],['Worker reason',d.reason]])+'</section>');
  replace('workers-live',cards.join('')+genesisNeuralPanel(live.genesis_neural));
  if(history){
    const choices=Object.keys(history.devices);
    if(!choices.includes(state.worker)) state.worker=choices[0]||'';
    const points=[...(history.devices[state.worker]||[])].sort((a,b)=>a.at-b.at);
    const chooser=choices.length>1?'<div class="filters"><label>Worker<select id="history-worker">'+choices.map(key=>'<option value="'+esc(key)+
      '"'+(key===state.worker?' selected':'')+'>'+esc(key)+'</option>').join('')+'</select></label></div>':'';
    replace('workers-history',chooser+chart(points,[['battery_pct','Battery %'],['battery_f','Battery °F'],['cpu_pct','App CPU %']],
      {start:history.start,end:history.at,join:true,gap:Math.max(history.step*2,240),empty:'Phone history begins with authenticated V2.0 heartbeats. Earlier device samples remain on the handset.'})+
      (points.length?chart(points,[['pss_mib','App memory MiB'],['latency_ms','Request latency ms']],
        {start:history.start,end:history.at,join:true,gap:Math.max(history.step*2,240)}):''));
  }
  if(state.science) renderBenchmarks(state.science.benchmarks,acceptance);
}
function renderBenchmarks(data,acceptance){
  if(acceptance?.benchmark?.length){
    const ms=x=>unit(x/1e6,'ms',3);
    const rows=acceptance.benchmark.map(d=>[count(d.rows),ms(d.cpu_ns),ms(d.adreno_cold_ns),
      ms(d.adreno_dispatch_readback_ns),ms(d.htp_warm_ns),ms(d.htp_compile_ns)]);
    const totals=Object.entries(acceptance.backends).map(([backend,result])=>[backend,count(result.rows),
      ms(result.compute_ns),num(result.max_gap_f,8)+' °F']);
    const last=state.science.records.find(r=>r.receipt.validation==='PI_TRAJECTORY_REPLAY_VERIFIED')?.receipt;
    const replay=facts([['Last automatic backend',last?.backend],['Dispatch reason',last?.backend_reason],
      ['Last verified replay throughput',last?.compute_ns?unit(1e9*last.inferences/last.compute_ns,'rows/s',0):missing]]);
    const intelligence=state.science.intelligence_accelerator_acceptance;
    const comparative=(intelligence?.cases||[]).flatMap(c=>Object.entries(c.results).map(([backend,result])=>
      [c.model,backend.toUpperCase(),count(c.windows),result.status||ms(result.execution_phase_ns),
        Number.isFinite(result.max_disagreement)?num(result.max_disagreement,8)+' '+c.units:missing]));
    const cache=intelligence?.cache;
    const extended=comparative.length?table(['Intelligence model','Backend','Windows','Measured phase or outcome','Max disagreement'],comparative)+
      facts([['HTP initial interpreter setup',ms(cache.initial_ns)],['HTP cached median setup',ms(cache.cached_median_ns)],
        ['HTP cross-process cached median',ms(cache.cross_process_median_ns)]])+'<p class="caption">Guarded comparative execution. Automatic research dispatch depends on qualified performance.</p>':'';
    replace('benchmarks',replay+
      table(['Batch rows','ARM CPU','Adreno end-to-end estimate','Adreno dispatch + readback','HTP warm','HTP compilation'],rows)+
      table(['Physical Tier A replay','Model-window pairs','Measured execution phase','Max difference vs Pi'],totals)+
      '<p class="caption">HTP executed the complete neural residual graph on the DSP. The CPU added the physical baseline. Phase times measure different runtime boundaries. Benchmark repetitions and comparative replays contribute no prospective observations.</p>'+extended);
    return;
  }
  const gpu=data.filter(d=>d.total);
  const chartRows=gpu.map(d=>({at:d.rows,cpu:d.cpu,gpu:d.total,label:count(d.rows)+' rows'}));
  const rows=data.map(d=>{
    const total=d.total ?? d.warm_batch;
    return [d.backend,d.workload,count(d.rows),unit(d.cpu,'ms',3),unit(d.dispatch,'ms',3),
      unit(d.total,'ms',3),unit(d.warm_batch,'ms',3),unit((d.rows/total)*1000,'rows/s',0),
      num(d.gap,8)+' °F',d.result];
  });
  replace('benchmarks',chart(chartRows,[['cpu','ARM CPU · measured ms'],['gpu','Adreno · end-to-end ms']],
    {time:false,join:true,zero:true,label:'ARM CPU and Adreno latency by batch size'})+
    table(['Backend','Workload','Rows','CPU','GPU dispatch + readback','GPU end-to-end','HTP warm batch','Measured throughput','Max disagreement','Qualification'],rows)+
    '<p class="caption">Galaxy S25 Ultra device qualification, '+esc(data[0]?.date||'')+
    '. GPU timing includes context and data transfer. HTP timing covers repeated warm inference. Benchmark repetitions are excluded from scientific contributions. Energy and temperature change were not measured for these comparisons.</p>'+
    facts([['Current selection','ARM CPU for ridge fits and routine small replays'],['GPU eligibility','Real 8,192-row replay, compliant device policy, same renderer and retained ≥10% measured margin'],
      ['Adreno outcome','8192 rows ran faster in the latest benchmark, below the dispatch margin'],['HTP outcome','Full graph exceeded 0.005 °F; residual mode passed and ran slower than CPU']]));
}
function queueRows(records){
  return records.map(j=>[title(j.state),title(j.campaign||j.kind),[title(j.scope),j.horizon].filter(Boolean).join(' · '),
    j.worker||missing,j.priority, j.attempts, j.kind==='train'?'Tier 2+ · profile limits':j.kind==='study'?'Tier 1+ · study protocol':'Tier 1+',
    j.backend || 'Auto', count(j.batch_rows),count(j.checkpoint)+(j.progress_total?' / '+j.progress_total:''),when(j.created),
    when(j.submitted),j.state==='leased'?when(j.expires):missing,unit(j.duration_ms,'ms',1),unit(j.verification_ms,'ms',3)]);
}
function explorationSummary(value){
  if(!value)return missing;
  const plan=JSON.parse(value), reasons=Object.entries(plan.reasons);
  return plan.pending+' pending / '+plan.target+' target'+
    (reasons.length?' · '+reasons.map(([reason,n])=>n+' '+reason).join(' · '):'');
}
function campaignTitle(key){
  const development={'rolling-residual':'Rolling residual comparison','residual-penalty-followup':'Ridge penalty follow-up',
    'desktop-residual':'Desktop baseline residuals','robust-neural':'Robust neural comparison'};
  return state.science?.campaign_labels[key]?.[0] || development[key] || title(key);
}
function renderCampaigns(live,s){
  const liveById=new Map(live.jobs.map(j=>[j.id,j]));
  const byId=new Map((s?.records||[]).map(r=>[r.job.id,r.job]));
  for(const [id,job] of liveById) byId.set(id,job);
  const jobs=[...byId.values()].filter(j=>!state.filters.job || state.filters.job===j.state);
  jobs.sort((a,b)=>Number(['queued','leased','expired'].includes(b.state))-Number(['queued','leased','expired'].includes(a.state))||
    (b.submitted||b.created||0)-(a.submitted||a.created||0));
  replace('queue',table(['State','Campaign','Cohort','Worker','Priority','Attempts','Eligibility','Backend','Rows','Checkpoint','Created','Accepted','Lease ends','Compute','Verification'],
    queueRows(jobs.slice(0,65)))+'<p class="caption">'+
    esc((live.counts.queued||0)+(live.counts.leased||0)>0?'Queues count eligible work before assignment.':'Queue drained. The coordinator waits for justified work and eligible devices.')+'</p>');
  if(!s)return;
  const groups=new Map();
  Object.keys(s.campaign_labels).forEach(key=>groups.set(key,[]));
  for(const r of s.records){
    if(!groups.has(r.job.campaign)) groups.set(r.job.campaign,[]);
    groups.get(r.job.campaign).push(r);
  }
  const detailed=[...groups].sort((a,b)=>b[1].length-a[1].length).map(([key,rows])=>{
    const finished=rows.filter(r=>r.job.state==='finished');
    const completed=finished.length;
    const fits=finished.reduce((n,r)=>n+(r.receipt.validation==='PI_RIDGE_CERTIFIED'?r.receipt.candidate_count||0:0),0);
    const active=rows.filter(r=>['queued','leased'].includes(r.job.state)).length;
    const latest=finished[0]?.receipt;
    const q=latest?.metrics?.calibration?.candidate;
    const selected=q?.day_balanced_mae_f ?? q?.mae_f;
    return '<details data-key="'+esc('campaign-'+key)+'"'+(state.open.has('campaign-'+key)?' open':'')+'><summary><strong>'+
      esc(campaignTitle(key))+'</strong><small>'+esc((active?'Active':completed?'Completed batches retained':'Awaiting qualifying evidence')+
      ' · '+completed+'/'+rows.length+' batches · '+fits+' certified fits')+'</small></summary><div class="details-body"><p class="caption">'+
      esc(s.campaign_labels[key]?.[1]||'Scope and model requirements are declared in the retained assignment.')+'</p>'+
      facts([['Latest selection MAE',unit(selected,'°F',3)],['Latest selected family',latest?.selected_family?title(latest.selected_family):missing],
        ['Further research','Requires qualifying cohorts and independent visit-days for a repeat generation']])+
      table(['State','Worker','Dataset','Feature schema','Families','Created','Completed','Outcome'],rows.map(({job:j,receipt:r})=>[
        title(j.state),j.worker,j.dataset?.slice(0,16),j.schema||'Base protocol',Object.keys(j.families||{}).map(title).join(', '),
        when(j.created),when(j.submitted),j.state==='cancelled'?'Cancelled by coordinator; receipt unavailable':r.validation?title(r.validation):missing]))+
      '</div></details>';
  });
  replace('campaign-list',detailed.join(''));
  replace('recovery',table(['Observed','Job','Attempt','Recovery'],s.recovery.map(r=>[when(r.at),r.job.slice(0,14),r.attempt,r.outcome]))+
    '<p class="caption">Recovery records are retained from the dashboard deployment forward.</p>');
}
function renderTelemetry(t,history){
  if(!t){replace('signal-table',empty('Loading registry coverage…'));return;}
  const cov=t.coverage||{}, current=(t.signals||[]).filter(s=>s.current), fresh=current.filter(s=>Date.now()/1000-s.current.at<=300);
  const obs=Object.values(cov).reduce((n,x)=>n+x.records,0)+t.fleet_count;
  replace('telemetry-kpis',[card('Canonical signals',fresh.length+' populated in the last 5 min',t.signals.length),
    card('Source-tagged rows','Separate observations by source',count(obs)),
    card('Historical states',count(cov.tessie_reconciled?.records)+' reconciled gap records',count(cov.tessie_history?.records)),
    card('Fleet measurements','Collected through the authenticated stream',count(t.fleet_count),'teal'),
    card('Registry storage','SQLite main file',mib(t.storage_bytes)),
    card('Last ingestion',t.feature_schema,ago(t.status?.updated_at))].join(''));
  replace('telemetry-flow','<div class="flow"><span>Tessie sources</span>→<span>Canonical registry</span>→<span>As-issued feature vector</span>→<span>Research dataset</span>→<span>Pi validation</span></div>'+
    table(['Source','Retained rows','First measurement','Last measurement'],Object.entries(cov).map(([k,v])=>[sourceName(k),count(v.records),when(v.first),when(v.last)])));
  const term=($('signal-filter').value||'').toLowerCase().trim();
  const rows=t.signals.filter(s=>(title(s.id)+' '+s.wire_field+' '+(s.research||'')).toLowerCase().includes(term)).map(s=>{
    const live=s.current;
    const historical=['tessie_history','tessie_reconciled'].map(k=>[s.samples[k]||0,t.sources[k]||0]);
    const observed=historical.reduce((n,[k])=>n+k,0);
    const examined=historical.reduce((n,[,k])=>n+k,0);
    const v=live?.value;
    const shown=typeof v==='number'?num(v,2):typeof v==='boolean'?(v?'Yes':'No'):v;
    return [title(s.id),live?sourceName(live.source):missing,shown??missing,s.unit,live ? when(live.at)+(Date.now()/1000-live.at>300?' (older than 5 min)':'') : missing,
      examined?observed+' / '+examined:missing,examined?num(100*(1-observed/examined),1)+'%':missing,s.research||missing,
      s.production?'Production thermal input':missing];
  });
  replace('signal-table',table(['Canonical signal','Latest source','Last value','Unit','Measured','Historical sample','Missing in sample','Research feature','Production usage'],rows)+
    '<p class="caption">Historical coverage uses up to 96 recent source-tagged rows per history source. The denominator includes all rows in those samples. Latest values keep their own measurement time.</p>');
  if(history)replace('telemetry-history',chart(history.samples,[['observations','Non-Fleet source-tagged rows']],
    {start:history.start,end:history.at,join:true,gap:history.step*2,empty:'Registry trend begins with the first retained V2.0 monitor sample.'})+
    chart(history.samples,[['fleet','Retained Fleet measurements']],{start:history.start,end:history.at,join:true,
      gap:history.step*2,empty:'Fleet history begins with retained V2.0 monitor samples.'}));
}


const scopeNames={parked:'Parked unplugged',level1:'Level 1 charging',level2:'Level 2 charging',supercharging:'Supercharging'};
const scopeName=key=>scopeNames[key]||title(key);
function metric(value,key){
  return value?.[key];
}
function matchedRows(job,receipt,family){
  const c=receipt.metrics?.calibration||{};
  const h=receipt.metrics?.historical_holdout||{};
  const display=[];
  const selected=receipt.selected_family;
  const candidate=c.candidate;
  if(c.physical_baseline) display.push(['Physical forecast','Selection',c.physical_baseline,false]);
  if(c.original_features && !receipt.families?.control) display.push(['Original features','Selection',c.original_features,false]);
  for(const [name,value] of Object.entries(receipt.families||{})){
    if(!family||family===name||name==='control') {
      const stats=value.selection || value.calibration;
      if(stats) display.push([name==='control'?'Original-feature control':title(name),'Selection',stats,name===selected]);
    }
  }
  if(candidate && !display.some(r=>r[3])) display.push([selected?title(selected):job.kind==='train'?'Neural residual candidate':'Candidate',
    'Selection',candidate,true]);
  if(h.physical_baseline) display.push(['Physical forecast','Historical holdout',h.physical_baseline,false]);
  if(h.candidate) display.push([job.kind==='train'?'Neural residual candidate':'Selected candidate','Historical holdout',h.candidate,true]);
  return display;
}
function renderModels(s){
  if(!s)return;
  if(!$('genesis-neural-models')){const panel=document.createElement('div');panel.id='genesis-neural-models';$('model-comparison').before(panel);}
  replace('genesis-neural-models',genesisNeuralPanel(s.genesis_neural,true));
  const candidates=s.records.filter(r=>r.receipt.metrics?.calibration && r.job.state==='finished');
  const familyValues=[...new Set(candidates.flatMap(r=>Object.keys(r.receipt.families||{})))].sort();
  const labels={
    scope:['Operating scope',Object.entries(scopeNames)],
    horizon:['Horizon',[...new Set(candidates.map(r=>r.job.horizon).filter(Boolean))].sort().map(v=>[v,v.toUpperCase()])],
    family:['Family',familyValues.map(v=>[v,title(v)])],
    campaign:['Campaign',[...new Set(candidates.map(r=>r.job.campaign))].map(v=>[v,campaignTitle(v)])],
    schema:['Feature schema',[...new Set(candidates.map(r=>r.job.schema||'base'))].map(v=>[v,v==='base'?'Base protocol':v])]
  };
  for(const [key,[label,items]] of Object.entries(labels)){
    if(!$('model-'+key)){
      const node=document.createElement('label');
      node.append(document.createTextNode(label));
      const sel=document.createElement('select');
      sel.id='model-'+key;
      sel.dataset.filter=key;
      node.append(sel);$('model-filters').append(node);
      filterOptions(sel,items,state.filters[key]||'','All');
    }
  }
  const matches=candidates.filter(({job:j,receipt:r})=>
    (!state.filters.scope||state.filters.scope===j.scope)&&(!state.filters.horizon||state.filters.horizon===j.horizon)&&
    (!state.filters.family||Object.hasOwn(r.families||{},state.filters.family))&&(!state.filters.schema||state.filters.schema===(j.schema||'base'))&&
    (!state.filters.campaign||state.filters.campaign===j.campaign));
  if(!matches.length){
    replace('model-comparison',empty('No compatible published historical evidence for this combination.'));
    replace('feature-discovery',empty('No matched ablation data for these filters.'));
    return;
  }
  let selected=matches.find(x=>x.job.id===state.filters.study)||matches[0];
  const options='<div class="filters"><label>Matched study<select id="model-study" data-filter="study">'+matches.map(({job:j})=>
    '<option value="'+esc(j.id)+'"'+(j.id===selected.job.id?' selected':'')+'>'+
    esc(campaignTitle(j.campaign)+' · '+scopeName(j.scope)+' '+j.horizon+' · '+when(j.submitted))+'</option>').join('')+'</select></label></div>';
  const {job,receipt}=selected;
  const comparisons=matchedRows(job,receipt,state.filters.family);
  const selection=comparisons.filter(x=>x[1]==='Selection');
  const dayWeighted=selection.length && selection.every(x=>Number.isFinite(x[2]?.day_balanced_mae_f));
  const maeKey=dayWeighted?'day_balanced_mae_f':'mae_f';
  const comparePoints=selection.map(([name,_,stats],i)=>({at:i+1,value:stats[maeKey],label:name}));
  const control=selection.find(x=>x[0]==='Original-feature control'||x[0]==='Original features')?.[2];
  const metricRows=comparisons.map(([name,split,stats,chosen])=>{
    const error=stats[maeKey]??stats.mae_f;
    const relative=split==='Selection'&&Number.isFinite(control?.[maeKey])&&control[maeKey]>0 ?
      100*(control[maeKey]-error)/control[maeKey] : null;
    return [name+(chosen?' · selected':''),split,num(error,3),num(stats.rmse_f,3),
      num(stats.bias_actual_minus_forecast_f,3),count(stats.visits),count(stats.independent_days),
      Number.isFinite(relative)?num(relative,1)+'%':missing];
  });
  replace('model-comparison',options+chart(comparePoints,[['value',dayWeighted?'Day-balanced selection MAE · °F':'Selection MAE · °F']],
    {time:false,zero:true,label:'Matched model comparison'})+
    table(['Model / baseline','Evidence split','MAE °F','RMSE °F','Bias actual − forecast °F','Visits','Independent days','Relative to matched control'],metricRows)+
    '<p class="caption">'+esc(scopeName(job.scope)+' · '+job.horizon+' · '+(job.schema||'Base protocol')+
      '. Lower error is better. Selection findings and archive holdout metrics use separate evidence splits. Real paired scores appear in Prospective Validation.')+'</p>');
  const full=receipt.families?.expanded_ridge?.selection;
  const fullMae=full?.day_balanced_mae_f ?? full?.mae_f;
  const ablations=Object.entries(receipt.families||{}).filter(([name,s])=>name.startsWith('without_')&&s.selection);
  const deltas=ablations.map(([name,arm],i)=>({at:i+1,label:title(name.slice(8)),
    delta:(arm.selection.day_balanced_mae_f ?? arm.selection.mae_f)-fullMae}));
  const featureRows=ablations.map(([name,arm])=>{
    const partial=arm.selection.day_balanced_mae_f ?? arm.selection.mae_f;
    return [title(name.slice(8)),num(fullMae,3),num(partial,3),
      Number.isFinite(fullMae)&&Number.isFinite(partial)?num(partial-fullMae,3):missing,
      count(arm.selection.independent_days),job.required?.map(title).join(', ')];
  });
  const ablation=featureRows.length ? chart(deltas,[['delta','MAE change when feature is removed']],{time:false,zero:true})+table(['Removed feature','Full model MAE °F','Without feature MAE °F',
    'Removal delta °F','Independent days','Declared inputs'],featureRows)+
    '<p class="caption">A positive removal delta indicates higher matched selection error after removal. These deltas do not establish causal importance.</p>' :
    empty('This assignment does not contain single-feature ablation arms.');
  const coefficientRows=(selected.coefficients||[]).map(x=>[title(x.family),title(x.feature),num(x.weight,6)]);
  replace('feature-discovery',ablation+(coefficientRows.length?'<details data-key="coefficient-table"'+
    (state.open.has('coefficient-table')?' open':'')+'><summary>Selected-family coefficients</summary>'+
    table(['Family','Feature','Normalized coefficient'],coefficientRows)+'</details>':''));
}
function renderShadow(live,s){
  if(!s)return;
  const tally=live.shadow;
  const scored=s.issues.filter(x=>x.status==='SCORED'&&Number.isFinite(x.actual));
  const paired=scored.filter(x=>Number.isFinite(x.prediction)&&Number.isFinite(x.production));
  const byCohort=new Map();
  for(const issue of paired){
    const key=[issue.model,issue.scope,issue.horizon,issue.regime,issue.production_model].join('|');
    if(!byCohort.has(key))byCohort.set(key,[]);
    byCohort.get(key).push(issue);
  }
  replace('shadow-kpis',[card('Registered','All retained generations',count(s.registered),'violet'),
    card('Pending','Frozen before outcome',count(tally.PENDING||0)),card('Scored','Matched to authoritative outcome',count(tally.SCORED||0),'teal'),
    card('Excluded','Stored with reason',count(tally.EXCLUDED||0)),
    card('Paired cohorts',paired.length?'Visible retained cohort comparisons':'Awaiting reviewed outcomes',count(byCohort.size)),
    card('Governance','Production promotion is separate','Shadow')].join(''));
  replace('shadow-models',table(['Model','Scope','Horizon','Family','Registered','Feature schema','Interval ±°F','Evidence status'],
    s.models.map(m=>{
      const values=s.issues.filter(i=>i.model===m.id);
      return [m.id.slice(0,14),scopeName(m.scope),m.horizon,title(m.family),when(m.registered),m.feature_schema||'Base protocol',
        num(m.width,2),values.some(i=>i.status==='SCORED')?'Accumulating scored evidence':
          values.some(i=>i.status==='PENDING')?'Frozen outcome pending':'Awaiting qualifying observations'];
    })));
  for(const [key,label,values] of [
    ['shadowScope','Scope',Object.entries(scopeNames)],
    ['shadowHorizon','Horizon',[...new Set(s.issues.map(x=>x.horizon))].map(x=>[x,x.toUpperCase()])],
    ['shadowRegime','Operating regime',[['cooling','Passive cooling'],['warming','Active warming'],
      ...[...new Set(s.issues.map(x=>x.regime))].filter(x=>!['cooling','warming'].includes(x)).map(x=>[x,title(x)])]]
  ]){
    if($('filter-'+key))continue;
    const wrapper=document.createElement('label'),select=document.createElement('select');
    select.dataset.filter=key;select.id='filter-'+key;wrapper.append(document.createTextNode(label),select);
    filterOptions(select,values,state.filters[key]||'','All');
    $('shadow-filters').append(wrapper);
  }
  const matching=i=>(!state.filters.shadowScope||i.scope===state.filters.shadowScope)&&
    (!state.filters.shadowHorizon||i.horizon===state.filters.shadowHorizon)&&
    (!state.filters.shadowRegime||i.regime===state.filters.shadowRegime);
  const issueRows=s.issues.filter(x=>matching(x)&&(!state.filters.shadow||x.status===state.filters.shadow)).map(i=>[title(i.status.toLowerCase()),scopeName(i.scope),i.horizon,title(i.regime),
    when(i.issued),when(i.target),i.production_model,num(i.production,2),num(i.prediction,2),num(i.actual,2),
    Number.isFinite(i.actual)?num(i.actual-i.production,2):missing,Number.isFinite(i.actual)?num(i.actual-i.prediction,2):missing,i.reason||missing]);
  const summaries=[...byCohort.values()].filter(items=>matching(items[0])).map(issues=>{
    const i=issues[0], aggregate=key=>{
      const e=issues.map(x=>x.actual-x[key]);
      const n=e.length;
      return [e.reduce((a,b)=>a+Math.abs(b),0)/n,Math.sqrt(e.reduce((a,b)=>a+b*b,0)/n),e.reduce((a,b)=>a+b,0)/n];
    };
    const p=aggregate('production'),s=aggregate('prediction');
    return [scopeName(i.scope)+' · '+i.horizon+' · '+title(i.regime),i.model.slice(0,10),
      i.production_model,issues.length,num(p[0],3),num(s[0],3),num(p[1],3),num(s[1],3),num(p[2],3),num(s[2],3)];
  });
  const points=paired.filter(matching).sort((a,b)=>a.target-b.target).map(x=>({at:x.target,production:x.production,candidate:x.prediction,actual:x.actual}));
  replace('shadow-issues',chart(points,[['production','Served production °F'],['candidate','Frozen candidate °F'],['actual','Observed outcome °F']],
    {empty:'No scored outcome pairs are available. Frozen and excluded issues are listed below.'})+
    (summaries.length?table(['Cohort','Candidate','Production version','Paired issues','Production MAE','Shadow MAE',
      'Production RMSE','Shadow RMSE','Production bias','Shadow bias'],summaries):'')+
    table(['State','Scope','Horizon','Regime','Issued','Target','Production model','Production °F','Shadow °F','Actual °F',
      'Production error °F','Shadow error °F','Reason'],issueRows));
}
function renderHealth(live){
  const t=live.telemetry||{}, p=live.pipeline||{}, h=live.health||{}, d=live.desktop||{};
  const checks=[
    ['Pi &amp; research services',[['Dashboard service uptime',ago(live.started_at)],['Pi uptime',unit((h.host_uptime_s||0)/3600,'h',1)],
      ['Available storage',unit(h.free_bytes/1073741824,'GiB',1)],['EDGE process memory',unit(h.edge_rss_kib/1024,'MiB',1)],
      ['EDGE database',mib(h.edge_database_bytes)],['EDGE service',h.units?.edge],['Registry timer',h.units?.registry],
      ['Last integrity check',h.integrity ? h.integrity.result+' · '+when(h.integrity.at) : missing]]],
    ['Tessie &amp; registry',[['Registry last ingested',ago(t.updated_at)],['Historical reconciliation',h.units?.reconcile],
      ['Historical timer',h.units?.history_timer],['Reconciled observations',count(t.coverage?.tessie_reconciled?.records)],
      ['Fleet service',h.units?.fleet],['Fleet state',title(t.fleet?.state)||missing],
      ['Fleet last message with measurement',ago(t.fleet?.last_measurement)],['Historical backfill cursor',t.historical_cursor]]],
    ['Scheduler &amp; verification',[['Last science pass',ago(Number(p.at))],['Last scheduler planning',ago(Number(p.feature_planned_at||p.planned_at))],
      ['Queued on last pass',p.queued],['Production outcome ledger',p.ledger],['Frozen on last pass',p.frozen],['Scored on last pass',p.scored],
      ['Last result verification',when(live.activity[0]?.submitted)],['Prospective scope','Original and expanded candidates'],
      ['Exploratory planning',explorationSummary(p.exploration)]]],
    ['Communication',[['Browser connection',Date.now()/1000-live.at>45?'Stale':'Live'],
      ['TITAN X bridge',title(d.state)],['Desktop last handshake',ago(d.seen)],['EDGE heartbeat',ago(live.workers[0]?.seen)],
      ['Worker availability',live.workers.filter(x=>!x.stale).length+' fresh'],
      ['Latest recovery',(state.science?.recovery[0]||{}).outcome||'No recovery logged since deployment']]]];
  const opportunities=(live.intelligence_opportunities||[]).map(x=>[title(x.domain),x.model,count(x.horizon_minutes),
    count(x.windows),count(x.utc_days),count(x.train_windows),count(x.evaluation_windows),x.state]);
  const workload=Object.entries(live.intelligence_backlog||{}).map(([worker,x])=>[title(worker),
    count(x.pending_assignments),unit(x.estimated_remaining_s,'s',3),unit(x.low_s,'s',0),unit(x.high_s,'s',0)]);
  const unified=opportunities.length?'<section class="panel"><header><h2>Intelligence research</h2></header>'+
    table(['Domain','Model','Horizon min','Qualified windows','UTC days','Fit windows','Evaluation windows','Planner decision'],opportunities)+
    table(['Worker','Pending','Estimated compute','Low water','High water'],workload)+'</section>':'';
  replace('health-cards',checks.map(([name,rows])=>'<section class="panel"><header><h2>'+name+'</h2></header>'+facts(rows)+'</section>').join('')+unified);
}

function render(){
  if(!state.live)return;
  const live=state.live, history=state.histories[state.range];
  if(state.view==='overview')renderOverview(live,history);
  if(state.view==='theater')renderTheater(live);
  if(state.view==='workers')renderWorkers(live,history);
  if(state.view==='desktop')renderDesktop(state.desktop,live);
  if(state.view==='campaigns')renderCampaigns(live,state.science);
  if(state.view==='telemetry')renderTelemetry(state.telemetry,history);
  if(state.view==='models')renderModels(state.science);
  if(state.view==='shadow')renderShadow(live,state.science);
  if(state.view==='health')renderHealth(live);
}
function setConnectivity(connected){
  const connection=$('connection');
  connection.dataset.state=connected?'live':'offline';
  connection.lastElementChild.textContent=connected?'Pi online':state.last?'Connection stale':'Pi unavailable';
  $('footer-status').textContent=state.last?'Last Pi update '+when(state.last):'Awaiting first Pi update';
  $('rail-time').textContent=state.last?'PI UPDATE · '+when(state.last,true):'Waiting for Pi';
}
async function fetchView(key,url,accept,force=false){
  if(state.pending.has(key))return state.pending.get(key);
  const promise=(async ()=>{
    try{
      const r=await fetch('/api/edge/v2/'+url,{cache:'no-store',signal:AbortSignal.timeout(9500)});
      if(!r.ok)throw new Error('Pi returned '+r.status);
      accept(await r.json());
      if(key==='live')setConnectivity(true);
      render();
    }catch{
      if(key==='live')setConnectivity(false);
      else {
        const targets={science:{models:'model-comparison',shadow:'shadow-models',workers:'benchmarks',campaigns:'campaign-list'},
          telemetry:{telemetry:'signal-table'},'desktop-research':{desktop:'discovery-campaigns'},history:{overview:'overview-history',workers:'workers-history',telemetry:'telemetry-history'}};
        const on=targets[key.startsWith('history')?'history':key]?.[state.view];
        if(on && (force||!$(on).textContent))replace(on,empty('Pi data is temporarily unavailable. The dashboard will retry.'));
      }
    }finally{state.pending.delete(key);}
  })();
  state.pending.set(key,promise);return promise;
}
function refresh(details=false){
  if(document.hidden && !details)return;
  fetchView('live','live',d=>{state.live=d;state.last=d.at;});
  const clock=Date.now()/1000;
  const v=state.view;
  if(details || !state.science || (clock-state.science.at>45 && v!=='telemetry'))
    fetchView('science','science',d=>state.science=d);
  if(v==='desktop' && (details||!state.desktop||clock-state.desktop.at>20))
    fetchView('desktop-research','desktop-research',d=>state.desktop=d);
  if(v==='telemetry' && (details||!state.telemetry||clock-(state.telemetry.at||0)>180))
    fetchView('telemetry','telemetry',d=>state.telemetry={...d,at:clock});
  if(['overview','workers','telemetry'].includes(v)){
    const range=state.range;
    if(details||!state.histories[range]||clock-state.histories[range].at>50)
      fetchView('history-'+range,'history?range='+encodeURIComponent(range),d=>state.histories[range]=d);
  }
}
function navigation(scroll=false){
  const page=location.hash.slice(1);
  state.view=sections.has(page)?page:'overview';
  document.querySelectorAll('[data-panel]').forEach(section=>section.hidden=section.id!==state.view);
  document.querySelectorAll('[data-view]').forEach(link=>{
    if(link.dataset.view===state.view)link.setAttribute('aria-current','page');
    else link.removeAttribute('aria-current');
  });
  if(scroll)window.scrollTo({top:0,behavior:'instant'});
  render();refresh(true);
}
document.querySelectorAll('[data-range]').forEach(el=>filterOptions(el,Object.entries(ranges),state.range));
filterOptions($('job-filter'),['queued','leased','expired','finished','failed','cancelled'].map(s=>[s,title(s)]),'','All states');
filterOptions($('shadow-filter'),['PENDING','SCORED','EXCLUDED'].map(s=>[s,title(s.toLowerCase())]),'','All issues');
$('motion').checked=localStorage.getItem('edge-reduce-motion')==='true';
document.body.classList.toggle('reduce-motion',$('motion').checked);
$('motion').addEventListener('change',event=>{
  document.body.classList.toggle('reduce-motion',event.target.checked);
  localStorage.setItem('edge-reduce-motion',String(event.target.checked));
});
$('fullscreen').addEventListener('click',async ()=>{
  try{if(document.fullscreenElement)await document.exitFullscreen();else await document.documentElement.requestFullscreen();}
  catch{$('footer-status').textContent='Fullscreen is unavailable in this browser.';}
});
document.addEventListener('fullscreenchange',()=>$('fullscreen').setAttribute('aria-label',document.fullscreenElement?'Exit fullscreen':'Enter fullscreen'));
document.addEventListener('click',event=>{
  const button=event.target.closest('[data-node]');
  if(button){state.node=button.dataset.node;renderNetwork(state.live);$('network').querySelector('[aria-pressed=true]')?.focus();}
});
document.addEventListener('toggle',event=>{
  const key=event.target.dataset?.key;
  if(!key)return;
  if(event.target.open)state.open.add(key);else state.open.delete(key);
},true);
document.addEventListener('change',event=>{
  const t=event.target;
  if(t.matches('[data-range]')){
    state.range=t.value;document.querySelectorAll('[data-range]').forEach(el=>el.value=state.range);render();refresh(true);
  }
  if(t.id==='job-filter')state.filters.job=t.value;
  if(t.id==='shadow-filter')state.filters.shadow=t.value;
  if(t.id==='history-worker')state.worker=t.value;
  if(t.dataset.filter){state.filters[t.dataset.filter]=t.value;if(t.dataset.filter!=='study')delete state.filters.study;}
  render();
});
$('signal-filter').addEventListener('input',()=>renderTelemetry(state.telemetry,state.histories[state.range]));
function chartInspect(svg,idx){
  const points=JSON.parse(svg.dataset.points);
  if(!points.length)return;
  idx=Math.min(Math.max(0,idx),points.length-1);
  const point=points[idx], cursor=svg.querySelector('.crosshair');
  cursor.classList.add('visible');
  cursor.setAttribute('transform','translate('+point.position*720+' 0)');
  svg.closest('figure').querySelector('.chart-readout').textContent=point.label;
  svg.dataset.index=idx;
}
document.addEventListener('pointermove',event=>{
  const svg=event.target.closest?.('svg[data-points]');
  if(!svg)return;
  const position=(event.clientX-svg.getBoundingClientRect().left)/svg.getBoundingClientRect().width;
  const points=JSON.parse(svg.dataset.points);
  let idx=0,dist=Infinity;
  points.forEach((p,i)=>{if(Math.abs(p.position-position)<dist){dist=Math.abs(p.position-position);idx=i;}});
  chartInspect(svg,idx);
});
document.addEventListener('keydown',event=>{
  const svg=event.target.closest?.('svg[data-points]');
  if(!svg||!['ArrowLeft','ArrowRight'].includes(event.key))return;
  event.preventDefault();chartInspect(svg,Number(svg.dataset.index||0)+(event.key==='ArrowLeft'?-1:1));
});
window.addEventListener('hashchange',()=>navigation(true));
window.addEventListener('online',()=>refresh(true));
document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh(true);});
navigation();
setInterval(refresh,8000);


function renderDesktop(data,live){
  if(!data?.available){
    replace('discovery-campaigns',empty('Waiting for the Pi development agenda.'));
    renderNativeResearch(data||{});
    return;
  }
  const jobs=data.arms.flatMap(arm=>Object.values(arm.jobs).map(job=>({...job,arm:arm.key})));
  const accepted=jobs.filter(j=>j.verification);
  const current=jobs.find(j=>j.state==='running');
  const health=live.desktop;
  const active=data.arms.filter(a=>a.status==='running');
  const counters=data.last_gpu_work?.['1800']||{};
  const samples=data.samples||[];
  const tip=samples.at(-1);
  replace('discovery-kpis',[
    card('TITAN X',health.reason||'Enrolled desktop',title(health.state),'teal'),
    card('Campaign queue',active.length+' active',data.arms.filter(a=>a.status==='queued').length),
    card('Completed designs',accepted.length+' screened CUDA results',jobs.filter(j=>j.state==='completed').length),
    card('CUDA checkpoints','Desktop last 30 minutes',count(counters.cuda_checkpoints),'teal'),
    card('Active ensemble',current?.config?.execution==='fused-v1'?'Fused CUDA trajectory':current?'Batched inversion':'No running fit',
      count(current?.config?.ensemble)),
    card('GPU utilization',tip?when(tip.at):'Waiting for hardware sample',unit(tip?.utilization_pct,'%',0),'violet')
  ].join(''));
  const plan=data.exploration||{};
  const limitations=Object.entries(plan).filter(([,v])=>v && Number.isFinite(v.observed_mean_contrast) &&
    v.observed_mean_contrast<v.minimum_contrast).map(([name,v])=>
    title(name)+' contrast '+num(v.observed_mean_contrast,3)+' below '+num(v.minimum_contrast,3));
  const comparisons=Object.values(data.paired_comparisons||{}).flatMap(x=>
    Object.entries(x.median_mae_change_f||{}).map(([hours,change])=>
      [hours+' h',num(change,3),count(x.matched_configurations),count(x.evaluation_days)]));
  const planning=(limitations.length?'<p>'+esc(limitations.join(' · '))+'</p>':'')+
    (comparisons.length?table(['Horizon','8 vs 6 training days · MAE change °F','Matched configurations',
      'Evaluation days'],comparisons):'');
  replace('discovery-campaigns',planning+data.arms.map(a=>{
    const items=Object.values(a.jobs);
    const label=title(a.key)+' · '+title(a.status);
    return '<details data-key="'+esc(a.key)+'"'+(state.open.has(a.key)?' open':'')+'><summary><strong>'+esc(label)+'</strong><small>'+
      esc(a.purpose)+'</small></summary><div class="details-body">'+facts([
      ['Dataset',a.dataset.slice(0,16)],['Tier',a.tier||'Development'],['Fit visits',a.fit_visits],
      ['Fit gradient mean',unit(a.mean_fit_gradient_f,'°F',2)],['Mean fit ambient',a.key.endsWith('-ambient')?unit(a.fit_feature_mean,'°F',2):null],
      ['Calibration days',a.calibration_days],['Internal evaluation days',a.evaluation_days],['First dispatched',when(a.submitted_at)],
      ['Research outcome',when(a.resolved_at)],['Status detail',a.failure||data.generation_reason||'Development only']
    ])+table(['Thermal family','Method','Members','Checkpoint','State','Execution','Max GPU vs CPU Δ°F','Updates per second'],
      items.map(j=>[title(j.config.family),j.config.execution==='fused-v1'?'Fused EKI':j.config.family==='gradient'?'State-dependent EKI':'Batched EKI',
       j.config.ensemble,j.done+' / '+j.total,title(j.state),j.backend,
       unit(j.verification?.benchmark?.full_trajectory_max_delta_f,'°F',9),
       count(j.verification?.benchmark?.updates_per_second)]))+'</div></details>';
  }).join(''));
  replace('discovery-gpu',chart(samples,[['utilization_pct','GPU utilization %'],['temperature_c','Temperature °C'],['power_w','Instantaneous power W']],
    {join:true,gap:45,empty:'No desktop GPU samples after campaign creation.'})+
    chart(samples,[['used_mib','Dedicated VRAM used MiB']],{join:true,gap:45,empty:'No VRAM sample was retained.'})+
    facts([['CUDA checkpoint wall time',unit(counters.checkpoint_wall_seconds,'s',2)],
      ['Kernel time',unit(counters.kernel_seconds,'s',3)],['Distinct CUDA jobs',count(counters.distinct_jobs)],
      ['Minutes with checkpoint starts',count(counters.minutes_with_checkpoint_starts)]])+
    '<p class="caption">Checkpoint and state-update counts describe computational work. They do not represent independent vehicle outcomes.</p>');
  const rows=accepted.flatMap(j=>{
    const v=j.verification;
    return ['1','3','6'].map(h=>{
      const ek=v.scores?.[h]?.eki, base=v.cpu_reference?.[h];
      return [title(j.arm),title(j.config.family)+(j.config.calibration?' · calibrated':''),j.config.ensemble,h+' h',
        num(ek?.mae_f,3),num(ek?.rmse_f,3),
        num(base?.median_parameter_cpu?.mae_f,3),num(v.scores?.[h]?.single_rate?.mae_f,3),
        num(base?.persistence?.mae_f,3),num(ek?.day_calibrated_90_width_f,2),
        Number.isFinite(ek?.day_calibrated_90_coverage)?unit(100*ek.day_calibrated_90_coverage,'%',0):missing,
        count(v.evaluation_days),'Internal development'];
    });
  });
  replace('discovery-models',table(['Fit campaign','Candidate','Members','Horizon','Desktop MAE °F','Desktop RMSE °F','Pi point MAE °F',
    'Simple physical MAE \u00b0F','Persistence MAE \u00b0F','Day-calibrated width \u00b0F','Observed interval coverage','Independent eval days','Governance'],rows)+
    '<p class="caption">The Pi reproduces median-parameter fixed-issue trajectories. A desktop ensemble prediction and a Pi median-parameter prediction use different point estimates. Neither is a prospective production comparison.</p>');
  const ensemble=data.ensemble;
  replace('discovery-ensemble',ensemble?table(['Horizon','Large-gradient weight','Leave-one-day range','Blend MAE °F',
    'Small-gradient MAE °F','Large-gradient MAE °F'],Object.entries(ensemble.horizons).map(([h,r])=>[
    h+' h',num(r.large_gradient_weight,3),r.calibration_leave_one_day_weight_range.map(x=>num(x,3)).join(' to '),
    num(r.blend.mae_f,3),num(r.small_gradient.mae_f,3),num(r.large_gradient.mae_f,3)]))+
    '<p class="caption">'+esc(count(ensemble.calibration_days)+' calibration days · '+count(ensemble.evaluation_days)+' internal evaluation days · Pi CPU fit')+'</p>':
    empty('The CPU ensemble waits for both calibrated CUDA arms to pass independent checks.'));
  renderNativeResearch(data);
  const coverage=data.coverage||{};
  replace('discovery-evidence',facts([['Feature schema',coverage.schema],['Desktop inputs',(coverage.desktop_consumed_features||[]).map(title).join(', ')],
    ['Evidence policy',coverage.mode],['Development archive',coverage.development_visits+' visits']])+
    table(['Extended feature','Available at original issue','Development visits checked'],Object.entries(coverage.eligible_values_by_feature||{}).map(([key,value])=>
    [title(key),count(value),count(coverage.development_visits)]))+
    '<p class="caption">Expanded signals arriving after a historical issue are unavailable for that historical prediction. Simulated and retrospective evidence stay separate from the prospective ledger.</p>');
}


function renderNativeResearch(data){
  const live=data.native_live;
  if(live){
    const verified=live.pi_verification;
    const totals=live.totals, campaigns=live.campaigns||[], worker=live.worker||{}, gpu=live.gpu||{};
    const last=campaigns.map(c=>c.latest).filter(Boolean).sort((a,b)=>b.at-a.at)[0];
    const rows=campaigns.map(c=>[
      title(c.config.family),new Date(c.config.withheld_day*86400000).toISOString().slice(0,10),
      title(c.state),count(c.done)+' / '+count(c.total),num(c.latest?.best_f,3),
      c.result ? c.result.decision.replaceAll('_',' ') : missing,
      c.error || missing
    ]);
    const comparisons=Object.entries(verified?.horizon_medians||{}).flatMap(([family,horizons])=>
      Object.entries(horizons).map(([hour,h])=>[title(family),hour+' h',num(h.candidate_mae_f,3),
        num(h.persistence_mae_f,3),count(h.development_days),count(h.calibration_days)]));
    const example=campaigns.filter(c=>c.convergence?.length>1)
      .sort((a,b)=>(b.latest?.at||0)-(a.latest?.at||0))[0];
    const convergence=example ? chart(example.convergence,[['best_f','Best fit objective (F)']],
      {time:false,join:true,integerAxis:true,valuePrecision:3,label:'Latest '+title(example.config.family)+' fold convergence'}) : '';
    replace('discovery-native-live',facts([
      ['Native protocol',live.protocol],['Pi CPU verified folds',verified?.completed_verified ?? missing],['Last desktop snapshot',when(live.at,true)],
      ['Completed folds',campaigns.filter(c=>c.state==='completed').length+' / '+campaigns.length],
      ['Evaluations',count(totals.evaluations)],['Model state updates',count(totals.state_updates)],
      ['Largest launch',count(totals.largest_launch)],['Adaptive next chunk',last ? count(last.next_chunk) : missing],
      ['Latest checkpoint rate',last ? count(Math.round(last.rate))+' eval/s' : missing],
      ['GPU workspace',last ? num(last.allocated_bytes/1048576,2)+' MiB' : missing],
      ['Desktop bridge',title(worker.state)],['Worker reason',worker.reason || missing],['GPU sample',gpu.at ? when(gpu.at,true) : missing],
      ['GPU utilization',unit(gpu.utilization_pct,'%')],['GPU power',unit(gpu.power_w,'W')],
      ['GPU VRAM',Number.isFinite(gpu.used_mib) ? count(gpu.used_mib)+' / '+count(gpu.total_mib)+' MiB' : missing],
      ['GPU temperature',Number.isFinite(gpu.temperature_c) ? num(32+gpu.temperature_c*1.8,1)+' F' : missing],
      ['Reused context checkpoints',count(totals.reused)+' / '+count(totals.checkpoints)],
      ['Max CPU parity delta',totals.checkpoints ? totals.max_cpu_disagreement_f.toExponential(2)+' F' : missing]])+
      convergence+table(['Family','Withheld fit day','State','Evaluations','Latest best objective (F)','Scientific status','Error'],rows)+
      table(['Family','Horizon','Median development MAE (F)','Persistence MAE (F)','Evaluation days','Calibration days'],comparisons)+
      '<p class="caption">Fold results use the sealed Level 1 development archive. Rates are from completed checkpoints. Prospective validation is separate.</p>');
  }else{
    replace('discovery-native-live',empty('No native research receipt has arrived from the desktop.'));
  }
  const native=data.native_validation;
  const parked=data.retention_probe;
  if(!native){
    replace('discovery-native',empty('No local native validation receipt has been published.'));
  }else{
    const rows=Object.entries(native.fits||{}).flatMap(([family,tr])=>tr.stages.map(s=>[
      title(family),count(s.evaluated),count(s.state_updates),unit((s.timing.kernel_s||0)*1000,'ms',2),
      unit((s.timing.upload_s||0)*1000,'ms',2),unit((s.timing.download_s||0)*1000,'ms',2),
      unit(s.stage_wall_s*1000,'ms',2),count(Math.round(s.candidate_per_second)),
      Number.isFinite(s.max_cpu_objective_difference_f)?s.max_cpu_objective_difference_f.toExponential(2):missing
    ]));
    const first=native.fits?.single,second=native.fits?.dual;
    let cumulative=0;
    const curve=(first?.stages||[]).map((point,i)=>{
      cumulative+=point.evaluated;
      return {at:cumulative,single:point.best_robust_so_far,dual:second?.stages[i]?.best_robust_so_far,
        label:count(cumulative)+' cumulative candidates per family'};
    });
    const comparison=Object.entries(native.fits||{}).flatMap(([family,x])=>Object.entries(x.retrospective||{}).map(([h,s])=>
      [title(family),h+' h',num(s.candidate?.mae_f,3),num(s.candidate?.rmse_f,3),
       num(s.candidate?.bias_actual_minus_prediction_f,3),num(s.persistence?.mae_f,3),
       num(s.interval_radius_f,2),count(s.development_days),count(s.calibration_days)]));
    replace('discovery-native',facts([['Execution device',native.device],['PTX target',native.ptx_target],['Measured run duration',unit(native.elapsed_s,'s',2)],
      ['Device workspace',mib(native.buffer_allocation_bytes)],['Resident dataset',count(native.resident_dataset_bytes)+' bytes'],
      ['Dataset fingerprint',native.archive_sha256.slice(0,16)],['Evidence category','Level 1 development'],
      ['Operating ceiling',unit(native.thermal_ceiling_c,'°C',0)]])+
      '<p class="caption">Local development GPU validation. CUDA event times can overlap across streams. Candidate coverage and state updates are computational counts.</p>'+
      chart(curve,[['single','Single-node training objective'],['dual','Two-node training objective']],{time:false,join:true,valuePrecision:3,integerAxis:true,
        label:'Best robust training objective by cumulative candidate evaluations'})+
      table(['Family','Candidates','State updates','CUDA events','Upload events','Download events','Stage wall','Candidates/s','CPU parity Δ°F'],rows)+
      table(['Family','Horizon','Development MAE °F','RMSE °F','Bias °F','Persistence MAE °F','Interval radius °F','Evaluation days','Calibration days'],comparison));
  }
  if(!parked){
    replace('discovery-retention',empty('No verified TITAN X retention receipt has been published.'));
    return;
  }
  const v=parked.verification;
  replace('discovery-retention',facts([['Objective',parked.question],['Execution device',v.device],
    ['Earlier fit days',parked.fit_days],['Internal evaluation days',parked.evaluation_days],
    ['Rates verified on Pi',v.verified_rates],['Window evaluations',count(parked.window_evaluations)],
    ['State updates',count(parked.state_updates)],['Best cooling rate',num(v.best_rate_per_hr,5)+'/h'],
    ['Near-optimal range',parked.within_point_one_f_rate_range.map(x=>num(x,4)).join(' to ')+' /h'],
    ['Dispatch + synchronize',unit(v.gpu_seconds*1000,'ms',3)],
    ['Desktop setup + compute',unit(v.desktop_setup_and_compute_seconds*1000,'ms',1)],
    ['Bridge round trip',unit(parked.bridge_roundtrip_seconds*1000,'ms',1)],
    ['Internal MAE vs persistence',num(parked.internal_replay.model.mae_f,3)+' vs '+num(parked.internal_replay.persistence.mae_f,3)+' °F']])+
    chart(parked.thermal_rate_profile.map(p=>({at:p.rate,mae:p.mae_f,label:num(p.rate,4)+' /h'})),
      [['mae','Fit MAE °F']],{time:false,join:true,label:'Parked cooldown objective over the rate grid',axisPrecision:3})+
    '<p class="caption">The rate range uses a 0.10 °F training-loss tolerance. It is an identifiability diagnostic, with no prospective confidence claim.</p>');
}

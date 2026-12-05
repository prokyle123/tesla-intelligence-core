'use strict';

(() => {
  const root=$('inference-theater');
  const cyan='#72f1e7', violet='#b8a1ff', gold='#ffd38b', pale='#e2defd', muted='#a2bed9';
  const dataCanvas=$('fabric-data'), motionCanvas=$('fabric-motion');
  let waveGeometry=null;
  const views={
    inference:['Tessie ingress','Particle inference','Forecast branches','Inspect forecast','#live-landscape'],
    futures:['Measured anchor','Predictive wavefield','Conditional futures','Inspect forecast','#live-landscape'],
    twin:['Measured pack','Reduced-order thermal twin','Modeled pack','Inspect thermal inputs','#live-twin-data'],
    posterior:['Issue-time sample','Weighted latent space','Posterior diagnostics','Inspect particle evolution','#particle-evolution'],
    compute:['Enrolled desktop','Compute channels','Recorded capacity','Inspect GPU history','#compute-center'],
    validation:['Issued forecasts','Observed outcomes','Forecast error','Inspect matched outcomes','#live-outcomes-message']
  };
  const stateLabels={
    active:'LIVE CUDA REPORTED ACTIVE', research:'RESEARCH ACTIVE', idle:'IDLE · RESULT RETAINED',
    waiting:'WAITING FOR DATA', queued:'WAITING FOR CUDA', stale:'STALE · RESULT RETAINED', leased:'INFERENCE LEASE ACTIVE'
  };
  const text=(id,value)=>{if($(id).textContent!==value)$(id).textContent=value;};
  const F=value=>fmt(value,1,' °F');
  const pretty=value=>typeof value==='string'?value.replaceAll('_',' '):'—';
  const cap=(n,a,b)=>Math.min(b,Math.max(a,n));
  let frame={}, view='inference', signal='waiting', reason='', prevIssue, prevRead, prevResearch;
  let seenFrame=false, pulseIn=-Infinity, pulseOut=-Infinity, pulseResearch=-Infinity, stageVisible=false, scheduled=0;
  let staticNext=0, heavyKey='', gpuKey, listKey='', seen=new Set(), budget=1, expensiveFrames=0;
  const horizon=()=>Number($('theater-horizon').value);
  const liveNow=()=>Number.isFinite(frame.packet?.server_at)?
      frame.packet.server_at+(performance.now()-frame.received)/1000:Date.now()/1000;
  const age=(at,now=liveNow())=>Number.isFinite(at)?Math.max(0,now-at):Infinity;
  const ageText=at=>age(at)<120?fmt(age(at),0,' s'):Number.isFinite(at)?fmt(age(at)/60,0,' min'):'—';
  const forecast=()=>frame.packet?.forecast;
  const measured=()=>frame.packet?.status?.quality;
  const gpuSample=()=>snapshot.desktop?.hardware?.latest;
  const atFrame=t=>frame.visual?.frames?.[String(t)]||frame.visual?.frames?.[t+'.0'];

  function readoutList(id,rows,grouped=false) {
    const target=$(id), key=JSON.stringify(rows);
    if(target.dataset.values===key) return;
    target.dataset.values=key;
    target.replaceChildren(...rows.flatMap(([name,value])=>{
      const dt=document.createElement('dt'), dd=document.createElement('dd');
      dt.textContent=name;dd.textContent=value??'—';
      if(grouped) {const div=document.createElement('div');div.append(dt,dd);return [div];}
      return [dt,dd];
    }));
  }

  function resolveState() {
    const s=frame.packet?.status, f=forecast(), q=measured(), sw=s?.worker;
    const d=snapshot.desktop||{}, worker=d.worker||{};
    const workerFresh=!offline&&!snapshot.stale&&isAge(worker.at,liveNow(),43);
    const linkKnown=Number.isFinite(s?.checked_at);
    if(frame.requestFailed||s?.transport_error||(linkKnown&&age(s.checked_at)>42)||q?.observed_state==='stale'||age(q?.at)>600&&Number.isFinite(q?.at))
      return ['stale',s?.quality?.reason || 'The feed is stale or disconnected. Retained forecasts keep their original issue time.'];
    if(workerFresh&&d.inference_lease===true)
      return ['leased','The enrolled inference lease holds the GPU slot.'];
    if(sw?.phase==='running'&&age(sw.touched)<18)
      return ['active','The latest desktop status reports a CUDA forecast in progress.'];
    if(!s?.capable) return ['waiting',s?'The desktop has not advertised live forecast support.':'Waiting for the Pi forecast feed.'];
    if(q?.qualified&&(sw?.phase==='queued'||sw?.phase==='waiting'||q.at>(f?.issue||0)))
      return ['queued',sw?.reason||'A qualified Tessie reading is awaiting CUDA publication.'];
    if(workerFresh&&worker.state==='active'&&worker.reason!=='Live experimental forecast')
      return ['research',worker.reason||'The desktop reports a research experiment in progress.'];
    if(q?.reason) return ['waiting',q.reason];
    return f?['idle',workerFresh&&worker.state==='idle'&&worker.reason?
      worker.reason:'Latest issue retained. Waiting for a newer qualified observation.']:['waiting','Awaiting the first qualified CUDA issue.'];
  }

  function noteEvents() {
    const packet=frame.packet||{}, q=measured(), f=forecast(), s=packet.status;
    const events=[];
    if(q?.qualified) events.push({at:q.at,title:'Qualified Tessie observation',kind:'live'});
    if(s?.worker?.phase==='queued')events.push({at:s.worker.touched,title:'Forecast queued',kind:'live'});
    if(f) {
      events.push({at:f.published_at,title:'Forecast published',kind:'live'});
      if(f.assimilation_updates>0)events.push({at:f.issue,title:f.initialization?'New posterior initialized':'Posterior resumed',kind:'live'});
      if(f.scenarios?.charge_interruption)events.push({at:f.published_at,title:'Interruption scenario published',kind:'live'});
    }
    for(const o of (packet.resolved||[]).slice(0,2)) events.push({at:o.at,title:`Measured +${o.hour} h outcome`,kind:'validation'});
    if(s?.linked_at) events.push({at:s.linked_at,title:'Live worker sync',kind:'live'});
    const labEvents=snapshot.desktop?.events||[];
    for(const e of labEvents.filter(r=>!r.kind?.includes('CUDA experimental forecast')).slice(0,4))
      events.push({at:e.at,title:e.kind,kind:'research'});
    const items=events.filter(e=>Number.isFinite(e.at)).sort((a,b)=>b.at-a.at).slice(0,10);
    const key=JSON.stringify(items);
    if(key===listKey) return;
    listKey=key;
    const next=new Set();
    const nodes=items.map(item=>{
      const id=`${item.title}/${item.at}`, el=document.createElement('li'), t=document.createElement('time');
      el.dataset.kind=item.kind;
      if(seen.size&&!seen.has(id))el.classList.add('fabric-arrived');
      next.add(id);
      t.dateTime=new Date(item.at*1000).toISOString();t.textContent=clock(item.at);
      el.append(t,document.createTextNode(item.title));
      return el;
    });
    $('fabric-events').replaceChildren(...nodes);
    seen=next;
  }

  function updateUI() {
    const previous=signal;
    [signal,reason]=resolveState();
    root.dataset.state=signal;
    text('theater-status',signal==='stale'&&!forecast()?'FEED STALE':stateLabels[signal]);
    text('fabric-reason',reason);
    text('deck-live-state',signal==='stale'?'Feed stale':stateLabels[signal]);
    const f=forecast(), h=horizon(), q=measured(), pred=f?.forecast?.[h], sample=gpuSample(), g=sample?.gpu;
    text('deck-live-issue',f?`Issue ${clock(f.issue)}`:'Issue pending');
    const validGPU=!!g&&!offline&&!snapshot.stale&&age(sample.at)<46;
    const research=snapshot.desktop?.particle, worker=snapshot.desktop?.worker;
    const now=liveNow(), lastOutcome=frame.packet?.resolved?.[0];
    const [left,center,right,link,href]=views[view];
    text('fabric-left',left);text('fabric-center',center);text('fabric-right',right);
    text('fabric-inspect',link);$('fabric-inspect').href=href;
    const legends={
      inference:'Glowing mesh is a schematic. Cyan · measured. Gold · experimental mean. Violet · predictive uncertainty. Green dashes · charge interruption.',
      futures:'Violet · density and 50 / 80 / 95% bands. Teal dashes · charge interruption. Pale marker · production on the same anchor.',
      twin:'Conceptual uniform pack. Heat arrows use issue-time inferred terms. Surface color shows the selected modeled temperature.',
      posterior:'Dots are sampled inferred states. Brightness follows normalized weight. Cooling coefficient × pack temperature.',
      compute:'Curves use timestamped whole-device samples. Research and inference state come from the worker and lease.',
      validation:'Cyan · measured. Gold · issued particle median. Purple · 95% interval. Each pair is a retained resolved target.'
    };
    text('fabric-legend',legends[view]);
    const commonIn=[['Latest Tessie pack',F(q?.measured_f)],['Sample',stamp(q?.at)],['Condition',pretty(q?.observed_state)]];
    const production=frame.packet?.production?.[h], interruption=f?.scenarios?.charge_interruption?.[h];
    const commonOut=[[`+${h} h experimental mean`,F(pred?.mean)],
      ['95% interval',pred?`${F(pred.q[0])} to ${F(pred.q[6])}`:'Awaiting CUDA result'],
      ['Production · same anchor',production?F(production.mean):'Unavailable']];
    let ingress=commonIn, output=commonOut;
    if(view==='futures')output=[...commonOut,['Charge interruption',F(interruption?.mean)]];
    if(view==='twin') {
      const step=Number($('theater-time').value)/4, selected=atFrame(step), sensor=f?.sensors;
      ingress=[['Issue pack',F(f?.measured_f??q?.measured_f)],['Ambient',F(f?.ambient_f)],
        ['Module min / max',`${F(sensor?.module_min_f)} / ${F(sensor?.module_max_f)}`]];
      output=[['Expected pack',F(selected?.mean)],['95% interval',selected?`${F(selected.q[0])} to ${F(selected.q[6])}`:'—'],
        ['Frozen charge input',fmt(f?.power_kw,2,' kW')]];
      text('theater-twin-time',step===0?'Issue':`+${step} h`);
    }
    if(view==='posterior') {
      ingress=[['Particle population',integer(f?.population)],['Sampled states',integer(frame.visual?.state?.length)]];
      output=[['Effective sample size',integer(f?.diagnostics?.ess)],['Resampling count',integer(f?.diagnostics?.resampling)],
        ['Assimilation updates',integer(f?.assimilation_updates)]];
    }
    if(view==='compute') {
      ingress=[['Research worker',$('worker').textContent],['Active objective',isAge(worker?.at,now,43)&&worker?.state==='active'?worker.reason:'—'],
        ['Queue depth',research?.counts?integer(research.counts.queued??0):'—']];
      output=[['GPU device load',validGPU?fmt(g.utilization_pct,0,'%'):'—'],
        ['Device memory',validGPU?`${integer(g.used_mib)} / ${integer(g.total_mib)} MiB`:'—'],
        ['Latest forecast throughput',fmt(f?.execution?.updates_per_second,0,' updates/s')]];
    }
    if(view==='validation') {
      ingress=[['Resolved targets shown',integer(frame.packet?.resolved?.length)],['Last measurement',stamp(lastOutcome?.at)]];
      output=[['Latest signed residual',F(lastOutcome?.temperature-lastOutcome?.particle)],
        ['Latest target coverage',lastOutcome?lastOutcome.temperature>=lastOutcome.interval95[0]&&lastOutcome.temperature<=lastOutcome.interval95[1]?'Inside 95%':'Outside 95%':'Pending']];
    }
    readoutList('fabric-ingress',ingress);
    readoutList('fabric-output',output);
    readoutList('fabric-meta',[
      ['Tessie age',ageText(q?.at)],['Latest inference issue',stamp(f?.issue)],
      ['Particle count',integer(f?.population)],['Forecast backend',f?.execution?.backend||'Awaiting issue'],
      ['GPU state',$('gpu-state').textContent],['Research queue',research?.counts?integer(research.counts.queued??0):'—'],
      ['Live sync age',ageText(frame.packet?.status?.linked_at)]
    ],true);
    $('theater-horizon-label').hidden=!['inference','futures'].includes(view);
    $('theater-scenario-label').hidden=view!=='futures'||!interruption;
    $('theater-twin-controls').hidden=view!=='twin';
    text('fabric-gpu-number',validGPU?fmt(g.utilization_pct,0,'%'):sample?'STALE':'—');
    const key=`${sample?.at}/${validGPU}`;
    if(gpuKey!==key){gpuKey=key;drawGPU();}
    noteEvents();
    if(previous!==signal)drawStatic();
    startMotion();
  }

  function drawGPU() {
    const {ctx,w,h}=surface('fabric-gpu-trace'), trace=snapshot.desktop?.hardware?.traces||[];
    const last=trace.at(-1)?.[0], rows=trace.filter(r=>last-r[0]<=180);
    line(ctx,[[0,h-3],[w,h-3]],'#315171');
    let previous;
    for(const row of rows){
      if(!Number.isFinite(row[1])) {previous=null;continue;}
      const point=[(180-(last-row[0]))/180*(w-4)+2,h-3-cap(row[1],0,100)/100*(h-6)];
      if(previous&&row[0]-previous.at<=40)line(ctx,[previous.point,point],'#68dfda',1.25);
      previous={at:row[0],point};
    }
    if(previous)marker(ctx,...previous.point,cyan,2);
  }

  function backdrop(ctx,w,h) {
    const gradient=ctx.createRadialGradient(w*.405,h*.48,8,w*.405,h*.48,w*.67);
    gradient.addColorStop(0,'#1b30635a');gradient.addColorStop(.50,'#0c1f4255');gradient.addColorStop(1,'#050915c9');
    ctx.fillStyle=gradient;ctx.fillRect(0,0,w,h);
    const dx=w<550?19:23,dy=22;
    ctx.beginPath();
    for(let y=57;y<h-30;y+=dy)for(let x=12;x<w;x+=dx){
      const a=((x*13+y*7)%31)/31;
      ctx.rect(x,y,a>.8?1.75:1,1);
    }
    ctx.fillStyle='#6791bd4c';ctx.fill();
    ctx.beginPath();
    for(let x=17;x<w;x+=dx*4){ctx.moveTo(x,53);ctx.lineTo(x,h-37);}
    for(let y=53;y<h-35;y+=dy*3){ctx.moveTo(0,y);ctx.lineTo(w,y);}
    ctx.strokeStyle='#426a9b2e';ctx.stroke();
  }

  function fieldLayout(w,h) {
    const issue=w*(view==='futures'?.21:.39);
    return {issue,mid:h*.52,start:w*.045,end:w*.934,top:h*.25,bottom:h*.78};
  }
  function guide(ctx,w,h) {
    const l=fieldLayout(w,h);
    ctx.setLineDash([2,7]);
    line(ctx,[[l.start,l.mid],[l.end,l.mid]],'#81a9cc59');
    ctx.setLineDash([]);
    const y=l.mid,z=l.issue;
    line(ctx,[[z,l.top-6],[z,l.bottom+35]],'#6ee5f375');
    label(ctx,'ISSUE BOUNDARY',z,l.bottom+49,cyan,'center');
    if(!forecast()) label(ctx,'AWAITING A CUDA ISSUE',l.end,l.mid+30,muted,'right');
  }

  function waves(ctx,w,h) {
    waveGeometry=null;
    guide(ctx,w,h);
    const f=forecast(), visual=frame.visual, H=horizon();
    if(!f||!visual) return;
    const rows=Object.entries(visual.frames).map(([t,p])=>[Number(t),p]).filter(([t])=>t<=H)
      .sort(([a],[b])=>a-b);
    if(rows.length<2)return;
    const l=fieldLayout(w,h), obs=visual.observations||[], reference=obs.at(-1)?.[0]||f.issue;
    const alt=$('theater-scenario').value==='off'?null:f.scenarios?.charge_interruption;
    const prod=frame.packet?.production?.[H];
    const bounds=[...rows.flatMap(([,p])=>[p.q[0],p.q[6]]),...obs.map(o=>o[1])];
    if(Number.isFinite(prod?.mean))bounds.push(prod.mean);
    if(alt)bounds.push(...Object.entries(alt).filter(([t])=>+t<=H).map(([,p])=>p.mean));
    const min=Math.min(...bounds)-1, max=Math.max(...bounds)+1;
    const targetOffset=prod?(prod.target_at-f.issue)/3600:0, end=Math.max(H,targetOffset);
    const x=t=>l.issue+(l.end-l.issue)*t/end;
    const y=t=>l.bottom-(t-min)/(max-min)*(l.bottom-l.top);
    const dt=Math.max(1,reference-(obs[0]?.[0]||reference));
    const ingress=obs.map(o=>[l.issue+(l.issue-l.start)*(o[0]-reference)/dt,y(o[1])]);
    const haze=ctx.createLinearGradient(l.issue,0,l.end,0);
    haze.addColorStop(0,'#285c8429');haze.addColorStop(.45,'#6262db55');haze.addColorStop(1,'#8c53e038');
    ctx.save();ctx.beginPath();ctx.rect(l.issue,l.top-6,l.end-l.issue+8,l.bottom-l.top+17);ctx.clip();
    const peak=Math.max(.001,...rows.flatMap(([,p])=>p.density.mass.map(m=>m*p.density.mass.length/(p.density.hi-p.density.lo))));
    for(let i=0;i<rows.length;i++){
      const [t,p]=rows[i], d=p.density, step=(d.hi-d.lo)/d.mass.length;
      const from=i?x((rows[i-1][0]+t)/2):x(t), to=rows[i+1]?x((rows[i+1][0]+t)/2):x(t);
      d.mass.forEach((mass,j)=>{
        if(mass<=0)return;
        ctx.fillStyle=`hsla(${191+t/H*77},93%,63%,${.77*Math.sqrt(mass/step/peak)})`;
        ctx.fillRect(from,y(d.lo+(j+1)*step),to-from+.6,y(d.lo+j*step)-y(d.lo+(j+1)*step)+.5);
      });
    }
    for(const [a,b,c] of [[0,6,haze],[1,5,'#8d78ee33'],[2,4,'#cb9df253']]){
      const low=rows.map(([t,p])=>[x(t),y(p.q[a])]),high=rows.map(([t,p])=>[x(t),y(p.q[b])]);
      polygon(ctx,[...low,...high.slice().reverse()],c);line(ctx,low,'#a3a1fe79');line(ctx,high,'#a3a1fe79');
    }
    ctx.beginPath();
    const maxPaths=w>=760?240:105, stride=Math.max(1,Math.ceil(visual.paths.length/maxPaths));
    for(let j=0;j<visual.paths.length;j+=stride)visual.paths[j].slice(0,rows.length).forEach((temp,i)=>{
      if(i)ctx.lineTo(x(i*visual.path_step_hours),y(temp));else ctx.moveTo(x(0),y(temp));
    });
    ctx.lineWidth=.6;ctx.strokeStyle='#95d7ff23';ctx.stroke();
    const mean=rows.map(([t,p])=>[x(t),y(p.mean)]);
    waveGeometry={issue:f.issue,mean,horizon:H};
    ctx.shadowColor='#ffb156';ctx.shadowBlur=11;line(ctx,mean,gold,2.05);ctx.shadowBlur=0;
    if(alt){
      const route=Object.entries(alt).filter(([t])=>+t<=H).sort(([a],[b])=>a-b).map(([t,p])=>[x(+t),y(p.mean)]);
      ctx.setLineDash([5,5]);line(ctx,[mean[0],...route],'#75ffc2be',1.65);ctx.setLineDash([]);
      route.forEach(([a,b])=>marker(ctx,a,b,'#75ffc2',2.6));
    }
    ctx.restore();
    line(ctx,ingress,cyan,1.5);
    ingress.forEach(([a,b])=>{marker(ctx,a,b,'#72f1e750',4.3);marker(ctx,a,b,cyan,1.85);});
    if(prod&&Number.isFinite(prod.mean)){
      const a=x(targetOffset),b=y(prod.mean);
      marker(ctx,a,b,pale,5);
      label(ctx,'PROD '+F(prod.mean),a-6,b+19,pale,'right');
    }
    for(const t of [1,3,6].filter(t=>t<=H)){
      const fhat=f.forecast?.[t];if(!fhat)continue;
      const a=x(t),b=y(fhat.mean);
      const radius=cap((y(fhat.q[0])-y(fhat.q[6]))*.19,6,26);
      ctx.beginPath();ctx.ellipse(a,b,5+radius*.28,radius,0,0,Math.PI*2);ctx.strokeStyle='#bc9dff9b';ctx.stroke();
      marker(ctx,a,b,'#ffd38b60',7);marker(ctx,a,b,gold,3);
      if(w>560||t===H)label(ctx,`+${t} h · ${F(fhat.mean)}`,a-6,b-11,gold,'right');
      line(ctx,[[a,l.bottom+5],[a,l.bottom+23]],'#6d86b088');
      label(ctx,'+'+t+' h',a,l.bottom+40,muted,'center');
    }
    if(alt&&view==='futures')label(ctx,'DASHED · CONDITIONAL CHARGE INTERRUPTION',l.end,l.bottom+58,'#87f9c1','right');
  }

  function thermalTwin(ctx,w,h) {
    const f=forecast(), chosen=atFrame(Number($('theater-time').value)/4);
    const cx=w*.5, cy=h*.54, size=Math.min(w*.58,h*1.36), depth=13;
    const mk=(a,b,z)=>[cx+size*(a-b),cy+size*(a+b)*.39-z];
    const corners=[[-.48,-.24],[.48,-.24],[.48,.24],[-.48,.24]];
    const top=corners.map(([a,b])=>mk(a,b,depth)), base=corners.map(([a,b])=>mk(a,b,-depth));
    const warm=chosen&&chosen.mean>=f?.measured_f;
    const color=warm?'#ffad78':'#68e5ff';
    const fill=ctx.createLinearGradient(cx-size*.4,0,cx+size*.4,0);
    fill.addColorStop(0,'#133553');fill.addColorStop(.52,warm?'#573552':'#1e617b');fill.addColorStop(1,'#202653');
    const thermalEnvelope=corners.map(([a,b])=>mk(a*1.12,b*1.12,depth+12));
    if(chosen) {
      polygon(ctx,thermalEnvelope,color+'21');
      line(ctx,[...thermalEnvelope,thermalEnvelope[0]],color+'7a');
    }
    polygon(ctx,[top[1],base[1],base[2],top[2]],'#1e2945');
    polygon(ctx,[top[2],base[2],base[3],top[3]],'#122740');
    polygon(ctx,top,fill);
    ctx.shadowColor=color;ctx.shadowBlur=12;line(ctx,[...top,top[0]],color,2);ctx.shadowBlur=0;
    for(let i=0;i<=12;i++){
      const a=-.44+i*.073;
      line(ctx,[mk(a,-.24,depth),mk(a,.24,depth)],color+'70');
    }
    for(let i=0;i<=5;i++){
      const b=-.20+i*.08;
      line(ctx,[mk(-.48,b,depth),mk(.48,b,depth)],'#6996c55a');
    }
    label(ctx,chosen?F(chosen.mean):'MODELED TEMPERATURE UNAVAILABLE',cx,cy-3,'#f0f6ff','center');
    label(ctx,'CONCEPTUAL UNIFORM PACK',cx,cy+size*.33,muted,'center');
    const heat=f?.diagnostics?.heat?.mean*f?.power_kw, loss=f?.diagnostics?.retention?.mean*(f?.measured_f-f?.ambient_f);
    const arrow=(from,to,tone,title)=>{
      for(const offset of [-4,0,4]){
        const path=[[from[0],from[1]+offset],[(from[0]+to[0])*.5,from[1]+offset+14],[to[0],to[1]+offset]];
        line(ctx,path,tone+ (offset?'55':'cc'),offset?1:2);
      }
      const angle=Math.atan2(to[1]-from[1],to[0]-from[0]);
      polygon(ctx,[to,[to[0]-11*Math.cos(angle-.4),to[1]-11*Math.sin(angle-.4)],[to[0]-11*Math.cos(angle+.4),to[1]-11*Math.sin(angle+.4)]],tone);
      const a=Math.min(from[0],to[0]), b=Math.max(from[0],to[0]);
      label(ctx,title,(a+b)/2,Math.min(from[1],to[1])-9,tone,'center');
    };
    if(heat>.005)arrow([w*.04,cy-size*.18],[cx-size*.34,cy-size*.11],gold,`CHARGE ${fmt(heat,2,' °F/h')}`);
    if(Math.abs(loss)>.005){
      const inside=[cx+size*.22,cy+size*.23], outside=[w*.96,cy+size*.32];
      arrow(...(loss>0?[inside,outside]:[outside,inside]),cyan,`ENVIRONMENT ${fmt(loss,2,' °F/h')}`);
    }
  }

  function posterior(ctx,w,h) {
    const sample=frame.visual?.state||[];
    if(!sample.length){label(ctx,'Waiting for an issue-time posterior',w*.5,h*.55,muted,'center');return;}
    const temp=sample.map(r=>r[0]), lo=Math.min(...temp), hi=Math.max(lo+1,...temp);
    const max=Math.max(.000000001,...sample.map(r=>r[3]));
    const x=k=>w*.15+(k-.015)/.285*w*.72, y=T=>h*.76-(T-lo)/(hi-lo)*h*.46;
    for(let i=0;i<=6;i++){
      const k=.015+i*.285/6,t=lo+(hi-lo)*i/6;
      line(ctx,[[x(k),h*.29],[x(k),h*.77]],'#4c6a915d');
      line(ctx,[[w*.15,y(t)],[w*.87,y(t)]],'#4c6a915d');
      label(ctx,fmt(k,2),x(k),h*.80,muted,'center');
      label(ctx,fmt(t,1,'°'),w*.145,y(t)+3,muted,'right');
    }
    for(const [t,k,heat,weight,mass] of sample) {
      const strength=cap(Math.sqrt(weight/max),0,1), hue=182+cap(heat/5,0,1)*89, radius=1.35+Math.sqrt(mass)*7;
      marker(ctx,x(k),y(t),`hsla(${hue},95%,62%,${strength*.17})`,radius*3.4);
      marker(ctx,x(k),y(t),`hsla(${hue},94%,69%,${.26+.70*strength})`,radius);
    }
    label(ctx,'COOLING COEFFICIENT · h⁻¹',w*.5,h*.87,muted,'center');
  }

  function compute(ctx,w,h) {
    const rows=snapshot.desktop?.hardware?.traces||[], g=gpuSample()?.gpu||{};
    const end=rows.at(-1)?.[0], start=Math.max(end-900,rows[0]?.[0]||0);
    const chan=[
      ['UTILIZATION',1,100,v=>fmt(v,0,'%'),cyan],
      ['VRAM USED',2,g.total_mib,v=>fmt(v,0,' MiB'),violet],
      ['TEMPERATURE',4,100,v=>F(Number.isFinite(v)?v*1.8+32:NaN),gold],
      ['BOARD POWER',5,g.power_limit_w,v=>fmt(v,1,' W'),'#86baff'],
      ['CORE CLOCK',6,null,v=>fmt(v,0,' MHz'),'#ef9fe7']
    ];
    if(!rows.length){label(ctx,'Awaiting sampled desktop hardware',w*.5,h*.55,muted,'center');return;}
    const x=t=>w*.19+(t-start)/Math.max(15,end-start)*w*.70;
    const height=h*.105;
    chan.forEach(([name,index,dmax,format,color],i)=>{
      const values=rows.filter(r=>r[0]>=start&&Number.isFinite(r[index]));
      const max=Math.max(dmax||1,...values.map(r=>r[index]));
      const bottom=h*.33+height*i+height*.48;
      const y=v=>bottom-v/max*height*.66;
      ctx.fillStyle='#14335477';ctx.fillRect(w*.19,bottom-height*.68,w*.7,height*.7);
      label(ctx,w>550?name:name.split(' ')[0],w*.18,bottom-height*.28,color,'right');
      label(ctx,format(rows.at(-1)[index]),w*.89,bottom-5,pale,'right');
      for(let j=0;j<=7;j++){
        const a=w*.19+w*.70*j/7;line(ctx,[[a,bottom-height*.68],[a,bottom]],'#577ea21f');
      }
      let prev;
      for(const row of values){
        const here=[x(row[0]),y(row[index])];
        if(prev&&row[0]-prev.at<=40){
          polygon(ctx,[prev.here,here,[here[0],bottom],[prev.here[0],bottom]],color+'30');
          line(ctx,[prev.here,here],color,1.35);
        }
        prev={at:row[0],here};
      }
      if(prev)marker(ctx,...prev.here,color,2.9);
    });
    label(ctx,`${clock(start)}  →  ${clock(end)}   ·   WHOLE-DEVICE SAMPLES`,w*.19,h*.88,muted);
  }

  function validate(ctx,w,h) {
    const rows=[...(frame.packet?.resolved||[])].reverse(), begin=w*.13,end=w*.91;
    if(!rows.length){label(ctx,'Awaiting measured outcomes for retained forecast issues',w*.5,h*.55,muted,'center');return;}
    const temps=rows.flatMap(r=>[r.temperature,r.particle,...r.interval95]);
    const min=Math.min(...temps)-1,max=Math.max(...temps)+1;
    const x=i=>begin+(end-begin)*(i+.5)/rows.length, y=t=>h*.78-(t-min)/(max-min)*h*.46;
    for(let i=0;i<=5;i++){
      const t=min+(max-min)*i/5;line(ctx,[[begin,y(t)],[end,y(t)]],'#49678567');label(ctx,F(t),begin-5,y(t)+4,muted,'right');
    }
    rows.forEach((r,i)=>{
      const a=x(i), cold=y(r.interval95[0]), warm=y(r.interval95[1]);
      line(ctx,[[a,cold],[a,warm]],'#b29bff91',3);
      line(ctx,[[a-4,cold],[a+4,cold]],violet);line(ctx,[[a-4,warm],[a+4,warm]],violet);
      marker(ctx,a,y(r.particle),gold,3.6);marker(ctx,a+5,y(r.temperature),cyan,3.5);
      if(i%Math.ceil(rows.length/(w<560?4:7))===0)label(ctx,'+'+r.hour+'h',a,h*.83,muted,'center');
    });
    label(ctx,'RESOLVED TARGETS · ORDERED BY MEASUREMENT TIME',w*.5,h*.89,muted,'center');
  }

  function drawStatic() {
    if(staticNext||!stageVisible||document.hidden)return;
    staticNext=requestAnimationFrame(()=>{
      staticNext=0;
      const {ctx,w,h}=surface('fabric-data');
      if(!w||!h)return;
      backdrop(ctx,w,h);
      if(view==='inference'||view==='futures')waves(ctx,w,h);
      else if(view==='twin')thermalTwin(ctx,w,h);
      else if(view==='posterior')posterior(ctx,w,h);
      else if(view==='compute')compute(ctx,w,h);
      else validate(ctx,w,h);
    });
  }

  function drawMesh(ctx,w,h,t,active) {
    const l=fieldLayout(w,h), focusX=view==='futures'?l.issue:w<580?w*.42:l.issue;
    const focusY=h*.52, radius=Math.min(w*.22,h*.37)*(view==='futures'?.58:1);
    const baseTone=signal==='research'?'#b898ff':signal==='leased'?'#e7a6f9':signal==='stale'?'#8498b4':'#71f5ee';
    const compass=ctx.createRadialGradient(focusX,focusY,radius*.08,focusX,focusY,radius*1.40);
    compass.addColorStop(0,baseTone+(active?'11':'0c'));
    compass.addColorStop(.43,'#5554ef'+(active?'57':'28'));
    compass.addColorStop(.70,'#2464b7'+(active?'41':'25'));
    compass.addColorStop(1,'#16396a00');
    ctx.fillStyle=compass;ctx.fillRect(focusX-radius*1.4,focusY-radius*1.4,radius*2.8,radius*2.8);
    const sample=gpuSample();
    const measuredLoad=active&&age(sample?.at)<46?cap((sample?.gpu?.utilization_pct||0)/100,0,1):0;
    const circles=active&&budget>.75?8+Math.round(measuredLoad*3):7;
    const segments=budget>.75?34:24;
    const proj=(ring,j)=>{
      const a=2*Math.PI*j/segments+t*.13, b=2*Math.PI*ring/circles+t*.09;
      const breathing=(active?.06:.019)*Math.sin(a*3-t*.87+b);
      const r=(.70+(.27+breathing)*Math.cos(b))*radius;
      const X=Math.cos(a)*r,Y=Math.sin(a)*r,Z=Math.sin(b)*radius*.42;
      const z=Y*.63+Z*.64, px=focusX+X+(Z*.30),py=focusY+Y*.55-Z*.64;
      return [px,py,z];
    };
    const map=Array.from({length:circles},(_,j)=>Array.from({length:segments},(_,i)=>proj(j,i)));
    for(let layer=0;layer<2;layer++){
      ctx.beginPath();
      for(let j=0;j<circles;j++)for(let i=0;i<segments;i++){
        const p=map[j][i];if((p[2]>0)!==!!layer)continue;
        const a=map[j][(i+1)%segments], b=map[(j+1)%circles][i];
        ctx.moveTo(p[0],p[1]);ctx.lineTo(a[0],a[1]);
        if(i%2===0){ctx.moveTo(p[0],p[1]);ctx.lineTo(b[0],b[1]);}
      }
      ctx.strokeStyle=layer?(active?baseTone+'86':baseTone+'52'):'#927dff34';ctx.lineWidth=layer?.7:.52;ctx.stroke();
    }
    for(let layer=0;layer<3;layer++){
      const tint=[ '#9e89fd88','#69dcfe99',active?'#bdfff0':'#a7deecce'][layer];
      ctx.beginPath();
      for(let j=0;j<circles;j++)for(let i=0;i<segments;i++){
        const p=map[j][i], z=p[2]/radius;
        if((z>0.28?2:z>0?1:0)!==layer)continue;
        const a=(active?1.12:.86)+layer*.29;
        ctx.moveTo(p[0]+a,p[1]);ctx.arc(p[0],p[1],a,0,Math.PI*2);
      }
      ctx.fillStyle=tint;ctx.fill();
    }
    // Radial guides are a schematic carrier. Directional pulses require a new source record.
    for(let i=0;i<4;i++){
      const r=radius*(.82+i*.15);
      ctx.beginPath();ctx.ellipse(focusX,focusY,r,r*.37,-.09,0,Math.PI*2);
      ctx.strokeStyle=i===3?'#a7bef563':'#7c93c944';ctx.lineWidth=.7;ctx.stroke();
    }
    label(ctx,signal==='queued'?'QUEUED':signal==='active'?'CUDA':signal==='research'?'RESEARCH':signal==='leased'?'LEASED':'POSTERIOR',
      focusX,focusY+4,baseTone,'center');
    if(reduced.matches||signal==='stale'||view!=='inference'&&view!=='futures')return;
    const fade=(stamp,duration)=>cap((performance.now()-stamp)/duration,0,1);
    const a=fade(pulseIn,1800), b=fade(pulseOut,2400), c=fade(pulseResearch,2100);
    const radiate=(p,color)=>{
      if(p>=1)return;
      ctx.beginPath();ctx.ellipse(focusX,focusY,radius*(.32+1.24*p),radius*(.21+.66*p),0,0,Math.PI*2);
      ctx.strokeStyle=color+Math.floor((1-p)*185).toString(16).padStart(2,'0');ctx.lineWidth=1.75;ctx.stroke();
    };
    if(a<1){
      marker(ctx,l.start+(focusX-l.start)*a,l.mid,cyan,3.3);
      radiate(a,'#7aefe8');
    }
    if(b<1){
      radiate(b,'#e7aeff');
      if(waveGeometry?.issue===forecast()?.issue&&waveGeometry.horizon===horizon()){
        const points=waveGeometry.mean, position=b*(points.length-1), index=Math.floor(position);
        const a=points[index], next=points[Math.min(index+1,points.length-1)], fraction=position-index;
        const location=[a[0]+(next[0]-a[0])*fraction,a[1]+(next[1]-a[1])*fraction];
        marker(ctx,...location,'#ffcb8a78',7);
        marker(ctx,...location,gold,3.2);
      }
    }
    if(c<1)radiate(c,'#ba9aff');
  }

  function drawMotion() {
    scheduled=0;
    if(!stageVisible||document.hidden)return;
    const start=performance.now(), calm=reduced.matches;
    const w=motionCanvas.clientWidth,h=motionCanvas.clientHeight;
    if(!w||!h)return;
    const dpr=Math.min(navigator.hardwareConcurrency<=4?1:1.36,devicePixelRatio||1), px=Math.round(w*dpr),py=Math.round(h*dpr);
    if(motionCanvas.width!==px||motionCanvas.height!==py){motionCanvas.width=px;motionCanvas.height=py;}
    const ctx=motionCanvas.getContext('2d');
    ctx.setTransform(dpr,0,0,dpr,0,0);ctx.clearRect(0,0,w,h);
    const active=signal==='active'||signal==='research', core=view==='inference'||view==='futures';
    const ripple=start-Math.max(pulseIn,pulseOut,pulseResearch)<2440;
    if(core) {
      const phase=calm?0:start*(active?.0016:.00066);
      drawMesh(ctx,w,h,phase,active);
    } else if(!calm&&ripple&&['twin','posterior'].includes(view)&&start-pulseOut<2200){
      const p=(start-pulseOut)/2200;
      ctx.beginPath();ctx.ellipse(w*.5,h*.53,w*(.12+.32*p),h*(.11+.24*p),0,0,Math.PI*2);
      ctx.strokeStyle=`rgba(132,237,255,${(1-p)*.48})`;ctx.lineWidth=1.2;ctx.stroke();
    }
    if(!calm&&core&&signal!=='stale') {
      const q=active?27:10;
      for(let i=0;i<q;i++){
        const x=(i*137+19)%w, b=(i*61+49)%Math.max(40,h-118)+75;
        const n=.5+.5*Math.sin(start*(active?.003:.001)+i*3.1);
        const size=1+n*.65;
        ctx.fillStyle=`rgba(127,212,255,${n*(active?.34:.14)})`;ctx.fillRect(x,b,size,size);
      }
    }
    const spent=performance.now()-start;
    if(spent>12)expensiveFrames++;else expensiveFrames=Math.max(0,expensiveFrames-1);
    if(expensiveFrames>=3)budget=.65;
    if((core&&signal!=='stale'||ripple)&&!calm)
      scheduled=setTimeout(drawMotion,active?(budget>.75?33:53):ripple?50:165);
  }

  function startMotion() {
    if(!scheduled&&stageVisible&&!document.hidden)drawMotion();
  }

  function changedLayout() {
    if(!stageVisible)return;
    drawStatic();startMotion();drawGPU();
  }

  document.addEventListener('lab:live-frame',event=>{
    frame=event.detail;
    const issue=forecast()?.issue, read=measured()?.qualified?measured().at:undefined;
    if(seenFrame&&Number.isFinite(read)&&(!Number.isFinite(prevRead)||read>prevRead))pulseIn=performance.now();
    if(seenFrame&&Number.isFinite(issue)&&(!Number.isFinite(prevIssue)||issue>prevIssue))pulseOut=performance.now();
    seenFrame=true;
    if(Number.isFinite(read))prevRead=read;
    if(Number.isFinite(issue))prevIssue=issue;
    const key=`${issue}/${!!frame.visual}/${frame.packet?.resolved?.[0]?.at}/${frame.packet?.production?.[horizon()]?.at}`;
    if(key!==heavyKey){heavyKey=key;drawStatic();}
    updateUI();
  });
  document.addEventListener('lab:heartbeat',()=>{
    const checkpoint=snapshot.desktop?.particle?.last_batch?.at;
    if(Number.isFinite(prevResearch)&&checkpoint>prevResearch)pulseResearch=performance.now();
    if(Number.isFinite(checkpoint))prevResearch=checkpoint;
    updateUI();
    if(view==='compute')drawStatic();
  });
  for(const button of document.querySelectorAll('[data-view]')){
    button.addEventListener('click',()=>{
      view=button.dataset.view;
      for(const candidate of document.querySelectorAll('[data-view]'))candidate.setAttribute('aria-pressed',String(candidate===button));
      clearTimeout(scheduled);scheduled=0;
      updateUI();drawStatic();
    });
  }
  for(const id of ['theater-horizon','theater-scenario','theater-time'])
    $(id).addEventListener(id==='theater-time'?'input':'change',()=>{updateUI();drawStatic();});
  new IntersectionObserver(([entry])=>{
    stageVisible=entry.isIntersecting;
    if(stageVisible)changedLayout();
    else{clearTimeout(scheduled);scheduled=0;}
  }).observe(dataCanvas);
  new ResizeObserver(changedLayout).observe(dataCanvas.parentElement);
  reduced.addEventListener('change',()=>{clearTimeout(scheduled);scheduled=0;changedLayout();});
  document.addEventListener('visibilitychange',()=>{
    clearTimeout(scheduled);scheduled=0;
    if(!document.hidden){updateUI();changedLayout();}
  });
  updateUI();
})();

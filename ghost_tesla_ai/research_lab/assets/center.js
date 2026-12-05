'use strict';

(() => {
  const center = {cohort:null, key:'', visit:null, angle:.28, zoom:1, flattened:false, point:null,
    coverage:null, day:null, dayFields:new Map(), pendingDays:new Set(), play:0, assimIndex:Infinity, production:null};
  const scienceColors = ['#64f5dc','#79baff','#b79aff','#ffd58b','#fca2be'];
  const usd = t => Number.isFinite(t) ? new Date(t*1000).toISOString().slice(0,10) : '—';
  const pretty = s => typeof s === 'string' ? s.replaceAll('_',' ') : '—';
  const now = () => Number.isFinite(sessionAt) ? sessionAt+(performance.now()-monotonicAt)/1000 : Date.now()/1000;
  const age = t => Number.isFinite(t) ? (now()-t<60 ? fmt(Math.max(0,now()-t),0,' s') : fmt((now()-t)/60,0,' min')) : 'Unavailable';
  const frameAt = (frames,h) => frames?.[String(h)] || frames?.[h+'.0'];
  const current = () => center.visit ? center.cohort?.visits.find(v => String(v.issue) === center.visit) : center.cohort?.visits.find(v => v.issue === viz?.issue);
  const representative = v => !!viz && (!v || v.issue === viz.issue);
  const wholeGpu = () => snapshot.desktop?.hardware?.latest?.gpu || {};
  const jobNames = ['particle','persistence','single_rate','median_residual','gap_ridge'];
  const named = id => names[id] || id;
  const updateText = (id, value) => { if ($(id).textContent !== value) $(id).textContent = value; };

  function command() {
    const v=snapshot.vehicle || {}, gpu=wholeGpu(), worker=snapshot.desktop?.worker;
    const counts=snapshot.desktop?.particle?.counts;
    const latest=snapshot.desktop?.hardware?.latest?.at;
    const condition=isAge(v.at,now(),600) && v.timestamp_verified ? pretty(v.state) : isAge(v.at,now(),600) ? 'Unverified' : 'Stale / missing';
    const entries=[
      ['Research',$('worker').textContent], ['Production API',center.production?'Connected':center.production===false?'Unavailable':'Checking'],
      ['TITAN X',isAge(latest,now(),46)&&gpu.model&&!offline&&!snapshot.stale?'Sampled':'Stale / waiting'],
      ['Tessie sample age',age(v.at)], ['Vehicle condition',condition],
      ['Active experiment',$('worker').textContent==='ACTIVE'?worker?.reason || 'Running':'—'],
      ['Population · '+($('population-label').textContent.startsWith('ACTIVE')?'active':'last/replay'),$('population').textContent],
      ['Verified backend',snapshot.verification?.status==='VERIFIED_CUDA'?'CUDA replay':'Awaiting receipt'],
      ['Queue',counts?integer(counts.queued ?? 0):'—'], ['Last science sync',clock(snapshot.connected_at)],
      ['Data age',age(snapshot.checked_at)], ['Pi clock · UTC',new Date(now()*1000).toISOString().slice(11,19)]
    ];
    const root=$('command-status');
    if (!root.children.length) {
      for (const [name,value] of entries) {
        const item=document.createElement('div');
        const term=document.createElement('dt'), detail=document.createElement('dd');
        term.textContent=name; detail.textContent=value; item.append(term,detail); root.append(item);
      }
    }
    entries.forEach(([name,value],i) => {
      const [dt,dd]=root.children[i].children;
      if (dt.textContent!==name) dt.textContent=name;
      if (dd.textContent!==value) { dd.textContent=value; dd.title=value; }
    });
  }
  async function production() {
    try {
      const r=await fetch('/api/health',{cache:'no-store',signal:AbortSignal.timeout(4500)});
      center.production=r.ok && (await r.json()).ok===true;
    } catch { center.production=false; }
    command();
  }
  function options(id,entries) {
    const select=$(id), key=JSON.stringify(entries);
    if (select.dataset.key===key) return;
    const old=select.value;
    select.dataset.key=key;
    select.replaceChildren(...entries.map(([value,title]) => new Option(title,value)));
    if (entries.some(([value]) => value===old)) select.value=old;
  }

  async function loadCohort() {
    const s=snapshot.study, key=s?.id && s.done ? s.id+'/'+s.done : '';
    if (center.key===key) return;
    if (!key || center.key.split('/')[0]!==s.id) {
      center.visit=null; center.cohort=null; center.assimIndex=Infinity; stopAssimilation();
      options('visit',[['','Representative checkpoint']]);
    }
    center.key=key;
    if (!key) return;
    try {
      const response=await fetch('/api/research-lab/explorer?'+new URLSearchParams({job:s.id,done:s.done}),{signal:AbortSignal.timeout(6500)});
      if (!response.ok) throw new Error(String(response.status));
      const value=await response.json();
      if (center.key!==key) return;
      center.cohort=value;
      options('visit',[['','Representative checkpoint'],...value.visits.map(v =>
        [String(v.issue),stamp(v.issue)+(v.issue===viz?.issue?' · full particles':' · scored checkpoint')])]);
      redraw(true);
    } catch {
      if (center.key===key) {
        center.key='';
        updateText('explorer-status','Representative replay · visit archive temporarily unavailable');
      }
    }
  }

  function blank(ctx,w,h,message) {
    grid(ctx,w,h);
    label(ctx,message,w/2,h/2,'#b7c7e1','center');
  }

  function explorer() {
    const canvas=$('explorer-screen'), mode=$('land-mode').value, visit=current();
    const full=representative(visit), overlay=mode!=='combined' || !!center.visit;
    const terrain=mode==='terrain' && full && !!viz && !center.flattened;
    canvas.hidden=!overlay;
    $('landscape').hidden=overlay;
    $('forecast-cursor').hidden=overlay;
    $('land-flatten').disabled=mode!=='terrain'||!full||!viz;
    $('land-zoom-in').disabled=$('land-zoom-out').disabled=!terrain;
    canvas.classList.toggle('rotatable',terrain);
    const type=full && viz ? 'full representative particle checkpoint' : visit ? 'scored summary checkpoint · Pi archive' : 'awaiting replay evidence';
    updateText('explorer-status', (center.visit?'Archived visit selected':'Representative historical replay')+' · '+type+
      (terrain ? ' · drag to rotate · log-scaled density height' : ' · live status stays in the command bar'));
    document.querySelector('#probability .chart-meta').hidden=!!center.visit;
    $('land-caption').hidden=!!center.visit;
    document.querySelector('#probability .legend').hidden=overlay;
    if (!overlay) { if (!canvas.wasDefault) landscape(); canvas.wasDefault=true; return; }
    canvas.wasDefault=false;
    const {ctx,w,h}=surface('explorer-screen');
    if (!w || !h) return;
    grid(ctx,w,h);
    if (terrain) probabilityTerrain(ctx,w,h);
    else if (center.visit && !visit) blank(ctx,w,h,'No archived checkpoint selected');
    else if (['heat','terrain','paths'].includes(mode) && (!full || !viz)) {
      blank(ctx,w,h,'Particle paths and bins are retained for the representative visit');
    } else replayChart(ctx,w,h,mode==='terrain'?'heat':mode,visit);
  }

  function probabilityTerrain(ctx,w,h) {
    const frames=Object.entries(viz.frames).map(([t,f])=>[Number(t),f]).filter(([t])=>t<=hour).sort((a,b)=>a[0]-b[0]);
    const low=Math.min(...frames.map(([,f])=>f.density.lo)), high=Math.max(...frames.map(([,f])=>f.density.hi));
    const bins=37;
    const densityAt=(d,temp) => {
      const step=(d.hi-d.lo)/d.mass.length, i=Math.floor((temp-d.lo)/step);
      return i>=0 && i<d.mass.length ? d.mass[i]/step : 0;
    };
    const coords=frames.map(([t,f])=>Array.from({length:bins},(_,i)=>{
      const temp=low+(high-low)*i/(bins-1);
      return [t,temp,densityAt(f.density,temp)];
    }));
    const peak=Math.max(.0001,...coords.flatMap(row=>row.map(p=>p[2])));
    const sin=Math.sin(center.angle), cos=Math.cos(center.angle);
    const relativeHeight=n=>Math.log1p(12*n/peak)/Math.log(13);
    const radius=Math.min(w*.53,h*.92)*center.zoom;
    const project=([t,temp,n])=>{
      const a=t/hour-.5, b=(temp-low)/(high-low)-.5, u=a*cos-b*sin, v=a*sin+b*cos;
      return [w*.5+radius*1.18*u,h*.63+radius*.47*v-relativeHeight(n)*h*.33*center.zoom,v];
    };
    for (let i=0;i<=6;i++) {
      const t=hour*i/6, temp=low+(high-low)*i/6;
      line(ctx,[project([t,low,0]),project([t,high,0])],'#4a76965f');
      line(ctx,[project([0,temp,0]),project([hour,temp,0])],'#4a76965f');
    }
    const mesh=[];
    for (let i=0;i<coords.length-1;i++) for (let j=0;j<bins-1;j++) {
      const corners=[coords[i][j],coords[i+1][j],coords[i+1][j+1],coords[i][j+1]];
      const a=corners.reduce((s,p)=>s+p[2],0)/(4*peak);
      if (a<.012) continue;
      const points=corners.map(project);
      mesh.push({points,a,d:points.reduce((s,p)=>s+p[2],0)/4,hue:178+107*i/coords.length});
    }
    mesh.sort((a,b)=>a.d-b.d);
    for (const {points,a,hue} of mesh) {
      polygon(ctx,points,`hsla(${hue},95%,${36+37*a}%,${.18+.65*a})`);
      line(ctx,[...points,points[0]],`hsla(${hue},98%,71%,${.32+.55*a})`,.6);
    }
    const mean=frames.map(([t,f])=>project([t,f.mean,densityAt(f.density,f.mean)]));
    ctx.shadowBlur=12; ctx.shadowColor='#ffd078';
    line(ctx,mean,palette.gold,2);
    ctx.shadowBlur=0;
    for (const t of [0,1,3,6].filter(t=>t<=hour)) {
      const [x,y]=project([t,low,0]);
      label(ctx,t===0?'ISSUE':`+${t}h`,x,y+15,palette.teal,'center');
    }
    label(ctx,`Pack ${fmt(low,1)}–${fmt(high,1,' °F')}`,15,h-12);
    label(ctx,`Peak bin density ${fmt(peak,3,' /°F')}`,w-15,h-12,palette.label,'right');
    label(ctx,'PREDICTIVE DENSITY · LOG HEIGHT · HISTORICAL REPLAY',14,22,'#beccff');
    label(ctx,'Gold · weighted mean',14,40,palette.gold);
  }

  function replayChart(ctx,w,h,mode,v) {
    const full=representative(v);
    const observations=v?.observations || (full?viz?.observations:null);
    const targets=v?.targets || (full?viz?.targets:null);
    const source=full && viz ? viz.frames : v?.forecast;
    if (!observations?.length || !source) return blank(ctx,w,h,'Waiting for stored forecast evidence');
    const target=targets?.[hour], tTarget=target?(target[0]-observations.at(-1)[0])/3600:hour;
    const rows=Object.entries(source).map(([t,f])=>[Number(t),f]).filter(([t])=>t<=hour).sort((a,b)=>a[0]-b[0]);
    if (!rows.length) return blank(ctx,w,h,'No committed forecast for this horizon');
    const issue=observations.at(-1)[0], t0=Math.min(-.01,(observations[0][0]-issue)/3600);
    const models=Object.entries(v?.errors?.[hour] || {}).map(([id,residual])=>[id,target?.[1]-residual]).filter(([,value])=>Number.isFinite(value));
    const values=[...observations.map(o=>o[1]),...rows.flatMap(([,f])=>f.q),...(target?[target[1]]:[]),
      ...(mode==='models'?models.map(([,m])=>m):[])];
    if (mode==='paths') values.push(...viz.paths.flatMap(p=>p.slice(0,hour/viz.path_step_hours+1)));
    const lo=Math.min(...values)-1, hi=Math.max(...values)+1;
    const left=43, right=w-23, top=53, bottom=h-43, ox=left+(right-left)*.22;
    const x=t=> t<0 ? ox+(ox-left)*t/-t0 : ox+(right-ox)*t/(Math.max(tTarget,hour)*1.08);
    const y=temp=>bottom-(temp-lo)/(hi-lo)*(bottom-top);
    for(let i=0;i<=5;i++){
      const py=top+(bottom-top)*i/5;
      line(ctx,[[left,py],[right,py]],palette.grid);
      label(ctx,fmt(hi-(hi-lo)*i/5,1),left-5,py+3,palette.label,'right');
    }
    line(ctx,[[ox,top],[ox,bottom]],palette.teal);
    label(ctx,'ISSUE',ox,bottom+16,palette.teal,'center');
    const headings={combined:'ARCHIVED QUANTILES',paths:'SAMPLED LATENT PATHS',heat:'PREDICTIVE PROBABILITY / °F',
      models:'MATCHED MODEL ENDPOINTS',bands:'PREDICTIVE INTERVALS'};
    label(ctx,headings[mode],14,20,palette.label);
    for (const t of [1,3,6].filter(t=>t<=hour)){
      line(ctx,[[x(t),top],[x(t),bottom]],'#56678d66');
      label(ctx,`+${t}h`,x(t),bottom+16,palette.label,'center');
    }
    if (mode==='heat'){
      const peak=Math.max(.001,...rows.flatMap(([,f])=>f.density.mass.map(v=>v/(f.density.hi-f.density.lo)*f.density.mass.length)));
      ctx.save();ctx.beginPath();ctx.rect(ox,top,right-ox,bottom-top);ctx.clip();
      rows.forEach(([t,f],i)=>{
        const d=f.density, step=(d.hi-d.lo)/d.mass.length;
        const from=i?x((rows[i-1][0]+t)/2):x(t), end=rows[i+1]?x((rows[i+1][0]+t)/2):x(t);
        d.mass.forEach((p,k)=>{
          ctx.fillStyle=`hsla(${190+t/hour*67},96%,64%,${.93*Math.sqrt(p/step/peak)})`;
          ctx.fillRect(from,y(d.lo+(k+1)*step),end-from+.6,y(d.lo+k*step)-y(d.lo+(k+1)*step)+.6);
        });
      });
      ctx.restore();
    }
    if (['combined','bands','heat'].includes(mode)){
      for (const [a,b,fill] of [[0,6,'#5341ad52'],[1,5,'#8862db66'],[2,4,'#d091e880']]){
        const low=rows.map(([t,f])=>[x(t),y(f.q[a])]), high=rows.map(([t,f])=>[x(t),y(f.q[b])]);
        if(rows.length>1) polygon(ctx,[...low,...high.slice().reverse()],fill);
        else line(ctx,[low[0],high[0]],fill,a===0?19:a===1?13:7);
        line(ctx,low,'#beadf3b6'); line(ctx,high,'#beadf3b6');
      }
    }
    if (mode==='paths') {
      ctx.beginPath();
      for (const path of viz.paths) path.slice(0,hour/viz.path_step_hours+1).forEach((v,i)=>{
        const px=x(i*viz.path_step_hours), py=y(v);
        if(i) ctx.lineTo(px,py); else ctx.moveTo(px,py);
      });
      ctx.strokeStyle='#8acfff50';ctx.lineWidth=.75;ctx.stroke();
    }
    if(mode==='models') {
      if (!models.length) label(ctx,'Matched model scores unavailable for this visit',w/2,41,palette.gold,'center');
      models.sort((a,b)=>jobNames.indexOf(a[0])-jobNames.indexOf(b[0]));
      models.forEach(([id,value],i)=>{
        const px=x(hour),py=y(value);
        marker(ctx,px,py,scienceColors[i],5);
        const info=`${named(id)} ${fmt(value,1,'°')}`;
        if (w>510) label(ctx,info,ox+14,42+i*15,scienceColors[i]);
        else label(ctx,info,ox+5,37+i*12,scienceColors[i]);
      });
    } else {
      const mean=rows.map(([t,f])=>[x(t),y(f.mean)]);
      if(full) line(ctx,mean,palette.gold,2);
      mean.filter((_,i)=>[1,3,6].includes(rows[i][0])).forEach(([px,py])=>marker(ctx,px,py,palette.gold,3.5));
      if(!full) {
        ctx.setLineDash([3,4]);
        line(ctx,rows.map(([t,f])=>[x(t),y(f.q[3])]),'#f4e3ff',1.3);
        ctx.setLineDash([]);
        rows.forEach(([t,f])=>marker(ctx,x(t),y(f.q[3]),'#f4e3ff',2));
      }
    }
    const actual=observations.map(o=>[x((o[0]-issue)/3600),y(o[1])]);
    line(ctx,actual,palette.teal,1.6);
    actual.forEach(([a,b])=>marker(ctx,a,b,palette.teal,1.4));
    if(target){
      marker(ctx,x(tTarget),y(target[1]),palette.teal,4.2);
      const residual=v?.errors?.[hour]?.particle;
      label(ctx,`${fmt(target[1],1,'° measured')}${Number.isFinite(residual)?' · '+fmt(residual,2,'° residual'):''}`,
        Math.min(x(tTarget)+5,right),Math.min(h-28,y(target[1])+17),palette.teal,'right');
    }
    label(ctx,mode==='models'?'Model forecasts at nominal endpoint · measured target at actual time':
      full?'Teal · Tessie readings · Gold · weighted mean':'Teal · Tessie readings · Gold · mean · dashed · checkpoint medians',14,h-9);
  }

  function numberF(n) { return fmt(n,1,' °F'); }
  function twin() {
    const {ctx,w,h}=surface('twin-screen'), v=snapshot.vehicle||{}, visit=current();
    const obs=(visit?.observations || viz?.observations)?.at(-1);
    const posterior=visit?.diagnostics || snapshot.study?.diagnostics;
    const selected=Number($('twin-hour').value);
    const f=visit?.forecast?.[selected] || (!center.visit ? frameAt(viz?.frames,selected) : null);
    const k=posterior?.retention?.mean, beta=posterior?.heat?.mean;
    const loss=obs && Number.isFinite(k) ? k*(obs[1]-obs[2]) : NaN;
    const heat=obs && Number.isFinite(beta) ? beta*obs[3] : NaN;
    const fresh=isAge(v.at,now(),600);
    tag('twin-current',v.timestamp_verified?(fresh?'TESSIE · MEASURED':'TESSIE · STALE'):'TIMESTAMP UNVERIFIED',fresh&&v.timestamp_verified?'active':'waiting');
    dl('twin-measured',[
      ['Latest observation',stamp(v.at)], ['Pack temperature',numberF(v.pack_f)],
      ['Module minimum',numberF(v.module_min_f)], ['Module maximum',numberF(v.module_max_f)],
      ['Ambient',numberF(v.ambient_f)], ['Reported charge power',fmt(v.charge_kw,2,' kW')],
      ['Condition at observation',pretty(v.state)]
    ]);
    dl('twin-model',[
      ['Historical issue',stamp(obs?.[0])], ['Issue pack / ambient',obs?`${numberF(obs[1])} / ${numberF(obs[2])}`:'—'],
      ['Frozen charge input',fmt(obs?.[3],2,' kW')], ['Heat input · plug-in estimate',fmt(heat,2,' °F/h')],
      ['Heat loss · signed plug-in estimate',fmt(loss,2,' °F/h')], ['Cooling coefficient',fmt(k,3,' h⁻¹')],
      ['Retention time constant',fmt(k>0?1/k:NaN,1,' h')], [`+${selected}h predicted mean`,numberF(f?.mean)],
      ['Predicted mean change',numberF(obs&&f?f.mean-obs[1]:NaN)]
    ]);
    grid(ctx,w,h);
    const cx=w*.5, cy=h*.47, size=Math.min(w*.65,h*1.3), thick=size*.075;
    const iso=(a,b,z)=>[cx+(a-b)*size*.95,cy+(a+b)*size*.32-z];
    const color=f && obs ? f.mean>=obs[1] ? ['#987052','#fac898','#2d2550'] : ['#436799','#89cefd','#161d46'] : ['#35495f','#849cab','#202c45'];
    const corners=[[-.43,-.22],[.43,-.22],[.43,.22],[-.43,.22]];
    const base=corners.map(([a,b])=>iso(a,b,0)), top=corners.map(([a,b])=>iso(a,b,thick));
    const glow=ctx.createRadialGradient(cx,cy,20,cx,cy,size*.65);
    glow.addColorStop(0,color[0]);glow.addColorStop(1,'#15132900');
    ctx.fillStyle=glow;ctx.fillRect(0,0,w,h);
    polygon(ctx,[base[1],base[2],top[2],top[1]],'#192942');
    polygon(ctx,[base[2],base[3],top[3],top[2]],'#101a37');
    const surfaceFill=ctx.createLinearGradient(0,cy-size*.3,0,cy+size*.3);
    surfaceFill.addColorStop(0,color[0]);surfaceFill.addColorStop(.7,color[2]);surfaceFill.addColorStop(1,color[0]);
    polygon(ctx,top,surfaceFill);
    ctx.shadowBlur=13;ctx.shadowColor=color[1];line(ctx,[...top,top[0]],color[1],2);ctx.shadowBlur=0;
    // Hatching is a conceptual surface treatment shared by the whole pack.
    for(let i=1;i<=11;i++){
      const x=-.43+i*.86/12;
      line(ctx,[iso(x,-.22,thick),iso(x,.22,thick)],color[1]+'48');
    }
    const arrow=(x1,y1,x2,y2,color,text,right=false)=>{
      line(ctx,[[x1,y1],[x2,y2]],color,1.55);
      const angle=Math.atan2(y2-y1,x2-x1);
      polygon(ctx,[[x2,y2],[x2-10*Math.cos(angle-.44),y2-10*Math.sin(angle-.44)],[x2-10*Math.cos(angle+.44),y2-10*Math.sin(angle+.44)]],color);
      label(ctx,text,right?x2-5:x1+5,Math.min(y1,y2)-9,color,right?'right':'left');
    };
    if (heat>0) arrow(14,cy-41,cx-size*.28,cy-30,palette.gold,'CHARGE HEAT');
    if (Number.isFinite(loss) && Math.abs(loss)>.005){
      const x1=cx+size*.23,x2=w-16, ay=cy+size*.24;
      if (loss>0) arrow(x1,ay,x2,ay+8,palette.teal,'TO AMBIENT',true);
      else arrow(x2,ay+8,x1,ay,palette.teal,'FROM AMBIENT',true);
    }
    label(ctx,`+${selected}H · ${f?numberF(f.mean):'AWAITING FORECAST'}`,cx,cy+3,'#f4f3ff','center');
    label(ctx,'HISTORICAL THERMAL SCENARIO',13,23,palette.label);
    const scene=JSON.stringify([obs?.[0],selected,f?.mean]);
    const canvas=$('twin-screen');
    if (scene!==canvas.dataset.scene) {
      if (canvas.dataset.scene && f) reveal(canvas);
      canvas.dataset.scene=scene;
    }
  }

  function graph(id, points, cfg={}) {
    const {ctx,w,h}=surface(id);
    if (!w || !h) return;
    if (!points.length) { $(id).chartPoints=[]; return blank(ctx,w,h,cfg.empty || 'Awaiting matched evidence'); }
    const all=[...points,...(cfg.extent || [])];
    const limits=(values) => {
      const min=Math.min(...values),max=Math.max(...values), padding=(max-min||1)*.08;
      return [min-padding,max+padding];
    };
    const [minX,maxX]=cfg.xlim || limits(all.map(p=>p.x)), [minY,maxY]=cfg.ylim || limits(all.map(p=>p.y));
    const left=51, right=w-19, top=23, bottom=h-48;
    const x=n=>left+(n-minX)/(maxX-minX)*(right-left),y=n=>bottom-(n-minY)/(maxY-minY)*(bottom-top);
    for(let i=0;i<=4;i++){
      const a=minX+(maxX-minX)*i/4, b=minY+(maxY-minY)*i/4;
      line(ctx,[[x(a),top],[x(a),bottom]],'#3146667d');
      line(ctx,[[left,y(b)],[right,y(b)]],'#3146667d');
      label(ctx,cfg.xformat?cfg.xformat(a):fmt(a,1),x(a),bottom+15,palette.label,'center');
      label(ctx,cfg.yformat?cfg.yformat(b):fmt(b,1),left-6,y(b)+3,palette.label,'right');
    }
    if (cfg.zero && minY<=0 && maxY>=0) line(ctx,[[left,y(0)],[right,y(0)]],'#87ecc7b0');
    if (cfg.identity) {
      ctx.setLineDash([4,4]);
      line(ctx,[[x(minX),y(minX)],[x(maxX),y(maxX)]],'#bdcff29d');
      ctx.setLineDash([]);
    }
    const series=new Map();
    for(const p of points) {
      if(!series.has(p.color)) series.set(p.color,[]);
      series.get(p.color).push(p);
    }
    for(const [color,items] of series) {
      if(cfg.connected) line(ctx,items.map(p=>[x(p.x),y(p.y)]),color,1.7);
      for (const p of items) {
        if (cfg.bars){
          ctx.fillStyle=color+'80';
          ctx.fillRect(x(p.x)-cfg.bars/2,y(p.y),cfg.bars,bottom-y(p.y));
        } else {
          marker(ctx,x(p.x),y(p.y),color+'48',p.focus?9:5.5);
          marker(ctx,x(p.x),y(p.y),color,p.focus?4.8:2.7);
        }
      }
    }
    if(cfg.title) label(ctx,cfg.title,13,14,palette.label);
    if(cfg.xlabel) label(ctx,cfg.xlabel,right,h-19,palette.label,'right');
    $(id).chartPoints=points.map(p=>({p,x:x(p.x),y:y(p.y)}));
  }

  function assimilation() {
    const visit=current(), obs=visit?.observations || viz?.observations || [];
    const diag=visit?.diagnostics || snapshot.study?.diagnostics || {};
    const initial=obs[0]?.[0], rows=obs.map((o,i)=>({x:(o[0]-initial)/60,y:o[1],color:palette.teal,focus:i===obs.length-1}));
    const showing=rows.slice(0,center.assimIndex);
    graph('assim-screen',showing,{extent:rows,connected:true,title:'TESSIE MEASUREMENT SEQUENCE · °F',xlabel:'Elapsed minutes'});
    updateText('assim-label',obs.length?`Historical replay · ${showing.length} / ${obs.length} recorded readings · ${usd(initial)} UTC`:'Awaiting an archived measurement sequence');
    $('assim-play').disabled=!obs.length;
    const ws=viz?.state || [], max=Math.max(.00000001,...ws.map(p=>p[3]));
    const points=ws.map(p=>({x:p[1],y:p[0],color:scienceColors[limited(4-Math.floor(Math.sqrt(p[3]/max)*4),0,4)]}));
    graph('weight-screen',points,{title:'ISSUE-TIME PACK TEMPERATURE · °F',xlabel:'Cooling coefficient · h⁻¹', xlim:[0,.32]});
    const visits=center.cohort?.visits||[];
    const ess=visits.flatMap((v,i) => [[v.diagnostics.ess,palette.teal],[v.diagnostics.ess_min,palette.gold]]
      .filter(([value])=>Number.isFinite(value)).map(([value,color])=>({x:i+1,y:value,color,focus:v===visit})));
    graph('ess-history',ess,{title:'EFFECTIVE SAMPLE SIZE · PARTICLES',xlabel:'Archived visit ordinal',
      connected:true,xlim:[1,Math.max(2,visits.length)],xformat:v=>fmt(v,1),yformat:v=>fmt(v,0)});
    dl('evolution-data',[
      ['ESS after final update',integer(diag.ess)],['Minimum ESS before resampling',integer(diag.ess_min)],
      ['Final ESS / population',diag.particles?pct(diag.ess/diag.particles):'—'],['Resampling count · selected visit',integer(diag.resampling)],
      ['Assimilation updates',integer(diag.updates)],['Last log predictive density',fmt(diag.log_predictive_density,3)],
      ['Process noise · model input',fmt(snapshot.study?.config?.process_f,2,' °F/√h')],
      ['Measurement noise · model input',fmt(snapshot.study?.config?.measurement_f,2,' °F')],
      ['Cooling coefficient · 95% width',fmt(diag.retention?.q[6]-diag.retention?.q[0],3,' h⁻¹')],
      ['Charging heat · 95% width',fmt(diag.heat?.q[6]-diag.heat?.q[0],2,' °F/kWh')]
    ]);
  }
  function stopAssimilation() {
    clearInterval(center.play);
    center.play=0;
    $('assim-play').textContent='Play observations';
    $('assim-play').setAttribute('aria-pressed','false');
  }

  function uncertainty() {
    const score=snapshot.study?.result?.scores?.[hour]?.particle, intervals=score?.intervals;
    const visit=current(), frame=visit?.forecast?.[hour] || (!center.visit?frameAt(viz?.frames,hour):null);
    graph('coverage-screen',[50,80,95].filter(k=>Number.isFinite(intervals?.[k]?.coverage))
      .map((k,i)=>({x:k,y:100*intervals[k].coverage,color:scienceColors[i]})),
      {xlim:[0,100],ylim:[0,100],identity:true,title:'OBSERVED COVERAGE · %',xlabel:'Nominal coverage · %',xformat:n=>fmt(n,0),yformat:n=>fmt(n,0)});
    const widths=[];
    for(const t of [1,3,6]) {
      const q=visit?.forecast?.[t]?.q || (!center.visit?frameAt(viz?.frames,t)?.q:null);
      if(q) for(const [i,a,b] of [[0,2,4],[1,1,5],[2,0,6]]) widths.push({x:t,y:q[b]-q[a],color:scienceColors[i],focus:t===hour});
    }
    graph('width-screen',widths,{xlim:[0,6.2],connected:true,title:'INTERVAL WIDTH · °F',xlabel:'Forecast horizon · hours'});
    const meanMedian=frame?frame.mean-frame.q[3]:NaN;
    const target=visit?.targets?.[hour] || (!center.visit?viz?.targets?.[hour]:null);
    const beyond=target && frame && (target[1]<frame.q[0]||target[1]>frame.q[6]);
    updateText('uncertainty-caption',`+${hour}h · ${snapshot.study?.result?.visits ?? '—'} independent historical visits · Mean minus median ${fmt(meanMedian,2,' °F')} · ${target&&frame?(beyond?'Matched outcome outside the 95% predictive interval':'Matched outcome inside the 95% predictive interval'):'Outcome alignment unavailable'} · Teal 50%, blue 80%, violet 95%`);
  }

  function compute() {
    const {ctx,w,h}=surface('gpu-screen');
    const desktop=snapshot.desktop||{}, gpu=wholeGpu(), all=desktop.hardware?.traces||[];
    const end=all.at(-1)?.[0], span=Number($('gpu-range').value), from=end-span;
    const traces=all.filter(p=>p[0]>=from);
    if (!traces.length) blank(ctx,w,h,'Waiting for sampled TITAN X history');
    else {
      const left=w<470?92:125, right=w-20, top=25, bottom=h-49, ht=(bottom-top)/5;
      const x=t=>left+(t-from)/span*(right-left);
      const lanes=[['Utilization',1,100,'%',0],['VRAM used',2,gpu.total_mib,'MiB',0],
        ['Temperature',4,100,'°F',1],['Board power',5,gpu.power_limit_w,'W',1],['Graphics clock',6,null,'MHz',0]];
      lanes.forEach(([name,index,limit,unit,d],i)=>{
        const col=scienceColors[i], high=Math.max(1,limit||0,...traces.map(p=>p[index]??0));
        const ya=top+i*ht, yb=ya+ht-6, y=n=>yb-n/high*(ht-13);
        const last=traces.at(-1)[index];
        label(ctx,name,10,ya+15,col);
        label(ctx,fmt(index===4&&Number.isFinite(last)?last*1.8+32:last,d,' '+unit),10,yb-3);
        ctx.fillStyle=i%2?'#171c3455':'#14284255';
        ctx.fillRect(left,ya,right-left,ht-5);
        for(let k=0;k<=4;k++){
          const px=left+(right-left)*k/4;
          line(ctx,[[px,ya],[px,yb]],'#3751748e');
          if(i===4) label(ctx,clock(from+span*k/4),px,yb+19,palette.label,k===0?'left':k===4?'right':'center');
        }
        let prev=null;
        for(const sample of traces){
          if(!Number.isFinite(sample[index])) {prev=null;continue;}
          const pos=[x(sample[0]),y(sample[index])];
          if(prev && sample[0]-prev[0]<=40){
            const old=[x(prev[0]),y(prev[index])];
            polygon(ctx,[old,pos,[pos[0],yb],[old[0],yb]],col+'26');
            line(ctx,[old,pos],index===1&&sample[7]?'#e3b4ff':col,1.35);
          } else marker(ctx,...pos,col,1.7);
          prev=sample;
        }
        if(Number.isFinite(last)) marker(ctx,x(end),y(last),col,3);
      });
    }
    const seconds=end-all[0]?.[0];
    updateText('gpu-window',traces.length?`${traces.length} samples · retained ${fmt(seconds/60,1,' min')}${seconds<span?' · earlier range unavailable':''}`:'No GPU history retained');
    const batch=desktop.particle?.last_batch, b=batch?.execution||{}, latest=desktop.hardware?.latest?.at;
    const legacy=desktop.other_cuda_batch;
    dl('gpu-science-data',[
      ['Hardware sample',stamp(latest)],['Available VRAM',fmt(gpu.free_mib,0,' MiB')],
      ['Memory clock',fmt(gpu.memory_clock_mhz,0,' MHz')],['Fan speed',fmt(gpu.fan_pct,0,'%')],
      ['Particle backend · last batch',b.backend],['Committed updates · last batch',integer(b.updates)],
      ['Updates / second',integer(b.updates_per_second)],['CUDA kernel time',fmt(b.kernel_seconds*1e3,2,' ms')],
      ['End-to-end compute',fmt(b.wall_seconds*1e3,2,' ms')],['Batch wall time · before commit',fmt(batch?.checkpoint_seconds*1e3,2,' ms')],['Commit overhead','Unavailable'],
      ['Paired CPU wall time',fmt(b.reference_wall_seconds*1e3,2,' ms')],
      ['CPU/CUDA wall ratio · paired only',fmt(b.reference_wall_seconds&&b.wall_seconds ? b.reference_wall_seconds/b.wall_seconds:NaN,2,'×')],
      ['CUDA context reused',typeof b.context_reused==='boolean'?(b.context_reused?'Yes':'No'):'—'],
      ['Buffer reuse · separate legacy CUDA batch',typeof legacy?.buffers_reused==='boolean'?(legacy.buffers_reused?'Yes':'No'):'—'],
      ['Worker state duration',age(desktop.worker?.since)],['Job runtime · archived total',fmt(desktop.runtime_seconds,1,' s')],
      ['Research utilization attribution','Unavailable · samples are whole-device'],
      ['Inference lease',desktop.inference_lease===true?'Active':desktop.inference_lease===false?'Clear at snapshot':'—'],
      ['Ollama VRAM',fmt(gpu.ollama_mib,0,' MiB')]
    ]);
  }

  function models() {
    const result=snapshot.study?.result, scores=result?.scores?.[hour]||{};
    const baseline=Object.entries(scores).filter(([id,x])=>id!=='particle'&&Number.isFinite(x.mae_f))
      .sort((a,b)=>a[1].mae_f-b[1].mae_f)[0];
    const model=$('model-select').value, chosen=scores[model];
    const points=[];
    for(const visit of center.cohort?.visits || []){
      const target=visit.targets[hour], errors=visit.errors[hour];
      if (!target||!errors) continue;
      jobNames.forEach((id,i)=>{
        if (Number.isFinite(errors[id])) points.push({x:target[1]-errors[id],y:target[1],
          color:scienceColors[i],focus:id===model && (!center.visit||center.visit===String(visit.issue)),visit:visit.issue,
          text:`${named(id)} · ${stamp(visit.issue)} · ${numberF(target[1]-errors[id])} predicted · ${numberF(target[1])} measured`});
      });
    }
    const limits=points.flatMap(p=>[p.x,p.y]);
    const lim=[Math.min(...limits)-1,Math.max(...limits)+1];
    graph('models-screen',points,{xlim:lim,ylim:lim,identity:true,title:'MEASURED OUTCOME · °F',xlabel:'Predicted endpoint · °F'});
    const particle=scores.particle;
    const productionDomain={level1:'charging_passive',parked:'unplugged_passive',stopped:'stopped_passive'}[scope];
    const governance=(snapshot.pi?.governance||[]).find(r=>r.domain===productionDomain+'/h'+hour);
    updateText('arena-callout',baseline?`Lowest matched baseline MAE · ${named(baseline[0])} ${fmt(baseline[1].mae_f,2,' °F')}. Particle MAE ${fmt(particle?.mae_f,2,' °F')}.`:'No comparable baseline on the selected cohort.');
    dl('arena-data',[
      ['Method',named(model)],['Horizon',`+${hour}h`],['Historical MAE',fmt(chosen?.mae_f,2,' °F')],
      ['Historical RMSE',fmt(chosen?.rmse_f,2,' °F')],['Bias · measured minus predicted',fmt(chosen?.bias_actual_minus_forecast_f,2,' °F')],
      ['50 / 80 / 95 coverage',chosen?.intervals?[50,80,95].map(x=>pct(chosen.intervals[x]?.coverage)).join(' / '):'—'],
      ['Matched visits / independent UTC days',result?`${integer(result.visits)} / ${integer(result.days)}`:'—'],
      ['Prospective evidence · this study',integer(result?.prospective)],
      ['Particle study qualification',result?.decision==='SHADOW_ONLY'?'Shadow only · historical evaluation':pretty(result?.decision)],
      ['Pi governance · corresponding domain',governance ? `${pretty(governance.state)} · ${pretty(governance.band)}` : 'Awaiting domain evidence']
    ]);
    const finding=result?.finding;
    updateText('model-finding',[finding, 'Teal · particle · blue · persistence · violet · physical · gold · physical + residual · pink · gradient-dependent. Select a point to inspect its visit.'].filter(Boolean).join(' · '));
  }

  function errors() {
    const axis=$('residual-axis').value, model=$('model-select').value;
    const axes={ambient:'Issue ambient · °F',initial:'Issue pack temperature · °F',power:'Issue charge input · kW',
      hour:'Forecast horizon · hours',time:'Issue time · UTC hours',gap:'Largest assimilation gap · seconds'};
    const points=[];
    for(const visit of center.cohort?.visits || []){
      const obs=visit.observations, row=obs.at(-1);
      for (const h of axis==='hour'?[1,3,6]:[hour]){
        const residual=visit.errors?.[h]?.[model];
        if (!Number.isFinite(residual)) continue;
        const fields={ambient:row[2],initial:row[1],power:row[3],hour:h,time:(row[0]/3600)%24,
          gap:Math.max(0,...obs.slice(1).map((v,i)=>v[0]-obs[i][0]))};
        points.push({x:fields[axis],y:residual,color:residual<0?'#ffd58b':'#66eccf',
          visit:visit.issue,focus:center.visit===String(visit.issue),text:`${stamp(visit.issue)} · +${h}h · ${fmt(residual,2,' °F residual')}`});
      }
    }
    graph('residual-screen',points,{title:'SIGNED FORECAST ERROR · °F',xlabel:axes[axis],zero:true,extent:[{x:points[0]?.x||0,y:0}]});
    const byRange=[];
    if(points.length){
      const min=Math.min(...points.map(p=>p.y),0), max=Math.max(...points.map(p=>p.y),0);
      const step=Math.max(.5,(max-min)/9), bins=Array(10).fill(0);
      points.forEach(p=>bins[Math.min(9,Math.floor((p.y-min)/step))]++);
      bins.forEach((p,i)=>byRange.push({x:min+step*(i+.5),y:p,color:'#a997f0'}));
    }
    graph('error-screen',byRange,{title:'MATCHED ENDPOINT COUNT',xlabel:'Signed error · °F',bars:15,
      ylim:byRange.length?[0,Math.max(...byRange.map(p=>p.y))+1]:undefined,yformat:n=>fmt(n,0)});
    const metric=snapshot.study?.result?.scores?.[hour]?.[model], signed=metric?.bias_actual_minus_forecast_f;
    const [best,...others]=[...points].sort((a,b)=>Math.abs(a.y)-Math.abs(b.y));
    const worst=others.at(-1)||best;
    updateText('residual-caption',best?`${named(model)} · ${pretty(scope)} · ${axis==='hour'?'multiple endpoints per visit':`+${hour}h · ${points.length} matched visits`} · +${hour}h cohort bias ${fmt(Math.abs(signed),2,' °F')} ${signed<0?'warm':signed>0?'cold':''} · Best ${usd(best.visit)} ${fmt(best.y,2,' °F')} · Worst ${usd(worst.visit)} ${fmt(worst.y,2,' °F')}. Recent-driving and charging-completion covariates are unavailable per replay checkpoint.`:'Awaiting matched residual records.');
  }

  function history() {
    const worker=snapshot.desktop?.worker, vehicle=snapshot.vehicle, cohort=center.cohort;
    const verification=snapshot.verification, batches=snapshot.desktop?.particle?.last_batch;
    const outcomes=snapshot.pi?.forecast_events || [], governance=snapshot.pi?.governance || [];
    const steps=[['Tesla',vehicle?.timestamp_verified?vehicle.at:null],['Tessie',vehicle?.at],['Pi telemetry',vehicle?.at],
      ['Dataset',cohort?.received],['TITAN X',batches?.at],['Pi verification',verification?.job],
      ['Shadow evaluation',outcomes[0]?.at],['Governance',governance[0]?.at]];
    const flow=$('pipeline');
    if (!flow.children.length) for(const [name] of steps) {
      const el=document.createElement('span');el.textContent=name;flow.append(el);
    }
    steps.forEach(([name,value],i)=>{
      const el=flow.children[i], key=value?String(value):'';
      if(key===el.dataset.key) return;
      if(el.dataset.key&&key&&!reduced.matches) {
        el.classList.remove('pulse');
        el.offsetWidth;
        el.classList.add('pulse');
      }
      el.dataset.key=key;
      el.toggleAttribute('data-observed',!!value);
      el.title=`${name} · ${Number.isFinite(value)?stamp(value):value?'Receipt '+hex(value):'Awaiting source evidence'}`;
    });
    const jobs=snapshot.desktop?.particle?.jobs||[];
    options('experiment-select',jobs.length?jobs.map(j=>[j.id,`${pretty(j.config.study)} · ${pretty(j.scope)} · ${j.state} · ${hex(j.id)}`]):[['','No desktop job records']]);
    const job=jobs.find(j=>j.id===$('experiment-select').value);
    dl('experiment-data',[
      ['Objective / hypothesis',job?.objective],['Experiment identity',job?.id],['Dataset',job?.dataset],['Stage',job?.state],
      ['Particle configuration',job?`${integer(job.config.population)} particles · ${job.config.hours}h · ${pct(job.config.ess_fraction)} ESS threshold`:'—'],
      ['Committed / total',job?`${integer(job.done)} / ${integer(job.total)}`:'—'],['Remaining checkpoints',job?integer(job.total-job.done):'—'],
      ['Backend',job?.backend],['Started',stamp(job?.started)],['Finished',stamp(job?.finished)],['Recorded job runtime',fmt(job?.runtime,2,' s')],
      ['Recorded result / interruption',job?.error || job?.finding || (job?.state==='completed'?'Completed':'—')],['Decision',pretty(job?.decision)],
      ['Scheduler priority',pretty(snapshot.desktop?.settings?.priority)],['Compute mode',snapshot.desktop?.settings?.mode],
      ['Scientific blocker',worker?.reason],['Offline evidence',cohort?'Local archive available':'Awaiting retained cohort']
    ]);
    const events=[
      ...(snapshot.desktop?.events||[]).map(e=>[e.at,'desktop',e.kind,e.detail]),
      ...outcomes.map(e=>[e.at,'prospective',e.kind,e.detail]),
      [snapshot.connected_at,'desktop','Pi received a desktop snapshot',snapshot.transport_error?'Later synchronization attempt failed':'Last successful synchronization'],
      [worker?.since,'desktop','Current worker stage',worker?.reason],
      ...(cohort?[ [cohort.created,'replay','Pi experiment created',cohort.objective],
        [cohort.received,'replay','Pi cohort archived',hex(cohort.dataset)],
        ...cohort.visits.map(v=>[v.at,'replay','Pi visit checkpoint · batch start',`${usd(v.issue)} issue · ${integer(v.diagnostics.resampling)} resampling events · ${integer(v.diagnostics.updates)} assimilations`])]:[])
    ].filter(e=>Number.isFinite(e[0])).sort((a,b)=>b[0]-a[0]);
    const picked=$('timeline-filter').value;
    const shown=events.filter(e=>picked==='all'||e[1]===picked).slice(0,44);
    const list=$('center-events'), key=JSON.stringify(shown);
    if(list.dataset.key!==key){
      list.dataset.key=key;
      list.replaceChildren(...shown.map(([t,channel,title,info])=>{
        const li=document.createElement('li'), time=document.createElement('time'), b=document.createElement('b');
        time.dateTime=new Date(t*1000).toISOString();time.textContent=`${stamp(t)} · ${channel}`;b.textContent=title;
        li.append(time,b,document.createTextNode(info || ''));return li;
      }));
      if(!shown.length) {const li=document.createElement('li');li.textContent='No retained events for this filter';list.append(li);}
    }
  }

  function progress() {
    const series=snapshot.pi?.timeseries||[], cohorts=snapshot.pi?.coverage || [];
    const identity=r=>[r.scope,r.horizon,r.generation].join(' / ');
    const keys=[...new Set(series.map(identity))];
    options('progress-domain',keys.length?keys.map(k=>[k,k]):[['','No retained prospective series']]);
    const key=$('progress-domain').value, rows=series.filter(r=>identity(r)===key);
    const values=[];
    for(const r of rows) {
      if(Number.isFinite(r.mae_f)) values.push({x:r.at,y:r.mae_f,color:scienceColors[0]});
      if(Number.isFinite(r.bias_f)) values.push({x:r.at,y:r.bias_f,color:scienceColors[3]});
    }
    graph('progress-screen',values,{connected:true,zero:true,title:'DAILY PROSPECTIVE ERROR · °F',
      xformat:t=>usd(t).slice(5),xlabel:'UTC day'});
    updateText('progress-label',rows.length?'Teal · MAE · gold · bias · same domain, horizon and model generation':'Awaiting beyond-replay evidence');
    const d=snapshot.desktop||{}, study=snapshot.study?.result, scopeCoverage=cohorts.filter(r=>r.scope===scope);
    const cohort=center.cohort, updates=cohort?.visits.reduce((sum,v)=>sum+(v.execution.updates||0),0);
    dl('progress-data',[
      ['Desktop completed particle experiments',integer(d.particle?.counts?.completed)],['Desktop simulated trajectories · separate jobs',integer(d.paths_total)],
      ['Pi mathematical updates · selected archive',integer(updates)],['Historical measured evaluation visits',integer(study?.visits)],
      ['Independent historical days',integer(study?.days)],['Archive screening coverage',scopeCoverage.map(r=>`${r.label} ${integer(r.visits)}`).join(' · ')||'—'],
      ['Prospective resolved windows · selected series',rows.length?integer(rows.reduce((sum,r)=>sum+r.windows,0)):'—'],
      ['Prospective generation',rows[0]?.generation],['Daily series points',rows.length?integer(rows.length):'—'],
      ['Independent CUDA receipt',snapshot.verification?.status ? pretty(snapshot.verification.status):'—']
    ]);
  }

  let coverageAt=0, coverageLoading=false;
  async function loadCoverage() {
    if(coverageLoading || performance.now()-coverageAt < 300000 && center.coverage) return;
    coverageLoading=true;
    try{
      const response=await fetch('/api/research-lab/explorer?view=telemetry',{signal:AbortSignal.timeout(8000)});
      if(!response.ok) throw new Error(String(response.status));
      center.coverage=await response.json();coverageAt=performance.now();
      center.dayFields.delete(Math.floor(now()/86400)*86400);
      calendar();
    } catch {updateText('calendar-detail','Telemetry coverage is temporarily unavailable.');}
    finally {coverageLoading=false;}
  }
  function calendar() {
    const data=center.coverage;
    if(!data) return;
    if(!data.available) {updateText('calendar-detail','Telemetry coverage is temporarily unavailable.');return;}
    const root=$('coverage-calendar');
    const today=Math.floor(now()/86400)*86400;
    center.day ??= today;
    const bins=Array.from({length:30},(_,i)=>today-(29-i)*86400);
    const count=day=>data.days.filter(r=>r.at===day).reduce((sum,r)=>sum+r.samples,0);
    const visitDays=(center.cohort?.visits||[]).map(v=>Math.floor(v.issue/86400)*86400);
    const key=JSON.stringify([data.days,center.day,visitDays]);
    if (root.dataset.key!==key){
      root.dataset.key=key;
      root.replaceChildren(...bins.map(day=>{
        const n=count(day), button=document.createElement('button');
        button.type='button';button.textContent=usd(day).slice(5);
        const uses=visitDays.filter(t=>t===day).length;
        button.title=`${usd(day)} UTC · ${n} stored rows · ${uses} selected-cohort visits`;
        button.dataset.level=n>1000?'3':n>100?'2':n>0?'1':'0';
        button.toggleAttribute('data-cohort',uses>0);
        button.setAttribute('aria-pressed',String(center.day===day));
        button.addEventListener('click',()=>{center.day=day;calendar();$('coverage-calendar [aria-pressed="true"]')?.focus();});
        return button;
      }));
    }
    const rows=data.days.filter(r=>r.at===center.day), live=rows.find(r=>r.source==='tessie_api'), archive=rows.find(r=>r.source==='tessie_history'),
      recovered=data.recovered_days?.find(r=>r[0]===center.day), r=data.reconciliation;
    const day=center.day, fields=center.dayFields.get(day);
    if (fields===undefined && !center.pendingDays.has(day)) {
      center.pendingDays.add(day);
      fetch('/api/research-lab/explorer?view=telemetry&day='+day,{signal:AbortSignal.timeout(6500)})
        .then(response=>response.ok?response.json():null).catch(()=>null).then(result=>{
          center.pendingDays.delete(day);
          center.dayFields.set(day,result);
          if(center.day===day) calendar();
        });
    }
    updateText('calendar-detail',`${usd(center.day)} UTC · cells shade stored row counts, including source overlap. Gold dots mark dates in the selected scoped cohort. Eligibility requires timestamp-verified passive visits.`);
    dl('coverage-data',[
      ['Live Tessie rows · selected day',integer(live?.samples||0)],['Tessie archive rows · selected day',integer(archive?.samples||0)],
      ['Reconciled rows · separate ledger',data.recovered_days?integer(recovered?.[1]||0):'—'],
      ['Live rows with pack temperature',integer(fields?.pack)],['Live rows with ambient',integer(fields?.ambient)],
      ['Live rows with reported module min',integer(fields?.module_min)],['Live rows with reported module max',integer(fields?.module_max)],
      ['Within-day live gaps over 15 minutes',integer(fields?.gaps)],['Longest between live rows',fmt(fields?.largest_gap/60,0,' min')],
      ['Reconciliation status',pretty(r?.status)],['Last check',stamp(r?.checked_at)],['Last request inserted',integer(r?.last_request?.inserted)],
      ['Recovered rows · reconciler total',integer(r?.inserted_total)],['Empty archive requests · total',integer(r?.empty_requests_total)],
      ['Unrecoverable gaps','Not classified by the retained ledger']
    ]);
  }

  const views=new Map([
    ['probability',explorer],['thermal-twin',twin],['particle-evolution',assimilation],
    ['uncertainty',uncertainty],['compute-center',compute],['model-arena',models],['errors',errors],
    ['timeline',history],['progress',progress],['telemetry-center',()=>{loadCoverage();calendar();}]
  ]);
  const onScreen=new Set();
  let paint=0;
  function redraw(force=false) {
    cancelAnimationFrame(paint);
    if(document.hidden) return;
    paint=requestAnimationFrame(()=>{
      for(const [id,draw] of views) {
        if(onScreen.has(id) || force && visible($(id))) draw();
      }
    });
  }
  const observer=new IntersectionObserver(entries=>{
    for(const entry of entries) {
      const id=entry.target.id;
      if(entry.isIntersecting) onScreen.add(id);
      else onScreen.delete(id);
    }
    redraw();
  });
  for(const id of views.keys()) observer.observe($(id));
  new ResizeObserver(()=>redraw()).observe(document.querySelector('main'));
  document.addEventListener('lab:update',()=>{loadCohort();redraw();});
  document.addEventListener('lab:heartbeat',command);
  document.addEventListener('visibilitychange',()=>{
    if(document.hidden) {stopAssimilation();return;}
    production();redraw(true);
  });
  for(const id of ['land-mode','twin-hour','gpu-range','model-select','residual-axis','timeline-filter','experiment-select','progress-domain'])
    $(id).addEventListener('change',()=>redraw(true));
  $('visit').addEventListener('change',()=>{
    center.visit=$('visit').value||null;center.assimIndex=Infinity;stopAssimilation();
    redraw(true);
  });
  $('land-flatten').addEventListener('click',()=>{
    center.flattened=!center.flattened;
    $('land-flatten').textContent=center.flattened?'3D perspective':'Flatten';
    $('land-flatten').setAttribute('aria-pressed',String(center.flattened));
    redraw(true);
  });
  for(const [id,factor] of [['land-zoom-in',1.18],['land-zoom-out',1/1.18]]){
    $(id).addEventListener('click',()=>{center.zoom=limited(center.zoom*factor,.62,1.85);redraw(true);});
  }
  const overlay=$('explorer-screen');
  overlay.addEventListener('pointerdown',e=>{
    if(!overlay.classList.contains('rotatable')) return;
    center.point=e.clientX;overlay.setPointerCapture(e.pointerId);
  });
  overlay.addEventListener('pointermove',e=>{
    if(center.point===null) return;
    center.angle+=(e.clientX-center.point)*.011;center.point=e.clientX;redraw();
  });
  for(const event of ['pointerup','pointercancel','lostpointercapture']) overlay.addEventListener(event,()=>{center.point=null;});
  for(const id of ['models-screen','residual-screen']){
    const canvas=$(id);
    canvas.addEventListener('pointermove',e=>{
      const p=canvas.chartPoints?.findLast(p=>Math.hypot(p.x-e.offsetX,p.y-e.offsetY)<8);
      canvas.title=p?.p.text||'';canvas.style.cursor=p?'pointer':'default';
    });
    canvas.addEventListener('click',e=>{
      const p=canvas.chartPoints?.findLast(p=>Math.hypot(p.x-e.offsetX,p.y-e.offsetY)<8);
      if(!p?.p.visit) return;
      $('visit').value=String(p.p.visit);
      $('visit').dispatchEvent(new Event('change'));
      $('probability').scrollIntoView({block:'start',behavior:reduced.matches?'instant':'smooth'});
    });
  }
  $('assim-play').addEventListener('click',()=>{
    if(center.play){stopAssimilation();return;}
    const observations=current()?.observations || viz?.observations;
    if(!observations?.length) return;
    if(center.assimIndex>=observations.length) center.assimIndex=1;
    $('assim-play').textContent='Pause observations';
    $('assim-play').setAttribute('aria-pressed','true');
    assimilation();
    center.play=setInterval(()=>{
      center.assimIndex++;
      if(center.assimIndex>=observations.length) stopAssimilation();
      if(onScreen.has('particle-evolution')) assimilation();
      else stopAssimilation();
    },310);
  });
  for(const button of document.querySelectorAll('[data-expand]')){
    const target=$(button.dataset.expand);
    button.addEventListener('click',async()=>{
      try {
        if(document.fullscreenElement) await document.exitFullscreen();
        else await target.requestFullscreen();
      } catch {
        target.scrollIntoView();
      }
    });
  }
  document.addEventListener('fullscreenchange',()=>{
    for(const button of document.querySelectorAll('[data-expand]')) button.textContent=document.fullscreenElement?.id===button.dataset.expand?'Exit full screen':'Expand';
    redraw(true);
  });
  setInterval(()=>{if(!document.hidden)command();},1000);
  setInterval(()=>{if(!document.hidden)production();},60000);
  production();
  loadCohort();
  command();
})();

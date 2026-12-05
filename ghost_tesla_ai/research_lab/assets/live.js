'use strict';

(() => {
  let packet = {}, visual = null, known = null, fetching = false, requestFailed = false;
  let received = 0, angle = .32, zoom = 1, flat = false, drag = null, paint = 0;
  let showing = true;
  const F = value => fmt(value,1,' °F');
  const millis = value => fmt(value*1000,2,' ms');
  const frameAt = t => visual?.frames?.[String(t)] || visual?.frames?.[t+'.0'];
  const horizon = () => Number($('live-horizon').value);
  const text = (id,s) => {if ($(id).textContent!==s) $(id).textContent=s;};
  const observedAge = stamp => Number.isFinite(stamp) ? Math.max(0,clockNow()-stamp) : NaN;
  const clockNow = () => Number.isFinite(packet.server_at) ? packet.server_at+(performance.now()-received)/1000 : Date.now()/1000;

  function status() {
    const s=packet.status, f=packet.forecast, phase=s?.worker?.phase;
    const stale=observedAge(f?.issue)>600, disconnected=!!(requestFailed || s?.transport_error || observedAge(s?.checked_at)>42);
    let mode='WAITING', message='Waiting for the experimental worker handshake.';
    if (s && !s.capable) message='The enrolled desktop worker has not advertised live forecast support. Existing historical research remains available below.';
    else if (disconnected) {
      mode='DISCONNECTED';
      message='Forecast transport unavailable. Retained results keep their original issue time.';
    } else if (s?.quality?.reason) {
      mode=stale?'STALE':'WAITING'; message=s.quality.reason;
    } else if (phase==='running' && observedAge(s.worker.touched)<18) {
      mode='CUDA REPORTED RUNNING'; message='The latest desktop report shows a live forecast in progress.';
    } else if (phase==='waiting') {
      message=s.worker.reason || 'The CUDA worker is waiting for admission.';
    } else if (f && s?.quality?.at>f.issue) {
      mode='NEW OBSERVATION'; message='A newer qualified Tessie observation is awaiting CUDA publication.';
    } else if (f) {
      mode=stale?'STALE':'LATEST ISSUE';
      message=stale?'Retained experimental forecast. Input telemetry is stale.':
        'Forecast anchored to a measured Tessie reading. The window to its right is modeled under the stated conditions.';
    }
    const detail=s?.quality?.at ? `Last Tessie sample ${stamp(s.quality.at)} · ${F(s.quality.measured_f)}.` : '';
    tag('live-status-tag',mode,mode==='CUDA REPORTED RUNNING'?'active':mode==='LATEST ISSUE'?'':'waiting');
    text('live-message',[message,detail].filter(Boolean).join(' '));
  }

  function publishFrame() {
    document.dispatchEvent(new CustomEvent('lab:live-frame',{
      detail:{packet,visual,requestFailed,received}
    }));
  }

  async function poll() {
    if (document.hidden || fetching) return;
    fetching=true;
    try {
      const url='/api/research-lab/live'+(known===null?'':'?known='+encodeURIComponent(known));
      const res=await fetch(url,{cache:'no-store',signal:AbortSignal.timeout(4600)});
      if (!res.ok) throw new Error('Forecast feed unavailable');
      const data=await res.json(), next=data.forecast?.issue ?? null;
      const changed=next!==known || !!data.visualization;
      if (changed) visual=data.visualization || null;
      if (visual || next===null) known=next;
      const resolvedChanged=JSON.stringify(data.resolved)!==JSON.stringify(packet.resolved);
      const observedChanged=data.status?.quality?.at!==packet.status?.quality?.at;
      packet=data; received=performance.now(); requestFailed=false;
      status();
      publishFrame();
      if (changed || resolvedChanged || observedChanged) draw();
      if (changed && visual && showing && !reduced.matches) reveal($('live-canvas'));
    } catch {requestFailed=true;status();publishFrame();}
    finally {fetching=false;}
  }

  function thermalColors(ctx,x,y,r) {
    const light=ctx.createRadialGradient(x,y,5,x,y,r);
    light.addColorStop(0,'#4e69a04d');light.addColorStop(1,'#27396100');
    return light;
  }

  function blankLive(ctx,w,h) {
    ctx.fillStyle=thermalColors(ctx,w*.58,h*.47,Math.min(w*.5,h*.7));
    ctx.fillRect(0,0,w,h);
    const {quality}=packet.status||{};
    if (Number.isFinite(quality?.measured_f)) {
      line(ctx,[[w*.19,h*.54],[w*.81,h*.54]],'#4ca1bc70');
      marker(ctx,w*.5,h*.54,palette.teal,4);
      label(ctx,F(quality.measured_f),w*.5,h*.54-15,palette.teal,'center');
      label(ctx,'LAST TESSIE SAMPLE',w*.5,h*.54+29,palette.teal,'center');
    }
    label(ctx,'AWAITING A RETAINED CUDA FORECAST',w*.5,h*.75,'#b5bfe3','center');
  }

  function landscapeLive(ctx,w,h) {
    grid(ctx,w,h);
    const f=packet.forecast;
    if (!visual || !f) return blankLive(ctx,w,h);
    const mode=$('live-mode').value, H=horizon();
    const rows=Object.entries(visual.frames).map(([t,v])=>[Number(t),v]).filter(([t])=>t<=H).sort((a,b)=>a[0]-b[0]);
    if (!rows.length) return blankLive(ctx,w,h);
    if(mode==='posterior') return livePosterior(ctx,w,h,f);
    if(mode==='terrain'&&!flat) return terrainLive(ctx,w,h,rows,H);
    if(mode==='waterfall') return waterfall(ctx,w,h,rows);
    const obs=visual.observations, issue=f.issue;
    const yValues=[...obs.map(o=>o[1]),...rows.flatMap(([,p])=>[p.density.lo,p.density.hi])];
    const comparable=packet.production?.[H];
    if (comparable) yValues.push(comparable.mean);
    const alternative=$('live-branch').value==='both'?f.scenarios?.charge_interruption:null;
    if (alternative) for(const [t,p] of Object.entries(alternative)) if(+t<=H) yValues.push(...p.q);
    const lo=Math.floor((Math.min(...yValues)-.5)/2)*2, hi=Math.ceil((Math.max(...yValues)+.5)/2)*2;
    const left=43,right=w-23,top=43,bottom=h-49,anchor=left+(right-left)*.235;
    const t0=Math.min(-.02,(obs[0][0]-issue)/3600), t1=Math.max(H*1.045,comparable?(comparable.target_at-issue)/3600*1.02:0);
    const x=t=>t<0 ? anchor+(anchor-left)*t/-t0 : anchor+(right-anchor)*t/t1;
    const y=v=>bottom-(v-lo)/(hi-lo)*(bottom-top);
    const tint=ctx.createLinearGradient(left,0,right,0);
    tint.addColorStop(0,'#1056534e');tint.addColorStop(.235,'#11414746');tint.addColorStop(.236,'#1732514c');tint.addColorStop(1,'#351e6464');
    ctx.fillStyle=tint;ctx.fillRect(left,top,right-left,bottom-top);
    for (let i=0;i<=7;i++) {
      const v=lo+(hi-lo)*i/7;
      line(ctx,[[left,y(v)],[right,y(v)]],'#45618d63');
      label(ctx,fmt(v,0,'°'),left-6,y(v)+3,palette.label,'right');
    }
    const maxDensity=Math.max(.001,...rows.flatMap(([,v])=>v.density.mass.map(m=>m*v.density.mass.length/(v.density.hi-v.density.lo))));
    ctx.save();ctx.beginPath();ctx.rect(left,top,right-left,bottom-top);ctx.clip();
    if (mode!=='paths') rows.forEach(([t,v],i)=>{
      const minX=i?x((rows[i-1][0]+t)/2):x(t),maxX=rows[i+1]?x((rows[i+1][0]+t)/2):x(t);
      const d=v.density, step=(d.hi-d.lo)/d.mass.length;
      d.mass.forEach((m,j)=>{
        if(m<=0)return;
        ctx.fillStyle=`hsla(${190+t/H*74},94%,62%,${.78*Math.sqrt(m/step/maxDensity)})`;
        ctx.fillRect(minX,y(d.lo+(j+1)*step),maxX-minX+.55,y(d.lo+j*step)-y(d.lo+(j+1)*step)+.55);
      });
    });
    if (mode!=='paths') for (const [a,b,c] of [[0,6,'#7557eb3f'],[1,5,'#8b6ce947'],[2,4,'#cb99f058']]){
      const low=rows.map(([t,v])=>[x(t),y(v.q[a])]), high=rows.map(([t,v])=>[x(t),y(v.q[b])]);
      polygon(ctx,[...low,...high.slice().reverse()],c);
      line(ctx,low,'#aa9aef8c');line(ctx,high,'#aa9aef8c');
    }
    const maxPaths=mode==='paths'||w>=780?1200:420;
    const pathSkip=Math.max(1,Math.ceil(visual.paths.length/maxPaths));
    ctx.beginPath();
    for (let k=0;k<visual.paths.length;k+=pathSkip) {
      const p=visual.paths[k];
      for(let i=0;i<rows.length&&i<p.length;i++){
        const px=x(i*visual.path_step_hours), py=y(p[i]);
        if(i)ctx.lineTo(px,py);else ctx.moveTo(px,py);
      }
    }
    ctx.strokeStyle=mode==='paths'?'#a4c9ff68':'#8bd8ff23';ctx.lineWidth=.62;ctx.stroke();
    if(alternative){
      const paths=Object.entries(alternative).filter(([t])=>+t<=H).map(([t,p])=>[x(+t),y(p.mean)]);
      ctx.setLineDash([5,4]);line(ctx,[[anchor,y(rows[0][1].mean)],...paths],'#62efb1',1.8);ctx.setLineDash([]);
      paths.forEach(([a,b])=>marker(ctx,a,b,'#62efb1',3));
    }
    const mean=rows.map(([t,p])=>[x(t),y(p.mean)]);
    ctx.shadowColor='#ffb85b';ctx.shadowBlur=12;line(ctx,mean,palette.gold,2.2);ctx.shadowBlur=0;
    const measured=obs.map(o=>[x((o[0]-issue)/3600),y(o[1])]);
    line(ctx,measured,palette.teal,1.75);measured.forEach(([a,b])=>marker(ctx,a,b,palette.teal,2));
    if(comparable){
      const tx=x((comparable.target_at-issue)/3600), ty=y(comparable.mean);
      marker(ctx,tx,ty,'#e8dcff',5);
      label(ctx,`PROD ${F(comparable.mean)}`,tx-6,ty+15,'#e8dcff','right');
    }
    for (const t of [1,3,6].filter(t=>t<=H)) {
      const temp=f.forecast?.[t]?.mean;
      if (Number.isFinite(temp)) { marker(ctx,x(t),y(temp),palette.gold,3.5); label(ctx,F(temp),x(t)-5,y(temp)-11,palette.gold,'right'); }
    }
    const elapsed=observedAge(issue)/3600;
    if(elapsed>0&&elapsed<H){
      ctx.setLineDash([3,5]);line(ctx,[[x(elapsed),top],[x(elapsed),bottom]],'#c5dcfe9c');ctx.setLineDash([]);
    }
    ctx.restore();
    line(ctx,[[anchor,top],[anchor,bottom]],palette.teal,1.4);
    label(ctx,'MEASURED',left+3,top-11,palette.teal);
    label(ctx,'MODELED AFTER ISSUE',anchor+9,top-11,'#c5c0ff');
    if(elapsed>0&&elapsed<H) label(ctx,'NOW',x(elapsed)+5,top+15,'#e0edff');
    label(ctx,'ISSUE',anchor,bottom+18,palette.teal,'center');
    for(const t of [1,3,6].filter(t=>t<=H)) label(ctx,'+'+t+'h',x(t),bottom+18,palette.label,'center');
    label(ctx,alternative?'Green · charging interruption scenario':'Quantiles include observation noise',right,h-10,palette.label,'right');
  }

  function terrainLive(ctx,w,h,rows,H) {
    const lo=Math.min(...rows.map(([,f])=>f.density.lo)), hi=Math.max(...rows.map(([,f])=>f.density.hi));
    const density=(d,temp)=>{
      const step=(d.hi-d.lo)/d.mass.length, k=Math.floor((temp-d.lo)/step);
      return k>=0&&k<d.mass.length?d.mass[k]/step:0;
    };
    const points=rows.map(([t,{density:d}])=>Array.from({length:40},(_,i)=>{
      const temp=lo+(hi-lo)*i/39;
      return [t,temp,density(d,temp)];
    }));
    const peak=Math.max(.001,...points.flatMap(r=>r.map(p=>p[2]))), sn=Math.sin(angle), cs=Math.cos(angle);
    const scale=Math.min(w*.67,h*1.09)*zoom;
    const project=([t,temp,p])=>{
      const a=t/H-.5,b=(temp-lo)/(hi-lo)-.5,v=a*sn+b*cs;
      return [w*.51+scale*(a*cs-b*sn),h*.64+scale*.43*v-h*.34*zoom*Math.log1p(12*p/peak)/Math.log(13),v];
    };
    for(let i=0;i<=7;i++){
      const t=H*i/7,temp=lo+(hi-lo)*i/7;
      line(ctx,[project([t,lo,0]),project([t,hi,0])],'#6b99c152');
      line(ctx,[project([0,temp,0]),project([H,temp,0])],'#6b99c152');
    }
    const cells=[];
    for(let i=0;i<points.length-1;i++)for(let k=0;k<39;k++){
      const quad=[points[i][k],points[i+1][k],points[i+1][k+1],points[i][k+1]];
      const strength=quad.reduce((a,p)=>a+p[2],0)/(4*peak);
      if(strength<.008)continue;
      const projected=quad.map(project);
      cells.push({projected,strength,depth:projected.reduce((a,p)=>a+p[2],0),hue:174+110*i/points.length});
    }
    cells.sort((a,b)=>a.depth-b.depth);
    for(const {projected,strength,hue} of cells) {
      polygon(ctx,projected,`hsla(${hue},100%,${40+43*strength}%,${.17+.74*Math.sqrt(strength)})`);
      line(ctx,[...projected,projected[0]],`hsla(${hue},100%,74%,${.26+.66*Math.sqrt(strength)})`,.63);
    }
    const path=rows.map(([t,f])=>project([t,f.mean,density(f.density,f.mean)]));
    ctx.shadowColor='#ffb85b';ctx.shadowBlur=13;line(ctx,path,palette.gold,2);ctx.shadowBlur=0;
    for(const t of [0,1,3,6].filter(t=>t<=H)) {
      const [x,y]=project([t,lo,0]);
      label(ctx,t===0?'ISSUE':'+'+t+'h',x,y+15,palette.teal,'center');
    }
    label(ctx,'CUDA FORECAST · LOG-SCALED DENSITY HEIGHT · DRAG TO ROTATE',14,20);
    label(ctx,`Temperature ${F(lo)} to ${F(hi)} · density peak ${fmt(peak,3,' / °F')}`,14,h-12);
  }

  function waterfall(ctx,w,h,rows) {
    const frames=rows.filter(([t])=>Number.isInteger(t)), lo=Math.min(...frames.map(([,f])=>f.density.lo)),
      hi=Math.max(...frames.map(([,f])=>f.density.hi));
    const x=temp=>48+(temp-lo)/(hi-lo)*(w-83);
    for(let i=0;i<=6;i++){
      const t=lo+(hi-lo)*i/6, px=x(t);
      line(ctx,[[px,34],[px,h-36]],'#36558168');
      label(ctx,fmt(t,0,'°'),px,h-15,palette.label,'center');
    }
    const level=(h-91)/frames.length;
    frames.forEach(([t,f],i)=>{
      const d=f.density,p=Math.max(...d.mass,.001), bottom=56+i*level;
      const trace=d.mass.map((m,j)=>[x(d.lo+(d.hi-d.lo)*(j+.5)/d.mass.length),bottom-m/p*level*.69]);
      polygon(ctx,[[trace[0][0],bottom],...trace,[trace.at(-1)[0],bottom]],`hsla(${182+i*14},89%,63%,.25)`);
      line(ctx,trace,`hsl(${182+i*14},91%,69%)`,1.45);
      marker(ctx,x(f.mean),bottom,palette.gold,3);
      label(ctx,t===0?'Issue':'+'+t+'h',15,bottom+2,palette.label);
    });
    label(ctx,'WEIGHTED TEMPERATURE DENSITIES · EACH RIDGE SCALED TO ITS OWN PEAK',14,19);
  }

  function livePosterior(ctx,w,h,f) {
    const rows=visual.state || [];
    if(!rows.length) return blankLive(ctx,w,h);
    const low=Math.min(...rows.map(r=>r[0])), high=Math.max(...rows.map(r=>r[0])), max=Math.max(...rows.map(r=>r[3]),.000001);
    const x=k=>45+(k-.015)/.285*(w-72), y=t=>h-44-(t-low)/Math.max(.8,high-low)*(h-84);
    for(let i=0;i<=5;i++) {
      const k=.015+.285*i/5, t=low+(high-low)*i/5;
      line(ctx,[[x(k),36],[x(k),h-44]],'#567aa459'); label(ctx,fmt(k,2),x(k),h-24);
      line(ctx,[[45,y(t)],[w-27,y(t)]],'#43679347'); label(ctx,fmt(t,1,'°'),37,y(t)+3,palette.label,'right');
    }
    for(const [t,k,heat,weight,mass] of rows) {
      const a=limited(Math.sqrt(weight/max),0,1), r=1.65+Math.sqrt(Math.max(0,mass))*6, hue=190+limited(heat/5,0,1)*78;
      marker(ctx,x(k),y(t),`hsla(${hue},93%,65%,${.16+.82*a})`,r);
    }
    label(ctx,`ISSUE POSTERIOR · ${integer(rows.length)} SAMPLED STATES · ESS ${integer(f.diagnostics?.ess)}`,14,19);
    label(ctx,'Cooling coefficient · h⁻¹ · color follows inferred charging heat',w-14,h-8,palette.label,'right');
  }

  function drawTwin() {
    const {ctx,w,h}=surface('live-twin-canvas'), f=packet.forecast, step=Number($('live-slider').value)/4,
      mode=$('live-twin-mode').value, frame=frameAt(step), sensor=f?.sensors||{};
    const shown=mode==='measured'?f?.measured_f ?? packet.status?.quality?.measured_f:
      mode==='cold'?frame?.q[0]:mode==='warm'?frame?.q[6]:frame?.mean;
    text('live-twin-time',mode==='measured'?'Measured':step===0?'Issue':`+${step}h`);
    $('live-slider').disabled=!visual||mode==='measured';
    grid(ctx,w,h);
    const xx=w*.51, yy=h*.48, s=Math.min(w*.76,h*1.28), warm=Number.isFinite(shown)&&shown>=(f?.measured_f??shown);
    const accent=warm?'#ffd29a':'#72dffd', center=warm?'#784b74':'#235b92';
    const to=(a,b,z)=>[xx+(a-b)*s,yy+(a+b)*s*.39-z];
    const corners=[[-.43,-.22],[.43,-.22],[.43,.22],[-.43,.22]];
    const base=corners.map(c=>to(...c,0)), top=corners.map(c=>to(...c,s*.10));
    const glow=ctx.createRadialGradient(xx,yy,8,xx,yy,s*.68);
    glow.addColorStop(0,center+'cc');glow.addColorStop(1,'#12163200');
    ctx.fillStyle=glow;ctx.fillRect(0,0,w,h);
    polygon(ctx,[base[1],base[2],top[2],top[1]],'#2b3057');
    polygon(ctx,[base[2],base[3],top[3],top[2]],'#1d274b');
    polygon(ctx,top,center);
    ctx.shadowColor=accent;ctx.shadowBlur=10;line(ctx,[...top,top[0]],accent,1.65);ctx.shadowBlur=0;
    for(let i=1;i<11;i++){
      const t=-.43+i*.086;
      line(ctx,[to(t,-.22,s*.1),to(t,.22,s*.1)],accent+'55');
    }
    const beta=f?.diagnostics?.heat?.mean,k=f?.diagnostics?.retention?.mean;
    const heat=Number.isFinite(beta)?beta*f.power_kw:NaN;
    const loss=Number.isFinite(k)?k*(f.measured_f-f.ambient_f):NaN;
    const arrow=(left,y,text,color,reverse=false)=>{
      const a=left?12:w*.68,b=left?w*.33:w-13,end=reverse?a:b;
      ctx.shadowBlur=6;ctx.shadowColor=color;line(ctx,[[a,y],[b,y]],color,2);
      polygon(ctx,[[end,y],[end+(reverse?7:-7),y-3],[end+(reverse?7:-7),y+3]],color);
      ctx.shadowBlur=0;label(ctx,text,left?a:b,y-9,color,left?'left':'right');
    };
    if (heat>.005 && mode!=='measured') arrow(true,yy-36,'CHARGING HEAT',palette.gold);
    if (Math.abs(loss)>.005 && mode!=='measured') arrow(false,yy+47,loss>0?'TO AMBIENT':'FROM AMBIENT',palette.teal,loss<0);
    label(ctx,F(shown),xx,yy,accent,'center');
    if(mode!=='measured'&&frame) label(ctx,`95%  ${F(frame.q[0])} to ${F(frame.q[6])}`,xx,yy+18,'#cfe1ff','center');
    dl('live-twin-data',[
      ['Issue measurement',F(f?.measured_f)],['Module min / max',`${F(sensor.module_min_f)} / ${F(sensor.module_max_f)}`],
      ['Issue ambient',F(f?.ambient_f)],['Reported power',fmt(sensor.reported_kw,2,' kW')],
      ['Pack current / voltage',`${fmt(sensor.current_a,1,' A')} / ${fmt(sensor.voltage_v,0,' V')}`],
      ['State of charge',fmt(sensor.soc_pct,0,'%')],['Inferred cooling coefficient',fmt(k,3,' h⁻¹')],
      ['Inferred heat input / loss',`${fmt(heat,2,' °F/h')} / ${fmt(loss,2,' °F/h')}`]
    ]);
  }

  function below(d, threshold) {
    if(!d||!Number.isFinite(threshold))return NaN;
    const bin=(d.hi-d.lo)/d.mass.length;
    return limited(d.mass.reduce((acc,m,i)=>acc+m*limited((threshold-d.lo)/bin-i,0,1),0),0,1);
  }

  function draw() {
    cancelAnimationFrame(paint);
    if(document.hidden)return;
    paint=requestAnimationFrame(()=>{
      const f=packet.forecast, h=horizon(), mode=$('live-mode').value, p=f?.forecast?.[h], e=f?.execution;
      $('live-branch').options[1].disabled=!f?.scenarios?.charge_interruption;
      if($('live-branch').options[1].disabled)$('live-branch').value='base';
      $('live-flat').disabled=!visual||mode!=='terrain';
      const canRotate=!!visual&&mode==='terrain'&&!flat;
      $('live-zoom-in').disabled=$('live-zoom-out').disabled=!canRotate;
      $('live-canvas').toggleAttribute('data-rotate',canRotate);
      if(showing) {
        const {ctx,w,h:canvasHeight}=surface('live-canvas');
        landscapeLive(ctx,w,canvasHeight);
        drawTwin();
      }
      const probability=below(frameAt(h)?.density,$('live-threshold').valueAsNumber), worker=packet.status?.worker;
      const production=packet.production?.[h];
      const elapsed=observedAge(f?.issue), currentStep=Number.isFinite(elapsed)?Math.floor(elapsed/900)/4:NaN;
      dl('live-forecast-data',[
        ['Measured issue time',stamp(f?.issue)], ['Publication time',stamp(f?.published_at)],
        ['Current modeled mean · last 15-min checkpoint',F(currentStep>0 ? frameAt(currentStep)?.mean : f?.diagnostics?.temperature?.mean)],
        ['Runtime / operating scope',f?`${e?.backend} · ${f.scope}`:'—'],
        ['Particles / sampled paths',f?`${integer(f.population)} / ${integer(visual?.paths?.length)}`:'—'],
        ['New readings / weighted updates',f?`${integer(f.new_observations)} / ${integer(f.assimilation_updates)}`:'—'],
        ['Posterior initialization',f?(f.initialization?'Started new continuous segment':'Resumed retained posterior'):'—'],
        ['ESS / cumulative resamples',f?`${integer(f.diagnostics?.ess)} / ${integer(f.diagnostics?.resampling)}`:'—'],
        [`+${h}h experimental mean / median`,p?`${F(p.mean)} / ${F(p.q[3])}`:'—'],
        ['50 / 80 / 95% widths',p?[p.q[4]-p.q[2],p.q[5]-p.q[1],p.q[6]-p.q[0]].map(F).join(' / '):'—'],
        ['Below threshold · binned, uncalibrated',pct(probability)],
        ['Charging interruption mean',F(f?.scenarios?.charge_interruption?.[h]?.mean)],
        ['Production · same measured anchor',production?`${F(production.mean)} · ${clock(production.target_at)}`:'No same-anchor production issue retained'],
        ['CUDA kernel / total calculation',e?`${millis(e.kernel_seconds)} / ${millis(e.wall_seconds)}`:'—'],
        ['Assimilation and forecast throughput',fmt(e?.updates_per_second,0,' updates/s')],
        ['Device buffers',fmt(e?.allocated_bytes/1048576,2,' MiB')],
        ['Live worker / Ollama lease',`${worker?.phase||'unavailable'} / ${snapshot.desktop?.inference_lease===true?'active':snapshot.desktop?.inference_lease===false?'clear at snapshot':'unknown'}`]
      ]);
      const outcomes=packet.resolved||[];
      const key=JSON.stringify(outcomes);
      if($('live-outcomes').dataset.key!==key){
        $('live-outcomes').dataset.key=key;
        $('live-outcomes').replaceChildren(...outcomes.map(o=>row([
          `${stamp(o.stamp)} / +${o.hour}h`,F(o.temperature),F(o.particle),F(o.temperature-o.particle),
          o.temperature>=o.interval95[0]&&o.temperature<=o.interval95[1]?'Inside':'Outside',
          o.production&&Math.abs(o.production.target_at-o.at)<=300?F(o.production.mean):'—',F(o.physical),F(o.persistence)
        ])));
      }
      text('live-outcomes-message',outcomes.length?
        'Outcomes use retained issue-time forecasts and the first qualified timestamp in the target window. Actual conditions may differ from the issued scenario. Physical baseline uses fixed retention and zero heat.':
        'Waiting for verified Tessie temperatures at issued forecast targets.');
    });
  }

  const canvas=$('live-canvas');
  canvas.addEventListener('pointerdown',e=>{if(canvas.hasAttribute('data-rotate')){drag=e.clientX;canvas.setPointerCapture(e.pointerId);}});
  canvas.addEventListener('pointermove',e=>{if(drag!==null){angle+=(e.clientX-drag)*.013;drag=e.clientX;draw();}});
  for(const event of ['pointerup','pointercancel','lostpointercapture'])canvas.addEventListener(event,()=>{drag=null;});
  $('live-flat').addEventListener('click',()=>{
    flat=!flat;$('live-flat').setAttribute('aria-pressed',String(flat));$('live-flat').textContent=flat?'3D perspective':'Flatten';draw();
  });
  for(const [id,factor] of [['live-zoom-in',1.15],['live-zoom-out',1/1.15]])
    $(id).addEventListener('click',()=>{zoom=limited(zoom*factor,.65,1.8);draw();});
  for(const id of ['live-mode','live-horizon','live-branch','live-twin-mode'])
    $(id).addEventListener('change',draw);
  for(const id of ['live-slider','live-threshold'])$(id).addEventListener('input',draw);
  new IntersectionObserver(([entry])=>{showing=entry.isIntersecting;if(showing)draw();}).observe($('live-landscape'));
  new ResizeObserver(draw).observe(canvas.parentElement);
  document.addEventListener('visibilitychange',()=>{if(!document.hidden){poll();draw();}});
  setInterval(poll,5000);
  setInterval(()=>{if(showing&&!document.hidden){status();draw();}},15000);
  poll();draw();
})();

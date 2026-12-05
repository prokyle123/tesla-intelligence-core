'use strict';

const $ = id => document.getElementById(id);
const stamp = value => Number.isFinite(value) ? new Date(value * 1000).toLocaleString() : '—';
const clock = value => Number.isFinite(value) ? new Date(value * 1000).toLocaleTimeString() : '—';
const fmt = (v, decimals = 1, unit = '') => Number.isFinite(v) ? v.toLocaleString(undefined, {maximumFractionDigits:decimals, minimumFractionDigits:decimals}) + unit : '—';
const integer = v => fmt(v, 0);
const pct = v => fmt(Number.isFinite(v) ? v * 100 : NaN, 0, '%');
const hex = value => value ? value.slice(0, 12) : '—';
const names = {particle:'Particle filter', persistence:'Persistence',single_rate:'Physical model',median_residual:'Physical + residual',gap_ridge:'Gradient-dependent'};
const palette = {grid:'#28405f', label:'#a3b8d6', teal:'#63f2d6', gold:'#ffcf81', median:'#f0defe'};
const reduced = matchMedia('(prefers-reduced-motion: reduce)');
let snapshot = {}, viz = null, revision = null, hour = 6, histogram = null;
let scope = $('scope').value, chartKey = '', traceAt, sessionAt, monotonicAt, offline = false, loading = false;
let projection = 0, flat = false, tilt = .62, drag = null, projectionFrame = 0;
let landscapeDraw, sweepId = 0, reactorVisible = false, reactorTimer = 0, reactorMode = 'waiting';
let reel = new Set();
const limited = (n, lo, hi) => Math.max(lo, Math.min(hi, n));

function dl(id, entries) {
  const key = JSON.stringify(entries);
  if ($(id).dataset.key === key) return;
  $(id).dataset.key = key;
  $(id).replaceChildren(...entries.flatMap(([name,value]) => {
    const term = document.createElement('dt');
    const detail = document.createElement('dd');
    term.textContent = name;
    detail.textContent = value ?? '—';
    return [term,detail];
  }));
}

function surface(id) {
  const canvas = $(id);
  const w = canvas.clientWidth, h = canvas.clientHeight;
  const scale = Math.min(id === 'reactor' ? 1.25 : 1.75, window.devicePixelRatio || 1);
  if (canvas.width !== Math.round(w*scale) || canvas.height !== Math.round(h*scale)) {
    canvas.width = Math.round(w*scale);
    canvas.height = Math.round(h*scale);
  }
  const ctx = canvas.getContext('2d');
  ctx.setTransform(scale,0,0,scale,0,0);
  ctx.clearRect(0,0,w,h);
  ctx.font = '10px "DejaVu Sans Mono", monospace';
  return {ctx,w,h};
}

function line(ctx, coords, color, width = 1) {
  if (!coords.length) return;
  ctx.beginPath();
  coords.forEach(([x,y],i) => i ? ctx.lineTo(x,y) : ctx.moveTo(x,y));
  ctx.strokeStyle = color;
  ctx.lineWidth = width;
  ctx.stroke();
}

function label(ctx, value, x, y, color = palette.label, align = 'left') {
  ctx.fillStyle = color;
  ctx.textAlign = align;
  ctx.fillText(value,x,y);
}

function marker(ctx,x,y,color,r=3) {
  ctx.beginPath();
  ctx.arc(x,y,r,0,Math.PI*2);
  ctx.fillStyle = color;
  ctx.fill();
}

function grid(ctx,w,h) {
  ctx.strokeStyle = '#283d582a';
  ctx.lineWidth = 1;
  ctx.beginPath();
  for (let i=1; i<w/24; i++) {ctx.moveTo(i*24,0); ctx.lineTo(i*24,h);}
  for (let i=1; i<h/24; i++) {ctx.moveTo(0,i*24); ctx.lineTo(w,i*24);}
  ctx.stroke();
}

function polygon(ctx, coords, color) {
  if (!coords.length) return;
  ctx.beginPath();
  coords.forEach(([x,y],i) => i ? ctx.lineTo(x,y) : ctx.moveTo(x,y));
  ctx.closePath();
  ctx.fillStyle = color;
  ctx.fill();
}

function landscape() {
  const {ctx,w,h} = surface('landscape');
  landscapeDraw = null;
  grid(ctx,w,h);
  if (!viz) return;
  const frames = Object.entries(viz.frames).map(([t,f]) => [Number(t),f])
    .filter(([t]) => t <= hour).sort(([a],[b]) => a-b);
  const observed = viz.observations.map(p => [(p[0]-viz.issue)/3600,p[1]]);
  const actual = viz.targets?.[hour];
  const targetHour = actual ? (actual[0]-viz.issue)/3600 : hour;
  const pathsAtHorizon = viz.paths.map(path => path.slice(0, Math.floor(hour/viz.path_step_hours)+1));
  const values = [...frames.flatMap(([,f]) => [f.density.lo, f.density.hi]),
    ...pathsAtHorizon.flat(), ...observed.map(p => p[1])];
  if (actual) values.push(actual[1]);
  const lo = Math.floor((Math.min(...values)-.8)/2)*2;
  const hi = Math.ceil((Math.max(...values)+.8)/2)*2;
  const left = w < 520 ? 37 : 58, right = w-16, top = 44, bottom = h-48;
  // Give the often-short assimilation window readable width. Label each time scale explicitly.
  const ox = left+(right-left)*(w < 520 ? .26 : .24);
  const t0 = Math.min(observed[0][0], -.01), t1 = Math.max(targetHour, hour)*1.04;
  const x = t => t < 0 ? ox+(ox-left)*t/-t0 : ox+(right-ox)*t/t1;
  const y = temp => bottom-(temp-lo)/(hi-lo)*(bottom-top);
  const plot = (t,temp) => [x(t),y(temp)];

  const past = ctx.createLinearGradient(left,0,ox,0);
  past.addColorStop(0,'#0b303a40');
  past.addColorStop(1,'#1c675749');
  ctx.fillStyle = past;
  ctx.fillRect(left,top,ox-left,bottom-top);
  const future = ctx.createLinearGradient(ox,top,right,bottom);
  future.addColorStop(0,'#1b567737');
  future.addColorStop(.55,'#302e6c45');
  future.addColorStop(1,'#48317364');
  ctx.fillStyle = future;
  ctx.fillRect(ox,top,right-ox,bottom-top);
  const step = Math.max(1,Math.ceil((hi-lo)/7));
  for (let value = lo; value <= hi; value += step) {
    const py = y(value);
    line(ctx,[[left,py],[right,py]],palette.grid);
    label(ctx,String(value),left-7,py+3,palette.label,'right');
  }
  label(ctx,'°F',left-6,top-12,palette.label,'right');
  label(ctx,w < 475 ? 'MEASURED' : 'MEASURED HISTORY',left+5,top-14,palette.teal);
  label(ctx,w < 475 ? 'FORECAST' : 'PREDICTIVE PROBABILITY',ox+9,top-14,'#b8acfa');
  label(ctx,'ISSUE',ox,bottom+17,palette.teal,'center');
  const lookback = Math.abs(t0)*60;
  label(ctx,lookback < 1 ? '−'+Math.round(lookback*60)+'s' : '−'+Math.round(lookback)+'m',left,bottom+17);
  if (w >= 600) label(ctx,'Minutes before issue',left,h-9);
  label(ctx,'Hours from issue',right,h-9,palette.label,'right');
  for (const t of (hour === 1 ? [.25,.5,.75,1] : hour === 3 ? [1,2,3] : w < 520 ? [1,3,6] : [1,2,3,4,5,6])) {
    const px = x(t);
    line(ctx,[[px,top],[px,bottom]],t === hour ? '#a998ff83' : '#3a4a713d');
    label(ctx,'+'+t+'h',px,bottom+17,t === hour ? '#d8caff' : palette.label,'center');
  }
  ctx.save();
  ctx.beginPath();
  ctx.rect(left,top,right-left,bottom-top);
  ctx.clip();

  // Density is taken directly from backend probability bins. Each row keeps its physical temperature position.
  const peak = Math.max(.001,...frames.flatMap(([,f]) => f.density.mass.map(m => m/(f.density.hi-f.density.lo)*f.density.mass.length)));
  for (let i=0; i<frames.length; i++) {
    const [t,f] = frames[i], {lo: low,hi: high,mass} = f.density;
    const minX = i ? x((t+frames[i-1][0])/2) : x(t);
    const maxX = i < frames.length-1 ? x((t+frames[i+1][0])/2) : x(t);
    const bin = (high-low)/mass.length;
    const hue = Math.round(189+70*t/hour);
    mass.forEach((m,j) => {
      if (m <= 0) return;
      const py = y(low+(j+1)*bin);
      ctx.fillStyle = `hsla(${hue}, 97%, 63%, ${.68*Math.sqrt(m/bin/peak)})`;
      ctx.fillRect(minX,py,maxX-minX+.4,y(low+j*bin)-py+.45);
    });
  }
  const bands = [[0,6,'#604af142','#9a83eea0'],[1,5,'#8766ef48','#a795f3c0'],[2,4,'#ba8bef54','#e7b6f8d0']];
  for (const [a,b,fill,stroke] of bands) {
    const low = frames.map(([t,f]) => plot(t,f.q[a]));
    const high = frames.map(([t,f]) => plot(t,f.q[b]));
    polygon(ctx,[...low,...high.slice().reverse()],fill);
    line(ctx,low,stroke);
    line(ctx,high,stroke);
  }

  const paths = pathsAtHorizon.map(path => path.map((temp,i) => plot(i*viz.path_step_hours,temp)));
  // Draw sampled paths in one stroke to keep the steady-state canvas cheap.
  ctx.beginPath();
  for (const path of paths) path.forEach(([px,py],i) => i ? ctx.lineTo(px,py) : ctx.moveTo(px,py));
  ctx.strokeStyle = '#9de6ff27';
  ctx.lineWidth = .62;
  ctx.stroke();
  const mean = frames.map(([t,f]) => plot(t,f.mean));
  ctx.setLineDash([4,4]);
  line(ctx,frames.map(([t,f]) => plot(t,f.q[3])),palette.median,1.25);
  ctx.setLineDash([]);
  ctx.shadowColor = '#f4ab56';
  ctx.shadowBlur = 13;
  line(ctx,mean,palette.gold,2.2);
  ctx.shadowBlur = 0;
  line(ctx,[[ox,top],[ox,bottom]],'#68e7ffb8',1.35);
  const readings = observed.map(p => plot(...p));
  line(ctx,readings,palette.teal,1.65);
  readings.forEach(([px,py]) => marker(ctx,px,py,palette.teal,1.55));
  for (const checkpoint of [1,3,6].filter(t => t <= hour)) {
    const frame = viz.frames[String(checkpoint)] || viz.frames[checkpoint+'.0'];
    if (!frame) continue;
    const [px,py] = plot(checkpoint,frame.mean);
    marker(ctx,px,py,'#ffcb8055',8);
    marker(ctx,px,py,palette.gold,3);
    // Keep the endpoint label clear of the right edge and the measurement.
    label(ctx,fmt(frame.mean,1,'°'),px-6,py-13,palette.gold,'right');
  }
  if (actual) {
    const [px,py] = plot(targetHour, actual[1]);
    marker(ctx,px,py,'#63f2d65d',8);
    marker(ctx,px,py,palette.teal,3.7);
    label(ctx,fmt(actual[1],1,'°')+' measured',px-7,py+16,palette.teal,'right');
  }
  ctx.restore();
  landscapeDraw = {ox,right,top,bottom,mean,paths};
}

function animateAssimilation() {
  cancelAnimationFrame(sweepId);
  const canvas = $('forecast-cursor');
  surface('forecast-cursor');
  if (!landscapeDraw || reduced.matches || document.hidden || !visible(canvas)) return;
  const start = performance.now();
  let last = 0;
  const draw = now => {
    const scene = landscapeDraw;
    if (!scene || document.hidden || reduced.matches || !visible(canvas)) {
      surface('forecast-cursor');
      return;
    }
    const t = Math.min(1,(now-start)/820);
    if (t === 1 || now-last >= 33) {
      last = now;
      const {ctx} = surface('forecast-cursor');
      if (t === 1) return;
      const limit = scene.ox + (scene.right-scene.ox)*(1-Math.pow(1-t,2));
      const glow = ctx.createLinearGradient(limit-58,0,limit+4,0);
      glow.addColorStop(0,'#6be3ff00');
      glow.addColorStop(1,`rgba(128,216,255,${.56*(1-t)})`);
      ctx.save();
      ctx.beginPath();
      ctx.rect(Math.max(scene.ox,limit-58),scene.top,Math.min(58,limit-scene.ox+1),scene.bottom-scene.top);
      ctx.clip();
      for (const path of scene.paths) line(ctx,path,glow,.7);
      line(ctx,scene.mean,glow,3);
      ctx.restore();
    }
    sweepId = requestAnimationFrame(draw);
  };
  sweepId = requestAnimationFrame(draw);
}

function posterior() {
  const {ctx,w,h} = surface('state');
  grid(ctx,w,h);
  if (!viz?.state?.length) return;
  const temps = viz.state.map(p => p[0]);
  const min = Math.floor(Math.min(...temps)), max = Math.max(min+1,Math.ceil(Math.max(...temps)));
  const charging = scope === 'level1';
  const project = (x,y,z) => {
    const a = x-.5, b = z-.5, depth = a*Math.sin(tilt)+b*Math.cos(tilt);
    const px = w*.5+(a*Math.cos(tilt)-b*Math.sin(tilt))*w*.62;
    const py = h*.67-y*h*.51+depth*h*.25;
    const fy = h-44-(charging?z:y)*(h-72);
    return [px+(34+x*(w-55)-px)*projection,py+(fy-py)*projection,depth];
  };
  for (let i=0; i<=5; i++) {
    const f = i/5;
    if (projection < .99) {
      const color = `rgba(93,154,208,${.40*(1-projection)})`;
      line(ctx,[project(f,0,0),project(f,0,1)],color);
      line(ctx,[project(0,0,f),project(1,0,f)],color);
    }
    if (projection > .01) {
      const color = `rgba(93,154,208,${.4*projection})`;
      line(ctx,charging?[project(0,0,f),project(1,0,f)]:[project(0,f,0),project(1,f,0)],color);
      line(ctx,charging?[project(f,0,0),project(f,0,1)]:[project(f,0,0),project(f,1,0)],color);
    }
  }
  if (projection < .99) {
    line(ctx,[project(0,0,0),project(0,1,0)],'#67d2dba8');
    label(ctx,`Pack ${min}–${max} °F`,11,18);
  }
  const highest = Math.max(.0000001,...viz.state.map(p => p[3]));
  const coords = viz.state.map(([temp,rate,heat,weight,mass]) => {
    const [x,y,z] = project((rate-.015)/.285,(temp-min)/(max-min),charging?heat/5:.5);
    return {x,y,z,relative:limited(weight/highest,0,1),mass};
  }).sort((a,b) => a.z-b.z);
  for (const {x,y,z,relative,mass} of coords) {
    const weight = Math.sqrt(relative);
    const hue = 245-68*weight;
    const radius = 1.35+Math.min(2,Math.sqrt(240*mass)*.61)+z*.48*(1-projection);
    if (weight > .64) marker(ctx,x,y,`hsla(${hue},95%,59%,.16)`,radius*2.5);
    marker(ctx,x,y,`hsla(${hue},91%,${48+26*weight}%,${.27+.61*weight})`,radius);
  }
  label(ctx,'Cooling rate · 0.015–0.30 h⁻¹',w/2,h-9,palette.label,'center');
  if (charging) label(ctx,'Charging heat · 0–5 °F/kWh',w/2,h-24,palette.label,'center');
  else if (projection > .99) label(ctx,`Pack ${min}–${max} °F`,11,18);
}

function density() {
  const {ctx,w,h} = surface('density');
  grid(ctx,w,h);
  if (!histogram) return;
  const {lo,hi,mass} = histogram.density;
  const actual = viz.targets?.[hour]?.[1];
  const low = Math.floor(Math.min(lo,actual ?? lo)*2)/2;
  const high = Math.ceil(Math.max(hi,actual ?? hi)*2)/2;
  const x = t => 33+(t-low)/Math.max(.5,high-low)*(w-49);
  const peak = Math.max(.001,...mass);
  const base = h-64, top = 24, y = v => base-v/peak*(base-top);
  for (let i=0; i<=4; i++) {
    const v = low+i*(high-low)/4;
    line(ctx,[[x(v),top],[x(v),base]],palette.grid);
    label(ctx,fmt(v,1,'°'),x(v),h-9,palette.label,'center');
  }
  const bin = (hi-lo)/mass.length;
  const fill = ctx.createLinearGradient(0,top,0,base);
  fill.addColorStop(0,'#8ac9ffca');
  fill.addColorStop(.56,'#766defad');
  fill.addColorStop(1,'#40317c44');
  const points = [];
  mass.forEach((value,i) => {
    const left=x(lo+i*bin), right=x(lo+(i+1)*bin), py=y(value);
    ctx.fillStyle = fill;
    ctx.fillRect(left,py,Math.max(.5,right-left-.55),base-py);
    points.push([left,py],[right,py]);
  });
  line(ctx,points,'#a9d8ff',1.15);
  const q = histogram.q;
  [[q[0],q[6],'#7d6acce0','95%'],[q[1],q[5],'#a684e9','80%'],[q[2],q[4],'#dbacf9','50%']].forEach(([a,b,color,name],i) => {
    const py = base+10+i*11;
    label(ctx,name,28,py+3,color,'right');
    line(ctx,[[x(a),py],[x(b),py]],color,2.1);
    line(ctx,[[x(a),py-3],[x(a),py+3]],color);
    line(ctx,[[x(b),py-3],[x(b),py+3]],color);
  });
  const rule = (t,color,width) => line(ctx,[[x(t),top],[x(t),base]],color,width);
  rule(q[3],palette.gold,2);
  ctx.setLineDash([4,4]);
  rule(histogram.mean,palette.median,1.5);
  ctx.setLineDash([]);
  if (Number.isFinite(actual)) rule(actual,palette.teal,1.5);
  label(ctx,'PROBABILITY / BIN',11,15);
  label(ctx,fmt(peak*100,1,'% peak'),w-10,15,palette.label,'right');
}

function visible(el) {
  const r = el.getBoundingClientRect();
  return r.bottom > 0 && r.top < innerHeight;
}

function reveal(el) {
  if (!reduced.matches && !document.hidden && visible(el)) {
    el.animate([{opacity:.48, transform:'translateY(2px)'},{opacity:1,transform:'none'}],
      {duration:410,easing:'ease-out'});
  }
}

const particles = Array.from({length:270}, (_,i) => {
  const theta = i*2.39996323;
  return [theta, .47+.46*Math.sqrt((i+.5)/270), Math.sin(i*8.87), i%5];
});
let reactorPhase = .35, reactorAt = 0, reactorLoad = 0, lastBatchAt;
let reactorScale = 0, reactorFlash = -Infinity;

function reactor(now) {
  reactorTimer = 0;
  const {ctx,w,h} = surface('reactor');
  if (!w || !h) return;
  const active = reactorMode === 'active';
  const moving = reactorVisible && !reduced.matches && !document.hidden && reactorMode !== 'offline';
  if (moving && reactorAt) reactorPhase += Math.min(100,now-reactorAt)*(active ? .0010+reactorLoad*.0018+reactorScale*.0008 : .00011);
  reactorAt = now;
  const cx = w/2, cy = h/2, radius = Math.min(w*.37,h*.43);
  const hue = active ? 187 : 259;
  const flash = moving ? Math.max(0,1-(now-reactorFlash)/1250) : 0;
  const glow = ctx.createRadialGradient(cx,cy,radius*.16,cx,cy,radius*1.34);
  glow.addColorStop(0,'#0c1025');
  glow.addColorStop(.56,`hsla(${hue},96%,58%,${active?.44:.24})`);
  glow.addColorStop(.79,`hsla(${hue},91%,53%,.12)`);
  glow.addColorStop(1,`hsla(${hue},84%,53%,0)`);
  ctx.fillStyle = glow;
  ctx.fillRect(0,0,w,h);
  line(ctx,[[12,cy],[w-12,cy]],'#856dbb2b');
  line(ctx,[[cx,12],[cx,h-12]],'#856dbb2b');
  const circle = (r,a,b,color,width=1) => {
    ctx.beginPath();
    ctx.arc(cx,cy,radius*r,a,b);
    ctx.strokeStyle = color;
    ctx.lineWidth = width;
    ctx.stroke();
  };
  for (const r of [.57,.73,.86,1,1.14]) circle(r,0,Math.PI*2,`hsla(${hue},85%,76%,.27)`);
  if (flash) circle(.68+.48*(1-flash),0,Math.PI*2,`rgba(110,241,255,${flash*.8})`,1.8);
  const outer = [];
  for (let i=0;i<=48;i++) {
    const a=2*Math.PI*i/48, x=Math.cos(a)*radius*1.15, z=Math.sin(a)*radius*.36;
    outer.push([cx+x*Math.cos(reactorPhase*.25)-z*Math.sin(reactorPhase*.25),
      cy+x*Math.sin(reactorPhase*.25)+z*Math.cos(reactorPhase*.25)]);
  }
  line(ctx,outer,active?'#88e0ff9d':'#9586dd58',1.35);
  for (let i=0; i<60; i++) {
    const a=i*Math.PI/30, r=i%5===0?1.06:1.095;
    line(ctx,[[cx+Math.cos(a)*radius*r,cy+Math.sin(a)*radius*r],
      [cx+Math.cos(a)*radius*1.12,cy+Math.sin(a)*radius*1.12]],i%5===0?'#d5c8ff81':'#9389ca49');
  }
  for (let i=0; i<3; i++) {
    const a = reactorPhase*(i%2 ? -.73 : 1)+i*2.35;
    circle(1-i*.084,a,a+(.48+i*.29)*Math.PI,`hsla(${hue+i*18},89%,74%,${active?.86:.45})`,i===0?2.3:1.2);
    ctx.beginPath();
    ctx.ellipse(cx,cy,radius*1.26,radius*(.30+i*.12),a*.35,0,Math.PI*2);
    ctx.strokeStyle = `hsla(${hue+i*22},90%,69%,.38)`;
    ctx.stroke();
  }
  const count = active ? Math.round(175+Math.max(reactorLoad,reactorScale)*95) : 104;
  // Batch decorative points by color. The count is deliberately separate from particle population.
  for (let color=0; color<5; color++) {
    ctx.beginPath();
    for (let i=color; i<count; i+=5) {
      const [angle,r,z] = particles[i];
      const a=angle+reactorPhase*(1.2-r);
      const x=cx+Math.cos(a)*r*radius*1.06;
      const y=cy+Math.sin(a)*r*radius*.92+z*radius*.06;
      const size=(active?.95:.69)+color*.14;
      ctx.moveTo(x+size,y);
      ctx.arc(x,y,size,0,Math.PI*2);
    }
    ctx.fillStyle = `hsla(${hue-18+color*19},93%,${61+color*6}%,${active?.78:.49})`;
    ctx.fill();
  }
  ctx.beginPath();
  ctx.arc(cx,cy,radius*.57,0,Math.PI*2);
  ctx.fillStyle = '#0b1022b8';
  ctx.fill();
  if (moving) reactorTimer = setTimeout(() => reactor(performance.now()),active?40:115);
}

function restartReactor() {
  clearTimeout(reactorTimer);
  reactorAt = 0;
  reactor(performance.now());
}

const strips = [
  ['gpu-util',1,'#6ee8f0',100], ['gpu-vram',2,'#a49aff'], ['gpu-thermal',4,'#edb880',100],
  ['gpu-watts',5,'#59f2c2'], ['gpu-mhz',6,'#7eb9ff']
];
function telemetry(traces, changed = false) {
  for (const [id,index,color,fixed] of strips) {
    const {ctx,w,h} = surface(id);
    const top = 4, bottom = h-5;
    line(ctx,[[0,top],[w,top]],'#34446f63');
    line(ctx,[[0,(top+bottom)/2],[w,(top+bottom)/2]],'#34446f63');
    line(ctx,[[0,bottom],[w,bottom]],'#34446f63');
    for (let i=1; i<6; i++) line(ctx,[[w*i/6,top],[w*i/6,bottom]],'#34446f4f');
    if (!traces.length) continue;
    const end = traces.at(-1)[0];
    const start = Math.min(end-60,traces[0][0]);
    const vals = traces.map(p => p[index]).filter(Number.isFinite);
    if (!vals.length) continue;
    const gpu = snapshot.desktop?.hardware?.latest?.gpu;
    const capacity = index === 2 ? traces.at(-1)[3] : index === 5 ? gpu?.power_limit_w : null;
    const ceiling = Math.max(fixed ?? capacity ?? Math.max(...vals)*1.12, ...vals, 1);
    const point = p => [(p[0]-start)/(end-start)*(w-8)+4,bottom-limited(p[index]/ceiling,0,1)*(bottom-top)];
    let previous;
    for (const p of traces) {
      if (!Number.isFinite(p[index])) {previous=null; continue;}
      const pos = point(p);
      const stroke = index === 1 && p[7] === true ? '#c3a1ff' : color;
      if (previous && p[0]-previous[0]<=40) {
        const prev = point(previous);
        polygon(ctx,[prev,pos,[pos[0],bottom],[prev[0],bottom]],stroke+'25');
        line(ctx,[prev,pos],stroke,1.35);
      } else marker(ctx,...pos,stroke,1);
      previous = p;
    }
    if (Number.isFinite(traces.at(-1)[index])) {
      const pos = point(traces.at(-1));
      marker(ctx,...pos,color+'55',4);
      marker(ctx,...pos,color,2);
    }
    const range = index === 1 ? '0–100%' : `0–${fmt(ceiling,0)} ${index===2?'MiB':index===4?'°C':index===5?'W':'MHz'}`;
    $(id).title = `${clock(start)} – ${clock(end)} · ${range} · gaps >40 s are unconnected`;
    if (changed && !reduced.matches) {
      $(id).parentNode.classList.remove('sampled');
      $(id).parentNode.offsetWidth;
      $(id).parentNode.classList.add('sampled');
    }
  }
}

function tag(id,text,tone) {
  $(id).textContent = text;
  $(id).dataset.tone = tone || '';
}

const isAge = (at, now, seconds) => Number.isFinite(at) && now-at >= -5 && now-at <= seconds;
function liveState(now) {
  const desktop = snapshot.desktop || {}, system = desktop.particle || {};
  const worker = desktop.worker || {}, sample = desktop.hardware?.latest || {}, gpu = sample.gpu || {};
  const workerFresh = !offline && !snapshot.stale && isAge(worker.at,now,43);
  const gpuFresh = !offline && !snapshot.stale && isAge(sample.at,now,46);
  const lease = workerFresh && desktop.inference_lease === true;
  const jobs = system.jobs || [];
  const activeJob = jobs.find(j => j.state === 'running' && j.objective === worker.reason);
  const batch = system.last_batch;
  const work = batch?.execution || {};
  const gpuLoad = gpuFresh && Number.isFinite(gpu.utilization_pct) ? gpu.utilization_pct : 0;
  let state = 'waiting';
  if (offline || snapshot.stale && snapshot.connected_at) state = 'offline';
  else if (workerFresh && worker.state === 'active') state = 'active';
  else if (lease) state = 'leased';
  else if (workerFresh && worker.state === 'idle') state = 'idle';
  else if (workerFresh && worker.state === 'standby') state = 'standby';
  const active = state === 'active';
  const particleJob = active ? activeJob : null;
  const population = particleJob?.config.population;
  const progress = particleJob?.total ? particleJob.done/particleJob.total : 0;
  const matchingBatch = particleJob && particleJob.id === batch?.job && isAge(batch.at,now,60);
  const throughput = matchingBatch ? work.updates_per_second : 0;
  const resampling = matchingBatch ? batch.diagnostics?.resampling : 0;
  reactorScale = active ? limited((Number.isFinite(population) ? Math.log2(population)/18 : 0)*.37+
    progress*.19+(Number.isFinite(throughput)&&throughput>0 ? Math.log10(throughput)/8 : 0)*.31+
    (Number.isFinite(resampling) ? Math.min(4,resampling)/4 : 0)*.13,0,1) : 0;
  const phase = active && gpuFresh && gpu.other_compute === false && !lease ? limited(gpuLoad/100,0,1) : 0;
  if (state !== reactorMode || phase !== reactorLoad || !reactorTimer && reactorVisible) {
    reactorMode = state;
    reactorLoad = phase;
    restartReactor();
  }
  tag('worker',state.toUpperCase(),state);
  $('population').textContent = integer(particleJob ? particleJob.config.population : batch?.config.population ?? snapshot.study?.config?.population);
  $('population-label').textContent = particleJob ? 'ACTIVE JOB POPULATION' : batch ? 'LAST DESKTOP BATCH POPULATION' :
    snapshot.study ? 'SELECTED REPLAY POPULATION' : 'PARTICLE POPULATION';
  const reason = offline ? 'Pi snapshot unavailable. Showing last received values.' :
    state === 'offline' ? 'Desktop snapshot is stale. Waiting for synchronization.' :
    state === 'leased' ? 'Enrolled inference lease holds the GPU slot.' :
    workerFresh ? worker.reason || 'Waiting for desktop research' : 'Waiting for a fresh desktop worker sample';
  $('reactor-reason').textContent = reason;
  dl('compute', [
    ['Active particle backend',particleJob?.backend],
    ['Last batch backend',work.backend], ['Throughput · last batch',fmt(work.updates_per_second,0,' updates/s')],
    ['GPU kernel · last batch',fmt(work.kernel_seconds*1000,2,' ms')], ['Batch elapsed',fmt(work.wall_seconds*1000,1,' ms')],
    ['Paired CPU visit',fmt(work.reference_wall_seconds*1000,1,' ms')], ['Last batch',stamp(batch?.at)]
  ]);
  if (batch?.at !== lastBatchAt) {
    if (Number.isFinite(lastBatchAt)) {
      reveal($('compute'));
      if (active && matchingBatch) reactorFlash = performance.now();
    }
    lastBatchAt = batch?.at;
  }
  const link = offline ? 'Pi snapshot unavailable' : snapshot.stale ? 'Desktop link stale' :
    snapshot.transport_error ? 'Pi linked · sync retry' : snapshot.connected_at ? 'Pi · desktop linked' : 'Connecting to Pi';
  $('connection').textContent = link;
  $('beacon').classList.toggle('live',!!snapshot.connected_at&&!snapshot.stale&&!offline&&!snapshot.transport_error);
  const gpuState = lease ? 'LEASED' : !gpuFresh ? (sample.at ? 'STALE' : 'WAITING') :
    gpu.other_compute === true ? 'SHARED LOAD' : Number.isFinite(gpu.utilization_pct) ? (gpuLoad>0?'ACTIVE':'IDLE') : 'WAITING';
  tag('gpu-state',gpuState,gpuState.toLowerCase());
  $('gpu-pct').textContent = fmt(gpu.utilization_pct,0,'%');
  $('gpu-mem').textContent = Number.isFinite(gpu.used_mib) ? `${integer(gpu.used_mib)}/${integer(gpu.total_mib)} MiB` : '—';
  $('gpu-temp').textContent = fmt(Number.isFinite(gpu.temperature_c) ? gpu.temperature_c*1.8+32 : NaN,1,' °F');
  $('gpu-power').textContent = fmt(gpu.power_w,1,' W');
  $('gpu-clock').textContent = fmt(gpu.clock_mhz,0,' MHz');
  const traces = desktop.hardware?.traces || [];
  if (sample.at !== traceAt) {
    telemetry(traces,Number.isFinite(traceAt));
    traceAt = sample.at;
  }
  const duration = traces.length ? Math.max(0,(traces.at(-1)[0]-traces[0][0])/60) : 0;
  $('gpu-source').textContent = sample.at ?
    `${gpuFresh?'Sampled':'Last received'} ${stamp(sample.at)} · ${fmt(duration,0,' min')} trace · whole device` :
    'Waiting for desktop GPU telemetry';
  dl('hardware', [
    ['Device',gpu.model], ['Architecture',gpu.architecture && `${gpu.architecture} · SM ${gpu.capability}`],
    ['Inference lease',workerFresh ? desktop.inference_lease===true?'Active':desktop.inference_lease===false?'Clear':'—' : 'Unknown'],
    ['Ollama · sampled VRAM',fmt(gpu.ollama_mib,0,' MiB')],
    ['Competing GPU compute',gpu.other_compute===true?'Detected at sample':gpu.other_compute===false?'Clear at sample':'—']
  ]);
  renderActivity(system,activeJob && active ? activeJob : null,reason);
}

function science() {
  histogram = viz?.frames[String(hour)] || viz?.frames[hour+'.0'];
  const diag = snapshot.study?.diagnostics || {};
  $('land-empty').textContent = loading ? 'Loading verified Tessie evidence…' : 'No verified Tessie replay for this condition';
  $('land-empty').hidden = !!viz;
  $('state-empty').hidden = !!viz?.state?.length;
  $('density-empty').hidden = !!histogram;
  $('projection').disabled = !viz?.state?.length;
  $('issue-stamp').textContent = viz ? 'Replay issue · '+stamp(viz.issue) : 'No forecast issue';
  $('path-count').textContent = viz ? `· ${integer(viz.paths.length)} of ${integer(viz.available_paths)} paths` : '';
  $('land-caption').textContent = viz ?
    `${snapshot.visual_backend || 'Particle'} replay · Tessie API readings · Latent path samples and predictive observation intervals · Frozen issue-time ambient and charging power` :
    'A timestamp-verified passive visit is required for a replay.';
  $('state-count').textContent = viz?.state?.length ? `${integer(viz.state.length)} sampled states` : '';
  $('state-caption').textContent = flat ? 'Flat projection · Point size follows sample multiplicity' :
    'Drag to rotate · Point size follows sample multiplicity';
  $('median').textContent = histogram ? fmt(histogram.q[3],1,' °F') : '—';
  $('density-title').textContent = histogram ? `+${hour}h weighted median` : 'Conditional forecast';
  $('density-caption').textContent = histogram ?
    `Mean ${fmt(histogram.mean,2,' °F')} · Measured ${fmt(viz.targets?.[hour]?.[1],2,' °F')} · 50 / 80 / 95% widths ${[histogram.q[4]-histogram.q[2],
      histogram.q[5]-histogram.q[1],histogram.q[6]-histogram.q[0]].map(v => fmt(v,2)).join(' / ')} °F` :
    'Weighted forecast probability per temperature bin';
  $('ess').textContent = diag.particles ? pct(diag.ess/diag.particles)+' ESS' : '—';
  $('ess-meter').value = diag.particles ? diag.ess/diag.particles : 0;
  dl('filter',[
    ['Replay score backend',snapshot.study?.backend], ['Posterior ESS',integer(diag.ess)], ['Minimum pre-resample ESS',integer(diag.ess_min)],
    ['Maximum normalized weight',fmt(diag.max_weight*100,3,'%')], ['Resampling events',integer(diag.resampling)],
    ['Assimilated updates',integer(diag.updates)], ['Last Tessie reading',stamp(diag.last_observation)],
    ['Log predictive density',fmt(diag.log_predictive_density,3)],
    ['Cooling rate · 95%',diag.retention ? `${fmt(diag.retention.q[0],3)}–${fmt(diag.retention.q[6],3)} h⁻¹` : '—'],
    ['Effective heat · 95%',diag.heat ? `${fmt(diag.heat.q[0],2)}–${fmt(diag.heat.q[6],2)} °F/kWh` : '—']
  ]);
  landscape();
  posterior();
  density();
}

function row(values,heading=false) {
  const element=document.createElement('tr');
  for (const value of values) {
    const cell=document.createElement(heading?'th':'td');
    cell.textContent=value;
    element.append(cell);
  }
  return element;
}
let scoreKey;
function renderScores() {
  const study = snapshot.study, result = study?.result, receipt = snapshot.verification;
  const scores = result?.scores?.[hour] || {};
  const cudaRuns = (snapshot.desktop?.particle?.jobs || []).filter(j => j.scope === scope && j.result && j.config.hours >= hour)
    .sort((a,b) => a.config.population-b.config.population);
  const runs = cudaRuns.length ? cudaRuns : Object.entries(snapshot.benchmark?.runs || {})
    .map(([population,result]) => ({config:{population:Number(population)},result}));
  const suggested = (cudaRuns.length ? snapshot.sizing : snapshot.benchmark?.sizing)?.[hour];
  const key = JSON.stringify([result, receipt, hour, runs, suggested, study?.backend]);
  if (key === scoreKey) return;
  scoreKey = key;
  tag('verification',receipt?.status?.replaceAll('_',' ') || (result ? `${study.backend} REPLAY` : 'AWAITING REPLAY'),
    receipt?.status === 'VERIFIED_CUDA' ? 'active' : receipt?.status === 'DISAGREEMENT' ? 'waiting' : '');
  $('replay-status').textContent = result ? `${integer(result.visits)} matched visits` : 'Awaiting replay';
  $('cohort').textContent = result ?
    `+${hour}h retrospective · ${result.visits} independent visits · ${result.days} UTC days · ${result.prospective ?? '—'} prospective in this study` :
    'Waiting for completed historical scoring for this condition.';
  $('scores').replaceChildren(...Object.entries(names).map(([id,name]) => {
    const s = scores[id] || {}, intervals = s.intervals || {};
    return row([name,fmt(s.mae_f,2,' °F'),fmt(s.rmse_f,2,' °F'),fmt(s.bias_actual_minus_forecast_f,2,' °F'),
      ...[50,80,95].map(level => intervals[level] ? `${pct(intervals[level].coverage)} · ${fmt(intervals[level].width_f,2,' °F')}` : '—')]);
  }));
  $('sizing').textContent = suggested ?
    `Development only · ${integer(suggested.population)} particles met the 0.25°F median and 0.50°F interval-width tolerances against ${integer(suggested.reference_population)} across matched visits.` : '';
  const target = $('benchmarks');
  target.replaceChildren();
  if (!runs.length) return;
  const table = document.createElement('table'), header = table.createTHead(), body = table.createTBody();
  header.append(row(['Development convergence','Endpoint','95% width',cudaRuns.length?'CUDA updates/s':'Pi CPU updates/s',
    cudaRuns.length?'Paired CPU visit':'Batch elapsed'],true));
  for (const {config,result} of runs) {
    const bounds = result.convergence?.[hour], batch = result.execution || {};
    body.append(row([integer(config.population),fmt(bounds?.mean_endpoint_f,2,' °F'),fmt(bounds?.mean_95_width_f,2,' °F'),
      integer(batch.updates_per_second),fmt((cudaRuns.length ? batch.reference_wall_seconds : batch.wall_seconds)*1000,1,' ms')]));
  }
  target.append(table);
}

let feedKey;
function renderActivity(system,activeJob,reason) {
  const jobs = system.jobs || [], counts = system.counts || {}, worker = snapshot.desktop?.worker;
  const queued = jobs.find(j => j.state === 'queued');
  const job = activeJob || queued || jobs.find(j => j.id === system.last_batch?.job) || snapshot.study;
  const latest = snapshot.pi?.forecast_events || [];
  $('prospective-status').textContent = latest.length ? 'Outcomes in Pi ledger' : 'Awaiting verified outcomes';
  tag('queue',system.protocol ? `${counts.queued ?? 0} QUEUED · ${counts.completed ?? 0} COMPLETE` : 'PI REPLAY');
  dl('research',[
    ['Study',job?.config.study], ['Objective',job?.objective], ['Job stage',job?.state], ['Dataset',hex(job?.dataset)],
    ['Experiment',hex(job?.id)], ['Failed jobs',system.protocol ? integer(counts.failed ?? 0) : '—'],
    ['Last successful sync',stamp(snapshot.connected_at)], ['Worker status',reason]
  ]);
  $('checkpoints').hidden = !(job?.total > 0);
  if (job?.total > 0) {
    $('checkpoint-count').textContent = `${integer(job.done)} / ${integer(job.total)}`;
    $('checkpoint-progress').max = job.total;
    $('checkpoint-progress').value = job.done;
  }

  const events = [
    ...(snapshot.desktop?.events || []).map(e => ({...e,channel:'desktop',label:e.source || 'Desktop worker'})),
    ...(snapshot.pi?.events || []).map(e => ({...e,channel:'historical',label:'Historical · Pi replay'})),
    ...latest.map(e => ({...e,channel:'prospective',label:'Prospective · Pi outcome ledger'}))
  ];
  const failed = jobs.find(j => j.state === 'failed' && j.finished && j.error);
  if (failed) events.push({at:failed.finished,kind:'Failed experiment',detail:failed.error,
    channel:'desktop',label:'Desktop queue',evidence:failed.id});
  if (snapshot.connected_at) events.push({at:snapshot.connected_at,kind:'Desktop snapshot synchronized',
    detail:'Pi received the enrolled worker snapshot.',channel:'status',label:'Pi transport'});
  if (snapshot.transport_error && snapshot.checked_at) events.push({at:snapshot.checked_at,kind:'Synchronization retry pending',
    detail:'Last successful desktop snapshot is retained.',channel:'status',label:'Pi transport'});
  if (worker?.since && worker.state === 'idle') events.push({at:worker.since,kind:'Desktop worker idle',
    detail:worker.reason,channel:'status',label:'Desktop worker'});
  const study = snapshot.study, verification = snapshot.verification;
  if (verification) {
    const delta = verification.max_score_delta;
    events.push({kind:verification.status?.replaceAll('_',' '),detail:`${integer(verification.visits)} matched visits${Number.isFinite(delta) ? ' · max score delta '+delta.toExponential(2) : ''}`,
      channel:'historical',label:'Historical · CPU / CUDA receipt',evidence:verification.job});
  }
  if (Number.isFinite(study?.diagnostics?.resampling)) events.push({at:study.finished,
    kind:'Replay checkpoint diagnostics',detail:`${integer(study.diagnostics.updates)} assimilated readings · ${integer(study.diagnostics.resampling)} resampling events in the displayed checkpoint`,
    channel:'historical',label:'Historical · Selected study',evidence:study.id});
  events.sort((a,b) => (b.at || 0)-(a.at || 0));
  // Keep the selected receipt visible alongside the chronologically ordered events.
  const entries = events.filter(e => !e.at).concat(events.filter(e => e.at)).slice(0,32);
  const key = JSON.stringify(entries);
  if (key === feedKey) return;
  feedKey = key;
  const next = new Set();
  const items = entries.map(e => {
    const id = JSON.stringify([e.at,e.kind,e.detail,e.evidence,e.channel]);
    const li=document.createElement('li'), meta=document.createElement('small'), title=document.createElement('b');
    li.dataset.kind=e.channel;
    if (reel.size && !reel.has(id)) li.classList.add('arrived');
    next.add(id);
    meta.textContent=[Number.isFinite(e.at) ? clock(e.at) : null,e.label,e.evidence ?
      (/^[a-f0-9]{24,}$/i.test(e.evidence) ? hex(e.evidence) : e.evidence) : null].filter(Boolean).join(' · ');
    title.textContent=e.kind;
    li.append(meta,title,document.createTextNode(e.detail || ''));
    return li;
  });
  if (!items.length) {
    const li=document.createElement('li');
    li.textContent='Waiting for research events.';
    items.push(li);
  }
  const list = $('events');
  const scroll = list.scrollTop;
  list.replaceChildren(...items);
  list.scrollTop = scroll;
  reel = next;
}

function render() {
  const supported = [1,3,6].filter(h => h <= (snapshot.study?.config?.hours || 0));
  if (!supported.includes(hour)) hour = supported.at(-1) || 6;
  if ($('horizon').dataset.hours !== supported.join(',')) {
    $('horizon').replaceChildren(...(supported.length ? supported : [hour]).map(n => new Option(n+' '+(n===1?'hour':'hours'),n)));
    $('horizon').dataset.hours = supported.join(',');
  }
  $('horizon').value = hour;
  $('horizon').disabled = !supported.length;
  const next = JSON.stringify([scope,revision,hour,loading,snapshot.study?.id,snapshot.study?.diagnostics]);
  if (next !== chartKey) {
    const changed = !!chartKey;
    chartKey = next;
    science();
    if (changed || viz) {
      animateAssimilation();
      reveal($('landscape'));
      reveal($('density'));
      reveal($('state'));
    }
  }
  renderScores();
  tick();
  document.dispatchEvent(new Event('lab:update'));
}

function tick() {
  const now = Number.isFinite(sessionAt) ? sessionAt+(performance.now()-monotonicAt)/1000 : Date.now()/1000;
  liveState(now);
  document.dispatchEvent(new Event('lab:heartbeat'));
}

let request, refreshTimer;
async function refresh() {
  clearTimeout(refreshTimer);
  if (document.hidden || request) return;
  const controller = new AbortController();
  const selected = scope;
  request = controller;
  const timeout = setTimeout(() => controller.abort(),6000);
  try {
    const query = new URLSearchParams({view:'workstation',scope:selected});
    if (revision) query.set('known',revision);
    const response = await fetch('/api/research-lab?'+query,{cache:'no-store',signal:controller.signal});
    if (!response.ok) throw new Error('Snapshot '+response.status);
    const data = await response.json();
    if (selected !== scope) return;
    if (data.scope !== selected || !Number.isFinite(data.server_at)) throw new Error('Unexpected snapshot');
    if (data.visual_revision !== revision) viz = data.visualization || null;
    revision = data.visual_revision;
    snapshot = data;
    sessionAt = data.server_at;
    monotonicAt = performance.now();
    offline = false;
    loading = false;
    render();
  } catch {
    if (request === controller && selected === scope) {
      offline = true;
      if (!viz) $('land-empty').textContent = 'Waiting for a Pi snapshot…';
      tick();
    }
  } finally {
    clearTimeout(timeout);
    if (request === controller) {
      request = null;
      refreshTimer = setTimeout(refresh,offline?8000:12000);
    }
  }
}

$('scope').addEventListener('change',() => {
  scope = $('scope').value;
  if (request) request.abort();
  request = null;
  revision = null;
  viz = null;
  hour = 6;
  snapshot = {...snapshot,study:null,verification:null,benchmark:null,sizing:null};
  loading = true;
  render();
  refresh();
});
$('horizon').addEventListener('change',() => {hour=Number($('horizon').value); render();});
$('projection').addEventListener('click',() => {
  flat = !flat;
  $('projection').textContent = flat?'Perspective':'Flatten';
  $('projection').setAttribute('aria-pressed',String(flat));
  $('state-caption').textContent = flat ? 'Flat projection · Point size follows sample multiplicity' :
    'Drag to rotate · Point size follows sample multiplicity';
  cancelAnimationFrame(projectionFrame);
  const from = projection, to = flat?1:0, start = performance.now();
  const step = now => {
    const f = reduced.matches ? 1 : Math.min(1,(now-start)/300);
    projection = from+(to-from)*(1-Math.pow(1-f,3));
    posterior();
    if (f < 1) projectionFrame=requestAnimationFrame(step);
  };
  projectionFrame=requestAnimationFrame(step);
});
$('state').addEventListener('pointerdown',e => {
  if (flat || !viz?.state?.length) return;
  drag = e.clientX;
  e.currentTarget.setPointerCapture(e.pointerId);
});
$('state').addEventListener('pointermove',e => {
  if (drag==null || flat) return;
  tilt += (e.clientX-drag)*.012;
  drag = e.clientX;
  cancelAnimationFrame(projectionFrame);
  projection = 0;
  projectionFrame=requestAnimationFrame(posterior);
});
for (const name of ['pointerup','pointercancel','lostpointercapture']) $('state').addEventListener(name,() => {drag=null;});
new ResizeObserver(() => {
  landscape();
  posterior();
  density();
  telemetry(snapshot.desktop?.hardware?.traces || []);
  restartReactor();
}).observe(document.querySelector('main'));
const reactorObserver = new IntersectionObserver(([entry]) => {
  reactorVisible = entry.isIntersecting;
  restartReactor();
});
reactorObserver.observe($('reactor'));
reduced.addEventListener('change',restartReactor);
document.addEventListener('visibilitychange',() => {
  restartReactor();
  if (!document.hidden) {tick(); refresh();}
});
// Freshness expires even if a cached heartbeat is returned or a request stalls.
setInterval(() => {if (!document.hidden) tick();},4000);
refresh();

const controls=$('controls');
controls.command.addEventListener('change',()=>{
  $('mode-control').hidden=controls.command.value!=='mode';
  $('priority-control').hidden=controls.command.value!=='priority';
  $('limit-control').hidden=controls.command.value!=='limits';
});
controls.addEventListener('submit',async e=>{
  e.preventDefault();
  const action=controls.command.value;
  let value=null;
  if (action==='mode'||action==='priority') value=controls.elements[action].value;
  if (action==='limits') value={limit_c:(Number(controls.limit.value)-32)/1.8,vram_mb:Number(controls.vram.value),
    power_ceiling_w:Number(controls.power.value),rate_kwh:Number(controls.cost.value)};
  try {
    const response=await fetch('/api/research-lab/control',{method:'POST',
      headers:{'Content-Type':'application/json','X-GHOST-Research-Key':controls.key.value},
      body:JSON.stringify({action,value})});
    if (!response.ok) throw new Error('Command rejected ('+response.status+')');
    const result=await response.json();
    $('control-feedback').textContent='Queued · '+hex(result.id);
    controls.key.value='';
  } catch (error) {$('control-feedback').textContent=error.message;}
});

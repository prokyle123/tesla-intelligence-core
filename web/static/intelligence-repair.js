'use strict';
(()=>{
 const finite=x=>typeof x==='number'&&Number.isFinite(x),$=id=>document.getElementById(id);
 const when=t=>finite(t)?new Date(t*1000).toLocaleString():'unavailable';
 function speakable(ai,data,now=Date.now()/1000){
  return !!(ai&&data&&ai.status==='ready'&&ai.speech_allowed===true&&['LIVE','RECENT'].includes(ai.freshness)&&
   ai.provider==='local_qwen'&&ai.requested_model==='local_qwen'&&ai.vehicle_key===data.vehicle_key&&
   finite(ai.observed_at)&&now-ai.observed_at>=0&&now-ai.observed_at<=300&&
   finite(ai.at)&&ai.at>=ai.observed_at&&now-ai.at>=0&&now-ai.at<=3600&&
   finite(data.quality?.observed_at)&&data.quality.observed_at-ai.observed_at>=0&&data.quality.observed_at-ai.observed_at<=300&&
   data.quality?.fresh===true&&finite(data.quality.observed_at)&&now-data.quality.observed_at>=0&&now-data.quality.observed_at<=300&&
   finite(data.generated_at)&&now-data.generated_at>=0&&now-data.generated_at<=90&&typeof ai.text==='string'&&ai.text.length>0);
 }
 function put(id,value){const n=$(id);if(n&&n.textContent!==value)n.textContent=value;}
 function calibration(data){
  let panel=$('ghostCalibrationProgress');if(!panel){
   const parent=$('wiIntelligence');if(!parent)return;
   panel=document.createElement('details');panel.id='ghostCalibrationProgress';panel.open=true;
   const title=document.createElement('summary');title.textContent='Temperature range calibration progress';panel.append(title);
   const meta=document.createElement('p');meta.id='ghostCalibrationMeta';panel.append(meta);
   const read=document.createElement('button');read.type='button';read.textContent='Read calibration progress';read.onclick=()=>window.ghostWinterVoice?.readCalibration?.();panel.append(read);
   const wrap=document.createElement('div');wrap.className='ghost-calibration-scroll';
   const table=document.createElement('table');table.id='ghostCalibrationTable';wrap.append(table);panel.append(wrap);parent.append(panel);
  }
  const c=data.calibration||{},table=$('ghostCalibrationTable'),now=Date.now()/1000;
  const stale=!finite(c.evaluated_at)||now-c.evaluated_at<0||now-c.evaluated_at>7200;
  put('ghostCalibrationMeta',`${stale?'STALE / UNAVAILABLE':'RECENT'} · Last evaluated ${when(c.evaluated_at)}. Scored samples and qualifying days are separate requirements. Provisional planning bands are not validated ranges.`);
  const signature=JSON.stringify(c);if(table.dataset.signature===signature)return;table.dataset.signature=signature;table.replaceChildren();
  const head=document.createElement('tr');for(const label of ['Scenario / horizon','Scored / required','Days / required','Holdout','Status','Blockers']){const th=document.createElement('th');th.textContent=label;th.scope='col';head.append(th);}const thead=document.createElement('thead');thead.append(head);table.append(thead);
  const body=document.createElement('tbody');
  for(const g of c.groups||[]){const tr=document.createElement('tr');tr.dataset.calibrationStatus=g.status;
   const holdout=g.holdout_status==='PASSED'?`Passed · ${(g.holdout_coverage*100).toFixed(1)}% later-day coverage`:g.holdout_status||'Pending';
   for(const value of [`${String(g.scenario).replaceAll('_',' ')} · ${g.label==='coldest12'?'coldest within 12h':g.label.slice(1)+'h'}`,`${g.scored} / ${g.required_samples}`,`${g.days} / ${g.required_days}`,holdout,stale?'STALE · '+g.status:g.status,(g.blockers||[]).join('; ')||'Requirements satisfied']){const td=document.createElement('td');td.textContent=value;tr.append(td);}body.append(tr);
  }table.append(body);
 }
 function render(data){
  ensureRefreshButton();if(!data)return;const ai=data.ai||{},now=Date.now()/1000;
  let freshness=ai.freshness||'UNAVAILABLE';
  if(finite(ai.observed_at)&&now-ai.observed_at>300&&['LIVE','RECENT'].includes(freshness))freshness=now-ai.observed_at<=3600?'HISTORICAL':'STALE';
  if(!data.quality?.fresh||!finite(data.generated_at)||now-data.generated_at>90)freshness=ai.text?'STALE':'UNAVAILABLE';
  const hasLocal=ai.status==='ready'&&ai.provider==='local_qwen'&&ai.requested_model==='local_qwen'&&ai.vehicle_key===data.vehicle_key&&typeof ai.text==='string'&&ai.text.trim()&&finite(ai.observed_at)&&finite(ai.at);
  const lead=hasLocal&&ai.text?`${['HISTORICAL','STALE'].includes(freshness)?'Earlier local briefing — '+when(ai.observed_at)+'. ':''}${ai.text}`:
   (data.quality?.fresh?data.local_summary:'Current telemetry is unavailable. Historical analysis is retained with its snapshot time.');
  put('gaiSummary',lead||'Waiting for verified telemetry.');put('wiAI',lead||'Waiting for verified telemetry.');
  // Weather V1 is a separate, read-only explanation. It is never part of ai.text,
  // speakable(), or any voice/thermal/charging alert decision.
  const anchor=$('gaiSummary');let evidence=$('ghostWeatherV1');
  if(anchor&&!$('ghostWeatherV1Toggle')){
   const drawer=document.createElement('details');drawer.id='ghostWeatherV1Toggle';
   drawer.open=false;
   drawer.style.cssText='margin:9px 0 5px;border:1px solid rgba(70,202,189,.23);border-radius:8px;background:rgba(23,78,88,.13);';
   const trigger=document.createElement('summary');
   trigger.textContent='Weather Intelligence';
   trigger.title='Open the detailed weather and battery cooling comparison';
   trigger.style.cssText='cursor:pointer;display:list-item;padding:8px 12px;color:#87d9d4;font-weight:600;font-size:.86em;';
   if(!evidence){evidence=document.createElement('div');evidence.id='ghostWeatherV1';}
   evidence.style.cssText='padding:2px 12px 12px;color:#c8eceb;white-space:pre-wrap;font-size:.92em;line-height:1.55;';
   drawer.append(trigger,evidence);anchor.after(drawer);
  }
  if(evidence){
   const w=data.weather_insight||{};
   evidence.textContent=w.status==='ready'&&typeof w.text==='string'?
    `WEATHER INTELLIGENCE · READ-ONLY\n${w.text}\n${w.action||''}`:
    'WEATHER INTELLIGENCE · LEARNING\nWaiting for a continuous 35–90 minute parked observation with fresh telemetry. Existing alerts remain active.';
  }
  const label=`Local Qwen · ${freshness} · telemetry ${when(ai.observed_at)} · generated ${when(ai.at)}${hasLocal?' · cached briefing':''}`;
  // A compact, single-line header. Full timestamps remain available in the tooltip
  // and the expanded Winter Intelligence metadata, not a wrapping headline.
  const header=$('gaiState');
  if(header){
   const shortStatus=hasLocal?(freshness==='HISTORICAL'?'Qwen · History':
     freshness==='LIVE'||freshness==='RECENT'?'Qwen · Live':
     freshness==='STALE'?'Qwen · Stale':'Qwen · '+freshness.toLowerCase()):'Qwen · Unavailable';
   header.textContent=shortStatus;
   header.title=label;
   header.setAttribute('aria-label',label);
  }
  put('wiAIMeta',label+(ai.request_status&&ai.request_status!=='ready'?` · latest request ${ai.request_status}`:''));
  if($('gvaReadAI'))$('gvaReadAI').title='Speak fresh verified vehicle and anomaly analysis; historical Qwen remains text-only';
  calibration(data);
 }
 let refreshing=false;
 async function requestRefresh(){
  if(refreshing)return;refreshing=true;
  try{const r=await fetch('/api/v3/winter-intelligence',{credentials:'same-origin',cache:'no-store',signal:AbortSignal.timeout(8000)});
   if(!r.ok)throw Error();const data=await r.json();window.ghostWinterIntelligence=data;render(data);
   put('gvaStatus','Local Qwen checked; new briefings arrive on the existing schedule.');}
  catch(_){put('gvaStatus','Local briefing check unavailable.');}finally{refreshing=false;}
 }
 function calibrationText(data){
  const c=data?.calibration,now=Date.now()/1000;
  if(!c||!finite(c.evaluated_at)||now-c.evaluated_at<0||now-c.evaluated_at>7200||c.vehicle_key!==data.vehicle_key)return 'Current calibration progress is unavailable or stale. Please check the dashboard.';
  const groups=(c.groups||[]).filter(g=>g.scenario===data.scenario);
  if(!groups.length)return 'No passive parked scenario is currently verified. Calibration progress for all scenarios is shown on the dashboard.';
  return groups.map(g=>`${g.scenario.replaceAll('_',' ')}, ${g.label==='coldest12'?'coldest within twelve hours':g.label.slice(1)+' hour'}: ${g.scored} of ${g.required_samples} scored forecasts across ${g.days} of ${g.required_days} qualifying days. ${g.status.replaceAll('_',' ').toLowerCase()}.`).join(' ');
 }
 window.GhostAnalysis={speakable,render,requestRefresh,calibrationText};
 function ensureRefreshButton(){const actions=document.querySelector?.('#gaiDock .gaiActions');if(actions&&!$('ghostRefreshAnalysis')){const button=document.createElement('button');button.id='ghostRefreshAnalysis';button.type='button';button.textContent='Check local Qwen';button.onclick=requestRefresh;actions.append(button);}}
 setInterval(()=>render(window.ghostWinterIntelligence),10000);
})();

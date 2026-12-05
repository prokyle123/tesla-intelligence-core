'use strict';

(() => {
  const root=$('network-fabric'), canvas=$('network-base');
  root.hidden=false;
  $('inference-theater').hidden=true;
  document.querySelector('.brand strong span').textContent='V7.1';
  document.querySelector('.brand-context').textContent='Living Intelligence Network';
  document.querySelector('.command-brand').textContent='GHOST V7.1';
  const oldLink=document.querySelector('nav a[href="#inference-theater"]');
  oldLink.href='/research-lab/theater'; oldLink.textContent='V6.3 theater';

  $('network-title').textContent='Computational Intelligence';
  root.querySelector('.network-head .eyebrow').textContent='GHOST V7.1 · Inference and model discovery';
  const tools=root.querySelector('.network-tools');
  const speed=document.createElement('select'), speedWrap=document.createElement('label');
  for(const [title,n] of [['Slow',1],['2×',2],['4×',4]]) speed.add(new Option(title,n));
  speedWrap.append('Playback speed',speed);tools.insertBefore(speedWrap,$('network-out'));
  const colors={observed:'#68f7dc',model:'#a9a5ff',output:'#ffcf87',research:'#d9a5ff',verified:'#77f0cb',gate:'#e9bd82'};
  const labels={
    observation_received:'Observation received',measurement_qualified:'Measurement qualified',
    posterior_loaded:'Previous posterior loaded',particles_initialized:'Particles initialized',
    propagation_started:'Propagation started',propagation_completed:'Particle propagation completed',
    likelihood_evaluated:'Measurement likelihood evaluated',weights_updated:'Normalized particle weights updated',
    ess_calculated:'Effective sample size calculated',resampling_performed:'Resampling performed',
    posterior_updated:'Posterior updated',trajectory_started:'Forecast branch started',
    trajectory_progress:'Forecast propagation checkpoint',distribution_calculated:'Forecast distribution calculated',
    trajectories_generated:'Future trajectories generated',scenario_generated:'Conditional scenario generated',
    prediction_published:'Prediction published',actual_outcome_received:'Actual outcome received',
    prediction_error_evaluated:'Prediction error evaluated',computation_interrupted:'Computation interrupted'
  };
  const nodes=[
    ['tessie','Tessie telemetry',95,215,'observed'],['ambient','Issue-time ambient',90,335,'observed'],
    ['condition','Operating condition',110,446,'observed'],['weather','Future weather',95,91,'observed'],
    ['heat','Charging heat',264,332,'model'],['loss','Environmental exchange',264,440,'model'],
    ['pack','One pack state',367,384,'model'],['qualify','Qualification',245,216,'observed'],
    ['initialize','Posterior seed',380,103,'model'],['cuda','TITAN X',554,88,'research'],
    ['propagate','Propagation',449,229,'model'],['likelihood','Likelihood',571,172,'model'],
    ['weights','Weights',675,221,'model'],['ess','Effective sample size',665,333,'model'],
    ['resample','Resampling',574,403,'model'],['posterior','Posterior',786,310,'model'],
    ['physics','Thermal retention',412,495,'model'],
    ['future','Future trajectories',931,244,'output'],['distribution','Forecast distribution',1037,185,'output'],
    ['h1','+1 hour',1202,99,'output'],['h3','+3 hours',1300,180,'output'],['h6','+6 hours',1332,278,'output'],
    ['scenario','Interrupted charge',1114,359,'output'],['publish','Published issue',1268,410,'output'],
    ['outcome','Actual outcome',1230,505,'research'],['error','Forecast error',1352,514,'research'],
    ['research','Research scheduler',515,639,'research'],['archive','Development archive',1110,699,'research'],
    ['history','Tessie reconciliation',128,575,'observed'],['dataset','Frozen training cohort',272,703,'research'],
    ['eki','Ensemble inversion',670,650,'research'],['smc','SMC² · CPU prototype',292,811,'gate'],
    ['production','Production issue',1320,48,'verified'],['governance','Qualification barrier',1290,797,'gate'],
    ['receipt','Independent Pi receipt',1002,529,'verified'],['ollama','Ollama lease',795,83,'research']
  ].map(([id,label,x,y,lane])=>({id,label,x,y,lane}));
  const edges=[
    ['tessie','qualify'],['condition','qualify'],['ambient','loss'],['condition','heat'],
    ['tessie','pack'],['heat','pack'],['loss','pack'],['physics','loss'],['physics','pack'],['pack','propagate'],
    ['qualify','initialize'],['qualify','propagate'],['initialize','propagate'],['cuda','propagate'],
    ['propagate','likelihood'],['likelihood','weights'],['weights','ess'],['ess','resample'],['ess','posterior'],
    ['resample','posterior'],['posterior','future'],['posterior','physics'],['posterior','heat'],['future','distribution'],
    ['distribution','h1'],['distribution','h3'],['distribution','h6'],['future','scenario'],
    ['h1','publish'],['h3','publish'],['h6','publish'],['scenario','publish'],['publish','outcome'],
    ['outcome','error'],['publish','error'],['cuda','research'],['research','eki'],
    ['dataset','eki'],['tessie','history'],['cuda','ollama'],['archive','governance']
  ];
  let lastWeather=null,lastRecovery=null,platformData={}, researchTape=[], researchCursor=0, inflight=false, jobReplay=null, inspected=null;
  const workerEvent=raw=>{
    const match=raw.detail?.match(/^Iteration (\d+): objective ([\d.]+) → ([\d.]+)/);
    return {id:'r/'+raw.id,at:raw.at,origin:'desktop research',job:raw.evidence,
      kind:match?'research_iteration':/completed/i.test(raw.kind)?'research_completed':/failed|reject/i.test(raw.kind)?'research_rejected':'research_started',
      data:{title:raw.kind,detail:raw.detail,...(match?{iteration:+match[1],before:+match[2],after:+match[3]}:{})}};
  };
  async function platformPoll(){
    if(inflight||document.hidden)return;
    inflight=true;
    try{
      const r=await fetch('/api/research-lab/platform?after='+researchCursor,{cache:'no-store',signal:AbortSignal.timeout(4000)});
      if(!r.ok)return;
      const result=await r.json(), events=result.events||[], previous=researchCursor;
      platformData={context:result.context||platformData.context,retained:result.retained||platformData.retained};
      const weather=platformData.context?.weather?.at, recovery=platformData.context?.history?.last_request;
      if(platformSeen&&!replay&&!paused&&weather>lastWeather&&lastWeather)
        signal({kind:'weather_arrived',at:weather});
      if(platformSeen&&!replay&&!paused&&recovery?.inserted>0&&recovery.retrieved_at>lastRecovery&&lastRecovery)
        signal({kind:'history_recovered',at:recovery.retrieved_at});
      if(Number.isFinite(weather))lastWeather=weather;
      if(Number.isFinite(recovery?.retrieved_at))lastRecovery=recovery.retrieved_at;
      const seen=new Map(researchTape.map(e=>[e.id,e]));
      for(const e of events){const item=workerEvent(e);seen.set(item.id,item);researchCursor=Math.max(researchCursor,e.id);}
      researchTape=[...seen.values()].sort((a,b)=>a.at-b.at).slice(-120);
      if(previous&&events.length&&!replay&&!paused){highlighted=workerEvent(events.at(-1));signal(highlighted);}
      update();
    }catch{}finally{inflight=false;}
  }
  let objects=new Map(nodes.map(n=>[n.id,n])), jobsKey='';
  const mapping={
    weather_arrived:'weather',history_recovered:'history',observation_received:'tessie',measurement_qualified:'qualify',posterior_loaded:'initialize',particles_initialized:'initialize',
    propagation_started:'propagate',propagation_completed:'propagate',likelihood_evaluated:'likelihood',weights_updated:'weights',
    ess_calculated:'ess',resampling_performed:'resample',posterior_updated:'posterior',
    trajectory_started:'future',trajectory_progress:'future',trajectories_generated:'future',
    distribution_calculated:'distribution',scenario_generated:'scenario',prediction_published:'publish',
    actual_outcome_received:'outcome',prediction_error_evaluated:'error',computation_interrupted:'cuda',
    research_started:'research',research_completed:'archive',research_rejected:'research',research_iteration:'research'
  };
  const title=event=>labels[event?.kind]||event?.data?.title||'Recorded event';
  function fore(){
    if(!replay||jobReplay)return feed.packet?.forecast;
    const issued=historical?.forecast;
    if(!issued)return null;
    const stage=history.slice(0,position+1);
    if(stage.some(e=>e.kind==='prediction_published'))return issued;
    const predictions={};
    for(const e of stage){
      if(e.kind==='distribution_calculated'&&e.data.branch==='continued')
        predictions[e.data.horizon]={mean:e.data.mean_f,q:e.data.quantiles_f};
    }
    return {...issued,forecast:predictions,scenarios:stage.some(e=>e.kind==='scenario_generated')?issued.scenarios:{}};
  }
  const prod=()=>replay&&!jobReplay?historical?.production:feed.packet?.production;
  const number=T=>fmt(T,1,' °F');
  const set=(id,value)=>{if($(id).textContent!==value)$(id).textContent=value;};
  const limit=(v,a,b)=>Math.min(b,Math.max(a,v));
  let feed={}, recent=[], issues=[], history=[], historical=null, cursor=0, connected=false, traceCap=false, request=null;
  let replay=false, position=-1, timer=0, paused=false, pulse=null, latestWorkerEvent=0, workerEvents=[];
  let selected='tessie', highlighted=null, seenLog='', stageVisible=false, pendingPaint=0, anim=0, pan=null, loadToken=0;
  let camera={zoom:1,x:0,y:0}, lastWidth=0, renderQuality=1;

  function makeJobs(){
    const models=(snapshot.desktop?.discovery?.jobs||[]).map(j=>({...j,config:{...j.config,study:j.config.family,population:j.config.ensemble}}));
    const jobs=models.slice(0,4);
    const signature=jobs.map(j=>[j.id,j.state,j.done,j.total]).join('|');
    if(jobsKey!==signature){
      jobsKey=signature;
      objects=new Map(nodes.map(n=>[n.id,n]));
      jobs.forEach((job,i)=>{
        const x=592+i*137,y=776;
        objects.set('job-'+job.id,{id:'job-'+job.id,label:`${job.config.study} · ${integer(job.config.population)}`,x,y,lane:'research',job});
      });
    }
    for(const record of (snapshot.desktop?.events||[])){
      if(!Number.isFinite(record.at)||!record.kind||record.kind.includes('CUDA experimental forecast')||models.some(j=>j.id===record.evidence))continue;
      if(!/started|completed|failed|reject|abandon|iteration committed/i.test(record.kind))continue;
      const kind=/failed|reject|abandon/i.test(record.kind)?'research_rejected':/started/i.test(record.kind)?'research_started':/iteration committed/i.test(record.kind)?'research_iteration':'research_completed';
      if(!workerEvents.some(e=>e.at===record.at&&e.data.title===record.kind))workerEvents.push({
        id:'worker/'+record.at+'/'+record.kind,at:record.at,kind,origin:'research',
        data:{title:record.kind,detail:record.detail}});
    }
    workerEvents.sort((a,b)=>a.at-b.at);
    workerEvents=workerEvents.slice(-12);
    const newest=workerEvents.at(-1);
    if(newest&&latestWorkerEvent&&newest.at>latestWorkerEvent&&!replay&&!paused)signal(newest);
    if(newest)latestWorkerEvent=newest.at;
    scheduleDraw();
  }

  const nodeFor=e=>e?.job&&objects.has('job-'+e.job)?'job-'+e.job:mapping[e?.kind];
  function chosen() {return replay?history[position]:highlighted;}
  function checkpoint(job){
    if(jobReplay?.id!==job.id)return job;
    const event=chosen(), n=event?.data?.iteration;
    if(event?.kind==='research_completed')return jobReplay.receipts.at(-1)||job;
    const receipt=jobReplay.receipts.find(r=>r.done===n||r.done===6&&n===5);
    return {...job,result:null,done:n||0,state:'recorded playback',iteration:receipt?.iteration,timing:receipt?.timing};
  }
  async function inspectJob(job,playback){
    if(!job)return;
    const token=++loadToken;
    if(playback)stop();
    try{
      const response=await fetch('/api/research-lab/platform?job='+job.id,{signal:AbortSignal.timeout(4500)});
      if(!response.ok)return;
      const data=await response.json();if(token!==loadToken)return;
      inspected={id:job.id,...data};
      if(playback&&data.events.length){
        jobReplay=inspected;history=data.events.map(workerEvent);position=0;replay=true;paused=false;pulse=null;
      }
      update();
    }catch{set('network-cue','Recorded inversion unavailable');}
  }
  const explore=document.createElement('button');
  explore.type='button';explore.textContent='Replay experiment';explore.hidden=true;tools.append(explore);
  explore.addEventListener('click',()=>inspectJob(objects.get(selected)?.job,true));
  function sampleFor(node) {
    const event=chosen();
    if(event?.data?.sample&&mapping[event.kind]===node.id)return event;
    const compatible=(replay?history.slice(0,position+1):recent).filter(e=>e.data?.sample&&mapping[e.kind]===node.id);
    const stamp=event?.issue ?? fore()?.issue;
    return [...compatible].reverse().find(e=>stamp===undefined||e.issue===stamp);
  }
  function displayList(rows){
    const list=$('network-fields');
    list.replaceChildren(...rows.flatMap(([key,value])=>{
      const dt=document.createElement('dt'),dd=document.createElement('dd');
      dt.textContent=key;dd.textContent=value??'—';
      return [dt,dd];
    }));
  }

  function explain() {
    const n=objects.get(selected)||objects.get('tessie'), f=fore(), q=feed.packet?.status?.quality, exp=chosen();
    const stage=(replay?history.slice(0,position+1):[...recent,...researchTape]).filter(e=>nodeFor(e)===n.id);
    const event=(exp&&nodeFor(exp)===n.id?exp:stage.at(-1));
    const sample=sampleFor(n);
    const details={
      tessie:'This is a timestamped Tesla pack measurement collected through Tessie.',
      qualify:'Passive condition, timestamp, continuity and recent-drive checks gate the experimental forecast lane.',
      ambient:'The filter holds issue-time ambient temperature constant during the forecast.',
      weather:'This experimental forecast uses measured issue-time ambient. A future weather sequence is outside this model.',
      condition:'The last qualified operating condition controls the continued-condition forecast.',
      heat:'Modeled charging warmth uses the inferred effective heat coefficient multiplied by frozen charge input.',
      loss:'Signed environmental exchange is the retention coefficient multiplied by the pack-to-ambient temperature difference.',
      pack:'The reduced-order model carries one pack-temperature state. The inferred terms express rates of temperature change.',
      physics:'The effective retention coefficient sets the model’s thermal response time.',
      cuda:'The enrolled worker provides numerical CUDA results. Whole-device telemetry and lease state come from the hardware feed.',
      initialize:'The worker resumes a compatible checkpoint or initializes a new posterior for a continuous measured sequence.',
      propagate:'CUDA advances the thermal state over the measured time step before the new measurement updates weights.',
      likelihood:'The Gaussian measurement model evaluates a likelihood for each propagated particle.',
      weights:'The filter normalizes weights after applying measurement likelihood. Particle position stays fixed during this weighting step.',
      ess:'Effective sample size measures weight concentration. The threshold determines whether the filter resamples.',
      resample:'The filter selects parents and jitters model parameters only when the threshold is crossed. An absent event provides no evidence of resampling.',
      posterior:'The latest weighted posterior is retained before trajectories branch into the future.',
      future:'The worker propagates sampled possible states under the stated model conditions.',
      distribution:'Spread reflects the retained range of particle states, process noise and the observation-noise model.',
      scenario:'Conditional charge interruption holds the issue-time ambient fixed and sets future charging power to zero.',
      publish:'Immutable experimental issue. Production keeps its own approval and prediction path.',
      outcome:'A verified Tessie reading matched to a retained issue and horizon.',
      error:'Signed error is actual temperature minus the experimental issue-time median.',
      research:'The enrolled scheduler runs independent historical and development experiments.',
      archive:'Completed research and scored outcomes remain in their existing archives.'
    };
    set('network-node-name',n.label);
    set('network-node-detail',n.job?n.job.objective:details[n.id]||'Experimental predictive distribution for this future horizon.');
    const rows=[];
    explore.hidden=!n.job;
    if(n.job){
      const j=checkpoint(n.job), result=j.result, execution=result?.paired_benchmark, it=j.iteration;
      rows.push(['Stage',j.state],['Progress',`${integer(j.done)} / ${integer(j.total)}`],[j.iteration?'Parameter ensemble':'Population',integer(j.config.population)],
        ['Training objective before / after',j.iteration?`${fmt(j.iteration.before,4)} → ${fmt(j.iteration.after,4)}`:'—'],
        ['Internal +6h MAE',fmt(j.result?.scores?.[6]?.eki?.mae_f,2,' °F')],
        ['Backend',j.backend],['Measured throughput',fmt(execution?.updates_per_second??j.result?.paired_benchmark?.updates_per_second,0,' updates/s')],
        ['Measured result',j.finding||j.error||result?.decision],['Dataset',j.dataset?.slice(0,15)],
        ['Regularization α',fmt(it?.regularization_alpha,4)],['Latest iteration elapsed',fmt(j.timing?.iteration_seconds,3,' s')],
        ['Paired CUDA / CPU wall time',execution?[execution.cuda_seconds,execution.cpu_seconds].map(v=>fmt(v,3,' s')).join(' / '):'—'],
        ['Native kernel time',fmt(execution?.kernel_seconds*1000,2,' ms')],['Setup time',fmt(execution?.setup_seconds*1000,2,' ms')],
        ['Packing / upload / download',execution?[execution.host_pack_seconds,execution.upload_seconds,execution.download_seconds].map(v=>fmt(v*1000,2,' ms')).join(' / '):'—'],
        ['95% ensemble coverage',pct(result?.scores?.[6]?.eki?.ensemble_95_coverage)],
        ['Retention × charging heat correlation',fmt(it?.parameter_correlation?.[0]?.[1],3)],
        ['Retained population detail','Checkpoint parameter quantiles; no individual EKI members exported']);
    } else if(/^h[136]$/.test(n.id)||n.id==='scenario'){
      const h=n.id==='scenario'?6:+n.id[1], p=n.id==='scenario'?f?.scenarios?.charge_interruption?.[h]:f?.forecast?.[h];
      rows.push(['Expected temperature',number(p?.mean)],['95% predictive interval',p?`${number(p.q[0])} to ${number(p.q[6])}`:'—'],
        ['Qualification','Experimental · prospective calibration pending'],['Comparison · same-anchor production',number(prod()?.[h]?.mean)],
        ['Ambient assumption',number(f?.ambient_f)],['Future charging power',fmt(n.id==='scenario'&&p?0:f?.power_kw,2,' kW')],
        ['Process / measurement noise',f?`${fmt(f.configuration?.process_f,2,' °F/√h')} / ${fmt(f.configuration?.measurement_f,2,' °F')}`:'—']);
    } else if(['ambient','condition','heat','loss','pack','physics','tessie','weather'].includes(n.id)){
      const rate=f?.diagnostics?.retention?.mean, beta=f?.diagnostics?.heat?.mean;
      rows.push(['Measured pack',number(replay?f?.measured_f:q?.measured_f??f?.measured_f)],['Issue-time ambient',number(f?.ambient_f)],
        ['Observed condition',replay?f?.scope:q?.observed_state],['Issue charging input',fmt(f?.power_kw,2,' kW')],
        ['Inferred charge contribution',fmt(f?.power_kw*beta,2,' °F/h')],
        ['Inferred exchange to ambient',fmt((f?.measured_f-f?.ambient_f)*rate,2,' °F/h')],
        ['Thermal retention coefficient',fmt(rate,3,' h⁻¹')],['+6 h experimental mean',number(f?.forecast?.[6]?.mean)]);
    } else if(n.id==='cuda'||n.id==='research'||n.id==='archive'){
      const d=snapshot.desktop, gpu=d?.hardware?.latest?.gpu, counts=d?.particle?.counts;
      rows.push(['Worker state',$('worker').textContent],['Objective / wait reason',d?.worker?.reason],
        ['Sampled whole-device utilization',fmt(gpu?.utilization_pct,0,'%')],['GPU state',$('gpu-state').textContent],
        ['Queue / completed',counts?`${counts.queued||0} / ${counts.completed||0}`:'—'],['Lease',d?.inference_lease===true?'Active at last snapshot':d?.inference_lease===false?'Clear at last snapshot':'—']);
    }
    const ctxData=platformData.context||{}, liveVehicle=snapshot.vehicle||{}, electrical=ctxData.electrical;
    const retained=platformData.retained||{}, dual=retained.comparisons?.find(x=>x.family==='dual'), matched=dual?.scores?.[6];
    const descriptions={
      eki:'CUDA forward trajectories update bounded parameter ensembles against complete measured training visits. These jobs are independent of the live filter.',
      dataset:'Frozen original Level 1 training partition. Internal comparison dates remain separate from fitting and prospective evidence.',
      history:'Tessie archive reconciliation follows a separate path. Recovered history never appears as a new live reading.',
      weather:'Cached Open-Meteo forecast. The experimental particle path uses measured issue-time ambient instead.',
      production:'Pi production prediction from the immutable ledger. Weather context may be retained independently of the served model.',
      receipt:'Independent Pi CPU/CUDA numerical comparison for historical particle replay. EKI paired parity is separately measured on the desktop.',
      governance:'Development returns stop at the qualification barrier. Independent evidence and approval are required for production.',
      smc:'CPU PROTOTYPE — NOT ACTIVE GPU RESEARCH. Synthetic-reference verification is retained outside the scheduler.',
      ollama:'The inference lease arbitrates for the same accelerator. Whole-device GPU sampling cannot attribute utilization to a workload.',
      archive:'Retained V7 CPU development comparisons on equivalent visits. Narrow ensemble spread and weak parameter directions are visible alongside point errors.'
    };
    if(descriptions[n.id])set('network-node-detail',descriptions[n.id]);
    if(n.id==='tessie')rows.push(['Tessie timestamp',stamp(liveVehicle.at)],['Sample age',Number.isFinite(liveVehicle.at)?fmt(Date.now()/1000-liveVehicle.at,0,' s'):'—'],
      ['Module min / max',[liveVehicle.module_min_f,liveVehicle.module_max_f].map(number).join(' / ')],
      ['Current / voltage',[fmt(electrical?.pack_current_a,1,' A'),fmt(electrical?.pack_voltage_v,1,' V')].join(' / ')],
      ['SOC / charging',fmt(electrical?.battery_level,0,'%')+' / '+fmt(liveVehicle.charge_kw,2,' kW')],['Electrical timestamp',stamp(electrical?.ts)]);
    if(n.id==='qualify')rows.push(['Decision',q?.qualified?'Accepted':q?.reason||'Unavailable'],
      ['Duplicates','Repeated timestamps do not re-assimilate; no duplicate count is published']);
    if(n.id==='history')rows.push(['Last check',stamp(ctxData.history?.checked_at)],['Reconciliation state',ctxData.history?.status],
      ['Recovered rows',integer(ctxData.history?.inserted_total)],['Last request inserted',integer(ctxData.history?.last_request?.inserted)]);
    if(n.id==='weather')rows.push(['Source',ctxData.weather?.source],['Forecast fetched',stamp(ctxData.weather?.at)],
      ['Next cached hour',number(ctxData.weather?.hours?.find(r=>r.at*1000>Date.now())?.f)]);
    if(n.id==='production')rows.push(['Served model',ctxData.production?.served_model],['Issued temperature',number(ctxData.production?.f)],
      ['Issue time',stamp(ctxData.production?.issued_at)],['Target time',stamp(ctxData.production?.target_at)]);
    if(n.id==='receipt')rows.push(['Selected historical receipt',snapshot.verification?.status],['Matched visits',integer(snapshot.verification?.visits)],
      ['CPU/CUDA score delta',snapshot.verification?.max_score_delta?.toExponential(2)]);
    if(n.id==='cuda'||n.id==='ollama'){
      const gpu=snapshot.desktop?.hardware?.latest?.gpu, ex=f?.execution;
      rows.push(['Sample age',stamp(snapshot.desktop?.hardware?.latest?.at)],['VRAM used / total',integer(gpu?.used_mib)+' / '+integer(gpu?.total_mib)+' MiB'],
        ['Temperature / power',number(Number.isFinite(gpu?.temperature_c)?gpu.temperature_c*1.8+32:NaN)+' / '+fmt(gpu?.power_w,1,' W')],
        ['Load attribution','Unavailable from whole-device samples'],['Particle wall / kernel',
          [fmt(ex?.wall_seconds,3,' s'),fmt(ex?.kernel_seconds*1000,2,' ms')].join(' / ')],
        ['Particle updates/s',fmt(ex?.updates_per_second,0)],['Context / buffers reused',ex?[ex.context_reused,ex.buffers_reused].map(v=>v==null?'unavailable':String(v)).join(' / '):'—'],
        ['Synthetic fixture','Installation benchmark; excluded from workload rates']);
    }
    if(n.id==='dataset')rows.push(['Enrolled cohort',snapshot.desktop?.discovery?.datasets?.[0]],['Scope','Original Level 1 training partition']);
    if(n.id==='eki')rows.push(['Completed jobs',integer(snapshot.desktop?.discovery?.jobs?.filter(j=>j.state==='completed').length)],
      ['Queued jobs',integer(snapshot.desktop?.discovery?.jobs?.filter(j=>j.state==='queued').length)]);
    if(n.id==='governance')rows.push(['V7 evidence','Development only'],['Latest Pi governance state',snapshot.pi?.governance?.[0]?.state],
      ['Review time',stamp(snapshot.pi?.governance?.[0]?.at)]);
    if(n.id==='archive'){
      const single=retained.comparisons?.find(x=>x.family==='single'), spectra=retained.sensitivities?.dual;
      rows.push(['Two-response / single-node 6h MAE',number(matched?.eki?.mae_f)+' / '+number(single?.scores?.[6]?.eki?.mae_f)]);
      for(const [key,label] of [['single_rate','Physical'],['median_residual','Physical + residual'],['gap_ridge','Gradient'],['persistence','Persistence'],['particle','Particle']])
        rows.push([label+' · matched +6h MAE',number(matched?.[key]?.mae_f)]);
      rows.push(['Development comparison','Seven matched visits · retained CPU evidence'],
        ['Two-response nominal 95% coverage',pct(matched?.eki?.ensemble_95_coverage)],
        ['Strongest / weakest direction',fmt(spectra?.[0]/spectra?.at(-1),0,'×')],
        ['Heat cap / fitted heat prior MAE',number(retained.ablation?.['heat prior capped at 1.5']?.mae_f)+' / '+number(retained.ablation?.['training fitted effective coefficients']?.mae_f)]);
    }
    if(event){
      rows.push(['Recorded stage',title(event)],['Source / timestamp',`${event.origin} · ${stamp(event.at)}`]);
      for(const [key,value] of Object.entries(event.data||{})){
        if(value==null||['sample','attempt','title','density','quantiles_f'].includes(key)||typeof value==='object')continue;
        rows.push([key.replaceAll('_',' '),key.endsWith('_at')?stamp(value):typeof value==='number'?fmt(value,key.endsWith('ms')?3:4):String(value)]);
      }
    }
    if(sample)rows.push(['Retained state',`${sample.data.sample.length} actual sampled slots`]);
    if(!rows.length)rows.push(['Evidence','Awaiting a recorded stage for this node']);
    displayList(rows);
    set('network-playback-note',replay?
      `Recorded trace · ${position+1} of ${history.length} events · playback is slowed`:
      paused?'Paused · latest evidence continues to arrive':'Live · arriving events pulse once. Use recorded playback to inspect fast transitions.');
    const log=(replay?history:[...recent,...workerEvents,...researchTape].sort((a,b)=>a.at-b.at)).slice(replay?0:-18);
    const key=log.map(e=>e.id).join(',')+'/'+(exp?.id??'');
    if(key!==seenLog){
      seenLog=key;
      $('network-events').replaceChildren(...log.map(ev=>{
        const item=document.createElement('li'),button=document.createElement('button');
        button.textContent=`${clock(ev.at)} · ${title(ev)}`;
        button.type='button';button.setAttribute('aria-current',String(ev.id===exp?.id));
        button.addEventListener('click',()=>{
          if(replay){stop();position=history.indexOf(ev);}else{paused=true;highlighted=ev;}
          selected=nodeFor(ev)||selected;pulse=null;update();
        });
        item.append(button);return item;
      }));
      const focus=$('network-events').querySelector('[aria-current=true]');
      if(focus) $('network-events').scrollLeft=Math.max(0,focus.offsetLeft-$('network-events').offsetLeft-30);
      else if(!replay) $('network-events').scrollLeft=$('network-events').scrollWidth;
    }
  }

  function update() {
    const quality=feed.packet?.status?.quality, status=feed.packet?.status, f=fore();
    set('network-status',replay?'RECORDED ISSUE · SLOWED INSPECTION':paused?'LIVE DISPLAY PAUSED':
      !connected?'TRACE CONNECTION UNAVAILABLE':
      feed.requestFailed||status?.transport_error?'FORECAST LINK DEGRADED':
      quality?.observed_state==='stale'||Number.isFinite(status?.checked_at)&&Date.now()/1000-status.checked_at>48?'STALE · RETAINED EVIDENCE':
      !traceCap?'PI EVENTS LIVE · DESKTOP TRACE UPGRADE PENDING':
      quality?.qualified&&quality.at>(f?.issue||0)?'QUALIFIED OBSERVATION · AWAITING ISSUE':'LIVE TRACE · LAST EVIDENCE RETAINED');
    set('network-cue',replay?(chosen()?title(chosen()):'No recorded stage selected'):
      highlighted?title(highlighted):'Drag to pan · select a node to inspect its evidence');
    $('network-live').setAttribute('aria-pressed',String(!replay&&!paused));
    $('network-play').disabled=replay&&!history.length;
    $('network-play').textContent=timer?'Pause playback':replay?'Play slowed trace':paused?'Resume live':'Pause live';
    $('network-prev').disabled=!replay||position<1;
    $('network-next').disabled=!replay||position>=history.length-1;
    if(issues.length){
      const key=JSON.stringify(issues);
      if($('network-replay').dataset.key!==key){
        $('network-replay').dataset.key=key;
        const value=$('network-replay').value;
        $('network-replay').replaceChildren(new Option('Choose issue',''),...issues.map(i=>new Option(
          `${stamp(i.issue)} · ${i.complete?'complete trace':i.instrumented?'partial trace':'Pi events'}`,i.issue)));
        if(value)$('network-replay').value=value;
      }
    }
    explain();scheduleDraw();
  }

  async function poll(){
    if(request||!stageVisible||document.hidden)return;
    const ac=new AbortController();request=ac;
    const timeout=setTimeout(()=>ac.abort(),4400);
    try{
      const response=await fetch('/api/research-lab/trace?after='+cursor,{cache:'no-store',signal:ac.signal});
      if(!response.ok)throw new Error('Trace feed unavailable');
      const data=await response.json();
      connected=true;traceCap=!!data.worker_trace_capable;issues=data.issues||[];
      const events=data.events||[];
      const wasStarted=cursor!==0||recent.length>0;
      if(events.length){
        cursor=Math.max(cursor,...events.map(e=>e.id));
        recent=[...recent,...events].slice(-220);
        // Live marks the newest received transition. Inspection slows and steps the full trace.
        if(wasStarted&&!replay&&!paused){highlighted=events.at(-1);signal(highlighted);}
      }
    }catch{connected=false;}
    finally{clearTimeout(timeout);request=null;update();}
  }

  async function inspect(issue) {
    if(!issue)return;
    stop();
    const token=++loadToken;
    try{
      const response=await fetch('/api/research-lab/trace?issue='+encodeURIComponent(issue),{signal:AbortSignal.timeout(5000)});
      if(!response.ok)throw new Error('Trace unavailable');
      const result=await response.json();if(token!==loadToken)return;
      jobReplay=null;historical=result;history=result.events||[];position=history.length?0:-1;replay=true;paused=false;
      $('network-replay').value=String(issue);
      if(chosen())selected=mapping[chosen().kind]||selected;
      pulse=null;update();
    }catch{set('network-cue','Retained trace could not be loaded.');}
  }
  function stop(){clearTimeout(timer);timer=0;}
  function step(direction) {
    if(!history.length)return;
    position=limit(position+direction,0,history.length-1);
    const ev=chosen();selected=nodeFor(ev)||selected;
    signal(ev);update();
  }
  function play(){
    if(!replay){paused=!paused;pulse=null;update();return;}
    if(timer){stop();update();return;}
    if(!history.length)return;
    if(position===history.length-1){position=0;signal(history[0]);}
    function next(){
      if(position===history.length-1){timer=0;update();return;}
      const gap=(history[position+1].at-history[position].at)*1000;
      timer=setTimeout(()=>{step(1);next();},limit(gap*7,440,1500)/Number(speed.value));
    }
    next();update();
  }

  function transform(w,h) {
    const base=Math.min(h/870,Math.max(.36,w/1440)), scale=camera.zoom*base;
    const ox=w<680?8+camera.x:(w-1440*base)*.5+camera.x;
    const oy=(h-870*base)*.5+camera.y;
    return {scale,ox,oy,point:n=>[ox+scale*n.x,oy+scale*n.y]};
  }

  function wire(a,b) {
    const dx=(b.x-a.x)*.53;
    return [a,{x:a.x+dx,y:a.y},{x:b.x-dx,y:b.y},b];
  }
  function curve(ctx,a,b,tone,width) {
    const [s,p,q,t]=wire(a,b);
    ctx.beginPath();ctx.moveTo(s.x,s.y);ctx.bezierCurveTo(p.x,p.y,q.x,q.y,t.x,t.y);
    ctx.strokeStyle=tone;ctx.lineWidth=width;ctx.stroke();
  }
  function tracePosition(a,b,t) {
    const [p,q,r,s]=wire(a,b), u=1-t;
    return [u**3*p.x+3*u*u*t*q.x+3*u*t*t*r.x+t**3*s.x,
      u**3*p.y+3*u*u*t*q.y+3*u*t*t*r.y+t**3*s.y];
  }
  function background(ctx,w,h) {
    const light=ctx.createRadialGradient(w*.52,h*.47,20,w*.52,h*.47,Math.max(w,h)*.64);
    light.addColorStop(0,'#142949');light.addColorStop(.60,'#0a172c');light.addColorStop(1,'#060b17');
    ctx.fillStyle=light;ctx.fillRect(0,0,w,h);
    ctx.beginPath();
    for(let y=15;y<h;y+=15)for(let x=15;x<w;x+=16)ctx.rect(x,y,((x+y)%9===0)?1.8:1,1);
    ctx.fillStyle='#647ea145';ctx.fill();
    ctx.beginPath();
    for(let x=16;x<w;x+=64){ctx.moveTo(x,0);ctx.lineTo(x,h);}
    for(let y=15;y<h;y+=60){ctx.moveTo(0,y);ctx.lineTo(w,y);}
    ctx.strokeStyle='#33608424';ctx.stroke();
  }
  function hexagon(ctx,n,r,color,fill) {
    const points=Array.from({length:7},(_,i)=>{
      const a=i*Math.PI/3+Math.PI/6;return [n.x+r*Math.cos(a),n.y+r*Math.sin(a)];
    });
    if(fill)polygon(ctx,points,fill);
    line(ctx,points,color,1.2);
  }
  function node(ctx,n) {
    const tone=colors[n.lane], active=selected===n.id, explicit=n.id==='weather';
    const f=fore(), horizon=/^h[136]$/.test(n.id)?Number(n.id[1]):0;
    const p=horizon?f?.forecast?.[horizon]:undefined;
    const events=replay?history.slice(0,position+1):recent;
    const reached=events.some(e=>mapping[e.kind]===n.id&&(!replay||e.issue===f?.issue));
    const q=replay?null:feed.packet?.status?.quality;
    const knownInputs={tessie:Number.isFinite(q?.at),qualify:!!q?.qualified,pack:Number.isFinite(q?.measured_f),
      ambient:Number.isFinite(f?.ambient_f),condition:!!q?.observed_state};
    const retainedOutput=!replay&&!!f&&['future','distribution','publish'].includes(n.id);
    const strong=n.job?n.job.state==='running'||n.job.state==='completed':
      reached||knownInputs[n.id]||retainedOutput||!!p||n.id==='scenario'&&!!f?.scenarios?.charge_interruption;
    const radius=n.job?11:n.id==='posterior'||n.id==='pack'?27:18;
    if(active||strong) {
      const glow=ctx.createRadialGradient(n.x,n.y,radius*.1,n.x,n.y,radius*2.65);
      glow.addColorStop(0,tone+'58');glow.addColorStop(.48,tone+'26');glow.addColorStop(1,tone+'00');
      ctx.fillStyle=glow;ctx.fillRect(n.x-radius*2.65,n.y-radius*2.65,radius*5.3,radius*5.3);
    }
    if(explicit)ctx.setLineDash([3,4]);
    hexagon(ctx,n,radius,active?tone:strong?tone+'b4':tone+'62','#101d33');
    ctx.setLineDash([]);
    hexagon(ctx,n,radius*.64,tone+'55');
    marker(ctx,n.x,n.y,strong?tone:'#7590b0',n.job?2.9:4.0);
    if(active) {
      ctx.beginPath();ctx.arc(n.x,n.y,radius+7,0,Math.PI*2);ctx.strokeStyle=tone+'ae';ctx.lineWidth=.9;ctx.stroke();
    }
    label(ctx,n.label,n.x,n.y+radius+15,strong||active?'#eff5ff':'#a5bad6','center');
    if(p)label(ctx,number(p.mean),n.x,n.y-radius-9,tone,'center');
    if(n.job&&n.job.total>0){
      const from=n.x-15,at=from+30*limit(n.job.done/n.job.total,0,1);
      line(ctx,[[from,n.y+radius+22],[from+30,n.y+radius+22]],'#485779',1.4);
      line(ctx,[[from,n.y+radius+22],[at,n.y+radius+22]],tone,1.5);
    }
  }

  function forecastStreams(ctx) {
    const f=fore();if(!f)return;
    const hub=objects.get('distribution');
    for(const h of [1,3,6]){
      const dest=objects.get('h'+h), p=f.forecast?.[h];
      if(!p)continue;
      const key='distribution_calculated';
      const fromEvents=(replay?history.slice(0,position+1):recent).findLast(e=>e.issue===f.issue&&
        e.kind===key&&e.data.branch==='continued'&&e.data.horizon===h);
      const prev=f.issue===feed.packet?.forecast?.issue?feed.visual?.frames?.[h+'.0']?.density:null;
      const bars=fromEvents?.data?.density?.mass||prev?.mass||[];
      const width=limit((p.q[6]-p.q[0])*1.4,4,67);
      const paint=ctx.createLinearGradient(hub.x,hub.y,dest.x,dest.y);
      paint.addColorStop(0,'#ab87ff1e');paint.addColorStop(.45,'#9979ee95');paint.addColorStop(1,'#ffb88043');
      const top={...dest,y:dest.y-width*.68},bottom={...dest,y:dest.y+width*.68};
      ctx.beginPath();ctx.moveTo(hub.x,hub.y);
      let [,a,b,c]=wire(hub,top);ctx.bezierCurveTo(a.x,a.y,b.x,b.y,c.x,c.y);
      ctx.lineTo(bottom.x,bottom.y);
      [,a,b,c]=wire(bottom,hub);ctx.bezierCurveTo(a.x,a.y,b.x,b.y,c.x,c.y);
      ctx.closePath();ctx.fillStyle=paint;ctx.fill();
      curve(ctx,hub,dest,'#ffd08295',1.2);
      if(bars.length){
        const peak=Math.max(.001,...bars), H=width*1.55;
        const linePoints=bars.map((p,i)=>[dest.x+8+25*p/peak,dest.y+H*.5-H*i/Math.max(1,bars.length-1)]);
        line(ctx,linePoints,'#d9bfffaa',1.18);
      }
    }
    const alt=f.scenarios?.charge_interruption?.[6];
    if(alt) {
      ctx.setLineDash([3,6]);
      curve(ctx,objects.get('future'),objects.get('scenario'),'#a7ffd7b6',2.3);
      ctx.setLineDash([]);
    }
  }

  function sampleInset(ctx,event) {
    const rows=event.data.sample;
    const older=(replay?history.slice(0,position):recent).findLast(e=>e.issue===event.issue&&e.at<event.at&&e.data.sample&&
      e.data.attempt===event.data.attempt);
    const past=older?.data?.sample||[];
    const temps=[...rows,...past].map(r=>r[1]), min=Math.min(...temps), range=Math.max(.4,Math.max(...temps)-min);
    const W=480,H=200,x0=42,y0=451;
    ctx.fillStyle='#0a1426f4';ctx.fillRect(x0,y0,W,H);
    ctx.strokeStyle='#5a8eb4';ctx.strokeRect(x0,y0,W,H);
    label(ctx,'RETAINED PARTICLE STATES · SHARED COORDINATES',x0+12,y0+17,'#d7eaff');
    const half=W/2-22, axes=(col,row)=>[x0+14+col*W/2+(row[2]-.015)/.285*half,
      y0+H-27-(row[1]-min)/range*(H-60)];
    for(let c=0;c<2;c++){
      for(let q=0;q<4;q++){
        const y=y0+40+q*(H-65)/3;line(ctx,[[x0+12+c*W/2,y],[x0+half+c*W/2,y]],'#43628354');
      }
      label(ctx,c?title(event):older?title(older):'Prior sample unavailable',x0+12+c*W/2,y0+34,'#b3d4f3');
    }
    const weights=Math.max(.000000001,...rows.map(r=>r[4]),...past.map(r=>r[4]));
    const lookup=new Map(past.map(r=>[r[0],r]));
    for(const r of rows){
      const prev=lookup.get(r[5]);if(prev)line(ctx,[axes(0,prev),axes(1,r)],'#658ac052',.66);
    }
    for(const [i,sample] of [past,rows].entries())for(const r of sample){
      const weight=Math.sqrt(r[4]/weights), [x,y]=axes(i,r);
      marker(ctx,x,y,`rgba(116,238,239,${.17+weight*.78})`,1.2+weight*1.65);
    }
    label(ctx,'Cooling coefficient → · vertical = pack °F · brightness = normalized weight',
      x0+12,y0+H-8,'#a9bfdd');
  }

  function discoveryInset(ctx,job){
    const q=job.iteration?.parameter_quantiles;
    const record=inspected?.id===job.id?inspected.trajectory:null;
    const curveData=!jobReplay||chosen()?.kind==='research_completed'?record:null;
    const x=35,y=397,w=460,h=148;
    ctx.fillStyle='#0a1428f5';ctx.fillRect(x,y,w,h);
    ctx.strokeStyle='#9c7eca';ctx.strokeRect(x,y,w,h);
    label(ctx,'ENSEMBLE CHECKPOINT · '+job.config.family.toUpperCase(),x+12,y+17,'#ecd1ff');
    const dataLabels=['Cooling coefficient','Effective charging heat',job.config.family==='gradient'?'Gradient strength':'Fast response','Fast response share'];
    if(q?.length===3){
      const bounds=[[0,.30],[0,4],job.config.family==='gradient'?[-.7,.7]:[.32,1.5],[.03,.67]];
      for(let i=0;i<q[0].length;i++){
        const [min,max]=bounds[i], X=v=>x+165+Math.min(1,Math.max(0,(v-min)/(max-min)))*256, Y=y+39+i*21;
        line(ctx,[[x+165,Y],[x+421,Y]],'#50638b');
        line(ctx,[[X(q[0][i]),Y],[X(q[2][i]),Y]],'#ba99ff',4);
        marker(ctx,X(q[1][i]),Y,'#ffe3ff',3.7);
        label(ctx,dataLabels[i],x+11,Y+4,'#b8ccec');
        label(ctx,fmt(q[1][i],3),x+433,Y+4,'#ead1ff','right');
      }
      label(ctx,'5th–95th parameter percentiles · central dot is the median',x+12,y+h-9,'#9fb8db');
    }else label(ctx,'Parameter quantiles unavailable for this checkpoint',x+12,y+58,'#bacdf2');
    if(curveData?.points?.length){
      const a=curveData.points, boxY=y-159, max=Math.max(...a.flatMap(p=>p.slice(1))), min=Math.min(...a.flatMap(p=>p.slice(1)));
      const X=v=>x+14+(v/a.at(-1)[0])*(w-31), Y=t=>boxY+117-(t-min)/Math.max(.5,max-min)*75;
      ctx.fillStyle='#0a1428f5';ctx.fillRect(x,boxY,w,145);
      ctx.strokeStyle='#55a7ab';ctx.strokeRect(x,boxY,w,145);
      label(ctx,'OBSERVED vs. FINAL-POINT TRAINING RECONSTRUCTION',x+12,boxY+18,'#a6fbdc');
      line(ctx,a.map(p=>[X(p[0]),Y(p[1])]),'#6ef1de',1.7);
      line(ctx,a.map(p=>[X(p[0]),Y(p[2])]),'#d1a4ff',1.8);
      label(ctx,'Cyan measured · violet reconstructed on Pi from final coefficients',x+12,boxY+135,'#a9bfdb');
    }
  }

  function drawing(){
    pendingPaint=0;if(!stageVisible||document.hidden)return;
    const {ctx,w,h}=surface('network-base');
    if(w!==lastWidth){lastWidth=w;camera.x=camera.y=0;}
    background(ctx,w,h);
    const {scale,ox,oy}=transform(w,h);
    ctx.save();ctx.translate(ox,oy);ctx.scale(scale,scale);
    ctx.font='12px "DejaVu Sans Mono", monospace';
    label(ctx,'MEASURED INPUTS',48,39,'#88eede');label(ctx,'OBSERVATION → POSTERIOR → PREDICTIVE DISTRIBUTION',370,39,'#bac3ff');
    label(ctx,'INDEPENDENT MODEL DISCOVERY · TRAINING → DEVELOPMENT EVIDENCE → APPROVAL BARRIER',392,588,'#e5aaf4');
    ctx.setLineDash([3,8]);line(ctx,[[35,558],[1390,558]],'#7b60a96c');ctx.setLineDash([]);
    for(const [A,B] of edges){
      const a=objects.get(A), b=objects.get(B);
      curve(ctx,a,b,colors[b.lane]+'44',1);
    }
    const worker=objects.get('eki'), archive=objects.get('archive');
    for(const n of objects.values()) if(n.job) {
      curve(ctx,worker,n,colors.research+'58',.85);
      if(n.job.state==='completed')curve(ctx,n,archive,colors.research+'42',.8);
    }
    forecastStreams(ctx);
    for(const n of objects.values())node(ctx,n);
    const sample=sampleFor(objects.get(selected)||objects.get('tessie'));
    if(sample)sampleInset(ctx,sample);
    else if(objects.get(selected)?.job)discoveryInset(ctx,checkpoint(objects.get(selected).job));
    ctx.restore();
  }
  function scheduleDraw(){
    if(!pendingPaint&&stageVisible&&!document.hidden)pendingPaint=requestAnimationFrame(drawing);
  }

  function signal(event) {
    const dest=objects.get(nodeFor(event));if(!dest)return;
    const incoming=edges.filter(([,id])=>id===dest.id);
    const previous=pulse?.to;
    const edge=event.job?['eki',dest.id]:incoming.find(([id])=>id===previous?.id)||incoming[0];
    pulse={from:edge?objects.get(edge[0]):dest,to:dest,at:performance.now()};
    if(!anim&&!reduced.matches&&stageVisible&&!document.hidden)anim=requestAnimationFrame(motion);
  }
  function motion(now) {
    anim=0;
    if(!stageVisible||document.hidden)return;
    const start=performance.now(), {ctx,w,h}=surface('network-motion');
    if(!pulse||reduced.matches)return;
    const t=limit((now-pulse.at)/840,0,1);
    if(t>=1)return;
    const {scale,ox,oy}=transform(w,h);
    ctx.save();ctx.translate(ox,oy);ctx.scale(scale,scale);
    const {from,to}=pulse, tone=colors[to.lane];
    for(let i=0;i<(renderQuality>.7?7:4);i++){
      const q=t-i*.047;if(q<0)continue;
      const [x,y]=tracePosition(from,to,q);
      marker(ctx,x,y,tone+(i===0?'':'85'),(i===0?5:3)-i*.19);
    }
    if(t>.51){
      ctx.beginPath();ctx.arc(to.x,to.y,24+37*(t-.51),0,2*Math.PI);
      ctx.strokeStyle=tone+Math.floor((1-t)*155).toString(16).padStart(2,'0');ctx.lineWidth=1.6;ctx.stroke();
    }
    ctx.restore();
    if(performance.now()-start>11)renderQuality=.6;
    anim=requestAnimationFrame(motion);
  }

  function changeZoom(multiplier,point) {
    const w=canvas.clientWidth,h=canvas.clientHeight, old=transform(w,h);
    const x=point?.[0]??w*.5,y=point?.[1]??h*.5;
    const scale=limit(camera.zoom*multiplier,.6,3.6)/camera.zoom;
    camera.x+=(x-old.ox)*(1-scale);camera.y+=(y-old.oy)*(1-scale);
    camera.zoom*=scale;scheduleDraw();
  }
  canvas.addEventListener('pointerdown',e=>{
    pan={x:e.clientX,y:e.clientY,drag:false};canvas.setPointerCapture(e.pointerId);
  });
  canvas.addEventListener('pointermove',e=>{
    if(!pan)return;
    const dx=e.clientX-pan.x,dy=e.clientY-pan.y;
    if(!pan.drag&&Math.abs(dx)+Math.abs(dy)<4)return;
    pan={x:e.clientX,y:e.clientY,drag:true};camera.x+=dx;camera.y+=dy;scheduleDraw();
  });
  canvas.addEventListener('pointerup',e=>{
    if(pan&&!pan.drag){
      const {point,scale}=transform(canvas.clientWidth,canvas.clientHeight);
      const candidates=[...objects.values()].map(n=>{
        const [x,y]=point(n);return [Math.hypot(x-e.offsetX,y-e.offsetY),n];
      }).sort(([a],[b])=>a-b);
      if(candidates[0]?.[0]<Math.max(13,scale*31)) {
        selected=candidates[0][1].id;update();if(candidates[0][1].job)inspectJob(candidates[0][1].job,false);
      }
    }
    pan=null;
  });
  canvas.addEventListener('pointercancel',()=>{pan=null;});
  canvas.addEventListener('wheel',e=>{
    if(!e.ctrlKey&&!e.metaKey)return;
    e.preventDefault();changeZoom(e.deltaY<0?1.1:.91,[e.offsetX,e.offsetY]);
  },{passive:false});
  canvas.addEventListener('keydown',e=>{
    const ids=[...objects.keys()], index=ids.indexOf(selected);
    if(e.key==='+'||e.key==='='){e.preventDefault();changeZoom(1.17);}
    else if(e.key==='-'){e.preventDefault();changeZoom(.855);}
    else if(e.key.startsWith('Arrow')){
      e.preventDefault();
      const delta=e.key==='ArrowLeft'||e.key==='ArrowUp'?-1:1;
      selected=ids[(index+ids.length+delta)%ids.length];
      const selectedNode=objects.get(selected), pt=transform(canvas.clientWidth,canvas.clientHeight).point(selectedNode);
      if(pt[0]<30||pt[0]>canvas.clientWidth-30)camera.x+=canvas.clientWidth/2-pt[0];
      if(pt[1]<30||pt[1]>canvas.clientHeight-30)camera.y+=canvas.clientHeight/2-pt[1];
      update();
    }
  });
  $('network-in').addEventListener('click',()=>changeZoom(1.17));
  $('network-out').addEventListener('click',()=>changeZoom(.855));
  $('network-reset').addEventListener('click',()=>{
    camera={zoom:Math.min(1,canvas.clientWidth/(1440*.36)),x:0,y:0};scheduleDraw();
  });
  $('network-fullscreen').addEventListener('click',async()=>{
    try {if(document.fullscreenElement)await document.exitFullscreen();else await root.requestFullscreen();}
    catch {root.scrollIntoView();}
  });
  $('network-live').addEventListener('click',()=>{
    loadToken++;stop();paused=false;replay=false;jobReplay=null;highlighted=null;pulse=null;$('network-replay').value='';update();
  });
  $('network-latest').addEventListener('click',()=>inspect((issues.find(i=>i.complete)||issues[0])?.issue));
  $('network-replay').addEventListener('change',()=>inspect($('network-replay').value));
  $('network-play').addEventListener('click',play);
  $('network-prev').addEventListener('click',()=>{stop();step(-1);});
  $('network-next').addEventListener('click',()=>{stop();step(1);});
  document.addEventListener('lab:live-frame',e=>{feed=e.detail;update();});
  document.addEventListener('lab:heartbeat',()=>{makeJobs();update();});
  new ResizeObserver(scheduleDraw).observe(canvas.parentElement);
  new IntersectionObserver(([e])=>{
    stageVisible=e.isIntersecting;
    if(stageVisible){poll();platformPoll();scheduleDraw();}
    else{cancelAnimationFrame(anim);anim=0;stop();update();}
  }).observe(canvas);
  document.addEventListener('visibilitychange',()=>{
    if(document.hidden){stop();cancelAnimationFrame(anim);anim=0;}
    else {poll();scheduleDraw();}
  });
  setInterval(poll,5000);
  setInterval(()=>{if(stageVisible)platformPoll();},12000);
  makeJobs();update();
})();

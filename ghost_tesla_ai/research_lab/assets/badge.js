'use strict';
(() => {
  const badge=document.getElementById('onlinePill');
  if(!badge) return;
  const line=document.createElement('a');
  line.href='/research-lab';
  line.textContent='Research Lab';
  line.hidden=true;
  line.className='ghost-ai-state';
  const prior=badge.querySelector('#ghostAiState');
  if(!prior) return;
  prior.insertAdjacentElement('afterend',line);
  async function refresh(){
    try {
      const response=await fetch('/api/research-lab/badge',{cache:'no-store',signal:AbortSignal.timeout(2200)});
      if(!response.ok) return;
      const status=await response.json();
      if(!status.mode||status.stale){prior.hidden=false;line.hidden=true;return;}
      const gpu=typeof status.gpu_pct==='number'?' · '+Math.round(status.gpu_pct)+'%':'';
      line.textContent=(status.worker==='active'?'Research':'Lab')+gpu;
      line.title=[status.mode,status.task,status.connected_at?'Last connection '+new Date(status.connected_at*1000).toLocaleString():''].filter(Boolean).join('\n');
      prior.hidden=true;line.hidden=false;
    } catch (_) {prior.hidden=false;line.hidden=true;}
  }
  refresh();
  setInterval(refresh,30000);
})();

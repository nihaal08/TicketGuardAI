function esc(s){return String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
function pct(x){return x==null?'—':Math.round(Number(x)*100)+'%'}
function debounce(fn,ms){let t;return(...a)=>{clearTimeout(t);t=setTimeout(()=>fn(...a),ms)}}

/* ---------- theme toggle ---------- */
function applyThemeIcon(){
  var root=document.documentElement;
  var icon=document.getElementById('themeIcon');
  if(!icon)return;
  var dark=root.getAttribute('data-theme')!=='light';
  icon.className=dark?'bi bi-sun':'bi bi-moon-stars';
}
function toggleTheme(){
  var root=document.documentElement;
  var next=root.getAttribute('data-theme')==='light'?'dark':'light';
  root.setAttribute('data-theme',next);
  try{localStorage.setItem('tg_theme',next)}catch(e){}
  applyThemeIcon();
}
document.addEventListener('DOMContentLoaded',applyThemeIcon);

/* ---------- live AI preview (ticket form) ---------- */
async function aiPreview(subjectId, descId, outId){
  const out=document.getElementById(outId); if(!out) return;
  const subject=document.getElementById(subjectId)?.value||'';
  const description=document.getElementById(descId)?.value||'';
  if(subject.trim().length<3 && description.trim().length<8){out.innerHTML='';return}
  out.innerHTML='<div class="alert info">Analyzing ticket…</div>';
  try{
    const res=await fetch('/api/ai-preview',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({subject,description})});
    const data=await res.json();
    if(data.error){out.innerHTML=`<div class="alert danger">${esc(data.error)}</div>`;return}
    const d=data.duplicate||{};
    out.innerHTML=`
      <div class="grid cols-3">
        <div class="card card-pad"><h3><i class="bi bi-diagram-2"></i> Category</h3><div class="pill">${esc(data.category.topic)}</div><p class="small muted">${esc(data.category.department)} · confidence ${pct(data.category.confidence)}</p></div>
        <div class="card card-pad"><h3><i class="bi bi-flag"></i> Priority</h3><span class="badge ${esc(data.priority.priority)}">${esc(data.priority.priority)}</span><p class="small muted">${esc(data.priority.reason)}</p></div>
        <div class="card card-pad"><h3><i class="bi bi-shield-check"></i> Checks</h3>
          <p class="small">Duplicate: <b>${d.flag_for_review?'possible':'none'}</b>${d.self_duplicate?' (same account)':''}</p>
          <p class="small">Fraud rule: <b>${data.fraud.flag?'flagged':'clear'}</b>${data.fraud.matched_rule?' · '+esc(data.fraud.matched_rule):''}</p>
        </div>
      </div>
      ${d.flag_for_review?'<div class="alert warning" style="margin-top:.8rem">Possible duplicate tickets found — a supervisor will review them. Your ticket is still submitted normally.</div>':''}
    `;
  }catch(e){out.innerHTML='<div class="alert danger">AI preview unavailable.</div>'}
}

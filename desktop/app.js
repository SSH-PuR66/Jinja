"use strict";
const $ = s=>document.querySelector(s);
const $$ = s=>Array.from(document.querySelectorAll(s));
const esc = v=>String(v??"").replace(/[&<>"']/g,s=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[s]));
const pages={overview:"Control panel",chat:"Chat",routes:"Routes",tools:"Tools",diagnostics:"Diagnostics",settings:"Settings"};
const channels={
 astra:{name:"Astra",info:"Primary model pool",icon:"star"},
 alt:{name:"Alt",info:"Alternate endpoints",icon:"branches"},
 chatgpt:{name:"ChatGPT",info:"Desktop sign-in",icon:"monitor"},
 grants:{name:"Grants",info:"API credits via org_proxy",icon:"wallet"}
};
const ids=Object.keys(channels);
const histories=Object.fromEntries(ids.map(k=>[k,{messages:[],draft:"",effort:"medium",busy:false}]));
const settings={theme:"light",mascot:"ghost",poll:"on",sendKey:"Enter"};
try {
 const saved=JSON.parse(localStorage.getItem("jinja-display")||"{}");
 for(const k of Object.keys(settings)) if(typeof saved[k]==="string") settings[k]=saved[k];
} catch {}
const requestMap=new Map(), events=[];
const bridge=window.chrome?.webview;
let seq=0, busy=false, state=null, diag=null, current="astra", page="overview", toastTimer;
let demoStatus="", runningDemo=false;
const byId=id=>document.getElementById(id);
const addr=()=>state?.endpoint||"127.0.0.1:8787";
const rows=k=>state?.lanes?.[k]||[];
const ready=k=>rows(k).filter(r=>r.status==="ready").length;
const isProxy=k=>k==="astra"||k==="alt";
const model=k=>isProxy(k)?(rows(k).find(r=>r.status==="ready")||rows(k)[0])?.model||"No model configured":"gpt-6.3-astra";
const sendable=k=>isProxy(k)?state?.online&&rows(k).some(r=>["ready","unchecked"].includes(r.status)):state?.accounts?.[k]&&(k!=="grants"||state.online);
const dot=(cls="")=>`<b class="dot ${cls}"></b>`;
const badge=(label,cls="")=>`<span class="badge ${cls}">${dot()}${esc(label)}</span>`;
const glyph=k=>`<span class="glyph ${k}">${icon(channels[k]?.icon||k)}</span>`;
const field=(key,value,mono=false)=>`<div class="field"><span>${esc(key)}</span><strong title="${esc(value)}" class="trunc ${mono?"mono":""}">${esc(value)}</strong></div>`;
const clock=s=>new Date(s).toLocaleTimeString([], {hour:"2-digit",minute:"2-digit",second:"2-digit",hour12:false});
function laneBadge(k) {
 if(!isProxy(k)) return state?.accounts?.[k] ? (k==="grants"&&!state?.online?badge("Offline"):badge("Configured","ok")) : badge("Check setup","wait");
 if(!state?.online) return badge("Offline");
 if(ready(k)) return badge(ready(k)+" ready","ok");
 if(rows(k).some(r=>r.status==="cooldown")) return badge("Cooling down","wait");
 if(rows(k).some(r=>r.status==="unchecked")) return badge("Unchecked");
 return badge("Unavailable");
}
function rpc(action,body={},delta) {
 return new Promise((resolve,reject)=>{
  if(!bridge) return reject(new Error("Open Jinja.exe to connect to the desktop service."));
  const id="ui-"+(++seq);
  let timer;
  const timeout=action==="start"?35000:action==="forge_demo"?25000:14000;
  if(action!=="chat"&&action!=="workspace") timer=setTimeout(()=>{requestMap.delete(id);reject(new Error("The desktop service did not reply in time."));},timeout);
  requestMap.set(id,{resolve,reject,timer,delta});
  bridge.postMessage({id,action,...body});
 });
}
bridge?.addEventListener("message",({data})=>{
 const req=requestMap.get(data.id);
 if(!req)return;
 if(data.event==="delta") {req.delta?.(data.text);return;}
 clearTimeout(req.timer);requestMap.delete(data.id);
 if(data.ok) req.resolve(data.result); else req.reject(new Error(data.error||"This action could not be completed."));
});
function notify(message){
 clearTimeout(toastTimer);$("#toast").textContent=message;$("#toast").classList.add("open");
 toastTimer=setTimeout(()=>$("#toast").classList.remove("open"),3600);
}
function log(kind,text,style="") {
 events.push({kind,text,style,at:clock(Date.now())});
 if(events.length>120)events.shift();
 paintLog();
}
function paintLog(){
 const box=$("#events"); if(!box)return;
 box.innerHTML=events.map(e=>`<div class="log"><time>${e.at}</time><b class="${e.style}">${esc(e.kind)}</b><span>${esc(e.text)}</span></div>`).join("")||"<small>No activity yet.</small>";
 box.scrollTop=box.scrollHeight;
}
function report(error){notify(error.message);log("Notice",error.message,"warn");}
function applyTheme(){
 const root=document.documentElement;
 root.dataset.theme=settings.theme==="system"?(matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light"):settings.theme==="dark"?"dark":"light";
 root.dataset.mascot=settings.mascot==="devil"?"devil":"ghost";
 $$(".mascot").forEach(i=>i.src="media/"+root.dataset.mascot+".png");
}
function updateChrome(){
 const folder=state?.workspace||"";
 $("#directory").textContent=folder.split(/[\\/]/).filter(Boolean).pop()||"Choose folder";
 $("#directory").parentNode.title=folder||"Choose folder";
 $("#rail-state").innerHTML=dot(state?.online?"ok":"")+(state?.online?"SSE online":"SSE offline");
 $("#chat-live").innerHTML=ids.some(k=>histories[k].busy)?dot("ok"):"";
}
async function refresh(action="status",silent=false) {
 if(busy)return;
 busy=true; $("#refresh").classList.add("busy");
 try {
  const next=await rpc(action);
  const changed=state?.online!==next.online;
  if(action==="status"&&state){
   for(const k of ["astra","alt"])next.lanes[k].forEach((r,i)=>{
    const prev=rows(k)[i];
    if(r.status==="cooldown"&&prev?.model===r.model&&prev.cooldown_until&&Date.parse(prev.cooldown_until)>Date.now())r.cooldown_until=prev.cooldown_until;
   });
  }
  state=next;
  if(changed||!events.length||!silent) {
   if(action==="workspace"){if(!state.canceled)log("Folder","CLI workspace updated.","good");}
   else {
    log("Proxy",state.online?`${state.started?"Started":"Connected to"} SSE on ${addr()} · ${state.latency_ms} ms local`:state.problem||"SSE offline",state.online?"good":"warn");
    if(state.online) log("Routes",`Astra ${ready("astra")}/${rows("astra").length} ready   ·   Alt ${ready("alt")}/${rows("alt").length} ready`);
    if(changed&&state.policy_ok)log("Policy","Outbound header policy verified.","good");
   }
  }
  updateChrome();
  if(page==="chat"&&$("#submit")){
   updateChatBar();
   if(!histories[current].messages.length)repaintMessages();
  }
  else if(!silent||["overview","routes","diagnostics"].includes(page))render();
  if(action==="start") notify(state.started?"SSE started.":"Using the running SSE proxy.");
 } catch(e){ report(e); if(!state)$("#content").innerHTML=`<div class="empty"><h2>Desktop connection unavailable</h2><p>${esc(e.message)}</p><button class="btn" data-act="refresh">Try again</button></div>`;}
 finally {busy=false;$("#refresh").classList.remove("busy");}
}
function city(){
 // Layered dusk skyline in the terminal mascot's palette.
 let seed=81;const rand=()=>((seed=seed*16807%2147483647)/2147483647);
 let art=`<svg class="sky" preserveAspectRatio="none" viewBox="0 0 760 180" aria-hidden="true">
 <defs><linearGradient id="dusk" x1="0" x2=".12" y1="0" y2="1"><stop stop-color="#373982"/><stop offset=".44" stop-color="#7a63d6"/><stop offset=".78" stop-color="#f7a8b6"/><stop offset="1" stop-color="#ffd1a0"/></linearGradient>
 <radialGradient id="glow"><stop stop-color="#ffe4cc" stop-opacity=".8"/><stop offset="1" stop-color="#ffb8c4" stop-opacity="0"/></radialGradient></defs>
 <path fill="url(#dusk)" d="M0 0h760v180H0z"/><ellipse cx="545" cy="143" rx="225" ry="85" fill="url(#glow)"/>
 <g fill="#f6c7e1" opacity=".35"><path d="M345 72h60l6-5h19l5-6h30l8 6h23l10 5h39l10 4H345zM610 95h45l8-5h14l6-6h26l8-7h23l7 8h13v15H610zM155 102h31l6-4h38l8-7h16l7 7h60l12 6H155Z"/></g>`;
 for(let i=0;i<79;i++){const x=rand()*760,y=rand()*115,s=i%11?1.4:3.5;art+=`<path d="M${x|0} ${y|0}h${s}v${s}h-${s}Z" fill="#fff" opacity="${.35+rand()*.55}"/>`;}
 for(const [x,y] of [[327,37],[522,73],[695,32],[426,99],[733,55]])art+=`<path d="M${x} ${y-5}l1 4 4 1-4 1-1 4-1-4-4-1 4-1z" fill="#fff5c5"/>`;
 for(let layer=0;layer<3;layer++){
  const color=["#9c75bf","#564898","#262755"][layer];
  for(let x=0;x<760;){
   const w=10+(rand()*(layer?38:17)|0),h=11+(rand()*(58-layer*13)|0)+Math.abs(x-555)*.03+(2-layer)*8;
   const y=180-(h|0);
   art+=`<path fill="${color}" d="M${x} 180V${y}h${w+1}V180Z"/>`;
   if(rand()<.3)art+=`<path d="M${x+3} ${y}v-5h6v5z" fill="${color}"/>`;
   if(layer)for(let i=x+4;i<x+w-3;i+=6)for(let j=y+6;j<174;j+=7)if(rand()<.22)art+=`<path d="M${i} ${j}h3v3h-3z" opacity=".76" fill="${rand()>.3?"#fcd798":"#a594ff"}"/>`;
   x+=w;
  }
 }
 return art+`<g fill="#292657"><path d="M466 161v-64h5V85h3V64h2v21h3v12h6v64zM696 175v-57h-2v-6h8V97h6V53h2v44h6v15h9v6h-2v57z"/></g><path d="M469 105h12m-12 10h12m219 6h18m-18 10h18" stroke="#f6c086" stroke-width="2"/><circle cx="709" cy="53" r="2" fill="#ffa776"/></svg>`;
}
const dusk=city();
function overview(){
 const online=state.online;
 return `<section class="overview">
 <div class="hero">${dusk}<img class="mascot" alt=""><div>
  <h2>${dot(online?"ok":"wait")}SSE proxy ${online?"online":"offline"}</h2>
  <div class="hero-meta"><button class="mono" data-act="copy-endpoint" title="Copy address">${esc(addr())}${icon("copy")}</button><span>${online?state.latency_ms+" ms local latency":esc(state.problem)}</span></div>
  <div class="hero-acts">${online?`<button data-page="routes">View routes ${icon("arrow")}</button><span class="safety">${icon("shield")}Header policy verified</span>`:
   `<button data-act="start">${icon("bolt")}Start proxy</button><button data-page="diagnostics">Diagnostics</button>`}
  </div></div></div>
 <div class="duo">
  <div class="panel connect"><div class="section-title"><h2>Connections <span class="count">4</span></h2><small>Select to inspect</small></div>
   ${ids.map(k=>`<button data-connection="${k}" class="connection ${current===k?"selected":""}" aria-pressed="${k===current}">${glyph(k)}<div class="trunc"><strong>${channels[k].name}</strong><small>${channels[k].info}</small></div>${laneBadge(k)}${icon("chevron")}</button>`).join("")}
  </div>
  <div class="panel inspect">
   <div class="section-title"><div class="row">${glyph(current)}<h2>${channels[current].name}</h2></div>${laneBadge(current)}</div>
   <div class="details">
    ${field("Model",model(current),true)}
    ${field("Connection",isProxy(current)?"SSE proxy":current==="chatgpt"?"ChatGPT login":"org_proxy")}
    ${isProxy(current)?field("Pool",current+"_pool",true):field("Provider",current==="chatgpt"?"OpenAI":"Responses API")}
    ${isProxy(current)?field("Ready routes",ready(current)+" of "+rows(current).length):field("Route check",state.accounts[current]?"Passed":"Check configuration")}
    ${field("Reasoning",title(histories[current].effort))}
   </div>
   <button data-page="chat" class="btn primary">Open ${channels[current].name} chat ${icon("arrow")}</button>
  </div>
 </div>
 <div class="console"><div class="section-title"><h3>${icon("terminal")}Activity</h3><div class="row"><button class="iconbtn" title="Copy activity" aria-label="Copy activity" data-act="copy-log">${icon("copy")}</button><button class="iconbtn" title="Clear activity" aria-label="Clear activity" data-act="clear-log">${icon("clear")}</button></div></div><div id="events" role="log" class="log-body"></div></div>
 </section>`;
}

const title=str=>str.charAt(0).toUpperCase()+str.slice(1);
function rowItem(label,info,tail){
 return `<div class="switchrow"><div><strong>${esc(label)}</strong>${info?`<p>${esc(info)}</p>`:""}</div>${tail}</div>`;
}
function routes(){
 const pool=k=>`<div class="panel block">
 <div class="section-title"><div class="row">${glyph(k)}<h2>${channels[k].name} pool</h2></div>${laneBadge(k)}</div>
 ${rows(k).map((r,i)=>{
   let t=r.cooldown_until?`<small class="timing">Check after ${esc(clock(r.cooldown_until))} local</small>`:"";
   const status={ready:"Ready",unconfigured:"Unavailable",cooldown:"Cooldown",unchecked:"Unchecked"}[r.status];
   return `<div class="route-item"><small class="mono">${String(i+1).padStart(2,"0")}</small><div class="trunc"><strong class="mono trunc" title="${esc(r.model)}">${esc(r.model)}</strong>${t}</div>${badge(status,r.status==="ready"?"ok":r.status==="cooldown"?"wait":"")}</div>`;
 }).join("")||`<div class="route-item"><p>${state.online?"No routes configured.":"Connect the local proxy to see routes."}</p></div>`}
 </div>`;
 return `<section class="stack">
  <div class="panel block"><div class="section-title"><div><h2>Local proxy</h2><p class="mono">${esc(addr())} &nbsp; · &nbsp; ${esc(state.online?state.build_id:state.problem)}</p></div>
   <div class="row">${state.online?`<button data-act="routes" class="btn">${icon("time")}Check cooldowns</button>`:`<button class="btn primary" data-act="start">${icon("bolt")}Start proxy</button>`}</div></div></div>
  <div class="settings-grid">${pool("astra")}${pool("alt")}</div>
  <div class="panel block"><h2>Account paths</h2>
   ${rowItem("ChatGPT Direct","Desktop sign-in · built-in OpenAI provider",laneBadge("chatgpt"))}
   ${rowItem("Grants","Codex CLI · org_proxy · Responses via 127.0.0.1:8787/v1",laneBadge("grants"))}
  </div>
  <p class="note">${icon("shield")}Readiness reflects local checks. No messages were sent to a model. Manage route entries in the CLI with /pool and /alt.</p>
 </section>`;
}
const tools=[
 ["terminal","Proxy inspector","See route details, model limits, and cooldown times.","/routes"],
 ["box","Forge","Resume or verify a multi-stage task in the selected workspace.","/forge status"],
 ["branches","DAG workers","Review available worker and verification options before running a plan.","/help"],
 ["file","Workspace files","Browse project files, stage edits, and review changes before applying them.","/pwd"],
 ["code","Middleware","Inspect local text rules and middleware state.","/mw status"],
 ["time","Task history","View previous task results for the current tab.","/history"]
];
function toolPage(){
 return `<section class="stack">
 <div class="panel block"><div class="section-title"><h2>CLI workspace</h2><button class="btn sm" data-act="workspace">${icon("folder")}Choose folder</button></div>
 <p class="mono trunc" title="${esc(state.workspace)}">${esc(state.workspace)}</p></div>
 <div class="panel block"><div class="section-title"><div><h2>Forge demo</h2>
 <p id="demo-status" role="status">${esc(demoStatus||"Run three offline stages, verify the output and roll back in a temporary folder.")}</p></div>
 <button class="btn primary" data-act="forge-demo" ${runningDemo?"disabled":""}>${icon("bolt")}${runningDemo?"Running…":"Run demo"}</button></div></div>
 <p class="note">${icon("terminal")}Copy a command, then open the CLI here. Commands run only when you submit them in the terminal.</p>
 <div class="toolgrid">${tools.map(([id,name,desc,command],i)=>`<article class="tool panel"><div class="row">${glyph(id)}<h3>${name}</h3></div><p>${desc}</p>
 <div class="row"><code>${command}</code><div class="spacer"></div><button class="link" data-copy="${i}">${icon("copy")}Copy</button></div></article>`).join("")}</div></section>`;
}
function diagnostics(){
 const check=(k,b)=>rowItem(k,"",badge(b?"Passed":"Not detected",b?"ok":"wait"));
 const checks=diag?[
 ["Python "+diag.python,true],["PowerShell",diag.powershell],["Codex CLI",diag.codex],["DAG packer",diag.dag],["WSL",diag.wsl],
 ...Object.entries(diag.packages)
 ].map(([k,b])=>check(k,b)).join(""):"<p>Run checks to inspect dependencies on this PC.</p>";
 return `<section class="stack"><div class="panel block"><div class="section-title"><h2>Local diagnostics</h2>
 <button data-act="doctor" class="btn primary">${icon("pulse")}Run checks</button></div><p>Check installed tools and routing. This does not send a chat or test provider credit.</p></div>
 <div class="settings-grid">
 <div class="panel block"><h2>Runtime${diag?" · Forge "+esc(diag.version):""}</h2>${checks}</div>
 <div class="panel block"><h2>Service checks</h2>
 ${check("SSE on port 8787",state.online)}
 ${check("Header policy",state.policy_ok)}
 ${check("Stateless routing",state.stateless)}
 ${check("Isolated workers",state.worker_isolation)}
 ${check("Model downgrade protection",state.no_downgrade)}
 ${check("ChatGPT configuration",state.accounts.chatgpt)}
 ${check("Grants configuration",state.accounts.grants)}
 </div></div>
 <p class="note">${icon("shield")}Only the local proxy status and dependency checks are displayed. Keys and cookies stay out of the panel.</p></section>`;
}
function segments(key,choices) {
 return `<div class="segments">${Object.entries(choices).map(([v,label])=>`<button data-setting="${key}" data-value="${v}" class="${settings[key]===v?"active":""}" aria-pressed="${settings[key]===v}">${label}</button>`).join("")}</div>`;
}
function preferences(){
 return `<section class="stack"><div class="panel block"><h2>Desktop preferences</h2>
 ${rowItem("Appearance","Choose a color scheme.",segments("theme",{light:"Light",dark:"Dark",system:"System"}))}
 ${rowItem("Mascot","Use the original terminal artwork.",segments("mascot",{ghost:"Ghost",devil:"Devil"}))}
 ${rowItem("Send message","Choose the send shortcut.",segments("sendKey",{Enter:"Enter",Ctrl:"Ctrl + Enter"}))}
 ${rowItem("Refresh status","Check the local proxy every 30 seconds while visible.",segments("poll",{on:"On",off:"Off"}))}
 </div><div class="panel block"><div class="section-title"><h2>Proxy configuration</h2><button class="link" data-page="routes">View routes ${icon("arrow")}</button></div>
 ${rowItem("Middleware","Managed in the terminal with /mw status.",badge(!state.online?"Offline":state.middleware.enabled?"Enabled":"Disabled",state.middleware.enabled?"ok":""))}
 ${rowItem("Header policy","Content-Type and Accept · OpenAI/Python 1.68.2",badge(state.policy_ok?"Verified":"Unknown",state.policy_ok?"ok":""))}
 ${rowItem("Conversation storage","Per-tab history and unsent drafts stay in memory until you close Jinja.","")}
 </div><p class="note">${icon("shield")}Only display preferences are saved locally. Account settings stay in their respective Codex homes.</p></section>`;
}
function answerHTML(value){
 const parts=value.split("\x60\x60\x60");
 return parts.map((x,i)=>i%2?`<pre>${esc(x.replace(/^[\w.+-]*\n/,""))}</pre>`:`<p>${esc(x).replace(/\*\*([^*\n]+)\*\*/g,"<strong>$1</strong>").replace(/\x60([^\x60\n]+)\x60/g,"<code>$1</code>")}</p>`).join("");
}
function messages(){
 const h=histories[current];
 if(!h.messages.length)return `<div class="empty"><img class="mascot" alt=""><h2>Chat with ${channels[current].name}</h2>
 <p>${sendable(current)?"Messages stay in this tab. Check the selected model and reasoning level before sending.":isProxy(current)?"No route is ready for this tab. Inspect routes or choose another tab to continue.":"Check the account path in Diagnostics before sending a message."}</p>
 ${!sendable(current)?`<button class="link" data-page="${isProxy(current)?"routes":"diagnostics"}">Check availability ${icon("arrow")}</button>`:""}</div>`;
 return h.messages.map((m,i)=>m.user?`<div class="bubble user">${esc(m.text)}</div>`:
  `<div class="bubble ${m.error?"error":""}"><div class="by">${esc(m.label)}${m.text&&!m.partial?`<button data-answer="${i}" class="link" title="Copy answer" aria-label="Copy answer">${icon("copy")}</button>`:""}</div>${answerHTML(m.text||"Waiting for a reply…")}</div>`).join("");
}
function chat(){
 const h=histories[current];
 return `<section class="chat">
 <div class="tabs panel">${ids.map(k=>`<button class="${current===k?"active":""}" data-chat="${k}">${icon(channels[k].icon)}${channels[k].name}${histories[k].busy?dot("ok"):""}</button>`).join("")}</div>
 <div class="panel talk">
  <div class="talk-top"><strong id="chat-model" class="trunc"></strong><small>Read-only chat</small><div class="spacer"></div><span id="chat-status"></span>
  <button class="iconbtn quiet" data-act="confirm" title="Clear conversation" aria-label="Clear conversation">${icon("clear")}</button></div>
  <div class="messages" id="messages" aria-live="polite">${messages()}</div>
  <div class="composer"><textarea id="prompt" aria-label="Message" placeholder="Message ${channels[current].name}…" rows="2" maxlength="65536" spellcheck="true"></textarea>
  <div class="row"><select id="effort" aria-label="Reasoning effort">${["low","medium","high"].map(e=>`<option value="${e}" ${e===h.effort?"selected":""}>${title(e)} effort</option>`).join("")}</select>
  <small class="send-note">${settings.sendKey==="Enter"?"Shift + Enter for a new line":"Ctrl + Enter to send"}</small>
  <button class="btn primary" id="submit" data-act="send"></button></div></div>
 </div></section>`;
}
function updateChatBar(){
 if(page!=="chat"||!$("#submit"))return;
 const h=histories[current], button=$("#submit");
 $("#chat-model").textContent=model(current);
 $("#chat-status").innerHTML=laneBadge(current);
 button.disabled=!h.busy&&(!h.draft.trim()||!sendable(current));
 button.innerHTML=h.busy?icon("stop")+"Stop":icon("send")+"Send";
 button.title=sendable(current)?"": "Choose an available tab first";
 $("#effort").disabled=h.busy;
}
function repaintMessages(force=false){
 const el=$("#messages");if(!el)return;
 const bottom=el.scrollHeight-el.scrollTop-el.clientHeight<80;
 el.innerHTML=messages();applyTheme();
 if(bottom||force)el.scrollTop=el.scrollHeight;
 updateChatBar();updateChrome();
}
async function send(){
 const k=current,h=histories[k],text=h.draft.trim();
 if(h.busy)return rpc("stop",{lane:k});
 if(!text||!sendable(k))return;
 if(new TextEncoder().encode(text).length>65536) return notify("Message too long. Shorten it to 64 KiB.");
 const answer={text:"",partial:true,label:"Jinja · "+channels[k].name};
 h.busy=true;h.messages.push({user:true,text},answer);h.draft="";$("#prompt").value="";$("#prompt").style.height="";
 repaintMessages(true);
 try {
  const r=await rpc("chat",{lane:k,text,effort:h.effort},v=>{answer.text=v;if(page==="chat"&&current===k)repaintMessages();});
  answer.text=r.text;answer.label="Jinja · "+channels[r.served_lane||k].name+" · "+r.model;
  log("Chat",channels[k].name+" completed a turn.","good");
 }catch(e){
  answer.text=e.message;answer.error=true;
  if(!h.draft)h.draft=text;
  log("Chat",channels[k].name+" did not complete the turn.","warn");
 }finally{
  h.busy=false;answer.partial=false;
  if(page==="chat"&&current===k){$("#prompt").value=h.draft;repaintMessages();}
  updateChrome();
  if(page==="chat"&&current!==k)$$(".tabs button").find(el=>el.dataset.chat===k)?.querySelector(".dot")?.remove();
 }
}

function render(){
 if(!state)return;
 $("#page-title").textContent=pages[page];
 $$("nav button").forEach(b=>{b.classList.toggle("active",b.dataset.page===page);b.title=pages[b.dataset.page];b.setAttribute("aria-current",b.dataset.page===page?"page":"false");});
 const top=$("#header-action");
 top.style.display=page==="chat"?"none":"inline-flex";
 const offset=$("#content").scrollTop;
 $("#content").innerHTML=({overview,chat,routes,tools:toolPage,diagnostics,settings:preferences})[page]();
 $("#content").scrollTop=offset;
 if(page==="chat"){
  $("#prompt").value=histories[current].draft;
  updateChatBar();
  $("#messages").scrollTop=$("#messages").scrollHeight;
 }
 updateChrome();applyTheme();paintLog();
}
function navigate(where,lane){
 if(!Object.hasOwn(pages,where))return;
 if(lane&&Object.hasOwn(channels,lane))current=lane;
 page=where;$("#content").scrollTop=0;render();
 if(where==="diagnostics"&&!diag)doctor().catch(report);
 if(where==="chat")$("#prompt")?.focus();
}
async function doctor(){
 diag=await rpc("doctor");log("System","Local dependency check complete.","good");
 if(page==="diagnostics")render();
}
async function forgeDemo(){
 if(runningDemo)return;
 runningDemo=true;demoStatus="Running the offline demo…";
 if(page==="tools")render();
 try{
  const r=await rpc("forge_demo");
  if(!r.verified||!r.rolled_back)throw new Error("The demo did not finish verification.");
  demoStatus=r.stages+" stages verified and rolled back in "+r.elapsed_ms+" ms.";
  log("Forge",demoStatus,"good");
 }catch(e){demoStatus=e.message;report(e);}
 finally{runningDemo=false;if(page==="tools")render();}
}
async function copy(text){
 if(!text)return notify("Nothing to copy.");
 try{await navigator.clipboard.writeText(text);}
 catch{
  const el=document.createElement("textarea");el.value=text;el.style.cssText="position:fixed;left:-9999px";document.body.append(el);el.select();
  const ok=document.execCommand("copy");el.remove();if(!ok)return notify("Clipboard unavailable.");
 }
 notify("Copied to clipboard.");
}
const commands=[
 ...Object.keys(pages).map((p,i)=>[pages[p],["grid","chat","route","box","pulse","tune"][i],()=>navigate(p),i<4?"Ctrl "+(i+1):""]),
 ...ids.map(k=>["Chat with "+channels[k].name,channels[k].icon,()=>navigate("chat",k),""]),
 ["Open CLI in workspace","terminal",()=>act("terminal"),"Ctrl T"],
 ["Choose CLI workspace","folder",()=>act("workspace"),""],
 ["Refresh local status","refresh",()=>refresh(),"Ctrl R"],
 ["Start or reuse SSE","bolt",()=>refresh("start"),""],
 ["Check route cooldowns","time",()=>{navigate("routes");return refresh("routes");},""],
 ["Run local diagnostics","pulse",()=>{navigate("diagnostics");if(diag)return doctor();},""]
];
let resultIndex=0, filtered=[];
function searchCommands(){
 const term=$("#search").value.trim().toLowerCase();
 filtered=commands.filter(c=>c[0].toLowerCase().includes(term));
 resultIndex=0;
 $("#results").innerHTML=filtered.map(([name,id,,shortcut],i)=>`<button data-result="${i}" class="${i?"":"active"}">${icon(id)}${esc(name)}<span class="spacer"></span>${shortcut?`<kbd>${shortcut}</kbd>`:""}</button>`).join("")||"<p>No matching commands.</p>";
 $("#results").scrollTop=0;
}
async function execute(i){if(!filtered[i])return;$("#command-dialog").close();await filtered[i][2]();}
async function act(action){
 switch(action){
 case "refresh":return refresh("status");
 case "start":notify("Checking the local proxy…");return refresh("start");
 case "routes":return refresh("routes");
 case "workspace":return refresh("workspace");
 case "doctor":return doctor();
 case "forge-demo":return forgeDemo();
 case "terminal":await rpc("terminal");notify("Opening Jinja CLI…");log("CLI","Opened the terminal in the selected workspace.","good");return;
 case "copy-endpoint":return copy("http://"+addr());
 case "copy-log":return copy(events.map(e=>e.at+"  "+e.kind+"  "+e.text).join("\n"));
 case "clear-log":events.length=0;paintLog();return;
 case "palette":$("#search").value="";searchCommands();$("#command-dialog").showModal();$("#search").focus();return;
 case "confirm":$("#confirm-message").textContent="This clears only the "+channels[current].name+" tab and its draft. Any unfinished reply will be discarded.";$("#confirm").showModal();return;
 case "dismiss":$("#confirm").close();return;
 case "clear":{
  const k=current;$("#confirm").close();await rpc("clear",{lane:k});
  histories[k]={messages:[],draft:"",effort:histories[k].effort,busy:false};
  if(page==="chat"&&current===k)render();notify("Conversation cleared.");return;
 }
 case "send":return send();
 }
}
async function click(el){
 const d=el.dataset;
 if(d.result!==undefined)return execute(Number(d.result));
 if(d.act)return act(d.act);
 if(d.page)return navigate(d.page);
 if(d.chat)return navigate("chat",d.chat);
 if(d.connection){current=d.connection;render();return;}
 if(d.copy!==undefined)return copy(tools[Number(d.copy)][3]);
 if(d.answer!==undefined)return copy(histories[current].messages[Number(d.answer)].text);
 if(d.setting){
  settings[d.setting]=d.value;
  try{localStorage.setItem("jinja-display",JSON.stringify(settings));}catch{notify("Preferences will apply to this session only.");}
  render();
 }
}
document.addEventListener("click",e=>{
 if(e.target instanceof HTMLDialogElement&&e.target.id==="command-dialog")e.target.close();
 const b=e.target.closest("button");if(b&&!b.disabled)click(b).catch(report);
});
document.addEventListener("input",e=>{
 if(e.target.id==="search")searchCommands();
 if(e.target.id==="prompt"){
  histories[current].draft=e.target.value;updateChatBar();
  e.target.style.height="auto";e.target.style.height=Math.min(145,e.target.scrollHeight)+"px";
 }
});
document.addEventListener("change",e=>{if(e.target.id==="effort")histories[current].effort=e.target.value;});
document.addEventListener("keydown",e=>{
 if(e.isComposing||e.altKey)return;
 if($("#command-dialog").open){
  if(e.key==="ArrowUp"||e.key==="ArrowDown"){
   e.preventDefault();if(!filtered.length)return;
   resultIndex=(resultIndex+(e.key==="ArrowUp"?-1:1)+filtered.length)%filtered.length;
   $$("#results button").forEach((b,i)=>b.classList.toggle("active",i===resultIndex));
   $("#results button.active").scrollIntoView({block:"nearest"});
  }else if(e.key==="Enter"&&e.target.id==="search"){e.preventDefault();execute(resultIndex).catch(report);}
  return;
 }
 if($("#confirm").open)return;
 if(e.ctrlKey&&!e.shiftKey){
  const k=e.key.toLowerCase();
  if(["1","2","3","4"].includes(k)){e.preventDefault();navigate(Object.keys(pages)[Number(k)-1]);return;}
  const action={k:"palette",r:"refresh",t:"terminal"}[k];
  if(action){e.preventDefault();act(action).catch(report);return;}
 }
 if(e.target.id==="prompt"&&e.key==="Enter"&&!e.shiftKey&&(settings.sendKey==="Enter"||e.ctrlKey)){
  e.preventDefault();if(!histories[current].busy)send().catch(report);
 }
});
matchMedia("(prefers-color-scheme: dark)").addEventListener("change",applyTheme);
applyTheme();
const first=location.hash.slice(1);
if(Object.hasOwn(pages,first))page=first;
refresh().then(()=>{if(page==="diagnostics"&&!diag)doctor().catch(report);});
setInterval(()=>{if(settings.poll==="on"&&!document.hidden&&!document.querySelector("dialog[open]"))refresh("status",true);},30000);

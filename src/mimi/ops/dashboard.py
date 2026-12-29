"""Render a self-contained dashboard with static snapshot and optional live loopback health."""

import re

from . import agent_job, github, zip_bundle
from .manifest import agent_jobs_run_dir, root, timestamp
from .protocol import atomic, encode, packet_type

HTML = """<!doctype html>
<html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self' https://api.github.com; base-uri 'none'; form-action 'none'">
<meta name="referrer" content="no-referrer">
<title>Mimi worker dashboard</title>
<style>
body{background:#f4f2ec;color:#1d211c;font:1rem system-ui;margin:2rem auto;padding:0 1rem;max-width:74rem}
h1,h2,h3{line-height:1.18;margin:.3rem 0}header{border-bottom:2px solid #32634e;padding-bottom:.8rem}
article,aside,.seg-card{background:white;border:1px solid #ccd2c8;border-radius:.6rem;margin:1rem 0;padding:1rem}
.seg-card{background:#fafbf9;border-color:#d4dcd6;margin:.6rem 0;padding:.75rem .9rem}
.collected-card{border-color:#2d6a4f;background:#f3f9f5}
.attention-card{border-color:#b45309;background:#fffbf2}
.error-card{border-color:#b91c1c;background:#fef2f2}
.running-card{border-color:#1d4ed8;background:#f0f6ff}
button{background:#204e3b;color:white;border:0;border-radius:.35rem;padding:.45rem .75rem;margin:.25rem .35rem .25rem 0;cursor:pointer;font-size:.9rem;min-height:36px}
button.primary{background:#186646;font-weight:600;padding:.55rem .95rem}
button.secondary{background:#3d5a4f}
button.github-btn{background:#24292f}
button.filter-btn{background:#e4ede8;color:#1b4332;font-weight:600;padding:.35rem .7rem}
button.filter-btn.active{background:#186646;color:white}
button:disabled{background:#9aa5a0;cursor:not-allowed}
:where(button,a,input,summary):focus-visible{outline:3px solid #1d4ed8;outline-offset:2px}
.badge{display:inline-block;background:#e4ede8;color:#1b4332;border-radius:.3rem;padding:.15rem .5rem;font-size:.8rem;margin:0 .35rem .2rem 0;font-weight:600}
.badge.healthy,.badge.collected{background:#d8f3dc;color:#1b4332}
.badge.running{background:#dbeafe;color:#1e40af}
.badge.attention{background:#fef3c7;color:#92400e}
.badge.error{background:#fee2e2;color:#991b1b}
.badge.tier{background:#ede9fe;color:#5b21b6}
.badge.live{background:#d8f3dc;color:#1b4332}
.badge.offline{background:#fef3c7;color:#92400e}
.badge.overlap{background:#fef3c7;color:#92400e}
.health-toolbar{display:flex;flex-wrap:wrap;align-items:center;gap:.45rem .8rem;margin:.6rem 0}
.inline-check{display:inline-flex;align-items:center;gap:.3rem;font-size:.9rem;color:#2b3a30;cursor:pointer}
.inline-check input{margin:0}
.global-issues{background:#fef2f2;border:1px solid #fca5a5;border-radius:.45rem;padding:.6rem .85rem;margin:.5rem 0;color:#7f1d1d}
.global-issues.warn{background:#fffbf2;border-color:#fcd34d;color:#78350f}
.prompt-bar{display:flex;flex-wrap:wrap;align-items:center;gap:.2rem;margin:.4rem 0}
.filters{display:flex;flex-wrap:wrap;align-items:center;gap:.35rem;margin:.8rem 0}
.search-input{padding:.4rem .65rem;border:1px solid #b7c4bc;border-radius:.35rem;font-size:.9rem;min-width:14rem;margin:0}
.seg-list{margin-top:.6rem;padding-left:.6rem;border-left:3px solid #cbd5ce}
.issues{color:#991b1b;font-size:.9rem;margin:.3rem 0}
.meta{color:#415547;font-size:.9rem;margin:.25rem 0}
small,summary{color:#415547}textarea{display:block;width:98%;min-height:11rem;margin-top:.6rem;font-family:monospace;font-size:.82rem}
a{color:#204e3b}ul{padding-left:1.3rem;margin:.3rem 0}label{display:block}input{margin:.4rem 0}
.hidden{display:none!important}
</style>
<header>
  <h1>Mimi worker dashboard <span id="mode-pill" class="badge offline">Offline Snapshot (file://)</span></h1>
  <p id="run"></p>
  <p id="totals"></p>
  <p><span class="badge" id="isolated"></span><span class="badge attention" id="open-isolations"></span>
  <span id="retry-hint"></span></p>
  <div class="health-toolbar">
    <button id="btn-check-health" type="button" class="primary">Check Batch Health</button>
    <label class="inline-check"><input id="toggle-autorefresh" type="checkbox"> Auto-refresh (30s)</label>
    <label id="wrap-github" class="inline-check hidden"><input id="toggle-github" type="checkbox"> Include GitHub (main)</label>
    <button id="btn-copy-serve" type="button" class="secondary hidden">Copy Serve Command</button>
    <span id="copy-serve-status" class="meta" role="status"></span>
  </div>
  <p id="health-banner" class="meta" aria-live="polite"></p>
  <div id="global-issues" class="global-issues hidden" role="alert"></div>
  <div id="filters" class="filters"></div>
</header>
<main id="workers"></main>
<script id="snapshot" type="application/json">SNAPSHOT</script>
<script id="mimi-live" type="application/json">LIVE_CONFIG</script>
<script>
"use strict";
const view=JSON.parse(document.querySelector("#snapshot").textContent);
const liveCfg=JSON.parse(document.querySelector("#mimi-live").textContent);
const el=(tag,label,parent,cls)=>{const n=document.createElement(tag); if(label)n.textContent=label; if(cls)n.className=cls; parent.append(n); return n;};
const button=(label,fn,parent,cls,disabled)=>{const b=el("button",label,parent,cls); b.type="button"; if(disabled)b.disabled=true; b.onclick=fn; return b;};
const copyText=async(value,statusEl,parent)=>{
  try{await navigator.clipboard.writeText(value); if(statusEl)statusEl.textContent="Copied ";}
  catch{
    const field=el("textarea","",parent||document.body);
    field.value=value; field.readOnly=true; field.focus(); field.select();
    if(statusEl)statusEl.textContent="Select and copy manually ";
  }
};
const copy=(label,value,parent,cls)=>{
  const status=el("span","",parent,"meta");
  status.setAttribute("role","status");
  button(label,()=>copyText(value,status,parent),parent,cls);
};
const healthLabel=s=>s==="collected"?"Collected":s==="running"?"Running":s==="attention"?"Attention":s==="error"?"Error":s==="idle"?"Idle":"Healthy";
const cardCls=h=>h==="collected"?"collected-card":h==="running"?"running-card":h==="attention"?"attention-card":h==="error"?"error-card":"";
const serveCmd="mimi dashboard --serve --open";
const runEl=document.querySelector("#run");
const totalsEl=document.querySelector("#totals");
const bannerEl=document.querySelector("#health-banner");
const globalIssuesEl=document.querySelector("#global-issues");
const modePillEl=document.querySelector("#mode-pill");
const checkBtn=document.querySelector("#btn-check-health");
const autoToggle=document.querySelector("#toggle-autorefresh");
const ghWrap=document.querySelector("#wrap-github");
const ghToggle=document.querySelector("#toggle-github");
const copyServeBtn=document.querySelector("#btn-copy-serve");
const copyServeStatus=document.querySelector("#copy-serve-status");
copyServeBtn.onclick=()=>copyText(serveCmd,copyServeStatus,copyServeBtn.parentElement);

const formatRunLine=(runId,mode,profile,state,checked,lanes)=>{
  if(!runId)return "No active dispatch · Last checked "+(checked||"");
  return [runId,mode,profile,state,"Last checked "+checked].concat(lanes&&lanes.length?["Lanes: "+lanes.join(", ")]:[]).join(" · ");
};
const formatTotalsLine=(received,total,review)=>
  received+"/"+total+" packs collected · "+review.drafts+" drafts · "+
  review.soft_flags+" soft warnings · "+review.hard_flags+" hard flags · "+review.approved+" reviewed or approved";
function renderIsolation(review={}) {
  document.querySelector("#isolated").textContent="Isolated "+(review.isolated||0);
  document.querySelector("#open-isolations").textContent="Open Isolations "+(review.open_isolations||0);
  document.querySelector("#retry-hint").textContent=review.open_isolations>0?"Run Option 5 or: mimi retry-isolated":"";
}
const formatHealthBanner=(checked,hs,elapsedMs,suffix)=>
  "Health ("+checked+(typeof elapsedMs==="number"?" · "+elapsedMs+"ms":"")+"): "+
  hs.healthy+" healthy · "+hs.running+" running · "+hs.attention+" attention · "+
  hs.error+" error · "+hs.collected+" collected"+(suffix?" "+suffix:"");

runEl.textContent=formatRunLine(view.run,view.mode,view.profile,view.state,view.checked,view.lanes);
renderIsolation(view.review);
totalsEl.textContent=formatTotalsLine(view.received,view.total,view.review||{drafts:0,soft_flags:0,hard_flags:0,approved:0});

const renderGlobalIssues=(items,opts)=>{
  const list=(items||[]).filter(Boolean);
  if(!list.length&&!(opts&&opts.reload)){
    globalIssuesEl.classList.add("hidden");
    globalIssuesEl.classList.remove("warn");
    globalIssuesEl.replaceChildren();
    return;
  }
  globalIssuesEl.classList.remove("hidden");
  globalIssuesEl.classList.toggle("warn",Boolean(opts&&opts.warn));
  const nodes=[];
  if(opts&&opts.reload){
    const p=document.createElement("p");
    p.textContent=opts.reload+" ";
    const b=document.createElement("button");
    b.type="button"; b.textContent="Reload Dashboard";
    b.onclick=()=>window.location.reload();
    p.append(b);
    nodes.push(p);
  }
  if(list.length){
    const ul=document.createElement("ul");
    for(const msg of list){
      const li=document.createElement("li"); li.textContent=msg; ul.append(li);
    }
    nodes.push(ul);
  }
  globalIssuesEl.replaceChildren(...nodes);
};

if(view.healthSummary){
  bannerEl.textContent=formatHealthBanner(
    view.checked,view.healthSummary,view.elapsedMs,
    liveCfg.live?"":"(offline snapshot)"
  );
}else if(!view.run){
  bannerEl.textContent="No dispatch found yet. Start a job via mimi.bat or click Check Batch Health after starting one.";
}
renderGlobalIssues(view.globalIssues||[],{warn:false});

const parent=document.querySelector("#workers");
if(view.stale)el("p","Transport observation unavailable. Local receipts remain visible.",parent,"issues");

const cards={};
const batchRefs={};
const workerRefs={};
const filterable=[];
const segWraps=[];
let activeFilter="all";
let searchQuery="";

const setFilter=mode=>{
  activeFilter=mode;
  for(const btn of document.querySelectorAll(".filter-btn"))btn.classList.toggle("active",btn.dataset.f===mode);
  const q=searchQuery.trim().toLowerCase();
  for(const item of filterable){
    let show=true;
    if(mode==="remaining")show=item.status!=="collected";
    else if(mode==="active")show=item.status==="running";
    else if(mode==="attention")show=item.status==="attention"||item.status==="error";
    else if(mode==="collected")show=item.status==="collected";
    if(show&&q)show=item.searchText.includes(q);
    item.node.classList.toggle("hidden",!show);
  }
};
const filterBar=document.querySelector("#filters");
for(const [key,label] of [["all","All"],["remaining","Remaining"],["active","Running"],["attention","Attention / Error"],["collected","Collected"]]){
  const b=button(label,()=>setFilter(key),filterBar,"filter-btn"+(key==="all"?" active":""));
  b.dataset.f=key;
}
const searchInput=el("input","",filterBar,"search-input");
searchInput.id="search-filter";
searchInput.type="search";
searchInput.placeholder="Filter b01, w12, Enemies, unit...";
searchInput.setAttribute("aria-label","Filter batches or segments");
searchInput.oninput=()=>{searchQuery=searchInput.value||""; setFilter(activeFilter);};
const renderPromptDetails=(items,host)=>{
  const valid=items.filter(x=>x.text);
  if(!valid.length)return null;
  const d=el("details","",host);
  el("summary","View prompts ("+valid.length+")",d);
  for(const item of valid){
    el("small",item.label,d);
    const t=el("textarea","",d); t.readOnly=true; t.value=item.text;
  }
  return d;
};
const renderIssuesList=(host,items)=>{
  const list=(items||[]).filter(Boolean);
  if(!list.length){host.classList.add("hidden"); host.replaceChildren(); return;}
  host.classList.remove("hidden");
  const nodes=list.map(msg=>{const li=document.createElement("li"); li.textContent=msg; return li;});
  host.replaceChildren(...nodes);
};

if(!view.run){
  const empty=el("article","",parent);
  el("h2","Idle",empty);
  el("p","No active or previous dispatch is recorded in this workspace yet.",empty,"meta");
}else if(view.mode==="hybrid"&&Array.isArray(view.batches)&&view.batches.length){
  const byId=Object.fromEntries(view.workers.map(w=>[w.id,w]));
  const collapseByDefault=view.batches.length>6;
  if(collapseByDefault){
    let allExpanded=false;
    const toggleAllBtn=button("Expand All Segments",()=>{
      allExpanded=!allExpanded;
      for(const sw of segWraps)sw.open=allExpanded;
      toggleAllBtn.textContent=allExpanded?"Collapse All Segments":"Expand All Segments";
    },filterBar,"secondary");
    toggleAllBtn.id="btn-toggle-segments";
  }
  for(const batch of view.batches){
    const bCard=el("article","",parent,cardCls(batch.health));
    el("h2",batch.id+" (Agent Batch · "+batch.workerIds.length+" segments)",bCard);
    const badges=el("p","",bCard);
    el("span","Agent Batch",badges,"badge tier");
    const bHealthBadge=el("span",healthLabel(batch.health),badges,"badge "+(batch.health||"healthy"));
    el("span",batch.scopeLabel||"Unified",badges,"badge");
    const bOverlapBadge=el("span","Overlap",badges,"badge overlap"+(batch.overlap?"":" hidden"));
    const bStatusEl=el("p",batch.status,bCard,"meta");
    const bIssuesEl=el("ul","",bCard,"issues"+(batch.issues&&batch.issues.length?"":" hidden"));
    renderIssuesList(bIssuesEl,batch.issues);
    const bPromptNodes=[];
    if(batch.prompt||batch.path){
      const bar=el("div","",bCard,"prompt-bar");
      if(batch.prompt)copy("Copy Full Batch Agent Prompt ("+batch.id+")",batch.prompt,bar,"primary");
      if(batch.path){copy("Copy batch path",batch.path,bar,"secondary");el("span",'codex --cd "'+batch.path+'"',bar,"meta");}
      bPromptNodes.push(bar);
    }
    const bCountsEl=el("p",batch.entries+" entries · "+batch.jp+" JP chars · "+batch.bytes+" bytes · "+batch.received+"/"+batch.packCount+" packs collected",bCard,"meta");
    const bDet=renderPromptDetails([{label:"Full Batch Agent Prompt ("+batch.id+")",text:batch.prompt}],bCard);
    if(bDet)bPromptNodes.push(bDet);
    if(batch.health==="collected"){for(const pn of bPromptNodes)pn.classList.add("hidden");}
    const segWrap=el("details","",bCard);
    if(!collapseByDefault&&batch.health!=="collected")segWrap.open=true;
    segWraps.push(segWrap);
    el("summary","Nested Web AI Segments ("+batch.workerIds.length+")",segWrap);
    const segHost=el("div","",segWrap,"seg-list");
    const searchParts=[batch.id,batch.scopeLabel||"",...batch.workerIds];
    for(const sid of batch.workerIds){
      const seg=byId[sid];
      if(!seg)continue;
      for(const pk of seg.packs||[]){searchParts.push(pk.id,pk.category);}
      const sCard=el("div","",segHost,"seg-card "+cardCls(seg.health));
      el("h3",seg.id+" (Segment "+seg.segmentIndex+"/"+seg.segmentTotal+")",sCard);
      const sb=el("p","",sCard);
      const sHealthBadge=el("span",healthLabel(seg.health),sb,"badge "+(seg.health||"healthy"));
      el("span",seg.scopeLabel||"Ordinary Text",sb,"badge");
      if(seg.githubShard)el("span","GitHub "+seg.githubShard,sb,"badge");
      const sActiveBadge=el("span","Active in "+batch.id+" Agent",sb,"badge running"+(seg.activeInAgent?"":" hidden"));
      const sOverlapBadge=el("span","Overlap",sb,"badge overlap"+(seg.overlap?"":" hidden"));
      const ev=el("p",seg.status,sCard,"meta"); cards[seg.id]=ev;
      const sIssuesEl=el("ul","",sCard,"issues"+(seg.issues&&seg.issues.length?"":" hidden"));
      renderIssuesList(sIssuesEl,seg.issues);
      const sPromptNodes=[];
      if(seg.agentPrompt||seg.zipPrompt||seg.githubPrompt||seg.githubDisabledLabel){
        const bar=el("div","",sCard,"prompt-bar");
        if(seg.agentPrompt)copy("Copy Local Agent Prompt (Codex PC)",seg.agentPrompt,bar,"primary");
        else button("Copy Local Agent Prompt (Codex PC) (N/A)",()=>{},bar,"primary",true);
        if(seg.zipPrompt)copy("Copy Web AI ZIP Prompt",seg.zipPrompt,bar,"secondary");
        else button("Copy Web AI ZIP Prompt (N/A)",()=>{},bar,"secondary",true);
        if(seg.githubPrompt)copy("Copy Web AI GitHub MCP Prompt",seg.githubPrompt,bar,"github-btn");
        else button(seg.githubDisabledLabel||"GitHub (Run: mimi dispatch --setup-board)",()=>{},bar,"github-btn",true);
        sPromptNodes.push(bar);
      }
      if(seg.zipPath)el("p","ZIP: "+seg.zipPath,sCard,"meta");
      if(seg.returnLabel)el("p",seg.returnLabel,sCard,"meta");
      const sCountsEl=el("p",seg.entries+" entries · "+seg.jp+" JP chars · "+seg.packs.length+" packs · "+seg.received+" collected",sCard,"meta");
      if(seg.held&&seg.held.length)el("p","Held IDs: "+seg.held.join(", "),sCard,"issues");
      if(seg.githubEnabled){
        const b=el("a","Worker branch",sCard);
        b.href="https://github.com/ImaterialC/Mimi/tree/worker/"+encodeURIComponent(view.run)+"/"+encodeURIComponent(seg.id);
        if(Number.isInteger(seg.pr)){
          const p=el("p","",sCard), a=el("a","Pull request #"+seg.pr,p);
          a.href="https://github.com/ImaterialC/Mimi/pull/"+seg.pr;
        }
      }
      const sDet=renderPromptDetails([
        {label:"Local Agent Prompt (Codex PC · --segment "+seg.id+" inside "+batch.id+")",text:seg.agentPrompt},
        {label:"Web AI ZIP Prompt ("+seg.id+")",text:seg.zipPrompt},
        {label:"Web AI GitHub MCP Prompt ("+seg.id+(seg.githubShard?" · shard "+seg.githubShard:"")+")",text:seg.githubPrompt},
      ],sCard);
      if(sDet)sPromptNodes.push(sDet);
      if(seg.health==="collected"){for(const pn of sPromptNodes)pn.classList.add("hidden");}
      workerRefs[seg.id]={card:sCard,baseCls:"seg-card",healthBadge:sHealthBadge,activeBadge:sActiveBadge,overlapBadge:sOverlapBadge,statusEl:ev,issuesEl:sIssuesEl,countsEl:sCountsEl,promptNodes:sPromptNodes,meta:seg};
    }
    const fItem={node:bCard,status:batch.health||"healthy",searchText:searchParts.join(" ").toLowerCase()};
    filterable.push(fItem);
    batchRefs[batch.id]={card:bCard,baseCls:"",healthBadge:bHealthBadge,overlapBadge:bOverlapBadge,statusEl:bStatusEl,issuesEl:bIssuesEl,countsEl:bCountsEl,promptNodes:bPromptNodes,meta:batch,filterItem:fItem};
  }
}else{
  for(const worker of view.workers){
    const card=el("article","",parent,cardCls(worker.health));
    el("h2",worker.id,card);
    const badges=el("p","",card);
    el("span",worker.scopeLabel||"Ordinary Text",badges,"badge");
    const wHealthBadge=el("span",healthLabel(worker.health),badges,"badge "+(worker.health||"healthy"));
    el("span","Built-In Self-Audit",badges,"badge");
    if(worker.githubShard)el("span","GitHub "+worker.githubShard,badges,"badge");
    const wOverlapBadge=el("span","Overlap",badges,"badge overlap"+(worker.overlap?"":" hidden"));
    const evidence=el("p",worker.status,card,"meta"); cards[worker.id]=evidence;
    const wIssuesEl=el("ul","",card,"issues"+(worker.issues&&worker.issues.length?"":" hidden"));
    renderIssuesList(wIssuesEl,worker.issues);
    const wPromptNodes=[];
    if(worker.prompt||worker.path){
      const bar=el("div","",card,"prompt-bar");
      if(worker.prompt)copy(view.mode==="agent"?"Copy Agent Prompt":"Copy Prompt",worker.prompt,bar,"primary");
      if(worker.path)copy(worker.pathLabel,worker.path,bar,"secondary");
      wPromptNodes.push(bar);
    }
    if(worker.path)el("p",worker.path,card,"meta");
    if(worker.returnLabel)el("p",worker.returnLabel,card,"meta");
    const wCountsEl=el("p",worker.entries+" entries · "+worker.jp+" JP characters · "+worker.bytes+
      " packet bytes · "+worker.targets+" linked targets · "+worker.received+" collected",card,"meta");
    const packHost=worker.packs.length>10?el("details","",card):card;
    if(worker.packs.length>10)el("summary","Packs ("+worker.packs.length+")",packHost);
    const list=el("ul","",packHost);
    const searchParts=[worker.id,worker.scopeLabel||""];
    for(const pack of worker.packs){el("li",pack.id+" · "+pack.category,list); searchParts.push(pack.id,pack.category);}
    if(worker.held.length)el("p","Held IDs (see local dispatch --review): "+worker.held.join(", "),card,"issues");
    if(view.mode==="github"){
      const b=el("a","Worker branch",card);
      b.href="https://github.com/ImaterialC/Mimi/tree/worker/"+encodeURIComponent(view.run)+"/"+encodeURIComponent(worker.id);
      if(Number.isInteger(worker.pr)){
        const p=el("p","",card), a=el("a","Pull request #"+worker.pr,p);
        a.href="https://github.com/ImaterialC/Mimi/pull/"+worker.pr;
      }
    }
    const wDet=renderPromptDetails([{label:"Prompt",text:worker.prompt}],card);
    if(wDet)wPromptNodes.push(wDet);
    if(worker.health==="collected"){for(const pn of wPromptNodes)pn.classList.add("hidden");}
    el("small",view.mode==="agent"?"Next: finished workers auto-run Collect & Apply incrementally (or click Option 2 in mimi.bat anytime to apply completed packs while keeping w01 open).":"Next: when the worker finishes, click Option 2 (Collect & Apply to Game) in mimi.bat.",card);
    const fItem={node:card,status:worker.health||"healthy",searchText:searchParts.join(" ").toLowerCase()};
    filterable.push(fItem);
    workerRefs[worker.id]={card,baseCls:"",healthBadge:wHealthBadge,overlapBadge:wOverlapBadge,statusEl:evidence,issuesEl:wIssuesEl,countsEl:wCountsEl,promptNodes:wPromptNodes,meta:worker,filterItem:fItem};
  }
}

const hasLiveEndpoint=Boolean(liveCfg&&liveCfg.live&&liveCfg.apiUrl&&liveCfg.token);
let isLive=hasLiveEndpoint;
let pollTimer=null;
let activeCtrl=null;
let consecutiveFailures=0;

const stopAutoRefresh=()=>{
  if(pollTimer!==null){clearInterval(pollTimer); pollTimer=null;}
  autoToggle.checked=false;
};
const startAutoRefresh=()=>{
  if(pollTimer!==null){clearInterval(pollTimer); pollTimer=null;}
  if(autoToggle.checked&&isLive){
    pollTimer=setInterval(()=>{
      if(document.visibilityState==="visible"&&!activeCtrl&&isLive)runHealthCheck();
    },30000);
  }
};
const setLiveMode=()=>{
  isLive=true;
  consecutiveFailures=0;
  autoToggle.disabled=false;
  checkBtn.disabled=false;
  checkBtn.textContent="Check Batch Health";
  ghToggle.disabled=false;
  modePillEl.textContent="Live (127.0.0.1)";
  modePillEl.className="badge live";
  copyServeBtn.classList.add("hidden");
};
const setOfflineMode=reason=>{
  isLive=false;
  stopAutoRefresh();
  autoToggle.disabled=true;
  ghToggle.disabled=true;
  if(reason==="stopped"&&hasLiveEndpoint){
    checkBtn.disabled=false;
    checkBtn.textContent="Reconnect & Check";
    modePillEl.textContent="Offline (Server unreachable)";
  }else{
    checkBtn.disabled=true;
    modePillEl.textContent="Offline Snapshot (file://)";
  }
  modePillEl.className="badge offline";
  copyServeBtn.classList.remove("hidden");
};
const applyHealth=report=>{
  if(report.run_id&&view.run&&report.run_id!==view.run){
    renderGlobalIssues(
      ["The active dispatch changed from "+view.run+" to "+report.run_id+"."],
      {warn:true,reload:"Dispatch changed."}
    );
    bannerEl.textContent="New dispatch detected ("+report.run_id+"). Reload to view its prompts.";
    return;
  }
  if(report.run_id&&!view.run){
    window.location.reload();
    return;
  }
  runEl.textContent=formatRunLine(report.run_id,report.mode,report.profile,report.status,report.checked_at,report.lanes);
  if(report.packs&&report.review){
    renderIsolation(report.review);
    totalsEl.textContent=formatTotalsLine(report.packs.received,report.packs.total,report.review);
  }
  const extra=[];
  if(Array.isArray(report.global_issues))extra.push(...report.global_issues);
  if(report.inbox&&Array.isArray(report.inbox.broken_archives)){
    for(const msg of report.inbox.broken_archives)extra.push("Inbox ZIP error: "+msg);
  }
  if(report.inbox&&Array.isArray(report.inbox.diagnostics)){
    for(const msg of report.inbox.diagnostics)extra.push("Inbox: "+msg);
  }
  if(report.github_error)extra.push("GitHub check unavailable: "+report.github_error);
  renderGlobalIssues(extra,{warn:report.overall==="attention"&&!(report.global_issues&&report.global_issues.length)});
  if(report.summary){
    const suffixParts=[report.github_checked?"(incl. GitHub)":"(local)"];
    if(report.refresh_in_progress)suffixParts.push("(refreshing in background...)");
    bannerEl.textContent=formatHealthBanner(
      report.checked_at,report.summary,report.elapsed_ms,suffixParts.join(" ")
    );
  }
  if(report.batches){
    for(const [bid,bdata] of Object.entries(report.batches)){
      const ref=batchRefs[bid];
      if(!ref)continue;
      const cls=cardCls(bdata.health);
      ref.card.className=(ref.baseCls+" "+cls).trim();
      ref.healthBadge.textContent=healthLabel(bdata.health);
      ref.healthBadge.className="badge "+(bdata.health||"healthy");
      ref.overlapBadge.classList.toggle("hidden",!bdata.overlap);
      ref.statusEl.textContent=bdata.status;
      renderIssuesList(ref.issuesEl,bdata.issues);
      ref.countsEl.textContent=ref.meta.entries+" entries · "+ref.meta.jp+" JP chars · "+ref.meta.bytes+" bytes · "+bdata.received+"/"+bdata.pack_count+" packs collected";
      if(Array.isArray(ref.promptNodes)){
        const hide=bdata.health==="collected";
        for(const pn of ref.promptNodes)pn.classList.toggle("hidden",hide);
      }
      if(ref.filterItem)ref.filterItem.status=bdata.health||"healthy";
    }
  }
  if(report.workers){
    for(const [wid,wdata] of Object.entries(report.workers)){
      const ref=workerRefs[wid];
      if(!ref)continue;
      const cls=cardCls(wdata.health);
      ref.card.className=(ref.baseCls+" "+cls).trim();
      ref.healthBadge.textContent=healthLabel(wdata.health);
      ref.healthBadge.className="badge "+(wdata.health||"healthy");
      if(ref.activeBadge)ref.activeBadge.classList.toggle("hidden",!wdata.active_in_agent);
      ref.overlapBadge.classList.toggle("hidden",!wdata.overlap);
      ref.statusEl.textContent=wdata.status;
      renderIssuesList(ref.issuesEl,wdata.issues);
      if(view.mode==="hybrid"){
        ref.countsEl.textContent=ref.meta.entries+" entries · "+ref.meta.jp+" JP chars · "+ref.meta.packs.length+" packs · "+wdata.received+" collected";
      }else{
        ref.countsEl.textContent=ref.meta.entries+" entries · "+ref.meta.jp+" JP characters · "+ref.meta.bytes+" packet bytes · "+ref.meta.targets+" linked targets · "+wdata.received+" collected";
      }
      if(Array.isArray(ref.promptNodes)){
        const hide=wdata.health==="collected";
        for(const pn of ref.promptNodes)pn.classList.toggle("hidden",hide);
      }
      if(ref.filterItem)ref.filterItem.status=wdata.health||"healthy";
    }
  }
  setFilter(activeFilter);
};

const runHealthCheck=async(deep=false)=>{
  if(!hasLiveEndpoint)return;
  if(activeCtrl)activeCtrl.abort();
  const ctrl=new AbortController();
  activeCtrl=ctrl;
  checkBtn.disabled=true;
  const origLabel=isLive?"Check Batch Health":"Reconnect & Check";
  checkBtn.textContent=deep?"Deep Checking...":"Checking...";
  try{
    const params=[];
    if(ghToggle.checked)params.push("github=1");
    if(deep)params.push("deep=1");
    const qs=params.length?"?"+params.join("&"):"";
    const timeoutMs=ghToggle.checked?90000:45000;
    const signal=typeof AbortSignal.any==="function"&&typeof AbortSignal.timeout==="function"
      ?AbortSignal.any([ctrl.signal,AbortSignal.timeout(timeoutMs)])
      :ctrl.signal;
    const res=await fetch(liveCfg.apiUrl+qs,{
      method:"GET",
      headers:{"X-Mimi-Token":liveCfg.token,"Accept":"application/json"},
      credentials:"same-origin",
      redirect:"error",
      cache:"no-store",
      signal,
    });
    if(res.status===401||res.status===403){
      throw new Error("auth");
    }
    if(res.status===503){
      bannerEl.textContent="Health server busy — click Check Batch Health to retry.";
      return;
    }
    if(!res.ok)throw new Error("HTTP "+res.status);
    const data=await res.json();
    if(activeCtrl===ctrl){
      if(!isLive)setLiveMode();
      consecutiveFailures=0;
      applyHealth(data);
    }
  }catch(err){
    if(err&&err.name==="AbortError")return;
    if(err&&err.name==="TimeoutError"){
      bannerEl.textContent="Health check timed out (DB/disk busy) — click Check Batch Health to retry.";
      return;
    }
    consecutiveFailures+=1;
    if(consecutiveFailures>=3||(err&&err.message==="auth")){
      setOfflineMode("stopped");
      bannerEl.textContent=
        "Server unreachable — showing last known snapshot. Click Reconnect & Check, or restart mimi.bat / run: "+serveCmd;
    }else{
      bannerEl.textContent=
        "Transient check error ("+consecutiveFailures+"/3) — click Check Batch Health to retry.";
    }
  }finally{
    if(activeCtrl===ctrl){
      activeCtrl=null;
      checkBtn.textContent=isLive?"Check Batch Health":"Reconnect & Check";
      if(hasLiveEndpoint)checkBtn.disabled=false;
    }
  }
};

if(hasLiveEndpoint){
  setLiveMode();
  if((view.mode==="github"||view.mode==="hybrid")&&view.board&&view.state!=="CLOSED"){
    ghWrap.classList.remove("hidden");
  }
  checkBtn.title="Click for fast health check; Shift+Click for full cold SHA-256 and DB re-scan.";
  checkBtn.onclick=ev=>runHealthCheck(Boolean(ev&&ev.shiftKey));
  autoToggle.onchange=startAutoRefresh;
  if(view.run&&view.state!=="CLOSED"&&view.state!=="RECEIVED"){
    autoToggle.checked=true;
    startAutoRefresh();
  }
}else{
  setOfflineMode("file");
  checkBtn.title="Start mimi.bat or run mimi dashboard --serve --open to enable live checks.";
}

if((view.mode==="github"||view.mode==="hybrid")&&view.board&&view.state!=="CLOSED"){
  const panel=el("aside","",parent);
  const label=el("label","Board-only GitHub read token",panel), input=el("input","",label);
  input.type="password"; input.autocomplete="off";
  let token="", session=0, retryAt=0;
  const cached=new Map();
  const feedback=el("p","",panel);feedback.setAttribute("role","status");
  button("Connect read-only",()=>{token=input.value;input.value="";session++;retryAt=0;cached.clear();feedback.textContent=token?"Connected in this tab":"Enter a token";},panel);
  button("Disconnect",()=>{token="";input.value="";session++;retryAt=0;cached.clear();feedback.textContent="Disconnected";},panel);
  const api="https://api.github.com/repos/ImaterialC/Mimi";
  const sha=x=>{if(!/^[a-f0-9]{40}$/.test(x))throw Error("Invalid Git object");return x;};
  const get=async(path,epoch)=>{
    if(!token||epoch!==session)throw Error("Disconnected");
    const headers={Authorization:"Bearer "+token,Accept:"application/vnd.github+json"};
    const previous=cached.get(path);
    if(previous)headers["If-None-Match"]=previous.etag;
    const r=await fetch(api+path,{method:"GET",headers,
      credentials:"omit",redirect:"error",referrerPolicy:"no-referrer",cache:"no-store",signal:AbortSignal.timeout(12000)});
    if(epoch!==session)throw Error("Disconnected");
    if(r.status===304&&previous)return previous.body;
    if(r.status===429||r.status===403&&r.headers.get("x-ratelimit-remaining")==="0"){
      const delay=Number(r.headers.get("retry-after"))*1000;
      const reset=Number(r.headers.get("x-ratelimit-reset"))*1000;
      retryAt=Math.max(Date.now()+Math.max(60000,delay),reset);
    }
    if(!r.ok)throw Error("GitHub status "+r.status);
    const body=await r.json();
    const etag=r.headers.get("etag");
    if(etag&&epoch===session){
      if(cached.size>=1000)cached.clear();
      cached.set(path,{etag,body});
    }
    return body;
  };
  const tree=async(id,epoch)=>{
    const result=await get("/git/trees/"+sha(id),epoch);
    if(result.truncated)throw Error("Tree listing incomplete");
    return result.tree;
  };
  const sub=async(items,name,epoch)=>{
    const row=items.find(item=>item.path===name);
    if(!row)return [];
    if(row.type!=="tree"||row.mode!=="040000")throw Error("Unexpected tree type");
    return tree(row.sha,epoch);
  };
  button("Refresh Status",async()=>{
    if(Date.now()<retryAt){
      feedback.textContent="GitHub rate limit · retry after "+new Date(retryAt).toLocaleTimeString();
      return;
    }
    const epoch=++session;
    try{
      const repo=await get("",epoch);
      if(repo.id!==BOARD_REPO_ID||repo.id!==view.board||repo.full_name!=="ImaterialC/Mimi"||
         !["public","private"].includes(repo.visibility)||repo.private!==(repo.visibility==="private")||
         repo.archived!==false||repo.default_branch!=="main")throw Error("Board identity changed");
      const ref=await get("/git/ref/heads/main",epoch);
      const commit=await get("/git/commits/"+sha(ref.object.sha),epoch);
      const main=await tree(commit.tree.sha,epoch);
      const runs=await sub(main,"runs",epoch);
      const run=await sub(runs,view.run,epoch);
      const shardResponses=new Map();
      const getResponses=async shardId=>{
        const key=shardId||"";
        if(shardResponses.has(key))return shardResponses.get(key);
        const baseTree=shardId?await sub(run,shardId,epoch):run;
        const respTree=await sub(baseTree,"responses",epoch);
        shardResponses.set(key,respTree);
        return respTree;
      };
      const updated={};
      for(const worker of view.workers){
        if(view.mode==="hybrid"&&!worker.githubEnabled)continue;
        const branch="worker/"+view.run+"/"+worker.id;
        const list=await get("/pulls?state=all&base=main&per_page=100&head="+encodeURIComponent("ImaterialC:"+branch),epoch);
        if(!Array.isArray(list)||list.length>=100)throw Error("PR listing incomplete");
        const prs=list.filter(p=>p.head.ref===branch&&p.head.repo?.id===view.board&&p.base.repo?.id===view.board);
        const responses=await getResponses(worker.githubShard||"");
        const files=await sub(responses,worker.id,epoch);
        const names=new Set(files.filter(f=>f.type==="blob"&&f.mode==="100644").map(f=>f.path));
        const n=worker.packs.filter(pack=>names.has(pack.id+".response.json")).length;
        updated[worker.id]=(n===worker.packs.length?"Landed · awaiting local verification":
          prs.some(p=>p.merged_at)?"Merged · incomplete":prs.some(p=>p.state==="open")?"PR open":"Awaiting verified delivery")+
          " · "+n+"/"+worker.packs.length+" expected paths";
      }
      if(epoch!==session)return;
      for(const id of Object.keys(updated))if(cards[id])cards[id].textContent=updated[id];
      feedback.textContent="GitHub last checked "+new Date().toISOString();
    }catch{
      if(epoch===session)feedback.textContent=Date.now()<retryAt?
        "GitHub rate limit · retry after "+new Date(retryAt).toLocaleTimeString():
        "GitHub status unknown or stale. Use Option 2 / status for local verification.";
    }
  },panel);
}
</script></html>
"""


def _scope_label(packs):
    ptypes = sorted({packet_type(pack) for pack in packs})
    if ptypes == ["skill_effects"]:
        return "Skill Effects", ptypes
    if "skill_effects" in ptypes:
        return "Unified: Ordinary Text + Skill Effects", ptypes
    return "Ordinary Text", ptypes


def _static_health(pack_count, received_count, observed, hold_list, *, stale=False):
    issues = []
    if stale:
        issues.append("Observation unavailable or stale; run auto-status or Collect.")
    if hold_list:
        issues.append(f"{len(hold_list)} held item(s) require clarification.")
    if received_count == pack_count and pack_count > 0:
        return "collected", issues
    if observed.get("busy") or observed.get("running"):
        return "running", issues
    if observed.get("missing_folder"):
        issues.append("Agent job folder is missing on disk.")
        return "error", issues
    if hold_list or stale:
        return "attention", issues
    return "healthy", issues


def _collected_via_label(packs, receipts):
    lanes = sorted(
        {str(receipts[p["workpack_id"]].get("mode") or "") for p in packs if p["workpack_id"] in receipts}
    )
    lanes = [ln for ln in lanes if ln]
    return ", ".join(lanes)


def _json_script_payload(obj):
    return encode(obj).decode("utf-8").replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def build_view(
    cfg,
    directory,
    manifest,
    state,
    progress,
    receipts,
    review,
    *,
    stale=False,
    health_report=None,
):
    run, mode = manifest["run_id"], manifest["mode"]
    is_hybrid = mode == "hybrid"
    pub_lanes = list(state.get("published_lanes") or manifest.get("lanes") or (mode,))
    has_agent = mode == "agent" or (is_hybrid and "agent" in pub_lanes)
    has_zip = mode == "zip" or (is_hybrid and "zip" in pub_lanes)
    has_github = (mode == "github" or (is_hybrid and "github" in pub_lanes)) and github.is_published(state)
    jobs_root = agent_jobs_run_dir(cfg, directory, manifest) if has_agent else None
    total_batches = len(manifest.get("batches") or ()) if is_hybrid else len(manifest["workers"])
    can_prompt = bool(state.get("published")) and state["status"] != "CLOSED" and not stale
    inbox_dir = root(cfg) / "inbox"

    hr_workers = (health_report or {}).get("workers") or {}
    hr_batches = (health_report or {}).get("batches") or {}
    checked_at = (health_report or {}).get("checked_at") or timestamp()
    effective_review = dict((health_report or {}).get("review") or review or {})
    if "open_isolations" not in effective_review and getattr(cfg, "workspace_db_path", None) and cfg.workspace_db_path.is_file():
        from mimi.db.readonly_snapshot import open_workspace_readonly

        from .isolation import open_isolations
        with open_workspace_readonly(cfg.workspace_db_path) as db:
            effective_review["open_isolations"] = open_isolations(db)

    global_issues = []
    if health_report:
        global_issues.extend(health_report.get("global_issues") or ())
        for msg in (health_report.get("inbox") or {}).get("broken_archives") or ():
            global_issues.append(f"Inbox ZIP error: {msg}")
        for msg in (health_report.get("inbox") or {}).get("diagnostics") or ():
            global_issues.append(f"Inbox: {msg}")
        if health_report.get("github_error"):
            global_issues.append(f"GitHub check unavailable: {health_report['github_error']}")

    view = {
        "run": run,
        "mode": mode,
        "profile": manifest["profile"],
        "state": state["status"],
        "lanes": pub_lanes if is_hybrid else [mode],
        "checked": checked_at,
        "elapsedMs": (health_report or {}).get("elapsed_ms"),
        "received": len(receipts),
        "review": effective_review,
        "workers": [],
        "batches": [],
        "total": sum(len(worker["packs"]) for worker in manifest["workers"]),
        "board": manifest["board"]["repo_id"] if manifest["board"] else None,
        "stale": stale,
        "globalIssues": global_issues,
    }

    health_counts = {"healthy": 0, "running": 0, "attention": 0, "error": 0, "collected": 0}

    for worker in manifest["workers"]:
        wid, packs = worker["worker_id"], worker["packs"]
        observed = progress.get(wid, {})
        hr_w = hr_workers.get(wid)
        held = observed.get("held", {})
        hold_list = (
            list(hr_w.get("held") or ())
            if hr_w is not None
            else [f"{pid}/{eid}" for pid, entries in held.items() for eid in entries]
        )
        scope_label, ptypes = _scope_label(packs)
        received_n = sum(pack["workpack_id"] in receipts for pack in packs)
        if hr_w is not None:
            health = hr_w["health"]
            issues = list(hr_w.get("issues") or ())
            overlap = bool(hr_w.get("overlap"))
            active_in_agent = bool(hr_w.get("active_in_agent"))
            status_text = hr_w["status"]
            pr_num = hr_w.get("pr")
        else:
            health, issues = _static_health(len(packs), received_n, observed, hold_list, stale=stale)
            overlap = False
            active_in_agent = bool(observed.get("active_in_agent"))
            status_text = observed.get("delivery", state["status"])
            pr_num = observed.get("pr")
        if not is_hybrid:
            health_counts[health] += 1
        via = _collected_via_label(packs, receipts)
        gh_shard_id, gh_root, gh_pub_sha = github.worker_shard_info(run, wid, state)
        worker_has_github = has_github and bool(gh_pub_sha)
        info = {
            "id": wid,
            "scopeLabel": scope_label,
            "packs": [{"id": pack["workpack_id"], "category": pack["category"]} for pack in packs],
            "entries": sum(len(pack["entry_ids"]) for pack in packs),
            "jp": sum(pack["jp_chars"] for pack in packs),
            "bytes": sum(pack["bytes"] for pack in packs),
            "targets": sum(len(pack["target_ids"]) for pack in packs),
            "received": received_n,
            "held": hold_list,
            "status": status_text,
            "pr": pr_num,
            "health": health,
            "issues": issues,
            "overlap": overlap,
            "githubEnabled": worker_has_github,
            "githubShard": gh_shard_id,
        }
        if hr_w is None:
            if received_n == len(packs) and packs:
                info["status"] = f"Collected (via {via})" if via else "Collected"
            elif mode == "agent" and "saved" in observed:
                info["status"] = (
                    f"{observed['saved']}/{info['entries']} saved · {observed.get('isolated', 0)} isolated · {len(hold_list)} held · "
                    f"{observed['pending']} unprocessed · {observed['complete_packs']}/{len(packs)} packs complete"
                )
                if not observed["pending"]:
                    info["status"] += " · Needs clarification" if hold_list else " · Ready for collection"
            elif is_hybrid:
                parts = []
                if "saved" in observed:
                    parts.append(
                        f"Agent: {observed['saved']}/{info['entries']} saved · {observed.get('isolated', 0)} isolated · "
                        f"{len(hold_list)} held · {observed['pending']} pending"
                    )
                if observed.get("zip_delivery"):
                    parts.append(f"ZIP: {observed['zip_delivery']}")
                if observed.get("github_delivery"):
                    parts.append(f"GitHub: {observed['github_delivery']}")
                info["status"] = " · ".join(parts) if parts else state["status"]
        if is_hybrid:
            info["batchId"] = worker.get("batch_id")
            info["segmentIndex"] = worker.get("segment_index")
            info["segmentTotal"] = worker.get("segment_total")
            info["activeInAgent"] = active_in_agent

        if can_prompt:
            if is_hybrid:
                bid = worker.get("batch_id")
                has_skills = "skill_effects" in ptypes
                rules_name = "WORKER_RULES.md"
                if has_agent and bid:
                    info["agentPrompt"] = agent_job.prompt(
                        run, bid, job_dir=jobs_root / bid, pack_types=ptypes, version=manifest.get("version", 1),
                        project_root=cfg.project_root, total_workers=total_batches,
                        hybrid_mode=True, segment_id=wid,
                    )
                zip_name = (state.get("artifacts") or {}).get(wid) if has_zip else None
                if has_zip and zip_name:
                    info["zipPath"] = str(directory / "out" / zip_name)
                    info["returnLabel"] = f"Expected return {run}_{wid}_responses.zip in {inbox_dir}"
                    info["zipPrompt"] = zip_bundle.prompt(
                        run, wid, zip_name, inbox_dir,
                        rules_name=rules_name,
                        has_github_lane=worker_has_github,
                        publication_sha=gh_pub_sha if worker_has_github else None,
                        pack_count=len(packs),
                        has_skills=has_skills,
                        github_root=gh_root if worker_has_github else None,
                    )
                if worker_has_github:
                    info["githubPrompt"] = github.prompt(
                        run, wid, gh_pub_sha, len(packs),
                        has_skills=has_skills, zip_name=zip_name, shard_id=gh_shard_id,
                    )
                else:
                    info["githubDisabledLabel"] = "GitHub (Run: mimi dispatch --setup-board)"
            elif mode == "agent":
                job_dir = jobs_root / wid
                if observed.get("pending", 1):
                    info["prompt"] = agent_job.prompt(
                        run, wid, job_dir=job_dir, pack_types=ptypes, version=manifest.get("version", 1),
                        project_root=cfg.project_root, total_workers=len(manifest["workers"]),
                    )
                info.update(path=str(job_dir), pathLabel="Copy job path")
            elif mode == "zip":
                zip_name = state["artifacts"][wid]
                path = directory / "out" / zip_name
                returned = f"{run}_{wid}_responses.zip"
                info.update(
                    path=str(path), pathLabel="Copy ZIP path",
                    returnLabel=f"Expected return {returned} in {inbox_dir}",
                    prompt=zip_bundle.prompt(
                        run, wid, zip_name, inbox_dir,
                        rules_name="README_WORKER.md",
                        pack_count=len(packs),
                        has_skills=("skill_effects" in ptypes),
                    ),
                )
            else:
                if gh_pub_sha:
                    info["prompt"] = github.prompt(
                        run, wid, gh_pub_sha, len(packs),
                        has_skills=("skill_effects" in ptypes),
                        shard_id=gh_shard_id,
                    )
        view["workers"].append(info)

    if is_hybrid:
        for batch in manifest.get("batches") or ():
            bid = batch["batch_id"]
            b_packs = batch["packs"]
            wids = list(batch["worker_ids"])
            b_obs = progress.get(bid, {})
            hr_b = hr_batches.get(bid)
            b_held = b_obs.get("held", {})
            b_hold_list = [f"{pid}/{eid}" for pid, entries in b_held.items() for eid in entries]
            b_scope, b_ptypes = _scope_label(b_packs)
            b_rec = sum(p["workpack_id"] in receipts for p in b_packs)
            b_entries = sum(len(p["entry_ids"]) for p in b_packs)
            if hr_b is not None:
                b_health = hr_b["health"]
                b_issues = list(hr_b.get("issues") or ())
                b_overlap = bool(hr_b.get("overlap"))
                b_status = hr_b["status"]
            else:
                b_health, b_issues = _static_health(len(b_packs), b_rec, b_obs, b_hold_list, stale=stale)
                b_overlap = False
                b_status = (
                    "Collected" if (b_rec == len(b_packs) and b_packs) else
                    (
                        f"{b_obs['saved']}/{b_entries} saved · {b_obs.get('isolated', 0)} isolated · {len(b_hold_list)} held · "
                        f"{b_obs['pending']} pending · {b_rec}/{len(b_packs)} packs collected"
                        if "saved" in b_obs
                        else f"{b_rec}/{len(b_packs)} packs collected"
                    )
                )
            health_counts[b_health] += 1
            b_info = {
                "id": bid,
                "workerIds": wids,
                "scopeLabel": b_scope,
                "packCount": len(b_packs),
                "entries": b_entries,
                "jp": sum(p["jp_chars"] for p in b_packs),
                "bytes": sum(p["bytes"] for p in b_packs),
                "received": b_rec,
                "health": b_health,
                "overlap": b_overlap,
                "issues": b_issues,
                "status": b_status,
            }
            if can_prompt and has_agent and b_rec < len(b_packs):
                job_dir = jobs_root / bid
                b_info["path"] = str(job_dir)
                b_info["prompt"] = agent_job.prompt(
                    run, bid, job_dir=job_dir, pack_types=b_ptypes, version=manifest.get("version", 1),
                    project_root=cfg.project_root, total_workers=total_batches,
                    hybrid_mode=True,
                )
            view["batches"].append(b_info)

    view["healthSummary"] = (health_report or {}).get("summary") or health_counts
    return view


_TEMPLATE_SENTINEL_RE = re.compile(r"SNAPSHOT|LIVE_CONFIG|BOARD_REPO_ID")


def render_html(view, *, live_config=None):
    """Serialize a dashboard view dict to standalone UTF-8 HTML bytes (zero disk writes)."""
    live_obj = live_config if isinstance(live_config, dict) else {"live": False}
    replacements = {
        "BOARD_REPO_ID": str(github.REPO_ID),
        "SNAPSHOT": _json_script_payload(view),
        "LIVE_CONFIG": _json_script_payload(live_obj),
    }
    return _TEMPLATE_SENTINEL_RE.sub(lambda m: replacements[m.group(0)], HTML).encode("utf-8")


def _minimal_view(report):
    return {
        "run": report.get("run_id"),
        "mode": report.get("mode") or "idle",
        "profile": report.get("profile") or "",
        "state": report.get("status") or "IDLE",
        "lanes": list(report.get("lanes") or ()),
        "checked": report.get("checked_at") or timestamp(),
        "elapsedMs": report.get("elapsed_ms"),
        "received": (report.get("packs") or {}).get("received", 0),
        "total": (report.get("packs") or {}).get("total", 0),
        "review": report.get("review") or {"drafts": 0, "hard_flags": 0, "soft_flags": 0, "approved": 0},
        "workers": [],
        "batches": [],
        "board": None,
        "stale": False,
        "globalIssues": list(report.get("global_issues") or ()),
        "healthSummary": report.get("summary") or {
            "healthy": 0, "running": 0, "attention": 0, "error": 0, "collected": 0,
        },
    }


def render_live_html(cfg, *, live_config=None):
    """Render live dashboard HTML strictly in memory (zero disk writes)."""
    from . import health

    report, ctx = health.inspect_dispatch_health_with_context(cfg, check_github=False)
    if not report.get("run_id") or ctx is None:
        return render_html(_minimal_view(report), live_config=live_config)

    view = build_view(
        cfg,
        ctx["directory"],
        ctx["run"],
        ctx["state"],
        {},
        ctx["receipts"],
        report.get("review") or {"drafts": 0, "hard_flags": 0, "soft_flags": 0, "approved": 0},
        stale=False,
        health_report=report,
    )
    return render_html(view, live_config=live_config)


def render(cfg, directory, manifest, state, progress, receipts, review, *, stale=False, health_report=None):
    view = build_view(
        cfg,
        directory,
        manifest,
        state,
        progress,
        receipts,
        review,
        stale=stale,
        health_report=health_report,
    )
    raw = render_html(view, live_config={"live": False})
    atomic(directory / "worker_dashboard.html", raw)
    path = root(cfg) / "worker_dashboard.html"
    atomic(path, raw)
    return path

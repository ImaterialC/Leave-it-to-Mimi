"""Render a self-contained, local-only dispatch dashboard with static health snapshot."""

from . import agent_job, github, zip_bundle
from .manifest import agent_jobs_run_dir, root, timestamp
from .protocol import atomic, encode, packet_type

HTML = """<!doctype html>
<html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src https://api.github.com; base-uri 'none'; form-action 'none'">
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
button{background:#204e3b;color:white;border:0;border-radius:.35rem;padding:.45rem .75rem;margin:.25rem .35rem .25rem 0;cursor:pointer;font-size:.9rem}
button.primary{background:#186646;font-weight:600;padding:.55rem .95rem}
button.secondary{background:#3d5a4f}
button.github-btn{background:#24292f}
button.filter-btn{background:#e4ede8;color:#1b4332;font-weight:600;padding:.35rem .7rem}
button.filter-btn.active{background:#186646;color:white}
button:disabled{background:#9aa5a0;cursor:not-allowed}
.badge{display:inline-block;background:#e4ede8;color:#1b4332;border-radius:.3rem;padding:.15rem .5rem;font-size:.8rem;margin:0 .35rem .2rem 0;font-weight:600}
.badge.healthy,.badge.collected{background:#d8f3dc;color:#1b4332}
.badge.running{background:#dbeafe;color:#1e40af}
.badge.attention{background:#fef3c7;color:#92400e}
.badge.error{background:#fee2e2;color:#991b1b}
.badge.tier{background:#ede9fe;color:#5b21b6}
.prompt-bar{display:flex;flex-wrap:wrap;align-items:center;gap:.2rem;margin:.4rem 0}
.filters{margin:.8rem 0}
.seg-list{margin-top:.6rem;padding-left:.6rem;border-left:3px solid #cbd5ce}
.issues{color:#991b1b;font-size:.9rem;margin:.3rem 0}
.meta{color:#415547;font-size:.9rem;margin:.25rem 0}
small,summary{color:#415547}textarea{display:block;width:98%;min-height:11rem;margin-top:.6rem;font-family:monospace;font-size:.82rem}
a{color:#204e3b}ul{padding-left:1.3rem;margin:.3rem 0}label{display:block}input{margin:.4rem 0}
.hidden{display:none!important}
</style>
<header>
  <h1>Mimi worker dashboard</h1>
  <p id="run"></p>
  <p id="totals"></p>
  <p id="health-banner"></p>
  <div id="filters" class="filters"></div>
</header>
<main id="workers"></main>
<script id="snapshot" type="application/json">SNAPSHOT</script>
<script>
"use strict";
const view=JSON.parse(document.querySelector("#snapshot").textContent);
const el=(tag,label,parent,cls)=>{const n=document.createElement(tag); if(label)n.textContent=label; if(cls)n.className=cls; parent.append(n); return n;};
const button=(label,fn,parent,cls,disabled)=>{const b=el("button",label,parent,cls); b.type="button"; if(disabled)b.disabled=true; b.onclick=fn; return b;};
const copy=(label,value,parent,cls)=>{
  const status=el("span","",parent,"meta");
  status.setAttribute("role","status");
  button(label,async()=>{
    try{await navigator.clipboard.writeText(value); status.textContent="Copied ";}
    catch{const field=el("textarea","",parent); field.value=value; field.readOnly=true;
      field.focus(); field.select(); status.textContent="Select and copy manually ";}
  },parent,cls);
};
const healthLabel=s=>s==="collected"?"Collected":s==="running"?"Running":s==="attention"?"Attention":s==="error"?"Error":"Healthy";
document.querySelector("#run").textContent=
  [view.run,view.mode,view.profile,view.state,"Last checked "+view.checked].concat(view.lanes&&view.lanes.length?["Lanes: "+view.lanes.join(", ")]:[]).join(" · ");
const review=view.review;
document.querySelector("#totals").textContent=
  view.received+"/"+view.total+" packs collected · "+review.drafts+" drafts · "+
  review.soft_flags+" soft warnings · "+review.hard_flags+" hard flags · "+review.approved+" reviewed or approved";
if(view.healthSummary){
  const hs=view.healthSummary;
  document.querySelector("#health-banner").textContent=
    "Health snapshot ("+view.checked+"): "+hs.healthy+" healthy · "+hs.running+" running · "+
    hs.attention+" attention · "+hs.error+" error · "+hs.collected+" collected"+
    (view.mode==="hybrid"?" (refresh via mimi auto-status or Option 2)":"");
}
const parent=document.querySelector("#workers");
if(view.stale)el("p","Transport observation unavailable. Local receipts remain visible.",parent,"issues");
const cards={};
const filterable=[];
const setFilter=mode=>{
  for(const btn of document.querySelectorAll(".filter-btn"))btn.classList.toggle("active",btn.dataset.f===mode);
  for(const item of filterable){
    let show=true;
    if(mode==="remaining")show=item.status!=="collected";
    else if(mode==="active")show=item.status==="running";
    else if(mode==="attention")show=item.status==="attention"||item.status==="error";
    else if(mode==="collected")show=item.status==="collected";
    item.node.classList.toggle("hidden",!show);
  }
};
const filterBar=document.querySelector("#filters");
for(const [key,label] of [["all","All"],["remaining","Remaining"],["active","Running"],["attention","Attention / Error"],["collected","Collected"]]){
  const b=button(label,()=>setFilter(key),filterBar,"filter-btn"+(key==="all"?" active":""));
  b.dataset.f=key;
}
const renderPromptDetails=(items,host)=>{
  const valid=items.filter(x=>x.text);
  if(!valid.length)return;
  const d=el("details","",host);
  el("summary","View prompts ("+valid.length+")",d);
  for(const item of valid){
    el("small",item.label,d);
    const t=el("textarea","",d); t.readOnly=true; t.value=item.text;
  }
};
const cardCls=h=>h==="collected"?"collected-card":h==="running"?"running-card":h==="attention"?"attention-card":h==="error"?"error-card":"";
if(view.mode==="hybrid"&&Array.isArray(view.batches)&&view.batches.length){
  const byId=Object.fromEntries(view.workers.map(w=>[w.id,w]));
  for(const batch of view.batches){
    const bCard=el("article","",parent,cardCls(batch.health));
    el("h2",batch.id+" (Agent Batch · "+batch.workerIds.length+" segments)",bCard);
    const badges=el("p","",bCard);
    el("span","Agent Batch",badges,"badge tier");
    el("span",healthLabel(batch.health),badges,"badge "+(batch.health||"healthy"));
    el("span",batch.scopeLabel||"Unified",badges,"badge");
    el("p",batch.status,bCard,"meta");
    if(batch.issues&&batch.issues.length){
      const ul=el("ul","",bCard,"issues");
      for(const msg of batch.issues)el("li",msg,ul);
    }
    if(batch.prompt||batch.path){
      const bar=el("div","",bCard,"prompt-bar");
      if(batch.prompt)copy("Copy Full Batch Agent Prompt ("+batch.id+")",batch.prompt,bar,"primary");
      if(batch.path){copy("Copy batch path",batch.path,bar,"secondary");el("span","codex --cd \""+batch.path+"\"",bar,"meta");}
    }
    el("p",batch.entries+" entries · "+batch.jp+" JP chars · "+batch.bytes+" bytes · "+batch.received+"/"+batch.packCount+" packs collected",bCard,"meta");
    renderPromptDetails([{label:"Full Batch Agent Prompt ("+batch.id+")",text:batch.prompt}],bCard);
    const segWrap=el("details","",bCard);
    if(batch.health!=="collected")segWrap.open=true;
    el("summary","Nested Web AI Segments ("+batch.workerIds.length+")",segWrap);
    const segHost=el("div","",segWrap,"seg-list");
    for(const sid of batch.workerIds){
      const seg=byId[sid];
      if(!seg)continue;
      const sCard=el("div","",segHost,"seg-card "+cardCls(seg.health));
      el("h3",seg.id+" (Segment "+seg.segmentIndex+"/"+seg.segmentTotal+")",sCard);
      const sb=el("p","",sCard);
      el("span",healthLabel(seg.health),sb,"badge "+(seg.health||"healthy"));
      el("span",seg.scopeLabel||"Ordinary Text",sb,"badge");
      if(seg.activeInAgent)el("span","Active in "+batch.id+" Agent",sb,"badge running");
      const ev=el("p",seg.status,sCard,"meta"); cards[seg.id]=ev;
      if(seg.issues&&seg.issues.length){
        const ul=el("ul","",sCard,"issues");
        for(const msg of seg.issues)el("li",msg,ul);
      }
      if(seg.health!=="collected"){
        const bar=el("div","",sCard,"prompt-bar");
        if(seg.agentPrompt)copy("Copy Agent Prompt",seg.agentPrompt,bar,"primary");
        else button("Copy Agent Prompt (N/A)",()=>{},bar,"primary",true);
        if(seg.zipPrompt)copy("Copy ZIP Prompt",seg.zipPrompt,bar,"secondary");
        else button("Copy ZIP Prompt (N/A)",()=>{},bar,"secondary",true);
        if(seg.githubPrompt)copy("Copy GitHub Prompt",seg.githubPrompt,bar,"github-btn");
        else button(seg.githubDisabledLabel||"GitHub (Not enrolled)",()=>{},bar,"github-btn",true);
      }
      if(seg.zipPath)el("p","ZIP: "+seg.zipPath,sCard,"meta");
      if(seg.returnLabel)el("p",seg.returnLabel,sCard,"meta");
      el("p",seg.entries+" entries · "+seg.jp+" JP chars · "+seg.packs.length+" packs · "+seg.received+" collected",sCard,"meta");
      if(seg.held&&seg.held.length)el("p","Held IDs: "+seg.held.join(", "),sCard,"issues");
      if(seg.githubEnabled){
        const b=el("a","Worker branch",sCard);
        b.href="https://github.com/ImaterialC/Mimi/tree/worker/"+encodeURIComponent(view.run)+"/"+encodeURIComponent(seg.id);
        if(Number.isInteger(seg.pr)){
          const p=el("p","",sCard), a=el("a","Pull request #"+seg.pr,p);
          a.href="https://github.com/ImaterialC/Mimi/pull/"+seg.pr;
        }
      }
      if(seg.health!=="collected"){
        renderPromptDetails([
          {label:"Agent Prompt (--segment "+seg.id+" inside "+batch.id+")",text:seg.agentPrompt},
          {label:"ZIP Prompt ("+seg.id+")",text:seg.zipPrompt},
          {label:"GitHub MCP Prompt ("+seg.id+")",text:seg.githubPrompt},
        ],sCard);
      }
    }
    filterable.push({node:bCard,status:batch.health||"healthy"});
  }
}else{
  for(const worker of view.workers){
    const card=el("article","",parent,cardCls(worker.health));
    el("h2",worker.id,card);
    const badges=el("p","",card);
    el("span",worker.scopeLabel||"Ordinary Text",badges,"badge");
    el("span",healthLabel(worker.health),badges,"badge "+(worker.health||"healthy"));
    el("span","Built-In Self-Audit",badges,"badge");
    const evidence=el("p",worker.status,card,"meta"); cards[worker.id]=evidence;
    if(worker.issues&&worker.issues.length){
      const ul=el("ul","",card,"issues");
      for(const msg of worker.issues)el("li",msg,ul);
    }
    if(worker.prompt){
      copy(view.mode==="agent"?"Copy Agent Prompt":"Copy Prompt",worker.prompt,card,"primary");
    }
    if(worker.path){copy(worker.pathLabel,worker.path,card,"secondary");el("p",worker.path,card,"meta");}
    if(worker.returnLabel)el("p",worker.returnLabel,card,"meta");
    el("p",worker.entries+" entries · "+worker.jp+" JP characters · "+worker.bytes+
      " packet bytes · "+worker.targets+" linked targets · "+worker.received+" collected",card,"meta");
    const packHost=worker.packs.length>10?el("details","",card):card;
    if(worker.packs.length>10)el("summary","Packs ("+worker.packs.length+")",packHost);
    const list=el("ul","",packHost);
    for(const pack of worker.packs)el("li",pack.id+" · "+pack.category,list);
    if(worker.held.length)el("p","Held IDs (see local dispatch --review): "+worker.held.join(", "),card,"issues");
    if(view.mode==="github"){
      const b=el("a","Worker branch",card);
      b.href="https://github.com/ImaterialC/Mimi/tree/worker/"+encodeURIComponent(view.run)+"/"+encodeURIComponent(worker.id);
      if(Number.isInteger(worker.pr)){
        const p=el("p","",card), a=el("a","Pull request #"+worker.pr,p);
        a.href="https://github.com/ImaterialC/Mimi/pull/"+worker.pr;
      }
    }
    renderPromptDetails([{label:"Prompt",text:worker.prompt}],card);
    el("small",view.mode==="agent"?"Next: finished workers auto-run Collect & Apply incrementally (or click Option 2 in mimi.bat if stopped early/with holds).":"Next: when the worker finishes, click Option 2 (Collect & Apply to Game) in mimi.bat.",card);
    filterable.push({node:card,status:worker.health||"healthy"});
  }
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
      if(repo.id!==view.board||repo.full_name!=="ImaterialC/Mimi"||repo.private!==true||
         repo.visibility!=="private"||repo.archived||repo.default_branch!=="main")throw Error("Board identity changed");
      const ref=await get("/git/ref/heads/main",epoch);
      const commit=await get("/git/commits/"+sha(ref.object.sha),epoch);
      const main=await tree(commit.tree.sha,epoch);
      const runs=await sub(main,"runs",epoch);
      const run=await sub(runs,view.run,epoch);
      const responses=await sub(run,"responses",epoch);
      const updated={};
      for(const worker of view.workers){
        if(view.mode==="hybrid"&&!worker.githubEnabled)continue;
        const branch="worker/"+view.run+"/"+worker.id;
        const list=await get("/pulls?state=all&base=main&per_page=100&head="+encodeURIComponent("ImaterialC:"+branch),epoch);
        if(!Array.isArray(list)||list.length>=100)throw Error("PR listing incomplete");
        const prs=list.filter(p=>p.head.ref===branch&&p.head.repo?.id===view.board&&p.base.repo?.id===view.board);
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
    lanes = sorted({str(receipts[p["workpack_id"]].get("mode") or "") for p in packs if p["workpack_id"] in receipts})
    lanes = [ln for ln in lanes if ln]
    return ", ".join(lanes)


def render(cfg, directory, manifest, state, progress, receipts, review, *, stale=False):
    run, mode = manifest["run_id"], manifest["mode"]
    is_hybrid = mode == "hybrid"
    pub_lanes = list(state.get("published_lanes") or manifest.get("lanes") or (mode,))
    has_agent = mode == "agent" or (is_hybrid and "agent" in pub_lanes)
    has_zip = mode == "zip" or (is_hybrid and "zip" in pub_lanes)
    has_github = (mode == "github" or (is_hybrid and "github" in pub_lanes)) and bool(state.get("publication_sha"))
    jobs_root = agent_jobs_run_dir(cfg, directory, manifest) if has_agent else None
    total_batches = len(manifest.get("batches") or ()) if is_hybrid else len(manifest["workers"])
    can_prompt = bool(state.get("published")) and state["status"] != "CLOSED" and not stale
    inbox_dir = root(cfg) / "inbox"

    view = {
        "run": run, "mode": mode, "profile": manifest["profile"], "state": state["status"],
        "lanes": pub_lanes if is_hybrid else [mode],
        "checked": timestamp(), "received": len(receipts), "review": review, "workers": [],
        "batches": [],
        "total": sum(len(worker["packs"]) for worker in manifest["workers"]),
        "board": manifest["board"]["repo_id"] if manifest["board"] else None, "stale": stale,
    }

    worker_by_id = {w["worker_id"]: w for w in manifest["workers"]}
    health_counts = {"healthy": 0, "running": 0, "attention": 0, "error": 0, "collected": 0}

    for worker in manifest["workers"]:
        wid, packs = worker["worker_id"], worker["packs"]
        observed = progress.get(wid, {})
        held = observed.get("held", {})
        hold_list = [f"{pid}/{eid}" for pid, entries in held.items() for eid in entries]
        scope_label, ptypes = _scope_label(packs)
        received_n = sum(pack["workpack_id"] in receipts for pack in packs)
        health, issues = _static_health(len(packs), received_n, observed, hold_list, stale=stale)
        if not is_hybrid:
            health_counts[health] += 1
        via = _collected_via_label(packs, receipts)
        info = {
            "id": wid, "scopeLabel": scope_label,
            "packs": [{"id": pack["workpack_id"], "category": pack["category"]} for pack in packs],
            "entries": sum(len(pack["entry_ids"]) for pack in packs),
            "jp": sum(pack["jp_chars"] for pack in packs), "bytes": sum(pack["bytes"] for pack in packs),
            "targets": sum(len(pack["target_ids"]) for pack in packs),
            "received": received_n,
            "held": hold_list, "status": observed.get("delivery", state["status"]),
            "pr": observed.get("pr"),
            "health": health, "issues": issues,
            "githubEnabled": has_github,
        }
        if received_n == len(packs) and packs:
            info["status"] = f"Collected (via {via})" if via else "Collected"
        elif mode == "agent" and "saved" in observed:
            info["status"] = (
                f"{observed['saved']}/{info['entries']} saved · {len(hold_list)} held · "
                f"{observed['pending']} unprocessed · {observed['complete_packs']}/{len(packs)} packs complete"
            )
            if not observed["pending"]:
                info["status"] += " · Needs clarification" if hold_list else " · Ready for collection"
        elif is_hybrid:
            parts = []
            if "saved" in observed:
                parts.append(
                    f"Agent: {observed['saved']}/{info['entries']} saved · "
                    f"{len(hold_list)} held · {observed['pending']} pending"
                )
            if observed.get("zip_delivery"):
                parts.append(f"ZIP: {observed['zip_delivery']}")
            if observed.get("github_delivery"):
                parts.append(f"GitHub: {observed['github_delivery']}")
            info["status"] = " · ".join(parts) if parts else state["status"]
            info["batchId"] = worker.get("batch_id")
            info["segmentIndex"] = worker.get("segment_index")
            info["segmentTotal"] = worker.get("segment_total")
            info["activeInAgent"] = bool(observed.get("active_in_agent"))

        if can_prompt:
            if is_hybrid:
                bid = worker.get("batch_id")
                has_skills = "skill_effects" in ptypes
                rules_name = "WORKER_RULES.md"
                if has_agent and bid:
                    info["agentPrompt"] = agent_job.prompt(
                        run, bid, job_dir=jobs_root / bid, pack_types=ptypes,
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
                        has_github_lane=has_github,
                        publication_sha=state.get("publication_sha"),
                        pack_count=len(packs),
                        has_skills=has_skills,
                    )
                if has_github:
                    info["githubPrompt"] = github.prompt(
                        run, wid, state["publication_sha"], len(packs),
                        has_skills=has_skills, zip_name=zip_name,
                    )
                elif "github" in (manifest.get("lanes") or ()):
                    info["githubDisabledLabel"] = "GitHub (Board not enrolled)"
                else:
                    info["githubDisabledLabel"] = "GitHub (Lane disabled)"
            elif mode == "agent":
                job_dir = jobs_root / wid
                if observed.get("pending", 1):
                    info["prompt"] = agent_job.prompt(
                        run, wid, job_dir=job_dir, pack_types=ptypes,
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
                info["prompt"] = github.prompt(
                    run, wid, state["publication_sha"], len(packs),
                    has_skills=("skill_effects" in ptypes),
                )
        view["workers"].append(info)

    if is_hybrid:
        for batch in manifest.get("batches") or ():
            bid = batch["batch_id"]
            b_packs = batch["packs"]
            wids = list(batch["worker_ids"])
            b_obs = progress.get(bid, {})
            b_held = b_obs.get("held", {})
            b_hold_list = [f"{pid}/{eid}" for pid, entries in b_held.items() for eid in entries]
            b_scope, b_ptypes = _scope_label(b_packs)
            b_rec = sum(p["workpack_id"] in receipts for p in b_packs)
            b_health, b_issues = _static_health(len(b_packs), b_rec, b_obs, b_hold_list, stale=stale)
            health_counts[b_health] += 1
            b_entries = sum(len(p["entry_ids"]) for p in b_packs)
            b_status = (
                "Collected" if (b_rec == len(b_packs) and b_packs) else
                (
                    f"{b_obs['saved']}/{b_entries} saved · {len(b_hold_list)} held · "
                    f"{b_obs['pending']} pending · {b_rec}/{len(b_packs)} packs collected"
                    if "saved" in b_obs
                    else f"{b_rec}/{len(b_packs)} packs collected"
                )
            )
            b_info = {
                "id": bid, "workerIds": wids, "scopeLabel": b_scope,
                "packCount": len(b_packs),
                "entries": b_entries,
                "jp": sum(p["jp_chars"] for p in b_packs),
                "bytes": sum(p["bytes"] for p in b_packs),
                "received": b_rec,
                "health": b_health,
                "issues": b_issues,
                "status": b_status,
            }
            if can_prompt and has_agent and b_rec < len(b_packs):
                job_dir = jobs_root / bid
                b_info["path"] = str(job_dir)
                b_info["prompt"] = agent_job.prompt(
                    run, bid, job_dir=job_dir, pack_types=b_ptypes,
                    project_root=cfg.project_root, total_workers=total_batches,
                    hybrid_mode=True,
                )
            view["batches"].append(b_info)
        del worker_by_id

    view["healthSummary"] = health_counts
    serialized = encode(view).decode("utf-8").replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    raw = HTML.replace("SNAPSHOT", serialized).encode("utf-8")
    atomic(directory / "worker_dashboard.html", raw)
    path = root(cfg) / "worker_dashboard.html"
    atomic(path, raw)
    return path

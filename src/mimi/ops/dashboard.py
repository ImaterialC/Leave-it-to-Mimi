"""Render a self-contained, local-only dispatch dashboard."""

from . import agent_job, github
from .manifest import agent_jobs_run_dir, root, timestamp
from .protocol import atomic, encode, packet_type

HTML = """<!doctype html>
<html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src https://api.github.com; base-uri 'none'; form-action 'none'">
<meta name="referrer" content="no-referrer">
<title>Mimi worker dashboard</title>
<style>
body{background:#f4f2ec;color:#1d211c;font:1rem system-ui;margin:3rem auto;padding:0 1rem;max-width:70rem}
h1,h2{line-height:1.18}header{border-bottom:2px solid #32634e;padding-bottom:.8rem}
article,aside{background:white;border:1px solid #ccd2c8;border-radius:.6rem;margin:1rem 0;padding:1rem}
button{background:#204e3b;color:white;border:0;border-radius:.35rem;padding:.55rem .8rem;margin:.3rem .4rem .3rem 0;cursor:pointer}
button.primary{background:#186646;font-weight:600;padding:.65rem 1.1rem}
.badge{display:inline-block;background:#e4ede8;color:#1b4332;border-radius:.3rem;padding:.15rem .5rem;font-size:.82rem;margin-right:.4rem;font-weight:600}
small,summary{color:#415547}textarea{display:block;width:98%;min-height:12rem;margin-top:.8rem}
a{color:#204e3b}ul{padding-left:1.4rem}label{display:block}input{margin:.4rem 0}
</style>
<header><h1>Mimi worker dashboard</h1><p id="run"></p><p id="totals"></p></header>
<main id="workers"></main>
<script id="snapshot" type="application/json">SNAPSHOT</script>
<script>
"use strict";
const view=JSON.parse(document.querySelector("#snapshot").textContent);
const el=(tag,label,parent)=>{const n=document.createElement(tag); if(label)n.textContent=label; parent.append(n); return n;};
const button=(label,fn,parent,cls)=>{const b=el("button",label,parent); b.type="button"; if(cls)b.className=cls; b.onclick=fn; return b;};
const copy=(label,value,parent,cls)=>{
  const status=el("span","",parent);
  status.setAttribute("role","status");
  button(label,async()=>{
    try{await navigator.clipboard.writeText(value); status.textContent="Copied";}
    catch{const field=el("textarea","",parent); field.value=value; field.readOnly=true;
      field.focus(); field.select(); status.textContent="Select and copy manually";}
  },parent,cls);
};
document.querySelector("#run").textContent=
  [view.run,view.mode,view.profile,view.state,"Last checked "+view.checked].join(" · ");
const review=view.review;
document.querySelector("#totals").textContent=
  view.received+"/"+view.total+" packs collected · "+review.drafts+" drafts · "+
  review.soft_flags+" soft warnings · "+review.hard_flags+" hard flags · "+review.approved+" reviewed or approved";
const parent=document.querySelector("#workers");
if(view.stale)el("p","Transport observation unavailable. Local receipts remain visible.",parent);
const cards={};
for(const worker of view.workers){
  const card=el("article","",parent);
  el("h2",worker.id,card);
  const badges=el("p","",card);
  el("span",worker.scopeLabel||"Ordinary Text",badges).className="badge";
  el("span","Built-In Self-Audit",badges).className="badge";
  const evidence=el("p",worker.status,card); cards[worker.id]=evidence;
  if(worker.prompt){
    copy(view.mode==="agent"?"Copy Agent Prompt":"Copy Prompt",worker.prompt,card,"primary");
  }
  if(worker.path){copy(worker.pathLabel,worker.path,card);el("p",worker.path,card);}
  if(worker.returnLabel)el("p",worker.returnLabel,card);
  el("p",worker.entries+" entries · "+worker.jp+" JP characters · "+worker.bytes+
    " packet bytes · "+worker.targets+" linked targets · "+worker.received+" collected",card);
  const packHost=worker.packs.length>10?el("details","",card):card;
  if(worker.packs.length>10)el("summary","Packs ("+worker.packs.length+")",packHost);
  const list=el("ul","",packHost);
  for(const pack of worker.packs)el("li",pack.id+" · "+pack.category,list);
  if(worker.held.length)el("p","Held IDs (see local dispatch --review): "+worker.held.join(", "),card);
  if(view.mode==="github"){
    const b=el("a","Worker branch",card);
    b.href="https://github.com/ImaterialC/Mimi/tree/worker/"+encodeURIComponent(view.run)+"/"+encodeURIComponent(worker.id);
    if(Number.isInteger(worker.pr)){
      const p=el("p","",card), a=el("a","Pull request #"+worker.pr,p);
      a.href="https://github.com/ImaterialC/Mimi/pull/"+worker.pr;
    }
  }
  if(worker.prompt){
    const d=el("details","",card);el("summary","View prompt",d);const t=el("textarea","",d);
    t.readOnly=true;t.value=worker.prompt;
  }
  el("small",view.mode==="agent"?"Next: the Agent will auto-run Collect & Apply on Ready for collection (or click Option 2 in mimi.bat if it stopped early/with holds).":"Next: when the worker finishes, click Option 2 (Collect & Apply to Game) in mimi.bat.",card);
}
if(view.mode==="github"&&view.board&&view.state!=="CLOSED"){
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
      for(const id of Object.keys(updated))cards[id].textContent=updated[id];
      feedback.textContent="GitHub last checked "+new Date().toISOString();
    }catch{
      if(epoch===session)feedback.textContent=Date.now()<retryAt?
        "GitHub rate limit · retry after "+new Date(retryAt).toLocaleTimeString():
        "GitHub status unknown or stale. Use P for local verification.";
    }
  },panel);
}
</script></html>
"""


def render(cfg, directory, manifest, state, progress, receipts, review, *, stale=False):
    run, mode = manifest["run_id"], manifest["mode"]
    jobs_root = agent_jobs_run_dir(cfg, directory, manifest) if mode == "agent" else None
    view = {
        "run": run, "mode": mode, "profile": manifest["profile"], "state": state["status"],
        "checked": timestamp(), "received": len(receipts), "review": review, "workers": [],
        "total": sum(len(worker["packs"]) for worker in manifest["workers"]),
        "board": manifest["board"]["repo_id"] if manifest["board"] else None, "stale": stale,
    }
    for worker in manifest["workers"]:
        wid, packs = worker["worker_id"], worker["packs"]
        observed = progress.get(wid, {})
        held = observed.get("held", {})
        hold_list = [f"{pid}/{eid}" for pid, entries in held.items() for eid in entries]
        ptypes = sorted({packet_type(pack) for pack in packs})
        if ptypes == ["skill_effects"]:
            scope_label = "Skill Effects"
        elif "skill_effects" in ptypes:
            scope_label = "Unified: Ordinary Text + Skill Effects"
        else:
            scope_label = "Ordinary Text"
        info = {
            "id": wid, "scopeLabel": scope_label,
            "packs": [{"id": pack["workpack_id"], "category": pack["category"]} for pack in packs],
            "entries": sum(len(pack["entry_ids"]) for pack in packs),
            "jp": sum(pack["jp_chars"] for pack in packs), "bytes": sum(pack["bytes"] for pack in packs),
            "targets": sum(len(pack["target_ids"]) for pack in packs),
            "received": sum(pack["workpack_id"] in receipts for pack in packs),
            "held": hold_list, "status": observed.get("delivery", state["status"]), "pr": observed.get("pr"),
        }
        if mode == "agent" and "saved" in observed:
            info["status"] = (
                f"{observed['saved']}/{info['entries']} saved · {len(hold_list)} held · "
                f"{observed['pending']} unprocessed · {observed['complete_packs']}/{len(packs)} packs complete"
            )
            if not observed["pending"]:
                info["status"] += " · Needs clarification" if hold_list else " · Ready for collection"
        if state.get("published") and state["status"] != "CLOSED" and not stale:
            if mode == "agent":
                job_dir = jobs_root / wid
                if observed.get("pending", 1):
                    info["prompt"] = agent_job.prompt(
                        run, wid, job_dir=job_dir, pack_types=ptypes, project_root=cfg.project_root,
                    )
                info.update(path=str(job_dir), pathLabel="Copy job path")
            elif mode == "zip":
                path = directory / "out" / state["artifacts"][wid]
                returned = f"{run}_{wid}_responses.zip"
                info.update(
                    path=str(path), pathLabel="Copy ZIP path",
                    returnLabel=f"Expected return {returned} in {root(cfg) / 'inbox'}",
                    prompt=(
                        f"MODE: TRANSLATION ONLY. Do NOT write code or scripts to generate translations. "
                        f"Open {path.name}. Read README_WORKER.md and ASSIGNMENT.json. Translate every assigned pack. "
                        "Save responses/<pack>.response.json for each. "
                        f"Run python check_bundle.py responses --out {returned} (runs built-in self-audit). "
                        f"Fix any reported errors. Return only {returned}, including RETURN.json and assigned responses. "
                        "If you cannot finish, report what is missing."
                    ),
                )
            else:
                info["prompt"] = github.prompt(run, wid, state["publication_sha"], len(packs))
        view["workers"].append(info)
    serialized = encode(view).decode("utf-8").replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    raw = HTML.replace("SNAPSHOT", serialized).encode("utf-8")
    atomic(directory / "worker_dashboard.html", raw)
    path = root(cfg) / "worker_dashboard.html"
    atomic(path, raw)
    return path

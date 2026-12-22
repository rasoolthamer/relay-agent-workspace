import {useRef,useCallback, useEffect, useState, type FormEvent, type ReactNode} from "react";
import {createRoot} from "react-dom/client";
import {
  IconActivity, IconArrowDown, IconArrowRight, IconArrowUp, IconBell, IconBolt, IconBrain, IconCalendar,
  IconChevronRight, IconCircleDot, IconClock, IconFolder, IconLayoutSidebarLeftCollapse,
  IconLogout, IconMessage, IconPlug, IconPlus, IconSettings, IconShieldCheck, IconTerminal2, IconX,
} from "@tabler/icons-react";
import "./style.css";
import {getSelection, ModelPicker, type ModelCatalog, type Provider} from "./ModelPicker";

type User = {id:string; email:string; mode:"demo"|"compatible"; engineering?:boolean};
type FileRef = {id:string;title:string;format:string;version:number;size?:number;sha256?:string};
type Runtime = {phase:string;version:number;question?:string;can_branch:boolean;can_pause:boolean;
  skills:string[];discoveries:string[];artifacts:FileRef[];
  tasks:{id:string;objective:string;status:string;depends_on:number[]}[]};
type Run = {runtime?:Runtime;model?:string; draft?:string; parent?:string; id:string; prompt:string; state:string; origin:string; created:number; result:string|null; error:string|null; tokens:number; cost:number};
type Activity = {id:string; kind:string; detail:{[key:string]:unknown;sources?:{title:string;url:string;id?:string;published?:string}[];tool?:string; objectives?:string[]}; created:number};
type Snapshot = {run:Run; events:Activity[]};
type Approval = {id:string; run_id:string; state:string; action:{tool:string; arguments:Record<string,unknown>; account:string|null; version:string}};
type Artifact = FileRef & {text:string; created:number};
type Memory = {id:string; text:string; kind:string; created:number; expires:number|null};
type Schedule = {id:string; prompt:string; cron:string|null; next_at:number; enabled:boolean; scope:string[]};
type Connection = {name:string; linked:boolean; enabled:boolean};

const done = new Set(["completed","failed","cancelled","denied","timed_out","partially_completed"]);
const when = (time:number) => new Date(time*1000).toLocaleString([], {dateStyle:"medium",timeStyle:"short"});
const label = (word:string) => word.replaceAll("_"," ").replace(/^./, c => c.toUpperCase());
const activityNames: Record<string,string> = {model_request:"Model request",model_input:"Model response",model_limited:"Rate limit reached",model_decision:"Model action",search_sources:"Search sources",queued:"Run queued",started:"Worker started",resumed:"Worker resumed",plan_saved:"Plan saved",memory_saved:"Memory saved",parallel_started:"Parallel work started",tool_failed:"Tool failed",tool_discovered:"Tool discovered",tool_started:"Tool started",tool_succeeded:"Tool succeeded",waiting_approval:"Approval requested",approved:"Action approved",retry_scheduled:"Retry scheduled",completed:"Run completed",failed:"Run failed",cancelled:"Run cancelled",denied:"Action denied"};
const appNames:Record<string,string> = {gmail:"Gmail", github:"GitHub", googlecalendar:"Google Calendar", googledrive:"Google Drive", notion:"Notion", slack:"Slack"};
const links = [
  ["agent","Agent",IconMessage],["runs","Chats",IconActivity],["schedules","Schedules",IconCalendar],
  ["approvals","Approvals",IconShieldCheck],["notifications","Notifications",IconBell],
  ["apps","Connected apps",IconPlug],["memories","Memory",IconBrain],["artifacts","Artifacts",IconFolder],
  ["settings","Settings",IconSettings],
] as const;
type View = typeof links[number][0];

class ApiError extends Error {
  constructor(public status:number, message:string) { super(message); }
}

async function api<T>(path:string, method="GET", body?:unknown, key?:string):Promise<T> {
  const response = await fetch("/api"+path, {method, headers: {
    "X-Relay-Request":"1", ...(body === undefined ? {} : {"Content-Type":"application/json"}),
    ...(key ? {"Idempotency-Key": key} : {}),
  }, body: body === undefined ? undefined : JSON.stringify(body)});
  const data = await response.json().catch(() => null);
  if (!response.ok) throw new ApiError(response.status, typeof data?.detail === "string" ? data.detail : "Request could not be completed.");
  return data as T;
}

function Mark({small=false}:{small?:boolean}) {
  return <div className={small?"mark small":"mark"} aria-hidden="true"><IconBolt size={small?16:31} stroke={2}/></div>;
}

function SignIn({signedIn}:{signedIn:()=>Promise<void>}) {
  const [register,setRegister] = useState(false);
  const [error,setError] = useState("");
  const [busy,setBusy] = useState(false);
  async function submit(event:FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError("");
    try {
      await api(register?"/auth/register":"/auth/login","POST",{email:form.get("email"),password:form.get("password")});
      await signedIn();
    } catch (error) { setError((error as Error).message); } finally {setBusy(false);}
  }
  return <main className="auth">
    <section className="auth-visual">
      <div className="brand"><Mark small/> Relay</div>
      <div className="auth-visual-inner">
        <div className="orbit" aria-hidden="true"><span/><span/><span/><Mark/></div>
        <h1>A workspace for your personal agent.</h1>
        <p>Give Relay a task, follow its progress, and review actions that need your approval.</p>
      </div>
    </section>
    <section className="auth-form">
      <form onSubmit={submit}>
        <h2>{register?"Create your workspace":"Sign in to Relay"}</h2>
        <label>Email<input type="email" name="email" required autoComplete="email"/></label>
        <label>Password<input type="password" name="password" minLength={12} required autoComplete={register?"new-password":"current-password"}/></label>
        {register && <p className="muted hint">Use at least 12 characters.</p>}
        {error && <p className="error" role="alert">{error}</p>}
        <button className="primary auth-submit" disabled={busy}>{register?"Create account":"Sign in"}<IconArrowRight size={18}/></button>
        <button className="plain" type="button" onClick={()=>{setRegister(!register);setError("");}}>{register?"Already have an account? Sign in":"New to Relay? Create an account"}</button>
      </form>
    </section>
  </main>;
}

function State({value}:{value:string}) {
  return <span className={"state "+value}><span/>{label(value)}</span>;
}

function Panel({title, description, children}:{title:string; description?:string; children:ReactNode}) {
  return <section className="panel"><h1>{title}</h1>{description && <p className="muted section-desc">{description}</p>}{children}</section>;
}

function Empty({children}:{children:ReactNode}) {
  return <div className="empty">{children}</div>;
}

type Usage = {daily:number;requests:number;tokens:number|null;limited:boolean;reset:number;budget:number};

function Limits({model,user,provider,turn}:{model:string;user:string;provider:Provider;turn?:Run}) {
  const key="limits:"+user+":"+model;
  const [limits,setLimits]=useState(()=>["RPM","TPM","RPD"].map(k=>localStorage.getItem(key+k)||""));
  const [usage,setUsage]=useState<Usage>();
  const [open,setOpen]=useState(false);
  const [failed,setFailed]=useState(false);
  useEffect(()=>{
    let active=true;
    async function refresh(){
      try {
        const value=await api<Usage>("/usage?model="+encodeURIComponent(model));
        if(active){setUsage(value);setFailed(false);}
      } catch {if(active)setFailed(true);}
    }
    void refresh();
    const timer=setInterval(refresh,open?5000:15000);
    return ()=>{active=false;clearInterval(timer);};
  },[model,open,turn?.id,turn?.state]);
  const counts=[usage?.requests,usage?.tokens,usage?.daily];
  const remaining=(i:number)=>counts[i]==null?"…":Math.max(0,Number(limits[i])-counts[i]!).toLocaleString();
  const summary=failed?"Unavailable":!usage?"…":usage.limited?"429 · Limited":limits[2]?
    "~"+remaining(2)+" RPD left":limits[0]?"~"+remaining(0)+" RPM left":usage.daily+" requests today";
  return <div className="quota">
    <button type="button" aria-expanded={open} onClick={()=>setOpen(!open)}>
      <IconActivity size={16}/> Limits · {summary}
    </button>
    {open&&<section aria-label="Model limits">
      <strong>{model} · Workspace estimate</strong>
      <p>Enter your {provider.id==="google"?<a target="_blank" rel="noreferrer" href="https://aistudio.google.com/rate-limit">Google AI Studio ↗</a>:provider.label} limits. Relay counts this workspace only. Other usage can reduce what’s left.</p>
      {failed?<p role="alert">Usage unavailable</p>:usage&&<>
        {usage.limited&&<p role="alert">{provider.label} returned 429 in the past minute.</p>}
        <div className="quota-grid"><span>Metric</span><span>Used</span><span>Limit</span><span>Left ≈</span>
        {["RPM","TPM","RPD"].map((id,i)=><div key={id}>
          <label htmlFor={id}>{id}</label><span>{counts[i]?.toLocaleString()??"—"}</span>
          <input id={id} type="number" min="1" placeholder="Set" value={limits[i]}
            onKeyDown={e=>{if(e.key==="Enter")e.preventDefault();}}
            onChange={e=>{
              const v=e.target.value;
              if(v&&!/^[1-9]\d{0,11}$/.test(v))return;
              localStorage.setItem(key+id,v);
              setLimits(old=>old.map((n,j)=>i===j?v:n));
            }}/>
          <b>{limits[i]?remaining(i):"—"}</b>
        </div>)}</div>
        <p>RPM / TPM · Requests / input tokens in the last minute<br/>RPD · Relay’s daily count resets {when(usage.reset)}. Provider windows may differ.</p>
        <strong>Relay · {Math.max(0,usage.budget-(turn?.model===model?turn.tokens:0)).toLocaleString()} / {usage.budget.toLocaleString()} tokens left {turn?.model===model?"on this turn":"for a new turn"}</strong>
      </>}
    </section>}
  </div>;
}

const explanations:Record<string,string>={
  queued:"The task entered the queue.",started:"A worker claimed this task.",
  resumed:"The worker continued from the saved checkpoint.",
  model_request:"Relay requested a response from the model.",
  model_input:"The response stream ended. Input tokens are counted separately.",
  model_limited:"The provider returned HTTP 429. A request or quota limit was reached.",
  model_decision:"The model proposed this action. Tool execution is recorded separately.",
  plan_saved:"Relay saved the following plan.",memory_saved:"A workspace memory was saved.",
  tool_discovered:"Relay loaded the tool’s input requirements.",
  tool_started:"Relay started the tool.",tool_succeeded:"Relay received and recorded the tool output.",
  tool_failed:"The tool did not complete successfully.",search_sources:"Sources returned by the search.",
  parallel_started:"Independent tasks were dispatched together.",
  retry_scheduled:"The worker scheduled another attempt.",
  waiting_approval:"Execution paused for your approval.",approved:"The action was approved.",
  completed:"Relay saved the final answer.",failed:"Execution stopped with an error.",
  cancelled:"Execution was cancelled.",denied:"The proposed action was denied."
};

function Timeline({snapshot}:{snapshot:Snapshot}){
  const {events,run}=snapshot;
  const [expanded,setExpanded]=useState<string[]>([]);
  const all=events.every(e=>expanded.includes(e.id));
  const reports=events.filter(e=>e.kind==="context_inspector");
  const ctx=reports.filter(e=>!e.detail.subagent).at(-1)?.detail;
  const child=reports.filter(e=>e.detail.subagent).at(-1)?.detail;
  const built=events.filter(e=>e.kind==="context_built").at(-1)?.detail;
  return <>
    <details style={{padding:"12px 0",fontSize:13}}>
      <summary style={{cursor:"pointer",fontWeight:600}}>Context Inspector</summary>
      {ctx ? <><progress style={{width:"100%"}} max={100} value={Number(ctx.utilization)}/>
      <div>Estimated utilization {String(ctx.utilization)}%</div>
      {Object.entries({"Model window":ctx.window,"Input estimate":ctx.measured??ctx.active,"Output reserve":ctx.reserved,"Reasoning + protocol":ctx.overhead,"Run tokens":run.tokens,"Offloaded bytes":ctx.offloaded,"Compactions":reports.filter(e=>Number(e.detail.saved)>0).length,"Retrieved memories":built?.memory_count,"Policy ms":ctx.latency_ms,"Last child %":child?.utilization,"Saved bytes":ctx.saved}).map(([label,value])=><div style={{display:"flex",justifyContent:"space-between",marginTop:6}} key={label}>{label}<b>{Number(value??0).toLocaleString()}</b></div>)}</> : " Awaiting model telemetry"}
    </details>
    <button className="expand-events" onClick={()=>setExpanded(all?[]:events.map(e=>e.id))}>
      {all?"Collapse all":"Expand all"} · {events.length}
    </button>
    <ol className="timeline">{events.map(event=>{
      const d=event.detail;
      const open=expanded.includes(event.id);
      const rows=Object.entries(d).filter(([key,v])=>v!=null&&typeof v!=="object"&&
        !["filtered","memory_id"].includes(key)&&!(key==="tokens"&&event.kind!=="model_input"));
      return <li key={event.id} className={"stage "+event.kind}>
        <span className="timeline-dot"/>
        <div className="stage-body">
          <button type="button" aria-expanded={open} onClick={()=>setExpanded(old=>open?old.filter(id=>id!==event.id):[...old,event.id])}>
            <span><strong>{activityNames[event.kind]||label(event.kind)}</strong>
              {d.tool&&<small>{d.tool}</small>}
              <small>{new Date(event.created*1000).toLocaleTimeString()} · +{Math.max(0,event.created-run.created).toFixed(2)}s</small>
            </span><IconChevronRight size={16}/>
          </button>
          {open&&<div className="stage-info">
            <p>{explanations[event.kind]||label(event.kind)}</p>
            {event.kind==="queued"&&d.origin!=null&&<p dir="auto">{run.prompt}</p>}
            {event.kind==="retry_scheduled"&&!d.reason&&<p>Reason not recorded for this attempt.</p>}
            {rows.map(([key,value])=><div key={key}>
              <small>{key==="tokens"?"Input tokens":key==="remaining"?"Relay tokens left":key==="stored"?"Stored separately":label(key)}</small>
              <div dir="auto">{key==="retry_at"?new Date(Number(value)*1000).toLocaleString():typeof value==="boolean"?(value?"Yes":"No"):String(value)}</div>
            </div>)}
            {Array.isArray(d.input_fields)&&<small>Fields · {d.input_fields.join(", ")}</small>}
            {d.objectives?.map((goal,i)=><p dir="auto" key={i}>{i+1}. {goal}</p>)}
            {Array.isArray(d.sources)&&d.sources.map((source,i)=><p key={i} dir="auto"><a href={source.url} target="_blank" rel="noopener noreferrer">{source.title}</a></p>)}
          </div>}
        </div>
      </li>;
    })}</ol>
  </>;
}

function Workspace({user, reload}:{user:User; reload:()=>Promise<void>}) {
  const [view,setView]=useState<View>(new URLSearchParams(location.search).get("view")==="apps"?"apps":"agent");
  const [mobile,setMobile]=useState(false);
  const [runs,setRuns]=useState<Run[]>([]);
  const [approvals,setApprovals]=useState<Approval[]>([]);
  const [engineering,setEngineering]=useState(false);
  const [useMemory,setUseMemory]=useState(true);
  const [editId,setEditId]=useState("");
  const [memories,setMemories]=useState<Memory[]>([]);
  const [artifacts,setArtifacts]=useState<Artifact[]>([]);
  const [schedules,setSchedules]=useState<Schedule[]>([]);
  const [apps,setApps]=useState<Connection[]>([]);
  const [scope,setScope]=useState<Record<string,string>>({});
  const [current,setCurrent]=useState<string>();
  const [history,setHistory]=useState<Run[]>([]);
  const [chats,setChats]=useState<Run[]>([]);
  const [catalog,setCatalog]=useState<ModelCatalog>();
  const [catalogFailed,setCatalogFailed]=useState(false);
  const [catalogVersion,setCatalogVersion]=useState(0);
  const [model,setModel]=useState(()=>localStorage.getItem("model:"+user.id)||"");
  const selection=getSelection(catalog,model);
  const backupsDialog=useRef<HTMLDialogElement>(null);
  const [chosen,setChosen]=useState<string[]>([]);
  const options=(catalog?.providers??[]).flatMap(p=>p.models.filter(m=>m.available&&m.id!==model&&m.id!=="demo"&&["free","quota","local"].includes(m.tier)).map(m=>({...m,provider:p.label})));
  const backups=chosen.filter(id=>options.some(m=>m.id===id));
  const reloadModels=useCallback(()=>setCatalogVersion(n=>n+1),[]);
  const chooseModel=useCallback((id:string)=>{
    setModel(id);
    localStorage.setItem("model:"+user.id,id);
  },[user.id]);
  useEffect(()=>{
    let active=true;
    setCatalog(undefined);
    setCatalogFailed(false);
    void api<ModelCatalog>("/model-catalog").then(data=>{
      if(!active)return;
      setCatalog(data);
      setModel(old=>old||data.default);
    }).catch(()=>{if(active)setCatalogFailed(true);});
    return ()=>{active=false;};
  },[catalogVersion]);
  useEffect(()=>{
    if(!current) return;
    let active=true;
    void api<Run[]>("/chats/"+current).then(turns=>{if(active)setHistory(turns);})
      .catch(()=>{if(active)setError("Could not load earlier messages.");});
    return ()=>{active=false;};
  },[current]);
  const [snapshot,setSnapshot]=useState<Snapshot>();
  const [prompt,setPrompt]=useState("");
  const [error,setError]=useState("");
  const [busy,setBusy]=useState(false);
  const [frequency,setFrequency]=useState("cron");

  const refresh = useCallback(async ()=>{
    const [newRuns, newApprovals, newChats] = await Promise.all([api<Run[]>("/runs"),api<Approval[]>("/approvals"),api<Run[]>("/chats")]);
    setChats(newChats);
    setRuns(newRuns);
    setApprovals(newApprovals);
  },[]);

  const refreshView = useCallback(async ()=>{
    switch(view) {
      case "memories": setMemories(await api<Memory[]>("/memories")); break;
      case "artifacts": setArtifacts(await api<Artifact[]>("/artifacts")); break;
      case "apps": setApps(await api<Connection[]>("/apps")); break;
      case "schedules": {
        const [jobs,tools] = await Promise.all([api<Schedule[]>("/schedules"),api<Record<string,string>>("/background-tools")]);
        setSchedules(jobs);
        setScope(tools);
      }
    }
  },[view]);

  useEffect(()=>{
    const report=(error:Error)=>setError(error.message);
    void refresh().catch(report);
    const handle=window.setInterval(()=>void refresh().catch(report),4500);
    return ()=>window.clearInterval(handle);
  },[refresh]);

  useEffect(()=>{void refreshView().catch((error:Error)=>setError(error.message));},[refreshView]);

  useEffect(()=>{
    if (!current) return;
    let active=true;
    let finished=false;
    let stream:EventSource|undefined;
    function receive(item:Snapshot) {
      if (!active) return;
      setSnapshot(item);
      if (done.has(item.run.state)) {
        finished=true;
        stream?.close();
        void refresh().catch(()=>{});
      }
    }
    void api<Snapshot>("/runs/"+current).then(item=>{
      if (!active) return;
      receive(item);
      if (finished) return;
      stream=new EventSource("/api/runs/"+current+"/stream");
      stream.onmessage=(event)=>receive(JSON.parse(event.data));
      stream.onerror=()=>{if(active && !finished) void api<Snapshot>("/runs/"+current).then(receive).catch((e:Error)=>setError(e.message));};
    }).catch((error:Error)=>{if(active)setError(error.message);});
    return ()=>{active=false; stream?.close();};
  },[current,refresh]);

  function go(next:View) {setView(next);setMobile(false);setError("");}
  function selectRun(id:string) {if(id!==current){setSnapshot(undefined);setHistory([]);}setCurrent(id);go("agent");}
  async function act(action:()=>Promise<void>) {
    setBusy(true);
    setError("");
    try {await action();} catch (error) {setError((error as Error).message);} finally {setBusy(false);}
  }
  async function submit(event:FormEvent) {
    event.preventDefault();
    if (!prompt.trim() || busy || blocked) return;
    await act(async ()=>{
      const run=await api<{id:string}>("/runs","POST",{prompt,model,engineering,backups:engineering?[]:backups,use_memory:engineering?false:useMemory,parent_id:engineering?null:current||null},crypto.randomUUID());
      setPrompt("");
      selectRun(run.id);
      if(displayed)setHistory([...history,displayed]);
      await refresh();
    });
  }
  function control(operation:string,answer?:string) {
    void act(async()=>{
      const next=await api<{id:string}>("/runs/"+current+"/control","POST",{operation,answer});
      if(next.id!==current) selectRun(next.id);
      await refresh();
    });
  }
  const waiting=approvals.filter(a=>a.state==="pending");
  const selectedApproval=waiting.find(a=>a.run_id===current);
  const activeRuns=runs.filter(run=>!done.has(run.state));
  async function approve(item:Approval, approve:boolean) {
    await act(async ()=>{await api("/approvals/"+item.id,"POST",{approve});await refresh();});
  }
  function approvalCard(item:Approval) {
    return <article className="review" key={item.id}>
      <div className="row"><IconShieldCheck size={21}/><strong>{item.action.tool==="sample.outbox"?"Review fictional outbox entry":"Review connected action"}</strong></div>
      <p>{item.action.tool==="sample.outbox"?"Approval saves a sample entry to Artifacts. No email will be delivered.":item.action.tool==="GMAIL_SEND_EMAIL"?"Approval sends the email using the connected account and parameters shown below.":"Approval runs the exact connected action and parameters shown below. It may change data on the registered server."}</p>
      <dl><dt>Tool</dt><dd>{item.action.tool}</dd>{item.action.account && <><dt>Account</dt><dd>{item.action.account}</dd></>}</dl>
      <pre>{JSON.stringify(item.action.arguments,null,2)}</pre>
      <div className="row"><button className="primary" disabled={busy} onClick={()=>void approve(item,true)}>Approve action</button><button className="secondary" disabled={busy} onClick={()=>void approve(item,false)}>Deny</button></div>
    </article>;
  }
  const examples = [
    {name:"Save inbox digest", text:"Read the sample inbox and save a brief.", icon:IconMessage},
    {name:"Recall preferences", text:"Find preferences saved in Memory.", icon:IconBrain},
    {name:"Simulate sending: Thanks for the update.", text:"Review a fictional outgoing message.", icon:IconShieldCheck},
  ];
  const displayed = snapshot?.run;
  const runtime=displayed?.runtime;
  const searchSources = snapshot?.events.flatMap(event =>
    event.kind === "search_sources" ? event.detail.sources ?? [] : []
  ) ?? [];
  const blocked=!selection || (!!current && (!displayed || !done.has(displayed.state)));
  useEffect(()=>{
    const el=document.querySelector(".transcript");
    if(el)el.scrollTop=el.scrollHeight;
  },[displayed?.draft,displayed?.result,displayed?.id,history,view]);
  return <div className="workspace">
    <aside className={"sidebar "+(mobile?"open":"")} aria-label="Workspace navigation">
      <div className="brand"><Mark small/> Relay</div>
      <button className="new-run" onClick={()=>{setCurrent(undefined);setSnapshot(undefined);setPrompt("");go("agent");}}><IconPlus size={19}/> New chat</button>
      <nav>{links.map(([key,title,Icon], index)=><div key={key}>{[0,5].includes(index) && <div className="nav-group">{index===0?"Workspace":"Manage"}</div>}<button className={view===key?"active":""} aria-current={view===key?"page":undefined} onClick={()=>go(key)}><Icon size={19} stroke={1.7}/>{title}{key==="approvals"&&waiting.length>0&&<span className="count">{waiting.length}</span>}</button></div>)}</nav>
      <div className="account"><div className="avatar">{user.email[0].toUpperCase()}</div><span title={user.email}>{user.email}</span><button className="icon-button" aria-label="Sign out" disabled={busy} onClick={()=>void act(async()=>{await api("/auth/logout","POST");await reload();})}><IconLogout size={17}/></button></div>
    </aside>
    <div className="surface">
      <header className="topbar"><div className="row"><button className="icon-button mobile-toggle" aria-label="Toggle navigation" aria-expanded={mobile} onClick={()=>setMobile(!mobile)}><IconLayoutSidebarLeftCollapse size={22}/></button><span className="breadcrumb">Workspace</span><IconChevronRight className="breadcrumb" size={14}/><strong>{links.find(l=>l[0]===view)?.[1]}</strong></div><span className="mode"><IconCircleDot size={14}/>{user.mode==="demo"?"Demo adapter":"Live model mode"}</span></header>
      {error && <div className="error banner" role="alert">{error}<button className="icon-button" aria-label="Dismiss" onClick={()=>setError("")}><IconX size={17}/></button></div>}
      {view==="agent" && <div className="agent-layout">
        <main className={"agent "+(current?"has-run":"")}>
          {!current ? <div className="welcome"><Mark/><h1>What should Relay work on?</h1><p>Give your agent a task and follow its activity here.</p></div> : displayed ? <div className="transcript">
            {history.map(turn=><div key={turn.id}>
              <div className="request" dir="auto">{turn.prompt}</div>
              <div className="response"><Mark small/><div className="response-body">
                <strong>Relay</strong> <small className="muted">{turn.model}</small>
                <p dir="auto">{turn.result||turn.error||label(turn.state)}</p>
              </div></div>
            </div>)}
            <div className="request" dir="auto">{displayed.prompt}</div>
            <div className="response"><Mark small/><div className="response-body"><div className="row run-title"><strong>Relay</strong><small className="muted">{displayed.model}</small><State value={displayed.state}/></div>
              {snapshot?.events.filter(e=>e.kind==="model_switched").map(e=><small className="switch-log" key={e.id}>Switched to {String(e.detail.model)} · {String(e.detail.reason)}</small>)}
              {(displayed.result||displayed.draft) && <p dir="auto">{displayed.result||displayed.draft}</p>}{displayed.error && <p className="error">{displayed.error}</p>}
              {displayed.state==="denied"&&<p>The requested action was denied.</p>}
              {displayed.state==="cancelled"&&<p>The run was cancelled.</p>}
              {!done.has(displayed.state)&&["running","queued"].includes(displayed.state)&&!displayed.draft&&<p className="muted">{label(runtime?.phase||displayed.state)}...</p>}
              {searchSources.length>0 && <details>
                <summary>Sources · {searchSources.length}</summary>
                {searchSources.map(source=><p key={source.url} dir="auto"><a target="_blank" rel="noopener noreferrer" href={source.url}>{source.id&&"["+source.id+"] "}{source.title}{source.published&&" · "+source.published}</a></p>)}
              </details>}
              {runtime?.artifacts.some(f=>f.title==="PLAN.md")&&runtime.artifacts.some(f=>f.title==="results.json")&&<a href={"/api/runs/"+current+"/project.zip"}>Download project ZIP</a>}
              {runtime?.artifacts.map(file=><FileLink key={file.id} file={file}/>)}
              {selectedApproval && approvalCard(selectedApproval)}
              {displayed.state==="waiting_user"&&<form className="reply" onSubmit={e=>{
                e.preventDefault();control("resume",String(new FormData(e.currentTarget).get("answer")));
              }}>
                <label dir="auto">{runtime?.question}<input required name="answer" dir="auto" maxLength={4000}/></label>
                <button className="primary" disabled={busy}>Continue</button>
              </form>}
              <div className="run-controls">
              {runtime?.can_pause&&<button className="secondary" disabled={busy} onClick={()=>control("pause")}>Pause</button>}
              {displayed.state==="paused"&&<button className="primary" disabled={busy} onClick={()=>control("resume")}>Resume</button>}
              {runtime?.can_branch&&<button className="secondary" disabled={busy} onClick={()=>control("fork")}>Fork</button>}
              {runtime?.can_branch&&["failed","timed_out","partially_completed"].includes(displayed.state)&&<button className="secondary" disabled={busy} onClick={()=>control("retry")}>Retry</button>}
              {!done.has(displayed.state)&&<button className="secondary" disabled={busy} onClick={()=>void act(async()=>{await api("/runs/"+current+"/cancel","POST");await refresh();})}>Stop</button>}</div>
            </div></div>
          </div> : <p className="muted" role="status">Loading run…</p>}
          <dialog className="backups" ref={backupsDialog} aria-label="Auto switch">
            <div className="row"><strong>Auto switch · {backups.length}/12</strong>
              <button className="secondary" onClick={()=>backupsDialog.current?.close()}>Done</button></div>
            <p>Choose backups in order for this session. If a limit interrupts the answer, Relay shares the task, chat context, memories, tool results and answer tail with the next provider. Quota models may incur charges on paid accounts.</p>
            <div className="run-controls"><button className="secondary" onClick={()=>setChosen(options.filter(m=>m.tier!=="quota").slice(0,12).map(m=>m.id))}>Free & local</button>
              <button className="secondary" onClick={()=>setChosen([])}>Off</button></div>
            {!options.length&&<p>No eligible backup models available.</p>}
            <div className="backup-list">{options.map(m=><label key={m.id}>
              <input type="checkbox" checked={backups.includes(m.id)} disabled={!backups.includes(m.id)&&backups.length>=12}
                onChange={e=>setChosen(e.target.checked?[...backups,m.id]:backups.filter(id=>id!==m.id))}/>
              <span>{m.label}<small>{m.provider} · {m.tier}</small></span>
              {backups.includes(m.id)&&<strong>#{backups.indexOf(m.id)+1}</strong>}
            </label>)}</div>
          </dialog>
          <form className="composer" onSubmit={submit}>
            <textarea dir="auto" onKeyDown={e=>{if(e.key==="Enter"&&!e.shiftKey&&!e.nativeEvent.isComposing){e.preventDefault();e.currentTarget.form?.requestSubmit();}}} aria-label="Task for Relay" placeholder="Ask Relay to work on something…" value={prompt} onChange={e=>setPrompt(e.target.value)} maxLength={6000}/>
            <div className="composer-foot">
              <ModelPicker catalog={catalog} model={model} failed={catalogFailed}
                onRefresh={reloadModels} onSelect={chooseModel}/>
              {model!=="demo"&&<button type="button" className={"switch-model "+(backups.length?"enabled":"")} onClick={()=>backupsDialog.current?.showModal()}>Auto switch · {backups.length||"Off"}</button>}
              <div className="composer-actions">
                {user.engineering&&<label className="memory-toggle" title="New isolated Python service project with tests and benchmark. Uses the selected model and configured run budget."><input type="checkbox" checked={engineering} onChange={e=>setEngineering(e.target.checked)}/>Python project</label>}
                <label className="memory-toggle" title="Use saved memories for this turn"><input type="checkbox" checked={useMemory} onChange={e=>setUseMemory(e.target.checked)}/>Memory</label>
                {selection&&model!=="demo"&&<Limits key={model} model={model} provider={selection.provider} user={user.id} turn={displayed}/>}
                <button aria-label="Submit task" className="submit" disabled={!prompt.trim()||busy||blocked}><IconArrowUp size={22}/></button>
              </div>
            </div>
          </form>
          {!current && user.mode==="demo" && <div className="examples"><h2>Try a sample task</h2>{examples.map(({name,text,icon:Icon})=><button key={name} onClick={()=>setPrompt(name)}><span className="example-icon"><Icon size={19}/></span><span><strong>{name.startsWith("Simulate")?"Review a sample send":name}</strong><small>{text}</small></span><IconArrowRight className="example-arrow" size={17}/></button>)}</div>}
        </main>
        <aside className="activity-panel" aria-label="Run activity">
          <h2><IconActivity size={18}/> Run activity</h2>
          {runtime&&<section className="run-plan">
            <div><strong>{label(runtime.phase)}</strong><small>Checkpoint {runtime.version}</small></div>
            {runtime.tasks.length>0&&<><progress aria-label="Plan progress" max={runtime.tasks.length} value={runtime.tasks.filter(t=>t.status==="completed").length}/>
              <ol>{runtime.tasks.map(task=><li key={task.id}><span dir="auto">{task.objective}</span><small>{label(task.status)}{task.depends_on.length>0&&" · after "+task.depends_on.map(i=>i+1).join(", ")}</small></li>)}</ol></>}
            {!!runtime.skills.length&&<small>Skills · {runtime.skills.join(", ")}</small>}
            {!!runtime.discoveries.length&&<details><summary>Discovered tools · {runtime.discoveries.length}</summary>{runtime.discoveries.map(tool=><small key={tool}>{tool}</small>)}</details>}
          </section>}
          {snapshot?.events.length ? <Timeline key={snapshot.run.id} snapshot={snapshot}/> : <div className="activity-empty"><IconTerminal2 size={23}/><strong>No run selected</strong><p>Plans, tool actions, and approvals appear here as work progresses.</p></div>}
          <div className="recent"><h2>Recent chats</h2>{runs.length===0?<p className="muted">Your chats will appear here.</p>:chats.slice(0,5).map(run=><button key={run.id} onClick={()=>selectRun(run.id)}><span>{run.prompt}</span><IconChevronRight size={15}/></button>)}</div>
        </aside>
      </div>}
      {view==="runs" && <Panel title="Chats" description="Open a conversation to continue where you left off.">
        {!chats.length&&<Empty>No chats yet.</Empty>}
        {chats.map(run=><button className="record record-button" key={run.id} onClick={()=>selectRun(run.id)}><span><strong>{run.prompt}</strong><small>{label(run.origin)} · {when(run.created)}</small></span><State value={run.state}/><IconChevronRight size={16}/></button>)}
      </Panel>}
      {view==="notifications" && <Panel title="Notifications" description="Run results, failures, and actions that need your attention.">
        {!runs.filter(r=>done.has(r.state)||r.state==="waiting_approval").length&&<Empty>No notifications yet.</Empty>}
        {runs.filter(r=>done.has(r.state)||r.state==="waiting_approval").map(run=><button className="record record-button" key={run.id} onClick={()=>selectRun(run.id)}><span><strong>{run.prompt}</strong><small>{run.error||label(run.origin)}</small></span><State value={run.state}/><IconChevronRight size={16}/></button>)}
      </Panel>}
      {view==="approvals" && <Panel title="Approvals" description="Review the exact parameters before authorizing a sensitive action.">{!waiting.length&&<Empty>No pending approvals.</Empty>}{waiting.map(approvalCard)}</Panel>}
      {view==="memories" && <Panel title="Memory" description="Save preferences, past outcomes, or workflows for future runs.">
        <form className="inline-form" onSubmit={event=>{event.preventDefault();const form=event.currentTarget;const body=new FormData(form);void act(async()=>{await api("/memories","POST",{text:body.get("text"),kind:body.get("kind")});form.reset();await refreshView();});}}>
          <label>Memory<input name="text" required maxLength={2000} placeholder="I prefer meeting notes with action items."/></label>
          <label>Type<select name="kind"><option value="semantic">Preference or fact</option><option value="episodic">Past outcome</option><option value="procedural">Workflow</option></select></label>
          <button className="primary" disabled={busy}>Save memory</button>
        </form>
        {!memories.length&&<Empty>No saved memories.</Empty>}{memories.map(item=><article className="record" key={item.id}>{editId===item.id?<form className="reply" onSubmit={e=>{
          e.preventDefault();
          const text=String(new FormData(e.currentTarget).get("text"));
          void act(async()=>{await api("/memories/"+item.id,"PUT",{kind:item.kind,text,
            days:item.expires?Math.max(1,Math.ceil((item.expires-Date.now()/1000)/86400)):null});
            setEditId("");await refreshView();});
        }}><input name="text" aria-label="Memory text" dir="auto" defaultValue={item.text} required maxLength={2000}/>
          <button className="primary" disabled={busy}>Save</button>
          <button type="button" className="secondary" onClick={()=>setEditId("")}>Cancel</button></form>:
          <><span><strong>{item.text}</strong><small>{label(item.kind)} · {when(item.created)}</small></span><button className="secondary" onClick={()=>setEditId(item.id)}>Edit</button></>}
          <button className="secondary" disabled={busy} onClick={()=>void act(async()=>{await api("/memories/"+item.id,"DELETE");await refreshView();})}>Delete</button></article>)}
      </Panel>}
      {view==="schedules" && <Panel title="Schedules" description="Run an approved set of tools on a schedule, even after you close Relay.">
        <form className="schedule-form" onSubmit={event=>{event.preventDefault();const form=event.currentTarget;const body=new FormData(form);void act(async()=>{await api("/schedules","POST",{prompt:body.get("prompt"),scope:body.getAll("scope"),...(frequency==="cron"?{cron:body.get("when")}:{delay_seconds:Number(body.get("when"))})});form.reset();setFrequency("cron");await refreshView();});}}>
          <label>Task<input name="prompt" maxLength={6000} required placeholder="Save inbox digest"/></label>
          <div className="inline-form"><label>Timing<select value={frequency} onChange={e=>setFrequency(e.target.value)}><option value="cron">Recurring (UTC)</option><option value="delay">One time</option></select></label><label>{frequency==="cron"?"UTC cron expression":"Delay in seconds"}<input name="when" key={frequency} required type={frequency==="cron"?"text":"number"} min={1} placeholder={frequency==="cron"?"0 8 * * *":"60"}/></label></div>
          <fieldset><legend>Authorized tools</legend><div className="tool-scope">{Object.entries(scope).map(([tool,description])=><label key={tool}><input type="checkbox" name="scope" value={tool}/>{description}</label>)}</div></fieldset>
          <button className="primary" disabled={busy}>Create schedule</button>
        </form>
        {!schedules.length&&<Empty>No schedules yet.</Empty>}{schedules.map(item=><article className="record" key={item.id}><span><strong>{item.prompt}</strong><small>{item.enabled ? (item.cron?item.cron+" UTC · ":"")+"Next "+when(item.next_at):"One-time schedule dispatched"}</small></span><button className="secondary" disabled={busy} onClick={()=>void act(async()=>{await api("/schedules/"+item.id,"DELETE");await refreshView();})}>Remove</button></article>)}
      </Panel>}
      {view==="apps" && <Panel title="Connected apps" description="Grant Relay access to a supported app through verified Composio sign-in.">
        {apps.map(item=><article key={item.name} className="record"><IconPlug size={20}/><span><strong>{appNames[item.name]||item.name}</strong><small>{item.linked?"Linked":item.enabled?"Ready to connect":"Requires deployment configuration"}</small></span>{item.linked?<button className="secondary" disabled={busy} onClick={()=>{if(confirm("Revoke this app’s access?"))void act(async()=>{await api("/apps/"+item.name,"DELETE");await refreshView();});}}>Disconnect</button>:<button className="secondary" disabled={!item.enabled||busy} onClick={()=>void act(async()=>{const result=await api<{url:string}>("/apps/"+item.name+"/link","POST");location.assign(result.url);})}>Connect</button>}</article>)}
      </Panel>}
      {view==="artifacts" && <Panel title="Artifacts" description="Open or download files saved by your runs.">
        {!artifacts.length&&<Empty>No artifacts yet.</Empty>}{artifacts.map(item=><details className="artifact" key={item.id}><summary>{item.title}<small>{when(item.created)}</small></summary><pre>{item.text}</pre><FileLink file={item}/></details>)}
      </Panel>}
      {view==="settings" && <Panel title="Settings" description={user.email}>
        <div className="usage"><div><span>Run history</span><strong>{runs.length}</strong></div><div><span>Model tokens</span><strong>{runs.reduce((sum, run)=>sum+run.tokens,0).toLocaleString()}</strong></div><div><span>Estimated model cost</span><strong>${runs.reduce((sum,run)=>sum+run.cost,0).toFixed(3)}</strong></div></div>
        <p className="muted hint">Usage covers up to the 100 most recent runs.</p>
        <div className="record"><span><strong>Active runs</strong><small>{activeRuns.length} queued, running, or awaiting approval</small></span><IconClock size={19}/></div>
        <div className="record"><span><strong>Workspace export</strong><small>Download your account and workspace records.</small></span><button className="secondary" disabled={busy} onClick={()=>void act(async()=>download("relay-export.json",JSON.stringify(await api("/export"),null,2),"application/json"))}>Export data</button></div>
        <div className="record"><span><strong>Delete workspace</strong><small>Permanently removes your workspace data. Disconnect apps first.</small></span><button className="secondary danger" disabled={busy} onClick={()=>{if(confirm("Permanently delete your workspace and all of its records?"))void act(async()=>{await api("/me","DELETE");await reload();});}}>Delete workspace</button></div>
      </Panel>}
    </div>
  </div>;
}

function FileLink({file}:{file:FileRef}) {
  return <a className="file-link" href={"/api/artifacts/"+file.id+"/download"} download title={file.sha256}>
    <IconArrowDown size={16}/><span dir="auto">{file.title}</span><small>{file.format.toUpperCase()} · v{file.version}{file.size?" · "+file.size.toLocaleString()+" B":""}</small>
  </a>;
}

function download(filename:string, payload:string, type:string) {
  const url=URL.createObjectURL(new Blob([payload],{type}));
  const link=document.createElement("a");
  link.href=url;
  link.download=filename.replace(/[\\/:*?"<>|]/g,"-");
  link.click();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
}

function App() {
  const [user,setUser]=useState<User|null>();
  const [error,setError]=useState("");
  const reload=useCallback(async()=>{
    setError("");
    try {setUser(await api<User>("/me"));}
    catch (err) {if(err instanceof ApiError && err.status===401)setUser(null);else setError((err as Error).message);}
  },[]);
  useEffect(()=>{void reload();},[reload]);
  if(error)return <main className="startup"><Mark/><h1>Relay is unavailable</h1><p role="alert">{error}</p><button className="primary" onClick={()=>void reload()}>Try again</button></main>;
  if(user===undefined)return <main className="startup" role="status"><Mark/>Loading Relay…</main>;
  return user?<Workspace user={user} reload={reload}/>:<SignIn signedIn={reload}/>;
}

createRoot(document.getElementById("root")!).render(<App/>);


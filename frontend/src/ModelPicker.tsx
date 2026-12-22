import {memo, useRef, useState} from "react";
import {IconCheck, IconChevronDown, IconExternalLink, IconLock, IconRefresh, IconSearch, IconX} from "@tabler/icons-react";

const tierNames = {free:"Free", quota:"Free quota", trial:"Trial credit", paid:"Paid", unknown:"Check price", local:"Local"};
type Model = {id:string; label:string; tier:keyof typeof tierNames; available:boolean};
export type Provider = {
  id:string; label:string; url:string; key_env:string;
  configured:boolean; status:string; note:string; models:Model[];
};
export type ModelCatalog = {default:string; providers:Provider[]};

type PickerProps = {
  catalog?:ModelCatalog;
  failed:boolean;
  model:string;
  onSelect:(id:string)=>void;
  onRefresh:()=>void;
};

export function getSelection(catalog:ModelCatalog|undefined, id:string) {
  const provider = catalog?.providers.find(p=>p.models.some(m=>m.id===id));
  const model = provider?.models.find(m=>m.id===id);
  return model?.available && provider ? {model,provider} : undefined;
}

export const ModelPicker = memo(function ModelPicker({catalog,failed,model,onSelect,onRefresh}:PickerProps) {
  const dialog = useRef<HTMLDialogElement>(null);
  const results = useRef<HTMLDivElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const [query,setQuery] = useState("");
  const [free,setFree] = useState(false);
  const [available,setAvailable] = useState(false);
  const [providerId,setProviderId] = useState("");
  const selection = getSelection(catalog,model);
  const terms = query.trim().toLowerCase().split(/\s+/);
  const providers = catalog?.providers ?? [];
  const groups = providers.filter(p=>!providerId || p.id===providerId).map(provider=>{
    const models = provider.models.filter(m=>{
      if (available && !m.available) return false;
      if (free && !["free","quota","local","trial"].includes(m.tier)) return false;
      const text = [provider.label,m.label,m.id].join(" ").toLowerCase();
      return terms.every(term=>text.includes(term));
    });
    return {...provider,models};
  }).filter(p=>p.models.length || (!available && !free && !query.trim()));
  const count = groups.reduce((total,p)=>total+p.models.length,0);
  const loading = !catalog && !failed;
  const title = selection?.model.label ?? (failed?"Retry model list":loading?"Loading models…":"Choose a model");
  const subtitle = selection ? selection.provider.label+" · "+tierNames[selection.model.tier]
    : catalog && model ? "Previous model unavailable" : "";
  function scrollToStart() {
    if(results.current)results.current.scrollTop=0;
  }

  return <>
    <button type="button" className="model-trigger" aria-haspopup="dialog" aria-label={["Model",title,subtitle].filter(Boolean).join(" · ")} title={[title,subtitle].filter(Boolean).join(" · ")}
      disabled={loading} onClick={()=>{
        if(failed) {onRefresh();return;}
        dialog.current?.showModal();
        search.current?.focus();
      }}>
      <span><strong>{title}</strong>{subtitle&&<small>{subtitle}</small>}</span>
      {failed?<IconRefresh size={16}/>:<IconChevronDown size={16}/>}
    </button>
    <dialog className="model-picker" aria-labelledby="picker-title" ref={dialog}
      onClick={e=>{if(e.target===e.currentTarget)dialog.current?.close();}}>
      <div className="picker-inner">
        <header>
          <h2 id="picker-title">Choose a model</h2>
          <button className="icon-button" type="button" aria-label="Refresh model list" title="Refresh models"
            disabled={loading} onClick={onRefresh}><IconRefresh size={17}/></button>
          <button className="icon-button" type="button" aria-label="Close model list" onClick={()=>dialog.current?.close()}><IconX size={19}/></button>
        </header>
        <div className="picker-controls">
          <div className="picker-search">
            <IconSearch size={17}/>
            <input type="search" aria-label="Search models and providers" ref={search}
              placeholder="Search models or providers" value={query}
              onChange={e=>{setQuery(e.target.value);scrollToStart();}}
              onKeyDown={e=>{if(e.key==="Enter")e.preventDefault();}}/>
          </div>
          <select aria-label="Provider" value={providerId} onChange={e=>{setProviderId(e.target.value);scrollToStart();}}>
            <option value="">All providers</option>
            {providers.map(p=><option key={p.id} value={p.id}>{p.label}</option>)}
          </select>
          <div className="picker-filters">
            <button type="button" aria-pressed={free} onClick={()=>{setFree(!free);scrollToStart();}}>Free options</button>
            <button type="button" aria-pressed={available} onClick={()=>{setAvailable(!available);scrollToStart();}}>Available</button>
            <small role="status">{loading?"Loading…":count+" "+(count===1?"model":"models")}</small>
          </div>
        </div>
        <div className="picker-results" ref={results}>
          {failed&&<p className="error" role="alert">Could not load models. Refresh to try again.</p>}
          {!loading&&!failed&&!groups.length&&<p className="muted">No matching models. Try another search or remove a filter.</p>}
          {groups.map(p=><section key={p.id} aria-label={p.label}>
            <div className="picker-heading">
              <strong>{p.label}</strong>
              <small>{p.status}</small>
              {p.url.startsWith("https://")&&<a target="_blank" rel="noopener noreferrer" href={p.url}>
                {p.configured?"Provider":"Set up"}<IconExternalLink size={13}/>
              </a>}
            </div>
            {!p.configured&&p.key_env&&<p>Set <code>{p.key_env}</code> in the server’s .env file and restart Relay.</p>}
            {p.note&&<p>{p.note}</p>}
            {p.models.map(m=><button key={m.id} className="picker-choice" title={m.id}
              type="button" disabled={!m.available} aria-pressed={m.available&&model===m.id}
              onClick={()=>{onSelect(m.id);dialog.current?.close();}}>
              <span>{m.label}</span>
              <span className={"picker-tier tier-"+m.tier}>{tierNames[m.tier]}</span>
              {!m.available?<IconLock size={15} aria-label="Unavailable"/>:model===m.id?<IconCheck size={16}/>:null}
            </button>)}
          </section>)}
        </div>
        <footer>The selected provider receives chat context. Free quotas can expire, and paid accounts may incur charges.</footer>
      </div>
    </dialog>
  </>;
});

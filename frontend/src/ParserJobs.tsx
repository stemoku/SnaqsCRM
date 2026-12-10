import {useEffect, useState} from "react";
import {ParserSchedules} from "./ParserSchedules";
import {VerificationResults, type VerificationFinding} from "./VerificationResults";
import type {Bar} from "./main";

type Job = {id:number,kind:"info"|"link"|"verify",status:string,link_job_id:number|null,recheck_of:number|null,created_at:string,error:string|null};
const states:Record<string,string> = {
  queued:"Запускается", running:"Выполняется", cancelling:"Останавливается",
  succeeded:"Завершена", failed:"Ошибка", cancelled:"Прервана"
};
const activeStatuses = new Set(["queued", "running", "cancelling"]);
const titles={info:"Сбор карточек",link:"Сбор ссылок",verify:"Актуализация баров"};
const endpoint = "/api/parser/jobs";

type RequestFn = (path:string,init?:RequestInit)=>Promise<Response>;
type LogPage = {job:Job,text:string,truncated:boolean,counts?:Record<string,number>,findings?:VerificationFinding[],
  failed_links?:number,failed_links_error?:string,has_error_screenshot:boolean,error_screenshots?:string[]};
type JobAction = "cancel"|"resume"|"retry-unprocessed";

function CancelJobButton({job,busy,cancel}:{job:Job,busy:boolean,cancel:()=>void}){
  if(job.status!=="queued" && job.status!=="running") return null;
  return <button type="button" disabled={busy} onClick={()=>{
    if(window.confirm("Прервать задачу № "+job.id+"?")) cancel();
  }}>{job.status==="queued"?"Отменить запуск":"Прервать"}</button>;
}

function JobLog({id,request,back,open,openBar,catalogRevision}:{
  id:number,request:RequestFn,back:()=>void,open:(id:number)=>void,openBar:(bar:Bar)=>void,catalogRevision:number,
}){
  const [log,setLog]=useState<LogPage|null>(null);
  const [failed,setFailed]=useState(false);
  const [revision,setRevision]=useState(0);
  const [acting,setActing]=useState(false);
  const [actionError,setActionError]=useState("");
  useEffect(()=>{
    if(acting) return;
    const controller=new AbortController();
    let timer:number;
    async function refresh(){
      let again=true;
      try{
        const response=await request(endpoint+"/"+id+"/log",{signal:controller.signal,cache:"no-store"});
        if(!response.ok) throw new Error();
        const data:LogPage=await response.json();
        if(controller.signal.aborted) return;
        setLog(data);
        setFailed(false);
        again=activeStatuses.has(data.job.status);
      }catch{
        if(!controller.signal.aborted) setFailed(true);
      }finally{
        if(again && !controller.signal.aborted) timer=window.setTimeout(refresh,2000);
      }
    }
    refresh();
    return ()=>{controller.abort();window.clearTimeout(timer)};
  },[id,request,revision,acting,catalogRevision]);

  async function changeState(action:JobAction){
    setActing(true);setActionError("");
    const fallback=action==="cancel"?"Не удалось отменить задачу.":action==="resume"
      ?"Не удалось продолжить задачу.":"Не удалось повторить сбор проблемных ссылок.";
    try{
      const response=await request(endpoint+"/"+id+"/"+action,{method:"POST"});
      if(!response.ok){
        const error=await response.json().catch(()=>null);
        setActionError(typeof error?.detail==="string"?error.detail:fallback);
        return;
      }
      const result:{status:Job["status"]}=await response.json();
      setLog(current=>current && {...current,job:{...current.job,status:result.status,
        error:action==="cancel"?current.job.error:null}});
    }catch{
      setActionError(fallback);
    }finally{
      setActing(false);setRevision(n=>n+1);
    }
  }

  const canDownloadScreenshot=log && log.has_error_screenshot &&
    (log.job.status==="failed" || (log.job.kind==="info" && log.job.status==="succeeded"));
  const screenshots=log?.error_screenshots ?? [];
  const screenshotUrl=endpoint+"/"+id+"/error-screenshot";
  return <section><button onClick={back}>К списку задач</button>
    <div className="head job-heading"><h2>Задача № {id}</h2>
      {log && (log.job.status==="failed" || log.job.status==="cancelled"
        ? <button type="button" disabled={acting} onClick={()=>void changeState("resume")}>Продолжить</button>
        : <CancelJobButton job={log.job} busy={acting} cancel={()=>void changeState("cancel")}/>)}
      {log?.job.kind==="info" && log.job.status==="succeeded" && !!log.failed_links &&
        <button type="button" disabled={acting} onClick={()=>void changeState("retry-unprocessed")}>
          Повторить проблемные ссылки ({log.failed_links})
        </button>}
    </div>
    {log && <p role="status">{log.job.recheck_of===null?titles[log.job.kind]:"Перепроверка баров"} · {states[log.job.status]}</p>}
    {actionError && <p role="alert">{actionError}</p>}
    {log?.failed_links_error && <p role="alert">{log.failed_links_error}</p>}
    {log?.job.recheck_of!=null && <button onClick={()=>open(log.job.recheck_of!)}>Исходная задача № {log.job.recheck_of}</button>}
    {log?.job.error && <p>{log.job.error}</p>}
    {log?.counts && <VerificationResults jobId={id} finished={!activeStatuses.has(log.job.status)}
      counts={log.counts} findings={log.findings ?? []} request={request} openJob={open} openBar={openBar}
      refresh={()=>setRevision(n=>n+1)} updateReview={(barId,review)=>setLog(current=>current && ({
        ...current,findings:current.findings?.map(row=>row.bar_id===barId?{...row,...review}:row),
      }))}/>}
    <h3>Журнал выполнения</h3>
    {failed && <p role="alert">Не удалось загрузить журнал. Повторяем запрос…</p>}
    {(log?.text || canDownloadScreenshot) && <div className="selection">
      {log?.text && <a href={endpoint+"/"+id+"/log?download=true"}>Скачать полный журнал</a>}
      {canDownloadScreenshot && <a href={screenshotUrl}>Скачать скриншот ошибки</a>}
      {canDownloadScreenshot && screenshots.length>1 && <details className="job-screenshots">
        <summary>Все скриншоты ({screenshots.length})</summary>
        <ul>{screenshots.map(filename=><li key={filename}>
          <a href={screenshotUrl+"?filename="+encodeURIComponent(filename)}>{filename}</a>
        </li>)}</ul>
      </details>}
    </div>}
    {log?.text ? <>
      {log.truncated && <p>Показаны последние 64 КиБ.</p>}
      <pre className="job-log">{log.text}</pre>
    </> : <p>{log?"Записей в журнале пока нет.":"Загрузка…"}</p>}
  </section>;
}

export function ParserJobs({request,openBar,catalogRevision}:{request:RequestFn,openBar:(bar:Bar)=>void,catalogRevision:number}){
  const [opened,setOpened]=useState<number|null>(null);
  const [jobs,setJobs] = useState<Job[]|null>(null);
  const [kind,setKind] = useState<Job["kind"]>("link");
  const [source,setSource] = useState("");
  const [busy,setBusy] = useState(false);
  const [checking,setChecking] = useState(false);
  const [error,setError] = useState("");
  const [offline,setOffline] = useState(false);

  useEffect(()=>{
    if(opened!==null || busy) return;
    const controller = new AbortController();
    let timer:number;
    async function refresh(){
      try {
        const res = await request(endpoint,{signal:controller.signal,cache:"no-store"});
        if(!res.ok) throw new Error();
        const data:Job[] = await res.json();
        if(!controller.signal.aborted){setJobs(data);setOffline(false);setChecking(false)}
      } catch {
        if(!controller.signal.aborted) setOffline(true);
      } finally {
        if(!controller.signal.aborted) timer=window.setTimeout(refresh,2000);
      }
    }
    refresh();
    return ()=>{controller.abort();window.clearTimeout(timer)};
  },[request,busy,opened]);

  async function submit(path:string,body?:object){
    setBusy(true);setError("");
    try {
      const res=await request(path,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
      if(res.status===409 && path===endpoint){
        setError("Запуск отклонён: в этот момент уже была активная задача.");
      }else if(!res.ok) throw new Error();
    } catch {
      setError("Не удалось выполнить действие. Проверьте состояние задачи.");
    } finally {
      setChecking(true);setBusy(false);
    }
  }
  if(opened!==null) return <JobLog key={opened} id={opened} request={request} back={()=>setOpened(null)}
    open={setOpened} openBar={openBar} catalogRevision={catalogRevision}/>;
  const sources=jobs?.filter(j=>j.kind==="link" && j.status==="succeeded") || [];
  const active = jobs?.find(job=>activeStatuses.has(job.status));
  const canLaunch = jobs!==null && !busy && !checking && !offline && !active
    && (kind !== "info" || sources.some(job=>String(job.id)===source));
  return <section>
    <form className="selection job-actions" onSubmit={event=>{
      event.preventDefault();
      if(canLaunch) submit(endpoint,kind==="info"?{kind,link_job_id:Number(source)}:{kind});
    }}>
      <label>Тип задачи
        <select value={kind} onChange={e=>setKind(e.target.value as Job["kind"])}>
          {(["link","info","verify"] as const).map(type=><option key={type} value={type}>{titles[type]}</option>)}
        </select>
      </label>
      {kind==="info" && <label>Завершённый сбор ссылок
        <select required value={source} onChange={e=>setSource(e.target.value)}>
          <option value="">{jobs && !sources.length?"Нет завершённых сборов":"Выберите задачу"}</option>
          {sources.map(j=><option key={j.id} value={j.id}>№ {j.id}</option>)}
        </select>
      </label>}
      <button type="submit" disabled={!canLaunch}>Запустить</button>
    </form>
    {active && <p role="status">Запуск доступен после завершения задачи № {active.id}.</p>}
    {error && <p role="alert">{error}</p>}
    {offline && <p role="status">Не удалось обновить статусы. Повторяем запрос…</p>}
    <ParserSchedules request={request} titles={titles}/>
    {jobs?.length ? <div className="scroll"><table><thead><tr>
      {["№","Задача","Создана","Статус","Действие"].map(title=><th key={title}>{title}</th>)}
    </tr></thead><tbody>{jobs.map(job=><tr key={job.id}>
      <td><button className="name" aria-label={`Открыть задачу № ${job.id}`} onClick={()=>setOpened(job.id)}>№ {job.id}</button></td><td>{job.kind==="info"?"Сбор карточек по задаче № "+job.link_job_id:job.recheck_of!==null?"Перепроверка по задаче № "+job.recheck_of:titles[job.kind]}</td>
      <td>{new Date(job.created_at).toLocaleString("ru-RU")}</td>
      <td>{states[job.status] || job.status}{job.error && <small>{job.error}</small>}</td>
      <td><CancelJobButton job={job} busy={busy} cancel={()=>void submit(endpoint+"/"+job.id+"/cancel")}/></td>
    </tr>)}</tbody></table></div> : <p>{jobs?"Задач пока нет.":"Загрузка задач…"}</p>}
  </section>;
}

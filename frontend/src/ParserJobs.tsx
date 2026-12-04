import {useEffect, useState} from "react";

type Job = {id:number,kind:"info"|"link",status:string,link_job_id:number|null,created_at:string,error:string|null};
const states:Record<string,string> = {
  queued:"В очереди", running:"Выполняется", cancelling:"Останавливается",
  succeeded:"Завершена", failed:"Ошибка", cancelled:"Прервана"
};
const endpoint = "/api/parser/jobs";

type RequestFn = (path:string,init?:RequestInit)=>Promise<Response>;
type LogPage = {job:Job,text:string,truncated:boolean};

function JobLog({id,request,back}:{id:number,request:RequestFn,back:()=>void}){
  const [log,setLog]=useState<LogPage|null>(null);
  const [failed,setFailed]=useState(false);
  useEffect(()=>{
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
        again=["queued","running","cancelling"].includes(data.job.status);
      }catch{
        if(!controller.signal.aborted) setFailed(true);
      }finally{
        if(again && !controller.signal.aborted) timer=window.setTimeout(refresh,2000);
      }
    }
    refresh();
    return ()=>{controller.abort();window.clearTimeout(timer)};
  },[id,request]);
  return <section><button onClick={back}>К списку задач</button>
    <h2>Задача № {id}</h2>
    {log && <p>{log.job.kind==="link"?"Сбор ссылок":"Сбор карточек"} · {states[log.job.status]}</p>}
    {log?.job.error && <p>{log.job.error}</p>}
    <h3>Журнал выполнения</h3>
    {failed && <p role="alert">Не удалось загрузить журнал. Повторяем запрос…</p>}
    {log?.text ? <>
      <a href={endpoint+"/"+id+"/log?download=true"}>Скачать полный журнал</a>
      {log.truncated && <p>Показаны последние 64 КиБ.</p>}
      <pre className="job-log">{log.text}</pre>
    </> : <p>{log?"Записей в журнале пока нет.":"Загрузка…"}</p>}
  </section>;
}

export function ParserJobs({request}:{request:(path:string,init?:RequestInit)=>Promise<Response>}){
  const [opened,setOpened]=useState<number|null>(null);
  const [jobs,setJobs] = useState<Job[]|null>(null);
  const [source,setSource] = useState("");
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState("");
  const [offline,setOffline] = useState(false);
  const [revision,setRevision] = useState(0);

  useEffect(()=>{
    if(opened!==null) return;
    const controller = new AbortController();
    let timer:number;
    async function refresh(){
      try {
        const res = await request(endpoint,{signal:controller.signal,cache:"no-store"});
        if(!res.ok) throw new Error();
        const data:Job[] = await res.json();
        if(!controller.signal.aborted){setJobs(data);setOffline(false)}
      } catch {
        if(!controller.signal.aborted) setOffline(true);
      } finally {
        if(!controller.signal.aborted) timer=window.setTimeout(refresh,2000);
      }
    }
    refresh();
    return ()=>{controller.abort();window.clearTimeout(timer)};
  },[request,revision,opened]);

  async function submit(path:string,body?:object){
    setBusy(true);setError("");
    try {
      const res=await request(path,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
      if(!res.ok) throw new Error();
    } catch {
      setError("Не удалось выполнить действие. Проверьте состояние задачи.");
    } finally {
      setRevision(n=>n+1);setBusy(false);
    }
  }
  if(opened!==null) return <JobLog key={opened} id={opened} request={request} back={()=>setOpened(null)}/>;
  const sources=jobs?.filter(j=>j.kind==="link" && j.status==="succeeded") || [];
  return <section>
    <div className="selection job-actions">
      <button disabled={busy} onClick={()=>submit(endpoint,{kind:"link"})}>Собрать ссылки</button>
      <label>Завершённый сбор ссылок
        <select value={source} onChange={e=>setSource(e.target.value)}>
          <option value="">Выберите задачу</option>
          {sources.map(j=><option key={j.id} value={j.id}>№ {j.id}</option>)}
        </select>
      </label>
      <button disabled={busy || !source} onClick={()=>submit(endpoint,{kind:"info",link_job_id:Number(source)})}>Собрать карточки</button>
    </div>
    {error && <p role="alert">{error}</p>}
    {offline && <p role="status">Не удалось обновить статусы. Повторяем запрос…</p>}
    {jobs?.length ? <div className="scroll"><table><thead><tr>
      {["№","Задача","Создана","Статус","Действие"].map(title=><th key={title}>{title}</th>)}
    </tr></thead><tbody>{jobs.map(job=><tr key={job.id}>
      <td><button className="name" aria-label={`Открыть задачу № ${job.id}`} onClick={()=>setOpened(job.id)}>№ {job.id}</button></td><td>{job.kind==="link"?"Сбор ссылок":"Сбор карточек по задаче № "+job.link_job_id}</td>
      <td>{new Date(job.created_at).toLocaleString("ru-RU")}</td>
      <td>{states[job.status] || job.status}{job.error && <small>{job.error}</small>}</td>
      <td>{["queued","running"].includes(job.status) && <button disabled={busy} onClick={()=>{
        if(window.confirm("Прервать задачу № "+job.id+"?")) submit(endpoint+"/"+job.id+"/cancel");
      }}>{job.status==="queued"?"Снять с очереди":"Прервать"}</button>}</td>
    </tr>)}</tbody></table></div> : <p>{jobs?"Задач пока нет.":"Загрузка задач…"}</p>}
  </section>;
}
import {useEffect, useState} from "react";
import {ParserSchedules} from "./ParserSchedules";

type Job = {id:number,kind:"info"|"link"|"verify",status:string,link_job_id:number|null,created_at:string,error:string|null};
const states:Record<string,string> = {
  queued:"Запускается", running:"Выполняется", cancelling:"Останавливается",
  succeeded:"Завершена", failed:"Ошибка", cancelled:"Прервана"
};
const activeStatuses = new Set(["queued", "running", "cancelling"]);
const titles={info:"Сбор карточек",link:"Сбор ссылок",verify:"Актуализация баров"};
const endpoint = "/api/parser/jobs";

type RequestFn = (path:string,init?:RequestInit)=>Promise<Response>;
type LogPage = {job:Job,text:string,truncated:boolean,counts?:Record<string,number>,findings?:{bar_id:number,name:string,address:string|null,url:string|null,result:string,reason:string}[]};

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
        again=activeStatuses.has(data.job.status);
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
    {log && <p>{titles[log.job.kind]} · {states[log.job.status]}</p>}
    {log?.job.error && <p>{log.job.error}</p>}
    {log?.counts && <section><h3>Результаты проверки</h3>
      <p>Карточка доступна: {log.counts.found || 0} · Возможно закрыты: {log.counts.candidate || 0} · Не удалось проверить: {log.counts.unknown || 0}</p>
      {!!log.findings?.length && <div className="scroll"><table><thead><tr><th>Бар</th><th>Результат</th><th>Основание для перепроверки</th></tr></thead>
        <tbody>{log.findings.map(row=><tr key={row.bar_id}><td>{row.url?<a href={row.url} target="_blank" rel="noreferrer">{row.name} ↗</a>:row.name}<small>№ {row.bar_id} · {row.address}</small></td>
        <td>{row.result==="candidate"?"Возможно закрыт":"Не удалось проверить"}</td><td>{row.reason}</td></tr>)}</tbody></table></div>}
    </section>}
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
  if(opened!==null) return <JobLog key={opened} id={opened} request={request} back={()=>setOpened(null)}/>;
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
      <td><button className="name" aria-label={`Открыть задачу № ${job.id}`} onClick={()=>setOpened(job.id)}>№ {job.id}</button></td><td>{job.kind==="info"?"Сбор карточек по задаче № "+job.link_job_id:titles[job.kind]}</td>
      <td>{new Date(job.created_at).toLocaleString("ru-RU")}</td>
      <td>{states[job.status] || job.status}{job.error && <small>{job.error}</small>}</td>
      <td>{["queued","running"].includes(job.status) && <button disabled={busy} onClick={()=>{
        if(window.confirm("Прервать задачу № "+job.id+"?")) submit(endpoint+"/"+job.id+"/cancel");
      }}>{job.status==="queued"?"Отменить запуск":"Прервать"}</button>}</td>
    </tr>)}</tbody></table></div> : <p>{jobs?"Задач пока нет.":"Загрузка задач…"}</p>}
  </section>;
}

import {useEffect, useState} from "react";

type Kind = "link" | "info" | "verify";
type Settings = {enabled:boolean,frequency:"weekly"|"monthly",day:number,time:string};
type Schedule = Settings & {kind:Kind,last_slot:string|null,last_result:keyof typeof outcomes|null};
type Request = (path:string,init?:RequestInit)=>Promise<Response>;

const endpoint = "/api/parser/schedules";
const weekdays = ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"];
const outcomes = {
  started:"запуск принят",
  busy:"пропущено, нет свободного воркера или задача уже выполняется",
  no_links:"пропущено, нет завершённого сбора ссылок",
};

function ScheduleForm({initial,title,request}:{initial:Schedule,title:string,request:Request}){
  const [saved,setSaved] = useState(initial);
  const [settings,setSettings] = useState<Settings>({
    enabled:initial.enabled, frequency:initial.frequency, day:initial.day, time:initial.time,
  });
  const [saving,setSaving] = useState(false);
  const [message,setMessage] = useState("");
  const [failed,setFailed] = useState(false);
  const changed = settings.enabled!==saved.enabled || settings.frequency!==saved.frequency
    || settings.day!==saved.day || settings.time!==saved.time;

  function change(values:Partial<Settings>){
    setSettings(current=>({...current,...values}));
    setMessage("");
    setFailed(false);
  }

  async function save(){
    setSaving(true);
    setMessage("");
    setFailed(false);
    try{
      const res = await request(endpoint+"/"+saved.kind,{
        method:"PUT", headers:{"Content-Type":"application/json"}, body:JSON.stringify(settings),
      });
      if(!res.ok) throw new Error();
      setSaved(await res.json());
      setMessage("Расписание сохранено.");
    }catch{
      setFailed(true);
      setMessage("Не удалось сохранить расписание. Повторите попытку.");
    }finally{
      setSaving(false);
    }
  }

  return <form onSubmit={event=>{event.preventDefault();if(changed && !saving) void save();}}>
    <fieldset className="schedule-card" disabled={saving}>
      <legend>{title}</legend>
      <label className="pick">
        <input type="checkbox" checked={settings.enabled} onChange={e=>change({enabled:e.target.checked})}/>
        Включить автозапуск
      </label>
      <label>Повтор
        <select value={settings.frequency} onChange={e=>{
          const frequency=e.target.value as Settings["frequency"];
          change({frequency,day:frequency==="weekly" && settings.day>7 ? 1 : settings.day});
        }}>
          <option value="weekly">Раз в неделю</option>
          <option value="monthly">Раз в месяц</option>
        </select>
      </label>
      <label>{settings.frequency==="weekly"?"День недели":"Число месяца"}
        <select value={settings.day} onChange={e=>change({day:Number(e.target.value)})}>
          {settings.frequency==="weekly"
            ? weekdays.map((label,index)=><option key={label} value={index+1}>{label}</option>)
            : Array.from({length:31},(_,index)=><option key={index+1} value={index+1}>{index+1}</option>)}
        </select>
      </label>
      <label>Время (МСК)
        <input type="time" required value={settings.time} onChange={e=>change({time:e.target.value})}/>
      </label>
      {settings.frequency==="monthly" && settings.day>28 && <small>В коротком месяце запуск будет в последний день.</small>}
      <button type="submit" disabled={!changed || !settings.time}>Сохранить</button>
      {message && <small role={failed?"alert":"status"}>{message}</small>}
      {saved.last_slot && saved.last_result && <small>
        {saved.last_slot.replace("T"," ")} МСК · {outcomes[saved.last_result]}
      </small>}
    </fieldset>
  </form>;
}

export function ParserSchedules({request,titles}:{request:Request,titles:Record<Kind,string>}){
  const [records,setRecords] = useState<Schedule[]|null>(null);
  const [failed,setFailed] = useState(false);
  const [retry,setRetry] = useState(0);

  useEffect(()=>{
    const controller = new AbortController();
    async function load(){
      try{
        const res = await request(endpoint,{signal:controller.signal,cache:"no-store"});
        if(!res.ok) throw new Error();
        const data:Schedule[] = await res.json();
        if(!controller.signal.aborted){setRecords(data);setFailed(false)}
      }catch{
        if(!controller.signal.aborted) setFailed(true);
      }
    }
    void load();
    return ()=>controller.abort();
  },[request,retry]);

  return <details className="schedule-panel">
    <summary>Расписание запуска</summary>
    <p>В назначенное время для запуска нужны свободный воркер и отсутствие такой же активной задачи.</p>
    {failed ? <p role="alert">Не удалось загрузить расписание. <button onClick={()=>setRetry(n=>n+1)}>Повторить</button></p>
      : records ? <div className="schedule-grid">{records.map(record=>
        <ScheduleForm key={record.kind} initial={record} title={titles[record.kind]} request={request}/>)}</div>
      : <p role="status">Загрузка расписания…</p>}
  </details>;
}

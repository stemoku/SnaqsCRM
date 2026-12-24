import { lazy, Suspense, useEffect, useState } from "react";
import type { CSSProperties } from "react";
import { createRoot } from "react-dom/client";
import "./style.css";

import { ParserJobs } from "./ParserJobs";
import { BarStatus, StatusSelect } from "./BarStatus";
import { BulkBarEditor } from "./BulkBarEditor";

function MapLoadError() {
  return <div className="empty">
    <p role="alert">Не удалось загрузить карту.</p>
    <button type="button" onClick={()=>window.location.reload()}>Перезагрузить страницу</button>
  </div>;
}

const BarMap = lazy(() => import("./BarMap").catch(()=>({default:MapLoadError})));

export type Bar = {id:number, created_at:string|null, updated_at:string|null, status:string, note:string, name:string, address:string, metro:string, rating:number|null,
  rating_count:number|null, website:string|null, ypage:string|null, phone:string[], social:string[], opening_hours:Record<string,string>, categories:string[]};
type Result = {matching_ids:number[], items:Bar[], total:number, page_size:number};
function formatTimestamp(value:string|null) {
  if (!value) return "Нет данных";
  const utc = /(?:Z|[+-]\d{2}:\d{2})$/.test(value) ? value : value+"Z";
  return new Date(utc).toLocaleString("ru-RU");
}
const defaults = {q:"", metro:"", category:"", status:"", rating:"0", rating_max:"5", rating_count_min:""};
const days:Record<string,string> = {mon:"Пн",tue:"Вт",wed:"Ср",thu:"Чт",fri:"Пт",sat:"Сб",sun:"Вс"};

function External({url,label}:{url:string|null,label?:string}) {
  if (!url) return <>—</>;
  try {
    const link = new URL(/^[\w+.-]+:/.test(url) ? url : "https://" + url);
    if (["http:", "https:"].includes(link.protocol))
      return <a href={link.href} target="_blank" rel="noreferrer">{label || link.hostname} ↗</a>;
  } catch { /* Keep unrecognized contact values readable. */ }
  return <>{url}</>;
}

async function catalogFetch(path:string, options?:RequestInit):Promise<Response>{
  const response = await fetch(path, options);
  if(response.status === 401) window.location.replace("/login");
  return response;
}

function GroupCheck({ids,selected,onChange,label}:{ids:number[],selected:Set<number>,onChange:(ids:number[],checked:boolean)=>void,label:string}){
  const count = ids.reduce((n,id)=>n+Number(selected.has(id)),0);
  return <label className="pick"><input type="checkbox" disabled={!ids.length} checked={count>0 && count===ids.length}
    ref={el=>{if(el) el.indeterminate=count>0 && count<ids.length}}
    onChange={e=>onChange(ids,e.target.checked)}/>{label}</label>;
}

function Pagination({page,total,onChange}:{page:number,total:number,onChange:(page:number)=>void}){
  const start = Math.max(1, Math.min(page - 2, total - 4));
  const pages = Array.from({length:Math.min(5,total)}, (_,i)=>start+i);
  if(start>1) pages.unshift(1);
  if(pages[pages.length-1]<total) pages.push(total);
  return <nav className="pagination" aria-label="Страницы таблицы">
    <button disabled={page===1} onClick={()=>onChange(page-1)}>Назад</button>
    {pages.map((number,i)=><span key={number}>
      {i>0 && number-pages[i-1]>1 && <span aria-hidden="true">…</span>}
      <button aria-current={number===page?"page":undefined} aria-label={`Страница ${number}`}
        onClick={()=>onChange(number)}>{number}</button>
    </span>)}
    <button disabled={page===total} onClick={()=>onChange(page+1)}>Далее</button>
  </nav>;
}

function App(){
  const [tasks,setTasks] = useState(false);
  const [filters, setFilters] = useState(defaults);
  const [options,setOptions] = useState<{metro:string[],category:string[],status:string[]}>({metro:[],category:[],status:[]});
  const [view,setView] = useState<"table"|"map">("table");
  const [appliedFilters,setAppliedFilters] = useState(defaults);
  const [ratingCountOrder,setRatingCountOrder] = useState<"desc"|"asc"|null>(null);
  const [page,setPage] = useState(1);
  const [result,setResult] = useState<Result|null>(null);
  const [error,setError] = useState("");
  const [retry,setRetry] = useState(0);
  const [detail,setDetail] = useState<Bar|null>(null);
  const [note,setNote] = useState<string>("");
  const noteChanged = detail !== null && note.trim() !== detail.note;
  const [saving,setSaving] = useState(false);
  const [editError,setEditError] = useState("");
  const [selected,setSelected] = useState(new Set<number>());
  const [editingIds,setEditingIds] = useState<number[]|null>(null);
  const [showSelected,setShowSelected] = useState(false);
  const selectedIds = showSelected ? selected : null;
  const [exporting,setExporting] = useState(false);
  const [exportError,setExportError] = useState("");
  function selectBars(ids:number[],checked:boolean){
    setSelected(previous=>{
      const next = new Set(previous);
      for(const id of ids){if(checked) next.add(id); else next.delete(id)}
      return next;
    });
  }
  async function downloadBars(){
    setExporting(true);setExportError("");
    try{
      const res = await catalogFetch("/api/bars/export",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify([...selected])});
      if(!res.ok) throw new Error();
      const url = URL.createObjectURL(await res.blob());
      const link = document.createElement("a");
      link.href=url;
      link.download="bars.xlsx";
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.setTimeout(()=>URL.revokeObjectURL(url),60000);
    }catch{setExportError("Не удалось скачать Excel. Повторите попытку.")}
    finally{setExporting(false)}
  }
  function openBar(bar:Bar):void{
    setNote(bar.note);
    setEditError("");setDetail(bar);
  }
  function closeBar():void{
    if(!saving && (!noteChanged || window.confirm("Закрыть карточку без сохранения пометки?"))) setDetail(null);
  }
  async function editBar(bar:Bar, change:{status:string}|{note:string}|"delete"):Promise<void>{
    if(change === "delete" && !window.confirm(`Удалить «${bar.name}»? Бар исчезнет из каталога. Запись сохранится в базе с пометкой об удалении.`)) return;
    setSaving(true);
    setEditError("");
    try {
      const url = "/api/bars/"+bar.id;
      const res = change === "delete"
        ? await catalogFetch(url,{method:"DELETE"})
        : await catalogFetch(url+("note" in change ? "/note" : "/status"),{
            method:"PATCH",headers:{"Content-Type":"application/json"},body:JSON.stringify(change)
          });
      if(!res.ok) throw new Error();
      if(change==="delete") selectBars([bar.id],false);
      setDetail(null);
      setRetry(n=>n+1);
    }catch{setEditError("Не удалось сохранить изменение. Повторите попытку.")}
    finally{setSaving(false)}
  }
  useEffect(()=>{
    if(tasks) return;
    const controller = new AbortController();
    const read = async (path:string, options?:RequestInit) => {
      const res = await catalogFetch(path,{...options,signal:controller.signal});
      if (!res.ok) throw new Error();
      return res.json();
    };
    setError(""); setResult(null);
    const params = new URLSearchParams({page:String(page)});
    if(view==="map") params.set("map_view","true");
    if(ratingCountOrder) params.set("rating_count_order",ratingCountOrder);
    if(!selectedIds) Object.entries(appliedFilters).forEach(([key,value])=>{if(value) params.set(key,value)});
    const timer = window.setTimeout(async ()=>{
      try{
        const barsRequest = selectedIds
          ? read("/api/bars/selected?"+params, {
              method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify([...selectedIds])
            })
          : read("/api/bars?"+params);
        const [opts,data] = await Promise.all([read("/api/filters"),barsRequest]);
        if (!controller.signal.aborted){setOptions(opts); const last=Math.max(1,Math.ceil(data.total/data.page_size)); if(page>last)setPage(last);else setResult(data)}
      }catch{if(!controller.signal.aborted)setError("Не удалось загрузить каталог.")}
    },150);
    return ()=>{clearTimeout(timer); controller.abort()};
  },[appliedFilters,page,ratingCountOrder,retry,view,selectedIds,tasks]);
  function change(key:keyof typeof defaults,value:string){setFilters(current=>({...current,[key]:value}))}
  useEffect(()=>{
    if(!tasks || !detail || options.status.length) return;
    const controller=new AbortController();
    async function loadStatuses(){
      try{
        const response=await catalogFetch("/api/filters",{signal:controller.signal});
        if(!response.ok) throw new Error();
        const data:typeof options=await response.json();
        if(!controller.signal.aborted) setOptions(data);
      }catch{
        if(!controller.signal.aborted) setEditError("Не удалось загрузить список статусов.");
      }
    }
    void loadStatuses();
    return ()=>controller.abort();
  },[tasks,detail,options.status.length]);
  useEffect(()=>{
    if(!detail)return;
    const dialog=document.querySelector<HTMLDialogElement>("dialog");
    dialog?.showModal();
    return ()=>dialog?.close();
  },[detail]);
  const ratingMiddle = (Number(filters.rating) + Number(filters.rating_max)) / 10;
  const ratingSplit = `calc(${ratingMiddle * 100}% + ${9 - 18 * ratingMiddle}px)`;
  return <><header><div className="wrap brand"><i aria-hidden="true">S</i>Snaqs<button style={{marginLeft:"auto"}} onClick={async()=>{
      try {
        const res=await catalogFetch("/logout",{method:"POST",headers:{"X-Snaqs-Action":"logout"}});
        if(!res.ok) throw new Error();
        window.location.replace("/login");
      } catch {setError("Не удалось выйти. Повторите попытку.")}
    }}>Выйти</button></div></header><main className="wrap">
    <div className="catalog-heading"><h1>{tasks?"Задачи":"База заведений"}</h1>
      <div role="group" aria-label="Вид каталога" className="view-switch">
        <button aria-pressed={!tasks && view==="table"} onClick={()=>{setTasks(false);if(view!=="table"){setResult(null);setView("table")}}}>Таблица</button>
        <button aria-pressed={!tasks && view==="map"} onClick={()=>{setTasks(false);if(view!=="map"){setResult(null);setView("map")}}}>Карта</button>
        <button aria-pressed={tasks} onClick={()=>setTasks(true)}>Задачи</button>
      </div></div>
    {tasks?<ParserJobs request={catalogFetch} openBar={openBar} catalogRevision={retry}/>:<>
    <section aria-label="Фильтры"><form className="tools" onSubmit={e=>{e.preventDefault();setShowSelected(false);setAppliedFilters(filters);setPage(1)}}>
      <label>Поиск<input type="search" placeholder="Название или адрес" value={filters.q} onChange={e=>change("q",e.target.value)}/></label>
      {(["metro","category"] as const).map(key=><label key={key}>{key==="metro"?"Метро":"Категория"}
      <select value={filters[key]} onChange={e=>change(key,e.target.value)}><option value="">{key==="metro"?"Все станции":"Все категории"}</option>
      {options[key].map(x=><option key={x}>{x}</option>)}</select></label>)}
      <StatusSelect filter label="Статус" value={filters.status} statuses={options.status}
        onChange={status=>change("status",status)}/>
      <label>Оценок от
        <input type="number" min="0" max="2147483647" step="1" placeholder="Любое"
          value={filters.rating_count_min} onChange={e=>change("rating_count_min",e.target.value)}/>
      </label>
      <div className="rating-filter" role="group" aria-label="Диапазон рейтинга">
        Рейтинг {Number(filters.rating).toFixed(1).replace(".", ",")} – {Number(filters.rating_max).toFixed(1).replace(".", ",")}
        <div className="rating-slider" style={{"--rating-split":ratingSplit} as CSSProperties}>
          <div className="rating-track"><span style={{left:Number(filters.rating)*20+"%", right:(5-Number(filters.rating_max))*20+"%"}}/></div>
          {(["rating","rating_max"] as const).map(key=>{
            const lower = key==="rating";
            return <label className="rating-control" key={key}>
              <span aria-hidden="true">{lower?"От":"До"}</span>
              <input type="range" min="0" max="5" step="0.1" value={filters[key]}
                aria-label={lower?"Минимальный рейтинг":"Максимальный рейтинг"}
                onChange={e=>change(key,String(lower?Math.min(+e.target.value,+filters.rating_max):Math.max(+e.target.value,+filters.rating)))}/>
            </label>;
          })}
        </div>
      </div>
      <div className="filter-actions">
        <button type="submit">Применить фильтр</button>
        <button type="button" disabled={Object.entries(defaults).every(([key,value])=>filters[key as keyof typeof defaults]===value)} onClick={()=>setFilters(defaults)}>Сбросить</button>
      </div>
    </form></section>
    <div className="summary" aria-live="polite">{error || (result?"Найдено заведений · "+result.total:"Загрузка…")}
    {error && <button onClick={()=>setRetry(retry+1)}>Повторить</button>}</div>
    <section className="selection" aria-label="Выбор баров">
      <strong aria-live="polite">Выбрано баров: {selected.size}</strong>
      {selected.size>0 && <button className="bulk-primary" onClick={()=>setEditingIds([...selected])}>Изменить</button>}
      <button type="button" aria-pressed={showSelected} disabled={!showSelected && !selected.size}
        onClick={()=>{setResult(null);setPage(1);setShowSelected(!showSelected)}}>
        {showSelected?"Вернуться к каталогу":"Показать выбранные бары"}
      </button>
      <GroupCheck ids={result?.matching_ids || []} selected={selected} onChange={selectBars} label={showSelected?"Все бары в подборке":"Все бары по фильтру"}/>
      {view==="table" && <GroupCheck ids={result?.items.map(b=>b.id) || []} selected={selected} onChange={selectBars} label="На текущей странице"/>}
      <button disabled={!selected.size || exporting} onClick={downloadBars}>{exporting?"Подготовка Excel…":"Скачать Excel"}</button>
      {exportError && <span role="alert">{exportError}</span>}
    </section>
    {editingIds && <BulkBarEditor ids={editingIds} statuses={options.status} request={catalogFetch}
      onClose={()=>setEditingIds(null)}
      onRefresh={available=>{
        setSelected(new Set(available));
        setEditingIds(null);
        setRetry(n=>n+1);
      }}
      onSaved={deleted=>{
        if(deleted) selectBars(editingIds,false);
        setEditingIds(null);
        setRetry(n=>n+1);
      }}/>}
    {result && view==="map" && <Suspense fallback={<div className="empty" role="status">Загрузка карты…</div>}>
      <BarMap bars={result.items} onSelect={openBar}/>
    </Suspense>}
    {result && view==="table" && (result.items.length ? <div className="scroll"><table><thead><tr><th aria-label="Выбор"></th>{["Заведение","Статус","Метро","Категории","Рейтинг"].map(x=><th key={x}>{x}</th>)}
      <th aria-sort={ratingCountOrder==="desc"?"descending":ratingCountOrder==="asc"?"ascending":"none"}>
        <button type="button" className="sort-heading" aria-label={ratingCountOrder==="asc"?"Сбросить сортировку по оценкам":
          ratingCountOrder==="desc"?"Сортировать по количеству оценок по возрастанию":"Сортировать по количеству оценок по убыванию"}
          onClick={()=>{setRatingCountOrder(order=>order===null?"desc":order==="desc"?"asc":null);setPage(1)}}>
          Оценок <span aria-hidden="true">{ratingCountOrder==="desc"?"↓":ratingCountOrder==="asc"?"↑":"↕"}</span>
        </button>
      </th><th>Телефон</th></tr></thead>
    <tbody>{result.items.map(b=><tr key={b.id}><td className="pick-cell"><input type="checkbox" aria-label={`Выбрать «${b.name}»`} checked={selected.has(b.id)} onChange={e=>selectBars([b.id],e.target.checked)}/></td><td><button className="name" onClick={()=>openBar(b)}>{b.name}</button><small>{b.address}</small></td>
    <td><BarStatus status={b.status}/></td><td><span className="metro">М</span> {b.metro}</td><td>{b.categories.map(x=><span className="tag" key={x}>{x}</span>)}</td>
    <td className="score">{b.rating!==null?"★ "+b.rating.toFixed(1).replace(".",","):"—"}</td><td>{b.rating_count?.toLocaleString("ru-RU") ?? "—"}</td><td>{b.phone.join(", ") || "—"}</td></tr>)}</tbody></table></div> :
    <div className="empty">{showSelected?"Нет выбранных баров.":"Заведений с такими параметрами нет. Измените фильтры или поисковый запрос."}</div>)}
    {result && view==="table" && result.total>result.page_size && <Pagination page={page} total={Math.ceil(result.total/result.page_size)} onChange={setPage}/>}
    </>}
    {detail && <dialog aria-labelledby="venue" onCancel={e=>{e.preventDefault();closeBar()}}><div className="head"><h2 id="venue">{detail.name}</h2><button disabled={saving} aria-label="Закрыть карточку" onClick={closeBar}>×</button></div>
    <label className="pick"><input type="checkbox" checked={selected.has(detail.id)} onChange={e=>selectBars([detail.id],e.target.checked)}/>Выбрать бар</label>
    <p>{detail.address} · м. {detail.metro}</p><dl>
    <dt>Категории</dt><dd>{detail.categories.join(", ") || "—"}</dd><dt>Рейтинг</dt><dd>{detail.rating?.toFixed(1).replace(".",",") || "—"}</dd>
    <dt>Оценок</dt><dd>{detail.rating_count?.toLocaleString("ru-RU") ?? "—"}</dd>
    <dt>Телефон</dt><dd>{detail.phone.join(", ") || "—"}</dd><dt>Сайт</dt><dd><External url={detail.website}/></dd><dt>Яндекс Карты</dt><dd><External url={detail.ypage} label="Открыть на карте"/></dd>
    <dt>Соцсети</dt><dd>{detail.social.length?detail.social.map((x,i)=><div key={i}><External url={x}/></div>): "—"}</dd>
    <dt>Часы работы</dt><dd>{Object.entries(detail.opening_hours).map(([d,h])=><div key={d}>{days[d] || d} · {h}</div>)}{!Object.keys(detail.opening_hours).length && "—"}</dd>
    <dt>Время добавления</dt><dd>{formatTimestamp(detail.created_at)}</dd>
    <dt>Последнее обновление</dt><dd>{formatTimestamp(detail.updated_at)}</dd></dl>
    <StatusSelect label="Статус бара" value={detail.status} statuses={options.status}
      disabled={saving || noteChanged || !options.status.length} onChange={status=>editBar(detail,{status})}/>
    <label className="bar-note">Пометка
      <textarea rows={3} maxLength={2000} value={note} disabled={saving}
        onChange={e=>setNote(e.target.value)}/>
    </label>
    {noteChanged && <div className="note-actions">
      <button disabled={saving} onClick={()=>editBar(detail,{note})}>Сохранить пометку</button>
      <small>{note.length} / 2000</small>
    </div>}
    <button className="remove" disabled={saving || noteChanged} onClick={()=>editBar(detail,"delete")}>Удалить бар</button>
    {editError && <p role="alert">{editError}</p>}</dialog>}
    </main></>
}
createRoot(document.getElementById("root")!).render(<App/>);
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(()=>{});


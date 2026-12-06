import {useEffect, useRef, useState} from "react";
import type {Bar} from "./main";

type Decision = "confirmed" | "rejected";
type Review = {decision:Decision|null,is_deleted:boolean};
export type VerificationFinding = Review & {
  bar_id:number,name:string,address:string|null,url:string|null,
  result:"candidate"|"found"|"unknown",reason:string,newer_job_id:number|null,
};

type Props = {
  jobId:number, finished:boolean, counts:Record<string,number>, findings:VerificationFinding[],
  request:(path:string,init?:RequestInit)=>Promise<Response>, openJob:(id:number)=>void,
  openBar:(bar:Bar)=>void, updateReview:(barId:number,review:Review)=>void, refresh:()=>void,
};

const resultLabels = {candidate:"Возможно закрыт", found:"Карточка доступна", unknown:"Не удалось проверить"};

export function VerificationResults({jobId,finished,counts,findings,request,openJob,openBar,updateReview,refresh}:Props){
  const [selected,setSelected] = useState(new Set<number>());
  const [pending,setPending] = useState(false);
  const [error,setError] = useState("");
  const barRequest = useRef<AbortController|null>(null);
  const base = "/api/parser/jobs/"+jobId;
  const issues = findings.filter(row=>row.result==="candidate" || row.result==="unknown");
  const needsReview = (row:VerificationFinding)=>!row.is_deleted && row.decision===null && row.newer_job_id===null;
  const pendingIssues = issues.filter(needsReview);
  const history = issues.filter(row=>!needsReview(row));
  const selection = pendingIssues.filter(row=>selected.has(row.bar_id)).map(row=>row.bar_id);

  useEffect(()=>()=>barRequest.current?.abort(),[]);

  async function submit(path:string,body:object){
    const response = await request(base+path,{
      method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body),
    });
    const payload = await response.json();
    if(!response.ok) throw new Error(typeof payload.detail==="string"?payload.detail:"Не удалось выполнить действие.");
    return payload;
  }

  async function decide(row:VerificationFinding, decision:Decision){
    if(decision==="confirmed" && !window.confirm(`Удалить «${row.name}» из каталога?`)) return;
    setPending(true);setError("");
    try{
      const review:Review = await submit(`/results/${row.bar_id}/decision`,{decision});
      updateReview(row.bar_id,review);
    }catch(cause){
      setError(cause instanceof Error?cause.message:"Не удалось сохранить решение.");
      refresh();
    }finally{setPending(false)}
  }

  async function recheck(){
    setPending(true);setError("");
    try{
      const task:{id:number} = await submit("/recheck",{bar_ids:selection});
      openJob(task.id);
    }catch(cause){
      setError(cause instanceof Error?cause.message:"Не удалось запустить перепроверку.");
      refresh();
    }finally{setPending(false)}
  }

  async function showBar(barId:number){
    const controller = new AbortController();
    barRequest.current = controller;
    setPending(true);setError("");
    try{
      const response = await request("/api/bars/selected",{
        method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify([barId]),signal:controller.signal,
      });
      if(!response.ok) throw new Error();
      const result:{items:Bar[]} = await response.json();
      if(controller.signal.aborted) return;
      const [bar] = result.items;
      if(bar) openBar(bar);
      else{
        setError("Бар больше недоступен в каталоге.");
        refresh();
      }
    }catch{
      if(!controller.signal.aborted) setError("Не удалось открыть карточку бара. Повторите попытку.");
    }finally{
      if(!controller.signal.aborted) setPending(false);
    }
  }

  function barName(row:VerificationFinding){
    return row.is_deleted?row.name:<button type="button" className="name" disabled={pending}
      onClick={()=>void showBar(row.bar_id)}>{row.name}</button>;
  }

  return <section><h3>Результаты проверки</h3>
    <p>Карточка доступна: {counts.found || 0} · Возможно закрыты: {counts.candidate || 0} · Не удалось проверить: {counts.unknown || 0}</p>
    {error && <p role="alert">{error}</p>}
    {pendingIssues.length>0 ? <>
      <div className="selection">
        <button disabled={!finished || pending || !selection.length} onClick={()=>void recheck()}>
          Перепроверить выбранные{selection.length>0 && ` (${selection.length})`}
        </button>
      </div>
      <div className="scroll"><table><thead><tr>
        <th aria-label="Выбор"></th><th>Бар</th><th>Результат</th><th>Основание</th><th>Решение</th>
      </tr></thead><tbody>{pendingIssues.map(row=>{
        const canReview = finished && row.result==="candidate";
        return <tr key={row.bar_id}>
          <td className="pick-cell"><input type="checkbox" aria-label={`Перепроверить «${row.name}»`}
            checked={selected.has(row.bar_id)} disabled={!finished || pending}
            onChange={e=>{
              const checked=e.target.checked;
              setSelected(previous=>{
                const next=new Set(previous);
                if(checked) next.add(row.bar_id);else next.delete(row.bar_id);
                return next;
              });
            }}/></td>
          <td>{barName(row)}
            <small>№ {row.bar_id}{row.address && ` · ${row.address}`}</small></td>
          <td>{resultLabels[row.result]}</td><td>{row.reason}</td>
          <td className="review-cell">
            {canReview && <div className="review-actions">
              <button type="button" disabled={pending} onClick={()=>void decide(row,"rejected")}>Отклонить удаление</button>
              <button type="button" disabled={pending} onClick={()=>void decide(row,"confirmed")}>Подтвердить удаление</button>
            </div>}
          </td>
        </tr>;
      })}</tbody></table></div>
    </> : finished && <p>В отчёте нет баров, требующих перепроверки.</p>}
    {history.length>0 && <details>
      <summary>История решений и обновлений ({history.length})</summary>
      <ul>{history.map(row=><li key={row.bar_id}>
        {barName(row)}
        {row.is_deleted?" · Удалён из каталога":row.decision==="rejected"?" · Удаление отклонено":null}
        {row.newer_job_id!==null && <> <button type="button" onClick={()=>openJob(row.newer_job_id!)}>
          Новый результат № {row.newer_job_id}
        </button></>}
        <small>{row.reason}</small>
      </li>)}</ul>
    </details>}
  </section>;
}

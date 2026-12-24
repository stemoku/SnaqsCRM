import { useEffect, useRef, useState } from "react";
import { BarStatus, StatusSelect } from "./BarStatus";
import type { Bar } from "./main";

const fields = {status:"Статус", note:"Пометка", delete:"Удалить бар"};
type Field = keyof typeof fields;
const choices = Object.keys(fields) as Field[];
type Edit = {field: Field | ""; value: string};
type Changes = {ids: number[]; status?: string; note?: string; delete?: true};
type Preview = {items: Bar[]; matching_ids: number[]; page_size: number; total: number};
type Props = {
  ids: number[];
  statuses: string[];
  request: (path: string, options: RequestInit) => Promise<Response>;
  onClose: () => void;
  onSaved: (deleted: boolean) => void;
  onRefresh: (available: number[]) => void;
};

export function BulkBarEditor({ids, statuses, request, onClose, onSaved, onRefresh}: Props): JSX.Element {
  const dialog = useRef<HTMLDialogElement>(null);
  const [edits, setEdits] = useState<Edit[]>([{field:"", value:""}]);
  const [page, setPage] = useState(1);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [reload, setReload] = useState(0);
  const [failed, setFailed] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  useEffect(()=>{
    const modal = dialog.current!;
    modal.showModal();
    return ()=>modal.close();
  }, []);

  useEffect(()=>{
    const controller = new AbortController();
    async function load(): Promise<void> {
      setFailed(false);
      setPreview(null);
      try {
        const response = await request("/api/bars/selected?page="+page, {
          method:"POST", headers:{"Content-Type":"application/json"},
          body:JSON.stringify(ids), signal:controller.signal
        });
        if (!response.ok) throw new Error();
        const data: Preview = await response.json();
        if (!controller.signal.aborted) setPreview(data);
      } catch {
        if (!controller.signal.aborted) setFailed(true);
      }
    }
    void load();
    return ()=>controller.abort();
  }, [ids, page, reload, request]);

  function replace(index: number, edit: Edit): void {
    setError("");
    setEdits(current=>current.map((item,i)=>i===index ? edit : item));
  }

  const complete = edits.every(edit=>edit.field && (edit.field!=="status" || edit.value));
  const canApply = complete && preview?.total===ids.length && !saving;
  async function apply(): Promise<void> {
    if (!canApply) return;
    const changes: Changes = {ids};
    for (const {field, value} of edits) {
      if (field==="delete") changes.delete = true;
      if (field==="status") changes.status = value;
      if (field==="note") changes.note = value.trim();
    }
    if (changes.delete && !window.confirm(`Удалить выбранные бары (${ids.length}) из каталога и применить все указанные изменения?`)) return;
    if (!changes.delete && changes.note==="" && !window.confirm(`Очистить пометки у всех выбранных баров (${ids.length})?`)) return;
    setSaving(true);
    setError("");
    try {
      const response = await request("/api/bars/selected", {
        method:"PATCH", headers:{"Content-Type":"application/json"}, body:JSON.stringify(changes)
      });
      if (response.status===409) {
        setReload(n=>n+1);
        setError("Подборка изменилась. Изменения отменены.");
      } else if (response.ok) {
        onSaved(Boolean(changes.delete));
      } else {
        setError("Не удалось применить изменения. Проверьте выбранные значения.");
      }
    } catch {
      setError("Нет ответа от сервера. Проверьте карточки перед повторной попыткой.");
    } finally {
      setSaving(false);
    }
  }

  const pages = preview ? Math.ceil(preview.total/preview.page_size) : 0;
  return <dialog ref={dialog} className="bulk-editor" aria-labelledby="bulk-title"
    onCancel={event=>{event.preventDefault(); if(!saving) onClose()}}>
    <div className="head">
      <h2 id="bulk-title">Изменить бары · {ids.length}</h2>
      <button aria-label="Закрыть" disabled={saving} onClick={onClose}>×</button>
    </div>
    {failed ? <p role="alert">Не удалось загрузить подборку. <button onClick={()=>setReload(n=>n+1)}>Повторить</button></p>
      : !preview ? <p role="status">Загрузка подборки…</p> : <>
        {preview.total!==ids.length && <p role="alert">
          Недоступно баров: {ids.length-preview.total}. <button onClick={()=>onRefresh(preview.matching_ids)}>Исключить недоступные</button>
        </p>}
        <ul className="bulk-list" aria-label="Выбранные бары" tabIndex={0}>
          {preview.items.map(bar=><li key={bar.id}>
            <div><strong>{bar.name}</strong><small>№ {bar.id} · {bar.address || bar.metro}</small></div>
            <BarStatus status={bar.status}/>
          </li>)}
        </ul>
        {pages>1 && <div className="bulk-pages">
          <button disabled={saving || page===1} onClick={()=>setPage(page-1)}>Назад</button>
          <span aria-live="polite">{page} / {pages}</span>
          <button disabled={saving || page>=pages} onClick={()=>setPage(page+1)}>Далее</button>
        </div>}
      </>}
    {edits.map(({field,value},index)=><div className="bulk-row" key={index}>
      <label>Поле
        <select value={field} disabled={saving} onChange={event=>replace(index,{field:event.target.value as Field, value:""})}>
          <option value="" disabled>Выберите поле</option>
          {choices.map(key=><option key={key} value={key} disabled={key!==field && edits.some(edit=>edit.field===key)}>
            {fields[key]}
          </option>)}
        </select>
      </label>
      {field==="status" && <StatusSelect label="Значение" value={value} statuses={statuses} disabled={saving}
        onChange={status=>replace(index,{field,value:status})}/>}
      {field==="note" && <label className="bar-note">Значение
        <textarea rows={2} maxLength={2000} value={value} disabled={saving} placeholder="Пустое поле очистит пометки"
          onChange={event=>replace(index,{field,value:event.target.value})}/>
      </label>}
      {edits.length>1 && <button className="bulk-minus" aria-label={`Убрать изменение ${index+1}`} disabled={saving}
        onClick={()=>setEdits(edits.filter((_,i)=>i!==index))}>−</button>}
    </div>)}
    {edits.length<choices.length && <button className="bulk-add" disabled={saving || edits.some(edit=>!edit.field)}
      onClick={()=>setEdits([...edits,{field:"",value:""}])}>+ Добавить изменение</button>}
    {error && <p role="alert">{error}</p>}
    <div className="bulk-actions">
      <button disabled={saving} onClick={onClose}>Отмена</button>
      <button className={edits.some(edit=>edit.field==="delete") ? "bulk-danger" : "bulk-primary"}
        disabled={!canApply} onClick={apply}>{saving ? "Сохранение…" : `Применить ко всем (${ids.length})`}</button>
    </div>
  </dialog>;
}

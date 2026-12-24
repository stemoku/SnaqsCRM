import { useEffect, useId, useRef, useState } from "react";

type StatusStyle = {color: string; background: string; symbol: string};

const palette: Record<string, StatusStyle> = {
  "Не посещён":  {color:"#586475", background:"#eff2f5", symbol:"○"},
  "Посещён":     {color:"#175cb4", background:"#eaf2ff", symbol:"✓"},
  "Переговоры":  {color:"#935300", background:"#fff2d6", symbol:"…"},
  "Подписан":    {color:"#08734d", background:"#e2f6ec", symbol:"★"},
  "Перестал":    {color:"#7140a5", background:"#f3ecff", symbol:"Ⅱ"},
  "Отказался":   {color:"#b32e42", background:"#ffebee", symbol:"×"},
  "Не интересен":{color:"#754735", background:"#faeee7", symbol:"–"},
};

export function statusStyle(status: string): StatusStyle {
  return palette[status] ?? palette["Не посещён"];
}

export function BarStatus({status}: {status: string}): JSX.Element {
  const {color, background, symbol} = statusStyle(status);
  return <span className="bar-status" style={{color, background}}>
    <span aria-hidden="true" style={{backgroundColor:color}}>{symbol}</span>{status}
  </span>;
}

type StatusSelectProps = {
  label: string;
  value: string;
  statuses: string[];
  filter?: boolean;
  disabled?: boolean;
  onChange: (status: string) => void;
};

function statusLabel(value: string): JSX.Element | string {
  if (value === "") return "Активные статусы";
  if (value === "all") return "Все статусы";
  return <BarStatus status={value}/>;
}

export function StatusSelect({label, value, statuses, filter, disabled, onChange}: StatusSelectProps): JSX.Element {
  const id = useId();
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const choices = filter ? ["", "all", ...statuses] : statuses;

  useEffect(()=>{
    if (!open) return;
    function closeOutside(event: Event): void {
      if (event.target instanceof Node && !root.current?.contains(event.target)) setOpen(false);
    }
    document.addEventListener("pointerdown", closeOutside);
    document.addEventListener("focusin", closeOutside);
    return ()=>{
      document.removeEventListener("pointerdown", closeOutside);
      document.removeEventListener("focusin", closeOutside);
    };
  }, [open]);

  function close(): void {
    setOpen(false);
    trigger.current?.focus();
  }

  return <div className="status-select" ref={root} onKeyDown={event=>{
    if (open && event.key === "Escape") {
      event.preventDefault();
      close();
    }
  }}>
    <label id={id+"-label"} htmlFor={id}>{label}</label>
    <button id={id} ref={trigger} type="button" className="status-trigger" disabled={disabled}
      aria-expanded={open} aria-labelledby={id+"-label "+id}
      onClick={()=>setOpen(!open)}>
      {!filter && !value ? "Выберите статус" : statusLabel(value)}
    </button>
    {open && <div className="status-options" role="group" aria-label={label} onKeyDown={event=>{
      const buttons = event.currentTarget.querySelectorAll("button");
      const index = Array.from(buttons).indexOf(document.activeElement as HTMLButtonElement);
      if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
      event.preventDefault();
      buttons[(index + (event.key === "ArrowDown" ? 1 : -1) + buttons.length) % buttons.length].focus();
    }}>
      {choices.map(status=><button key={status} type="button" autoFocus={status===value}
        aria-pressed={status===value} onClick={()=>{
          close();
          if (status !== value) onChange(status);
        }}>{statusLabel(status)}</button>)}
    </div>}
  </div>;
}

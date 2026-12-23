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

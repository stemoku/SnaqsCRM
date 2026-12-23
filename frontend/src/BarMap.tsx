import { useEffect, useMemo, useRef, useState } from "react";
import MapView from "ol/Map.js";
import View from "ol/View.js";
import Feature from "ol/Feature.js";
import Point from "ol/geom/Point.js";
import TileLayer from "ol/layer/Tile.js";
import VectorLayer from "ol/layer/Vector.js";
import OSM from "ol/source/OSM.js";
import VectorSource from "ol/source/Vector.js";
import Cluster from "ol/source/Cluster.js";
import { fromLonLat } from "ol/proj.js";
import { boundingExtent } from "ol/extent.js";
import { Circle as CircleStyle, Fill, Icon, Stroke, Style, Text } from "ol/style.js";
import { defaults as controls } from "ol/control/defaults.js";
import "ol/ol.css";
import type { Bar } from "./main";
import { BarStatus, statusStyle } from "./BarStatus";

// Each sector represents one status present in the group.
function mixedMarker(colors: string[]): Icon {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 88;
  const ctx = canvas.getContext("2d")!;
  ctx.scale(2,2);
  ctx.translate(22,22);
  ctx.beginPath();
  ctx.arc(0,0,22,0,2*Math.PI);
  ctx.fillStyle = "#fff";
  ctx.fill();
  const step = 2*Math.PI/colors.length;
  ctx.lineWidth = 5;
  colors.forEach((color,index)=>{
    const start = index*step-Math.PI/2;
    ctx.beginPath();
    ctx.arc(0,0,17,start+0.035,start+step-0.035);
    ctx.strokeStyle = color;
    ctx.stroke();
  });
  return new Icon({img:canvas, scale:0.5});
}

function coordinates(url: string | null): [number, number] | null {
  if (!url) return null;
  try {
    const params = new URL(url).searchParams;
    const parts = (params.get("pt") || params.get("ll") || "").split("~")[0].split(",");
    if (!parts[0]?.trim() || !parts[1]?.trim()) return null;
    const [lng, lat] = parts.map(Number);
    if (Number.isFinite(lat) && Number.isFinite(lng) && Math.abs(lat) <= 85.0511 && Math.abs(lng) <= 180)
      return [lng, lat];
  } catch { /* Some source links do not contain coordinates. */ }
  return null;
}

export default function BarMap({bars,onSelect}:{bars:Bar[],onSelect:(bar:Bar)=>void}) {
  const container = useRef<HTMLDivElement>(null);
  const select = useRef(onSelect);
  useEffect(()=>{ select.current = onSelect },[onSelect]);
  const points = useMemo(()=>bars.flatMap(bar=>{
    const position = coordinates(bar.ypage);
    return position ? [{bar,position}] : [];
  }),[bars]);
  const [tileError,setTileError] = useState(false);
  const statuses = useMemo(()=>Array.from(new Set(points.map(({bar})=>bar.status))),[points]);

  const [group,setGroup] = useState<Bar[]>([]);
  useEffect(()=>{
    const target = container.current;
    if (!target || !points.length) return;
    setTileError(false);
    setGroup([]);
    const tiles = new OSM();
    tiles.on("tileloaderror",()=>setTileError(true));
    const features = points.map(({bar, position})=>new Feature({
      geometry:new Point(fromLonLat(position)), bar
    }));
    const source = new VectorSource({features});
    const clusterDistance = 52;
    const clusters = new Cluster({source, distance:clusterDistance});
    const styles = new Map<string,Style>();
    const rings = new Map<string,Icon>();
    const markers = new VectorLayer({source:clusters, style:feature=>{
      const members: Feature<Point>[] = feature.get("features");
      const count = members.length;
      const colors = Array.from(new Set(members.map(member=>statusStyle(member.get("bar").status).color))).sort();
      const key = colors.join(",");
      const styleKey = count + key;
      let style = styles.get(styleKey);
      if (!style) {
        if (colors.length>1 && !rings.has(key)) rings.set(key,mixedMarker(colors));
        const label = count>1 ? String(count) : statusStyle(members[0].get("bar").status).symbol;
        style = new Style({
          image:rings.get(key) ?? new CircleStyle({radius:count>1?18:12, fill:new Fill({color:colors[0]}),
            stroke:new Stroke({color:"#fff",width:3})}),
          text:new Text({text:label,font:count===1?"bold 16px sans-serif":count>=1000?"bold 10px sans-serif":"bold 13px sans-serif",
            fill:new Fill({color:colors.length>1?"#20352f":"#fff"})})
        });
        styles.set(styleKey,style);
      }
      return style;
    }});
    const view = new View({center:fromLonLat(points[0].position),zoom:14,maxZoom:19});
    const map = new MapView({target,view,layers:[new TileLayer({source:tiles}),markers],
      controls:controls({attributionOptions:{collapsible:false}})});
    const fit = (members:Feature<Point>[],maxZoom:number)=>{
      const extent = boundingExtent(members.map(f=>f.getGeometry()!.getCoordinates()));
      view.fit(extent,{padding:[36,36,36,36],maxZoom});
    };
    fit(features,16);
    const membersAt = (pixel:number[]): Feature<Point>[] | undefined =>
      map.forEachFeatureAtPixel(pixel,feature=>feature.get("features"),{
        layerFilter:layer=>layer===markers,hitTolerance:4});
    map.on("singleclick",event=>{
      const members = membersAt(event.pixel);
      setGroup([]);
      if (!members) return;
      if (members.length===1) { select.current(members[0].get("bar")); return; }
      const venues:Bar[] = members.map(f=>f.get("bar"));
      const addresses = new Set(venues.map(bar=>bar.address.trim().toLocaleLowerCase("ru")));
      const [left,bottom,right,top] = boundingExtent(members.map(f=>f.getGeometry()!.getCoordinates()));
      const maxZoom = view.getMaxZoom();
      const stillClustered = Math.max(right-left,top-bottom) <= clusterDistance * view.getResolutionForZoom(maxZoom);
      if (stillClustered || (addresses.size===1 && !addresses.has("")) || (view.getZoom() ?? 0)>=17) {
        setGroup(venues.sort((a,b)=>a.name.localeCompare(b.name,"ru")));
      } else {
        fit(members,maxZoom);
      }
    });
    map.on("pointermove",event=>{
      if (event.dragging) return;
      const members = membersAt(event.pixel);
      target.style.cursor = members?"pointer":"";
      const bar: Bar | undefined = members?.length===1 ? members[0].get("bar") : undefined;
      target.title = bar ? bar.name+" · "+bar.status : "";
    });
    return ()=>{map.dispose();clusters.setSource(null)};
  },[points]);

  return <>
    {statuses.length>0 && <div className="map-legend" role="group" aria-label="Статусы на карте">
      {statuses.map(status=><BarStatus key={status} status={status}/>)}
    </div>}
    {points.length > 0 ? <div className="map-frame" onKeyDown={event=>{
      if(event.key==="Escape" && group.length){setGroup([]);container.current?.focus()}
    }}>
      <div className="bar-map" ref={container} tabIndex={0} aria-label="Карта заведений"/>
      {group.length>0 && <section className="map-group" aria-label="Заведения в группе">
        <div className="map-group-head"><strong>Заведения в группе · {group.length}</strong>
          <button type="button" autoFocus aria-label="Закрыть список" onClick={()=>{setGroup([]);container.current?.focus()}}>×</button></div>
        <ul>{group.map(bar=><li key={bar.id}><button type="button" onClick={()=>onSelect(bar)}>
          {bar.name}<small>{bar.address}</small><BarStatus status={bar.status}/>
        </button></li>)}</ul>
      </section>}
    </div> :
      <div className="empty">{bars.length ? "У найденных заведений нет координат." : "Заведений с такими параметрами нет."}</div>}
    {points.length > 0 && tileError && <p role="status">Не удалось загрузить часть карты OpenStreetMap.</p>}
    {bars.length > points.length && <p>Без координат: {bars.length-points.length}. Эти заведения доступны в таблице.</p>}
  </>;
}

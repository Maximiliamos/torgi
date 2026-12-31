import { MAP_MARKER_RUNTIME, MAP_SELECTION_SCRIPT } from "./mapMarkerRuntime";

// Only an explicitly configured, owner-controlled static host may receive
// authenticated map messages. Never treat an arbitrary URL as a trusted origin.
export const MAP_PARENT_ORIGIN = "https://sterdez.online";
export const MAP_CHANNEL = "bankrotai-map-v1";

export function validateIsolatedMapOrigin(value?: string) {
  if (!value || !/^https:\/\/[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$/u.test(value)) return null;
  try {
    const url = new URL(value);
    const host = url.hostname;
    if (url.origin !== value || !host.includes(".") || host.endsWith(".") ||
        host === "sterdez.online" || host.endsWith(".sterdez.online") ||
        host === "bankrotai.pages.dev" || host.endsWith(".bankrotai.pages.dev") ||
        /^[0-9.]+$/u.test(host)) return null;
    return url.origin;
  } catch { return null; }
}

export function isolatedMapFrameUrl(enabled: string | undefined, appOrigin: string, configuredOrigin?: string) {
  const origin = validateIsolatedMapOrigin(configuredOrigin);
  return enabled === "1" && appOrigin === MAP_PARENT_ORIGIN && origin
    ? origin + "/map-frame.html" : null;
}

function safeScriptJson(value: unknown) {
  return JSON.stringify(value).split("<").join("\\u003c");
}

export function buildMapFrameHtml(channel: string, yandexMapsUrl: string, parentOrigin = "") {
  return `<!doctype html><html><head><meta charset="utf-8">${parentOrigin ? '<meta name="referrer" content="origin">' : ''}<script src="${yandexMapsUrl}"></script><style>
html,body,#map{height:100%;margin:0}body{font:13px Arial,sans-serif;overflow:hidden}.hint{position:absolute;z-index:5;left:12px;top:12px;background:#fff;border:1px solid #cbd2dc;border-radius:4px;padding:9px 12px;color:#42526b;box-shadow:0 2px 8px #0002}
</style></head><body><div id="map"></div><div id="hint" class="hint">Загрузка Яндекс.Карт…</div><script>
const channel=${safeScriptJson(channel)};const parentOrigin=${safeScriptJson(parentOrigin)};const instanceId=(crypto.randomUUID?crypto.randomUUID():String(Date.now())+Math.random());let map=null;let manager=null;let legacyManager=null;let tileManager=null;let lots=[];let mode='legacy';const tileObjects=new Map();const tileLots=new Map();let directEnabled=false;let directDataset=null;let directFilterKey='';let directGeneration=0;let directWanted=new Set();let directTimer=null;let cad=null;let selectedGeometry=null;let showCad=true;let selectedId=null;let pending=[];let overlayObjects=[];let viewportTimer=null;
function esc(v){return String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#039;'}[c]));}
function send(type,payload={}){parent.postMessage({type,channel,...payload},parentOrigin||'*');}
function convert(coords){if(!Array.isArray(coords))return coords;if(coords.length===2&&typeof coords[0]==='number')return[coords[1],coords[0]];return coords.map(convert);}
function clearOverlays(){overlayObjects.forEach(item=>map.geoObjects.remove(item));overlayObjects=[];}
function activateManager(next){if(manager===next)return;if(manager)map.geoObjects.remove(manager);manager=next;map.geoObjects.add(manager);}
function addGeometry(value,style){if(!value||!value.type||!value.coordinates)return[];const sets=value.type==='MultiPolygon'?value.coordinates:[value.coordinates],created=[];sets.forEach(coords=>{const polygon=new ymaps.Polygon(convert(coords),{},style);map.geoObjects.add(polygon);overlayObjects.push(polygon);created.push(polygon);});return created;}
function mergeBounds(items){const values=items.map(item=>item.geometry?.getBounds?.()).filter(Boolean);if(!values.length)return null;return values.reduce((acc,b)=>[[Math.min(acc[0][0],b[0][0]),Math.min(acc[0][1],b[0][1])],[Math.max(acc[1][0],b[1][0]),Math.max(acc[1][1],b[1][1])]]);}
function renderOverlays(focus=false){if(!map)return;clearOverlays();let cadPolygons=[];if(cad&&Number.isFinite(cad.lat)&&Number.isFinite(cad.lon)){const point=new ymaps.Placemark([cad.lat,cad.lon],{balloonContent:esc(cad.cadastral_number||cad.address||'Кадастровый объект')},{preset:'islands#violetDotIcon'});map.geoObjects.add(point);overlayObjects.push(point);if(showCad&&cad.geometry)cadPolygons=addGeometry(cad.geometry,{strokeColor:'#7c3aed',strokeWidth:3,fillColor:'#7c3aed22'});if(focus){const bounds=mergeBounds(cadPolygons);if(bounds)map.setBounds(bounds,{checkZoomRange:true,zoomMargin:44});else map.setCenter([cad.lat,cad.lon],Math.max(map.getZoom(),16));}}if(showCad&&selectedGeometry)addGeometry(selectedGeometry,{strokeColor:'#2468d8',strokeWidth:3,fillColor:'#2468d822'});}
${MAP_MARKER_RUNTIME}
${MAP_SELECTION_SCRIPT}
function directTileXY(lat,lon,z){const scale=2**z,x=Math.max(0,Math.min(scale-1,Math.floor((lon+180)/360*scale))),bounded=Math.max(-85.05112878,Math.min(85.05112878,lat)),rad=bounded*Math.PI/180,y=Math.max(0,Math.min(scale-1,Math.floor((1-Math.asinh(Math.tan(rad))/Math.PI)/2*scale)));return{x,y};}
function directVisibleTiles(){if(!map)return[];const z=Math.min(14,Math.max(0,Math.floor(map.getZoom()))),scale=2**z,b=map.getBounds(),west=b[0][1],south=b[0][0],east=b[1][1],north=b[1][0],nw=directTileXY(north,west,z),se=directTileXY(south,east,z),ranges=west<=east?[[nw.x,se.x]]:[[nw.x,scale-1],[0,se.x]],items=[];for(const[x0,x1]of ranges)for(let x=x0;x<=x1;x++)for(let y=nw.y;y<=se.y;y++)items.push({z,x,y,key:z+'/'+x+'/'+y});return items;}
function directNeighborTiles(visible){if(!visible.length)return[];const z=visible[0].z,scale=2**z,existing=new Set(visible.map(t=>t.key)),result=new Map();for(const tile of visible)for(let dx=-1;dx<=1;dx++)for(let dy=-1;dy<=1;dy++){if(dx===0&&dy===0)continue;const x=(tile.x+dx+scale)%scale,y=Math.max(0,Math.min(scale-1,tile.y+dy)),key=z+'/'+x+'/'+y;if(!existing.has(key))result.set(key,{z,x,y,key});}return[...result.values()];}
function scheduleDirectTiles(){if(!directEnabled)return;clearTimeout(directTimer);directTimer=setTimeout(requestDirectTiles,70);}
function emitViewport(){if(!map)return;const bounds=map.getBounds();send('bankrotai-viewport',{bounds:[bounds[0][1],bounds[0][0],bounds[1][1],bounds[1][0]],zoom:map.getZoom()});}
function scheduleViewport(){clearTimeout(viewportTimer);viewportTimer=setTimeout(emitViewport,180);}
// Native search results stay in SearchControl; do not read coordinates or inject them into the lot manager.
function previewAddress(address){if(typeof address!=='string'||!address.trim()||address.length>500)return;try{const control=map.controls.get('searchControl');control.search(address).then(()=>{},()=>send('bankrotai-address-search-error'));}catch{send('bankrotai-address-search-error');}}
function command(data){if(!map){pending.push(data);return;}if(data.type==='replace-lots'){lots=Array.isArray(data.lots)?data.lots:[];if(mode!=='tiles'&&mode!=='direct')renderLots();}else if(data.type==='sync-tiles'&&!directEnabled){syncTiles(Array.isArray(data.entries)?data.entries:[]);}else if(data.type==='set-direct-dataset'){setDirectDataset(data.enabled,data.dataset||null,data.filterKey||'');}else if(data.type==='install-direct-tile'){if(directWanted.has(data.key))installDirectPayload(data.key,data.payload,Number(data.generation));}else if(data.type==='direct-tile-failed'){if(Number(data.generation)===directGeneration){lastDirectSignature='';send('bankrotai-direct-tile-error',{key:data.key,message:data.message});}}else if(data.type==='update-lot-review'){updateTileReview(data.lotId,data.status);}else if(data.type==='commit-review-statuses'){commitReviewStatuses(data.items);}else if(data.type==='apply-review-statuses'){applyReviewStatuses(data.items);}else if(data.type==='set-publication-groups'){applyPublicationGroups(data.groups);}else if(data.type==='select-lot'){updateSelection(data.lotId,true);}else if(data.type==='toggle-cadastre'){showCad=Boolean(data.enabled);renderOverlays(false);}else if(data.type==='show-cadastre-result'){cad=data.value||null;renderOverlays(Boolean(cad));}else if(data.type==='show-selected-geometry'){selectedGeometry=data.value||null;renderOverlays(false);}else if(data.type==='preview-address'){previewAddress(data.address);}else if(data.type==='resume'){map.container.fitToViewport();scheduleViewport();scheduleDirectTiles();}}
window.addEventListener('message',event=>{if(event.source!==parent||(parentOrigin&&event.origin!==parentOrigin)||event.data?.channel!==channel)return;command(event.data);});
function init(){map=new ymaps.Map('map',{center:[57.6261,39.8845],zoom:7,controls:['zoomControl','typeSelector','fullscreenControl','geolocationControl','searchControl']},{searchControlProvider:'yandex#map',searchControlUseMapBounds:false,searchControlStrictBounds:false,searchControlNoSuggestPanel:true,searchControlPlaceholderContent:'Поиск адреса в Яндекс Картах'});legacyManager=new ymaps.ObjectManager({clusterize:true,gridSize:64,clusterDisableClickZoom:false});legacyManager.clusters.options.set({preset:'islands#darkBlueClusterIcons'});legacyManager.objects.events.add('click',event=>selectMapObject(event.get('objectId')));legacyManager.clusters.events.add('click',event=>{const clusterId=event.get('objectId');const cluster=legacyManager.clusters.getById(clusterId);if(clusterSelection(clusterId,cluster?.properties?.geoObjects))event.preventDefault?.();});tileManager=new ymaps.ObjectManager({clusterize:false});tileManager.objects.events.add('click',event=>selectMapObject(event.get('objectId')));manager=legacyManager;map.geoObjects.add(manager);map.events.add('boundschange',()=>{scheduleViewport();scheduleDirectTiles();});window.bankrotaiDebug={instanceId,getViewport:()=>({center:map.getCenter(),zoom:map.getZoom(),instanceId}),setViewport:(center,zoom)=>map.setCenter(center,zoom),getLotReview:id=>tileLots.get(Number(id))?.review_status??lots.find(l=>Number(l.id)===Number(id))?.review_status??null,clickObject:id=>manager.objects.events.fire('click',{objectId:id}),clickCoincident:ids=>clusterSelection('debug',lots.filter(l=>ids.map(Number).includes(Number(l.id))).map(feature)),getObjectCount:()=>manager.objects.getLength()};pending.splice(0).forEach(command);document.getElementById('hint').style.display='none';send('bankrotai-ready');scheduleViewport();}
window.setInterval(() => {
  if (!map || document.hidden) return;
  const ids = mode === 'legacy' ? lots.map(l => Number(l.id)) : [...tileLots.keys()];
  if (ids.length) send('bankrotai-visible-lots', {ids});
}, 60000);
if(window.ymaps){ymaps.ready(init);}else{document.getElementById('hint').textContent='Яндекс.Карты недоступны. Проверьте сеть или блокировщик.';}
</script></body></html>`;
}

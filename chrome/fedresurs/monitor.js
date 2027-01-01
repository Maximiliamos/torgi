"use strict";
const base = "https://fedresurs.ru/biddings";
const catalog = base + "?onlyAvailableToParticipate=true";
const out = document.getElementById("state");
const delay = ms => new Promise(resolve=>setTimeout(resolve,ms));
let stop = null, last = 0, current = null, phase = "";
const tabs = new Map();
document.getElementById("stop").onclick = ()=>{stop={error:"operator_stop"}};
chrome.webRequest.onCompleted.addListener(r=>{
  if (![...tabs.values()].includes(r.tabId)) return;
  if ([401,403,429,451].includes(r.statusCode)) {
    const path = new URL(r.url).pathname;
    stop = {error:"refusal",code:r.statusCode,resource:r.type,phase,
      endpoint:path.startsWith("/backend/biddings")?"biddings_api":path.startsWith("/biddings")?"document":"other"};
  }
}, {urls:["https://fedresurs.ru/*"]});
async function post(data) {
  const response = await fetch("http://127.0.0.1:18461/step",{
    method:"POST",headers:{"Content-Type":"application/json","X-BankrotAI":localKey},
    body:JSON.stringify(data),signal:AbortSignal.timeout(60000)
  });
  if (!response.ok) throw Error("local_" + response.status);
  return response.json();
}
function snapshot(kind, action, previous) {
  const clean = n => (n?.innerText || n?.textContent || "").replace(/\s+/g," ").trim();
  const all = (root,sel)=>[...root.querySelectorAll(sel)];
  const text = document.body?.innerText || "";
  if (/подтвердите,? что вы не робот|доступ (ограничен|запрещ[её]н)|access denied|too many requests/i.test(text.slice(0,800)) ||
      document.querySelector("iframe[src*='captcha']")) return {error:"challenge"};
  const exact=n=>n && /^Загрузить ещ[её]$/i.test(clean(n));
  const buttons=all(document,"*").filter(n=>n.childElementCount===0&&exact(n)&&n.getClientRects().length);
  const more=buttons.find(n=>getComputedStyle(n).visibility==="visible") ||
    all(document,"button,a,span,div,[role=button]").reverse().find(n=>n.childElementCount<4&&exact(n)&&n.getClientRects().length);
  const chain=[];
  for(let n=more;n&&chain.length<5;n=n.parentElement) chain.push([n.tagName,n.className, getComputedStyle(n).cursor]);
  if (action) {
    if (!more || more.disabled) return {error:"no_more_button",chain};
    more.scrollIntoView({block:"center"});
    const rect=more.getBoundingClientRect();
    const target=document.elementFromPoint(rect.x+rect.width/2,rect.y+rect.height/2);
    if(!target||!exact(target)) return {error:"more_obstructed",chain,tag:target?.tagName,cls:target?.className};
    target.click(); return null;
  }
  const title = document.title;
  const total = text.match(/Найдено записей\s*([0-9][0-9 \u00a0]*)/i)?.[1]?.replace(/\s/g,"");
  if (kind==="catalog") {
    const entries=all(document,".u-card-result__wrapper .number-wrapper .number a.underlined[href^='/biddings/']");
    if(entries.length<=previous) return null;
    const checks=all(document,"input[type=checkbox],[role=checkbox],fedresurs-checkbox,mat-checkbox,.checkbox").map(n=>({
      name:clean(n.closest("label")||n.parentElement).slice(0,120),active:n.checked||n.getAttribute("aria-checked")==="true"
    }));
    return {title, url:location.href,total,checks,chain,more:!!more,observed:entries.length,
      labels:text.split(/\n/).map(x=>x.trim()).filter(x=>/найдено|всего|участие|загрузить|показать еще/i.test(x)).slice(0,8),
      controls:all(document,"button,a,[role=button]").map(clean).filter(x=>/загрузить|ещ[её]|далее/i.test(x)).slice(-4),
      links:entries.slice(previous).map(a=>[a.getAttribute("href"),clean(a)])};
  }
  const cards=all(document,"bidding-lot-card");
  if(cards.length<=previous) return null;
  function fields(root) {
    const pairs={};
    for (const n of all(root,".info-item")) {
      if(root===document && n.closest("bidding-lot-card")) continue;
      const key=clean(n.querySelector(".info-item-name")).replace(/:$/,"");
      if (!["Начальная цена","Текущая цена","Прием заявок","Приём заявок","Период торгов","Вид торгов"].includes(key)) continue;
      const val=clean(n.querySelector(".info-item-value"));
      if(key in pairs && pairs[key]!==val) return {conflict:true};
      pairs[key]=val;
    }
    return pairs;
  }
  return {title,url:location.href,total,more:!!more,observed:cards.length,fields:fields(document),
    full:document.querySelector("a[href$='/lots']")?.getAttribute("href"),
    lots:cards.map(n=>({label:clean(n.querySelector(".lot-item-header-name")),
      status:clean(n.querySelector(".lot-item-status-name")),fields:fields(n),
      classifiers:all(n,".lot-item-classifiers-element").map(clean),
      description:clean(n.querySelector(".lot-item-tradeobject")).slice(0,32000)}))};
}
async function run(step) {
  phase=step.kind;
  if (step.kind==="catalog"?step.url!==catalog:!/^https:\/\/fedresurs\.ru\/biddings\/[a-f0-9-]{36}(\/lots)?$/.test(step.url))
    throw Error("url");
  let key = step.kind==="catalog"?"catalog":"card";
  if(!tabs.has(key)) tabs.set(key,(await chrome.tabs.create({url:"about:blank",active:false})).id);
  current=tabs.get(key);
  await delay(Math.max(0,last+2200-Date.now()));
  if(stop) return stop;
  const existing=await chrome.tabs.get(current);
  if(tabs[key+"Url"] && existing.url!==tabs[key+"Url"]) throw Error("tab_changed");
  const inject=async click=>(await chrome.scripting.executeScript({target:{tabId:current},func:snapshot,
    args:[step.kind,click,step.previous||0]}))[0].result;
  last=Date.now();
  if(step.previous) {
    if(existing.url!==step.url) throw Error("continuation_url");
    const result=await inject(true);
    if(result) return result;
  } else {
    tabs[key+"Url"]=step.url;
    await chrome.tabs.update(current,{url:step.url});
  }
  let prior="";
  for(let i=0;i<60;i++){
    await delay(500);
    if(stop) return stop;
    const t=await chrome.tabs.get(current);
    if(t.status!=="complete") continue;
    if(t.url!==step.url) throw Error("unexpected_navigation");
    const doc=await inject(false);
    if(doc?.error) return doc;
    if(!doc) continue;
    const stable=JSON.stringify(doc);
    if(stable===prior) return doc;
    prior=stable;
  }
  return {error:"render_timeout",phase};
}
async function main(){
  let step;
  while (!stop) {
    try {step=await post({start:true});break;} catch {await delay(4000);}
  }
  while(step && !step.done){
    out.textContent=step.report+"\n"+step.url;
    let data;
    try{data=stop||await run(step);}catch(e){data={error:"chrome_failure",phase,detail:String(e.message).slice(0,100)};}
    step=await post(stop||data);
  }
  out.textContent=step?.report||"Остановлено";
  if(!stop && step?.done) {
    setTimeout(()=>location.reload(),15000);
    document.getElementById("stop").textContent="Закрыть монитор для остановки";
  }
}
main().catch(e=>{out.textContent="Остановка. "+e.message;});

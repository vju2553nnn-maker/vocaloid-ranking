// タグ機能の共通部分(ランキングと「曲を探す」で使う)。Supabase の設定は config.js から読む。空のときは TAGS_ON が false。
const h=(tag,cls,text)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(text!=null)e.textContent=text;return e};
const tagHooks={changed:()=>{}};   // タグが変わったときに、各ページが呼びたい処理を入れる
const SB=window.SUPABASE_CONFIG||{}, TAGS_ON=!!(SB.url&&SB.anonKey);
const OFFICIAL_DEFAULT=["作業用","泣ける","ノリノリ","癒やし","神曲"];
const TAGERR={bad_tag:"タグは15文字まで。空白・リンク・使えない言葉は入れられません。",
  free_limit:"自由に入力できるタグは、1つの動画に5種類までです。すでにあるタグには賛成できます。",
  rate_limited:"操作が続いています。少し待ってからお試しください。",
  hidden_tag:"このタグは、通報により、この動画では使えません。",bad_video:"この動画にはタグを付けられません。"};
let sbSession=null;
async function sbSessionGet(){
  if(sbSession&&sbSession.expires_at-60>Date.now()/1000)return sbSession;
  try{const x=JSON.parse(localStorage.getItem("osusume_session")||"null");if(x&&x.expires_at-60>Date.now()/1000)return(sbSession=x)}catch(e){}
  const r=await fetch(SB.url+"/auth/v1/signup",{method:"POST",headers:{apikey:SB.anonKey,"Content-Type":"application/json"},body:"{}"});
  if(!r.ok)throw new Error("auth");
  const j=await r.json();
  sbSession={access_token:j.access_token,expires_at:j.expires_at||Math.floor(Date.now()/1000)+3000};
  try{localStorage.setItem("osusume_session",JSON.stringify(sbSession))}catch(e){}
  return sbSession;
}
async function sbRpc(name,args){
  const s=await sbSessionGet();
  const r=await fetch(SB.url+"/rest/v1/rpc/"+name,{method:"POST",
    headers:{apikey:SB.anonKey,Authorization:"Bearer "+s.access_token,"Content-Type":"application/json"},body:JSON.stringify(args||{})});
  const t=await r.text();
  if(!r.ok){let m="";try{m=JSON.parse(t).message||""}catch(e){}throw new Error(m||"http"+r.status)}
  return t?JSON.parse(t):null;
}
const tagsMap={};            // 動画ID → [{tag,kind,count,mine}]
let popular=null;
const YT_ID=/^[\w-]{11}$/;

async function fetchTags(vids){
  if(!TAGS_ON)return;
  const need=[...new Set(vids)].filter(v=>YT_ID.test(v)&&!(v in tagsMap));
  for(let i=0;i<need.length;i+=100){
    const chunk=need.slice(i,i+100);
    try{
      const res=await sbRpc("get_tags",{p_video_ids:chunk});
      chunk.forEach(v=>{tagsMap[v]=res[v]||[];paintTagline(v)});
    }catch(e){return}
  }
}
function chip(tag,count,pressed,official){
  const b=h("button","tchip"+(official?" off":""));
  b.type="button";b.setAttribute("aria-pressed",String(!!pressed));
  b.append(document.createTextNode(tag));
  if(count!=null)b.append(h("span","c",String(count)));
  return b;
}
function paintTagline(id){
  const tl=document.querySelector('.tagline[data-vid="'+id+'"]');
  if(!tl)return;
  tl.replaceChildren();
  const tags=tagsMap[id]||[];
  tags.slice(0,3).forEach(t=>{
    const c=chip(t.tag,t.count,t.mine,t.kind==="official");
    c.addEventListener("click",()=>tagAction(id,t.tag,!t.mine));
    tl.append(c);
  });
  const b=h("button","tagbtn",tags.length?"タグを編集":"＋ タグを付ける");
  b.type="button";b.addEventListener("click",()=>togglePanel(id));
  tl.append(b);
}
function togglePanel(id){
  const tl=document.querySelector('.tagline[data-vid="'+id+'"]');
  if(!tl)return;
  const old=tl.nextElementSibling;
  if(old&&old.classList.contains("tagpanel")){old.remove();return}
  const p=h("div","tagpanel");
  tl.after(p);
  buildPanel(id,p);
}
function buildPanel(id,p,msg){
  p.replaceChildren();
  const tags=tagsMap[id]||[],mine=new Map(tags.map(t=>[t.tag,t]));
  const offs=(popular&&popular.official?popular.official.map(o=>o.tag):OFFICIAL_DEFAULT);
  p.append(h("h4","","おすすめのタグ(押して付ける・外す)"));
  const r1=h("div","trow");
  offs.forEach(name=>{
    const t=mine.get(name),c=chip(name,t?t.count:0,t&&t.mine,true);
    c.addEventListener("click",()=>tagAction(id,name,!(t&&t.mine),p));
    r1.append(c);
  });
  p.append(r1);
  const free=tags.filter(t=>t.kind==="free");
  p.append(h("h4","","自由に付けられたタグ("+free.length+"/5)"));
  const r2=h("div","trow");
  if(!free.length)r2.append(h("span","msub","まだありません"));
  free.forEach(t=>{
    const c=chip(t.tag,t.count,t.mine,false);
    c.addEventListener("click",()=>tagAction(id,t.tag,!t.mine,p));
    const rp=h("button","rep","通報");rp.type="button";rp.title="不適切なタグとして通報";
    rp.addEventListener("click",async()=>{try{await sbRpc("report_tag",{p_video_id:id,p_tag:t.tag});rp.textContent="通報済み";rp.disabled=true}catch(e){rp.textContent="失敗"}});
    r2.append(c,rp);
  });
  p.append(r2);
  const form=h("form","trow");
  const inp=h("input");inp.type="text";inp.maxLength=15;inp.placeholder="自由に入力(15文字まで)";inp.setAttribute("aria-label","自由に入力するタグ");
  const add=h("button","more","追加");add.type="submit";add.style.cssText="width:auto;margin:0";
  form.append(inp,add);
  form.addEventListener("submit",ev=>{ev.preventDefault();const v=inp.value.trim();if(v)tagAction(id,v,true,p)});
  p.append(form);
  p.append(h("p","msub","タグは公開されます。ひどい内容は「通報」してください。"));
  if(msg)p.append(h("p","tagmsg",msg));
}
async function tagAction(id,tag,on,panel){
  try{
    await sbRpc(on?"add_tag":"remove_my_tag",{p_video_id:id,p_tag:tag});
    delete tagsMap[id];await fetchTags([id]);
    popular=null;tagHooks.changed();
    if(panel&&panel.isConnected)buildPanel(id,panel);
  }catch(e){
    const k=Object.keys(TAGERR).find(k=>String(e.message).includes(k));
    if(panel&&panel.isConnected)buildPanel(id,panel,TAGERR[k]||"できませんでした。しばらくしてからお試しください。");
  }
}


async function getPopular(){
  if(!popular){try{popular=await sbRpc("popular_tags")}catch(e){return null}}
  return popular;
}

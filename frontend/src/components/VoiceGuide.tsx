import Glyph from "./Glyph";
import { useEffect, useRef, useState } from "react";
import { guide } from "../lib/guide";
import { parseRoute, homeHref } from "../lib/nav";
import { fetchMap, sensoryRehearse, sensoryPerceive, fetchMaps } from "../lib/api";
import { groupSpaces, spaceLabel, type SpaceItem } from "../lib/spaces";
import { userHref } from "../lib/nav";
import { speak, stopSpeech, speechSupported } from "../lib/speech";
import { useVoiceInput } from "../lib/useVoiceInput";
import "./VoiceGuide.css";

const intro = "输入场所或问题后按回车。按 Tab 可语音输入。可以说，去模拟图书馆，或问附近有什么。";
const label = (s: SpaceItem) => s.isUpload ? s.map.title + " " + s.floorLabel : spaceLabel(s);

export default function VoiceGuide() {
  const dialog = useRef<HTMLDialogElement>(null);
  const field = useRef<HTMLInputElement>(null);
  const results = useRef<HTMLDivElement>(null);
  const [items,setItems] = useState<SpaceItem[]>([]);
  const [ready,setReady] = useState(false);
  const [query,setQuery] = useState("");
  const [matches,setMatches] = useState<SpaceItem[]>([]);
  const [message,setMessage] = useState(intro);
  const [ai,setAI] = useState(false);
  const personalKey=useRef<HTMLInputElement>(null);
  const [waiting,setWaiting]=useState(false);
  async function askPersonal(){
    const key=personalKey.current?.value.trim();
    if(!key || !query.trim()){tell("请先填写问题和自己的 API Key。");return;}
    if(waiting)return;
    const route=parseRoute(location.hash);
    const id=route.name==="user"||route.name==="pro"?route.mapId:items.length===1?items[0].map.id:null;
    if(!id){tell("请先打开一张地图。");return;}
    const current=++ticket.current;
    const active=()=>dialog.current?.open && current===ticket.current;
    const here=guide.observer?.map_id===id?guide.observer.observer:null;
    setWaiting(true);tell("正在理解问题…");
    try{
      const doc=await fetchMap(id);
      if(!active())return;
      const rooms=doc.spaces.filter(s=>!s.suppressed).slice(0,120).map(s=>[s.id,s.name,s.kind]);
      const facilities=doc.facilities.slice(0,100).map(x=>[x.id,x.name,x.kind]);
      const r=await fetch("https://api.deepseek.com/chat/completions",{
        method:"POST",credentials:"omit",redirect:"error",referrerPolicy:"no-referrer",
        signal:AbortSignal.timeout(24000),headers:{Authorization:"Bearer "+key,"Content-Type":"application/json"},
        body:JSON.stringify({model:"deepseek-flash",thinking:{type:"disabled"},max_tokens:300,
          response_format:{type:"json_object"},messages:[
          {role:"system",content:"只将问题归类为 JSON 对象。intent 取 current 当前位置、neighbors 相邻、direction 目标方位、describe 介绍、path 路线、facility 设施或 unsupported。仅按清单填 space_id、to_space_id（路线终点）、facility_id，未用字段省略。绝不推断实时状态、设施或通行。"},
          {role:"user",content:JSON.stringify({rooms,facilities,here:here?.space_id,question:query.slice(0,500)})}]})});
      if(!active())return;
      if(!r.ok){tell("DeepSeek 请求未成功，请检查密钥、余额和网络。");return;}
      const parsed=JSON.parse((await r.json()).choices[0].message.content);
      const answer=await fetch("/api/maps/"+encodeURIComponent(id)+"/sensory/resolve",{
        method:"POST",headers:{"Content-Type":"application/json"},
        body:JSON.stringify({parsed,question:query.slice(0,500),space_id:here?.space_id,heading_deg:here?.heading_deg??0})});
      if(!answer.ok)throw Error();
      const result=await answer.json();
      if(active())tell(result.speech);
    }catch{if(active())tell("无法核实回答，请使用地图向导或检查网络。");}
    finally{setWaiting(false);if(personalKey.current)personalKey.current.value="";}
  }
  const [audio,setAudio] = useState(true);
  const [failed,setFailed] = useState(false);
  const target = useRef<{map:string;room:string;origin?:string}>();
  const afterClose = useRef("");
  const choices = useRef<{map:string;ids:string[]}>();
  const scope = useRef<SpaceItem[]>([]);
  const previous = useRef("");
  const pending = useRef(false);
  const ticket = useRef(0);
  const voice = useVoiceInput(setQuery);
  const read = (s:string) => { if(audio) speak(s); };
  const tell = (s:string) => { setMessage(s); read(s); if(s!==intro)previous.current=s; };

  useEffect(()=>{
    const open = async () => {
      const el = dialog.current;
      if(!el || el.open) return;
      const id = ++ticket.current;
      scope.current=[]; setMatches([]); setQuery(""); setReady(false); setFailed(false);
      el.showModal(); field.current?.focus(); tell(intro);
      try {
        const maps = await fetchMaps();
        if(id !== ticket.current) return;
        setItems(groupSpaces(maps).flatMap(g=>g.items)); setReady(true);
      } catch {
        if(id === ticket.current) { setFailed(true); tell("空间库加载失败，请重试。"); }
      }
    };
    const key = (e:KeyboardEvent) => {
      if(e.altKey && e.shiftKey && e.code==="KeyV" && !e.repeat) {
        e.preventDefault(); if(dialog.current?.open) dialog.current.close(); else void open();
      }
    };
    const close = () => dialog.current?.close();
    window.addEventListener("mapsense-guide",open);
    window.addEventListener("keydown",key);
    window.addEventListener("hashchange",close);
    return ()=>{window.removeEventListener("mapsense-guide",open);window.removeEventListener("keydown",key);window.removeEventListener("hashchange",close);};
  },[audio]);

  useEffect(()=>{
    if(dialog.current?.open && voice.error) { tell(voice.error); field.current?.focus(); }
  },[voice.error]);
  useEffect(()=>{
    if(dialog.current?.open && !voice.listening && voice.transcript) {
      field.current?.focus(); tell("识别到"+voice.transcript+"。按回车确认操作。");
    }
  },[voice.listening,voice.transcript]);

  useEffect(()=>{
    if(ready && pending.current && dialog.current?.open){pending.current=false;search();}
  },[ready]);
  async function search(){
    if(voice.listening){ voice.stop(); return; }
    if(ready)ticket.current++;
    if(!ready){pending.current=!failed;tell(failed?"空间库加载失败，请重试。":"正在加载空间库，加载后自动搜索。");return;}
    const normalize=(s:string)=>s.replace(/[，。？！\s]/g,"").replace(/^我想去|^我要去|^搜索/,"").replace(/武大(?!学)/g,"武汉大学").replace(/([一二三四五六七八九1-9])楼/g,"$1层").replace(/[1-9](?=层)/g,n=>"一二三四五六七八九"[Number(n)-1]).toLowerCase();
    const lookup=(raw:string)=>{
      const q=normalize(raw).replace(/^(带我去|帮我打开|帮我进入|打开|进入|探索|去)/,"").replace(/总馆/g,"").replace(/的(?=.{1,2}层$)/,"");
      return items.filter(s=>[label(s),s.map.title].some(n=>normalize(n).replace(/总馆/g,"").includes(q)));
    };
    let found=lookup(query);
    const route=parseRoute(location.hash);
    const map=route.name==="user"||route.name==="pro"?route.mapId:(items.length===1?items[0].map.id:null);
    const cmd=normalize(query);
    const token=ticket.current;
    const active=()=>token===ticket.current && dialog.current?.open;
    const reply=(s:string)=>{if(active()){setMatches([]);tell(s);field.current?.focus();field.current?.select();}};
    const go=(dest:string)=>{dialog.current?.close();location.hash=dest;};
    if(/^(返回首页|回到首页|回首页|首页)$/.test(cmd)){target.current=undefined;go(homeHref());return;}
    if(/^(重复|再说一遍|重复播报)$/.test(cmd)){reply(previous.current||intro);return;}
    if(/^(停止|停止朗读|停止播报)$/.test(cmd)){stopSpeech();return;}
    if(/^(打开)?空间库$/.test(cmd)){go("#/library");return;}
    if(/^(帮我进入|进入|去|换到|切换到)?[一二三四五六七八九]层$/.test(cmd)){
      const building=items.find(s=>s.map.id===map)?.map.building;
      const pool=scope.current.length?scope.current:items.filter(s=>!building||s.map.building===building);
      found=pool.filter(s=>normalize(s.floorLabel)===cmd.slice(-2));
    }
    if(map && cmd && !found.length){
      const modes=[["高对比","high_contrast"],["大字","large_print"],["简化","simplified"],["触觉","tactile"],["标准地图","standard"]];
      const mode=modes.find(([name])=>cmd.includes(name));
      if(mode){
        window.dispatchEvent(new CustomEvent("guide-profile",{detail:mode[1]}));
        go(userHref(map,"accessible"));return;
      }
      if(/^(进入探索|开始探索|空间探索|继续探索)$/.test(cmd)){go(userHref(map,"explore"));return;}
      const here=guide.observer?.map_id===map?guide.observer:null;
      try {
        if(/附近|周围|我在哪|当前位置|我在什么/.test(cmd)){
          const p=here??await sensoryPerceive(map,{});
          reply((here?"当前模拟位置。":"地图默认起点。")+(p.speech||"暂无位置描述。"));return;
        }
        const doc=await fetchMap(map);
        if(!active())return;
        const rooms=doc.spaces.filter(s=>!s.suppressed && s.name?.trim());
        if(/有哪些房间|有哪些空间|这一层有什么|房间列表/.test(cmd)){
          reply("本层有名称的空间包括"+([...new Set(rooms.map(s=>s.name))].join("、")||"暂无记录"));return;
        }
        const path=/预演|怎么去|怎么走|怎么到|路线|去那里|去那儿/.test(cmd);
        const name=cmd.replace(/^(请|帮我|带我|我要|我想|找一下|找到|查找|定位|找|去|到|看看|预演一下|预演|怎么去|怎么到|进入)+/,"").replace(/在哪里|在哪|怎么走|的路线|怎么去|怎么到/g,"");
        let hits=rooms.filter(s=>name && normalize(s.name!).includes(name));
        const ordinal=cmd.match(/^第([一二三四五六七八九1-9])个$/);
        if(ordinal && choices.current?.map===map){
          const index=Number(ordinal[1])||"一二三四五六七八九".indexOf(ordinal[1])+1;
          hits=rooms.filter(s=>s.id===choices.current?.ids[index-1]);
        }
        if(!hits.length && path && /那里|那儿|过去|预演一下$|^预演$|^怎么走$/.test(cmd) && target.current?.map===map)
          hits=rooms.filter(s=>s.id===target.current?.room);
        if(hits.length>1){
          choices.current={map,ids:hits.map(s=>s.id)};
          reply("有多个匹配，请说第几个。"+hits.map((s,i)=>(i+1)+"，"+s.name+"，编号"+s.id.split("-").pop()).join("。"));return;
        }
        if(hits.length===1){
          const room=hits[0];
          const origin=here?.observer.space_id ?? (target.current?.map===map ? target.current.origin : undefined);
          target.current={map,room:room.id,origin};
          if(path){
            const p=here??await sensoryPerceive(map,origin?{space_id:origin}:{});
            if(!active())return;
            const rep=await sensoryRehearse(map,p.observer.space_id,room.id);
            if(!active())return;
            if(!rep.possible){reply("无法预演。"+(rep.reason||"缺少连接数据。"));return;}
            guide.preview={map,target:room.id,result:rep};
            window.dispatchEvent(new Event("guide-preview"));
            previous.current=rep.speech||"预演已生成";
            go(userHref(map,"explore"));return;
          }
          guide.selection={map,room:room.id};
          window.dispatchEvent(new Event("guide-select"));
          previous.current="已在地图选中"+room.name+"。可再次打开向导说，预演去那里。";
          afterClose.current=previous.current;go(userHref(map,"know"));return;
        }
        if(ai && /什么|哪|吗|如何|多少|怎么|距离|有没有|能否/.test(cmd)){
          tell("正在根据地图回答。");
          const response=await fetch("/api/voice/maps/"+encodeURIComponent(map)+"/ask",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({question:query,...(here?{space_id:here.observer.space_id,heading_deg:here.observer.heading_deg}:{})})});
          const data=await response.json();
          reply(response.ok && data.speech?data.speech:"模型暂不可用。可以问附近有什么，或查找房间。");return;
        }
        if(!ai){reply("没有找到明确匹配。可以问本层有哪些空间，或说出完整的房间名。");return;}
      }catch{reply("地图数据暂不可用，请重试。");return;}
    }
    if(!found.length && ai){
      const id=++ticket.current;
      tell("正在理解指令。");
      try {
        const response=await fetch("/api/voice/intent",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({text:query})});
        const data=await response.json();
        if(id!==ticket.current || !dialog.current?.open)return;
        if(!response.ok) {tell(response.status===403?"个人模型未启用，请直接输入场所和楼层。":"未能理解指令，请重新输入。");return;}
        found=lookup(data.query);
      } catch {if(id===ticket.current)tell("语音助手暂不可用，请重新输入。");return;}
    }
    if(found.length===1 && query.trim()){
      dialog.current?.close();
      const dest=userHref(found[0].map.id,"explore");
      if(location.hash===dest)requestAnimationFrame(()=>document.querySelector<HTMLElement>(".sens-stage")?.focus());
      else location.hash=dest;
      return;
    }
    scope.current=found;setMatches(found);
    if(!found.length){field.current?.focus();tell("空间库中没有匹配的场所，请换个名称或清空后按回车。");return;}
    const hint="找到"+found.length+"项。上下键选楼层，回车进入探索。";
    setMessage(hint);
    requestAnimationFrame(()=>{
      results.current?.querySelector("button")?.focus();
      read(hint+label(found[0]));
    });
  }
  return <><button className="guide-float guide-entry" aria-label="AI 空间向导" aria-haspopup="dialog" aria-keyshortcuts="Alt+Shift+V" title="AI 空间向导  Alt + Shift + V" onClick={()=>window.dispatchEvent(new Event("mapsense-guide"))}><Glyph name="assistant"/></button><dialog className="voice-guide" ref={dialog} aria-labelledby="vg-title" aria-describedby="vg-status"
    onClose={()=>{if(personalKey.current)personalKey.current.value="";pending.current=false;ticket.current++;voice.cancel();voice.clear();stopSpeech();if(afterClose.current){read(afterClose.current);afterClose.current="";}}}
    onKeyDown={e=>{if(e.key==="Escape"){e.stopPropagation();stopSpeech();voice.cancel();}}}>
    <header><h2 id="vg-title"><Glyph name="assistant"/>AI 空间向导</h2><button aria-label="关闭向导" title="关闭向导" onClick={()=>dialog.current?.close()}><Glyph name="close"/></button></header>
    <p role="status" id="vg-status">{voice.listening?"正在聆听，再按一次结束":message===intro?<><span aria-hidden="true">想去哪里？也可以问我周围有什么。</span><span className="ms-hidden">{intro}</span></>:message}</p>
    <form onSubmit={e=>{e.preventDefault();search();}}>
      <label className="ms-hidden" htmlFor="vg-query">说出目的地或提出问题</label>
      <input id="vg-query" ref={field} value={query} placeholder="输入地点或问题" onChange={e=>{pending.current=false;if(ready)ticket.current++;setQuery(e.target.value);setMatches([]);}}/>
      <button type="button" aria-label={voice.listening?"结束语音输入":"语音输入"} title={voice.supported?"语音输入":"请使用键盘输入"} aria-pressed={voice.listening} disabled={!voice.supported} onClick={()=>{
        stopSpeech(); if(voice.listening){voice.stop();return;}
        voice.clear();setMatches([]);voice.start();
      }}><Glyph name={voice.listening?"stop":"mic"}/></button>
      <button type="submit" aria-label="确认" title="发送" disabled={voice.listening}><Glyph name="send"/></button>
      {failed && <button type="button" onClick={()=>{dialog.current?.close();setTimeout(()=>window.dispatchEvent(new Event("mapsense-guide")),50);}}>重试</button>}
    </form>
    <div ref={results} className="vg-results" role="group" aria-label="选择楼层">
      {matches.map((item,i)=><button key={item.map.id} onFocus={()=>read(label(item)+"，按回车进入探索，方向键移动，空格重播")}
        onKeyDown={e=>{
          if(!["ArrowDown","ArrowUp","Home","End"].includes(e.key))return;
          e.preventDefault();
          const j=e.key==="Home"?0:e.key==="End"?matches.length-1:i+(e.key==="ArrowDown"?1:-1);
          results.current?.querySelectorAll("button")[Math.max(0,Math.min(j,matches.length-1))]?.focus();
        }} onClick={()=>{
          stopSpeech();dialog.current?.close();
          const dest=userHref(item.map.id,"explore");
          if(location.hash===dest) requestAnimationFrame(()=>document.querySelector<HTMLElement>(".sens-stage")?.focus());
          else location.hash=dest;
        }}>{label(item)}　进入探索</button>)}
    </div>
    <footer>
    {speechSupported()?<button aria-pressed={audio} onClick={()=>{stopSpeech();setAudio(!audio);if(!audio)speak(message);}}><Glyph name="audio"/>{audio?"朗读开":"朗读关"}</button>:<p>浏览器不支持朗读，可使用读屏软件。</p>}
    <button onClick={()=>read(message)}><Glyph name="repeat"/>重播</button>
    <button onClick={stopSpeech}><Glyph name="stop"/>停止朗读</button>
    </footer>
    <details><summary>个人 API 设置 · 可选</summary>
    <p>请先在上方输入问题。仅点击下方按钮时，浏览器会将问题、模拟位置与空间设施清单直接发给 DeepSeek，使用个人额度。密钥在请求结束或关闭向导时清空。请确认获准使用外部模型和相关数据。</p>
    <input ref={personalKey} type="password" autoComplete="off" aria-label="个人 DeepSeek API Key" placeholder="DeepSeek API Key" style={{width:"100%",padding:10}}/>
    <button type="button" disabled={waiting} onClick={askPersonal}>用个人额度提问一次</button>
    </details>
    <details><summary>设置与快捷键{ai?" · DeepSeek 已启用":""}</summary>
    <label><input style={{display:"inline",width:"auto"}} type="checkbox" checked={ai} onChange={e=>setAI(e.target.checked)}/> 允许服务端已配置的 DeepSeek 处理未匹配的指令和地图问答（发送问题和相关空间信息，可能计费）</label>
    <p>Alt + Shift + V 唤起 · Esc 关闭</p></details>
  </dialog></>;
}

#!/usr/bin/env node
// Read Telegram Web dialog folders through its authenticated local CDP page.
// Read only: this bridge never clicks send controls or changes Telegram data.
import { readFileSync } from 'node:fs';

const expression = String.raw`(async()=>{
  const root=window.rootScope;
  const storage=root?.managers?.filtersStorage;
  if(!storage?.getFilters) throw new Error('Telegram Web folder store unavailable');
  const chatsRaw=await root.managers.appChatsManager.getChats();
  const chats=Array.isArray(chatsRaw)?chatsRaw:Object.values(chatsRaw||{});
  const usersRaw=await root.managers.appUsersManager.getUsers();
  const users=Array.isArray(usersRaw)?usersRaw:Object.values(usersRaw||{});
  const byId=new Map();
  for(const item of [...chats,...users]){
    const id=String(item?.id??item?.channel_id??item?.chat_id??'');
    if(id) byId.set(id,item);
  }
  const filters=await storage.getFilters();
  const getId=p=>String(p?.channel_id??p?.chat_id??p?.user_id??'');
  return Object.values(filters).filter(f=>f.id>1).map(f=>{
    const peers=[...(f.include_peers||[]),...(f.pinned_peers||[])];
    const memberIds=[...new Set(peers.map(getId).filter(Boolean))];
    const members=peers.map(p=>{
      const id=getId(p);
      const item=byId.get(id);
      if(!item)return null;
      const type=item._||item.type||'';
      const username=item.username||'';
      const name=[item.first_name,item.last_name].filter(Boolean).join(' ')||item.title||username||id;
      const isGroup=/channel|chat/i.test(type)||Boolean(item.title);
      return isGroup?{id,username,name,type}:null;
    }).filter(Boolean);
    return {id:f.id,title:f.title?.text||String(f.title||''),emoticon:f.emoticon||'',kind:f._||'',members};
  }).filter(f=>f.members.length);
})()`;

const pages=await (await fetch('http://127.0.0.1:9333/json/list')).json();
const page=pages.find(p=>p.type==='page'&&new URL(p.url).hostname==='web.telegram.org');
if(!page) throw new Error('Telegram Web page is unavailable on local CDP');
const ws=new WebSocket(page.webSocketDebuggerUrl);
await new Promise((resolve,reject)=>{ws.onopen=resolve;ws.onerror=reject;setTimeout(()=>reject(new Error('CDP connection timeout')),8000)});
const timeout=setTimeout(()=>{ws.close();throw new Error('folder query timeout')},12000);
const result=new Promise((resolve,reject)=>{ws.onmessage=event=>{const message=JSON.parse(event.data);if(message.id!==1)return;if(message.error)return reject(new Error(message.error.message||'CDP error'));resolve(message.result?.result?.value)};ws.onerror=reject});
ws.send(JSON.stringify({id:1,method:'Runtime.evaluate',params:{expression,returnByValue:true,awaitPromise:true}}));
try { const folders=await result; clearTimeout(timeout); ws.close(); console.log(JSON.stringify({folders})); }
catch(error){clearTimeout(timeout);ws.close();throw error;}

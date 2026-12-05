"""Measure request classes and stream timing only; no URLs, credentials or payloads."""
import asyncio,json,os,time,sys
from collections import Counter
import aiohttp,websockets

async def main():
 number=sys.argv[1] if len(sys.argv)>1 else "87"
 assert number.isdecimal()
 async with aiohttp.ClientSession() as http:
  async with http.get("http://127.0.0.1:9222/json/list") as r:
   pages=await r.json()
  page=next(x for x in pages if x.get("type")=="page" and x.get("url","").startswith("https://chatgpt.com/"))
  async with websockets.connect(page["webSocketDebuggerUrl"],max_size=16*1024*1024) as ws:
   pending={}; mid=0; items={}; start=time.monotonic(); counts=Counter()
   marks=[]
   async def reader():
    async for raw in ws:
     m=json.loads(raw)
     if "id" in m:
      f=pending.pop(m["id"],None)
      if f and not f.done():f.set_result(m)
      continue
     p=m.get("params",{}); event=m.get("method"); rid=p.get("requestId")
     now=time.monotonic()-start
     if event=="Runtime.bindingCalled" and p.get("name")=="labWebStart": marks.append(float(p["payload"]))
     if event=="Network.requestWillBeSent":
      kind=p.get("type","Other")
      method=p.get("request",{}).get("method","")
      items[rid]={"kind":kind,"method":method,"received_s":now,"network_start_s":p["wallTime"]-epoch}
      counts[kind]+=1
     elif rid in items:
      item=items[rid]
      if event=="Network.responseReceived":
       response=p.get("response",{})
       if response.get("status") in (401,403,429): print(json.dumps({"retry_after":next((str(v)[:80] for k,v in response.get("headers",{}).items() if k.lower()=="retry-after"),None),"restricted_status":response["status"],"resource_type":item["kind"],"method":item["method"]}),flush=True)
       item.update(mime=response.get("mimeType",""),status=response.get("status"),headers_at=now)
      elif event=="Network.dataReceived":
       item.setdefault("first_data",now)
       item["last_data"]=now
      elif event=="Network.loadingFinished":
       item["finished"]=now
       item["bytes"]=p.get("encodedDataLength",0)
      elif event=="Network.loadingFailed":
       item["failed"]=True
   task=asyncio.create_task(reader())
   async def cdp(method,params=None):
    nonlocal mid
    mid+=1
    f=asyncio.get_running_loop().create_future()
    pending[mid]=f
    await ws.send(json.dumps(dict(id=mid,method=method,params=params or {})))
    response=await asyncio.wait_for(f,5)
    if "error" in response:raise RuntimeError(method)
    return response.get("result")
   try:
    await cdp("Network.enable",{"maxPostDataSize":0})
    prompt=f"What is {number} plus 13? Reply with only the digits."
    answer=str(int(number)+13)
    js="""(()=>{const prompt=PROMPT,answer=ANSWER;
     const deadline=Date.now()+100000;
     const observer=new MutationObserver(check);
     function check(){
       if(Date.now()>deadline){observer.disconnect();return}
       // The user and assistant can be in separate turn containers.
       const users=[...document.querySelectorAll('[data-message-author-role=user]')];
       const user=users.at(-1);
       const turns=document.querySelectorAll('[data-turn-key]');
       const turn=[...turns].reverse().find(el=>el.innerText.includes(prompt));
       const hasUser=user && user.innerText.includes(prompt);
       const after=hasUser ? [...document.querySelectorAll('[data-message-author-role=assistant]')]
          .filter(n=>user.compareDocumentPosition(n)&Node.DOCUMENT_POSITION_FOLLOWING) : [];
       if (turn) after.push(turn);
       for(const region of after){
         const nodes=region.querySelectorAll('.markdown,[data-message-author-role=assistant]');
         for(const node of nodes.length ? nodes : [region]){
           const txt=node.innerText.trim();
           const match=txt.match(/ChatGPT said:\\s*([0-9]+)$/);
           const value=match ? match[1] : txt;
           const r=node.getBoundingClientRect();
           if(!node.isConnected || r.width<=0 || r.height<=0 || r.right<=0 ||
              r.left>=innerWidth || getComputedStyle(node).visibility!=='visible' ||
              !value || !answer.startsWith(value)) continue;
           observer.disconnect();
           labWebStart(String(performance.timeOrigin+performance.now()));
           return;
         }
       }
     }
     observer.observe(document,{subtree:true,characterData:true,childList:true});
     setTimeout(()=>observer.disconnect(),100000);
    })()""".replace("PROMPT",json.dumps(prompt)).replace("ANSWER",json.dumps(answer))
    await cdp("Runtime.enable")
    await cdp("Runtime.addBinding",{"name":"labWebStart"})
    hook=await cdp("Page.addScriptToEvaluateOnNewDocument",{"source":js})
    await cdp("Runtime.evaluate",{"expression":js})
    items.clear();counts.clear();start=time.monotonic(); epoch=time.time()
    key=os.environ["W2A_API_KEYS"].split(",")[0]
    async with http.post("http://127.0.0.1:8080/v1/chat/completions",
        headers={"Authorization":"Bearer "+key,"X-Lab-Web-Start":"timing"},
        json={"model":"GPT-6.2-shadow-instant","messages":[{"role":"user","content":prompt}],"stream":True},
        timeout=aiohttp.ClientTimeout(total=100)) as response:
     t_headers=time.monotonic()-start; first=None; result=""; done=False; finish=None
     async for line in response.content:
      if not line.startswith(b"data: "):continue
      if line.strip()==b"data: [DONE]":done=True;continue
      try:
       body=json.loads(line[6:])
       if "error" in body: raise RuntimeError("API stream error")
       choice=body["choices"][0]
       delta=choice.get("delta",{}).get("content","")
       if delta and first is None:first=time.monotonic()-start
       result+=delta
       if choice.get("finish_reason"):finish=choice["finish_reason"]
      except (KeyError,ValueError,TypeError):pass
     total=time.monotonic()-start
     print(json.dumps({"http":response.status,"api_headers_s":round(t_headers,3),"api_first_content_s":round(first,3) if first is not None else None,"total_s":round(total,3),"correct":result.strip()==answer,"done":done,"finish":finish,"request_counts":dict(counts)},ensure_ascii=False),flush=True)
     print(json.dumps({"client_epoch":epoch,"web_epoch_ms":min(marks) if marks else None}),flush=True)
     streams=[v for v in items.values() if v.get("mime") in ("text/event-stream","application/x-ndjson")]
     for v in streams:
      print(json.dumps({"stream_metadata":{k:round(x,3) if isinstance(x,float) else x for k,x in v.items()}},ensure_ascii=False),flush=True)
     if response.status != 200 or result.strip()!=answer or not done or len(streams)!=1 or streams[0].get("status")!=200 or any(v.get("status") in (401,403,429) for v in items.values()): raise RuntimeError("incomplete or restricted sample")
   finally:
    await cdp("Network.disable")
    task.cancel();await asyncio.gather(task,return_exceptions=True)
asyncio.run(main())
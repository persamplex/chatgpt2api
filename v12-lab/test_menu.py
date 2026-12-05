"""Loopback HTTP -> serialized real composer -> test button -> loopback echo."""
import asyncio, json, statistics, subprocess, time
from pathlib import Path
import aiohttp, websockets
from aiohttp import web
from chatgpt_web2api.cdp_driver import CDPDriver
import chatgpt_web2api.chatgpt_dom as dom
assert Path(dom.__file__).parent == Path("/app/chatgpt_web2api")

async def main():
    rows = []
    waiting = {}
    lock = asyncio.Lock()
    driver = CDPDriver(tab_mode="adopt")
    page = """<textarea id="prompt-textarea"></textarea><button onclick="const e=document.querySelector('textarea');fetch('/echo',{method:'POST',body:e.value});e.value=''">Send</button>"""
    async def index(request):
        return web.Response(text=page, content_type='text/html')
    async def echo(request):
        stamp = time.perf_counter()
        body = await request.text()
        future = waiting[body]
        future.set_result(stamp)
        return web.Response(text=body)
    async def submit(request):
        start = time.perf_counter()
        body = await request.text()
        async with lock:
            future = waiting[body] = asyncio.get_running_loop().create_future()
            try:
                before = driver._msg_id
                await driver.type_message(body)
                await driver._js_strict("(()=>{document.querySelector('button').click();return true})()")
                arrival = await asyncio.wait_for(future, 2)
                rows.append(dict(ms=(arrival-start)*1000, rounds=driver._msg_id-before))
                return web.Response(text=body)
            finally:
                waiting.pop(body)
    app = web.Application()
    app.router.add_get('/',index)
    app.router.add_post('/echo',echo)
    app.router.add_post('/submit',submit)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner,'127.0.0.1',8765).start()
    proc = subprocess.Popen(['chromium','--headless','--no-sandbox','--disable-gpu','--disable-dev-shm-usage','--user-data-dir=/tmp/v12-controlled','--remote-debugging-port=9222','http://127.0.0.1:8765/'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    try:
        async with aiohttp.ClientSession() as client:
            for _ in range(100):
                try:
                    async with client.get('http://127.0.0.1:9222/json/list') as resp:
                        pages = await resp.json()
                    target = next(x for x in pages if x['type']=='page')
                    break
                except (aiohttp.ClientError, StopIteration):
                    await asyncio.sleep(.1)
            async with websockets.connect(target['webSocketDebuggerUrl']) as ws:
                driver._ws=ws
                reader=asyncio.create_task(driver._reader_loop())
                for _ in range(100):
                    if await driver._js("!!document.querySelector('textarea')"): break
                    await asyncio.sleep(.05)
                from chatgpt_web2api.model_modes import UI
                await driver._js_strict("""(()=>{const b=document.querySelector('button');b.setAttribute('aria-expanded','false'); b.onclick=()=>{b.setAttribute('aria-expanded','true');b.dataset.clicks=String(1+Number(b.dataset.clicks||0))};return true})()""")
                ui=UI(driver)
                for _ in range(2):
                    await ui.open_menu("document.querySelector('button')")
                assert await driver._js_strict("document.querySelector('button').dataset.clicks")=="1"
                reader.cancel()
                await asyncio.gather(reader,return_exceptions=True)
            print(json.dumps({'samples':rows,'memory_peak':int(Path('/sys/fs/cgroup/memory.peak').read_text()),'cpu_stat':Path('/sys/fs/cgroup/cpu.stat').read_text()}))
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        await runner.cleanup()

asyncio.run(main())
from __future__ import annotations
import json, logging, os, secrets, subprocess, sys, threading, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
from app_logging import LOG_FILE, configure_logging

ROOT=Path(__file__).resolve().parent
logger=configure_logging()
HOST="127.0.0.1"; PORT=8765; TOKEN=secrets.token_urlsafe(24)
RUNNING=False
HTML=r"""<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Zoom Attendance</title><style>
:root{color-scheme:dark;--bg:#0b1020;--panel:#131d32;--line:#293752;--muted:#91a0b9;--text:#edf2ff;--accent:#779aff}*{box-sizing:border-box}body{margin:0;background:radial-gradient(ellipse at 20% 0,#1b2d50,transparent 48%),var(--bg);color:var(--text);font:15px/1.5 Segoe UI,system-ui,sans-serif}main{max-width:1160px;margin:auto;padding:30px 20px}h1{font-size:clamp(24px,4vw,34px);margin:0}.muted{color:var(--muted)}.panel{background:var(--panel);border:1px solid var(--line);border-radius:15px;padding:18px;margin:17px 0}.bar{display:flex;gap:9px;flex-wrap:wrap;align-items:center}input,select,button{font:inherit;border:1px solid var(--line);border-radius:9px;padding:10px 12px;background:#0c1528;color:var(--text);min-height:40px}input[type=search]{flex:1;min-width:180px}button{cursor:pointer;background:#1b2b49}button:hover{border-color:var(--accent)}button.primary{background:#3156a6}button:disabled{opacity:.5;cursor:wait}.logs{margin-top:13px;max-height:56vh;overflow:auto;border:1px solid var(--line);border-radius:10px;background:#080e1b}.entry{display:grid;grid-template-columns:155px 78px 1fr;gap:10px;padding:9px 12px;border-bottom:1px solid #1c2940;font:13px/1.45 Consolas,monospace;overflow-wrap:anywhere}.time{color:#8495b3}.level{font-weight:bold}.INFO{color:#78b5ff}.WARNING{color:#f4c76b}.ERROR,.CRITICAL{color:#ff8585}.DEBUG{color:#9ba7bb}.empty{padding:38px;text-align:center;color:var(--muted)}.notice{min-height:22px;color:#6dd6ad;margin-top:9px}.bad{color:#ff9999}.stats{font-size:13px;color:var(--muted);margin-top:10px}@media(max-width:640px){main{padding:18px 11px}.panel{padding:13px}.entry{grid-template-columns:1fr;gap:2px}.logs{max-height:62vh}}</style></head><body><main><h1>Zoom Attendance</h1><p class="muted">Локальная панель управления и журнал событий. Пароли, ссылки и данные встреч не отображаются.</p>
<section class="panel"><div class="bar"><label>Уровень <select id="level"><option value="ALL">Все</option><option>DEBUG</option><option>INFO</option><option>WARNING</option><option>ERROR</option><option>CRITICAL</option></select></label><input id="q" type="search" placeholder="Поиск по журналу…"><button id="refresh">Обновить</button><button id="copy">Копировать всё</button><button id="copyFiltered">Копировать найденное</button><button id="clear">Очистить отображение</button></div><div class="stats" id="stats">Загрузка…</div><div class="logs" id="logs"><div class="empty">Загрузка журнала…</div></div><div class="notice" id="notice" role="status"></div></section>
<section class="panel"><h2 style="font-size:18px;margin:0 0 8px">Ручной запуск</h2><p class="muted">Используется локальный config.json. Автоматическое расписание GitHub Actions продолжает работать отдельно.</p><div class="bar"><select id="meeting"><option value="0">Встреча 1</option></select><button class="primary" id="run">Запустить выбранную встречу</button></div><div id="runNotice" class="notice"></div></section></main>
<script>const token="__TOKEN__", $=x=>document.getElementById(x);let entries=[],hiddenBefore=0;function esc(s){return String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
async function api(path,opts={}){let r=await fetch(path,{...opts,headers:{'Content-Type':'application/json','X-Local-Token':token,...opts.headers}});if(!r.ok)throw Error(await r.text()||('HTTP '+r.status));return r.json()}
function filtered(){let q=$('q').value.toLowerCase(),l=$('level').value;return entries.filter(e=>(l==='ALL'||e.level===l)&&(!q||e.raw.toLowerCase().includes(q)))}
function render(){let rows=filtered();$('stats').textContent=rows.length+' из '+entries.length+' записей';$('logs').innerHTML=rows.length?rows.map(e=>'<div class="entry"><span class="time">'+esc(e.time)+'</span><span class="level '+esc(e.level)+'">'+esc(e.level)+'</span><span>'+esc(e.message)+'</span></div>').join(''):'<div class="empty">Нет записей, соответствующих фильтру.</div>'}
function note(s,bad=false){$('notice').textContent=s;$('notice').className='notice'+(bad?' bad':'')}
async function refresh(){try{entries=(await api('/api/logs')).entries.filter(e=>!hiddenBefore||new Date(e.time.replace(' ','T')).getTime()>hiddenBefore);render()}catch(e){$('logs').innerHTML='<div class="empty">Ошибка загрузки: '+esc(e.message)+'</div>'}}
async function copy(rows){try{let s=rows.map(e=>e.raw).join('\n');if(!s)throw Error('Нет записей для копирования');await navigator.clipboard.writeText(s);note('Скопировано строк: '+rows.length)}catch(e){note('Не удалось скопировать: '+e.message,true)}}
$('level').onchange=render;$('q').oninput=render;$('refresh').onclick=refresh;$('copy').onclick=()=>copy(entries);$('copyFiltered').onclick=()=>copy(filtered());
$('clear').onclick=async()=>{try{hiddenBefore=Date.now();entries=[];render();note('Отображение очищено; файл журнала сохранён.')}catch(e){note('Ошибка: '+e.message,true)}};
$('run').onclick=async()=>{let b=$('run');b.disabled=true;$('runNotice').textContent='Запуск…';try{let d=await api('/api/run',{method:'POST',body:JSON.stringify({index:Number($('meeting').value)})});$('runNotice').textContent=d.message;setTimeout(refresh,600)}catch(e){$('runNotice').textContent='Ошибка: '+e.message}finally{b.disabled=false}};
async function status(){try{let d=await api('/api/status');$('meeting').innerHTML=Array.from({length:d.meetings},(_,i)=>'<option value="'+i+'">Встреча '+(i+1)+'</option>').join('');if(!d.meetings)$('runNotice').textContent='Локальный config.json не найден. Настройте его перед ручным запуском.'}catch(e){$('runNotice').textContent='Статус недоступен'}}
refresh();status();setInterval(refresh,5000);</script></body></html>"""

def entries():
    if not LOG_FILE.exists(): return []
    out=[]
    for line in LOG_FILE.read_text(encoding="utf-8",errors="replace").splitlines()[-5000:]:
        p=line.split(" | ",2)
        out.append({"time":p[0] if len(p)==3 else "","level":p[1].strip() if len(p)==3 else "INFO","message":p[2] if len(p)==3 else line,"raw":line})
    return out

class Handler(BaseHTTPRequestHandler):
    def send_json(self,data,status=200):
        body=json.dumps(data,ensure_ascii=False).encode()
        self.send_response(status);self.send_header("Content-Type","application/json; charset=utf-8");self.send_header("Cache-Control","no-store");self.send_header("Content-Length",str(len(body)));self.end_headers();self.wfile.write(body)
    def authorized(self):
        return self.headers.get("Host","").startswith(HOST+":") and secrets.compare_digest(self.headers.get("X-Local-Token",""),TOKEN)
    def do_GET(self):
        path=urlparse(self.path).path
        if path=="/":
            body=HTML.replace("__TOKEN__",TOKEN).encode();self.send_response(200);self.send_header("Content-Type","text/html; charset=utf-8");self.send_header("Cache-Control","no-store");self.send_header("Content-Length",str(len(body)));self.end_headers();self.wfile.write(body)
        elif not self.authorized(): self.send_json({"error":"Forbidden"},403)
        elif path=="/api/logs": self.send_json({"entries":entries()})
        elif path=="/api/status":
            try:
                from bot import load_config
                self.send_json({"meetings":len(load_config()["meetings"])})
            except Exception: self.send_json({"meetings":0})
        else:self.send_json({"error":"Not found"},404)
    def do_POST(self):
        global RUNNING
        if not self.authorized(): self.send_json({"error":"Forbidden"},403);return
        try:data=json.loads(self.rfile.read(min(int(self.headers.get("Content-Length","0")),2048)) or b"{}")
        except Exception:self.send_json({"error":"Invalid request"},400);return
        path=urlparse(self.path).path
        if path=="/api/clear": logger.info("Пользователь очистил отображение журнала; файл сохранён.");self.send_json({"ok":True})
        elif path=="/api/run":
            if RUNNING:self.send_json({"error":"Операция уже выполняется"},409);return
            try:
                from bot import load_config
                cfg=load_config();idx=data.get("index")
                if isinstance(idx,bool) or not isinstance(idx,int) or not 0<=idx<len(cfg["meetings"]):raise ValueError()
            except Exception:self.send_json({"error":"Локальная конфигурация не найдена или выбор встречи некорректен"},400);return
            RUNNING=True
            def worker():
                global RUNNING
                try:
                    env=os.environ.copy()
                    p=subprocess.Popen([sys.executable,str(ROOT/"bot.py"),"--run-now","--meeting-index",str(idx)],cwd=ROOT,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
                    logger.info("Ручной запуск встречи №%d начат (PID %d).",idx+1,p.pid);code=p.wait()
                    if code==0:logger.info("Ручной запуск встречи №%d завершён успешно.",idx+1)
                    else:logger.error("Ручной запуск встречи №%d завершился с кодом %d.",idx+1,code)
                except Exception as exc:logger.exception("Ошибка ручного запуска (%s).",type(exc).__name__)
                finally:RUNNING=False
            threading.Thread(target=worker,daemon=True).start();self.send_json({"ok":True,"message":"Запуск отправлен. Ход выполнения появится в журнале."},202)
        else:self.send_json({"error":"Not found"},404)
    def log_message(self,fmt,*args):logger.debug("HTTP %s %s",self.address_string(),fmt%args)

def main():
    server=ThreadingHTTPServer((HOST,PORT),Handler);server.daemon_threads=True
    url=f"http://{HOST}:{PORT}/";logger.info("Локальная панель запущена: %s",url);webbrowser.open(url)
    try:server.serve_forever()
    except KeyboardInterrupt:logger.info("Остановка локальной панели.")
    finally:server.server_close()
if __name__=="__main__":main()

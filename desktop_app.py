from __future__ import annotations

import http.client
import importlib.util
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
from typing import Any

from app_logging import LOG_FILE, configure_logging
from bot import ConfigError, ZoomJoinError, default_profile_dir, join_meeting, sign_in, validate_config
from invitation import InvitationError, parse_invitation
from self_update import check_latest_version, launch_updater, read_local_version, stage_update

ROOT = Path(__file__).resolve().parent
logger = configure_logging()
HOST = "127.0.0.1"
PORT = 0
TOKEN = secrets.token_urlsafe(32)
MAX_REQUEST_BYTES = 60_000
MAX_SECRET_BYTES = 48_000
DEVICE_URL = "https://github.com/login/device"
DEVICE_CODE_RE = re.compile(r"\b[A-Z0-9]{4}-[A-Z0-9]{4}\b")
APP_BUILD = read_local_version(ROOT)
DEFAULT_REPOSITORY = "nddovatok/zoom"
LOG_LINE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) \| (\w+) *\| (.*)$")

AUTH_LOCK = threading.RLock()
AUTH_ENV: dict[str, str] | None = None
AUTH_TEMP: tempfile.TemporaryDirectory | None = None
AUTH_PROCESS: subprocess.Popen[str] | None = None
AUTH_STATE: dict[str, object] = {"state": "unknown", "message": "", "device_code": "", "repo": ""}
AUTH_LAST_CHECK = 0.0

JOB_LOCK = threading.RLock()
JOB_ACTIVE = False
RUNTIME_LOCK = threading.RLock()
RUNTIME_STATE: dict[str, str] = {"status": "checking", "message": "Подготовка компонентов приложения…"}

UPDATE_LOCK = threading.RLock()
UPDATE_STATE: dict[str, str] = {"status": "checking", "message": "Проверка обновлений…", "current_version": APP_BUILD, "latest_version": APP_BUILD}

JOB_STATE: dict[str, object] = {
    "status": "idle", "phase": "Ожидание", "message": "Заполните параметры конференции.",
    "progress": 0, "updated": time.time(),
}

HTML = r"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Zoom Attendance — управление</title>
<style>
:root{color-scheme:dark;--bg:#0b1020;--panel:#131d32;--line:#293752;--muted:#91a0b9;--text:#edf2ff;--accent:#779aff;--green:#58cba2;--red:#ff9696;--yellow:#f1c76a}
*{box-sizing:border-box}body{margin:0;background:radial-gradient(ellipse at 20% 0,#1b2d50,transparent 48%),var(--bg);color:var(--text);font:15px/1.5 Segoe UI,system-ui,sans-serif}
main{max-width:1120px;margin:auto;padding:30px 20px 48px}h1{font-size:clamp(25px,4vw,35px);margin:0}h2{font-size:19px;margin:0 0 12px}h3{font-size:16px;margin:0}p{margin:7px 0 14px}.muted{color:var(--muted)}
header,.panel-head,.status-line{display:flex;justify-content:space-between;align-items:center;gap:14px;flex-wrap:wrap}header{margin-bottom:22px}.pill{display:inline-flex;border:1px solid var(--line);border-radius:30px;padding:6px 11px;color:var(--muted);font-size:13px}.pill.good{color:var(--green);border-color:#276b58}.pill.bad{color:var(--red);border-color:#714044}
.panel{background:rgba(19,29,50,.96);border:1px solid var(--line);border-radius:16px;padding:20px;margin:17px 0;box-shadow:0 12px 36px #0003}.panel-head{align-items:start;margin-bottom:10px}
.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:13px}.field{display:flex;flex-direction:column;gap:5px;min-width:0}.field.full{grid-column:1/-1}
label{font-size:13px;color:#cbd5e8}input,select,textarea,button{font:inherit;border:1px solid var(--line);border-radius:9px;padding:10px 12px;background:#0c1528;color:var(--text);min-height:42px;max-width:100%}
input:focus,select:focus,textarea:focus,button:focus-visible{outline:2px solid var(--accent);outline-offset:1px}input[type=checkbox],input[type=radio]{min-height:0;width:16px;height:16px;accent-color:var(--accent);vertical-align:middle;margin:0 7px 0 0}
button{cursor:pointer;background:#1b2b49}button:hover{border-color:var(--accent)}button:disabled{opacity:.5;cursor:wait}button.primary{background:#3156a6;border-color:#5278d4}button.subtle{background:transparent}button.danger{color:#ffb0b0}
.help{font-size:12px;color:var(--muted)}.notice{min-height:22px;color:var(--green);margin-top:9px;font-size:13px}.notice.bad{color:var(--red)}
.warning{padding:12px 14px;border:1px solid #66532d;background:#2b2418;border-radius:10px;color:#ead49a;font-size:13px;margin-top:15px}
.meeting-card{border:1px solid var(--line);border-radius:12px;padding:15px;margin:12px 0;background:#101a2c}.meeting-card-head{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:12px}
.days{display:flex;gap:10px;flex-wrap:wrap;padding-top:5px}.days label,.checkline{display:inline-flex;align-items:center;gap:7px;color:var(--text);font-size:13px}
.mode{display:flex;gap:18px;flex-wrap:wrap;margin:10px 0}.hidden{display:none!important}
.auth-row{display:flex;align-items:center;gap:10px;flex-wrap:wrap}.device-code{font:700 25px/1.3 Consolas,monospace;letter-spacing:3px;padding:10px 14px;background:#0a1325;border:1px dashed var(--accent);border-radius:10px;display:inline-block;margin:8px 0}
a{color:#a8c0ff}.progress-wrap{height:9px;border-radius:20px;background:#0b1426;overflow:hidden;margin:12px 0}.progress{height:100%;width:0;background:linear-gradient(90deg,#5378d8,#5bc6a3);transition:width .3s}
.logs{margin-top:12px;max-height:36vh;overflow:auto;border:1px solid var(--line);border-radius:10px;background:#080e1b}.entry{display:grid;grid-template-columns:155px 78px 1fr;gap:10px;padding:8px 12px;border-bottom:1px solid #1c2940;font:12px/1.45 Consolas,monospace;overflow-wrap:anywhere}.entry:last-child{border-bottom:0}
.entry>span:last-child{white-space:pre-wrap}.time{color:#8495b3}.level{font-weight:bold}.INFO{color:#78b5ff}.WARNING{color:var(--yellow)}.ERROR,.CRITICAL{color:var(--red)}.DEBUG{color:#9ba7bb}.empty{padding:28px;text-align:center;color:var(--muted)}
.toolbar{display:flex;gap:9px;flex-wrap:wrap;align-items:center}.toolbar input[type=search]{flex:1;min-width:170px}footer{color:var(--muted);font-size:12px;padding:8px 2px}
@media(max-width:700px){main{padding:20px 12px}.panel{padding:14px}.grid{grid-template-columns:1fr}.field.full{grid-column:auto}.entry{grid-template-columns:1fr;gap:2px}.logs{max-height:45vh}}
</style></head><body><main>
<header><div><h1>Zoom Attendance</h1><p class="muted">Параметры встречи, подключение и расписание — в одном окне.</p><p class="muted" style="font-size:12px;margin:0">Сборка: __APP_BUILD__</p><p class="muted" id="updateStatus" style="font-size:12px;margin:0">Проверка обновлений…</p></div><div class="auth-row"><span class="pill" id="appStatus">Подготовка среды…</span><button class="subtle hidden" id="retryRuntime" type="button">Повторить подготовку</button></div></header>

<section class="panel">
<div class="panel-head"><div><h2>1. Параметры конференции</h2><p class="muted">Поля соответствуют текущей конфигурации скрипта.</p></div><button class="subtle" id="addMeeting" type="button">＋ Добавить встречу</button></div>
<div id="meetings"></div>
<div class="grid"><div class="field"><label for="timezone">Часовой пояс</label><input id="timezone" type="text" value="Europe/Kyiv" maxlength="64" required><span class="help">Например, Europe/Kyiv. Время расписания учитывает эту зону.</span></div></div>
<div class="warning">Весь список заменит GitHub Actions secret <strong>ZOOM_MEETINGS_JSON</strong> в репозитории проекта. Добавьте сюда все встречи, которые нужно оставить в автоматическом расписании. Секреты не выводятся в журнал и не сохраняются в файлы проекта.</div>
</section>

<section class="panel">
<h2>2. Авторизация GitHub CLI</h2>
<div class="grid"><div class="field full"><label for="repository">Репозиторий GitHub (владелец/название)</label><input id="repository" type="text" maxlength="140" autocomplete="off" placeholder="например, nddovatok/zoom"><span class="help">Определяется автоматически из Git-клона. Если проект открыт из ZIP или папки без .git, укажите владельца и название репозитория вручную.</span></div></div>
<div class="auth-row"><span class="pill" id="authStatus">Проверка…</span><span class="muted" id="repoName"></span></div>
<p class="muted" id="authMessage">Приложение проверит сохранённую сессию gh. Повторный вход при действующей авторизации не нужен.</p>
<label class="checkline"><input id="remember" type="checkbox" checked> Запомнить новый вход на этом компьютере</label>
<p class="help">Без флажка новая сессия будет временной и удалится после сохранения расписания. Существующую авторизацию приложение не удаляет.</p>
<div class="auth-row" style="margin-top:12px"><button class="primary" id="loginButton" type="button">Авторизовать через GitHub</button><a id="installGh" class="hidden" href="https://cli.github.com/" target="_blank" rel="noopener">Установить GitHub CLI</a></div>
<div id="deviceBox" class="hidden"><p>Введите одноразовый код на странице подтверждения GitHub:</p><div class="device-code" id="deviceCode"></div><p><a href="https://github.com/login/device" target="_blank" rel="noopener">Открыть github.com/login/device</a></p></div>
<div id="authNotice" class="notice" role="status"></div>
</section>

<section class="panel">
<h2>3. Сохранение и запуск</h2><p class="muted">После сохранения расписания выбранная встреча начнёт подключаться немедленно. Время начала, выбранное выше, сохранится для будущих запусков через GitHub Actions.</p>
<div class="status-line"><strong id="jobTitle">Ожидание параметров</strong><span class="muted" id="jobPercent">0%</span></div><div class="progress-wrap"><div class="progress" id="progress"></div></div>
<p class="muted" id="jobMessage">Заполните форму. Для расписания авторизуйте GitHub CLI; для разового подключения GitHub не требуется.</p><div class="toolbar"><button class="primary" id="submitButton" type="button" disabled>Сохранить расписание и подключиться сейчас</button><button id="localButton" type="button" disabled>Подключиться без GitHub</button><button id="zoomLoginButton" type="button" disabled>Войти в аккаунт Zoom</button></div><p class="help">Подключение открывает видимое окно браузера с сохранённым профилем. Пароль вводится только на странице Zoom.</p><div id="submitNotice" class="notice" role="status"></div>
</section>

<section class="panel">
<div class="panel-head"><div><h2>Журнал событий</h2><p class="muted">Обновляется автоматически. Ссылки, имена и коды доступа не отображаются.</p></div></div>
<div class="toolbar"><label>Уровень <select id="level"><option value="ALL">Все</option><option>DEBUG</option><option>INFO</option><option>WARNING</option><option>ERROR</option><option>CRITICAL</option></select></label><input id="search" type="search" placeholder="Поиск по журналу…"><button id="refreshLogs" type="button">Обновить</button><button id="copyAll" type="button">Копировать всё</button><button id="copyFiltered" type="button">Копировать найденное</button><button id="clearView" class="danger" type="button">Очистить отображение</button></div>
<div class="muted" id="logCount" style="font-size:12px;margin-top:10px">Загрузка…</div><div class="logs" id="logs"><div class="empty">Загрузка журнала…</div></div><div id="logNotice" class="notice" role="status"></div>
</section>
<footer>Локальная панель доступна только на этом компьютере. Журнал находится в logs/zoom.log и ротируется автоматически.</footer>
</main>

<script>
const token="__TOKEN__", defaultRepository="__DEFAULT_REPOSITORY__", $=id=>document.getElementById(id);
let lastJobUpdate=0,allEntries=[],hiddenBefore=0,meetingSerial=0,authenticated=false,ghInstalled=true,jobRunning=false,runtimeReady=false,updateProbeFailures=0;
try{$("repository").value=localStorage.getItem("zoomAttendance.repository")||defaultRepository;}catch(_){$("repository").value=defaultRepository;}
$("repository").addEventListener("change",()=>{try{localStorage.setItem("zoomAttendance.repository",$("repository").value.trim());}catch(_){}});
function setButtons(){$("submitButton").disabled=!authenticated||jobRunning||!runtimeReady;$("localButton").disabled=$("zoomLoginButton").disabled=jobRunning||!runtimeReady;}
function esc(v){return String(v).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));}
async function api(path,options={}){const r=await fetch(path,{...options,headers:{"Content-Type":"application/json","X-Local-Token":token,...(options.headers||{})}});let d={};try{d=await r.json();}catch(_){}if(!r.ok)throw Error(d.message||d.error||("HTTP "+r.status));return d;}
function note(id,text,bad=false){$(id).textContent=text;$(id).className="notice"+(bad?" bad":"");}
const weekdays=[["mon","Пн"],["tue","Вт"],["wed","Ср"],["thu","Чт"],["fri","Пт"],["sat","Сб"],["sun","Вс"]];
function addMeeting(){
 const id=meetingSerial++,card=document.createElement("div");card.className="meeting-card";card.dataset.id=id;
 card.innerHTML='<div class="meeting-card-head"><h3 class="meeting-title">Встреча</h3><button type="button" class="danger remove-meeting">Удалить</button></div>'+
 '<div class="grid">'+
 '<div class="field full"><label>Приглашение Zoom — вставьте текст целиком (необязательно)</label><textarea class="invitation" rows="3" maxlength="10000" autocomplete="off" spellcheck="false" placeholder="… is inviting you to a scheduled Zoom meeting."></textarea><span class="help">Ссылка, код доступа, дата и время заполнятся автоматически. Текст не сохраняется и не попадает в журнал.</span><div class="notice invitation-notice" role="status"></div></div>'+
 '<div class="field full"><label>Ссылка-приглашение Zoom</label><input class="zoom-url" type="password" maxlength="2048" autocomplete="off" required placeholder="https://zoom.us/j/..."><span class="help">HTTPS-ссылка с домена zoom.us, zoom.com или zoomgov.com.</span><button type="button" class="subtle show-url">Показать ссылку</button></div>'+
 '<div class="field full"><div class="mode"><label><input type="radio" class="weekly-mode" name="mode-'+id+'" checked> Повторяющаяся встреча</label><label><input type="radio" class="once-mode" name="mode-'+id+'"> Однократная встреча</label></div></div>'+
 '<div class="field weekly-fields"><label>Время начала</label><input class="weekly-time" type="time" required></div>'+
 '<div class="field once-fields hidden"><label>Дата встречи</label><input class="once-date" type="date"></div>'+
 '<div class="field once-fields hidden"><label>Время начала</label><input class="once-time" type="time"></div>'+
 '<div class="field full weekly-fields"><label>Дни недели</label><div class="days">'+weekdays.map((d,i)=>'<label><input type="checkbox" data-day="'+d[0]+'" '+(i<5?'checked':'')+'> '+d[1]+'</label>').join("")+'</div></div>'+
 '<div class="field"><label>Продолжительность, минут (1–180)</label><input class="duration" type="number" min="1" max="180" step="1" value="60" required></div>'+
 '<div class="field"><label>Подключаться заранее, минут (0–15)</label><input class="lead" type="number" min="0" max="15" step="1" value="5" required></div>'+
 '<div class="field"><label>Допуск опоздания, минут (0–15)</label><input class="grace" type="number" min="0" max="15" step="1" value="5" required></div>'+
 '<div class="field"><label>Имя участника</label><input class="display-name" type="text" maxlength="64" value="Guest" required></div>'+
 '<div class="field full"><label>Отдельный код доступа (если нужен)</label><input class="passcode" type="password" maxlength="64" autocomplete="new-password"><button type="button" class="subtle show-pass">Показать код</button><span class="help">Пустое поле допустимо, если код встроен в ссылку.</span></div>'+
 '<div class="field full"><label class="checkline"><input class="launch-choice" type="radio" name="launchMeeting" value="'+id+'"> Подключиться к этой встрече сразу после сохранения</label></div></div>';
 $("meetings").appendChild(card);
 card.querySelector(".remove-meeting").onclick=()=>{card.remove();if(!$("meetings").querySelector(".meeting-card"))addMeeting();updateMeetingLabels();};
 card.querySelector(".weekly-mode").onchange=()=>toggleMode(card);card.querySelector(".once-mode").onchange=()=>toggleMode(card);
 card.querySelector(".show-url").onclick=()=>{const x=card.querySelector(".zoom-url");x.type=x.type==="password"?"text":"password";card.querySelector(".show-url").textContent=x.type==="password"?"Показать ссылку":"Скрыть ссылку";};
 card.querySelector(".show-pass").onclick=()=>{const x=card.querySelector(".passcode");x.type=x.type==="password"?"text":"password";card.querySelector(".show-pass").textContent=x.type==="password"?"Показать код":"Скрыть код";};
 const invite=card.querySelector(".invitation");let timer=0;
 invite.oninput=()=>{clearTimeout(timer);timer=setTimeout(()=>{if(invite.value.trim())readInvitation(card,invite.value);},400);};
 card.querySelector(".zoom-url").onpaste=e=>{const text=(e.clipboardData||window.clipboardData).getData("text");if(/\n/.test(text.trim())){e.preventDefault();readInvitation(card,text);}};
 updateMeetingLabels();toggleMode(card);
}
function cardNote(card,text,bad){const x=card.querySelector(".invitation-notice");x.textContent=text;x.className="notice invitation-notice"+(bad?" bad":"");}
async function readInvitation(card,text){
 try{
  const d=(await api("/api/invitation",{method:"POST",body:JSON.stringify({text:text,timezone:$("timezone").value.trim()})})).invitation;
  card.querySelector(".zoom-url").value=d.zoom_url;card.querySelector(".passcode").value=d.passcode;
  const parts=d.start.split(" ");
  if(d.start){card.querySelector(".once-mode").checked=true;card.querySelector(".once-date").value=parts[0];card.querySelector(".once-time").value=parts[1];}
  else{card.querySelector(".once-date").value="";card.querySelector(".once-time").value="";card.querySelector(".weekly-time").value="";}
  toggleMode(card);card.querySelector(".invitation").value="";
  const summary="Приглашение распознано"+(d.topic?": «"+d.topic+"»":"")+(d.start?". Начало: "+d.start+" ("+$("timezone").value.trim()+")":"")+".";
  cardNote(card,[summary].concat(d.warnings).join(" "),d.warnings.length>0);
 }catch(e){cardNote(card,e.message,true);}
}
function updateMeetingLabels(){const cards=[...$("meetings").querySelectorAll(".meeting-card")];cards.forEach((c,i)=>{c.querySelector(".meeting-title").textContent="Встреча "+(i+1);c.querySelector(".launch-choice").value=String(i);});if(cards.length&&!cards.some(c=>c.querySelector(".launch-choice").checked))cards[0].querySelector(".launch-choice").checked=true;}
function toggleMode(card){const once=card.querySelector(".once-mode").checked;card.querySelectorAll(".weekly-fields").forEach(x=>x.classList.toggle("hidden",once));card.querySelectorAll(".once-fields").forEach(x=>x.classList.toggle("hidden",!once));card.querySelector(".weekly-time").required=!once;card.querySelector(".once-date").required=once;card.querySelector(".once-time").required=once;}
function collectConfig(){
 const timezone=$("timezone").value.trim(),cards=[...$("meetings").querySelectorAll(".meeting-card")];if(!timezone)throw Error("Укажите часовой пояс.");if(!cards.length)throw Error("Добавьте хотя бы одну встречу.");
 const meetings=cards.map((c,i)=>{
  const once=c.querySelector(".once-mode").checked,time=once?c.querySelector(".once-time").value:c.querySelector(".weekly-time").value,date=c.querySelector(".once-date").value;
  if(!c.querySelector(".zoom-url").value.trim())throw Error("Укажите ссылку Zoom для встречи №"+(i+1)+".");
  if(!time)throw Error("Укажите время начала встречи №"+(i+1)+".");if(once&&!date)throw Error("Укажите дату встречи №"+(i+1)+".");
  const days=[...c.querySelectorAll("[data-day]:checked")].map(x=>x.dataset.day);if(!once&&!days.length)throw Error("Выберите дни недели встречи №"+(i+1)+".");
  const durationRaw=c.querySelector(".duration").value.trim(),leadRaw=c.querySelector(".lead").value.trim(),graceRaw=c.querySelector(".grace").value.trim();
  if(!durationRaw||!leadRaw||!graceRaw)throw Error("Заполните числовые параметры встречи №"+(i+1)+".");
  const duration=Number(durationRaw),lead=Number(leadRaw),grace=Number(graceRaw);
  if(!Number.isInteger(duration)||duration<1||duration>180)throw Error("Продолжительность встречи №"+(i+1)+" должна быть от 1 до 180 минут.");
  if(!Number.isInteger(lead)||lead<0||lead>15||!Number.isInteger(grace)||grace<0||grace>15)throw Error("Интервалы подключения встречи №"+(i+1)+" должны быть от 0 до 15 минут.");
  return {zoom_url:c.querySelector(".zoom-url").value.trim(),start:once?(date+" "+time):time,days:once?[]:days,duration_min:duration,join_lead_min:lead,join_grace_min:grace,display_name:c.querySelector(".display-name").value.trim()||"Guest",passcode:c.querySelector(".passcode").value};
 });
 const choice=document.querySelector('input[name="launchMeeting"]:checked');if(!choice)throw Error("Выберите встречу для немедленного подключения.");
 const repository=$("repository").value.trim();if(repository&&!/^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?\/[A-Za-z0-9][A-Za-z0-9._-]{0,99}$/.test(repository))throw Error("Укажите GitHub-репозиторий в формате владелец/название.");
 return {config:{timezone:timezone,meetings:meetings},launch_index:Number(choice.value),repository:repository};
}
async function refreshAuth(){
 try{
  const d=await api("/api/auth/status");ghInstalled=d.gh_installed;authenticated=d.authenticated;runtimeReady=!!d.runtime_ready;
  $("appStatus").textContent=d.runtime_message||"Подготовка среды…";$("appStatus").className="pill "+(runtimeReady?"good":(d.runtime_status==="error"?"bad":""));$("retryRuntime").classList.toggle("hidden",d.runtime_status!=="error");
  $("authStatus").textContent=d.message;$("authStatus").className="pill "+(authenticated?"good":(!ghInstalled?"bad":""));
  if(d.repo&&(!$("repository").value.trim()||$("repository").value.trim()===defaultRepository)){$("repository").value=d.repo;try{localStorage.setItem("zoomAttendance.repository",d.repo);}catch(_){}}
  $("repoName").textContent=d.repo?"Автоматически определён: "+d.repo:($("repository").value.trim()?"Будет использован указанный репозиторий.":"Репозиторий пока не определён — укажите owner/name.");$("authMessage").textContent=d.detail||"";
  $("loginButton").disabled=authenticated||!ghInstalled||d.state==="authorizing";$("loginButton").textContent=authenticated?"GitHub авторизован":(d.state==="authorizing"?"Ожидается подтверждение…":"Авторизовать через GitHub");
  $("installGh").classList.toggle("hidden",ghInstalled);$("deviceBox").classList.toggle("hidden",!d.device_code);$("deviceCode").textContent=d.device_code||"";
  setButtons();
  if(!ghInstalled)note("authNotice","Установите GitHub CLI по ссылке выше и перезапустите панель.",true);
  else if(d.state==="authorizing")note("authNotice","Подтвердите вход в браузере. Одноразовый код показан выше.");
  else if(authenticated)note("authNotice","Существующая сессия GitHub CLI будет использована повторно.");
 }catch(e){note("authNotice","Не удалось проверить авторизацию: "+e.message,true);}
}
$("loginButton").onclick=async()=>{ $("loginButton").disabled=true;note("authNotice","Запускается авторизация GitHub CLI…");try{const d=await api("/api/auth/login",{method:"POST",body:JSON.stringify({remember:$("remember").checked})});note("authNotice",d.message);refreshAuth();}catch(e){note("authNotice",e.message,true);$("loginButton").disabled=false;}};
$("retryRuntime").onclick=async()=>{try{await api("/api/runtime/retry",{method:"POST",body:"{}"});note("authNotice","Повторная подготовка среды запущена.");refreshAuth();}catch(e){note("authNotice",e.message,true);}};
async function refreshJob(){try{const d=await api("/api/state");jobRunning=!!d.active;$("jobTitle").textContent=d.phase;$("jobMessage").textContent=d.message;$("jobPercent").textContent=d.progress+"%";$("progress").style.width=d.progress+"%";setButtons();if(d.updated!==lastJobUpdate){lastJobUpdate=d.updated;if(d.status==="failed")note("submitNotice",d.message,true);if(d.status==="completed")note("submitNotice",d.message);}}catch(e){$("jobMessage").textContent="Не удалось получить состояние: "+e.message;}}
async function submit(localOnly){let body;try{body=collectConfig();}catch(e){note("submitNotice",e.message,true);return;}body.local_only=localOnly;jobRunning=true;setButtons();note("submitNotice",localOnly?"Проверка параметров и подключение…":"Проверка параметров и сохранение в GitHub…");try{const d=await api("/api/submit",{method:"POST",body:JSON.stringify(body)});note("submitNotice",d.message);if(!localOnly)$("meetings").querySelectorAll(".zoom-url,.passcode").forEach(x=>x.value="");refreshJob();refreshAuth();}catch(e){note("submitNotice",e.message,true);jobRunning=false;setButtons();}}
$("submitButton").onclick=()=>submit(false);$("localButton").onclick=()=>submit(true);
$("zoomLoginButton").onclick=async()=>{jobRunning=true;setButtons();try{const d=await api("/api/zoom-login",{method:"POST",body:"{}"});note("submitNotice",d.message);refreshJob();}catch(e){note("submitNotice",e.message,true);jobRunning=false;setButtons();}};
$("addMeeting").onclick=addMeeting;$("level").onchange=renderLogs;$("search").oninput=renderLogs;$("refreshLogs").onclick=refreshLogs;$("copyAll").onclick=()=>copyLogs(allEntries);$("copyFiltered").onclick=()=>copyLogs(filteredEntries());
$("clearView").onclick=async()=>{hiddenBefore=Date.now();allEntries=[];renderLogs();try{await api("/api/clear",{method:"POST",body:"{}"});note("logNotice","Отображение очищено; файл журнала не удалён.");}catch(e){note("logNotice",e.message,true);}};
function filteredEntries(){const q=$("search").value.toLowerCase(),lv=$("level").value;return allEntries.filter(e=>(lv==="ALL"||e.level===lv)&&(!q||e.raw.toLowerCase().includes(q)));}
function renderLogs(){const rows=filteredEntries();$("logCount").textContent=rows.length+" из "+allEntries.length+" записей";$("logs").innerHTML=rows.length?rows.map(e=>'<div class="entry"><span class="time">'+esc(e.time)+'</span><span class="level '+esc(e.level)+'">'+esc(e.level)+'</span><span>'+esc(e.message)+'</span></div>').join(""):'<div class="empty">Нет записей, соответствующих фильтру.</div>';}
async function refreshLogs(){try{const d=await api("/api/logs");allEntries=d.entries.filter(e=>!hiddenBefore||new Date(e.time.replace(" ","T")).getTime()>hiddenBefore);renderLogs();}catch(e){$("logs").innerHTML='<div class="empty">Ошибка загрузки журнала: '+esc(e.message)+'</div>';}}
async function refreshUpdate(){try{const d=await api("/api/update");updateProbeFailures=0;$("updateStatus").textContent=d.message||"Проверка обновлений завершена.";}catch(e){updateProbeFailures++;if(updateProbeFailures>=3)setTimeout(()=>location.reload(),1200);}}
async function copyLogs(rows){try{const value=rows.map(e=>e.raw).join("\n");if(!value)throw Error("Нет записей для копирования");await navigator.clipboard.writeText(value);note("logNotice","Скопировано строк: "+rows.length);}catch(e){note("logNotice","Не удалось скопировать журнал: "+e.message,true);}}
addMeeting();refreshAuth();refreshJob();refreshLogs();refreshUpdate();setInterval(refreshLogs,4000);setInterval(refreshJob,1500);setInterval(refreshAuth,10000);setInterval(refreshUpdate,10000);
</script></body></html>"""


def _set_auth_state(**values: object) -> None:
    global AUTH_LAST_CHECK
    with AUTH_LOCK:
        AUTH_STATE.update(values)
        AUTH_LAST_CHECK = time.monotonic()


def _gh_path() -> str | None:
    return shutil.which("gh")


def _safe_auth_env() -> dict[str, str]:
    with AUTH_LOCK:
        return dict(AUTH_ENV) if AUTH_ENV is not None else os.environ.copy()


def _run_auth_status(env: dict[str, str]) -> bool:
    gh = _gh_path()
    if not gh:
        return False
    try:
        result = subprocess.run(
            [gh, "auth", "status", "--active", "--hostname", "github.com"],
            cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=15, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _repo_name(env: dict[str, str]) -> str:
    gh = _gh_path()
    if not gh:
        return ""
    try:
        result = subprocess.run(
            [gh, "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"],
            cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=20, text=True, encoding="utf-8", errors="replace", check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        value = result.stdout.strip()
        if result.returncode == 0 and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", value):
            return value
    except (OSError, subprocess.TimeoutExpired):
        pass
    return ""


def auth_status(force: bool = False) -> dict[str, object]:
    global AUTH_LAST_CHECK
    with RUNTIME_LOCK:
        runtime = dict(RUNTIME_STATE)
    if not _gh_path():
        return {"gh_installed": False, "authenticated": False, "state": "missing_cli",
                "message": "GitHub CLI не найден",
                "detail": "Установите GitHub CLI с официального сайта и перезапустите приложение.",
                "device_code": "", "repo": "", "runtime_ready": runtime["status"] == "ready",
                "runtime_status": runtime["status"], "runtime_message": runtime["message"]}
    with AUTH_LOCK:
        process, state, checked_at = AUTH_PROCESS, dict(AUTH_STATE), AUTH_LAST_CHECK
    if process is not None and process.poll() is None:
        return {"gh_installed": True, "authenticated": False, "state": "authorizing",
                "message": "Ожидается вход в GitHub", "detail": str(state.get("message", "")),
                "device_code": str(state.get("device_code", "")), "repo": "",
                "runtime_ready": runtime["status"] == "ready", "runtime_status": runtime["status"],
                "runtime_message": runtime["message"]}
    if not force and state.get("state") == "authenticated" and time.monotonic() - checked_at < 30:
        env = _safe_auth_env()
        return {"gh_installed": True, "authenticated": True, "state": "authenticated",
                "message": "GitHub CLI авторизован",
                "detail": str(state.get("message", "Существующая сессия будет использована.")),
                "device_code": "", "repo": str(state.get("repo", "")) or _repo_name(env),
                "runtime_ready": runtime["status"] == "ready", "runtime_status": runtime["status"],
                "runtime_message": runtime["message"]}
    env = _safe_auth_env()
    authenticated = _run_auth_status(env)
    repo = _repo_name(env) if authenticated else ""
    detail = "Будет использована существующая сессия." if authenticated else "Нажмите «Авторизовать через GitHub». Вводить токен в приложение не нужно."
    _set_auth_state(state="authenticated" if authenticated else "unauthenticated",
                    message=detail, device_code="", repo=repo)
    return {"gh_installed": True, "authenticated": authenticated,
            "state": "authenticated" if authenticated else "unauthenticated",
            "message": "GitHub CLI авторизован" if authenticated else "Требуется авторизация GitHub CLI",
            "detail": detail, "device_code": "", "repo": repo,
            "runtime_ready": runtime["status"] == "ready", "runtime_status": runtime["status"],
            "runtime_message": runtime["message"]}


def _cleanup_temporary_auth() -> None:
    global AUTH_TEMP, AUTH_ENV, AUTH_LAST_CHECK
    with AUTH_LOCK:
        temp = AUTH_TEMP
        AUTH_TEMP = None
        if temp is not None:
            AUTH_ENV = None
            AUTH_STATE.update(state="unauthenticated",
                              message="Временная сессия GitHub CLI завершена.",
                              device_code="", repo="")
            AUTH_LAST_CHECK = time.monotonic()
    if temp is not None:
        try:
            temp.cleanup()
        except OSError:
            logger.warning("Не удалось удалить временную конфигурацию GitHub CLI.")


def _read_login_process(process: subprocess.Popen[str], env: dict[str, str]) -> None:
    global AUTH_PROCESS, AUTH_ENV, AUTH_LAST_CHECK
    captured: list[str] = []
    try:
        if process.stdout is not None:
            for line in process.stdout:
                captured.append(line.lower())
                match = DEVICE_CODE_RE.search(line.upper())
                if match:
                    with AUTH_LOCK:
                        AUTH_STATE.update(state="authorizing",
                                          message="Введите одноразовый код на странице GitHub.",
                                          device_code=match.group(0))
                    try:
                        webbrowser.open(DEVICE_URL)
                    except Exception:
                        pass
                elif "browser" in line.lower() or "device" in line.lower():
                    with AUTH_LOCK:
                        AUTH_STATE["message"] = "Ожидается подтверждение входа в браузере GitHub."
        code = process.wait()
        if code == 0 and _run_auth_status(env):
            repo = _repo_name(env)
            with AUTH_LOCK:
                AUTH_PROCESS = None
                AUTH_ENV = env
                AUTH_STATE.update(state="authenticated",
                                  message="Авторизация GitHub успешно завершена.",
                                  device_code="", repo=repo)
                AUTH_LAST_CHECK = time.monotonic()
            logger.info("Авторизация GitHub CLI завершена.")
        else:
            output = " ".join(captured)
            message = ("GitHub CLI не смог запустить авторизацию без терминала. Обновите GitHub CLI."
                       if "could not prompt" in output or "terminal" in output
                       else "GitHub CLI не завершил авторизацию. Повторите вход и подтвердите запрос в браузере.")
            with AUTH_LOCK:
                AUTH_PROCESS = None
                AUTH_STATE.update(state="unauthenticated", message=message, device_code="", repo="")
            _cleanup_temporary_auth()
            logger.warning("Авторизация GitHub CLI не завершилась (код %d).", code)
    except Exception as exc:
        with AUTH_LOCK:
            AUTH_PROCESS = None
            AUTH_STATE.update(state="error", message="Не удалось завершить авторизацию GitHub CLI.", device_code="")
        _cleanup_temporary_auth()
        logger.error("Ошибка процесса авторизации GitHub CLI (%s).", type(exc).__name__)
    finally:
        if process.stdout:
            try:
                process.stdout.close()
            except OSError:
                pass


def start_authentication(remember: bool) -> dict[str, object]:
    global AUTH_TEMP, AUTH_ENV, AUTH_PROCESS, AUTH_LAST_CHECK
    gh = _gh_path()
    if not gh:
        raise RuntimeError("GitHub CLI не установлен. Сначала установите его.")
    if _run_auth_status(os.environ.copy()):
        repo = _repo_name(os.environ.copy())
        with AUTH_LOCK:
            AUTH_ENV = None
            AUTH_STATE.update(state="authenticated",
                              message="Используется существующая авторизация GitHub CLI.",
                              device_code="", repo=repo)
            AUTH_LAST_CHECK = time.monotonic()
        return {"state": "authenticated", "message": "Найдена существующая сессия GitHub CLI. Повторный вход не требуется."}
    with AUTH_LOCK:
        if AUTH_PROCESS is not None and AUTH_PROCESS.poll() is None:
            return {"state": "authorizing", "message": "Авторизация уже выполняется."}
    _cleanup_temporary_auth()
    env = os.environ.copy()
    temp: tempfile.TemporaryDirectory | None = None
    if not remember:
        temp = tempfile.TemporaryDirectory(prefix="zoom-gh-session-")
        env["GH_CONFIG_DIR"] = temp.name
    command = [gh, "auth", "login", "--hostname", "github.com", "--web",
               "--git-protocol", "https", "--skip-ssh-key"]
    if not remember:
        # Force the credential into the temporary GH_CONFIG_DIR rather than the OS keychain.
        command.append("--insecure-storage")
    try:
        process = subprocess.Popen(
            command, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError:
        if temp is not None:
            temp.cleanup()
        raise RuntimeError("Не удалось запустить GitHub CLI. Проверьте установку gh.") from None
    with AUTH_LOCK:
        AUTH_TEMP, AUTH_ENV, AUTH_PROCESS = temp, env, process
        AUTH_STATE.update(state="authorizing",
                          message="Ожидается подтверждение в браузере GitHub.",
                          device_code="", repo="")
        AUTH_LAST_CHECK = time.monotonic()
    threading.Thread(target=_read_login_process, args=(process, env), daemon=True).start()
    logger.info("Запущен процесс авторизации GitHub CLI.")
    return {"state": "authorizing", "message": "Откройте окно подтверждения GitHub и завершите вход."}



GITHUB_REPOSITORY_RE = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?/[A-Za-z0-9][A-Za-z0-9._-]{0,99}$"
)


def validate_repository(value: object) -> str:
    """Validate an optional owner/name target supplied by the local UI."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("Укажите GitHub-репозиторий в формате владелец/название.")
    repository = value.strip()
    if not repository:
        return ""
    if len(repository) > 140 or not GITHUB_REPOSITORY_RE.fullmatch(repository):
        raise ValueError("Укажите GitHub-репозиторий в формате владелец/название.")
    return repository


def _repo_view_command(gh: str, repository: str = "") -> list[str]:
    command = [gh, "repo", "view"]
    if repository:
        command.append(repository)
    command.extend(["--json", "nameWithOwner", "--jq", ".nameWithOwner"])
    return command


def _friendly_gh_error(stderr: str) -> str:
    value = (stderr or "").lower()
    if "403" in value or "resource not accessible" in value or "permission" in value:
        return "У выбранной учётной записи недостаточно прав для управления Actions secrets этого репозитория."
    if "not a git repository" in value or "could not determine repository" in value or "no repository" in value:
        return "Не удалось автоматически определить репозиторий. Укажите его в интерфейсе в формате владелец/название."
    if "not found" in value or "404" in value:
        return "Репозиторий не найден или у текущей учётной записи нет к нему доступа."
    return "GitHub CLI не смог сохранить расписание. Проверьте подключение, авторизацию и права на Actions secrets."


def _set_job(**values: object) -> None:
    with JOB_LOCK:
        JOB_STATE.update(values)
        JOB_STATE["updated"] = time.time()


def _start_background(target: Any, *args: Any) -> None:
    """Start a daemon worker behind a small testable scheduling boundary."""
    threading.Thread(target=target, args=args, daemon=True).start()


class _UiProgressHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        phases = [
            ("Запуск Chromium", "Запуск браузера", 48),
            ("Chromium запущен", "Браузер запущен", 53),
            ("Контекст браузера создан", "Подготовка страницы встречи", 58),
            ("Страница встречи загружена", "Страница конференции открыта", 63),
            ("Форма имени участника", "Подготовка данных участника", 68),
            ("Кнопка входа нажата", "Проверка результата входа в Zoom", 75),
            ("Состояние Zoom изменилось", "Обработка состояния Zoom", 78),
            ("комнату ожидания", "Ожидание допуска организатора", 80),
            ("CAPTCHA", "Ожидание ручной проверки CAPTCHA", 82),
            ("Подтверждено реальное подключение", "Подключение подтверждено", 88),
            ("Сессия завершена", "Сессия завершена", 100),
        ]
        for marker, phase, progress in phases:
            if marker.lower() in message.lower():
                _set_job(phase=phase, message=message, progress=progress)
                break


if not any(isinstance(handler, _UiProgressHandler) for handler in logger.handlers):
    logger.addHandler(_UiProgressHandler())


def _job_worker(
    config: dict[str, object], launch_index: int, repository_hint: str = "", local_only: bool = False
) -> None:
    global JOB_ACTIVE
    env = _safe_auth_env() if not local_only else os.environ.copy()
    stage = "Проверка рабочего окружения"
    try:
        with RUNTIME_LOCK:
            if RUNTIME_STATE["status"] != "ready":
                raise RuntimeError("Рабочее окружение ещё не готово. Дождитесь завершения подготовки.")
        if not local_only:
            stage = "Проверка авторизации GitHub CLI"
            _set_job(status="saving", phase="Проверка GitHub",
                     message="Проверяется доступ к репозиторию GitHub…", progress=10)
            gh = _gh_path()
            if not gh or not _run_auth_status(env):
                raise RuntimeError("GitHub CLI не авторизован. Выполните вход через раздел GitHub.")
            stage = "Определение GitHub-репозитория"
            repo_result = subprocess.run(
                _repo_view_command(gh, repository_hint),
                cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", timeout=30, check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            repo = repo_result.stdout.strip()
            if repo_result.returncode != 0 or not GITHUB_REPOSITORY_RE.fullmatch(repo):
                raise RuntimeError(_friendly_gh_error(repo_result.stderr))
            secret = json.dumps(config, ensure_ascii=False, separators=(",", ":"))
            if len(secret.encode("utf-8")) > MAX_SECRET_BYTES:
                raise ValueError("Размер конфигурации превышает лимит GitHub secret (48 КБ).")
            stage = "Сохранение GitHub Actions secret"
            _set_job(status="saving", phase="Сохранение расписания",
                     message="Сохраняется расписание в GitHub Actions secret…", progress=28)
            saved = subprocess.run(
                [gh, "secret", "set", "ZOOM_MEETINGS_JSON", "--repo", repo],
                cwd=ROOT, env=env, input=secret,
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", timeout=60, check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if saved.returncode != 0:
                raise RuntimeError(_friendly_gh_error(saved.stderr))
            logger.info("Расписание из %d встреч сохранено в GitHub Actions secret репозитория %s.",
                        len(config["meetings"]), repo)
            _cleanup_temporary_auth()
        stage = "Подключение к Zoom"
        _set_job(status="connecting", phase="Подключение к Zoom",
                 message="Открывается окно браузера и выполняется вход в выбранную встречу…",
                 progress=42)
        logger.info("Начат немедленный запуск встречи №%d из локального интерфейса.", launch_index + 1)
        connected = join_meeting(
            config, launch_index, manual=True, headless=False, profile_dir=default_profile_dir()
        )
        if not connected:
            _set_job(status="failed", phase="Не допущен в конференцию",
                     message="Zoom не подтвердил вход в конференцию. Проверьте журнал: участник мог остаться в комнате ожидания или получить запрос проверки.",
                     progress=100)
            logger.error("Встреча №%d завершилась без подтверждённого подключения.", launch_index + 1)
            return
        _set_job(status="completed", phase="Сессия завершена",
                 message="Подключение к конференции подтверждено; сессия завершилась по продолжительности.", progress=100)
        logger.info("Немедленная сессия встречи №%d завершена.", launch_index + 1)
    except ZoomJoinError as exc:
        _set_job(status="failed", phase="Не удалось подключиться", message=str(exc), progress=100)
        logger.error("Подключение не выполнено (%s): %s", exc.code, exc)
        if not local_only:
            _cleanup_temporary_auth()
    except (ConfigError, ValueError, RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        message = str(exc)
        safe_messages = (
            "GitHub CLI не авторизован", "GitHub CLI не смог сохранить", "недостаточно прав",
            "Репозиторий не найден", "Не удалось автоматически определить репозиторий",
            "Размер конфигурации", "Рабочее окружение",
        )
        if not any(part in message for part in safe_messages):
            message = "Операция не выполнена. Откройте журнал для диагностических сведений."
        _set_job(status="failed", phase="Ошибка", message=message, progress=100)
        logger.error("Операция завершилась ошибкой на этапе «%s» (%s): %s",
                     stage, type(exc).__name__, message)
        if not local_only:
            _cleanup_temporary_auth()
    except Exception as exc:
        _set_job(status="failed", phase="Ошибка подключения",
                 message="Не удалось подключиться к конференции. Проверьте журнал и параметры встречи.",
                 progress=100)
        safe_stack = "".join(traceback.format_tb(exc.__traceback__))
        logger.error("Необработанная ошибка на этапе «%s» (%s). Стек вызовов:\n%s",
                     stage, type(exc).__name__, safe_stack)
        if not local_only:
            _cleanup_temporary_auth()
    finally:
        with JOB_LOCK:
            JOB_ACTIVE = False
            JOB_STATE["updated"] = time.time()


def _sign_in_worker() -> None:
    global JOB_ACTIVE
    try:
        with RUNTIME_LOCK:
            if RUNTIME_STATE["status"] != "ready":
                raise RuntimeError("Рабочее окружение ещё не готово. Дождитесь завершения подготовки.")
        sign_in(default_profile_dir())
        _set_job(status="completed", phase="Окно входа закрыто",
                 message="Окно входа в Zoom закрыто. Повторите подключение, чтобы использовать сохранённую сессию.",
                 progress=100)
    except Exception as exc:
        _set_job(status="failed", phase="Ошибка входа в Zoom",
                 message="Не удалось открыть окно входа в Zoom. Проверьте журнал.", progress=100)
        logger.error("Не удалось открыть окно входа в Zoom (%s).", type(exc).__name__)
    finally:
        with JOB_LOCK:
            JOB_ACTIVE = False
            JOB_STATE["updated"] = time.time()


def _prepare_runtime() -> None:
    """Install Python requirements and Playwright Chromium when absent."""
    with RUNTIME_LOCK:
        RUNTIME_STATE.update(status="checking", message="Проверка Python-зависимостей…")
    try:
        missing = importlib.util.find_spec("playwright") is None or importlib.util.find_spec("tzdata") is None
        if missing:
            logger.info("Установка недостающих Python-зависимостей из requirements.txt.")
            with RUNTIME_LOCK:
                RUNTIME_STATE.update(status="installing", message="Установка Python-зависимостей…")
            result = subprocess.run(
                [sys.executable, "-m", "pip", "install", "-r", str(ROOT / "requirements.txt")],
                cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=300, check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if result.returncode != 0:
                raise RuntimeError("Не удалось установить Python-зависимости.")
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright:
            chromium_path = Path(playwright.chromium.executable_path)
        if not chromium_path.is_file():
            logger.info("Подготовка браузера Chromium для Playwright.")
            with RUNTIME_LOCK:
                RUNTIME_STATE.update(status="installing", message="Загрузка браузера Chromium…")
            result = subprocess.run(
                [sys.executable, "-m", "playwright", "install", "chromium"],
                cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=600, check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if result.returncode != 0:
                raise RuntimeError("Не удалось установить браузер Chromium.")
        with sync_playwright() as playwright:
            if not Path(playwright.chromium.executable_path).is_file():
                raise RuntimeError("Файл браузера Chromium не найден.")
        with RUNTIME_LOCK:
            RUNTIME_STATE.update(status="ready", message="Рабочее окружение готово")
        logger.info("Python-зависимости и браузер Chromium готовы.")
    except Exception as exc:
        with RUNTIME_LOCK:
            RUNTIME_STATE.update(status="error", message="Не удалось подготовить среду. Проверьте интернет и права установки.")
        logger.error("Подготовка рабочего окружения завершилась ошибкой (%s).", type(exc).__name__)


def retry_runtime_preparation() -> None:
    with RUNTIME_LOCK:
        if RUNTIME_STATE["status"] in {"checking", "installing"}:
            return
        RUNTIME_STATE.update(status="checking", message="Повторная подготовка компонентов…")
    threading.Thread(target=_prepare_runtime, daemon=True).start()


def _set_update_state(**values: str) -> None:
    with UPDATE_LOCK:
        UPDATE_STATE.update(values)


def _monitor_updates(server: ThreadingHTTPServer) -> None:
    """Check GitHub periodically and restart safely after staging a ZIP update."""
    while True:
        delay = 6 * 60 * 60
        stage_dir: Path | None = None
        try:
            result = check_latest_version(timeout=15)
            latest = str(result["latest_version"])
            current = str(result["current_version"])
            if not result["available"]:
                _set_update_state(
                    status="current", current_version=current, latest_version=latest,
                    message=f"Установлена актуальная версия {current}.",
                )
                logger.info("Проверка обновлений завершена: версия %s актуальна.", current)
            else:
                _set_update_state(
                    status="available", current_version=current, latest_version=latest,
                    message=f"Найдена версия {latest}; обновление будет применено автоматически после завершения текущих операций.",
                )
                logger.info("Обнаружена новая версия приложения %s.", latest)

                while True:
                    with JOB_LOCK:
                        job_active = JOB_ACTIVE
                    with AUTH_LOCK:
                        auth_active = AUTH_PROCESS is not None and AUTH_PROCESS.poll() is None
                    with RUNTIME_LOCK:
                        runtime_busy = RUNTIME_STATE["status"] in {"checking", "installing"}
                    if not job_active and not auth_active and not runtime_busy:
                        break
                    _set_update_state(
                        status="waiting", current_version=current, latest_version=latest,
                        message="Обновление ожидает завершения встречи или авторизации; работа не прерывается.",
                    )
                    time.sleep(10)

                _set_update_state(
                    status="downloading", current_version=current, latest_version=latest,
                    message=f"Загрузка обновления {latest}…",
                )
                commit_sha = str(result["commit_sha"])
                stage_dir = stage_update(commit_sha, latest, timeout=120)
                staged_version = read_local_version(stage_dir)
                if staged_version != latest or staged_version == current:
                    raise RuntimeError("Загруженный архив не соответствует проверенной новой версии.")
                launch_updater(stage_dir, ROOT, sys.executable, os.getpid())
                _set_update_state(
                    status="restarting", current_version=current, latest_version=staged_version,
                    message=f"Установка версии {staged_version}; локальная панель перезапустится автоматически.",
                )
                logger.warning(
                    "Начинается автоматическое обновление %s → %s; текущие задачи завершены.",
                    current, staged_version,
                )
                threading.Thread(target=server.shutdown, daemon=True).start()
                return
        except Exception as exc:
            delay = 30 * 60
            if stage_dir is not None:
                shutil.rmtree(stage_dir, ignore_errors=True)
            _set_update_state(
                status="error", current_version=APP_BUILD, latest_version=APP_BUILD,
                message=f"Обновление недоступно ({type(exc).__name__}); текущая версия продолжает работу.",
            )
            logger.warning(
                "Автоматическое обновление недоступно (%s): %s; повторная проверка позже.",
                type(exc).__name__, str(exc)[:180],
            )
        time.sleep(delay)


def log_entries() -> list[dict[str, str]]:
    if not LOG_FILE.exists():
        return []
    try:
        lines = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()[-5000:]
    except OSError:
        return []
    result: list[dict[str, str]] = []
    for line in lines:
        match = LOG_LINE_RE.match(line)
        if match:
            time_text, level, message = match.groups()
            result.append({"time": time_text, "level": level, "message": message, "raw": line})
        elif result:
            # A traceback line belongs to the record above and shares its time and level.
            result[-1]["message"] += "\n" + line
            result[-1]["raw"] += "\n" + line
        else:
            result.append({"time": "", "level": "INFO", "message": line, "raw": line})
    return result


def validate_submission(data: object) -> tuple[dict[str, object], int]:
    if not isinstance(data, dict):
        raise ValueError("Некорректный формат запроса.")
    try:
        config = validate_config(data.get("config"))
    except ConfigError:
        raise ValueError("Проверьте ссылку Zoom, расписание, часовой пояс и числовые параметры.") from None
    selected = data.get("launch_index")
    if isinstance(selected, bool) or not isinstance(selected, int) or not 0 <= selected < len(config["meetings"]):
        raise ValueError("Выберите встречу для немедленного подключения.")
    secret = json.dumps(config, ensure_ascii=False, separators=(",", ":"))
    if len(secret.encode("utf-8")) > MAX_SECRET_BYTES:
        raise ValueError("Суммарный размер расписания превышает лимит GitHub secret (48 КБ).")
    return config, selected


class Handler(BaseHTTPRequestHandler):
    server_version = "ZoomAttendanceLocal/" + APP_BUILD
    sys_version = ""

    def _json(self, payload: object, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        return self.headers.get("Host", "") == HOST + ":" + str(PORT) and secrets.compare_digest(
            self.headers.get("X-Local-Token", ""), TOKEN
        )

    def _read_json(self) -> object:
        size = self.headers.get("Content-Length", "0")
        if not size.isdigit() or int(size) <= 0:
            raise ValueError("Некорректный размер запроса.")
        if int(size) > MAX_REQUEST_BYTES:
            raise OverflowError("Слишком большой запрос.")
        return json.loads(self.rfile.read(int(size)))

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/":
            page = (HTML.replace("__TOKEN__", TOKEN)
                    .replace("__APP_BUILD__", APP_BUILD)
                    .replace("__DEFAULT_REPOSITORY__", DEFAULT_REPOSITORY)).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)
            return
        if not self._authorized():
            self._json({"error": "Forbidden"}, 403)
            return
        if path == "/api/auth/status":
            self._json(auth_status())
        elif path == "/api/logs":
            self._json({"entries": log_entries()})
        elif path == "/api/state":
            with JOB_LOCK:
                state = dict(JOB_STATE)
                state["active"] = JOB_ACTIVE
            self._json(state)
        elif path == "/api/update":
            with UPDATE_LOCK:
                self._json(dict(UPDATE_STATE))
        else:
            self._json({"error": "Not found"}, 404)

    def do_POST(self) -> None:
        global JOB_ACTIVE
        if not self._authorized():
            self._json({"error": "Forbidden"}, 403)
            return
        try:
            data = self._read_json()
        except OverflowError as exc:
            self._json({"error": str(exc)}, 413)
            return
        except (ValueError, json.JSONDecodeError):
            self._json({"error": "Некорректный запрос."}, 400)
            return
        path = urlparse(self.path).path
        if path == "/api/invitation":
            # Nothing from the request is logged: an invitation holds the link and passcode.
            payload = data if isinstance(data, dict) else {}
            try:
                invitation = parse_invitation(
                    payload.get("text"), target_timezone=payload.get("timezone") or "Europe/Kyiv"
                )
            except InvitationError as exc:
                self._json({"error": str(exc)}, 400)
                return
            self._json({"invitation": invitation.to_dict()})
            return
        if path == "/api/auth/login":
            remember = isinstance(data, dict) and data.get("remember") is True
            try:
                self._json(start_authentication(remember))
            except RuntimeError as exc:
                self._json({"error": str(exc)}, 400)
            return
        if path == "/api/submit":
            try:
                config, launch_index = validate_submission(data)
                repository_hint = validate_repository(data.get("repository", "") if isinstance(data, dict) else "")
            except ValueError as exc:
                self._json({"error": str(exc)}, 400)
                return
            local_only = isinstance(data, dict) and data.get("local_only") is True
            with JOB_LOCK:
                if JOB_ACTIVE:
                    self._json({"error": "Другая операция уже выполняется."}, 409)
                    return
                if not local_only and not auth_status(force=True).get("authenticated"):
                    self._json({"error": "Сначала выполните авторизацию GitHub CLI."}, 401)
                    return
                JOB_ACTIVE = True
                JOB_STATE.update(status="connecting" if local_only else "saving", phase="Подготовка",
                                 message="Параметры проверены." if local_only else "Параметры проверены. Начинается сохранение расписания…",
                                 progress=5, updated=time.time())
            logger.info("Пользователь отправил конфигурацию через локальный интерфейс; значения полей не журналируются.")
            _start_background(_job_worker, config, launch_index, repository_hint, local_only)
            message = "Параметры приняты. Подключение началось." if local_only else "Параметры приняты. Сохранение и подключение начались."
            self._json({"ok": True, "message": message}, 202)
            return
        if path == "/api/zoom-login":
            with JOB_LOCK:
                if JOB_ACTIVE:
                    self._json({"error": "Другая операция уже выполняется."}, 409)
                    return
                with RUNTIME_LOCK:
                    if RUNTIME_STATE["status"] != "ready":
                        self._json({"error": "Рабочее окружение ещё не готово."}, 409)
                        return
                JOB_ACTIVE = True
                JOB_STATE.update(status="connecting", phase="Вход в Zoom",
                                 message="Войдите в открывшемся окне Zoom, затем закройте его.",
                                 progress=50, updated=time.time())
            _start_background(_sign_in_worker)
            self._json({"ok": True, "message": "Открывается окно входа в Zoom. Пароль вводится только на странице Zoom."}, 202)
            return
        if path == "/api/runtime/retry":
            retry_runtime_preparation()
            self._json({"ok": True})
            return
        if path == "/api/clear":
            logger.info("Пользователь очистил отображение журнала; файл сохранён.")
            self._json({"ok": True})
            return
        self._json({"error": "Not found"}, 404)

    def log_message(self, fmt: str, *args: object) -> None:
        return


def main() -> None:
    global PORT
    try:
        # A stable port keeps the browser's non-sensitive repository preference
        # available between launches (localStorage is scoped by origin).
        server = ThreadingHTTPServer((HOST, 8765), Handler)
    except OSError:
        logger.warning("Порт 8765 занят другим экземпляром; открывается отдельная панель на свободном порту.")
        server = ThreadingHTTPServer((HOST, 0), Handler)
    server.daemon_threads = True
    PORT = int(server.server_address[1])
    update_error = ROOT / "logs" / "update-error.log"
    if update_error.is_file():
        try:
            detail = update_error.read_text(encoding="utf-8", errors="replace").strip()
            logger.error("Последнее автоматическое обновление было отменено: %s", detail)
            update_error.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Не удалось прочитать отчёт об обновлении (%s).", type(exc).__name__)
    threading.Thread(target=_prepare_runtime, daemon=True).start()
    threading.Thread(target=_monitor_updates, args=(server,), daemon=True).start()
    url = "http://" + HOST + ":" + str(PORT) + "/"
    serve_thread = threading.Thread(target=server.serve_forever, daemon=True)
    serve_thread.start()

    # The updater accepts a restart only after the new server has answered a
    # local HTTP request. A successful import alone is not a readiness signal.
    health_marker = os.environ.pop("ZOOM_UPDATE_HEALTHCHECK", "")
    if health_marker:
        try:
            connection = http.client.HTTPConnection(HOST, PORT, timeout=5)
            connection.request("GET", "/")
            response = connection.getresponse()
            response.read()
            connection.close()
            if response.status != 200:
                raise RuntimeError(f"Local panel health check returned HTTP {response.status}")
            marker_path = Path(health_marker)
            marker_path.parent.mkdir(parents=True, exist_ok=True)
            marker_path.write_text(APP_BUILD + "\n", encoding="utf-8")
        except Exception as exc:
            logger.error("Не удалось подтвердить запуск обновлённой панели (%s).", type(exc).__name__)
            raise

    logger.info("Локальная панель запущена (сборка %s): %s", APP_BUILD, url)
    try:
        webbrowser.open(url, new=2)
    except Exception:
        logger.warning("Не удалось автоматически открыть браузер. Адрес панели: %s", url)
    try:
        serve_thread.join()
    except KeyboardInterrupt:
        logger.info("Остановка локальной панели.")
    finally:
        if serve_thread.is_alive():
            server.shutdown()
            serve_thread.join(timeout=5)
        server.server_close()
        with AUTH_LOCK:
            process = AUTH_PROCESS
        if process is not None and process.poll() is None:
            process.terminate()
        _cleanup_temporary_auth()


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Immich duplicate reviewer (macOS).
Run:  IMMICH_URL=https://photos.example.com IMMICH_API_KEY=xxx python3 immich_dupes.py
Optional: IMMICH_CA_FILE=/path/to/ca.pem for a private or self-signed certificate.
"""
import json, os, re, ssl, sys, urllib.request, urllib.error, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Edit these: a path containing any of these strings is colored (case-sensitive).
keep = []    # green, e.g. ["/library/", "/Originals/"]
trash = ["TBC", "dummy"]    # red

# Read KEY=value lines from .env next to this script; variables already set take priority.
ENV_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
if os.path.exists(ENV_FILE):
    with open(ENV_FILE, encoding="utf-8-sig") as f:
        for line in f:
            name, sep, value = line.strip().removeprefix("export ").partition("=")
            if sep and not name.startswith("#"):
                os.environ.setdefault(name.strip(), os.path.expanduser(value.strip().strip("\"'")))

URL = os.environ.get("IMMICH_URL", "").rstrip("/").removesuffix("/api")
if not URL.startswith(("https://", "http://")):
    sys.exit("Set IMMICH_URL, e.g. https://photos.example.com")
BASE = URL + "/api"
KEY = os.environ.get("IMMICH_API_KEY", "").strip()
if not KEY:
    sys.exit("Set IMMICH_API_KEY")
TLS = ssl.create_default_context()
if os.environ.get("IMMICH_CA_FILE"):
    TLS.load_verify_locations(os.environ["IMMICH_CA_FILE"])

class NoRedirect(urllib.request.HTTPRedirectHandler):
    # A redirect usually means a login page or http->https; never follow with the key.
    def redirect_request(self, *args):
        return None

OPENER = urllib.request.build_opener(NoRedirect, urllib.request.HTTPSHandler(context=TLS))
AGENT = "immich-dupes/1.1"

def check():
    try:
        req = urllib.request.Request(BASE + "/server/features", headers={"User-Agent": AGENT})
        with OPENER.open(req, timeout=20) as r:
            json.load(r)["trash"]
    except (OSError, ValueError, KeyError) as e:
        sys.exit(f"Cannot reach the Immich API at {BASE}: {e}")

HOSTS = ("localhost:8765", "127.0.0.1:8765")
GETS = r"/(duplicates|server/features|assets/[0-9a-f-]{36}/thumbnail\?size=preview|albums\?assetId=[0-9a-f-]{36})"

PAGE = r"""<!doctype html><meta charset="utf-8"><title>Duplicates</title>
<style>
body{font:13px system-ui;margin:8px;background:#111;color:#eee}
#grid{display:flex;flex-wrap:wrap;gap:12px}
.group{display:flex;flex-wrap:wrap;gap:4px;padding:4px;border:1px solid #555;border-radius:6px}
figure{margin:0;width:var(--w);cursor:pointer;border:4px solid transparent}
figure::before{content:"";display:block;height:2.8em}
figure.suggested{--c:#2c6;border:4px dashed var(--c)}
figure.suggested.loss{--c:#f44}
figure.suggested::before{content:"★ Immich suggests";color:var(--c);font-weight:bold}
figure.suggested.loss::before{content:"★ Immich suggests – EXIF would be lost"}
figure.keep{border-color:#2c6;border-style:solid}
figure.gone{opacity:.35;cursor:default}
img{width:100%;height:55vh;object-fit:contain;background:#000}
figcaption{overflow-wrap:anywhere;white-space:pre-line}
.group{display:grid;grid-template-columns:repeat(var(--cols),minmax(0,1fr));grid-auto-rows:var(--h)}
figure,figure.suggested{width:auto;box-sizing:border-box;display:flex;flex-direction:column;min-height:0;overflow:hidden}
figure::before{flex:none;height:1.3em;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
img{flex:1;height:auto;min-height:0}
.info{flex:0 1 auto;max-height:60%;overflow:auto;font-size:11px;line-height:1.2}
body{margin:4px 8px}p{margin:0 0 4px}
figure.suggested.ai::before{content:"★ AI suggests"}
figure.suggested.ai.loss::before{content:"★ AI suggests – EXIF would be lost"}
figure{position:relative}
figure[data-order]::after{content:attr(data-order);position:absolute;top:1.6em;left:4px;background:#2c6;color:#000;font-weight:bold;padding:2px 8px;border-radius:4px}
</style>
<p><b id="status">Loading…</b>&nbsp; Click = keep (green). <b>→</b> = trash the unselected and go to the next group.
<b>←</b> = previous group. Selecting 2 or more stacks them (first click = cover). <b>S</b> = select Immich's suggestion.
If nothing is selected, → changes nothing.</p>
<div id="reason" style="font-size:15px;color:#fb0;margin-bottom:4px"></div>
<div id="grid"></div>
<script>
const [KEEP,TRASH]=__RULES__;
let groups=[], pos=0, busy=false;
onresize=()=>{ if(groups[pos]) show(); };
const $=id=>document.getElementById(id);
const picks=new Map(), done=new Set();
async function api(path,body){
  const r=await fetch('/api'+path,body&&{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const t=await r.text();
  if(!r.ok) throw new Error(r.status+' '+t);
  return t?JSON.parse(t):null;
}
function keep(){
  const id=groups[pos].duplicateId;
  if(!picks.has(id)) picks.set(id,new Set());
  return picks.get(id);
}
const TAGS={dateTimeOriginal:'DateTimeOriginal',timeZone:'OffsetTimeOriginal',make:'Make',model:'Model',
  lensModel:'LensModel',fNumber:'FNumber',exposureTime:'ExposureTime',iso:'ISO',focalLength:'FocalLength'};
const has=v=>v!=null&&v!=='';
// Tags that another copy has and this one lacks or records differently
function lost(a,assets){
  const x=a.exifInfo||{}, others=assets.filter(o=>o.id!==a.id).map(o=>o.exifInfo||{});
  const norm=(k,v)=>k==='dateTimeOriginal'?Date.parse(v):v;
  const out=Object.keys(TAGS).filter(k=>others.some(o=>has(o[k])&&(!has(x[k])||norm(k,o[k])!==norm(k,x[k])))).map(k=>TAGS[k]);
  // Immich copies GPS only if every geotagged copy has the same coordinates
  const gps=new Set(assets.map(o=>o.exifInfo||{}).filter(e=>has(e.latitude)&&has(e.longitude)).map(e=>e.latitude+','+e.longitude));
  if(gps.size>1) out.push('GPSLatitude','GPSLongitude');
  return out;
}
// Lines for the values on copy a that no suggested photo has
function atRisk(a,g){
  const ids=g.suggestedKeepAssetIds||[];
  const kept=g.assets.filter(o=>ids.includes(o.id)).map(o=>o.exifInfo||{});
  if(!kept.length||ids.includes(a.id)) return [];
  const x=a.exifInfo||{}, norm=(k,v)=>k==='dateTimeOriginal'?Date.parse(v):v;
  const out=Object.keys(TAGS).filter(k=>has(x[k])&&!kept.some(e=>has(e[k])&&norm(k,e[k])===norm(k,x[k])))
    .map(k=>({text:TAGS[k]+': '+(k==='dateTimeOriginal'?new Date(x[k]).toLocaleString():x[k]),
      missing:!kept.some(e=>has(e[k]))}));
  const at=e=>has(e.latitude)&&has(e.longitude)?e.latitude+','+e.longitude:null;
  const all=new Set(g.assets.map(o=>at(o.exifInfo||{})).filter(Boolean));
  if(all.size>1&&at(x)&&!kept.some(e=>at(e)===at(x))) {
    const missing=!kept.some(e=>at(e));
    for(const [tag,v] of [['GPSLatitude',x.latitude],['GPSLongitude',x.longitude]]) out.push({text:tag+': '+v.toFixed(6),missing});
  }
  return out;
}
function show(){
  const g=groups[pos];
  $('grid').replaceChildren();
  $('reason').textContent=g&&g.reason?'AI reason: '+g.reason:'';
  if(g) $('status').textContent=`Group ${pos+1} of ${groups.length}`;
  if(!g){ $('status').textContent=groups.length?'End of list. Press ← to look back.':'No duplicates found.'; return; }
  const box=document.createElement('div'); box.className='group';
  const n=g.assets.length, rows=n>4?2:1;
  box.style.setProperty('--cols',rows>1?Math.min(4,Math.ceil(n/2)):n);
  box.style.setProperty('--h',Math.floor((innerHeight-$('grid').offsetTop-28)/rows)+'px');
  for(const a of g.assets){
    const f=document.createElement('figure'), i=new Image(), c=document.createElement('figcaption'), x=a.exifInfo||{};
    const miss=lost(a,g.assets); f.dataset.id=a.id; f.classList.toggle('suggested',(g.suggestedKeepAssetIds||[]).includes(a.id)); f.classList.toggle('loss',miss.length>0); f.classList.toggle('ai',!!g.ai); i.src='/api/assets/'+a.id+'/thumbnail?size=preview';
    c.textContent=`${a.originalFileName} · ${x.exifImageWidth||'?'}×${x.exifImageHeight||'?'} · ${((x.fileSizeInByte||0)/1e6).toFixed(1)} MB`;
    const when=d=>d?new Date(d).toLocaleString():'—';
    const gps=x.latitude!=null&&x.longitude!=null?`${x.latitude.toFixed(6)}, ${x.longitude.toFixed(6)}`:'—';
    const place=[x.city,x.state,x.country].filter(Boolean).join(', ');
    const path=a.originalPath||'—', ps=document.createElement('span');
    const match=l=>l.some(t=>t&&path.includes(t));
    ps.textContent='Path: '+path; ps.style.color=match(KEEP)?'#2c6':match(TRASH)?'#f44':'';
    c.append('\n',ps,`\nCreated: ${when(a.fileCreatedAt)}\nUpdated: ${when(a.fileModifiedAt)}\nOriginal date: ${when(x.dateTimeOriginal)}\nGPS: ${gps}${place?' ('+place+')':''}`);
    const al=document.createElement('div'); al.textContent='Album: …';
    api('/albums?assetId='+a.id)
      .then(l=>al.textContent='Album: '+(l.map(v=>v.albumName).join(', ')||'none'))
      .catch(e=>al.textContent='Album: unavailable ('+(e.message.startsWith('403')?'key needs album.read':e.message)+')');
    f.onclick=()=>{
      if(busy||done.has(g.duplicateId)) return;
      const k=keep(); k.has(a.id)?k.delete(a.id):k.add(a.id); paint();
    };
    f.append(i,c,al);
    const risk=atRisk(a,g);
    if(risk.length){
      for(const t of risk){
        const r=document.createElement('div'); r.style.color='#ff0';
        r.textContent=t.text; f.append(r);
      }
    }
    if(f.classList.contains('suggested')&&miss.length){
      const w=document.createElement('div'); w.style.color='#f44'; w.textContent='Would lose: '+miss.join(', '); f.append(w);
    } const info=document.createElement('div'); info.className='info';
    info.append(...[...f.children].slice(1)); f.append(info); box.append(f);
  }
  $('grid').append(box);
  $('status').textContent=`Group ${pos+1} of ${groups.length}`+(done.has(g.duplicateId)?' (already saved; restore from Immich Trash if needed)':'');
  paint(); scrollTo(0,0);
}
function paint(){
  const k=keep(), saved=done.has(groups[pos].duplicateId);
  document.querySelectorAll('figure').forEach(f=>{
    const on=k.has(f.dataset.id);
    f.classList.toggle('keep',on); f.classList.toggle('gone',saved&&!on);
    if(on&&k.size>1){ const n=[...k].indexOf(f.dataset.id); f.dataset.order=n?n+1:'COVER'; }
    else delete f.dataset.order;
  });
}
// A failed fetch keeps the results already loaded, so it never blocks moving on
async function loadAI(){
  try{
    const ai=await (await fetch('/ai',{cache:'no-store'})).json();
    for(const g of groups){
      const r=ai[g.duplicateId];
      if(r&&r.assets.join()===g.assets.map(a=>a.id).sort().join()){ g.suggestedKeepAssetIds=r.keep; g.reason=r.reason; g.ai=true; }
    }
  }catch(err){ console.warn('AI results not loaded',err); }
}
async function forward(){
  const g=groups[pos];
  if(!g) return;
  const k=keep();
  if(k.size && !done.has(g.duplicateId)){
    $('status').textContent='Saving…';
    const r=await api('/duplicates/resolve',{groups:[{duplicateId:g.duplicateId,
      keepAssetIds:[...k],
      trashAssetIds:g.assets.map(a=>a.id).filter(id=>!k.has(id))}]});
    const bad=(Array.isArray(r)?r:(r&&r.results)||[]).filter(x=>x.success===false);
    if(bad.length) throw new Error('Save failed: '+JSON.stringify(bad));
    done.add(g.duplicateId);
    // Stack only after resolving: Immich leaves stacked photos out of duplicate groups. First ID is the cover.
    if(k.size>1){
      try{ await api('/stacks',{assetIds:[...k]}); }
      catch(err){ throw new Error('Saved, but NOT stacked. Stack these in Immich, or press → to continue. '+err.message); }
    }
  }
  await loadAI();
  pos++; show();
}
onkeydown=async e=>{
  if(busy||e.repeat||e.ctrlKey||e.metaKey||e.altKey) return;
  if(e.key==='ArrowLeft'){ e.preventDefault(); if(pos>0){pos--; show();} }
  if(e.key.toLowerCase()==='s' && groups[pos] && !done.has(groups[pos].duplicateId)){
    (groups[pos].suggestedKeepAssetIds||[]).forEach(id=>keep().add(id)); paint();
  }
  if(e.key==='ArrowRight'){
    e.preventDefault(); busy=true;
    try{await forward();}catch(err){$('status').textContent=err.message;}
    busy=false;
  }
};
(async()=>{
  try{
    const f=await api('/server/features');
    if(!f.trash) throw new Error('Trash is disabled in Immich, so deletes would be permanent. Enable it first.');
    groups=await api('/duplicates');
    await loadAI();
    show();
  }catch(err){$('status').textContent=err.message;}
})();
</script>"""

class Handler(BaseHTTPRequestHandler):
    def reply(self, code, data, ctype="text/plain"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def forward(self, path, body=None):
        req = urllib.request.Request(BASE + path, data=body,
              headers={"x-api-key": KEY, "Content-Type": "application/json",
                       "User-Agent": AGENT})
        try:
            with OPENER.open(req, timeout=300) as r:
                self.reply(r.status, r.read(), r.headers.get("Content-Type", "application/json"))
        except urllib.error.HTTPError as e:
            self.reply(e.code, e.read())
        except OSError as e:
            self.reply(502, str(e).encode())

    def do_GET(self):
        if self.headers.get("Host") not in HOSTS:
            return self.reply(403, b"forbidden")
        if self.path == "/":
            return self.reply(200, PAGE.replace("__RULES__", json.dumps([keep, trash])).encode(), "text/html; charset=utf-8")
        if self.path == "/ai":
            data = b"{}"
            if os.path.exists("ai_results.json"):
                with open("ai_results.json", "rb") as f:
                    data = f.read()
            return self.reply(200, data, "application/json")
        if self.path.startswith("/api") and re.fullmatch(GETS, self.path[4:]):
            return self.forward(self.path[4:])
        self.reply(404, b"not found")

    def do_POST(self):
        if (self.headers.get("Host") not in HOSTS or self.path not in ("/api/duplicates/resolve", "/api/stacks")
                or self.headers.get("Content-Type") != "application/json"):
            return self.reply(403, b"forbidden")
        self.forward(self.path[4:], self.rfile.read(int(self.headers["Content-Length"])))

    def log_message(self, *args):
        pass

check()
server = ThreadingHTTPServer(("127.0.0.1", 8765), Handler)
print("Open http://localhost:8765 (Ctrl+C to quit)")
# webbrowser.open("http://localhost:8765")
try:
    server.serve_forever()
except KeyboardInterrupt:
    pass

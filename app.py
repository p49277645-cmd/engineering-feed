import os, json, sqlite3
from flask import Flask, request, jsonify, Response, send_from_directory
import search_engine as engine

BASE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(BASE, "state.db")
app = Flask(__name__, template_folder="templates", static_folder=None)
MEM = {}

MANIFEST = {
    "name": "ENGFEED 2.0 · научная лента", "short_name": "ENGFEED", "start_url": "/", "scope": "/",
    "display": "standalone", "background_color": "#080D16", "theme_color": "#080D16",
    "orientation": "portrait-primary",
    "icons": [{"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"},
              {"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "maskable"}],
}
ICON_SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512"><rect width="512" height="512" rx="112" fill="#080D16"/><circle cx="256" cy="256" r="150" fill="none" stroke="#1E3A5F" stroke-width="26"/><circle cx="256" cy="256" r="150" fill="none" stroke="#398BFF" stroke-width="26" stroke-dasharray="220 722" stroke-linecap="round" transform="rotate(-90 256 256)"/><circle cx="256" cy="256" r="86" fill="none" stroke="#12203A" stroke-width="18"/><circle cx="256" cy="256" r="86" fill="none" stroke="#4CC3FF" stroke-width="18" stroke-dasharray="120 420" stroke-linecap="round" transform="rotate(40 256 256)"/><circle cx="256" cy="256" r="26" fill="#398BFF"/><circle cx="382" cy="180" r="14" fill="#FF941F"/></svg>'
SW_JS = """
var CACHE='engfeed-v3';
self.addEventListener('install',function(e){e.waitUntil(caches.open(CACHE).then(function(c){return c.addAll(['/','/manifest.webmanifest','/icon.svg']);}).then(function(){return self.skipWaiting();}));});
self.addEventListener('activate',function(e){e.waitUntil(caches.keys().then(function(ks){return Promise.all(ks.filter(function(k){return k!==CACHE;}).map(function(k){return caches.delete(k);}));}).then(function(){return self.clients.claim();}));});
self.addEventListener('fetch',function(e){
  if(e.request.method!=='GET') return;
  var url=new URL(e.request.url);
  if(e.request.mode==='navigate'){e.respondWith(fetch(e.request).then(function(r){var c=r.clone();caches.open(CACHE).then(function(cc){cc.put('/',c);});return r;}).catch(function(){return caches.match('/');}));return;}
  if(url.pathname==='/api/state'){e.respondWith(fetch(e.request).then(function(r){var c=r.clone();caches.open(CACHE).then(function(cc){cc.put(e.request,c);});return r;}).catch(function(){return caches.match(e.request);}));return;}
  if(url.origin===location.origin&&url.pathname!=='/api/search'){e.respondWith(caches.match(e.request).then(function(h){return h||fetch(e.request).then(function(r){var c=r.clone();caches.open(CACHE).then(function(cc){cc.put(e.request,c);});return r;});}));}
});
"""


def db():
    try:
        c = sqlite3.connect(DB, timeout=5)
        c.execute("CREATE TABLE IF NOT EXISTS state(k TEXT PRIMARY KEY, v TEXT)")
        return c
    except Exception:
        return None


def state_get():
    c = db()
    if c is None:
        return MEM.get("me")
    try:
        row = c.execute("SELECT v FROM state WHERE k='me'").fetchone()
        return json.loads(row[0]) if row else None
    except Exception:
        return MEM.get("me")
    finally:
        c.close()


def state_put(data):
    MEM["me"] = data
    c = db()
    if c is None:
        return
    try:
        c.execute("INSERT INTO state(k,v) VALUES('me',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (json.dumps(data, ensure_ascii=False),))
        c.commit()
    except Exception:
        pass
    finally:
        c.close()


@app.route("/healthz")
def healthz():
    return jsonify({"ok": True})


@app.route("/assets/<path:fn>")
def assets(fn):
    resp = send_from_directory(os.path.join(BASE, "assets"), fn)
    resp.headers["Cache-Control"] = "public, max-age=604800"
    return resp


@app.route("/")
def index():
    try:
        with open(os.path.join(BASE, "templates", "index.html"), "rb") as f:
            return Response(f.read(), mimetype="text/html", headers={"Cache-Control": "no-store"})
    except Exception:
        return Response("<!DOCTYPE html><meta charset='utf-8'><title>ENGFEED</title><body style='background:#080D16;color:#F1F5FC;font-family:sans-serif;padding:40px'><h1>ENGFEED</h1><p>templates/index.html не найден.</p>", mimetype="text/html")


@app.route("/manifest.webmanifest")
def manifest():
    return Response(json.dumps(MANIFEST, ensure_ascii=False), mimetype="application/manifest+json")


@app.route("/icon.svg")
def icon():
    return Response(ICON_SVG, mimetype="image/svg+xml")


@app.route("/sw.js")
def sw():
    return Response(SW_JS, mimetype="application/javascript", headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-store"})


@app.route("/api/state", methods=["GET", "PUT"])
def state():
    if request.method == "GET":
        return jsonify(state_get() or {})
    state_put(request.get_json(force=True, silent=True) or {})
    return jsonify({"ok": True})


@app.route("/api/search")
def api_search():
    return jsonify(engine.search(request.args.get("cat", ""),
                                 request.args.get("depth", 1),
                                 request.args.get("force") == "1"))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))

# Conexión con YouTube (YouTube Data API v3), solo con la biblioteca estándar de Python.
# - autorizar: abre Google en el navegador; el dueño elige su canal y pulsa «Permitir». El permiso se guarda cifrado (DPAPI).
# - subir: SOLO sube vídeos de un paquete que el dueño haya APROBADO (y cuyo archivo no haya cambiado desde la aprobación).
#   Siempre se suben en PRIVADO; si hay fecha de agenda se pone publishAt (YouTube lo hará público a esa hora, si el proyecto de API
#   está verificado por Google; mientras no lo esté, YouTube los mantiene privados y el dueño los publica desde YouTube Studio).
import base64, hashlib, http.server, json, os, secrets, sys, threading, time, urllib.parse, urllib.request, webbrowser
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); import nucleo as N
SCOPE = "https://www.googleapis.com/auth/youtube"  # subir, poner miniaturas y leer los datos del propio canal
API = "https://www.googleapis.com/youtube/v3"

def _cliente(): return json.loads(N.leer_secreto("youtube_cliente"))["installed"]
def _post(url, datos):
    r = urllib.request.Request(url, data=urllib.parse.urlencode(datos).encode(), method="POST")
    with urllib.request.urlopen(r, timeout=60) as f: return json.loads(f.read())

def autorizar(espera_s=300, abrir=True):
    c = _cliente(); ver = secrets.token_urlsafe(64); reto = base64.urlsafe_b64encode(hashlib.sha256(ver.encode()).digest()).rstrip(b"=").decode()
    estado = secrets.token_urlsafe(16); res = {}
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if q.get("state", [""])[0] == estado: res.update({k: v[0] for k, v in q.items()})
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.end_headers()
            self.wfile.write(("<h2>Listo. Ya puedes cerrar esta pestaña y volver con Claude.</h2>" if "code" in res else "<h2>No se concedió el permiso.</h2>").encode())
        def log_message(self, *a): pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H); redir = f"http://127.0.0.1:{srv.server_port}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({"client_id": c["client_id"], "redirect_uri": redir, "response_type": "code", "scope": SCOPE,
          "access_type": "offline", "prompt": "consent", "state": estado, "code_challenge": reto, "code_challenge_method": "S256"})
    (N.REGISTRO / "youtube_url.txt").write_text(url, encoding="utf-8")
    if abrir: webbrowser.open(url)
    print("Se abrió Google en el navegador. Si no, abre este enlace:\n" + url, flush=True)
    t0 = time.time()
    while "code" not in res and "error" not in res and time.time() - t0 < espera_s: time.sleep(1)
    srv.shutdown(); (N.REGISTRO / "youtube_url.txt").unlink(missing_ok=True)
    if "code" not in res: print("SIN PERMISO:", res.get("error", "tiempo agotado")); return False
    tok = _post("https://oauth2.googleapis.com/token", {"code": res["code"], "client_id": c["client_id"], "client_secret": c["client_secret"], "redirect_uri": redir, "grant_type": "authorization_code", "code_verifier": ver})
    if not tok.get("refresh_token"): print("Google no devolvió permiso permanente:", list(tok)); return False
    N.guardar_secreto("youtube_refresh", tok["refresh_token"]); N.log("YouTube autorizado (permiso guardado cifrado)")
    print("AUTORIZADO. Canal:", canal()); return True

_acc = {"t": 0, "v": None}
def _token():
    if _acc["v"] and time.time() < _acc["t"]: return _acc["v"]
    c = _cliente(); ref = N.leer_secreto("youtube_refresh")
    if not ref: raise RuntimeError("YouTube no está autorizado todavía (python estudio/youtube.py autorizar)")
    t = _post("https://oauth2.googleapis.com/token", {"client_id": c["client_id"], "client_secret": c["client_secret"], "refresh_token": ref, "grant_type": "refresh_token"})
    _acc.update(v=t["access_token"], t=time.time() + t.get("expires_in", 3600) - 120); return _acc["v"]
def _api(metodo, url, cuerpo=None, cab=None, datos=None):
    h = {"Authorization": "Bearer " + _token(), **(cab or {})}
    if cuerpo is not None: datos = json.dumps(cuerpo).encode(); h["Content-Type"] = "application/json; charset=UTF-8"
    r = urllib.request.Request(url, data=datos, headers=h, method=metodo)
    with urllib.request.urlopen(r, timeout=300) as f: return f.status, dict(f.headers), f.read()

def canal():
    _, _, b = _api("GET", API + "/channels?part=snippet,statistics&mine=true"); it = json.loads(b).get("items", [])
    if not it: return None
    c = it[0]; cfg = N.config(); cfg["youtube_canal"] = {"id": c["id"], "titulo": c["snippet"]["title"]}; N.guardar_config(cfg)
    return f'{c["snippet"]["title"]} ({c["id"]}) — {c["statistics"].get("subscriberCount", "?")} suscriptores, {c["statistics"].get("videoCount", "?")} vídeos'

def subir_archivo(ruta: Path, titulo, descripcion, etiquetas=(), publicar_en_utc=None, miniatura=None, categoria="27"):
    """Subida reanudable en PRIVADO. publicar_en_utc: ISO 8601 (opcional). Devuelve el id del vídeo."""
    estado = {"privacyStatus": "private", "selfDeclaredMadeForKids": False}
    if publicar_en_utc: estado["publishAt"] = publicar_en_utc
    meta = {"snippet": {"title": titulo[:100], "description": descripcion[:4900], "tags": list(etiquetas)[:30], "categoryId": categoria, "defaultLanguage": "es", "defaultAudioLanguage": "es"}, "status": estado}
    tam = ruta.stat().st_size
    _, h, _ = _api("POST", "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status", meta,
                   {"X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(tam)})
    destino = h.get("Location") or h.get("location"); TROZO = 16 * 1024 * 1024; pos = 0
    with open(ruta, "rb") as f:
        while pos < tam:
            f.seek(pos); trozo = f.read(TROZO); fin = pos + len(trozo) - 1
            for intento in range(5):
                try:
                    st, h2, b = _api("PUT", destino, cab={"Content-Range": f"bytes {pos}-{fin}/{tam}", "Content-Type": "video/mp4"}, datos=trozo); break
                except urllib.error.HTTPError as e:
                    if e.code == 308: st, h2, b = 308, dict(e.headers), b""; break
                    if e.code >= 500 and intento < 4: time.sleep(2 ** intento * 3); continue
                    raise
                except OSError:
                    if intento < 4: time.sleep(2 ** intento * 3); continue
                    raise
            if st == 308:
                r = h2.get("Range") or h2.get("range"); pos = int(r.split("-")[1]) + 1 if r else 0
            else: vid = json.loads(b)["id"]; break
            print(f"  subido {pos * 100 // tam}%", flush=True)
    if miniatura and Path(miniatura).exists():
        try: _api("POST", f"https://www.googleapis.com/upload/youtube/v3/thumbnails/set?videoId={vid}", cab={"Content-Type": "image/jpeg"}, datos=Path(miniatura).read_bytes())
        except Exception as e: print("  (miniatura no aplicada:", e, ")")
    return vid

def subir_del_paquete(pid, clave):
    """Sube UN vídeo del paquete, solo si el dueño lo aprobó y el archivo es exactamente el aprobado."""
    m = N.paquete(pid); v = next(v for v in m["videos"] if v["clave"] == clave)
    if v["estado"] not in ("aprobado", "agendado"): raise PermissionError(f"«{v['titulo']}» no está aprobado (estado: {v['estado']}). No se sube nada sin tu aprobación.")
    if v.get("youtube_id"): return v["youtube_id"]  # ya subido: nunca duplicar
    ruta = N.RAIZ / v["archivo"]
    if N.sha256(ruta) != v.get("aprobado_sha"): raise PermissionError("el archivo cambió después de aprobarlo: hay que volver a aprobarlo")
    cal = next((e for e in N.calendario() if e["paquete"] == pid and e["clave"] == clave and e["estado"] != "cancelado"), None)
    cuando = cal["utc"].replace("+00:00", "Z") if cal else None
    if cuando and N.dt.datetime.fromisoformat(cal["utc"]) <= N.ahora_utc() + N.dt.timedelta(minutes=20): cuando = None  # fecha pasada: queda privado
    etiquetas = [t.strip("#") for t in v["descripcion"].split() if t.startswith("#")]
    vid = subir_archivo(ruta, v["titulo"], v["descripcion"], etiquetas, cuando, N.RAIZ / v["portada"] if v.get("portada") else None)
    v["youtube_id"] = vid; v["youtube_subido"] = N.ahora_utc().isoformat(); v["notas"].append(f"subido a YouTube en privado ({vid})" + (f", programado {cuando}" if cuando else ""))
    m["historial"].append({"t": N.ahora_utc().isoformat(), "video": clave, "de": v["estado"], "a": v["estado"], "quien": "youtube", "nota": f"subido {vid}"})
    N.guardar_json(N.PAQUETES / f"{pid}.json", m); N.log(f"YouTube: {pid}/{clave} subido en privado → {vid}")
    return vid

if __name__ == "__main__":
    a = sys.argv[1:] or ["canal"]
    if a[0] == "autorizar": autorizar()
    elif a[0] == "autorizar_fondo": print(autorizar(900, abrir=False), file=open(N.REGISTRO / "youtube_autorizar.txt", "w", encoding="utf-8"))
    elif a[0] == "canal": print(canal())
    elif a[0] == "subir": print("https://youtu.be/" + subir_del_paquete(a[1], a[2]))

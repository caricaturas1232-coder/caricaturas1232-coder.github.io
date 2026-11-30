# Núcleo de Animation AI Studio: rutas, configuración, secretos (DPAPI), paquetes (manifiestos y versiones) y calendario.
# Solo usa la biblioteca estándar de Python (no instala nada). Claude es quien decide; esto solo guarda y ejecuta.
import json, os, sys, hashlib, time, datetime as dt, random, string, shutil, threading
from pathlib import Path

BASE = Path(__file__).resolve().parent            # .../mi-primer-short/estudio
RAIZ = BASE.parent                                 # .../mi-primer-short
CONFIG = BASE / "config.json"
SECRETOS = BASE / "secretos"
PAQUETES = BASE / "paquetes"
BANDEJA = BASE / "bandeja"
VISTAS = BASE / "vistas"
REGISTRO = BASE / "registro"
CALENDARIO = BASE / "calendario.json"
for d in (SECRETOS, PAQUETES, BANDEJA, VISTAS, REGISTRO): d.mkdir(parents=True, exist_ok=True)
_lock = threading.Lock()

def log(msg: str, archivo="estudio.log"):
    linea = f"{dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')} {msg}\n"
    with _lock, open(REGISTRO / archivo, "a", encoding="utf-8") as f: f.write(linea)

def leer_json(p: Path, defecto=None):
    try: return json.loads(Path(p).read_text(encoding="utf-8"))
    except FileNotFoundError: return defecto
def guardar_json(p: Path, datos):
    p = Path(p); tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(datos, ensure_ascii=False, indent=1), encoding="utf-8"); os.replace(tmp, p)  # escritura atómica

CONFIG_DEFECTO = {
    "telegram_usuario_id": None,          # se llena al emparejar: el bot solo obedece a este ID
    "codigo_emparejamiento": None,
    "publicacion": {"zona": "Europe/Lisbon", "horas": ["18:00", "20:00"], "min_separacion_min": 60, "dias_ventana": 30},
    "telegram_max_mb": 49,
}
def config():
    c = leer_json(CONFIG, None)
    if c is None:
        c = json.loads(json.dumps(CONFIG_DEFECTO)); c["codigo_emparejamiento"] = "".join(random.choice(string.digits) for _ in range(6)); guardar_json(CONFIG, c)
    for k, v in CONFIG_DEFECTO.items(): c.setdefault(k, v)
    return c
def guardar_config(c): guardar_json(CONFIG, c)

# ---------------- secretos: Windows DPAPI (cifrado ligado a tu usuario de Windows; nunca en texto plano) ----------------
def _dpapi(datos: bytes, cifrar: bool) -> bytes:
    import ctypes
    from ctypes import wintypes
    class BLOB(ctypes.Structure): _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]
    buf = ctypes.create_string_buffer(datos, len(datos)); entrada = BLOB(len(datos), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))); salida = BLOB()
    c = ctypes.windll.crypt32
    ok = c.CryptProtectData(ctypes.byref(entrada), "estudio", None, None, None, 0, ctypes.byref(salida)) if cifrar else c.CryptUnprotectData(ctypes.byref(entrada), None, None, None, None, 0, ctypes.byref(salida))
    if not ok: raise OSError("DPAPI falló")
    res = ctypes.string_at(salida.pbData, salida.cbData); ctypes.windll.kernel32.LocalFree(salida.pbData); return res
def guardar_secreto(nombre: str, valor: str): (SECRETOS / f"{nombre}.dpapi").write_bytes(_dpapi(valor.encode(), True))
def leer_secreto(nombre: str):
    p = SECRETOS / f"{nombre}.dpapi"
    return _dpapi(p.read_bytes(), False).decode() if p.exists() else None
def importar_token_pegado():
    """Si el usuario pegó el token en secretos/PEGAR_TOKEN_AQUI.txt, lo cifra y borra el archivo en texto plano."""
    p = SECRETOS / "PEGAR_TOKEN_AQUI.txt"
    if p.exists():
        t = p.read_text(encoding="utf-8").strip()
        if ":" in t and len(t) > 30:
            guardar_secreto("telegram_token", t); p.unlink(); log("token de Telegram importado y cifrado (DPAPI); archivo en texto plano borrado"); return True
    return False

# ---------------- hora de Lisboa sin depender de tzdata (UE: horario de verano del último domingo de marzo al último de octubre, 01:00 UTC) ----------------
def _ultimo_domingo(anio, mes):
    d = dt.date(anio, mes + 1, 1) - dt.timedelta(days=1) if mes < 12 else dt.date(anio, 12, 31)
    return d - dt.timedelta(days=(d.weekday() + 1) % 7)
def offset_lisboa(utc: dt.datetime) -> dt.timedelta:
    a = utc.year; ini = dt.datetime.combine(_ultimo_domingo(a, 3), dt.time(1), dt.timezone.utc); fin = dt.datetime.combine(_ultimo_domingo(a, 10), dt.time(1), dt.timezone.utc)
    return dt.timedelta(hours=1) if ini <= utc < fin else dt.timedelta(0)
def a_lisboa(utc: dt.datetime) -> dt.datetime: return (utc + offset_lisboa(utc)).replace(tzinfo=None)
def de_lisboa(local: dt.datetime) -> dt.datetime:
    g = local.replace(tzinfo=dt.timezone.utc); u = g - offset_lisboa(g)
    if a_lisboa(u) != local: u = g - offset_lisboa(u)
    return u
def ahora_utc(): return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)

# ---------------- paquetes ----------------
ESTADOS = ["producido", "en_correccion", "aprobado", "agendado", "publicado", "rechazado"]
def sha256(p: Path, bloque=1 << 20):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while (b := f.read(bloque)): h.update(b)
    return h.hexdigest()
def _leer_guion(p: Path):
    t = p.read_text(encoding="utf-8") if p.exists() else ""; tit = desc = ""
    for l in t.splitlines():
        if l.startswith("Título:") and not tit: tit = l.split(":", 1)[1].strip()
        if l.startswith("Descripción:") and not desc: desc = l.split(":", 1)[1].strip()
    return tit, desc
def registrar_paquete_desde_subir(pid: str, carpeta_subir: Path, tema: str):
    """Crea (o actualiza sin perder estados) el manifiesto de un paquete a partir de su carpeta SUBIR_…"""
    m = leer_json(PAQUETES / f"{pid}.json", None) or {"id": pid, "tema": tema, "creado": ahora_utc().isoformat(), "carpeta_subir": str(carpeta_subir.relative_to(RAIZ)), "videos": [], "historial": []}
    previos = {v["clave"]: v for v in m["videos"]}; videos = []
    for sub in sorted(p for p in carpeta_subir.iterdir() if p.is_dir()):
        mp4 = next(iter(sorted(sub.glob("*.mp4"))), None)
        if not mp4: continue
        clave = "largo" if sub.name.startswith("0_") else f"short{sub.name.split('_')[0]}"
        tit, desc = _leer_guion(sub / "GUION.md"); h = sha256(mp4); v = previos.get(clave, {"clave": clave, "estado": "producido", "version": 1, "aprobado_sha": None, "agenda": None, "notas": []})
        if v.get("sha256") and v["sha256"] != h:  # el archivo cambió: nueva versión y, si estaba aprobado, vuelve a pedir autorización
            v["version"] += 1
            if v["estado"] in ("aprobado", "agendado"): v["estado"] = "producido"; v["notas"].append("cambió después de aprobarse: necesita nueva autorización")
        v.update({"tipo": "largo" if clave == "largo" else "short", "titulo": tit or mp4.stem, "descripcion": desc, "archivo": str(mp4.relative_to(RAIZ)),
                  "portada": str((sub / "Portada.jpg").relative_to(RAIZ)) if (sub / "Portada.jpg").exists() else None, "sha256": h, "mb": round(mp4.stat().st_size / 1e6, 1)})
        videos.append(v)
    m["videos"] = videos; guardar_json(PAQUETES / f"{pid}.json", m); return m
def paquetes(): return [leer_json(p) for p in sorted(PAQUETES.glob("*.json"))]
def paquete(pid): return leer_json(PAQUETES / f"{pid}.json")
def cambiar_estado(pid: str, clave: str, nuevo: str, quien="usuario", nota=""):
    assert nuevo in ESTADOS, nuevo
    m = paquete(pid); v = next(v for v in m["videos"] if v["clave"] == clave); ant = v["estado"]
    if nuevo in ("aprobado", "agendado"):
        actual = sha256(RAIZ / v["archivo"])
        if actual != v["sha256"]: raise ValueError("el archivo cambió desde la última revisión; vuelve a registrar el paquete antes de aprobar")
        v["aprobado_sha"] = actual
    v["estado"] = nuevo
    if nota: v["notas"].append(nota)
    m["historial"].append({"t": ahora_utc().isoformat(), "clave": clave, "de": ant, "a": nuevo, "quien": quien, "nota": nota}); guardar_json(PAQUETES / f"{pid}.json", m)
    log(f"paquete {pid} {clave}: {ant} -> {nuevo} ({quien}) {nota}"); return v

# ---------------- calendario (30 días, mínimo 60 min entre publicaciones, hora de Lisboa) ----------------
def calendario(): return leer_json(CALENDARIO, [])
def _choca(utc: dt.datetime, ocupados, sep_min):
    return any(abs((utc - dt.datetime.fromisoformat(o)).total_seconds()) < sep_min * 60 for o in ocupados)
def siguiente_hueco(local: dt.datetime, ocupados, sep_min: int, paso_min=15):
    """Primer horario >= local (hora de Lisboa) que esté a >= sep_min de cualquier publicación ya agendada."""
    t = local
    for _ in range(4 * 24 * 60):
        u = de_lisboa(t)
        if not _choca(u, ocupados, sep_min): return t, u
        t += dt.timedelta(minutes=paso_min)
    raise RuntimeError("no hay hueco")
def planificar(pid: str, dia1: dt.date, cfg=None, aplicar=False):
    """Día 1: largo + short 1; días 2–7: un short por día. Solo agenda vídeos APROBADOS. Devuelve la lista de asignaciones."""
    cfg = cfg or config()["publicacion"]; sep = cfg["min_separacion_min"]; horas = [dt.time(*map(int, h.split(":"))) for h in cfg["horas"]]
    m = paquete(pid); cal = calendario(); ocup = [e["utc"] for e in cal if e["estado"] != "cancelado"]; asign = []
    orden = [("largo", 0, 0), ("short1", 0, 1)] + [(f"short{n}", n - 1, 0) for n in range(2, 8)]
    for clave, dia, h in orden:
        v = next((x for x in m["videos"] if x["clave"] == clave), None)
        if not v or v["estado"] != "aprobado": continue
        if any(e["paquete"] == pid and e["clave"] == clave and e["estado"] != "cancelado" for e in cal): continue  # sin duplicados
        local = dt.datetime.combine(dia1 + dt.timedelta(days=dia), horas[min(h, len(horas) - 1)])
        if h > 0 and asign and asign[-1]["dia"] == dia: local = max(local, dt.datetime.fromisoformat(asign[-1]["local"]) + dt.timedelta(minutes=sep))
        l2, u = siguiente_hueco(local, ocup, sep); ocup.append(u.isoformat())
        asign.append({"paquete": pid, "clave": clave, "titulo": v["titulo"], "dia": dia, "local": l2.isoformat(), "utc": u.isoformat(), "estado": "agendado"})
    if aplicar:
        guardar_json(CALENDARIO, sorted(cal + asign, key=lambda e: e["utc"]))
        for a in asign: cambiar_estado(pid, a["clave"], "agendado", "calendario", f"agendado para {a['local']} (Lisboa)")
    return asign
def mover(pid: str, clave: str, nuevo_local: dt.datetime):
    cal = calendario(); sep = config()["publicacion"]["min_separacion_min"]
    e = next(e for e in cal if e["paquete"] == pid and e["clave"] == clave and e["estado"] != "cancelado")
    otros = [x["utc"] for x in cal if x is not e and x["estado"] != "cancelado"]; l2, u = siguiente_hueco(nuevo_local, otros, sep)
    e["local"], e["utc"] = l2.isoformat(), u.isoformat(); guardar_json(CALENDARIO, sorted(cal, key=lambda x: x["utc"])); return e
def vista_calendario(dias=30, desde=None):
    desde = desde or a_lisboa(ahora_utc()).date(); hasta = desde + dt.timedelta(days=dias)
    return [e for e in calendario() if e["estado"] != "cancelado" and desde <= dt.datetime.fromisoformat(e["local"]).date() < hasta]

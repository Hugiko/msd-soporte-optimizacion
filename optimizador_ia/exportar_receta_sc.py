"""Pieza del optimizador en CAD de verdad (SpaceClaim .scdocx) a partir de su receta.

Por que asi: el STEP de la J que exporta SpaceClaim no lo malla Workbench (caras defectuosas) y las herramientas
sacadas de la diferencia de mallas rozan la piel del B-rep (la malla de la J del optimizador, de fTetWild, se aparta
hasta 0,04 mm) y ni OpenCascade ni SpaceClaim las restan. En cambio las formas de la receta (extrusiones, cajas,
cilindros, envolventes) atraviesan las placas: se aplican en SpaceClaim, en orden, sobre el documento de la J del
informe (SYS-9), que Workbench si malla.

Paso 1 (este script, Python): una herramienta STEP por operacion = union de sus formas menos lo protegido, como
  go.aplicar. Lo protegido se amplia unas decimas solo hacia el aire (tapas en el plano del asiento, taladros) para
  que ninguna cara de la herramienta caiga encima de una cara de la J.
Paso 2 (SpaceClaim, sin ventana): tmp/sc/receta_sc.py abre la J, importa y resta/suma cada herramienta y guarda.

Uso: python exportar_receta_sc.py <mejor_receta.json> <carpeta_salida>
"""
import os, sys, json, math, subprocess, time
import numpy as np

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
SPACECLAIM = r"C:\Program Files\ANSYS Inc\ANSYS Student\v261\scdm\SpaceClaim.exe"
J_SCDOCX = os.path.join(AQUI, "geometria", "pieza_J_SYS9.scdocx")
# ejecuciones a partir de las que las restas salen redondeadas (REGLAS_VERSION 3)
PRIMERA_CON_REDONDEO = "2026-12-16_2240"

SC_SCRIPT = r'''# -*- coding: utf-8 -*-
import os, json
DIR = r"__DIR__"
DESDE = __DESDE__
CADA = 10                                     # punto de control (pieza guardada) cada CADA operaciones
LOG = os.path.join(DIR, "spaceclaim.log")
# si la resta falla (caras casi coincidentes) se reintenta con la herramienta desplazada (mm)
MOVIDAS_FALLO = [(0.02, 0, 0), (0, 0.02, 0), (0, 0, 0.02), (0.05, 0.05, 0.05), (-0.05, 0.04, -0.03)]
def L(s):
    f = open(LOG, "a"); f.write(str(s) + "\n"); f.close()
def vol(b):
    return b.Shape.Volume * 1e9
def cuerpos():
    return list(GetRootPart().GetAllBodies())
def combinar(h, base, nuevos):
    try:
        if h["tipo"] == "restar":
            opt = MakeSolidsOptions(); opt.SubtractFromTarget = True
            Combine.Intersect(BodySelection.Create(base), BodySelection.Create(nuevos), opt)
        else:
            Combine.Merge(BodySelection.Create([base] + nuevos))
        return True
    except Exception as e:
        return False
def intento(h, respaldo, d, restaurar):
    if restaurar:
        Delete.Execute(BodySelection.Create(cuerpos()))
        DesignBody.Create(GetRootPart(), "pieza", respaldo.Copy())
    antes = cuerpos()
    base = max(antes, key=vol)
    DocumentInsert.Execute(os.path.join(DIR, h["step"]))
    nuevos = [b for b in cuerpos() if b not in antes]
    if d:
        Move.Translate(BodySelection.Create(nuevos), Vector.Create(d[0] / 1000.0, d[1] / 1000.0, d[2] / 1000.0), MoveOptions())
    ok = combinar(h, base, nuevos)
    bs = cuerpos()
    base = max(bs, key=vol)
    sobran = [b for b in bs if b != base]
    if sobran:
        Delete.Execute(BodySelection.Create(sobran))
    return ok, base
try:
    lista = json.load(open(os.path.join(DIR, "herramientas.json")))
    if DESDE > 0:
        DocumentOpen.Execute(os.path.join(DIR, "control_%03d.scdocx" % DESDE))
    else:
        DocumentOpen.Execute(r"__J__")
    L("abierto (desde la operacion %d): %.1f mm3" % (DESDE, vol(max(cuerpos(), key=vol))))
    for i in range(DESDE, len(lista)):
        h = lista[i]
        if i % CADA == 0 and i > DESDE:
            DocumentSave.Execute(os.path.join(DIR, "control_%03d.scdocx" % i))
        if h.get("omitir"):
            L("%s %s: omitida" % (h["step"], h["tipo"]))
            continue
        base = max(cuerpos(), key=vol); v0 = vol(base)
        respaldo = base.Shape.Copy()
        movs = [h.get("movida")] + MOVIDAS_FALLO
        usada = None
        for k, d in enumerate(movs):
            ok, base = intento(h, respaldo, d, k > 0)
            if ok and vol(base) >= 0.5 * v0:
                usada = d
                break
            ok = False
        if not ok:
            Delete.Execute(BodySelection.Create(cuerpos()))
            base = DesignBody.Create(GetRootPart(), "pieza", respaldo.Copy())
        L("%s %s: %+.1f mm3 (esperado %+.1f)%s%s" % (h["step"], h["tipo"], vol(base) - v0, h["esperado"],
          "" if ok else " FALLO", " movida %s" % (list(usada),) if (ok and usada) else ""))
    DocumentSave.Execute(os.path.join(DIR, "control_%03d.scdocx" % len(lista)))
    base = max(cuerpos(), key=vol)
    L("FINAL %.1f mm3" % vol(base))
    DocumentSave.Execute(os.path.join(DIR, "pieza.scdocx"))
    L("FIN")
except Exception as e:
    import traceback
    L("ERROR " + traceback.format_exc())
'''


def _log(msg, log=None):
    linea = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(linea, flush=True)
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write(linea + "\n")


def protegido_cad(ref, ev):
    """reservado y libre de go.Referencia, ampliados solo hacia el aire."""
    import manifold3d as mf
    import geometria_ops as go
    val = json.load(open(os.path.join(AQUI, "validacion", "normal", "metricas.json")))
    def cil(c, eje, r, h):
        return mf.Manifold.cylinder(h, r, r, go.SEGMENTOS, True).transform(go._marco(np.asarray(c, float), eje))
    res, lib = [ref.reservado], [ref.libre]
    for (x, y, r), za in zip(ev.PERNOS, val["z_asientos"]):
        res.append(cil([x, y, za / 2], [0, 0, 1], 10.6, za + 1.2))          # tapa del macizo por encima del asiento
        lib.append(cil([x, y, za / 2], [0, 0, 1], r + 0.3, za + 4.0))        # taladro
    cm = np.mean(np.asarray(ev.BULON_C, float), axis=0)
    lib.append(cil(cm, np.asarray(ev.BULON_EJE, float), ev.BULON_R + 0.3, 60.0))
    for nf0, nf1, _, px, py, _, fy0, fy1 in np.asarray(ev.condiciones_J()["franjas"], float):
        u, nin = np.array([-nf1, nf0, 0.0]), -np.array([nf0, nf1, 0.0])
        s0, s1 = sorted(((fy0 - py) / u[1], (fy1 - py) / u[1]))
        cen = np.array([px, py, 0.0]) + u * (s0 + s1) / 2 + np.array([0, 0, 3.0])
        res.append(mf.Manifold.cube([s1 - s0 + 12.0, 12.0, 8.0], True).transform(np.column_stack([u, nin, [0, 0, 1.0], cen])))
    return mf.Manifold.batch_boolean(res, mf.OpType.Add), mf.Manifold.batch_boolean(lib, mf.OpType.Add)


def herramientas(receta, out, log=None):
    import evaluador as ev
    import geometria_ops as go
    import exportar_cad as ec
    ec.O = ec._occ()
    J = ev.cargar_pieza_J()
    val = json.load(open(os.path.join(AQUI, "validacion", "normal", "metricas.json")))
    ref = go.Referencia(J, ev.PERNOS, ev.BULON_C, ev.BULON_EJE, ev.BULON_R, val["z_asientos"],
                        franjas=ev.condiciones_J()["franjas"])
    res_cad, lib_cad = protegido_cad(ref, ev)
    import cad_analitico as ca
    res_occ, lib_occ = ca.protegido(ev, val["z_asientos"], float(ref.bb[5]))
    pasos = json.load(open(receta, encoding="utf-8"))["pasos"]
    os.makedirs(out, exist_ok=True)
    lista, M, n = [], J, 0
    for p in pasos:
        red = str(p.get("ejecucion", "")) >= PRIMERA_CON_REDONDEO
        for op in p["operaciones"]:
            t = op.get("tipo")
            if t not in ("restar", "sumar"):
                _log(f"  operacion {t} no soportada en CAD: se omite", log)
                continue
            try:
                h = go._union(op["formas"], redondeo=(t == "restar" and red))
            except Exception as e:
                _log(f"  forma no valida ({e}): se omite", log)
                continue
            h = h - (res_cad if t == "restar" else lib_cad)
            M2 = (M - h) if t == "restar" else (M + h)
            esperado = M2.volume() - M.volume()
            M = M2
            if h.is_empty() or abs(esperado) < 0.5:
                continue
            nombre = f"h{n:03d}_{t}.step"
            clase, nota = "exacta", ""
            try:
                S = ca.herramienta(op["formas"], t == "restar" and red, res_occ if t == "restar" else lib_occ)
                vc, vm = ca.vol(S), h.volume()
                tol = 0.03 * vm + 0.12 * h.surface_area() + 1.0 + sum(        # las envolventes van infladas 0,1 mm
                    0.12 * go._forma_base(d).surface_area() for d in op["formas"] if d.get("forma") == "envolvente")
                if not ca.valido(S) or abs(vc - vm) > tol:
                    raise ca.FallaCAD(f"volumen CAD {vc:.1f} frente a {vm:.1f} mm3 de la malla")
            except Exception as e:
                S, clase, nota = ec.malla_a_solido(h), "facetada", str(e)[:120]
                _log(f"  {nombre}: herramienta facetada ({nota})", log)
            ca.escribir_step(S, os.path.join(out, nombre))
            import hashlib
            firma = hashlib.sha1(json.dumps([t, bool(t == "restar" and red), op.get("formas")], sort_keys=True).encode()).hexdigest()[:16]
            lista.append(dict(step=nombre, tipo=t, esperado=esperado, iteracion=p.get("iteracion"), ejecucion=p.get("ejecucion"),
                              clase=clase, caras=ca.caras(S), nota=nota, firma=firma))
            n += 1
    if len(M.decompose()) > 1:
        M = max(M.decompose(), key=lambda q: q.volume())
    json.dump(lista, open(os.path.join(out, "herramientas.json"), "w"), indent=1)
    go.a_polydata(M).save(os.path.join(out, "pieza_reaplicada.stl"))
    nf = sum(1 for x in lista if x["clase"] == "facetada")
    _log(f"{len(lista)} herramientas ({len(lista) - nf} exactas, {nf} facetadas); pieza reaplicada en malla: {go.masa_kg(M):.4f} kg", log)
    return lista, M


CADA_CONTROL = 10


def spaceclaim(out, log=None, timeout=3600, desde=0):
    """desde: indice de la primera operacion que ha cambiado; se arranca del punto de control anterior si existe."""
    out = os.path.abspath(out)
    desde = (int(desde) // CADA_CONTROL) * CADA_CONTROL
    while desde > 0 and not os.path.exists(os.path.join(out, "control_%03d.scdocx" % desde)):
        desde -= CADA_CONTROL
    desde = max(desde, 0)
    open(os.path.join(out, "receta_sc.py"), "w", encoding="utf-8").write(
        SC_SCRIPT.replace("__DIR__", out).replace("__J__", J_SCDOCX).replace("__DESDE__", str(desde)))
    sl = os.path.join(out, "spaceclaim.log")
    if os.path.exists(sl):
        os.remove(sl)
    p = subprocess.Popen([SPACECLAIM, f'/RunScript={os.path.join(out, "receta_sc.py")}', "/Headless=True", "/Splash=False",
                          "/Welcome=False", "/ExitAfterScript=True"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(10)
        txt = open(sl, encoding="utf-8", errors="ignore").read() if os.path.exists(sl) else ""
        if "\nFIN" in txt or txt.startswith("ERROR") or "\nERROR" in txt or p.poll() is not None:
            break
    if p.poll() is None:
        p.kill()                                   # proceso propio: SpaceClaim no siempre se cierra solo
    txt = open(sl, encoding="utf-8", errors="ignore").read() if os.path.exists(sl) else ""
    fallos = [l for l in txt.splitlines() if "FALLO" in l]
    final = [l for l in txt.splitlines() if l.startswith("FINAL")]
    _log(f"SpaceClaim: {len(fallos)} herramienta(s) fallida(s); {final[-1] if final else 'sin resultado'}", log)
    return os.path.join(out, "pieza.scdocx") if "\nFIN" in txt else None, fallos


if __name__ == "__main__":
    if "--solo-sc" not in sys.argv:
        herramientas(sys.argv[1], sys.argv[2])
    spaceclaim(sys.argv[2])

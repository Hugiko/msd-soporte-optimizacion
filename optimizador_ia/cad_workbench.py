"""Pieza del optimizador -> CAD (.scdocx) que Workbench malla y calcula con las condiciones de la J.

1. Herramientas CAD exactas de la receta (cad_analitico, via exportar_receta_sc.herramientas).
2. SpaceClaim (sin ventana) las aplica sobre la J del informe (SYS-9) -> pieza.scdocx.
3. Workbench (sin ventana) importa el .scdocx, monta las condiciones de la J, malla y resuelve (verificar_workbench).
4. Si alguna cara no se malla (astillas de restas que se rozan), se busca la operacion que la crea (la herramienta mas
   reciente que pasa por alli), se mueve unas centesimas y se repite; si ningun desplazamiento sirve, se omite esa
   operacion (la pieza queda con algo mas de material, y lo que vale es el calculo de Workbench de esa pieza).

Uso: python cad_workbench.py <mejor_receta.json> <carpeta_salida>
"""
import os, sys, json, time, shutil, glob
import numpy as np

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
import exportar_receta_sc as ers          # noqa: E402
import verificar_workbench as vw          # noqa: E402

MOVIDAS = [(0.05, 0, 0), (0, 0.05, 0), (0, 0, 0.05), (-0.05, 0, 0), (0, -0.05, 0), (0, 0, -0.05),
           (0.12, 0.12, 0.12), (-0.12, -0.12, 0.12)]
DIST_CULPA = 0.5          # mm: herramientas que pasan a menos de esto de la cara que falla
RHO = 7.85e-6             # kg/mm3


def _log(msg, log=None):
    ers._log(msg, log)


def _formas(out, lista):
    from OCP.STEPControl import STEPControl_Reader
    S = []
    for h in lista:
        r = STEPControl_Reader(); r.ReadFile(os.path.join(out, h["step"])); r.TransferRoots()
        S.append(r.OneShape())
    return S


def _distancia(s, p, mov):
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.gp import gp_Pnt
    q = np.asarray(p, float) - np.asarray(mov or (0, 0, 0), float)
    d = BRepExtrema_DistShapeShape(s, BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, q))).Vertex())
    d.Perform()
    return d.Value() if d.IsDone() else 1e9


def culpable(q, lista, S):
    """Operacion responsable de la entidad q que no se malla: la ultima herramienta que pasa a menos de DIST_CULPA de
    sus vertices (o de su centro si es diminuta); si ninguna, la mas cercana."""
    pts = [q["xyz"]] + list(q.get("vertices") or [])
    d = np.array([1e9 if h.get("omitir") else min(_distancia(s, p, h.get("movida")) for p in pts)
                  for h, s in zip(lista, S)])
    cerca = np.flatnonzero(d < DIST_CULPA)
    return (int(cerca[-1]) if len(cerca) else int(np.argmin(d))), d


def _volumen_final(out):
    txt = open(os.path.join(out, "spaceclaim.log"), encoding="utf-8", errors="ignore").read()
    v = [l for l in txt.splitlines() if l.startswith("FINAL")]
    return float(v[-1].split()[1]) if v else None


def _preparar(pasos, out, log):
    """Herramientas de los pasos (todas, deterministas) conservando los ajustes de las que no cambian. Devuelve
    (lista, desde): desde = primera herramienta distinta de la vez anterior (SpaceClaim rehace desde ahi)."""
    hj = os.path.join(out, "herramientas.json")
    viejo = json.load(open(hj)) if os.path.exists(hj) else []
    rj = os.path.join(out, "receta_actual.json")
    json.dump(dict(pasos=pasos), open(rj, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    lista, _ = ers.herramientas(rj, out, log)
    desde = 0
    while desde < min(len(viejo), len(lista)) and viejo[desde].get("firma") and viejo[desde].get("firma") == lista[desde]["firma"]:
        for k in ("movida", "intento", "omitir"):
            if k in viejo[desde]:
                lista[desde][k] = viejo[desde][k]
        desde += 1
    if not os.path.exists(os.path.join(out, "control_%03d.scdocx" % desde)) and desde == len(lista) and desde > 0:
        desde -= 1                       # sin punto de control exacto: rehace al menos la ultima
    json.dump(lista, open(hj, "w"), indent=1)
    return lista, desde


def comprobar(pasos, out, log=None, max_vueltas=8):
    """Pasos de receta -> pieza CAD en SpaceClaim -> Workbench (condiciones de la J). Incremental: reutiliza los
    puntos de control de la vez anterior en la misma carpeta. Devuelve el resultado de Workbench con ok (resuelto),
    cumple (metrica <= 215 MPa), masa_kg, scdocx."""
    out = os.path.abspath(out)
    os.makedirs(out, exist_ok=True)
    log = log or os.path.join(out, "cad_workbench.log")
    hj = os.path.join(out, "herramientas.json")
    lista, desde = _preparar(pasos, out, log)
    S = None
    for v in range(1, max_vueltas + 1):
        json.dump(lista, open(hj, "w"), indent=1)
        _log(f"--- vuelta {v}: SpaceClaim aplica {sum(1 for h in lista if not h.get('omitir'))} operaciones (desde la {desde})", log)
        sc, fallos = ers.spaceclaim(out, log, desde=desde)
        if not sc:
            raise RuntimeError("SpaceClaim no termino (ver spaceclaim.log)")
        vol = _volumen_final(out)
        wb = os.path.join(out, f"wb{v:02d}")
        if os.path.exists(wb):
            shutil.rmtree(wb, ignore_errors=True)
        res = vw.verificar(sc, wb, "pieza", logfile=log, timeout=2400)
        if res.get("ok"):
            final = os.path.join(out, "pieza_workbench.scdocx")
            shutil.copy(sc, final)
            res.update(vueltas=v, volumen_mm3=vol, masa_kg=vol * RHO if vol else None, scdocx=final,
                       cumple=bool(res["metrica_MPa"] <= vw.ev.LIMITE),
                       ajustes=[dict(step=h["step"], movida=h.get("movida"), omitida=bool(h.get("omitir")))
                                for h in lista if h.get("movida") or h.get("omitir")])
            json.dump(res, open(os.path.join(out, "resultado_cad.json"), "w"), indent=1)
            _log(f"Workbench: {res['masa_kg']:.4f} kg, metrica {res['metrica_MPa']:.1f} MPa en {res['max_xyz']} "
                 f"({res['nodos']} nodos) -> {'CUMPLE' if res['cumple'] else 'NO CUMPLE'}; {len(res['ajustes'])} operacion(es) ajustada(s)", log)
            return res
        problemas = res.get("problemas") or []
        if not problemas:
            raise RuntimeError("Workbench no resolvio y no senala ninguna entidad (ver _mechanical.log)")
        for d in glob.glob(os.path.join(wb, "*_files")):
            shutil.rmtree(d, ignore_errors=True)            # proyecto fallido: solo se guardan los registros
        if S is None:
            S = _formas(out, lista)
        tocadas = set()
        desde = len(lista)
        for q in problemas:
            i, d = culpable(q, lista, S)
            if i in tocadas:
                continue
            tocadas.add(i)
            desde = min(desde, i)
            h = lista[i]
            k = h.get("intento", -1) + 1
            if k < len(MOVIDAS):
                h["movida"], h["intento"] = list(MOVIDAS[k]), k
                _log(f"  {q['tipo']} en {q['xyz']}: {h['step']} (a {d[i]:.2f} mm) se mueve {MOVIDAS[k]} mm", log)
            else:
                h["omitir"] = True
                _log(f"  {q['tipo']} en {q['xyz']}: {h['step']} sigue fallando: se omite", log)
    _log(f"Sin pieza mallable tras {max_vueltas} vueltas", log)
    return dict(ok=False, cumple=False)


def generar(receta, out, log=None, max_vueltas=12):
    pasos = json.load(open(receta, encoding="utf-8"))["pasos"]
    return comprobar(pasos, out, log, max_vueltas)


if __name__ == "__main__":
    generar(sys.argv[1], sys.argv[2])

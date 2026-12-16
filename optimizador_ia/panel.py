"""Datos del panel web publico (GitHub Pages, carpeta panel/).

exportar() escribe en panel/:
  - datos.json: estado de la ejecucion, pieza actual, historial de cambios aceptados y de todas las vueltas,
    lecciones de la memoria;
  - pieza.bin: superficie de la pieza actual con la tension de von Mises en cada vertice (float32 x,y,z |
    float32 vm | uint32 triangulos), para el visor 3D;
  - pieza.png: mapa de tensiones de la pieza actual, si existe.
El optimizador lo llama tras cada vuelta, justo antes de subir a GitHub; un workflow publica panel/ en GitHub Pages.
Solo se consideran ejecuciones con las reglas actuales (receta con "reglas" == REGLAS_MIN): las anteriores dieron
geometrias que ya no valen. No se exporta ninguna ruta local ni dato personal."""
import datetime
import glob
import json
import os
import shutil

import numpy as np

AQUI = os.path.dirname(os.path.abspath(__file__))
RUNS = os.path.join(AQUI, "runs")
PANEL = os.path.join(AQUI, "panel")
MEMORIA = os.path.join(AQUI, "memoria")
ESTADO = os.path.join(AQUI, "estado.json")
REGLAS_MIN = 2
MASA_J_KG = 2.1870
METRICA_J_MPA = 199.5
LIMITE_MPA = 215.0


def _json(p, defecto=None):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return defecto


def _ejecuciones_validas():
    out = []
    for d in sorted(glob.glob(os.path.join(RUNS, "20*"))):
        rec = _json(os.path.join(d, "mejor_receta.json"), {})
        if rec.get("reglas", 1) >= REGLAS_MIN:
            out.append(d)
    return out


def _carpeta_calculo(it_dir):
    for c in ("calculo_fino", "calculo"):
        if os.path.exists(os.path.join(it_dir, c, "campos.npz")):
            return os.path.join(it_dir, c)
    return None


def _vueltas():
    """Cada iteracion calculada de las ejecuciones validas, en orden."""
    filas = []
    for d in _ejecuciones_validas():
        ej = os.path.basename(d)
        for it_dir in sorted(glob.glob(os.path.join(d, "[0-9][0-9][0-9]"))):
            n = int(os.path.basename(it_dir))
            calc = _carpeta_calculo(it_dir)
            m = _json(os.path.join(calc, "metricas.json")) if calc else None
            dec = _json(os.path.join(it_dir, "decision.json"), {})
            ia = _json(os.path.join(it_dir, "ia.json"), {})
            decision = "BASE" if n == 0 else (dec.get("decision") or ("SIN CALCULO" if not m else "?"))
            fila = dict(ejecucion=ej, iteracion=n, decision=decision, carpeta=it_dir, calculo=calc,
                        masa_kg=m.get("masa_cad_kg") if m else None, metrica_MPa=m.get("metrica_MPa") if m else None,
                        max_xyz=m.get("max_xyz") if m else None,
                        analisis=(ia.get("analisis") or "")[:600] if isinstance(ia, dict) else "",
                        automatico=(ia.get("automatico") or "") if isinstance(ia, dict) else "",
                        historial=(dec.get("historial") or "")[:900])
            ops = ia.get("operaciones") if isinstance(ia, dict) else None
            if isinstance(ops, list):
                fila["cambios"] = [dict(tipo=o.get("tipo"), formas=len(o.get("formas") or []),
                                        porque=(o.get("porque") or "")[:300], zona=(o.get("zona") or "")[:120])
                                   for o in ops if isinstance(o, dict)][:12]
            filas.append(fila)
    return filas


def _exportar_superficie(calc, destino):
    d = np.load(os.path.join(calc, "campos.npz"))
    tris = d["tris"].astype(np.int64)
    usados, inv = np.unique(tris.ravel(), return_inverse=True)
    pos = d["nodes"][usados].astype(np.float32)
    vm = d["vm"][usados].astype(np.float32)
    caras = inv.reshape(-1, 3).astype(np.uint32)
    tmp = destino + ".tmp"
    with open(tmp, "wb") as f:
        f.write(pos.tobytes()); f.write(vm.tobytes()); f.write(caras.tobytes())
    os.replace(tmp, destino)
    return dict(nv=int(len(pos)), nt=int(len(caras)),
                caja=[pos.min(0).round(2).tolist(), pos.max(0).round(2).tolist()])


def exportar(log=None):
    """Regenera panel/datos.json (y la pieza si ha cambiado). Nunca lanza: el panel no debe parar la optimizacion."""
    try:
        return _exportar()
    except Exception as e:                           # noqa: BLE001
        if log:
            log(f"  (panel: no se pudo actualizar: {e})")
        return None


def _exportar():
    os.makedirs(PANEL, exist_ok=True)
    vueltas = _vueltas()
    # pieza actual: la ultima base o aceptada que tenga calculo
    actual = None
    for v in vueltas:
        if v["calculo"] and (v["decision"] == "BASE" or v["decision"].startswith("ACEPTADA")):
            actual = v
    aceptados, todas = [], []
    for v in vueltas:
        corto = {k: v[k] for k in ("ejecucion", "iteracion", "decision", "masa_kg", "metrica_MPa", "max_xyz",
                                   "analisis", "historial") if k in v}
        corto["cambios"] = v.get("cambios", [])
        todas.append(corto)
        if v["decision"].startswith("ACEPTADA") and v["masa_kg"] is not None:
            aceptados.append(corto)
    pieza = None
    if actual:
        ident = f"{actual['ejecucion']}/{actual['iteracion']:03d}"
        prev = _json(os.path.join(PANEL, "datos.json"), {}) or {}
        bin_ = os.path.join(PANEL, "pieza.bin")
        if prev.get("pieza", {}).get("id") != ident or not os.path.exists(bin_):
            geo = _exportar_superficie(actual["calculo"], bin_)
            png = os.path.join(actual["carpeta"], "vonmises.png")
            if os.path.exists(png):
                shutil.copyfile(png, os.path.join(PANEL, "pieza.png"))
        else:
            geo = {k: prev["pieza"][k] for k in ("nv", "nt", "caja")}
        pieza = dict(id=ident, ejecucion=actual["ejecucion"], iteracion=actual["iteracion"],
                     masa_kg=actual["masa_kg"], metrica_MPa=actual["metrica_MPa"], max_xyz=actual["max_xyz"],
                     tiene_png=os.path.exists(os.path.join(PANEL, "pieza.png")), **geo)
    est = _json(ESTADO, {}) or {}
    estado = {k: est.get(k) for k in ("en_marcha", "iteracion", "iteraciones", "inicio", "fase", "actualizado",
                                      "masa_kg", "metrica_MPa", "ultima_decision")}
    lecciones = []
    f_lec = os.path.join(MEMORIA, "lecciones.md")
    if os.path.exists(f_lec):
        lecciones = [l[2:].strip() for l in open(f_lec, encoding="utf-8") if l.startswith("- ")][:15]
    n_rech = sum(1 for v in vueltas if v["decision"].startswith("DESCARTADA"))
    datos = dict(generado=datetime.datetime.now().isoformat(timespec="seconds"),
                 limite_MPa=LIMITE_MPA, J=dict(masa_kg=MASA_J_KG, metrica_MPa=METRICA_J_MPA),
                 estado=estado, pieza=pieza,
                 resumen=dict(vueltas=len([v for v in vueltas if v["iteracion"] > 0]), aceptadas=len(aceptados),
                              descartadas=n_rech, ejecuciones=len({v["ejecucion"] for v in vueltas})),
                 aceptados=aceptados, vueltas=todas[-60:], lecciones=lecciones)
    tmp = os.path.join(PANEL, "datos.json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(datos, f, ensure_ascii=False, indent=0)
    os.replace(tmp, os.path.join(PANEL, "datos.json"))
    return datos


if __name__ == "__main__":
    d = _exportar()
    p = d["pieza"]
    print(f"panel: pieza {p['id'] if p else '-'} {p['masa_kg'] if p else ''} kg, {len(d['aceptados'])} aceptadas, "
          f"{d['resumen']['vueltas']} vueltas")

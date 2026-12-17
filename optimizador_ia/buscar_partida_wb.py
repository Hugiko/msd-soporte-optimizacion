"""Ultimo paso de una receta cuya pieza cumple en Workbench (metrica <= 215 MPa con las condiciones de la J).

Busqueda por biseccion sobre los pasos aceptados (cada comprobacion: SpaceClaim incremental + Workbench, ~6-15 min).
Con el resultado crea una carpeta de ejecucion runs/<fecha>_wb con esa receta y el STL de ese paso, para que el
optimizador continue desde una pieza que ya funciona en Workbench.

Uso: python buscar_partida_wb.py [runs/<fecha>]   (por defecto la ultima ejecucion con receta)
"""
import os, sys, json, time, shutil, datetime

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
import cad_workbench as cw          # noqa: E402

VIVO = os.path.join(AQUI, "cad_vivo")


def ultima_ejecucion():
    runs = os.path.join(AQUI, "runs")
    for d in sorted(os.listdir(runs), reverse=True):
        if os.path.exists(os.path.join(runs, d, "mejor_receta.json")) and d[:2] == "20":
            return os.path.join(runs, d)


def main():
    args = [x for x in sys.argv[1:] if not x.startswith("--")]
    run = os.path.abspath(args[0]) if args else ultima_ejecucion()
    log = os.path.join(VIVO, "biseccion.log")
    os.makedirs(VIVO, exist_ok=True)
    receta = json.load(open(os.path.join(run, "mejor_receta.json"), encoding="utf-8"))
    pasos = receta["pasos"]
    cw._log(f"Receta de {run}: {len(pasos)} pasos aceptados. Se busca el ultimo que cumple en Workbench.", log)
    res = {}

    def probar(k):
        cw._log(f"=== pasos 1..{k} de {len(pasos)} (it {pasos[k - 1].get('iteracion')} de {pasos[k - 1].get('ejecucion')})", log)
        r = cw.comprobar(pasos[:k], VIVO, log)
        res[k] = r
        prev_j = json.load(open(os.path.join(VIVO, "biseccion.json"))) if os.path.exists(os.path.join(VIVO, "biseccion.json")) else {}
        json.dump(dict(prev_j, **{str(a): dict(cumple=b.get("cumple"), metrica=b.get("metrica_MPa"), masa=b.get("masa_kg"))
                   for a, b in res.items()}), open(os.path.join(VIVO, "biseccion.json"), "w"), indent=1)
        return bool(r.get("cumple"))

    lo, hi = 0, len(pasos)
    bj = os.path.join(VIVO, "biseccion.json")
    if "--reanudar" in sys.argv and os.path.exists(bj):          # resultados ya conocidos de una busqueda cortada
        prev = {int(k): v for k, v in json.load(open(bj)).items()}
        si = [k for k, v in prev.items() if v.get("cumple")]
        no = [k for k, v in prev.items() if not v.get("cumple")]
        lo = max(si) if si else 0
        hi = min([k for k in no if k > lo] or [len(pasos)])
        cw._log(f"se reanuda: cumple con {lo} pasos, no con {hi}", log)
    elif "--receta-completa-falla" not in sys.argv and probar(hi):
        lo = hi
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if probar(mid):
            lo = mid
        else:
            hi = mid
    if lo == 0:
        cw._log("Ningun paso cumple en Workbench: el optimizador debe empezar desde la J (--desde-J)", log)
        return
    if lo != hi or lo not in res:
        probar(lo)                                   # deja cad_vivo en el estado de la partida
    ult = pasos[lo - 1]
    stl = os.path.join(AQUI, "runs", ult["ejecucion"], f"{ult['iteracion']:03d}", "pieza.stl")
    if not os.path.exists(stl):
        raise SystemExit(f"No esta el STL del paso {lo}: {stl}")
    nombre = datetime.datetime.now().strftime("%Y-%m-%d_%H%M") + "_wb"
    dest = os.path.join(AQUI, "runs", nombre)
    os.makedirs(dest, exist_ok=True)
    json.dump(dict(receta, pasos=pasos[:lo], origen=f"{os.path.basename(run)}: pasos 1..{lo} (ultimo que cumple en Workbench)"),
              open(os.path.join(dest, "mejor_receta.json"), "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    shutil.copy(stl, os.path.join(dest, "mejor_pieza.stl"))
    r = res[lo]
    json.dump(dict(r, pasos=lo), open(os.path.join(dest, "cad_workbench.json"), "w"), indent=1)
    shutil.copy(r["scdocx"], os.path.join(dest, "mejor_pieza_workbench.scdocx"))
    cw._log(f"PARTIDA: pasos 1..{lo} (it {ult['iteracion']} de {ult['ejecucion']}): {r['masa_kg']:.4f} kg, Workbench "
            f"{r['metrica_MPa']:.1f} MPa (optimizador: {ult['metrica_MPa']:.1f} MPa). Carpeta {dest}", log)


if __name__ == "__main__":
    main()

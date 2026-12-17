"""Exporta una pieza del optimizador (STL) a un STEP solido que se puede abrir en SpaceClaim / Workbench.

Por que no se exporta el STL tal cual: en un STL los agujeros de los pernos y del bulon son facetas planas y en
Workbench no se les puede poner el Cylindrical Support ni seleccionar las caras como en la J.

Metodo: se parte del B-rep EXACTO de la J (geometria/pieza_J.step, el de SpaceClaim) y solo se le aplica lo que el
optimizador ha cambiado:
  - lo quitado  D = J_malla - pieza  (cada zona por separado) se resta del B-rep;
  - lo anadido  A = pieza - J_malla  se suma.
Asi todo lo que no se ha tocado (taladros, asientos, bulon, apoyo, la mayor parte de la superficie) conserva sus caras
exactas, cilindros incluidos; las caras de los cortes son las facetas planas de la malla. La malla de la J del
optimizador se aparta del B-rep hasta 0,04 mm (fTetWild), por eso las booleanas son "difusas" (tolerancia FUZZY): sin
eso quedarian pieles de centesimas de mm donde un corte llega a la superficie.

Uso:  python exportar_cad.py <pieza.stl> <salida.step>
"""
import os, sys, time
import numpy as np

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
FUZZY = 0.0           # mm (la tolerancia difusa de OCC rompe la resta con herramientas facetadas)
EMPUJE = 0.2          # mm que se saca la piel de la herramienta fuera de la superficie de la J
INTENTOS = [(0.01, 0.2), (0.03, 0.2), (0.03, 0.5), (0.1, 0.5)]   # (simplificacion de la malla, empuje) en mm
ZONA_MIN = 0.5        # mm3: restos numericos de la diferencia de mallas, no son cortes


def _log(msg, log=None):
    linea = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(linea, flush=True)
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write(linea + "\n")


def _occ():
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakePolygon, BRepBuilderAPI_MakeFace, BRepBuilderAPI_Sewing, \
        BRepBuilderAPI_MakeSolid
    from OCP.gp import gp_Pnt
    from OCP.TopoDS import TopoDS
    from OCP.TopAbs import TopAbs_SHELL, TopAbs_SOLID, TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.TopTools import TopTools_ListOfShape
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.GProp import GProp_GProps
    from OCP.BRepGProp import BRepGProp
    from OCP.STEPControl import STEPControl_Reader, STEPControl_Writer, STEPControl_AsIs
    return locals()


O = None


def vol(s):
    g = O["GProp_GProps"](); O["BRepGProp"].VolumeProperties_s(s, g)
    return g.Mass()


def contar(s, tipo):
    e = O["TopExp_Explorer"](s, O[tipo]); n = 0
    while e.More():
        n += 1; e.Next()
    return n


def valido(s):
    return O["BRepCheck_Analyzer"](s).IsValid()


def malla_a_solido(M):
    """Solido B-rep de caras planas a partir de una malla estanca de manifold3d; unifica las caras coplanares si el
    resultado sigue siendo valido."""
    import geometria_ops as go
    P, T = go.a_malla(M)
    sew = O["BRepBuilderAPI_Sewing"](1e-6)
    for t in T:
        poly = O["BRepBuilderAPI_MakePolygon"](*[O["gp_Pnt"](*map(float, P[i])) for i in t], True)
        f = O["BRepBuilderAPI_MakeFace"](poly.Wire(), True)
        if f.IsDone():
            sew.Add(f.Face())
    sew.Perform()
    ex = O["TopExp_Explorer"](sew.SewedShape(), O["TopAbs_SHELL"])
    ms = O["BRepBuilderAPI_MakeSolid"]()
    while ex.More():
        ms.Add(O["TopoDS"].Shell_s(ex.Current())); ex.Next()
    so = ms.Solid()
    if vol(so) < 0:
        so.Reverse()
    u = O["ShapeUpgrade_UnifySameDomain"](so, True, True, True); u.Build()
    su = u.Shape()
    return su if valido(su) and abs(vol(su) - vol(so)) < 1e-3 * abs(vol(so)) + 0.01 else so


def _empujar_piel(Z, J, signo):
    """La parte de la superficie de Z (zona quitada o anadida) que es piel de la J se desplaza EMPUJE mm hacia fuera
    de la J (signo +1, para restar) o hacia dentro (signo -1, para sumar): asi la herramienta corta la superficie del
    B-rep de forma transversal en vez de coincidir con ella a 0,04 mm (OpenCascade no resuelve esa casi coincidencia).
    Las caras de los cortes (las que no son piel de la J) no se mueven."""
    import vtk
    import geometria_ops as go
    P, T = go.a_malla(Z)
    P = P.copy()
    a, b, c = P[T[:, 0]], P[T[:, 1]], P[T[:, 2]]
    n = np.cross(b - a, c - a)
    n /= np.linalg.norm(n, axis=1)[:, None] + 1e-30
    cen = (a + b + c) / 3
    loc = vtk.vtkStaticCellLocator(); pdJ = go.a_polydata(J); loc.SetDataSet(pdJ); loc.BuildLocator()
    PJ, TJ = go.a_malla(J)
    nJ = np.cross(PJ[TJ[:, 1]] - PJ[TJ[:, 0]], PJ[TJ[:, 2]] - PJ[TJ[:, 0]])
    nJ /= np.linalg.norm(nJ, axis=1)[:, None] + 1e-30
    pc, cid, sid, d2 = [0.0, 0.0, 0.0], vtk.reference(0), vtk.reference(0), vtk.reference(0.0)
    piel = np.zeros(len(T), bool)
    for i in range(len(T)):
        loc.FindClosestPoint(cen[i].tolist(), pc, cid, sid, d2)
        # piel de la J: sobre su superficie y mirando al mismo lado (para la zona quitada) o al contrario (anadida)
        piel[i] = float(d2) < 1e-6 and float(n[i] @ nJ[int(cid)]) * signo > 0.9
    if not piel.any():
        return Z
    vn = np.zeros_like(P)
    np.add.at(vn, T[piel].ravel(), np.repeat(n[piel] * signo, 3, axis=0))
    mov = np.linalg.norm(vn, axis=1) > 0
    vn[mov] /= np.linalg.norm(vn[mov], axis=1)[:, None]
    # vertices del borde (tambien en caras de corte): se mueven DENTRO del plano de la cara de corte, para que esta
    # se prolongue hasta fuera de la piel sin cambiar de posicion
    nc = np.zeros_like(P)
    np.add.at(nc, T[~piel].ravel(), np.repeat(n[~piel], 3, axis=0))
    borde = mov & (np.linalg.norm(nc, axis=1) > 0)
    nc[borde] /= np.linalg.norm(nc[borde], axis=1)[:, None]
    d = vn.copy()
    d[borde] = vn[borde] - np.einsum("ij,ij->i", vn[borde], nc[borde])[:, None] * nc[borde]
    comp = np.einsum("ij,ij->i", d, vn)
    ok = borde & (comp > 0.3)
    d[ok] /= comp[ok][:, None]                     # componente EMPUJE segun la normal de la piel
    d[borde & ~ok] = vn[borde & ~ok]
    P[mov] += d[mov] * EMPUJE * signo
    try:
        Z2 = go.desde_malla(P, T)
        return Z2 if not Z2.is_empty() and abs(Z2.volume()) > 0.5 * Z.volume() else Z
    except Exception:
        return Z


def _booleana(tipo, a, b, fuzzy=FUZZY):
    la = O["TopTools_ListOfShape"](); la.Append(a)
    lb = O["TopTools_ListOfShape"](); lb.Append(b)
    op = O["BRepAlgoAPI_Cut"]() if tipo == "cut" else O["BRepAlgoAPI_Fuse"]()
    op.SetArguments(la); op.SetTools(lb); op.SetFuzzyValue(fuzzy); op.SetRunParallel(True); op.Build()
    return op.Shape() if op.IsDone() else None


def exportar(stl, salida, log=None):
    """Devuelve un dict con el resultado (masa, caras, zonas que no se pudieron aplicar...)."""
    global O
    O = _occ()
    import pyvista as pv
    import evaluador as ev
    import geometria_ops as go
    t0 = time.time()
    J = ev.cargar_pieza_J()
    m = pv.read(stl)
    M = go.desde_malla(np.asarray(m.points, float), np.asarray(m.faces).reshape(-1, 4)[:, 1:])
    r = O["STEPControl_Reader"](); r.ReadFile(os.path.join(AQUI, "geometria", "pieza_J.step")); r.TransferRoots()
    R = r.OneShape()
    vJ_brep, vJ_malla = vol(R), J.volume()
    quitar = [p for p in (J - M).decompose() if p.volume() > ZONA_MIN]
    poner = [p for p in (M - J).decompose() if p.volume() > ZONA_MIN]
    _log(f"Exportando {os.path.basename(stl)}: {len(quitar)} zona(s) quitada(s) ({sum(p.volume() for p in quitar):.0f} mm3), "
         f"{len(poner)} anadida(s) ({sum(p.volume() for p in poner):.0f} mm3)", log)
    fallos = []
    for tipo, zonas in (("cut", quitar), ("fuse", poner)):
        for k, z in enumerate(sorted(zonas, key=lambda q: -q.volume())):
            t1 = time.time()
            esperado = -z.volume() if tipo == "cut" else z.volume()
            global EMPUJE
            for simpl, emp in INTENTOS:
                EMPUJE = emp
                S = malla_a_solido(_empujar_piel(z.simplify(simpl), J, 1 if tipo == "cut" else -1))
                R2 = _booleana(tipo, R, S)
                dv = (vol(R2) - vol(R)) if R2 is not None else None
                # la diferencia de 0,04 mm entre malla y B-rep cambia un poco el volumen; mas de un 15 % es un fallo
                if R2 is not None and contar(R2, "TopAbs_SOLID") >= 1 and abs(dv - esperado) <= 0.15 * abs(esperado) + 2.0:
                    break
            if R2 is None or contar(R2, "TopAbs_SOLID") < 1 or abs(dv - esperado) > 0.15 * abs(esperado) + 2.0:
                fallos.append((tipo, k, z.volume()))
                _log(f"  {'resta' if tipo == 'cut' else 'suma'} {k + 1}: FALLO ({z.volume():.0f} mm3)", log)
                continue
            R = R2
            _log(f"  {'resta' if tipo == 'cut' else 'suma'} {k + 1}/{len(zonas)}: {dv:+.0f} mm3 (malla {esperado:+.0f}), "
                 f"{contar(S, 'TopAbs_FACE')} caras ({time.time() - t1:.0f} s)", log)
    u = O["ShapeUpgrade_UnifySameDomain"](R, True, True, True); u.Build()
    if valido(u.Shape()) or not valido(R):
        R = u.Shape()
    w = O["STEPControl_Writer"](); w.Transfer(R, O["STEPControl_AsIs"]); w.Write(salida)
    res = dict(step=salida, masa_kg=vol(R) * 7.85e-6, masa_malla_kg=M.volume() * 7.85e-6,
               correccion_J_kg=(vJ_brep - vJ_malla) * 7.85e-6, solidos=contar(R, "TopAbs_SOLID"),
               caras=contar(R, "TopAbs_FACE"), valido=valido(R), fallos=fallos, segundos=time.time() - t0)
    _log(f"STEP escrito: {salida} | masa {res['masa_kg']:.4f} kg (malla {res['masa_malla_kg']:.4f}; el B-rep de la J pesa "
         f"{res['correccion_J_kg'] * 1000:+.1f} g mas que su malla) | {res['solidos']} solido(s), {res['caras']} caras, "
         f"{len(fallos)} zona(s) sin aplicar | {res['segundos']:.0f} s", log)
    return res


if __name__ == "__main__":
    exportar(sys.argv[1], sys.argv[2])

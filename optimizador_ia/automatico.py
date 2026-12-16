"""Pasos automaticos del optimizador, sin IA:

1. ESO (Evolutionary Structural Optimization, Xie y Steven 1993): con el campo de tensiones del ultimo calculo se quita
   el material MENOS cargado y se recalcula. Aqui el "elemento" que se elimina no es un tetraedro (dejaria escalones
   que no cumplen los techos a 45 grados ni se pueden fabricar) sino un hueco de forma pura (cilindro vertical o rombo
   horizontal) que atraviesa la placa en la celda de 12 mm con menos tension. Como en ESO, en cada paso se quitan las k
   celdas con menor tension; si el resultado pasa de 215 MPa, k se reduce a la mitad (tasa evolutiva) y si con k = 1
   sigue fallando esa celda se descarta.

2. Amplificacion (busqueda en linea): si un recorte se acepta y aun queda margen, se prueba el mismo recorte con la
   seccion 1,3 veces mayor, hasta que el calculo diga que no.

Las operaciones que se generan son las mismas del lenguaje de la IA ("restar" con formas puras), asi que pasan las
mismas comprobaciones (go.ajustar) y la receta se puede reconstruir igual que la de la IA.
"""
import math
import numpy as np

import geometria_ops as go

CELDA = 12.0
VM_MAX_CELDA = 60.0        # una celda es candidata si ningun nodo suyo pasa de esto (MPa, calibrado)
MIN_NODOS = 15
MARGEN_PARED = 2.0         # material que se deja alrededor del hueco dentro de la placa
TAM_MAX = 14.0
TAM_MIN = 4.0
F_AMPLIAR = 1.3


def _limites(obb, c):
    """Hasta donde llega el material desde c en cada eje: {'X': (a, b), ...} (solo los ejes con salida a ambos lados)."""
    import vtk
    lims = {}
    for i, nombre in enumerate("XYZ"):
        e = np.zeros(3); e[i] = 1.0
        lim = []
        for s in (-1, 1):
            pts = vtk.vtkPoints(); ids = vtk.vtkIdList()
            obb.IntersectWithLine(tuple(c), tuple(np.asarray(c) + s * 200 * e), pts, ids)
            lim.append(None if pts.GetNumberOfPoints() == 0 else pts.GetPoint(0)[i])
        if None not in lim:
            lims[nombre] = (min(lim), max(lim))
    return lims


def _celdas(carpeta, ref):
    """Celdas de 12 mm poco cargadas, de menor a mayor tension maxima: (clave, vm_max, vm_medio, nodos)."""
    import os
    d = np.load(os.path.join(carpeta, "campos.npz"))
    X, vm, ex = d["nodes"].astype(float), d["vm"].astype(float), d["excl"]
    ex = ex | (np.asarray(ref.reservado.winding_number(X), int) != 0)
    k = np.floor(X / CELDA).astype(int)
    claves, inv = np.unique(k, axis=0, return_inverse=True)
    inv = inv.ravel()
    # el maximo de la celda incluye los nodos excluidos (cerca de un perno la tension real puede ser alta)
    vmax_todos = np.zeros(len(claves)); np.maximum.at(vmax_todos, inv, vm)
    filas = []
    for i in range(len(claves)):
        m = (inv == i) & ~ex
        if m.sum() < MIN_NODOS or vmax_todos[i] >= VM_MAX_CELDA:
            continue
        filas.append((tuple(int(v) for v in claves[i]), float(vmax_todos[i]), float(vm[m].mean()), X[m]))
    return sorted(filas, key=lambda f: (f[1] + f[2]))


def _hueco(c, lims, tam):
    """Operacion 'restar' que atraviesa la placa por su direccion mas fina en c, o None si no cabe."""
    if len(lims) < 3:
        return None
    fino = min(lims, key=lambda k: lims[k][1] - lims[k][0])
    a, b = lims[fino]
    esp = b - a
    otros = [k for k in "XYZ" if k != fino]
    cc = np.array(c, float)
    i_f = "XYZ".index(fino)
    cc[i_f] = (a + b) / 2
    medidas = []
    for k in otros:
        lo, hi = lims[k]
        disp = hi - lo - 2 * MARGEN_PARED
        s = min(tam, disp)
        if s < TAM_MIN:
            return None
        i = "XYZ".index(k)
        cc[i] = float(np.clip(cc[i], lo + MARGEN_PARED + s / 2, hi - MARGEN_PARED - s / 2))
        medidas.append(s)
    s = min(medidas)
    zona = f"placa de {esp:.0f} mm con normal {fino} en ({cc[0]:.0f}; {cc[1]:.0f}; {cc[2]:.0f})"
    if fino == "Z":
        forma = dict(forma="cilindro", centro=np.round(cc, 2).tolist(), eje=[0, 0, 1],
                     radio=round(s / 2, 2), altura=round(esp + 6.0, 2))
    else:
        # rombo con el vertice arriba: techos a mas de 45 grados (alto 1,2 veces el ancho)
        n = [1.0, 0.0, 0.0] if fino == "X" else [0.0, 1.0, 0.0]
        ex = [0.0, 1.0, 0.0] if fino == "X" else [1.0, 0.0, 0.0]
        w = s / 2
        h = min(1.2 * w, (lims["Z"][1] - lims["Z"][0]) / 2 - MARGEN_PARED) if "Z" in lims else w
        h = max(h, w)
        org = cc.copy(); org[i_f] = a - 3.0
        forma = dict(forma="extrusion", origen=np.round(org, 2).tolist(), normal=n, eje_x=ex,
                     puntos=[[round(w, 2), 0.0], [0.0, round(h, 2)], [round(-w, 2), 0.0], [0.0, round(-h, 2)]],
                     profundidad=round(esp + 6.0, 2))
    return dict(tipo="restar", formas=[forma], zona=zona)


def candidatos_eso(solido, carpeta, ref, vetadas, k, tam=10.0, max_pruebas=60, log=None):
    """Hasta k huecos validos en las celdas menos cargadas. Devuelve (pieza, operaciones, claves de celda, notas)."""
    import vtk
    sup = go.a_polydata(solido)
    obb = vtk.vtkOBBTree(); obb.SetDataSet(sup); obb.BuildLocator()
    dist = vtk.vtkImplicitPolyDataDistance(); dist.SetInput(sup)
    s, ops, claves, notas = solido, [], [], []
    pruebas = 0
    usados = []
    for clave, vmax, vmed, Xc in _celdas(carpeta, ref):
        if len(ops) >= k or pruebas >= max_pruebas:
            break
        if clave in vetadas:
            continue
        # el punto mas metido en el material de la celda (uno de superficie daria espesor 0)
        Q = Xc if len(Xc) <= 300 else Xc[np.linspace(0, len(Xc) - 1, 300).astype(int)]
        c = Q[int(np.argmax([abs(dist.EvaluateFunction(*map(float, q))) for q in Q]))]
        if any(np.linalg.norm(c - u) < CELDA for u in usados):
            continue                     # no dos huecos pegados en el mismo paso
        op = _hueco(c, _limites(obb, c), tam)
        if op is None:
            vetadas.add(clave)
            continue
        op["porque"] = (f"paso automatico ESO: la celda trabaja a {vmed:.0f} MPa de media y {vmax:.0f} MPa como maximo "
                        f"(limite 215); el material poco cargado apenas lleva carga y se puede quitar")
        op["efecto_esperado"] = dict(tension="igual")
        pruebas += 1
        try:
            op2, s2, err, n2 = go.ajustar(s, op, ref)
        except go.OperacionInvalida as e:
            err, n2 = [str(e)], []
        except Exception as e:                          # noqa: BLE001
            err, n2 = [f"modelador ({type(e).__name__})"], []
        if err or (go.masa_kg(s) - go.masa_kg(s2)) * 1000 < 0.3:
            vetadas.add(clave)
            continue
        s = s2
        op2["porque"], op2["zona"] = op["porque"], op["zona"]
        ops.append(op2); claves.append(clave); usados.append(c)
        notas += n2
    return s, ops, claves, notas


def ampliar(solido, ops, ref, f=F_AMPLIAR):
    """Los mismos recortes con la seccion f veces mayor, aplicados a la pieza actual. (pieza, operaciones) o None."""
    s, nuevas = solido, []
    for op in ops:
        if not isinstance(op, dict) or op.get("tipo") != "restar":
            continue
        o = go._escalar(op, f)
        try:
            o2, s2, err, _ = go.ajustar(s, o, ref)
        except Exception:                               # noqa: BLE001
            continue
        if err:
            continue
        o2["porque"] = (f"amplificacion automatica: el recorte anterior se acepto con margen; se prueba con la seccion "
                        f"{f:.1f} veces mayor. Antes: {str(op.get('porque', ''))[:160]}")
        o2["zona"] = op.get("zona", "")
        o2["efecto_esperado"] = dict(tension="sube poco")
        s = s2
        nuevas.append(o2)
    if not nuevas or (go.masa_kg(solido) - go.masa_kg(s)) * 1000 < 0.3:
        return None
    return s, nuevas

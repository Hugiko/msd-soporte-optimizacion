"""Formas de la receta como solidos CAD exactos (OpenCascade), para que la pieza del optimizador salga en un CAD que
Workbench malla sin problemas: cilindros, conos y esferas de verdad, prismas de caras planas, perfiles redondeados con
arcos y envolventes de caras planas (no las facetas de manifold3d, que dejan miles de caras diminutas).

Cada forma reproduce la de geometria_ops.forma (mismo marco, mismo giro, mismo radio de redondeo); la herramienta de una
operacion se compara en volumen con la de malla y, si no cuadra o OpenCascade falla, se cae a la version facetada.
"""
import math
import numpy as np
from scipy.spatial import ConvexHull, HalfspaceIntersection
from scipy.optimize import linprog

import geometria_ops as go

from OCP.gp import gp_Pnt, gp_Vec, gp_Trsf, gp_Ax2, gp_Dir, gp_Ax1
from OCP.BRepBuilderAPI import (BRepBuilderAPI_MakePolygon, BRepBuilderAPI_MakeFace, BRepBuilderAPI_Sewing,
                                BRepBuilderAPI_MakeSolid, BRepBuilderAPI_Transform, BRepBuilderAPI_MakeEdge,
                                BRepBuilderAPI_MakeWire)
from OCP.BRepPrimAPI import (BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakeCone, BRepPrimAPI_MakeSphere,
                             BRepPrimAPI_MakeBox, BRepPrimAPI_MakePrism, BRepPrimAPI_MakeRevol)
from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse, BRepAlgoAPI_Cut
from OCP.BRepOffsetAPI import BRepOffsetAPI_MakeOffsetShape
from OCP.BRepOffset import BRepOffset_Skin
from OCP.GeomAbs import GeomAbs_Arc
from OCP.GC import GC_MakeArcOfCircle
from OCP.TopTools import TopTools_ListOfShape
from OCP.TopoDS import TopoDS
from OCP.TopAbs import TopAbs_SHELL, TopAbs_FACE, TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.GProp import GProp_GProps
from OCP.BRepGProp import BRepGProp
from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs

AREA_MIN_PLANO = 0.5        # mm2: planos de envolvente mas pequenos se descartan (ver inflar_convexa)
INFLAR_ENVOLVENTE = 0.1      # mm: las envolventes se apoyan en puntos de la malla (0,04 mm de la piel del B-rep)
UP = np.array([0.0, 0.0, 1.0])


class FallaCAD(Exception):
    pass


# ---------------------------------------------------------------- utilidades
def vol(s):
    g = GProp_GProps(); BRepGProp.VolumeProperties_s(s, g)
    return abs(g.Mass())


def valido(s):
    return BRepCheck_Analyzer(s).IsValid()


def caras(s):
    e = TopExp_Explorer(s, TopAbs_FACE); n = 0
    while e.More():
        n += 1; e.Next()
    return n


def unificar(s):
    u = ShapeUpgrade_UnifySameDomain(s, True, True, False)
    u.Build()
    r = u.Shape()
    return r if valido(r) else s


def transformar(s, M):
    """M: matriz 3x4 (rotacion ortonormal + traslacion)."""
    M = np.asarray(M, float)
    t = gp_Trsf()
    t.SetValues(*M[0], *M[1], *M[2])
    return BRepBuilderAPI_Transform(s, t, True).Shape()


def trasladar(s, v):
    t = gp_Trsf(); t.SetTranslation(gp_Vec(*map(float, v)))
    return BRepBuilderAPI_Transform(s, t, True).Shape()


def _lista(shapes):
    L = TopTools_ListOfShape()
    for s in shapes:
        L.Append(s)
    return L


def fusionar(shapes):
    shapes = list(shapes)
    if len(shapes) == 1:
        return shapes[0]
    op = BRepAlgoAPI_Fuse()
    op.SetArguments(_lista(shapes[:1])); op.SetTools(_lista(shapes[1:]))
    op.Build()
    if not op.IsDone():
        raise FallaCAD("union fallida")
    return unificar(op.Shape())


def restar(a, b):
    op = BRepAlgoAPI_Cut(a, b)
    if not op.IsDone():
        raise FallaCAD("resta fallida")
    return op.Shape()


def poliedro(P):
    """Solido convexo de caras planas (envolvente convexa de los puntos P, caras coplanares unidas)."""
    P = np.asarray(P, float)
    h = ConvexHull(P)
    eq = np.round(h.equations, 7)
    _, grupo = np.unique(eq, axis=0, return_inverse=True)
    sew = BRepBuilderAPI_Sewing(1e-6)
    for g in np.unique(grupo):
        idx = np.unique(h.simplices[grupo.ravel() == g].ravel())
        n = h.equations[np.flatnonzero(grupo.ravel() == g)[0], :3]
        Q = P[idx]
        c = Q.mean(0)
        a = Q[0] - c
        if np.linalg.norm(a) < 1e-9:
            continue
        a /= np.linalg.norm(a); b = np.cross(n, a)
        ang = np.arctan2((Q - c) @ b, (Q - c) @ a)
        Q = Q[np.argsort(ang)]
        # quita puntos alineados (aristas partidas)
        keep = []
        for i in range(len(Q)):
            p0, p1, p2 = Q[i - 1], Q[i], Q[(i + 1) % len(Q)]
            if np.linalg.norm(np.cross(p1 - p0, p2 - p1)) > 1e-9:
                keep.append(p1)
        if len(keep) < 3:
            continue
        pol = BRepBuilderAPI_MakePolygon()
        for p in keep:
            pol.Add(gp_Pnt(*map(float, p)))
        pol.Close()
        sew.Add(BRepBuilderAPI_MakeFace(pol.Wire(), True).Face())
    sew.Perform()
    e = TopExp_Explorer(sew.SewedShape(), TopAbs_SHELL)
    if not e.More():
        raise FallaCAD("poliedro sin cascaron")
    s = BRepBuilderAPI_MakeSolid(TopoDS.Shell_s(e.Current())).Solid()
    if vol(s) < 0:
        s.Reverse()
    return s


def inflar_convexa(P, d):
    """Vertices del poliedro convexo de P con todas sus caras desplazadas d hacia fuera, recortado a la caja de P
    ampliada 3d (en las aristas muy agudas el desplazamiento de los planos dispararia los vertices)."""
    h = ConvexHull(P)
    # planos de la envolvente con su area (las facetas coplanares se suman); los de menos de AREA_MIN_PLANO se quitan:
    # quitar semiespacios solo agranda la envolvente (acotada por la caja de abajo) y evita cadenas de caritas
    # que, al cortar un cilindro o un acuerdo, dejan aristas de decimas que Workbench no malla
    a, b, c = P[h.simplices[:, 0]], P[h.simplices[:, 1]], P[h.simplices[:, 2]]
    area = 0.5 * np.linalg.norm(np.cross(b - a, c - a), axis=1)
    claves, inv = np.unique(np.round(h.equations, 4), axis=0, return_inverse=True)
    inv = inv.ravel()
    area_g = np.bincount(inv, weights=area)
    keep = area_g >= AREA_MIN_PLANO
    if keep.sum() < 4:
        keep[:] = True
    eq = np.array([h.equations[np.flatnonzero(inv == g)[0]] for g in np.flatnonzero(keep)])
    eq[:, 3] -= d
    lo, hi = P.min(0) - 3 * d, P.max(0) + 3 * d
    caja = np.array([[1, 0, 0, -hi[0]], [0, 1, 0, -hi[1]], [0, 0, 1, -hi[2]],
                     [-1, 0, 0, lo[0]], [0, -1, 0, lo[1]], [0, 0, -1, lo[2]]], float)
    c = P[h.vertices].mean(0)
    return HalfspaceIntersection(np.vstack([eq, caja]), c).intersections


def envolvente_plana(d):
    """True si la envolvente es una lamina de menos de 0,1 mm (en el optimizador no quitaba nada)."""
    m = go._forma_base(d)
    return 2 * m.volume() / max(m.surface_area(), 1e-9) < 0.1


def prisma_2d(Q2, h, M):
    """Prisma del poligono 2D Q2 (marco local, z de 0 a h) colocado con M."""
    pol = BRepBuilderAPI_MakePolygon()
    for u, v in Q2:
        pol.Add(gp_Pnt(float(u), float(v), 0.0))
    pol.Close()
    f = BRepBuilderAPI_MakeFace(pol.Wire(), True).Face()
    return transformar(BRepPrimAPI_MakePrism(f, gp_Vec(0, 0, float(h))).Shape(), M)


def _cara_redondeada(Q, r):
    """Cara 2D (z=0) del poligono convexo Q (CCW) engordado r: lados desplazados y arcos de radio r en los vertices."""
    n = len(Q)
    nor = []
    for i in range(n):
        d = Q[(i + 1) % n] - Q[i]
        nor.append(np.array([d[1], -d[0]]) / np.linalg.norm(d))
    w = BRepBuilderAPI_MakeWire()
    P3 = lambda p: gp_Pnt(float(p[0]), float(p[1]), 0.0)
    for i in range(n):
        a, b = Q[i] + r * nor[i], Q[(i + 1) % n] + r * nor[i]
        w.Add(BRepBuilderAPI_MakeEdge(P3(a), P3(b)).Edge())
        c = Q[(i + 1) % n]
        n0, n1 = nor[i], nor[(i + 1) % n]
        m = n0 + n1
        if np.linalg.norm(m) < 1e-9:
            m = np.array([-n0[1], n0[0]])
        m = m / np.linalg.norm(m)
        p0, p1 = c + r * n0, c + r * n1
        if np.linalg.norm(p1 - p0) > 1e-7:
            arc = GC_MakeArcOfCircle(P3(p0), P3(c + r * m), P3(p1)).Value()
            w.Add(BRepBuilderAPI_MakeEdge(arc).Edge())
    return BRepBuilderAPI_MakeFace(w.Wire(), True).Face()


def _tangentes(T, Q, r):
    """Puntos de tangencia extremos desde T a la union de circulos de radio r centrados en Q."""
    cand = []
    for c in Q:
        d = c - T
        L = np.linalg.norm(d)
        if L <= r + 1e-9:
            continue
        al = math.asin(r / L)
        base = math.atan2(d[1], d[0])
        t = math.sqrt(L * L - r * r)
        for s in (+1, -1):
            a = base + s * al
            cand.append((a, T + t * np.array([math.cos(a), math.sin(a)])))
    ref = math.atan2(*(Q.mean(0) - T)[::-1])
    rel = [((a - ref + math.pi) % (2 * math.pi) - math.pi, p) for a, p in cand]
    return min(rel, key=lambda x: x[0])[1], max(rel, key=lambda x: x[0])[1]


def _soporte(B, n):
    return float(np.max(B @ n))


def _erosion_2d(q, B):
    """Poligono convexo q (CCW) erosionado por el conjunto de puntos B (apertura de geometria_ops)."""
    n = len(q)
    A, bb = [], []
    for i in range(n):
        d = q[(i + 1) % n] - q[i]
        nn = np.array([d[1], -d[0]]) / np.linalg.norm(d)
        A.append(nn); bb.append(nn @ q[i] - _soporte(B, nn))
    A, bb = np.array(A), np.array(bb)
    res = linprog(np.r_[0, 0, -1], A_ub=np.c_[A, np.ones(n)], b_ub=bb, bounds=[(None, None)] * 2 + [(0, None)])
    if not res.success or res.x[2] < 1e-3:
        return None
    E = HalfspaceIntersection(np.c_[A, -bb], res.x[:2]).intersections
    h = ConvexHull(E)
    return E[h.vertices]                                 # CCW


# ---------------------------------------------------------------- formas
def _radio_redondeo(s, d):
    """Mismo radio que geometria_ops._redondear_forma (None si no se redondea)."""
    f = d.get("forma")
    if f not in ("extrusion", "caja") or not go._es_convexa(s):
        return None
    plano = None
    if f == "extrusion":
        mk = go._marco(go._v(d.get("origen"), nombre="origen"), d.get("normal", [0, 0, 1]), d.get("eje_x"))
        plano = (mk[:, 0], mk[:, 1])
    for r in (go.R_REDONDEO, 2.0, 1.5, 1.0, 0.75):
        try:
            t = go.redondear_convexa(s, go._gota(r, UP, plano))
        except Exception:
            t = None
        if t is not None and not t.is_empty() and t.volume() > 0.5 * s.volume():
            return r
    return None


def _extrusion(d, r=None):
    _, q = go._poligono(d.get("puntos"), "extrusion")
    h = go._num(d, "profundidad")
    M = go._marco(go._v(d.get("origen"), nombre="origen"), d.get("normal", [0, 0, 1]), d.get("eje_x"))
    if r is None:
        return prisma_2d(q, h, M)
    eu, ev = M[:, 0], M[:, 1]
    B = go._gota(r, UP, (eu, ev))
        # puntos del elemento en coordenadas del perfil
    B2 = np.c_[B @ eu, B @ ev]
    Q = _erosion_2d(q, B2)
    if Q is None:
        raise FallaCAD("perfil demasiado pequeno para el redondeo")
    cara = _cara_redondeada(Q, r)
    partes = [transformar(BRepPrimAPI_MakePrism(cara, gp_Vec(0, 0, float(h))).Shape(), M)]
    w = np.array([UP @ eu, UP @ ev])
    if np.linalg.norm(w) > 0.3:                          # punta a 45 grados hacia arriba (como _gota)
        w /= np.linalg.norm(w)
        qs = Q[int(np.argmax(Q @ w))]
        T = qs + r * math.sqrt(2) * w
        tl, tr = _tangentes(T, Q, r)
        partes.append(prisma_2d(np.array([T, tl, tr]) if ((tl - T)[0] * (tr - T)[1] - (tl - T)[1] * (tr - T)[0]) > 0 else np.array([T, tr, tl]), h, M))
    return fusionar(partes)


def _caja(d, r=None):
    a = go._v(d.get("tamano"), nombre="tamano")
    g = np.radians(go._v(d.get("giro", [0, 0, 0]), nombre="giro"))
    cx, sx, cy, sy, cz, sz = math.cos(g[0]), math.sin(g[0]), math.cos(g[1]), math.sin(g[1]), math.cos(g[2]), math.sin(g[2])
    Rx = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]])
    Ry = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]])
    Rz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]])
    R = Rz @ Ry @ Rx                                       # manifold3d: primero X, luego Y, luego Z
    c = go._v(d.get("centro"), nombre="centro")
    if r is None:
        lo, hi = -a / 2, a / 2
        s = BRepPrimAPI_MakeBox(gp_Pnt(*map(float, lo)), gp_Pnt(*map(float, hi))).Shape()
        return transformar(s, np.c_[R, c])
    # apertura con la gota 3D: caja erosionada (cada cara segun el soporte de la gota) y engordada r (aristas
    # cilindricas y esquinas esfericas). La punta de la gota no se reproduce en las cajas (pocas y pequenas).
    B = go._gota(r, UP)
    lo, hi = -a / 2, a / 2
    lo2, hi2 = lo.copy(), hi.copy()
    for k in range(3):
        n = R[:, k]
        hi2[k] = hi[k] - _soporte(B, n)
        lo2[k] = lo[k] + _soporte(B, -n)
    if np.any(hi2 - lo2 < 1e-3):
        raise FallaCAD("caja demasiado pequena para el redondeo")
    s = BRepPrimAPI_MakeBox(gp_Pnt(*map(float, lo2)), gp_Pnt(*map(float, hi2))).Shape()
    off = BRepOffsetAPI_MakeOffsetShape()
    off.PerformByJoin(s, float(r), 1e-6, BRepOffset_Skin, False, False, GeomAbs_Arc)
    return transformar(off.Shape(), np.c_[R, c])


def _base(d, r=None):
    f = d["forma"]
    if f == "envolvente":
        P = np.asarray(d.get("puntos"), float).reshape(-1, 3)
        return poliedro(inflar_convexa(P, INFLAR_ENVOLVENTE))
    if f in ("cilindro", "cono"):
        h = go._num(d, "altura")
        if f == "cilindro":
            r1 = r2 = go._num(d, "radio")
        else:
            r1, r2 = go._num(d, "radio1", 0.0), go._num(d, "radio2", 0.0)
        ax = gp_Ax2(gp_Pnt(0, 0, -h / 2), gp_Dir(0, 0, 1))
        s = BRepPrimAPI_MakeCylinder(ax, r1, h).Shape() if r1 == r2 else BRepPrimAPI_MakeCone(ax, r1, r2, h).Shape()
        return transformar(s, go._marco(go._v(d.get("centro"), nombre="centro"), d.get("eje", [0, 0, 1])))
    if f == "esfera":
        return trasladar(BRepPrimAPI_MakeSphere(go._num(d, "radio")).Shape(), go._v(d.get("centro"), nombre="centro"))
    if f == "caja":
        return _caja(d, r)
    if f == "extrusion":
        return _extrusion(d, r)
    if f == "ranura":
        L, w, p = go._num(d, "longitud", 0.0), go._num(d, "ancho"), go._num(d, "profundidad")
        M = go._marco(go._v(d.get("centro"), nombre="centro"), d.get("normal", [0, 0, 1]), d.get("eje_largo", [1, 0, 0]))
        Q = np.array([[-L / 2, 0.0], [L / 2, 0.0]]) if L > 1e-6 else None
        if Q is None:
            s = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(0, 0, -p / 2), gp_Dir(0, 0, 1)), w / 2, p).Shape()
            return transformar(s, M)
        Q = np.array([[-L / 2, -1e-4], [L / 2, -1e-4], [L / 2, 1e-4], [-L / 2, 1e-4]])
        cara = _cara_redondeada(Q, w / 2 - 1e-4)
        s = trasladar(BRepPrimAPI_MakePrism(cara, gp_Vec(0, 0, float(p))).Shape(), [0, 0, -p / 2])
        return transformar(s, M)
    if f == "revolucion":
        _, q = go._poligono(d.get("puntos"), "revolucion")
        pol = BRepBuilderAPI_MakePolygon()
        for rr, hh in q:
            pol.Add(gp_Pnt(float(rr), 0.0, float(hh)))
        pol.Close()
        cara = BRepBuilderAPI_MakeFace(pol.Wire(), True).Face()
        ang = math.radians(float(d.get("angulo", 360)))
        s = BRepPrimAPI_MakeRevol(cara, gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1)), ang).Shape()
        return transformar(s, go._marco(go._v(d.get("origen"), nombre="origen"), d.get("eje", [0, 0, 1]), d.get("eje_r", [1, 0, 0])))
    raise FallaCAD(f"forma {f} sin version CAD")


def _barrido_curvo(s, vs):
    """Envolvente de s convexa y sus copias desplazadas (s barrida por los segmentos entre desplazamientos)."""
    ofs = [np.zeros(3)] + [np.asarray(v, float) for v in vs]
    partes = [s] + [trasladar(s, v) for v in ofs[1:]]
    for i in range(len(ofs)):
        for j in range(i + 1, len(ofs)):
            v = ofs[j] - ofs[i]
            base = trasladar(s, ofs[i]) if np.linalg.norm(ofs[i]) > 0 else s
            e = TopExp_Explorer(base, TopAbs_FACE)
            while e.More():
                pr = BRepPrimAPI_MakePrism(e.Current(), gp_Vec(*map(float, v))).Shape()
                if vol(pr) > 1e-3:
                    partes.append(pr)
                e.Next()
    return fusionar(partes)


def forma(d, redondeo=False):
    s_m = go._forma_base(d)
    r = _radio_redondeo(s_m, d) if redondeo else None
    s = _base(d, r)
    b = d.get("barrido")
    if b is not None:
        vs = b if (isinstance(b, list) and b and isinstance(b[0], (list, tuple))) else [b]
        vs = [np.asarray(v, float) for v in vs if np.linalg.norm(v) > 0.05]
        if vs:
            if d["forma"] in ("envolvente",) or (d["forma"] in ("caja", "extrusion") and r is None):
                # poliedro: la envolvente de las copias es la de sus vertices
                m = go.forma(dict(d, barrido=None) if d["forma"] != "envolvente" else dict(d, barrido=None), redondeo)
                P = np.asarray(m.to_mesh().vert_properties)[:, :3]
                P = np.vstack([P] + [P + v for v in vs])
                infl = INFLAR_ENVOLVENTE if d["forma"] == "envolvente" else 0.0
                s = poliedro(inflar_convexa(P, infl) if infl else P)
            else:
                s = _barrido_curvo(s, vs)
    return s


def herramienta(formas, redondeo, proteger):
    """Solido CAD de una operacion: union de sus formas menos `proteger` (solido CAD o None)."""
    formas = [d for d in formas if not (d.get("forma") == "envolvente" and not d.get("barrido") and envolvente_plana(d))]
    if not formas:
        raise FallaCAD("solo envolventes planas")
    s = fusionar([forma(d, redondeo) for d in formas])
    if proteger is not None:
        s = restar(s, proteger)
    return unificar(s)


# ---------------------------------------------------------------- zonas protegidas (como Referencia + protegido_cad)
def _cil(c, eje, r, h):
    s = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(0, 0, -h / 2), gp_Dir(0, 0, 1)), float(r), float(h)).Shape()
    return transformar(s, go._marco(np.asarray(c, float), eje))


def protegido(ev, z_asientos, zt):
    """(reservado, libre) como solidos CAD: los de geometria_ops.Referencia ampliados como exportar_receta_sc.protegido_cad."""
    res, lib = [], []
    e = np.asarray(ev.BULON_EJE, float)
    for k, ((x, y, r), za) in enumerate(zip(ev.PERNOS, z_asientos)):
        rm = go.R_MACIZO[k] if k < len(go.R_MACIZO) else 14.0
        res.append(_cil([x, y, (za - 1.0) / 2], [0, 0, 1], rm, za + 1.0))
        res.append(restar(_cil([x, y, (za + zt) / 2], [0, 0, 1], rm, zt - za + 2.0),
                          _cil([x, y, (za + zt) / 2], [0, 0, 1], 10.6, zt - za + 4.0)))
        res.append(_cil([x, y, za / 2], [0, 0, 1], 10.6, za + 1.2))
        lib.append(_cil([x, y, za + 12.5], [0, 0, 1], 10.6, 25.0))
        lib.append(_cil([x, y, za / 2], [0, 0, 1], r, za + 2.0))
        lib.append(_cil([x, y, za / 2], [0, 0, 1], r + 0.3, za + 4.0))
    for c in ev.BULON_C:
        res.append(_cil(c, e, ev.BULON_R + 3.5, 9.0))
    for alto, zc in ((7.0, 3.5), (8.0, 3.0)):
        for nf0, nf1, _, px, py, _, fy0, fy1 in np.asarray(ev.condiciones_J()["franjas"], float):
            u, nin = np.array([-nf1, nf0, 0.0]), -np.array([nf0, nf1, 0.0])
            s0, s1 = sorted(((fy0 - py) / u[1], (fy1 - py) / u[1]))
            cen = np.array([px, py, 0.0]) + u * (s0 + s1) / 2 + np.array([0, 0, zc])
            a = np.array([s1 - s0 + 12.0, 12.0, alto])
            b = BRepPrimAPI_MakeBox(gp_Pnt(*map(float, -a / 2)), gp_Pnt(*map(float, a / 2))).Shape()
            res.append(transformar(b, np.column_stack([u, nin, [0, 0, 1.0], cen])))
    cm = np.mean(np.asarray(ev.BULON_C, float), axis=0)
    lib.append(_cil(cm, e, ev.BULON_R, 60.0))
    lib.append(_cil(cm, e, ev.BULON_R + 0.3, 60.0))
    return fusionar(res), fusionar(lib)


def escribir_step(s, ruta):
    w = STEPControl_Writer(); w.Transfer(s, STEPControl_AsIs); w.Write(ruta)

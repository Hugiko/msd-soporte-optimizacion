"""Lenguaje geometrico ABIERTO para la IA local y validaciones previas al calculo.

La IA no elige de un catalogo cerrado de "modificaciones con nombre": describe libremente la geometria que quiere
quitar o anadir combinando primitivas puras en cualquier posicion y orientacion, o desplaza caras planas.
El programa solo interpreta ese JSON (nunca ejecuta codigo de la IA) y comprueba las restricciones fijas del encargo.

Nucleo geometrico: mallas de superficie estancas con manifold3d (booleanas exactas y siempre validas). La pieza J del
CAD de SpaceClaim tiene caras defectuosas que rompen los modeladores B-rep (OpenCascade) y los malladores; por eso se
triangula una vez, se repara (geometria/pieza_J_superficie_limpia.npz) y todas las operaciones se hacen sobre mallas.

Formato de una operacion (mm, grados, ejes como vectores):
  {"tipo": "restar" | "sumar", "formas": [<forma>, ...], "motivo": "..."}     (las formas de una operacion se unen)
  {"tipo": "desplazar_cara", "cerca_de": [x,y,z], "distancia": d, "motivo": "..."}   (cara plana; d > 0 hacia fuera)
Formas:
  cilindro  {centro, eje, radio, altura}            cono {centro, eje, radio1, radio2, altura}
  caja      {centro, tamano:[a,b,c], giro:[rx,ry,rz]}
  ranura    {centro, eje_largo, normal, longitud, ancho, profundidad}
  esfera    {centro, radio}
  extrusion {origen, normal, eje_x, puntos:[[u,v],...], profundidad}
  revolucion{origen, eje, eje_r, puntos:[[r,h],...], angulo}
"""
import math
import re
import numpy as np
import manifold3d as mf

TOL_BBOX = 0.05
ESPESOR_MIN = 1.5      # no hay espesor minimo de pared: solo se quitan los restos que no se pueden mallar
TAM_MIN = 1.5            # ninguna cota de una primitiva por debajo de esto (formas puras, nada de virutas)
SEGMENTOS = 64           # segmentos de un circulo completo
FORMAS = ("cilindro", "cono", "caja", "ranura", "esfera", "extrusion", "revolucion", "envolvente")
TIPOS = ("restar", "sumar", "desplazar_cara")


class OperacionInvalida(Exception):
    pass


# ---------------------------------------------------------------- conversiones
def desde_malla(P, T):
    return mf.Manifold(mf.Mesh(vert_properties=np.asarray(P, np.float32), tri_verts=np.asarray(T, np.uint32)))


def a_malla(M):
    m = M.to_mesh()
    return np.asarray(m.vert_properties, float)[:, :3], np.asarray(m.tri_verts, np.int64)


def masa_kg(M, rho=7.85e-9):
    return M.volume() * rho * 1e3


def a_polydata(M):
    import pyvista as pv
    P, T = a_malla(M)
    return pv.PolyData(P, np.hstack([np.full((len(T), 1), 3), T]).ravel())


# ---------------------------------------------------------------- utilidades
def _v(x, n=3, nombre="vector"):
    try:
        a = np.array([float(t) for t in x], float)
    except Exception:
        raise OperacionInvalida(f"'{nombre}' debe ser una lista de {n} numeros (recibido {x!r})")
    if a.shape != (n,) or not np.all(np.isfinite(a)):
        raise OperacionInvalida(f"'{nombre}' debe tener {n} numeros (recibido {x!r})")
    return a


def _u(x, nombre="eje"):
    a = _v(x, 3, nombre)
    n = np.linalg.norm(a)
    if n < 1e-9:
        raise OperacionInvalida(f"'{nombre}' es el vector nulo")
    return a / n


def _num(d, k, minimo=TAM_MIN, defecto=None):
    if k not in d and defecto is not None:
        return float(defecto)
    try:
        v = float(d[k])
    except Exception:
        raise OperacionInvalida(f"falta '{k}' o no es un numero")
    if not math.isfinite(v) or v < minimo:
        raise OperacionInvalida(f"'{k}' = {v} es demasiado pequeno (minimo {minimo} mm)")
    return v


def _marco(origen, z, x=None):
    """Matriz 3x4 de un sistema local con eje z dado (y eje x dado o elegido perpendicular)."""
    z = _u(z, "eje/normal")
    if x is None:
        t = np.array([1.0, 0, 0]) if abs(z[0]) < 0.9 else np.array([0, 1.0, 0])
    else:
        t = _u(x, "eje_x/eje_largo/eje_r")
    x = t - z * t.dot(z)
    if np.linalg.norm(x) < 1e-6:
        raise OperacionInvalida("el eje x/eje_largo/eje_r no puede ser paralelo al eje o la normal")
    x /= np.linalg.norm(x)
    y = np.cross(z, x)
    return np.column_stack([x, y, z, np.asarray(origen, float)])


def _poligono(pts, nombre):
    if not isinstance(pts, list) or len(pts) < 3 or len(pts) > 64:
        raise OperacionInvalida(f"{nombre}: 'puntos' debe tener entre 3 y 64 puntos [u,v]")
    q = np.array([_v(p, 2, "punto") for p in pts])
    area = 0.5 * np.sum(q[:, 0] * np.roll(q[:, 1], -1) - np.roll(q[:, 0], -1) * q[:, 1])
    if abs(area) < TAM_MIN ** 2:
        raise OperacionInvalida(f"{nombre}: el poligono es degenerado (area {abs(area):.2f} mm2)")
    if area < 0:
        q = q[::-1]
    cs = mf.CrossSection([q.tolist()])
    if cs.is_empty():
        raise OperacionInvalida(f"{nombre}: poligono no valido (se cruza consigo mismo)")
    return cs, q


# ---------------------------------------------------------------- primitivas
R_REDONDEO = 3.0         # radio de acuerdo de las esquinas de todo lo que se quita (sin esquinas vivas)


def _gota(r, arriba, plano=None, seg=32):
    """Elemento estructurante: circulo de radio r con punta a 45 grados hacia arriba (gota imprimible). En 3D es una
    esfera con cono; si plano = (eu, ev) es una gota plana en ese plano (solo redondea el perfil de una extrusion)."""
    if plano is None:
        m = mf.Manifold.batch_hull([mf.Manifold.sphere(r, seg),
                                    mf.Manifold.sphere(1e-4, 4).translate(tuple(np.asarray(arriba, float) * r * 2 ** 0.5))])
        return np.asarray(m.to_mesh().vert_properties)[:, :3]
    eu, ev = plano
    a = np.linspace(0, 2 * np.pi, seg, endpoint=False)
    pts = [r * (np.cos(t) * eu + np.sin(t) * ev) for t in a]
    w = np.array([arriba @ eu, arriba @ ev])
    if np.linalg.norm(w) > 0.3:               # la vertical cae en el plano del perfil: punta hacia arriba
        w /= np.linalg.norm(w)
        pts.append(r * 2 ** 0.5 * (w[0] * eu + w[1] * ev))
    return np.array(pts)


def redondear_convexa(s, B):
    """Apertura morfologica exacta de un solido convexo s con el elemento B (puntos): erosion (cada plano de cara se
    mete segun la funcion soporte de B) y dilatacion (envolvente de las sumas). Redondea todas las aristas/esquinas
    salientes de s con el radio de B. Devuelve None si s es demasiado pequeno para ese radio."""
    from scipy.spatial import HalfspaceIntersection
    from scipy.optimize import linprog
    me = s.to_mesh()
    P, F = np.asarray(me.vert_properties)[:, :3], np.asarray(me.tri_verts)
    n = np.cross(P[F[:, 1]] - P[F[:, 0]], P[F[:, 2]] - P[F[:, 0]])
    a = np.linalg.norm(n, axis=1)
    k = a > 1e-10
    n = n[k] / a[k, None]
    d = np.einsum("ij,ij->i", n, P[F[k, 0]])
    nd = np.unique(np.round(np.c_[n, d], 6), axis=0)
    n, d = nd[:, :3], nd[:, 3] - (nd[:, :3] @ B.T).max(1)
    res = linprog(np.r_[0, 0, 0, -1], A_ub=np.c_[n, np.ones(len(n))], b_ub=d, bounds=[(None, None)] * 3 + [(0, None)])
    if not res.success or res.x[3] < 1e-3:
        return None
    E = HalfspaceIntersection(np.c_[n, -d], res.x[:3]).intersections
    return mf.Manifold.hull_points(((E[:, None, :] + B[None, :, :]).reshape(-1, 3)).tolist())


def _es_convexa(s):
    v = s.volume()
    return v > 0 and mf.Manifold.batch_hull([s]).volume() - v < 1e-4 * v + 1e-6


def _redondear_forma(s, d):
    """Sin esquinas vivas en lo que se quita: perfil de extrusiones y cajas redondeados con R_REDONDEO
    (o el mayor radio que quepa), con punta a 45 grados hacia arriba (techos imprimibles). Cilindros, conos, esferas
    y ranuras ya son redondos."""
    f = d.get("forma")
    if f not in ("extrusion", "caja") or not _es_convexa(s):        # las envolventes las pone el programa para quitar laminas finas enteras: no se redondean
        return s
    plano = None
    if f == "extrusion":
        mk = _marco(_v(d.get("origen"), nombre="origen"), d.get("normal", [0, 0, 1]), d.get("eje_x"))
        plano = (mk[:, 0], mk[:, 1])
    for r in (R_REDONDEO, 2.0, 1.5, 1.0, 0.75):
        try:
            t = redondear_convexa(s, _gota(r, np.array([0.0, 0.0, 1.0]), plano))
        except Exception:
            t = None
        if t is not None and not t.is_empty() and t.volume() > 0.5 * s.volume():
            return t
    return s


def forma(d, redondeo=False):
    """Forma de la IA. Opcional "barrido": [dx, dy, dz] alarga la forma en esa direccion (envolvente convexa de la
    forma y de su copia desplazada); lo usa tambien el ajuste automatico para atravesar laminas finas.
    Con redondeo (todo lo que se resta), las esquinas de la forma se redondean (ver _redondear_forma)."""
    s = _forma_base(d)
    if redondeo:
        s = _redondear_forma(s, d)
    if isinstance(d, dict) and d.get("barrido") is not None:
        b = d.get("barrido")
        vs = b if (isinstance(b, list) and b and isinstance(b[0], (list, tuple))) else [b]   # un vector o una lista
        if len(vs) > 4:
            raise OperacionInvalida("'barrido' admite como mucho 4 direcciones")
        copias = [s]
        for v in vs:
            v = _v(v, nombre="barrido")
            if np.linalg.norm(v) > 80:
                raise OperacionInvalida("'barrido' no puede pasar de 80 mm")
            if np.linalg.norm(v) > 0.05:
                copias.append(s.translate(tuple(v)))
        if len(copias) > 1:
            s = mf.Manifold.batch_hull(copias)
    return s


def _forma_base(d):
    if not isinstance(d, dict) or d.get("forma") not in FORMAS:
        f = d.get("forma") if isinstance(d, dict) else d
        raise OperacionInvalida(f"forma desconocida {f!r}; usa una de {', '.join(FORMAS)}")
    f = d["forma"]
    if f == "envolvente":
        # envolvente convexa de unos puntos 3D (la usa el ajuste automatico para quitar una lamina fina entera)
        try:
            P = np.asarray(d.get("puntos"), float).reshape(-1, 3)
        except Exception:
            raise OperacionInvalida("'envolvente' necesita 'puntos': lista de [x, y, z]")
        if len(P) < 4 or len(P) > 400:
            raise OperacionInvalida("'envolvente' necesita entre 4 y 400 puntos")
        h = mf.Manifold.hull_points([tuple(map(float, q)) for q in P])
        if h.is_empty() or h.volume() < 1e-3:
            raise OperacionInvalida("'envolvente' sin volumen")
        return h
    if f in ("cilindro", "cono"):
        h = _num(d, "altura")
        if f == "cilindro":
            r1 = r2 = _num(d, "radio")
        else:
            r1, r2 = _num(d, "radio1", 0.0), _num(d, "radio2", 0.0)
            if max(r1, r2) < TAM_MIN:
                raise OperacionInvalida("cono demasiado pequeno")
        s = mf.Manifold.cylinder(h, r1, r2, SEGMENTOS, True)
        return s.transform(_marco(_v(d.get("centro"), nombre="centro"), d.get("eje", [0, 0, 1])))
    if f == "esfera":
        return mf.Manifold.sphere(_num(d, "radio"), SEGMENTOS).translate(tuple(_v(d.get("centro"), nombre="centro")))
    if f == "caja":
        a = _v(d.get("tamano"), nombre="tamano")
        if a.min() < TAM_MIN:
            raise OperacionInvalida("caja demasiado pequena")
        s = mf.Manifold.cube(tuple(a), True)
        g = _v(d.get("giro", [0, 0, 0]), nombre="giro")
        return s.rotate(tuple(g)).translate(tuple(_v(d.get("centro"), nombre="centro")))
    if f == "ranura":
        L, w, p = _num(d, "longitud", 0.0), _num(d, "ancho"), _num(d, "profundidad")
        c = mf.CrossSection.circle(w / 2, SEGMENTOS)
        cs = mf.CrossSection.batch_hull([c.translate((-L / 2, 0)), c.translate((L / 2, 0))])
        s = mf.Manifold.extrude(cs, p).translate((0, 0, -p / 2))
        return s.transform(_marco(_v(d.get("centro"), nombre="centro"), d.get("normal", [0, 0, 1]), d.get("eje_largo", [1, 0, 0])))
    if f == "extrusion":
        cs, _ = _poligono(d.get("puntos"), "extrusion")
        s = mf.Manifold.extrude(cs, _num(d, "profundidad"))
        return s.transform(_marco(_v(d.get("origen"), nombre="origen"), d.get("normal", [0, 0, 1]), d.get("eje_x")))
    if f == "revolucion":
        cs, q = _poligono(d.get("puntos"), "revolucion")
        if q[:, 0].min() < -1e-9:
            raise OperacionInvalida("revolucion: los radios r deben ser >= 0")
        ang = float(d.get("angulo", 360))
        if not 1 <= ang <= 360:
            raise OperacionInvalida("revolucion: angulo entre 1 y 360 grados")
        s = mf.Manifold.revolve(cs, SEGMENTOS, ang)          # perfil (r, h) girado alrededor del eje local z
        return s.transform(_marco(_v(d.get("origen"), nombre="origen"), d.get("eje", [0, 0, 1]), d.get("eje_r", [1, 0, 0])))
    raise OperacionInvalida(f"forma {f} no implementada")


def _union(formas, redondeo=False):
    if not isinstance(formas, list) or not formas or len(formas) > 500:
        raise OperacionInvalida("'formas' debe ser una lista con al menos una forma (como mucho 500)")
    return mf.Manifold.batch_boolean([forma(d, redondeo) for d in formas], mf.OpType.Add)


# ---------------------------------------------------------------- operaciones
def _cara_plana(M, p, tol_ang=1e-3, tol_plano=0.02):
    """Triangulos de la cara plana mas cercana a p (region conexa coplanaria)."""
    P, T = a_malla(M)
    a, b, c = P[T[:, 0]], P[T[:, 1]], P[T[:, 2]]
    n = np.cross(b - a, c - a)
    area2 = np.linalg.norm(n, axis=1)
    n = n / (area2[:, None] + 1e-30)
    cen = (a + b + c) / 3
    pd = a_polydata(M)
    i0, q0 = pd.find_closest_cell(np.asarray(p, float), return_closest_point=True)
    i0 = int(i0)
    if np.linalg.norm(np.asarray(q0) - p) > 3.0:
        raise OperacionInvalida(f"no hay superficie a menos de 3 mm de {np.round(p, 1).tolist()}")
    n0, d0 = n[i0], n[i0].dot(cen[i0])
    copl = (n @ n0 > 1 - tol_ang) & (np.abs(a @ n0 - d0) < tol_plano) & (np.abs(b @ n0 - d0) < tol_plano) & (np.abs(c @ n0 - d0) < tol_plano)
    # region conexa a partir de i0 por aristas compartidas
    from collections import defaultdict, deque
    vecinos = defaultdict(list)
    idx = np.flatnonzero(copl)
    for t in idx:
        for e in ((T[t, 0], T[t, 1]), (T[t, 1], T[t, 2]), (T[t, 2], T[t, 0])):
            vecinos[tuple(sorted(e))].append(t)
    vis, q = {i0}, deque([i0])
    while q:
        t = q.popleft()
        for e in ((T[t, 0], T[t, 1]), (T[t, 1], T[t, 2]), (T[t, 2], T[t, 0])):
            for u in vecinos[tuple(sorted(e))]:
                if u not in vis:
                    vis.add(u); q.append(u)
    if not copl[i0]:
        raise OperacionInvalida("el punto no esta sobre una cara plana")
    sel = np.array(sorted(vis))
    return P, T[sel], n0, d0


def aplicar(M, op, ref=None):
    """Aplica una operacion de la IA (dict) a la pieza M (Manifold). Devuelve la nueva pieza.
    Con ref, las zonas reservadas se respetan POR CONSTRUCCION: lo que se quita nunca incluye el material reservado
    (pernos, collares, orejetas alrededor del bulon) y lo que se anade nunca invade los espacios libres (taladros,
    arandelas y cabezas de los pernos, orificios del bulon)."""
    if not isinstance(op, dict):
        raise OperacionInvalida("cada operacion debe ser un objeto JSON")
    t = op.get("tipo")
    v0 = M.volume()
    if t in ("restar", "sumar"):
        h = _union(op.get("formas"), redondeo=(t == "restar"))
        if ref is not None:
            h = h - ref.reservado if t == "restar" else h - ref.libre
        r = M - h if t == "restar" else M + h
        dv = r.volume() - v0
        if t == "restar" and dv > -1.0:
            raise OperacionInvalida("la resta no quita material (las formas no tocan la pieza)")
        if t == "sumar" and dv < 1.0:
            raise OperacionInvalida("la suma no anade material (las formas estan dentro de la pieza)")
    elif t == "desplazar_cara":
        p = _v(op.get("cerca_de"), nombre="cerca_de")
        dist = float(op.get("distancia", 0))
        if not 0.5 <= abs(dist) <= 60:
            raise OperacionInvalida("'distancia' debe estar entre 0,5 y 60 mm en valor absoluto")
        P, Tc, n0, d0 = _cara_plana(M, p)
        mk = _marco(n0 * d0, n0)
        R = mk[:, :3]
        uv = (P[Tc] - mk[:, 3]) @ R[:, :2]                     # (nt, 3, 2) en el plano de la cara
        def a2(q):
            return (q[1, 0] - q[0, 0]) * (q[2, 1] - q[0, 1]) - (q[1, 1] - q[0, 1]) * (q[2, 0] - q[0, 0])
        tri = [mf.CrossSection([q.tolist() if a2(q) > 0 else q[::-1].tolist()]) for q in uv if abs(a2(q)) > 1e-9]
        cs = mf.CrossSection.batch_boolean(tri, mf.OpType.Add).offset(0.001, mf.JoinType.Miter)
        if dist > 0:
            pr = mf.Manifold.extrude(cs, dist + 0.01).translate((0, 0, -0.01)).transform(mk)
            if ref is not None:
                pr = pr - ref.libre
            r = M + pr
        else:
            pr = mf.Manifold.extrude(cs, -dist + 0.01).translate((0, 0, dist)).transform(mk)
            if ref is not None:
                pr = pr - ref.reservado
            r = M - pr
    else:
        raise OperacionInvalida(f"tipo desconocido {t!r}: usa {', '.join(TIPOS)}")
    if r.status() != mf.Error.NoError or r.is_empty():
        raise OperacionInvalida("la operacion deja una geometria vacia o invalida")
    n = n_superficies(r)
    if n > 1 and t != "sumar":
        r = _limpiar_sueltos(r, ref)
        n = n_superficies(r)
    if n > 1:
        raise OperacionInvalida(f"la operacion deja {n} superficies separadas: una cavidad cerrada o un trozo suelto")
    return r


ULTIMA_LIMPIEZA = None


def _limpiar_sueltos(M, ref=None):
    """Si un corte deja trozos sueltos o cavidades cerradas, se queda solo con el cuerpo principal: el trozo suelto se
    quita (es material que ya no sujeta nada) y la cavidad cerrada se rellena. Es determinista, asi que la receta se
    reproduce igual. No se hace si el trozo suelto contiene material protegido (pernos, asientos, bulon)."""
    global ULTIMA_LIMPIEZA
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    P, T = a_malla(M)
    i = np.concatenate([T[:, 0], T[:, 1], T[:, 2]]); j = np.concatenate([T[:, 1], T[:, 2], T[:, 0]])
    nc, lab = connected_components(coo_matrix((np.ones(len(i)), (i, j)), shape=(len(P), len(P))), directed=False)
    lab_t = lab[T[:, 0]]
    vols = []
    for c in range(nc):
        Tc = T[lab_t == c]
        a, b_, d = P[Tc[:, 0]], P[Tc[:, 1]], P[Tc[:, 2]]
        vols.append(float(np.einsum("ij,ij->i", a, np.cross(b_, d)).sum() / 6.0))
    k = int(np.argmax(vols))
    Tk = T[lab_t == k]
    usados = np.unique(Tk)
    nuevo_idx = -np.ones(len(P), np.int64); nuevo_idx[usados] = np.arange(len(usados))
    R = desde_malla(P[usados], nuevo_idx[Tk])
    sueltos = M - R                                   # trozos sueltos (las cavidades rellenas no cuentan aqui)
    if ref is not None and sueltos.volume() > 1e-3 and (sueltos ^ ref.reservado).volume() > 1e-2:
        return M                                      # el trozo suelto lleva material protegido: no se toca
    v_suelto = sum(v for c, v in enumerate(vols) if c != k and v > 0)
    v_cav = -sum(v for v in vols if v < 0)
    ULTIMA_LIMPIEZA = (v_suelto, v_cav)
    return R


def n_superficies(M):
    """Numero de superficies conexas: 1 en una pieza maciza sin cavidades; >1 si hay trozos sueltos o huecos cerrados."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    P, T = a_malla(M)
    i = np.concatenate([T[:, 0], T[:, 1], T[:, 2]]); j = np.concatenate([T[:, 1], T[:, 2], T[:, 0]])
    g = coo_matrix((np.ones(len(i)), (i, j)), shape=(len(P), len(P)))
    return connected_components(g, directed=False)[0]


# ---------------------------------------------------------------- validaciones
R_MACIZO = [13.5, 17.0, 13.5, 17.0]   # radio protegido alrededor de cada perno: zona excluida de la metrica + 3 mm


class Referencia:
    """Datos de la pieza J que se protegen: taladros, asientos de arandela, orificios del bulon y caja envolvente."""

    def __init__(self, M, pernos, bulon_c, bulon_eje, bulon_r, z_asientos, franjas=None):
        self.bb = tuple(np.asarray(M.bounding_box(), float))       # (xmin, ymin, zmin, xmax, ymax, zmax)
        pts = []
        for (x, y, r), za in zip(pernos, z_asientos):
            for zz in np.linspace(1.0, za - 1.0, 4):
                for a in np.linspace(0, 2 * np.pi, 12, endpoint=False):
                    n = np.array([math.cos(a), math.sin(a), 0])
                    pts.append((np.array([x, y, zz]) + n * r, n, "taladro de perno"))
            for rr in (6.0, 8.0, 9.7):                           # asiento de la arandela (anillo D10,3-D20)
                for a in np.linspace(0, 2 * np.pi, 16, endpoint=False):
                    pts.append((np.array([x + rr * math.cos(a), y + rr * math.sin(a), za]), np.array([0, 0, -1.0]), "asiento de arandela"))
        e = np.asarray(bulon_eje, float)
        u = np.cross(e, [0, 0, 1.0]); u /= np.linalg.norm(u)
        w = np.cross(e, u)
        for c in bulon_c:
            for s in (-2.5, 0.0, 2.5):
                for a in np.linspace(0, 2 * np.pi, 16, endpoint=False):
                    n = u * math.cos(a) + w * math.sin(a)
                    pts.append((np.asarray(c) + e * s + n * bulon_r, n, "orificio del bulon"))
        ok = _en_superficie(M, np.array([p for p, _, _ in pts]), np.array([n for _, n, _ in pts]))
        self.puntos = [q for q, k in zip(pts, ok) if k]            # solo los que en J estan de verdad en la superficie
        self.vol = M.volume()
        self._M = M
        # volumenes reservados (no se quita material) y libres (no se pone material): se aplican por construccion
        def cil(c, eje, r, h):
            return mf.Manifold.cylinder(h, r, r, SEGMENTOS, True).transform(_marco(np.asarray(c, float), eje))
        res, lib = [], []
        zt = float(self.bb[5])
        for k, ((x, y, r), za) in enumerate(zip(pernos, z_asientos)):
            # todo el macizo del perno: material bajo la arandela y, por encima del asiento, el collar que rodea la
            # cabeza (de r 10,6 a R_MACIZO[k]); asi ningun corte llega a la zona excluida de la metrica alrededor del perno
            rm = R_MACIZO[k] if k < len(R_MACIZO) else 14.0
            res.append(cil([x, y, (za - 1.0) / 2], [0, 0, 1], rm, za + 1.0))
            res.append(cil([x, y, (za + zt) / 2], [0, 0, 1], rm, zt - za + 2.0) - cil([x, y, (za + zt) / 2], [0, 0, 1], 10.6, zt - za + 4.0))
            lib.append(cil([x, y, za + 12.5], [0, 0, 1], 10.6, 25.0))            # arandela y cabeza del perno
            lib.append(cil([x, y, za / 2], [0, 0, 1], r, za + 2.0))              # taladro
        for c in bulon_c:
            # anillo de la orejeta alrededor del bulon: zona excluida de la metrica (r < 12,5 como ZONA_BULON de
            # Workbench) + 0,5 mm, para que ningun corte deje una entalla que la metrica no ve
            res.append(cil(c, e, bulon_r + 3.5, 9.0))
        for nf0, nf1, _, px, py, _, fy0, fy1 in (franjas if franjas is not None else []):
            # franjas de apoyo de 1 mm de la cara frontal (parte del apoyo de Workbench) y los 5 mm excluidos a su
            # alrededor: no se quita material (si no, cambiaria el apoyo o quedaria una entalla que la metrica no ve)
            u, nin = np.array([-nf1, nf0, 0.0]), -np.array([nf0, nf1, 0.0])
            s0, s1 = sorted(((fy0 - py) / u[1], (fy1 - py) / u[1]))
            cen = np.array([px, py, 0.0]) + u * (s0 + s1) / 2 + np.array([0, 0, 3.5])
            caja = mf.Manifold.cube([s1 - s0 + 12.0, 12.0, 7.0], True)
            res.append(caja.transform(np.column_stack([u, nin, [0, 0, 1.0], cen])))
        cm = np.mean(np.asarray(bulon_c, float), axis=0)
        lib.append(cil(cm, e, bulon_r, 60.0))                                    # orificios del bulon
        self.reservado = mf.Manifold.batch_boolean(res, mf.OpType.Add)
        self.libre = mf.Manifold.batch_boolean(lib, mf.OpType.Add)


def _dentro(M, X):
    """True si el punto esta dentro del solido (numero de giro)."""
    return np.asarray(M.winding_number(np.asarray(X, float).reshape(-1, 3))) != 0


def _en_superficie(M, X, N, eps=0.3):
    return _dentro(M, X + N * eps) & ~_dentro(M, X - N * eps)


def validar(M, ref, base=None):
    """Comprobaciones previas al calculo. Devuelve la lista de errores (vacia si todo bien).
    Taladros, asientos, bulon y caja envolvente se comparan con la J (ref); paredes finas y techos solo se miran en la
    superficie nueva respecto a `base` (la pieza de partida de esta vuelta; por defecto la J)."""
    err = []
    x0, y0, z0, x1, y1, z1 = ref.bb
    bx0, by0, bz0, bx1, by1, bz1 = np.asarray(M.bounding_box(), float)
    if bx0 < x0 - TOL_BBOX or bx1 > x1 + TOL_BBOX:
        err.append(f"la caja envolvente crece en X ({bx0:.1f}..{bx1:.1f} frente a {x0:.1f}..{x1:.1f})")
    if bz0 < z0 - TOL_BBOX or bz1 > z1 + TOL_BBOX:
        err.append(f"la caja envolvente crece en Z ({bz0:.1f}..{bz1:.1f} frente a {z0:.1f}..{z1:.1f})")
    if by1 - by0 > 180.0 + 1e-6:
        err.append(f"la caja envolvente mide {by1 - by0:.1f} mm en Y (maximo 180)")
    X = np.array([p for p, _, _ in ref.puntos]); N = np.array([n for _, n, _ in ref.puntos])
    ok = _en_superficie(M, X, N)
    vistos = set()
    for (p, _, que), k in zip(ref.puntos, ok):
        if not k and que not in vistos:
            vistos.add(que)
            err.append(f"se modifica un {que} (por ejemplo en {np.round(p, 1).tolist()}); esas superficies no se pueden tocar")
    if n_superficies(M) > 1:
        err.append("la pieza queda en varios trozos o con una cavidad cerrada")
    if M.genus() < 0:
        err.append("topologia no valida")
    err += _validar_superficie_nueva(M, ref, base)
    return err


ULTIMA_LAMINA = None
ULTIMO_TECHO = None
ULTIMOS_FINOS = []          # (espesor, punto, area, punto de la otra cara, direccion) de cada triangulo de lamina
ULTIMO_TECHO_BAJA = None     # aire bajo el techo hasta el material de abajo (para apoyar lo que se suma)


CUNA_GIRO = 140.0       # grados de giro de la normal en una arista convexa (angulo interior < 40 grados)
CUNA_LONG_MIN = 1.0     # mm de arista aguda nueva a partir de los que es un defecto


def _cunas(P, T, nrm, nueva, cen):
    """Aristas convexas muy agudas (giro de la normal > CUNA_GIRO) con algun triangulo de superficie nueva. Devuelve
    tuplas (espesor 0, punto, longitud, punto interior, direccion hacia dentro, angulo interior) como las laminas."""
    E = np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]])
    f = np.tile(np.arange(len(T)), 3)
    Es = np.sort(E, 1)
    o = np.lexsort(Es.T[::-1])
    Es, f, E = Es[o], f[o], E[o]
    i = np.flatnonzero(np.all(Es[1:] == Es[:-1], 1))
    if not len(i):
        return []
    e, f1, f2 = Es[i], f[i], f[i + 1]
    sel = (nueva[f1] | nueva[f2])
    cosd = np.einsum("ij,ij->i", nrm[f1], nrm[f2])
    sel &= cosd < math.cos(math.radians(CUNA_GIRO))
    if not sel.any():
        return []
    e, f1, f2 = e[sel], f1[sel], f2[sel]
    mid = P[e].mean(1)
    # convexa: el centro del triangulo vecino queda detras del plano del primero
    convexa = np.einsum("ij,ij->i", cen[f2] - mid, nrm[f1]) < 0
    alto = mid[:, 2] > 0.5
    out = []
    for k in np.flatnonzero(convexa & alto):
        L = float(np.linalg.norm(P[e[k, 0]] - P[e[k, 1]]))
        if L < 1e-4:
            continue
        b = -(nrm[f1[k]] + nrm[f2[k]])
        nb = np.linalg.norm(b)
        if nb < 1e-9:
            continue
        b /= nb
        giro = math.degrees(math.acos(max(-1.0, min(1.0, float(np.dot(nrm[f1[k]], nrm[f2[k]]))))))
        interior = 180.0 - giro
        prof = ESPESOR_MIN / (2 * max(math.tan(math.radians(interior / 2)), 0.05))
        out.append((0.0, mid[k], L, mid[k] + b * min(prof, 8.0), b, interior))
    return out


def _validar_superficie_nueva(M, ref, base=None):
    """Restos de menos de ESPESOR_MIN (1,5 mm) y techos >= 45 grados, solo en la superficie NUEVA (la que no estaba en la pieza base:
    asi un defecto heredado de vueltas anteriores no se le achaca al cambio que se esta validando)."""
    import pyvista as pv
    import vtk
    from scipy.spatial import cKDTree
    global ULTIMA_LAMINA, ULTIMO_TECHO, ULTIMO_TECHO_BAJA, ULTIMOS_FINOS
    ULTIMA_LAMINA = ULTIMO_TECHO = ULTIMO_TECHO_BAJA = None
    ULTIMOS_FINOS = []
    err = []
    B = base if base is not None else getattr(ref, "_M", None)
    if B is None:
        return err
    cache = getattr(ref, "_cache_base", None)
    if cache is None or cache[0] is not B:
        Pr, Tr = a_malla(B)
        muestras = [Pr, Pr[Tr].mean(1)] + [(Pr[Tr[:, a]] + Pr[Tr[:, b]]) / 2 for a, b in ((0, 1), (1, 2), (2, 0))]
        loc = vtk.vtkStaticCellLocator(); loc.SetDataSet(a_polydata(B)); loc.BuildLocator()
        nb = np.cross(Pr[Tr[:, 1]] - Pr[Tr[:, 0]], Pr[Tr[:, 2]] - Pr[Tr[:, 0]])
        nb /= np.linalg.norm(nb, axis=1)[:, None] + 1e-30
        ref._cache_base = (B, cKDTree(np.vstack(muestras)), loc, nb)
    _, kd, loc_base, nrm_base = ref._cache_base
    m = a_polydata(M)
    P, T = a_malla(M)
    a, b, c = P[T[:, 0]], P[T[:, 1]], P[T[:, 2]]
    nrm = np.cross(b - a, c - a)
    area = 0.5 * np.linalg.norm(nrm, axis=1)
    nrm /= (2 * area[:, None] + 1e-30)                     # manifold3d: triangulos CCW vistos desde fuera = normal exterior
    cen = (a + b + c) / 3
    d, _ = kd.query(cen)
    # las muestras solo dan una cota: un trozo de un triangulo grande de J re-triangulado por la operacion booleana
    # queda lejos de ellas aunque este SOBRE J -> para esos se calcula la distancia exacta a la superficie de J
    # un triangulo es de la superficie VIEJA solo si esta sobre la de la base (< 0,05 mm) y mira hacia el mismo lado.
    # (antes bastaba con estar a menos de 0,6 mm: una cara de corte paralela a otra a 0,2 mm pasaba por vieja y la
    # lamina que forman no se comprobaba)
    nueva = d > 0.6
    pc, cid, sid, d2 = [0.0, 0.0, 0.0], vtk.reference(0), vtk.reference(0), vtk.reference(0.0)
    for i in range(len(T)):
        if nueva[i] or d[i] > 0.05:
            loc_base.FindClosestPoint(cen[i].tolist(), pc, cid, sid, d2)
            cerca = float(d2) <= 0.6 ** 2
            # cerca de la base pero mirando al lado contrario = cara de un corte paralela a una cara vieja: es nueva
            nueva[i] = (not cerca) or (float(d2) > 0.01 ** 2 and float(nrm[i] @ nrm_base[int(cid)]) < -0.5)
    if not nueva.any():
        return err
    obb = vtk.vtkOBBTree(); obb.SetDataSet(m); obb.BuildLocator()
    techo = nueva & (nrm[:, 2] < -math.cos(math.radians(45)) - 0.02) & (cen[:, 2] > 0.5)
    if area[techo].sum() > 4.0:
        k = int(np.argmax(np.where(techo, area, 0)))
        # espesor del material que queda encima del techo (para el ajuste automatico: abrir el hueco hacia arriba)
        ptsu = vtk.vtkPoints()
        obb.IntersectWithLine(tuple(cen[k] + [0, 0, 0.02]), tuple(cen[k] + [0, 0, 200.0]), ptsu, None)
        sube = float(ptsu.GetPoint(0)[2] - cen[k][2]) if ptsu.GetNumberOfPoints() else None
        ULTIMO_TECHO = (cen[k], sube)
        ptsd = vtk.vtkPoints()
        obb.IntersectWithLine(tuple(cen[k] - [0, 0, 0.02]), tuple(cen[k] - [0, 0, 200.0]), ptsd, None)
        ULTIMO_TECHO_BAJA = float(cen[k][2] - ptsd.GetPoint(0)[2]) if ptsd.GetNumberOfPoints() else float(cen[k][2]) - 1.5
        err.append(f"hay {area[techo].sum():.0f} mm2 de techo a menos de 45 grados respecto a la horizontal (no imprimible), "
                   f"por ejemplo en {np.round(cen[k], 1).tolist()}: el hueco no atraviesa la placa o tiene techo plano; hazlo PASANTE "
                   f"(mas largo que el espesor), vertical, o con perfil en punta (rombo/gota)")
    idx = np.flatnonzero(nueva & (area > 0.05))
    if len(idx) > 20000:                                   # sin muestreo salvo cambios enormes
        idx = idx[np.linspace(0, len(idx) - 1, 20000).astype(int)]
    finos = []
    for i in idx:
        pts = vtk.vtkPoints()
        obb.IntersectWithLine(tuple(cen[i] - nrm[i] * 0.02), tuple(cen[i] - nrm[i] * 80.0), pts, None)
        if pts.GetNumberOfPoints():
            e = float(np.linalg.norm(np.array(pts.GetPoint(0)) - cen[i]))
            # < 0,05 mm no es una pared: es el rayo chocando con la cara vecina en una esquina interior viva
            if 0.05 <= e < ESPESOR_MIN - 0.05:
                finos.append((e, cen[i], area[i], np.array(pts.GetPoint(0)), -nrm[i]))
    if sum(f[2] for f in finos) > 3.0:
        e, p, _, q, dvec = min(finos, key=lambda f: f[0])
        ULTIMA_LAMINA = (e, p, q, dvec)
        ULTIMOS_FINOS = finos
        dd = np.round(dvec, 2).tolist()
        err.append(f"queda una lamina de {e:.1f} mm (un resto de menos de {ESPESOR_MIN:.1f} mm que no se puede mallar) "
                   f"en {np.round(p, 1).tolist()}: amplia el hueco en la direccion {dd} hasta pasar de "
                   f"{np.round(q, 1).tolist()} para quitarlo, o alejalo de esa cara")
    # cunas: aristas vivas muy agudas en la superficie nueva (los "dientes" que quedan donde un corte muerde el borde
    # de una placa o pasa casi tangente a una cara). Son concentradores de tension: se tratan como una lamina (el ajuste
    # automatico las quita con una envolvente desde la arista hasta donde la cuna ya tiene ESPESOR_MIN)
    cunas = _cunas(P, T, nrm, nueva, cen)
    long_tot = sum(c[2] for c in cunas)
    if long_tot > CUNA_LONG_MIN:
        k = max(range(len(cunas)), key=lambda i: cunas[i][2])
        err.append(f"queda una lamina en cuna (un diente con arista viva de {cunas[k][5]:.0f} grados, {long_tot:.1f} mm de "
                   f"arista) en {np.round(cunas[k][1], 1).tolist()}: es un concentrador de tension; aleja el corte de ese "
                   f"borde o amplialo para que se coma el diente entero")
        if ULTIMA_LAMINA is None:
            ULTIMA_LAMINA = (0.0, cunas[k][1], cunas[k][3], cunas[k][4])
        ULTIMOS_FINOS = list(ULTIMOS_FINOS) + [c[:5] for c in cunas]
    return err


def _grupos_finos(finos, sep=3.0, margen=0.4, max_pts=120):
    """Agrupa los triangulos de lamina por cercania y devuelve, para cada grupo, los puntos de una envolvente que la
    abarca de cara a cara con un pequeno margen (para restarla)."""
    from scipy.cluster.hierarchy import fcluster, linkage
    C = np.array([f[1] for f in finos])
    lab = np.ones(len(C), int) if len(C) == 1 else fcluster(linkage(C, "single"), sep, "distance")
    grupos = []
    for g in np.unique(lab):
        pts = []
        for (e, p, _, q, dvec), l in zip(finos, lab):
            if l != g:
                continue
            dvec = np.asarray(dvec, float)
            pts += [np.asarray(p) - dvec * margen, np.asarray(q) + dvec * margen]
        pts = np.array(pts)
        if len(pts) > max_pts:
            pts = pts[np.linspace(0, len(pts) - 1, max_pts).astype(int)]
        if len(pts) < 4:                          # pocos puntos: se ensancha un poco para que tenga volumen
            c = pts.mean(0)
            pts = np.vstack([pts] + [c + np.array(v) * 0.6 for v in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, 0, 1))])
        grupos.append(np.round(pts, 2).tolist())
    return grupos


def _ajustar_barrido(M, op, ref, max_pasos=8):
    """Aplica y valida una operacion; si lo UNICO que falla es una lamina fina, alarga automaticamente (barrido) la
    forma mas cercana a esa lamina en su direccion hasta que el hueco salga por esa cara (la pared que no hace falta
    se elimina). Devuelve (operacion_final, pieza, errores, notas_de_ajuste)."""
    import copy
    op = copy.deepcopy(op)
    notas = []
    quitar_laminas = 0
    global ULTIMA_LIMPIEZA
    for paso in range(max_pasos + 1):
        ULTIMA_LIMPIEZA = None
        s2 = aplicar(M, op, ref)
        if ULTIMA_LIMPIEZA is not None:
            vs_, vc_ = ULTIMA_LIMPIEZA
            nota = "ajuste automatico: el corte dejaba " + " y ".join(
                x for x in ([f"un trozo suelto de {vs_ * 7.85e-3:.1f} g, que se quita tambien"] if vs_ > 1e-3 else []) +
                ([f"una cavidad cerrada de {vc_ * 7.85e-3:.1f} g, que se rellena"] if vc_ > 1e-3 else []))
            if nota not in notas:
                notas.append(nota)
        err = validar(s2, ref, base=M)
        if not err or op.get("tipo") not in ("restar", "sumar") or paso == max_pasos:
            return op, s2, err, notas
        arreglables = all(x.startswith("queda una lamina") or x.startswith("hay ") and "de techo" in x for x in err)
        if not arreglables:
            return op, s2, err, notas
        if op.get("tipo") == "sumar" and ULTIMO_TECHO is not None and ULTIMO_TECHO_BAJA is not None and ULTIMO_TECHO_BAJA < 60:
            # material anadido con la cara de abajo en el aire: se prolonga hacia abajo hasta apoyarse en la pieza
            p = ULTIMO_TECHO[0]
            e, dvec = ULTIMO_TECHO_BAJA - 1.0, np.array([0.0, 0.0, -1.0])
            motivo = f"apoyar sobre la pieza lo que anades (habia {ULTIMO_TECHO_BAJA:.1f} mm de aire debajo)"
        elif op.get("tipo") == "restar" and ULTIMO_TECHO is not None and ULTIMO_TECHO[1] is not None and ULTIMO_TECHO[1] < 40:
            # techo plano: el hueco se abre hacia arriba atravesando lo que queda encima
            p, sube = ULTIMO_TECHO
            e, dvec = sube - 2.0, np.array([0.0, 0.0, 1.0])
            motivo = f"abrir hacia arriba un techo plano (quedaban {sube:.1f} mm de material encima)"
        elif ULTIMA_LAMINA is not None and op.get("tipo") == "restar" and ULTIMOS_FINOS and quitar_laminas < 3:
            # la lamina no trabaja (es casi nada de material): se quita entera con una envolvente que la abarca de
            # cara a cara, y se anade a la operacion para que la receta la reproduzca
            quitar_laminas += 1
            n_antes = len(op["formas"])
            for grupo in _grupos_finos(ULTIMOS_FINOS):
                try:
                    forma({"forma": "envolvente", "puntos": grupo})     # descarta grupos planos (sin volumen)
                except OperacionInvalida:
                    continue
                op["formas"].append({"forma": "envolvente", "puntos": grupo})
            notas.append(f"ajuste automatico: queda una lamina de {ULTIMA_LAMINA[0]:.1f} mm cerca de "
                         f"{np.round(ULTIMA_LAMINA[1], 1).tolist()}; no trabaja, asi que se quita entera "
                         f"({len(op['formas']) - n_antes} zona(s))")
            continue
        elif ULTIMA_LAMINA is not None:
            e, p, q, dvec = ULTIMA_LAMINA
            motivo = f"eliminar una lamina de {e:.1f} mm"
        else:
            return op, s2, err, notas
        fs = op.get("formas") or []
        dist = []
        for d in fs:
            try:
                P, _ = a_malla(forma(d))
                dist.append(float(np.min(np.linalg.norm(P - p, axis=1))))
            except Exception:
                dist.append(1e9)
        k = int(np.argmin(dist))
        b = fs[k].get("barrido") or []
        vs = [list(map(float, v)) for v in (b if (b and isinstance(b[0], (list, tuple))) else ([b] if b else []))]
        add = np.asarray(dvec, float) * (e + 2.0)
        for i, v in enumerate(vs):                     # misma direccion: se alarga ese vector; si no, uno nuevo
            if np.linalg.norm(v) > 0 and np.dot(np.asarray(v) / np.linalg.norm(v), dvec) > 0.9:
                vs[i] = (np.asarray(v) + add).tolist()
                break
        else:
            vs.append(add.tolist())
        fs[k]["barrido"] = [[round(float(x), 2) for x in v] for v in vs]
        notas.append(f"ajuste automatico: la forma {k + 1} se alarga {e + 2.0:.1f} mm en la direccion "
                     f"{np.round(dvec, 2).tolist()} para {motivo} (barrido {fs[k]['barrido']})")


def _arreglable(err):
    return bool(err) and all(x.startswith("queda una lamina") or (x.startswith("hay ") and "de techo" in x) or
                             "superficies separadas" in x for x in err)


def _mover(op, dvec):
    """Copia de la operacion con todas sus formas trasladadas dvec."""
    import copy
    o = copy.deepcopy(op)
    for d in o.get("formas") or []:
        for c in ("centro", "origen"):
            if c in d:
                d[c] = [round(float(x) + float(v), 2) for x, v in zip(d[c], dvec)]
    return o


def _escalar(op, f):
    """Copia con la seccion de las formas escalada f (puntos del perfil, radios, anchos, caja) sin mover su centro."""
    import copy
    o = copy.deepcopy(op)
    for d in o.get("formas") or []:
        d.pop("barrido", None)
        if "puntos" in d:
            P = np.asarray(d["puntos"], float)
            c = P.mean(0)
            d["puntos"] = np.round(c + (P - c) * f, 2).tolist()
        for k in ("radio", "radio1", "radio2", "ancho"):
            if k in d:
                d[k] = round(max(float(d[k]) * f, 1.5), 2)
        if "tamano" in d:
            d["tamano"] = [round(max(float(x) * f, 1.5), 2) for x in d["tamano"]]
    return o


def ajustar(M, op, ref, max_pasos=8):
    """Aplica y valida una operacion y, si falla por algo que tiene arreglo geometrico (lamina fina, techo plano, trozo
    suelto), lo intenta arreglar solo con varias estrategias, en este orden:
      1. alargar la forma (barrido) hasta que el hueco salga por la cara de la lamina o se abra hacia arriba;
      2. alejar la forma de la cara problematica, en pasos, para dejar pared suficiente;
      3. encoger la seccion (85 %, 70 %, 55 %) y volver a alargar.
    Devuelve (operacion_final, pieza, errores, notas). Si ninguna funciona, devuelve el primer intento con sus errores
    y una nota de lo que se probo, para que la IA cambie de forma o de zona."""
    try:
        op1, s1, err1, notas1 = _ajustar_barrido(M, op, ref, max_pasos)
    except OperacionInvalida as e:
        if op.get("tipo") != "sumar" or "superficies separadas" not in str(e):
            raise
        op1, s1, err1, notas1 = op, None, [str(e)], []
    if err1 and op.get("tipo") == "sumar":
        # el aviso de techo esta pensado para huecos: para material anadido se explica de otra forma
        err1 = [re.sub(r": el hueco no atraviesa.*$", ": es una cara de ABAJO de lo que anades, casi horizontal y en el aire; "
                       "apoyala sobre el material o inclinala a 45 grados o mas (perfil triangular, como una cartela)", e)
                for e in err1]
    if err1 and op.get("tipo") == "sumar" and any("superficies separadas" in e for e in err1):
        # lo anadido queda suelto o solo apoyado en una cara (contacto sin volumen comun): se hunde un poco en la pieza
        dirs = [np.array([0.0, 0.0, -1.0])]
        for f in op.get("formas", []):
            if f.get("normal") is not None:
                n = np.asarray(f["normal"], float)
                if np.linalg.norm(n) > 0:
                    dirs += [-n / np.linalg.norm(n), n / np.linalg.norm(n)]
        for dv in dirs:
            for paso in (0.6, 1.5, 3.0):
                try:
                    o2, s2, err2, n2 = _ajustar_barrido(M, _mover(op, dv * paso), ref, 4)
                except OperacionInvalida:
                    continue
                if not err2:
                    return o2, s2, [], [f"ajuste automatico: lo anadido quedaba suelto; se desplaza {paso} mm en la "
                                        f"direccion {np.round(dv, 2).tolist()} para que se una a la pieza"] + n2
        if s1 is None:
            raise OperacionInvalida(err1[0] + ": el programa intento unir lo anadido a la pieza desplazandolo y no lo "
                                    "consiguio; colocalo de forma que se solape unos mm con el material (usa medir_material)")
        notas1 = notas1 + ["el programa intento unir lo anadido a la pieza desplazandolo y no lo consiguio: "
                           "colocalo de forma que se solape unos mm con el material (usa medir_material)"]
    if not err1 or op.get("tipo") != "restar" or not _arreglable(err1):
        return op1, s1, err1, notas1
    probadas = ["alargar la forma"]
    # 2. alejarse de la cara de la lamina (direccion opuesta a la que habria que alargar)
    if ULTIMA_LAMINA is not None:
        e, p, q, dvec = ULTIMA_LAMINA
        dvec = np.asarray(dvec, float)
        for paso in (1, 2, 3):
            d = -dvec * (e + 2.0) * paso
            o2 = _mover(op, d)
            try:
                o2, s2, err2, n2 = _ajustar_barrido(M, o2, ref, 4)
            except OperacionInvalida:
                continue
            if not err2:
                return o2, s2, [], [f"ajuste automatico: alargar no bastaba; la forma se aleja "
                                             f"{np.linalg.norm(d):.1f} mm en la direccion {np.round(-dvec, 2).tolist()} "
                                             f"de la cara problematica"] + n2
        probadas.append("alejarla de la cara")
    # 3. encoger la seccion
    for f in (0.85, 0.7, 0.55):
        o2 = _escalar(op, f)
        try:
            o2, s2, err2, n2 = _ajustar_barrido(M, o2, ref, 4)
        except OperacionInvalida:
            continue
        if not err2:
            return o2, s2, [], [f"ajuste automatico: alargar no bastaba; la seccion de la forma se reduce al "
                                         f"{f * 100:.0f} %"] + n2
    probadas.append("encoger la seccion")
    return op1, s1, err1, notas1 + ["el programa ya intento arreglarlo solo (" + ", ".join(probadas) +
                                    ") sin exito: cambia de forma (p. ej. un cilindro vertical pasante) o de zona"]

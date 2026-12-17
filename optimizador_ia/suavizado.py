"""Acabado sin esquinas vivas: redondeo de la pieza RESULTANTE alrededor de lo que se ha modificado.

El redondeo de las formas de corte (geometria_ops._redondear_forma) quita las esquinas de la propia herramienta,
pero no las que aparecen donde un corte se cruza con una cara que ya existia (picos donde un taladro muerde el borde
de una placa, aristas vivas entre un corte y la pared). Aqui se redondea la pieza ya cortada:

- apertura morfologica del material (radio R_ABRIR): quita picos y aristas salientes;
- cierre morfologico (radio R_CERRAR): rellena con un acuerdo las esquinas entrantes.

Solo se toca el entorno (a menos de 2 radios) de la superficie que NO es de la pieza J original, y nunca las zonas
protegidas (pernos, asientos, bulon, franjas de apoyo) ni los espacios libres (taladros, cabezas, orificios).
Se trabaja con voxeles de 0,25 mm en cajas locales; lo quitado y lo anadido se convierten en solidos (marching cubes
suavizado, un poco hinchados para que no queden caras casi coincidentes) y se restan/suman a la pieza exacta.
"""
import numpy as np
import manifold3d as mf
from scipy import ndimage as ndi

R_ABRIR = 1.0        # mm: quita picos y aristas mas finas que ~2 mm (las paredes de 2 mm o mas se conservan)
R_CERRAR = 2.0       # mm: radio de acuerdo de las esquinas entrantes
H = 0.25             # mm: tamano del voxel
CELDA = 30.0         # mm: tamano de las cajas locales
Z_MIN = 2.5          # mm: por debajo no se toca (apoyo)


def _gota_esferas(r, signo, h):
    """Gota como union de esferas: la de radio r en el origen y otras cada vez menores hacia signo*z, con los lados a
    45 grados (punta a r*sqrt(2)). Devuelve [(dz en voxeles, radio en mm)]."""
    out = []
    for t in (0.0, 0.35, 0.7):
        rk = r * (1 - t)
        dz = signo * (r * 2.0 * t)            # punta a 2 r: lados a 60 grados (margen sobre los 45 imprimibles)
        out.append((int(round(dz / h)), max(rk, h)))
    return out


def _desplazar(a, dz):
    """a desplazado dz voxeles en z (lo que entra es False)."""
    if dz == 0:
        return a
    b = np.zeros_like(a)
    if dz > 0:
        b[:, :, dz:] = a[:, :, :-dz]
    else:
        b[:, :, :dz] = a[:, :, -dz:]
    return b


def _apertura(A, elem, h):
    """Apertura morfologica del conjunto A con el elemento union de esferas (dz, r): (A erosion B) dilatacion B."""
    E = None
    for dz, r in elem:
        e = _desplazar(ndi.distance_transform_edt(A, sampling=h) > r, -dz)
        E = e if E is None else (E & e)
    if not E.any():
        return np.zeros_like(A)
    O = None
    for dz, r in elem:
        o = _desplazar(ndi.distance_transform_edt(~E, sampling=h) <= r, dz)
        O = o if O is None else (O | o)
    return O & A


def _superficie_nueva(M, J, tol=0.05):
    """Centros de los triangulos de M que no estan sobre la superficie de la J (lo que han creado los cambios)."""
    import vtk
    import geometria_ops as go
    P, T = go.a_malla(M)
    cen = P[T].mean(1)
    a = 0.5 * np.linalg.norm(np.cross(P[T[:, 1]] - P[T[:, 0]], P[T[:, 2]] - P[T[:, 0]]), axis=1)
    loc = vtk.vtkStaticCellLocator()
    pd = go.a_polydata(J)
    loc.SetDataSet(pd)
    loc.BuildLocator()
    pc, cid, sid, d2 = [0.0, 0.0, 0.0], vtk.reference(0), vtk.reference(0), vtk.reference(0.0)
    nueva = np.zeros(len(T), bool)
    for i in range(len(T)):
        loc.FindClosestPoint(cen[i].tolist(), pc, cid, sid, d2)
        nueva[i] = float(d2) > tol ** 2
    # muestras en los triangulos grandes (vertices y centro) para no dejar huecos en la mascara
    pts = np.vstack([cen[nueva], P[np.unique(T[nueva])]])
    return pts, a[nueva].sum()


def _blob(mask, origen, h, hinchar):
    """Solido (Manifold) que envuelve los voxeles de mask, hinchado 'hinchar' voxeles."""
    import pyvista as pv
    import geometria_ops as go
    if not mask.any():
        return None
    f = ndi.gaussian_filter(np.pad(mask, 3).astype(np.float32), 0.8)
    img = pv.ImageData(dimensions=f.shape, spacing=(h, h, h), origin=tuple(np.asarray(origen) - 3 * h))
    img.point_data["f"] = f.ravel(order="F")
    nivel = 0.5 if hinchar <= 0 else max(0.08, 0.5 - 0.2 * hinchar)
    s = img.contour([nivel], scalars="f").triangulate().clean()
    if s.n_cells == 0:
        return None
    # sin escalones de voxel (si no, quedan miles de microfacetas, algunas mirando hacia abajo como "techos")
    s = s.smooth_taubin(n_iter=60, pass_band=0.02).clean()
    P = np.asarray(s.points, float)
    T = np.asarray(s.faces).reshape(-1, 4)[:, 1:]
    try:
        b = go.desde_malla(P, T)
    except Exception:
        return None
    return None if b.is_empty() or b.volume() < 0.05 else b


SESGO = 0.3          # mm: las superficies lisas no se tocan (error de la discretizacion < SESGO)
RAMPA = 1.5          # mm: transicion suave entre la zona redondeada y la que no se toca
BANDA = 3.5          # mm: banda alrededor de la superficie donde se calcula la distancia exacta
MAX_VOX = 24e6       # voxeles como mucho por caja (si no, se engorda el voxel)
DIEZMAR = 0.8        # fraccion de triangulos de marching cubes que se eliminan (diezmado cuadrico)
FORZAR = False        # pruebas: reconstruir la caja aunque no cambie nada


def _distancia(M, pd, G, n, h):
    """Distancia con signo (negativa dentro) de los nodos G a la superficie de M: exacta en una banda, aproximada fuera."""
    import pyvista as pv
    dentro = (np.asarray(M.winding_number(G)) > 0.5).reshape(n)
    d = np.where(dentro, -ndi.distance_transform_edt(dentro, sampling=h),
                 ndi.distance_transform_edt(~dentro, sampling=h)).astype(np.float32)
    banda = np.abs(d) < BANDA
    ib = np.flatnonzero(banda.ravel())
    if len(ib):
        q = pv.PolyData(G[ib]).compute_implicit_distance(pd)
        ex = np.abs(np.asarray(q.point_data["implicit_distance"], np.float32))
        dd = d.ravel()
        dd[ib] = np.where(dentro.ravel()[ib], -ex, ex)
        d = dd.reshape(n)
    return d


def _campo_apertura(conj, elem, h):
    """Distancia aproximada (positiva fuera) a la apertura de un conjunto dado por su erosion: union de esferas (dz, r)."""
    E = None
    for dz, r in elem:
        e = _desplazar(conj(r), -dz)
        E = e if E is None else (E & e)
    if E is None or not E.any():
        return None
    dist = ndi.distance_transform_edt(~E, sampling=h).astype(np.float32)
    f = None
    for dz, r in elem:
        g = _desplazar_f(dist, dz) - r
        f = g if f is None else np.minimum(f, g)
    return ndi.gaussian_filter(f, 1.0)


def _desplazar_f(a, dz, relleno=1e3):
    if dz == 0:
        return a
    b = np.full_like(a, relleno)
    if dz > 0:
        b[:, :, dz:] = a[:, :, :-dz]
    else:
        b[:, :, :dz] = a[:, :, -dz:]
    return b


def _cajas(pts, marg, celda=4.0):
    """Agrupa los puntos de superficie nueva en cajas que no se solapan (cada cambio separado en la suya)."""
    c = np.floor(pts / celda).astype(int)
    c0 = c.min(0)
    occ = np.zeros(tuple(c.max(0) - c0 + 1), bool)
    occ[tuple((c - c0).T)] = True
    lab, nl = ndi.label(ndi.binary_dilation(occ, iterations=2), np.ones((3, 3, 3)))
    k = lab[tuple((c - c0).T)]
    cajas = [[pts[k == i].min(0) - marg, pts[k == i].max(0) + marg] for i in range(1, nl + 1) if (k == i).any()]
    fusion = True
    while fusion:                                   # las cajas que se tocan se funden
        fusion = False
        for i in range(len(cajas)):
            for j in range(i + 1, len(cajas)):
                a, b = cajas[i], cajas[j]
                if np.all(a[0] <= b[1] + 1) and np.all(b[0] <= a[1] + 1):
                    cajas[i] = [np.minimum(a[0], b[0]), np.maximum(a[1], b[1])]
                    del cajas[j]
                    fusion = True
                    break
            if fusion:
                break
    return cajas


def suavizar(M, base, ref=None, r_abrir=R_ABRIR, r_cerrar=R_CERRAR, h=H, log=None, abrir=True, cerrar=True):
    """Redondea el entorno de la superficie de M que no estaba en 'base' (la pieza anterior). Devuelve
    (pieza redondeada, gramos quitados, gramos anadidos).

    Metodo: en una caja alrededor de cada cambio se calcula la distancia con signo a la pieza (exacta cerca de la
    superficie), se le aplican la apertura y el cierre morfologicos y se mezclan con la distancia original con un peso
    que vale 1 junto a la superficie nueva y baja suavemente a 0 lejos de ella, en lo protegido, en los espacios libres
    y en la zona de apoyo. La superficie de nivel 0 de ese campo sustituye a la pieza dentro de la caja: no hay uniones
    tangentes entre superficies distintas (que dejarian cuchillas y rendijas de centesimas de mm), solo el corte
    transversal por las caras de la caja, donde las dos superficies coinciden (el peso alli es 0)."""
    import pyvista as pv
    import geometria_ops as go
    pts, area = _superficie_nueva(M, base)
    if len(pts) == 0:
        return M, 0.0, 0.0
    rmax = max(r_abrir, r_cerrar)
    D1 = 2 * rmax                                   # peso 1 hasta aqui de la superficie nueva
    marg = D1 + RAMPA + 3.0
    bbp = np.asarray(M.bounding_box(), float)
    pd = go.a_polydata(M)
    R = M
    v0 = M.volume()
    quitado = anadido = 0.0
    for lo, hi in _cajas(pts, marg):
        lo = np.maximum(lo, bbp[:3] - 2.0)
        hi = np.minimum(hi, bbp[3:] + 2.0)
        hh = max(h, (np.prod(hi - lo) / MAX_VOX) ** (1 / 3))
        if lo[2] < 0:                               # un plano de la rejilla en z = 0 (la cara de apoyo sale exacta)
            lo[2] = -np.ceil(-lo[2] / hh) * hh
        n = np.ceil((hi - lo) / hh).astype(int) + 1
        ax = [lo[k] + hh * np.arange(n[k]) for k in range(3)]
        G = np.stack(np.meshgrid(*ax, indexing="ij"), -1).reshape(-1, 3)
        d = _distancia(M, pd, G, n, hh)
        # peso: 1 junto a la superficie nueva, 0 a mas de D1 + RAMPA
        sem = np.zeros(n, bool)
        k = np.floor((pts - lo) / hh + 0.5).astype(int)
        ok = np.all((k >= 0) & (k < n), axis=1)
        sem[tuple(k[ok].T)] = True
        w = np.clip((D1 + RAMPA - ndi.distance_transform_edt(~sem, sampling=hh)) / RAMPA, 0, 1).astype(np.float32)
        w *= np.clip((ax[2] - Z_MIN) / 1.0, 0, 1).reshape(1, 1, -1).astype(np.float32)
        # bordes de la caja: peso 0 (alli la superficie tiene que coincidir con la de la pieza)
        borde = np.ones(n, np.float32)
        for kk in range(3):
            sh = [1, 1, 1]; sh[kk] = n[kk]
            g = ax[kk].reshape(sh)
            borde = np.minimum(borde, np.clip(np.minimum(g - lo[kk], hi[kk] - g) / RAMPA - 1.0, 0, 1))
        w *= borde
        if not (w > 0).any():
            continue
        f = d.copy()
        act = (w > 0) & (np.abs(d) < BANDA)
        ia = np.flatnonzero(act.ravel())
        if abrir:
            fO = _campo_apertura(lambda r: d < -r, _gota_esferas(r_abrir, -1, hh), hh)
            if fO is not None:
                wq = w.copy()
                if ref is not None and len(ia):
                    res = np.zeros(n, bool)
                    res.ravel()[ia] = np.asarray(ref.reservado.winding_number(G[ia])) > 0.5
                    wq *= np.clip(ndi.distance_transform_edt(~res, sampling=hh) / RAMPA, 0, 1)
                f = f + wq * (np.maximum(d, fO - SESGO) - d)
        if cerrar:
            fA = _campo_apertura(lambda r: d > r, _gota_esferas(r_cerrar, +1, hh), hh)
            if fA is not None:
                fC = -fA
                wp = w.copy()
                if ref is not None and len(ia):
                    lib = np.zeros(n, bool)
                    lib.ravel()[ia] = np.asarray(ref.libre.winding_number(G[ia])) > 0.5
                    wp *= np.clip(ndi.distance_transform_edt(~lib, sampling=hh) / RAMPA, 0, 1)
                # no crecer fuera de la caja envolvente de la pieza
                for kk in range(3):
                    sh = [1, 1, 1]; sh[kk] = n[kk]
                    g = ax[kk].reshape(sh)
                    wp = wp * np.clip(np.minimum(g - bbp[kk], bbp[kk + 3] - g) / RAMPA, 0, 1)
                f = f + wp * (np.minimum(d, fC + SESGO) - d)
        cambio = np.abs(f - d)
        if cambio.max() < 0.05 and not FORZAR:
            continue
        # superficie de nivel 0 (capa exterior forzada a aire para que salga cerrada)
        f[0, :, :] = f[-1, :, :] = f[:, 0, :] = f[:, -1, :] = f[:, :, 0] = f[:, :, -1] = 1.0
        img = pv.ImageData(dimensions=tuple(n), spacing=(hh, hh, hh), origin=tuple(lo))
        img.point_data["f"] = f.ravel(order="F")
        s = img.contour([0.0], scalars="f").triangulate().clean()
        if DIEZMAR:
            # menos triangulos (los de marching cubes son diminutos y el remallado del evaluador no los engrosaria)
            try:
                s2 = s.decimate(DIEZMAR, volume_preservation=True).clean()
                if s2.n_cells > 0 and s2.is_manifold:
                    s = s2
            except Exception:
                pass
        P = np.asarray(s.points, float)
        T = np.asarray(s.faces).reshape(-1, 4)[:, 1:]
        if np.einsum("ij,ij->i", P[T[:, 0]], np.cross(P[T[:, 1]], P[T[:, 2]])).sum() < 0:
            T = T[:, [0, 2, 1]]                     # normales hacia fuera
        try:
            V = go.desde_malla(P, T)
        except Exception as e:
            if log:
                log(f"  acabado: superficie no valida en una caja ({e})")
            continue
        B = mf.Manifold.cube(tuple(hi - lo - 4 * hh), False).translate(tuple(lo + 2 * hh))
        antes = R.volume()
        dentro_caja = (R ^ B).volume()
        R0 = R
        R = (R - B) + (V ^ B)
        dv = R.volume() - antes
        quitado += (R0 - R).volume()
        anadido += (R - R0).volume()
        if log:
            log(f"    caja {np.round(lo,1)}..{np.round(hi,1)} h={hh:.2f}: dentro {dentro_caja:.0f} mm3, V {V.volume():.0f}, V^B {(V ^ B).volume():.0f}, cambio {dv:+.1f} mm3")
    if go.n_superficies(R) > 1:
        partes = sorted(R.decompose(), key=lambda q: -q.volume())
        R = partes[0]
        if go.n_superficies(R) > 1:
            R = go._limpiar_sueltos(R, ref)
    rho = 7.85e-3
    if log:
        log(f"  acabado sin esquinas: -{quitado * rho:.1f} g de picos y aristas, +{anadido * rho:.1f} g de acuerdos "
            f"(neto {(R.volume() - v0) * rho:+.1f} g)")
    return R, quitado * rho, anadido * rho

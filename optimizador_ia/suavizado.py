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
    P = np.asarray(s.points, float)
    T = np.asarray(s.faces).reshape(-1, 4)[:, 1:]
    try:
        b = go.desde_malla(P, T)
    except Exception:
        return None
    return None if b.is_empty() or b.volume() < 0.05 else b


def suavizar(M, J, ref=None, r_abrir=R_ABRIR, r_cerrar=R_CERRAR, h=H, log=None):
    """Devuelve (pieza redondeada, gramos quitados, gramos anadidos). Si no hay superficie nueva, devuelve M tal cual."""
    pts, area = _superficie_nueva(M, J)
    if len(pts) == 0:
        return M, 0.0, 0.0
    rmax = max(r_abrir, r_cerrar)
    marg = 3 * rmax + 1.0
    bb = np.asarray(M.bounding_box(), float)
    celdas = np.unique(np.floor(pts / CELDA).astype(int), axis=0)
    quitar_tot, poner_tot = [], []
    for c in celdas:
        lo = np.maximum(c * CELDA - marg, bb[:3] - marg)
        hi = np.minimum((c + 1) * CELDA + marg, bb[3:] + marg)
        n = np.ceil((hi - lo) / h).astype(int) + 1
        ax = [lo[k] + h * np.arange(n[k]) for k in range(3)]
        G = np.stack(np.meshgrid(*ax, indexing="ij"), -1).reshape(-1, 3)
        dentro = (np.asarray(M.winding_number(G)) > 0.5).reshape(n)
        if not dentro.any():
            continue
        # apertura del material: erosion (distancia interior > r) y dilatacion (distancia a lo erosionado <= r)
        d_in = ndi.distance_transform_edt(dentro, sampling=h)
        ero = d_in > r_abrir
        abierto = ndi.distance_transform_edt(~ero, sampling=h) <= r_abrir
        # cierre: apertura del vacio
        d_out = ndi.distance_transform_edt(~dentro, sampling=h)
        ero_v = d_out > r_cerrar
        cerrado = ~(ndi.distance_transform_edt(~ero_v, sampling=h) <= r_cerrar)
        # solo cerca de la superficie nueva de esta caja y lejos del borde de la caja
        sem = np.zeros(n, bool)
        k = np.floor((pts - lo) / h + 0.5).astype(int)
        ok = np.all((k >= 0) & (k < n), axis=1)
        sem[tuple(k[ok].T)] = True
        if not sem.any():
            continue
        cerca = ndi.distance_transform_edt(~sem, sampling=h) <= 2 * rmax
        borde = np.zeros(n, bool)
        mb = int(np.ceil(2 * rmax / h))
        borde[mb:-mb, mb:-mb, mb:-mb] = True
        zona = cerca & borde
        quitar = dentro & ~abierto & zona
        poner = cerrado & ~dentro & zona
        if ref is not None and (quitar.any() or poner.any()):
            # nunca quitar material protegido ni poner material en los espacios libres
            iq = np.flatnonzero(quitar.ravel())
            if len(iq):
                prot = np.asarray(ref.reservado.winding_number(G[iq])) > 0.5
                q = quitar.ravel(); q[iq[prot]] = False; quitar = q.reshape(n)
            ip = np.flatnonzero(poner.ravel())
            if len(ip):
                lib = np.asarray(ref.libre.winding_number(G[ip])) > 0.5
                p = poner.ravel(); p[ip[lib]] = False; poner = p.reshape(n)
        # no crecer fuera de la caja envolvente de la pieza
        fuera = np.zeros(n, bool)
        for kk in range(3):
            sh = [1, 1, 1]; sh[kk] = n[kk]
            g = ax[kk].reshape(sh)
            fuera |= np.broadcast_to((g < bb[kk] + 1e-6) | (g > bb[kk + 3] - 1e-6), tuple(n))
        poner &= ~fuera
        # restos de pocos voxeles: ruido, no esquinas
        for arr in (quitar, poner):
            lab, nl = ndi.label(arr)
            if nl:
                tam = ndi.sum(arr, lab, range(1, nl + 1))
                arr[np.isin(lab, 1 + np.flatnonzero(tam < 6))] = False
        bq = _blob(quitar, lo, h, hinchar=1)
        bp = _blob(poner, lo, h, hinchar=1)
        if bq is not None:
            quitar_tot.append(bq)
        if bp is not None:
            poner_tot.append(bp)
    v0 = M.volume()
    R = M
    if quitar_tot:
        Q = mf.Manifold.batch_boolean(quitar_tot, mf.OpType.Add)
        if ref is not None:
            Q = Q - ref.reservado
        R = R - Q
    v1 = R.volume()
    if poner_tot:
        Pn = mf.Manifold.batch_boolean(poner_tot, mf.OpType.Add)
        if ref is not None:
            Pn = Pn - ref.libre
        # lo anadido solo rellena esquinas: se recorta a la caja envolvente de la pieza
        caja = mf.Manifold.cube(tuple(bb[3:] - bb[:3]), False).translate(tuple(bb[:3]))
        R = R + (Pn ^ caja)
    v2 = R.volume()
    rho = 7.85e-3
    if log:
        log(f"  acabado sin esquinas: {len(celdas)} zonas, -{(v0 - v1) * rho:.1f} g de picos y aristas, "
            f"+{(v2 - v1) * rho:.1f} g de acuerdos en esquinas entrantes")
    return R, (v0 - v1) * rho, (v2 - v1) * rho

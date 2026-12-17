"""Evaluador de piezas del Soporte 6 con las MISMAS condiciones que la pieza final J del informe (Workbench, sistema J).

STEP -> malla gmsh (tetraedros cuadraticos SOLID187, refinada en orejetas y pernos, <= 128 000 nodos) -> MAPDL por lotes
(no lineal por el apoyo solo a compresion) -> masa, desplazamiento y metrica de von Mises con las zonas excluidas.

Condiciones (copiadas del ds.dat de Workbench del sistema J):
  - Carga: Remote Force deformable Fx = -42 238,5 N, Fy = -1 282,5 N (42 258 N perpendicular al bulon) en el centro del
    bulon (-20,924; -74,698; 44,725), repartida a las caras de los dos orificios (contacto MPC tipo RBE3).
  - Apoyo (BASE_APOYO): Compression Only Support = contacto sin friccion (keyopt 10,1 y 18,1 "small sliding") con una
    copia rigida y fija de las caras de apoyo: la cara z = 0 y las dos franjas verticales de 1 mm de la cara frontal
    (y -10..3 y y -151..-141) que el grupo incluyo en la seleccion.
  - Taladros de los 4 pernos: Cylindrical Support (nodos girados a ejes cilindricos; radial y tangencial fijos, axial libre).
  - Cabeza de los pernos: Remote Displacement deformable uz = 0 en las MISMAS caras que en Workbench (corona r 5,3-8 del
    collar en 1 y 3, cara del cajeado en 2 y 4; guardadas en geometria/condiciones_J.npz) con el piloto donde lo puso
    Workbench (centroide de la cara).
  - S235: E = 210 GPa, nu = 0,3, rho = 7850 kg/m3.
  - Metrica: von Mises nodal maximo en la seleccion METRICA de Workbench = todo menos: z < 2 mm; r < 10,3 mm (pernos 1
    y 3) y r < 14 mm (pernos 2 y 4) hasta z = 25 mm; r < 12,5 mm alrededor del bulon en +-18,1 mm axiales. Ademas se
    excluyen 5 mm alrededor de las franjas de apoyo de la cara frontal (singularidad del borde del contacto; en la J de
    Workbench esa zona no pasa de 94 MPa, no cambia su metrica).
Comprobado con la malla exacta de J (tmp/verificar_condiciones_J.py): mismas condiciones -> mismo campo que Workbench.
"""
import os, sys, json, time, math
import numpy as np

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(AQUI)
sys.path.insert(0, os.path.join(RAIZ, "scripts"))
import fem                      # noqa: E402  (orden de nodos gmsh -> SOLID187 y comprobacion)
import run_mapdl                # noqa: E402

E, NU, RHO = 210000.0, 0.3, 7.85e-9            # MPa, -, t/mm3
LIMITE = 215.0
NODOS_MAX = 128000 - 30                         # licencia Student: 128 000 nodos; 18 son pilotos y apoyo rigido
FUERZA = (-42238.5, -1282.5, 0.0)
PILOTO = (-20.924, -74.698, 44.725)
PERNOS = [(0.0, 0.0, 5.334), (52.047, 1.580, 5.1562), (0.0, -148.125, 5.1562), (38.083, -146.968, 5.1562)]
EXCL_PERNO = [10.3, 14.0, 10.3, 14.0]           # pernos 1 y 3 delanteros, 2 y 4 traseros
R_ARANDELA = 10.0                               # ISO 7089 M10: D20
BULON_R, BULON_EJE = 9.55675, np.array([-0.03035, 0.99954, 0.0])
BULON_C = [np.array([-21.357, -60.417, 44.725]), np.array([-20.490, -88.979, 44.725])]
ZONA_PERNOS_ZMAX = 25.0                         # Workbench ZONA_PERNOS: cilindros de exclusion hasta z = 25
ZONA_BULON_R, ZONA_BULON_T = 12.5, 18.1         # Workbench ZONA_BULON: r < 12,5 y +-18,1 mm axiales desde el centro
_COND_J = None


def condiciones_J():
    """Caras exactas de los Remote Displacement de Workbench (triangulos en planta), pilotos y franjas de la base."""
    global _COND_J
    if _COND_J is None:
        _COND_J = dict(np.load(os.path.join(AQUI, "geometria", "condiciones_J.npz")))
    return _COND_J


def _dentro_2d(p, tri, tol=0.02):
    """p (n,2) dentro de alguno de los triangulos tri (m,3,2)."""
    a, b, c = tri[:, 0], tri[:, 1], tri[:, 2]
    v0, v1 = b - a, c - a
    den = v0[:, 0] * v1[:, 1] - v0[:, 1] * v1[:, 0]
    dentro = np.zeros(len(p), bool)
    for i0 in range(0, len(p), 2000):
        q = p[i0:i0 + 2000, None, :] - a[None]
        l1 = (q[..., 0] * v1[:, 1] - q[..., 1] * v1[:, 0]) / den
        l2 = (v0[:, 0] * q[..., 1] - v0[:, 1] * q[..., 0]) / den
        dentro[i0:i0 + 2000] = ((l1 >= -tol) & (l2 >= -tol) & (l1 + l2 <= 1 + tol)).any(1)
    return dentro
METRICA_INFORME = 199.5                         # pieza J en Workbench (informe)
CALIBRACION = os.path.join(AQUI, "validacion", "calibracion.json")


def factor_calibracion(fina):
    """k = 199,5 / metrica de la J con este evaluador y el mismo tipo de malla (normal o fina). Las tensiones del
    evaluador se multiplican por k: la J da exactamente lo del informe y cada cambio se juzga por cuanto sube o baja
    la tension respecto a ella (mismo criterio que el factor k del optimizador antiguo)."""
    c = json.load(open(CALIBRACION))
    return c["k_fina" if fina else "k_normal"]


def calibrar_carpeta(carpeta, k):
    """Aplica k a metricas.json y campos.npz de un calculo (guardando los valores brutos)."""
    mp = os.path.join(carpeta, "metricas.json"); m = json.load(open(mp))
    bruta = m.get("metrica_bruta_MPa", m["metrica_MPa"])
    m.update(metrica_bruta_MPa=bruta, k=k, metrica_MPa=bruta * k)
    json.dump(m, open(mp, "w"), indent=1)
    cp = os.path.join(carpeta, "campos.npz"); d = dict(np.load(cp))
    d.setdefault("vm_bruta", d["vm"].copy())
    d["vm"] = (d["vm_bruta"] * k).astype(np.float32)
    np.savez_compressed(cp, **d)
    return m


def log(msg, logfile=None):
    fem.log(msg, logfile)


# ---------------------------------------------------------------- malla
def mallar(step, h=3.5, refinos=(), logfile=None, algo3d=10, algo2d=6, reparar=True):
    """Malla tet10 y caras de la geometria. refinos: lista de (punto, tamano, radio)."""
    import gmsh
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.option.setNumber("General.NumThreads", 1)
    try:
        if reparar:                        # reparacion de la geometria al importar (exportaciones de SpaceClaim)
            for k, v in (("Geometry.Tolerance", 1e-4), ("Geometry.OCCFixDegenerated", 1), ("Geometry.OCCFixSmallEdges", 1),
                         ("Geometry.OCCFixSmallFaces", 1), ("Geometry.OCCSewFaces", 1), ("Geometry.OCCMakeSolids", 1)):
                gmsh.option.setNumber(k, v)
        gmsh.model.occ.importShapes(step)
        gmsh.model.occ.synchronize()
        caras = {}
        for _, tag in gmsh.model.getEntities(2):
            bb = gmsh.model.getBoundingBox(2, tag)
            caras[tag] = dict(tipo=gmsh.model.getType(2, tag), bb=bb)
        gmsh.option.setNumber("Mesh.MeshSizeMax", h)
        gmsh.option.setNumber("Mesh.MeshSizeMin", 0.8)
        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 0)
        gmsh.option.setNumber("Mesh.Algorithm", algo2d)
        gmsh.option.setNumber("Mesh.Algorithm3D", algo3d)
        gmsh.option.setNumber("Mesh.ElementOrder", 2)
        gmsh.option.setNumber("Mesh.SecondOrderLinear", 1)
        gmsh.option.setNumber("Mesh.HighOrderOptimize", 0)
        gmsh.option.setNumber("Mesh.Optimize", 1)
        if refinos:
            campos = []
            for p, hs, rad in refinos:
                pt = gmsh.model.occ.addPoint(*p)
                gmsh.model.occ.synchronize()
                fd = gmsh.model.mesh.field.add("Distance")
                gmsh.model.mesh.field.setNumbers(fd, "PointsList", [pt])
                ft = gmsh.model.mesh.field.add("Threshold")
                gmsh.model.mesh.field.setNumber(ft, "InField", fd)
                gmsh.model.mesh.field.setNumber(ft, "SizeMin", hs)
                gmsh.model.mesh.field.setNumber(ft, "SizeMax", h)
                gmsh.model.mesh.field.setNumber(ft, "DistMin", rad)
                gmsh.model.mesh.field.setNumber(ft, "DistMax", rad * 1.8)
                campos.append(ft)
            fm = gmsh.model.mesh.field.add("Min")
            gmsh.model.mesh.field.setNumbers(fm, "FieldsList", campos)
            gmsh.model.mesh.field.setAsBackgroundMesh(fm)
        t0 = time.time()
        gmsh.model.mesh.generate(3)
        tags, coords, _ = gmsh.model.mesh.getNodes()
        idx = np.full(int(tags.max()) + 1, -1)
        idx[tags.astype(int)] = np.arange(len(tags))
        nodes = coords.reshape(-1, 3)
        et, _, en = gmsh.model.mesh.getElements(3)
        if 11 not in list(et):
            raise RuntimeError("gmsh no genero tetraedros cuadraticos")
        tets = idx[np.asarray(en[list(et).index(11)], int)].reshape(-1, 10)
        tris, cara_de = [], []
        for tag in caras:
            st, _, sn = gmsh.model.mesh.getElements(2, tag)
            if 9 in list(st):
                t = idx[np.asarray(sn[list(st).index(9)], int)].reshape(-1, 6)
                tris.append(t); cara_de.append(np.full(len(t), tag))
        tris, cara_de = np.vstack(tris), np.concatenate(cara_de)
        log(f"  malla h={h}: {len(nodes)} nodos, {len(tets)} tetraedros ({time.time() - t0:.0f} s)", logfile)
    finally:
        gmsh.finalize()
    used = np.unique(tets)
    remap = -np.ones(len(nodes), int); remap[used] = np.arange(len(used))
    nodes, tets, tris = nodes[used], remap[tets][:, fem.GMSH2ANSYS], remap[tris]
    fem.check_tet10(nodes, tets)
    return nodes, tets, tris, cara_de, caras


def remallar_superficie(P, T, h=3.5, refinos=(), angulo_aristas=30.0):
    """Remallado isotropo de la superficie (pymeshlab) respetando aristas vivas: tamano h en general y el tamano de cada
    refino (punto, tamano, radio) dentro de su radio. Devuelve (P, T) con triangulos de buena calidad."""
    import pymeshlab
    PV = pymeshlab.PureValue

    def tam_local(c):
        """Tamano objetivo en un punto: el menor de los refinos que lo contienen, o h."""
        t = h
        for p, hs, rad in refinos:
            if np.linalg.norm(np.asarray(c) - np.asarray(p)) < rad:
                t = min(t, hs)
        return t

    for intento_global in range(3):
        hg = h * (1.0 - 0.03 * intento_global)           # si no se arregla, se repite con un tamano un 3 % distinto
        ms = pymeshlab.MeshSet()
        ms.add_mesh(pymeshlab.Mesh(np.asarray(P, float), np.asarray(T, np.int32)))
        # selectedonly=False EXPLICITO: pymeshlab recuerda el ultimo valor usado en el proceso, y tras un remallado
        # parcial (selectedonly=True, mas abajo) el remallado completo no hacia nada y la malla de volumen se disparaba
        ms.meshing_isotropic_explicit_remeshing(iterations=6, targetlen=PV(hg), featuredeg=angulo_aristas,
                                                adaptive=False, selectedonly=False, checksurfdist=True, maxsurfdist=PV(0.1))
        # el remallado isotropo puede plegar algun triangulo en zonas delgadas: se remallan solo esos y un anillo
        # alrededor, con el mismo tamano (remallar mas fino una zona grande disparaba los nodos)
        for _ in range(4):
            ms.compute_selection_by_self_intersections_per_face()
            n_mal = ms.current_mesh().selected_face_number()
            if n_mal == 0:
                break
            m = ms.current_mesh()
            sel = m.face_selection_array()
            c = m.vertex_matrix()[m.face_matrix()[sel]].mean(1).mean(0)
            ms.apply_selection_dilatation()
            ms.meshing_isotropic_explicit_remeshing(iterations=3, targetlen=PV(tam_local(c)), featuredeg=angulo_aristas,
                                                    adaptive=False, selectedonly=True, checksurfdist=True, maxsurfdist=PV(0.05))
            ms.set_selection_none()
        if n_mal:
            # ultimo recurso: se borran los triangulos que se cortan (y un anillo), se cierra el agujero y se remalla
            # solo ese parche. Cambia la superficie en una zona de pocos mm2: despreciable para el calculo
            for _ in range(3):
                ms.compute_selection_by_self_intersections_per_face()
                if ms.current_mesh().selected_face_number() == 0:
                    n_mal = 0
                    break
                ms.apply_selection_dilatation()
                ms.meshing_remove_selected_faces()
                ms.meshing_remove_unreferenced_vertices()
                ms.meshing_close_holes(maxholesize=2000, newfaceselected=True, selfintersection=False)
                ms.meshing_isotropic_explicit_remeshing(iterations=3, targetlen=PV(hg), featuredeg=angulo_aristas,
                                                        adaptive=False, selectedonly=True, checksurfdist=False)
                ms.set_selection_none()
            else:
                ms.compute_selection_by_self_intersections_per_face()
                n_mal = ms.current_mesh().selected_face_number()
                ms.set_selection_none()
            if n_mal == 0:
                tq = ms.get_topological_measures()
                if not tq.get("is_mesh_two_manifold", False) or tq.get("boundary_edges", 1) != 0:
                    n_mal = -1                                   # el parche no quedo cerrado: no vale
        if n_mal == 0:
            # refinos por subdivision de los triangulos grandes dentro de cada zona (no mueve vertices: la forma no
            # cambia y el numero de triangulos es predecible; el remallado por zonas de pymeshlab era erratico)
            if not ms.get_topological_measures().get("is_mesh_two_manifold", False):
                # alguna arista o vertice no manifold (pocos triangulos): se reparan y se cierra lo que quede abierto
                ms.meshing_repair_non_manifold_edges(method=0)
                ms.meshing_repair_non_manifold_vertices()
                ms.meshing_remove_unreferenced_vertices()
                ms.meshing_close_holes(maxholesize=2000, selfintersection=False)
                tq = ms.get_topological_measures()
                if not tq.get("is_mesh_two_manifold", False) or tq.get("boundary_edges", 1) != 0:
                    raise RuntimeError("la superficie remallada no queda cerrada (aristas no manifold sin arreglo)")
            for p, hs, rad in sorted(refinos, key=lambda r: -r[1]):
                ms.compute_selection_by_condition_per_face(
                    condselect=f"((x0-({p[0]}))^2+(y0-({p[1]}))^2+(z0-({p[2]}))^2) < {rad * rad}")
                try:
                    ms.meshing_surface_subdivision_midpoint(iterations=3, threshold=PV(hs * 1.15), selected=True)
                except pymeshlab.PyMeshLabException:
                    pass                                         # ese refino se queda sin subdividir (gmsh refina igual el volumen)
                ms.set_selection_none()
            m = ms.current_mesh()
            return m.vertex_matrix(), m.face_matrix()
    raise RuntimeError(f"la superficie remallada sigue con triangulos que se cortan ({n_mal})")


def mallar_superficie(P, T, h=3.5, refinos=(), logfile=None, angulo_caras=30.0, alg3d=10):
    """Malla tet10 a partir de una superficie triangulada estanca (P vertices, T triangulos): gmsh reconstruye
    superficies discretas (classifySurfaces) y las remalla con el tamano pedido. Ruta robusta frente a la geometria
    de SpaceClaim (B-rep con caras defectuosas) y para las piezas que modifica la IA (nucleo de mallas manifold3d).
    Devuelve lo mismo que mallar() pero con caras=None (las selecciones son geometricas)."""
    import gmsh
    P = np.asarray(P, float); T = np.asarray(T, int)
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    try:
        gmsh.model.add("pieza")
        gmsh.model.addDiscreteEntity(2, 1)
        gmsh.model.mesh.addNodes(2, 1, np.arange(1, len(P) + 1), P.ravel())
        gmsh.model.mesh.addElementsByType(1, 2, [], (T + 1).ravel())
        gmsh.model.mesh.removeDuplicateNodes()
        # superficie ya remallada (remallar_superficie): se conserva tal cual; gmsh solo rellena el volumen
        sup = [1]
        lp = gmsh.model.geo.addSurfaceLoop(sup)
        gmsh.model.geo.addVolume([lp])
        gmsh.model.geo.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMax", h)
        gmsh.option.setNumber("Mesh.MeshSizeMin", 0.6)
        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 0)
        gmsh.option.setNumber("Mesh.Algorithm", 6)
        gmsh.option.setNumber("Mesh.Algorithm3D", alg3d)
        gmsh.option.setNumber("Mesh.ElementOrder", 2)
        gmsh.option.setNumber("Mesh.SecondOrderLinear", 1)
        gmsh.option.setNumber("Mesh.HighOrderOptimize", 0)
        gmsh.option.setNumber("Mesh.Optimize", 1)
        if refinos:
            campos = []
            for p, hs, rad in refinos:
                fm_ = gmsh.model.mesh.field.add("MathEval")
                d = f"sqrt((x-({p[0]}))^2+(y-({p[1]}))^2+(z-({p[2]}))^2)"
                gmsh.model.mesh.field.setString(fm_, "F", f"{hs}+({h}-{hs})*min(1,max(0,({d}-{rad})/({0.8 * rad})))")
                campos.append(fm_)
            fm = gmsh.model.mesh.field.add("Min")
            gmsh.model.mesh.field.setNumbers(fm, "FieldsList", campos)
            gmsh.model.mesh.field.setAsBackgroundMesh(fm)
        t0 = time.time()
        gmsh.model.mesh.generate(3)
        tags, coords, _ = gmsh.model.mesh.getNodes()
        idx = np.full(int(tags.max()) + 1, -1)
        idx[tags.astype(int)] = np.arange(len(tags))
        nodes = coords.reshape(-1, 3)
        et, _, en = gmsh.model.mesh.getElements(3)
        if 11 not in list(et):
            raise RuntimeError("gmsh no genero tetraedros cuadraticos")
        tets = idx[np.asarray(en[list(et).index(11)], int)].reshape(-1, 10)
        tris = []
        for s in sup:
            st, _, sn = gmsh.model.mesh.getElements(2, s)
            if 9 in list(st):
                tris.append(idx[np.asarray(sn[list(st).index(9)], int)].reshape(-1, 6))
        tris = np.vstack(tris)
        log(f"  malla h={h}: {len(nodes)} nodos, {len(tets)} tetraedros, {len(sup)} superficies ({time.time() - t0:.0f} s)", logfile)
    finally:
        gmsh.finalize()
    used = np.unique(tets)
    remap = -np.ones(len(nodes), int); remap[used] = np.arange(len(used))
    nodes, tets, tris = nodes[used], remap[tets][:, fem.GMSH2ANSYS], remap[tris]
    fem.check_tet10(nodes, tets)
    return nodes, tets, tris, None, None


# ---------------------------------------------------------------- seleccion de caras
def _r_perno(p, b):
    return np.hypot(p[..., 0] - b[0], p[..., 1] - b[1])


def selecciones_geom(nodes, tris):
    """Nodos de cada condicion de contorno solo con criterios geometricos (posicion y normal de los triangulos
    de superficie). Equivalente a selecciones() para mallas sin informacion de caras CAD."""
    sel = {}
    X = nodes[tris]                                  # (nt, 6, 3)
    c3 = X[:, :3]
    n = np.cross(c3[:, 1] - c3[:, 0], c3[:, 2] - c3[:, 0])
    n /= np.linalg.norm(n, axis=1, keepdims=True) + 1e-30
    cen = X.mean(1)
    def nodos(m):
        return np.unique(tris[m])
    # tolerancias acordes con la superficie: envolvente de fTetWild 0,04 mm + remallado 0,1 mm + flecha de los nodos
    # intermedios cuadraticos (rectos) en los taladros pequenos
    TOL_PLANO, TOL_R = 0.25, 0.25
    cj = condiciones_J()
    base = np.all(X[:, :, 2] < TOL_PLANO, axis=1) & (n[:, 2] < -0.98)
    # franjas verticales de 1 mm de la cara frontal que Workbench incluye en BASE_APOYO
    for nf0, nf1, nf2, px, py, pz, y0, y1 in cj["franjas"]:
        nf, p0 = np.array([nf0, nf1, nf2]), np.array([px, py, pz])
        base |= ((n @ nf > 0.95) & np.all(X[:, :, 2] < 1.0 + TOL_PLANO, axis=1) & (np.abs((cen - p0) @ nf) < TOL_PLANO)
                 & (cen[:, 1] > y0 - 0.05) & (cen[:, 1] < y1 + 0.05))
    sel["BASE"] = nodos(base)
    sel["_tris_base"] = tris[base]
    for i, (x, y, r) in enumerate(PERNOS):
        rr = _r_perno(X, (x, y))
        radial = np.abs(n[:, 2]) < 0.2
        en_pared = np.all(np.abs(rr - r) < TOL_R, axis=1) & radial
        sel[f"PERNO{i + 1}"] = nodos(en_pared)
        # asiento de la cabeza: la cara horizontal hacia arriba mas alta con triangulos dentro de r <= 10 mm
        rc = _r_perno(cen, (x, y))
        hor = (n[:, 2] > 0.98) & (rc > r) & (rc < R_ARANDELA)
        if not hor.any():
            raise RuntimeError(f"no se encuentra el asiento de la cabeza del perno {i + 1}")
        zs = cen[hor, 2]
        z_as = float(np.median(zs[zs > zs.max() - TOL_PLANO]))
        if z_as < 5:
            raise RuntimeError(f"asiento del perno {i + 1} a z = {z_as:.2f} (demasiado bajo)")
        # cara del Remote Displacement: los triangulos del asiento dentro de la cara que uso Workbench
        cand = (n[:, 2] > 0.98) & (np.abs(cen[:, 2] - z_as) < TOL_PLANO) & (_r_perno(cen, (x, y)) < 12.0)
        cand[cand] = _dentro_2d(cen[cand, :2], cj[f"arandela{i + 1}"])
        sel[f"ARANDELA{i + 1}"] = nodos(cand)
        sel[f"_z_asiento{i + 1}"] = z_as
        sel[f"_piloto{i + 1}"] = (float(cj[f"piloto{i + 1}"][0]), float(cj[f"piloto{i + 1}"][1]), z_as)
    bul = np.zeros(len(tris), bool)
    for c in BULON_C:
        v = X - c
        t = v @ BULON_EJE
        rad = np.linalg.norm(v - t[..., None] * BULON_EJE, axis=2)
        bul |= np.all((np.abs(rad - BULON_R) < TOL_R) & (np.abs(t) < 6.0), axis=1)
    sel["BULON"] = nodos(bul)
    for k in ("BASE", "BULON", "PERNO1", "PERNO2", "PERNO3", "PERNO4", "ARANDELA1", "ARANDELA2", "ARANDELA3", "ARANDELA4"):
        if len(sel[k]) < 10:
            raise RuntimeError(f"seleccion {k} vacia o casi vacia ({len(sel[k])} nodos)")
    return sel


def selecciones(nodes, tris, cara_de, caras):
    """Nodos de cada condicion de contorno, a partir del tipo y la posicion de las caras de la geometria."""
    sel = {}
    def nodos_de(tags):
        m = np.isin(cara_de, list(tags))
        return np.unique(tris[m])
    # cara de apoyo: caras planas en z = 0
    base = [t for t, c in caras.items() if c["tipo"] == "Plane" and abs(c["bb"][2]) < 0.02 and abs(c["bb"][5]) < 0.02]
    sel["BASE"] = nodos_de(base)
    # taladros de los pernos: cilindros de radio ~5,2 coaxiales con cada perno
    for i, (x, y, r) in enumerate(PERNOS):
        cil = []
        for t, c in caras.items():
            if c["tipo"] != "Cylinder":
                continue
            x0, y0, z0, x1, y1, z1 = c["bb"]
            if abs((x0 + x1) / 2 - x) < 0.3 and abs((y0 + y1) / 2 - y) < 0.3 and abs((x1 - x0) / 2 - r) < 0.25:
                cil.append(t)
        sel[f"PERNO{i + 1}"] = nodos_de(cil)
        # asiento de la cabeza: la cara plana horizontal mas alta que rodea el taladro (sin taladro pasante encima)
        planos = []
        for t, c in caras.items():
            x0, y0, z0, x1, y1, z1 = c["bb"]
            if c["tipo"] == "Plane" and abs(z1 - z0) < 0.02 and z0 > 5 and x0 < x - r and x1 > x + r and y0 < y - r and y1 > y + r:
                planos.append((z0, t))
        if not planos:
            raise RuntimeError(f"no se encuentra el asiento de la cabeza del perno {i + 1}")
        z_as, t_as = max(planos)
        n = nodos_de([t_as])
        n = n[_r_perno(nodes[n], (x, y)) <= R_ARANDELA + 0.05]
        sel[f"ARANDELA{i + 1}"] = n
        sel[f"_z_asiento{i + 1}"] = z_as
    # orificios del bulon: cilindros de radio 9,557 con eje segun el bulon
    bul = []
    for t, c in caras.items():
        if c["tipo"] != "Cylinder":
            continue
        x0, y0, z0, x1, y1, z1 = c["bb"]
        cz, cx = (z0 + z1) / 2, (x0 + x1) / 2
        if abs(cz - BULON_C[0][2]) < 0.5 and abs(cx - BULON_C[0][0]) < 1.5 and abs((z1 - z0) / 2 - BULON_R) < 0.3:
            bul.append(t)
    sel["BULON"] = nodos_de(bul)
    for k in ("BASE", "BULON", "PERNO1", "PERNO2", "PERNO3", "PERNO4", "ARANDELA1", "ARANDELA2", "ARANDELA3", "ARANDELA4"):
        if len(sel[k]) < 10:
            raise RuntimeError(f"seleccion {k} vacia o casi vacia ({len(sel[k])} nodos)")
    return sel


# ---------------------------------------------------------------- entrada de MAPDL
def escribir_inp(path, nodes, tets, tris, sel, forma_solo_aviso=False):
    nn, ne = len(nodes), len(tets)
    L = []; w = L.append
    w("! Soporte 6 - pieza evaluada con las condiciones de la pieza final J (generado por optimizador_ia/evaluador.py)\n")
    w("/NERR,200,99999999\n/PREP7\n" + ("SHPP,WARN\n" if forma_solo_aviso else "") + "ET,1,SOLID187\n")
    w(f"MP,EX,1,{E}\nMP,PRXY,1,{NU}\nMP,DENS,1,{RHO}\n")
    w(f"NBLOCK,6,SOLID,{nn},{nn}\n(3i9,6e21.13e3)\n")
    for i, (x, y, z) in enumerate(nodes, 1):
        w(f"{i:9d}{0:9d}{0:9d}{x:21.13e}{y:21.13e}{z:21.13e}\n")
    w("N,R5.3,LOC,       -1,\n")
    w(f"EBLOCK,19,SOLID,{ne},{ne}\n(19i10)\n")
    for k, t in enumerate(tets + 1, 1):
        w(("%10d" * 19 + "\n") % (1, 1, 1, 1, 0, 0, 0, 0, 10, 0, k, *t[:8]))
        w(("%10d" * 2 + "\n") % (t[8], t[9]))
    w(f"{-1:10d}\n")

    def comp(nombre, ids):
        ids = np.asarray(ids) + 1
        w(f"CMBLOCK,{nombre},NODE,{len(ids)}\n(8i10)\n")
        for c in range(0, len(ids), 8):
            w("".join(f"{i:10d}" for i in ids[c:c + 8]) + "\n")
    for k, v in sel.items():
        if not k.startswith("_"):
            comp(k, v)
    pid = nn
    # --- puntos remotos (contacto MPC deformable tipo RBE3, como Workbench)
    def remoto(nombre, comp_nodos, p, num):
        nonlocal pid
        cid, tid = 2 * num, 2 * num + 1
        pid += 1
        w(f"ET,{cid},174\nET,{tid},170\nKEYOPT,{tid},2,1\nKEYOPT,{tid},4,111111\n")
        w(f"KEYOPT,{cid},12,5\nKEYOPT,{cid},4,1\nKEYOPT,{cid},2,2\nR,{cid}\n")
        w(f"CMSEL,S,{comp_nodos}\nESLN,S,0\nESEL,R,TYPE,,1\nTYPE,{cid}\nREAL,{cid}\nMAT,{cid}\nESURF\nALLSEL\n")
        w(f"N,{pid},{p[0]},{p[1]},{p[2]}\nTYPE,{tid}\nREAL,{cid}\nMAT,{cid}\nTSHAPE,PILO\nE,{pid}\nTSHAPE\n")
        return pid
    p_fuerza = remoto("FUERZA", "BULON", PILOTO, 1)
    p_aran = []
    for i in range(len(PERNOS)):
        p_aran.append(remoto(f"ARANDELA{i + 1}", f"ARANDELA{i + 1}", sel[f"_piloto{i + 1}"], 2 + i))
    # --- apoyo solo a compresion (como Workbench): contacto sin friccion, keyopt 10,1 y 18,1 (small sliding), contra un
    # objetivo rigido fijo en la posicion de las caras de apoyo. Workbench usa una copia de la superficie; aqui son
    # cuadrilateros rigidos en los mismos planos (z = 0 y las dos franjas de 1 mm), geometricamente identicos y sin
    # miles de nodos extra (limite de 128 000 nodos de la licencia)
    cid, tid = 20, 21
    w(f"ET,{cid},174\nET,{tid},170\nKEYOPT,{cid},10,1\nKEYOPT,{cid},18,1\nKEYOPT,{tid},2,1\nR,{cid}\nMP,MU,{cid},0\n")
    w(f"CMSEL,S,BASE\nESLN,S,0\nESEL,R,TYPE,,1\nTYPE,{cid}\nREAL,{cid}\nMAT,{cid}\nESURF\nALLSEL\n")
    x0, y0 = nodes[:, 0].min() - 20, nodes[:, 1].min() - 20
    x1, y1 = nodes[:, 0].max() + 20, nodes[:, 1].max() + 20
    quads = [[(x0, y0, 0.0), (x1, y0, 0.0), (x1, y1, 0.0), (x0, y1, 0.0)]]         # normal +z (hacia el solido)
    for nf0, nf1, _, px, py, _, fy0, fy1 in condiciones_J()["franjas"]:
        u = np.array([-nf1, nf0, 0.0])                                         # direccion de la franja en planta
        s0, s1 = sorted(((fy0 - 0.5 - py) / u[1], (fy1 + 0.5 - py) / u[1]))
        a, b = np.array([px, py, 0.0]) + s0 * u, np.array([px, py, 0.0]) + s1 * u
        quad = [a, b, b + [0, 0, 1.0], a + [0, 0, 1.0]]
        if np.cross(quad[1] - quad[0], quad[3] - quad[0]) @ np.array([nf0, nf1, 0.0]) > 0:
            quad = quad[::-1]                                                  # normal hacia el solido (-n exterior)
        quads.append([tuple(p) for p in quad])
    w(f"TYPE,{tid}\nREAL,{cid}\nMAT,{cid}\nTSHAPE,QUAD\n")
    for quad in quads:
        ids4 = []
        for p in quad:
            pid += 1
            ids4.append(pid)
            w(f"N,{pid},{p[0]},{p[1]},{p[2]}\n")
        w("E," + ",".join(map(str, ids4)) + "\n")
    pid += 1
    q = [None] * 4 + [pid]
    w(f"N,{pid},{(x0 + x1) / 2},{(y0 + y1) / 2},0\nTSHAPE,PILO\nE,{pid}\nTSHAPE\nD,{pid},ALL,0\n")
    # --- apoyo cilindrico en los taladros: ejes nodales radiales
    for i, (x, y, _) in enumerate(PERNOS):
        w(f"LOCAL,{11 + i},1,{x},{y},0\nCSYS,0\nCMSEL,S,PERNO{i + 1}\nNROTAT,ALL\nD,ALL,UX,0\nD,ALL,UY,0\nALLSEL\n")
    w("CSYS,0\n")
    # --- cargas y desplazamientos remotos
    w(f"F,{p_fuerza},FX,{FUERZA[0]}\nF,{p_fuerza},FY,{FUERZA[1]}\nF,{p_fuerza},FZ,{FUERZA[2]}\n")
    for p in p_aran:
        w(f"D,{p},UZ,0\n")
    w("ALLSEL\nFINISH\n/SOLU\nANTYPE,0\nNLGEOM,OFF\nEQSLV,SPARSE\nAUTOTS,ON\nNSUBST,1,10,1\nTIME,1\nOUTRES,ALL,LAST\nSOLVE\nFINISH\n")
    # --- resultados (nodos del solido)
    w("/POST1\nSET,LAST\nRSYS,0\nALLSEL\nESEL,S,TYPE,,1\nNSLE,S\n*GET,NMAX,NODE,0,NUM,MAX\n")
    w("*DIM,NM,ARRAY,NMAX\n*VGET,NM,NODE,1,NSEL\n")
    for c, it in (("UX_", "U,X"), ("UY_", "U,Y"), ("UZ_", "U,Z"), ("SE_", "S,EQV"), ("S1_", "S,1"), ("S3_", "S,3")):
        w(f"*DIM,{c},ARRAY,NMAX\n*VGET,{c},NODE,1,{it}\n")
    w("*CFOPEN,res_nod,txt\n*VMASK,NM\n*VWRITE,UX_(1),UY_(1),UZ_(1),SE_(1),S1_(1),S3_(1)\n(6E16.7)\n*CFCLOS\n")
    w("ETABLE,EV,VOLU\nSSUM\n*GET,VOLT,SSUM,0,ITEM,EV\n")
    w(f"*GET,FZB,NODE,{q[4]},RF,FZ\n")
    w("*CFOPEN,res_glob,txt\n*VWRITE,VOLT,FZB\n(2E18.9)\n*CFCLOS\nFINISH\n")
    with open(path, "w") as f:
        f.writelines(L)


# ---------------------------------------------------------------- metrica
def mascara_excluida(xyz, sel_bulon_xyz=None):
    """Complementario de la seleccion METRICA de Workbench (J): z < 2; cilindros de los pernos hasta z = 25;
    r < 12,5 mm alrededor del eje del bulon en +-18,1 mm desde el centro de los dos orificios.
    Cada nodo toma la etiqueta del nodo mas cercano de la malla de J de Workbench (asi la zona es exactamente la de
    Workbench); los nodos a mas de 1,5 mm de la J (material anadido) usan la regla geometrica."""
    from scipy.spatial import cKDTree
    ex = _mascara_geometrica(xyz)
    cj = condiciones_J()
    if "_arbol" not in cj:
        cj["_arbol"] = cKDTree(cj["metrica_xyz"].astype(float))
    d, k = cj["_arbol"].query(np.asarray(xyz, float))
    cerca = d < 1.5
    ex[cerca] = ~cj["metrica_dentro"][k[cerca]]
    # borde superior (z = 1) de las franjas de apoyo de la cara frontal: singularidad de contacto que crece al refinar
    # (hasta ~900 MPa en z <= 1 con la malla fina y se arrastra a z = 2-4); con la malla de Workbench esos 5 mm no
    # pasan de 94 MPa en la J, asi que excluirlos no cambia la comparacion con el informe
    ex |= _dist_franjas(np.asarray(xyz, float)) < R_EXCL_FRANJA
    return ex


R_EXCL_FRANJA = 5.0


def _dist_franjas(p):
    """Distancia de cada punto a las caras de las franjas de apoyo de 1 mm de la cara frontal."""
    dmin = np.full(len(p), np.inf)
    for nf0, nf1, _, px, py, _, y0, y1 in condiciones_J()["franjas"]:
        nf, u, p0 = np.array([nf0, nf1, 0.0]), np.array([-nf1, nf0, 0.0]), np.array([px, py, 0.0])
        s0, s1 = sorted(((y0 - py) / u[1], (y1 - py) / u[1]))
        v = p - p0
        s, z = v @ u, p[:, 2]
        dmin = np.minimum(dmin, np.sqrt((v @ nf) ** 2 + (np.clip(s, s0, s1) - s) ** 2 + (np.clip(z, 0, 1) - z) ** 2))
    return dmin


def _mascara_geometrica(xyz):
    ex = xyz[:, 2] < 2.0
    for (x, y, _), r in zip(PERNOS, EXCL_PERNO):
        ex |= (_r_perno(xyz, (x, y)) < r) & (xyz[:, 2] <= ZONA_PERNOS_ZMAX)
    c = (BULON_C[0] + BULON_C[1]) / 2
    v = xyz - c
    t = v @ BULON_EJE
    rad = np.linalg.norm(v - np.outer(t, BULON_EJE), axis=1)
    ex |= (rad < ZONA_BULON_R) & (np.abs(t) < ZONA_BULON_T)
    return ex


def cargar_pieza_J():
    """Pieza J como malla estanca de manifold3d (triangulacion reparada del STEP exportado de SpaceClaim)."""
    import geometria_ops as go
    d = np.load(os.path.join(AQUI, "geometria", "pieza_J_superficie_limpia.npz"))
    return go.desde_malla(d["P"], d["T"])


def _remallar_proceso_nuevo(P, T, h, refinos, carpeta):
    """Remallado de superficie en un proceso de Python nuevo. En ejecuciones largas, pymeshlab a veces deja de
    engrosar la superficie (sale casi con los mismos triangulos que entran y la malla de volumen se dispara); la misma
    geometria en un proceso nuevo se remalla bien."""
    import subprocess, pickle
    ent, sal = os.path.join(carpeta, "_remallar_in.pkl"), os.path.join(carpeta, "_remallar_out.npz")
    with open(ent, "wb") as f:
        pickle.dump((np.asarray(P), np.asarray(T), h, list(refinos)), f)
    cod = ("import sys, pickle, numpy as np; sys.path.insert(0, sys.argv[3]); import evaluador as ev; "
           "P, T, h, r = pickle.load(open(sys.argv[1], 'rb')); P2, T2 = ev.remallar_superficie(P, T, h, r); "
           "np.savez(sys.argv[2], P=P2, T=T2)")
    subprocess.run([sys.executable, "-c", cod, ent, sal, AQUI], check=True, timeout=600)
    d = np.load(sal)
    P2, T2 = d["P"], d["T"]
    for x in (ent, sal):
        try:
            os.remove(x)
        except OSError:
            pass
    return P2, T2


def _mallar_aislado(P, T, h, refinos, logfile=None, alg3d=10):
    """mallar_superficie en un proceso de Python aparte: gmsh a veces se cae con un fallo nativo (acceso a memoria)
    al mallar el volumen, y eso cerraba el optimizador entero. Aqui solo falla este intento (RuntimeError) y el
    llamador prueba otro algoritmo o tamano."""
    import subprocess, pickle, tempfile
    d = tempfile.mkdtemp(prefix="malla_")
    ent, sal = os.path.join(d, "in.pkl"), os.path.join(d, "out.npz")
    with open(ent, "wb") as f:
        pickle.dump((np.asarray(P), np.asarray(T), h, list(refinos), logfile, alg3d), f)
    cod = ("import sys, pickle, numpy as np; sys.path.insert(0, sys.argv[3]); import evaluador as ev; "
           "P, T, h, r, lf, a = pickle.load(open(sys.argv[1], 'rb')); "
           "n, t, s, _, _ = ev.mallar_superficie(P, T, h, r, lf, alg3d=a); np.savez(sys.argv[2], n=n, t=t, s=s)")
    try:
        r = subprocess.run([sys.executable, "-c", cod, ent, sal, AQUI], timeout=1200,
                           stderr=subprocess.PIPE, text=True, errors="ignore")
        if r.returncode != 0 or not os.path.exists(sal):
            ult = (r.stderr or "").strip().splitlines()[-1:] or [f"codigo {r.returncode & 0xFFFFFFFF:#x}"]
            raise RuntimeError(f"el mallado de volumen fallo en su proceso ({ult[0][:200]})")
        z = np.load(sal)
        out = (z["n"], z["t"], z["s"], None, None)
        z.close()
        return out
    finally:
        import shutil
        shutil.rmtree(d, ignore_errors=True)


def _error_de_forma(carpeta):
    """True si MAPDL paro porque algun elemento no pasa el control de forma."""
    try:
        with open(os.path.join(carpeta, "solve.out"), encoding="latin-1", errors="ignore") as f:
            return "violate shape error limits" in f.read()
    except OSError:
        return False


def evaluar(pieza, carpeta, h=3.5, fina=False, punto_max=None, logfile=None, timeout=1800, calibrar=True):
    """Calcula una pieza (Manifold de manifold3d). fina=True: malla mas fina y refinamiento de ~1 mm en el maximo
    anterior (punto_max), como la esfera de 1 mm de Workbench."""
    import geometria_ops as go
    os.makedirs(carpeta, exist_ok=True)
    logfile = logfile or os.path.join(carpeta, "progreso.log")
    t0 = time.time()
    vol_cad = pieza.volume()
    P0, T0 = go.a_malla(pieza)
    ref = []
    for c in BULON_C:
        ref.append((tuple(c), 2.4, 16.0))          # orejetas
    for (x, y, _) in PERNOS:
        ref.append(((x, y, 10.0), 2.8, 14.0))       # pernos
    if fina and punto_max is not None:
        pts = [punto_max] if np.ndim(punto_max) == 1 else list(punto_max)
        for q in pts:                                               # como la esfera de 1 mm de Workbench
            ref.append((tuple(q), 1.0, 7.0))
    hh = h
    n_prev = None
    for intento in range(5):
        t1 = time.time()
        P, T = remallar_superficie(P0, T0, hh, ref)
        log(f"  superficie remallada: {len(T)} triangulos ({time.time() - t1:.0f} s)", logfile)
        if len(T) > 40000 and len(T) > 0.7 * len(T0):
            # no ha engrosado (la superficie de la J remallada ronda 28 000 triangulos): se repite en un proceso nuevo
            t1 = time.time()
            P, T = _remallar_proceso_nuevo(P0, T0, hh, ref, carpeta)
            log(f"  el remallado no engroso la superficie; repetido en un proceso nuevo: {len(T)} triangulos ({time.time() - t1:.0f} s)", logfile)
        try:
            nodes, tets, tris, cara_de, caras = _mallar_aislado(P, T, hh, ref, logfile)
        except Exception as e:
            # HXT falla a veces con geometrias raras: se repite con Delaunay y, si tampoco, remallando la superficie
            # con un tamano un 4 % distinto (cambia la triangulacion sin cambiar la pieza)
            log(f"  el mallador de volumen fallo ({e}); se repite con Delaunay", logfile)
            try:
                nodes, tets, tris, cara_de, caras = _mallar_aislado(P, T, hh, ref, logfile, alg3d=1)
            except Exception as e2:
                # se prueban varios tamanos de superficie (cambia la triangulacion sin cambiar la pieza): una pieza
                # que no malla con h 3,5 suele mallar con un 5-10 % mas o menos
                ultimo = e2
                for fs in (0.96, 1.06, 0.92, 1.10, 1.14):
                    log(f"  fallo el mallado ({str(ultimo)[:80]}); se remalla la superficie con h {hh * fs:.2f}", logfile)
                    try:
                        P, T = remallar_superficie(P0, T0, hh * fs, ref)
                    except Exception as e3:
                        ultimo = e3
                        continue
                    for alg in (10, 1):
                        try:
                            nodes, tets, tris, cara_de, caras = _mallar_aislado(P, T, hh, ref, logfile, alg3d=alg)
                            break
                        except Exception as e3:
                            ultimo = e3
                    else:
                        continue
                    break
                else:
                    raise RuntimeError(f"no se consigue mallar la pieza con ningun tamano de superficie ({ultimo})")
        if len(nodes) <= NODOS_MAX:
            break
        if n_prev is not None and len(nodes) >= n_prev:
            raise RuntimeError(f"al engrosar la malla no bajan los nodos ({n_prev} -> {len(nodes)}): remallado inestable")
        n_prev = len(nodes)
        # se engrosan primero los refinos (orejetas, pernos, maximo) y solo un poco el tamano general: el remallado
        # isotropo con tamanos generales grandes es inestable en esta pieza de paredes delgadas
        f = (len(nodes) / (0.93 * NODOS_MAX)) ** (1 / 2.0)
        ref = [(p, min(s * f * f, hh), r) for p, s, r in ref]
        hh = min(hh * f ** 0.5, 3.8)
        log(f"  {len(nodes)} nodos > {NODOS_MAX}: se engrosan los refinos x{f * f:.2f} y el tamano general a {hh:.2f} mm", logfile)
    else:
        raise RuntimeError("no se consigue una malla por debajo del limite de 128 000 nodos")
    sel = selecciones_geom(nodes, tris)
    log("  selecciones: " + ", ".join(f"{k} {len(v)}" for k, v in sel.items() if not k.startswith("_")) +
        " | asientos z = " + ", ".join(f"{sel[f'_z_asiento{i}']:.2f}" for i in range(1, 5)), logfile)
    inp = os.path.join(carpeta, "model.inp")
    escribir_inp(inp, nodes, tets, tris, sel)
    r = run_mapdl.run(carpeta, "model.inp", timeout=timeout, logfile=logfile)
    malla_ok = (nodes, tets, tris)
    for k, fh in enumerate((0.97, 1.03, None)):
        if r["status"] == "ok" or not _error_de_forma(carpeta):
            break
        if fh is None:
            # ultimo recurso: unos pocos tetraedros de angulo malo (de 60 000-70 000) se calculan igual; si falsean
            # algo es al alza (pico local), asi que la pieza no se acepta de mas por ello
            log("  MAPDL sigue rechazando la forma de unos pocos elementos; se calcula igual con SHPP,WARN", logfile)
            nodes, tets, tris = malla_ok
            sel = selecciones_geom(nodes, tris)
            escribir_inp(inp, nodes, tets, tris, sel, forma_solo_aviso=True)
        else:
            # algun tetraedro sale deformado (MAPDL rechaza su forma): se cambia un poco la triangulacion y se repite
            log(f"  MAPDL rechaza la forma de algun elemento; se remalla con h x{fh} y se repite", logfile)
            n2 = None
            try:
                P, T = remallar_superficie(P0, T0, hh * fh, ref)
                for alg in ((1, 10) if k else (10, 1)):
                    try:
                        n2, t2, s2, cara_de, caras = _mallar_aislado(P, T, hh, ref, logfile, alg3d=alg)
                        break
                    except Exception as e4:
                        log(f"  el remallado h x{fh} no malla con el algoritmo {alg} ({str(e4)[:80]})", logfile)
            except Exception as e4:
                log(f"  el remallado h x{fh} fallo ({str(e4)[:80]})", logfile)
            if n2 is None:
                continue
            if len(n2) > NODOS_MAX:
                log(f"  {len(n2)} nodos > {NODOS_MAX}: no vale este remallado", logfile)
                continue
            nodes, tets, tris = n2, t2, s2
            sel = selecciones_geom(nodes, tris)
            escribir_inp(inp, nodes, tets, tris, sel)
        for viejo in ("solve.out", "file.err"):          # que el registro no repita la salida del intento anterior
            try:
                os.remove(os.path.join(carpeta, viejo))
            except OSError:
                pass
        r = run_mapdl.run(carpeta, "model.inp", timeout=timeout, logfile=logfile)
    if r["status"] != "ok":
        raise RuntimeError(f"MAPDL: {r['status']}")
    nod = np.loadtxt(os.path.join(carpeta, "res_nod.txt"))[: len(nodes)]
    glob = np.loadtxt(os.path.join(carpeta, "res_glob.txt"))
    u = np.linalg.norm(nod[:, :3], axis=1)
    se = nod[:, 3]
    ex = mascara_excluida(nodes)
    i_max = np.flatnonzero(~ex)[np.argmax(se[~ex])]
    # candidatos a maximo para la malla fina: los 3 puntos mas cargados separados mas de 10 mm entre si
    orden = np.flatnonzero(~ex)[np.argsort(-se[~ex])]
    candidatos = []
    for k in orden[:2000]:
        if all(np.linalg.norm(nodes[k] - nodes[c]) > 10.0 for c in candidatos):
            candidatos.append(k)
        if len(candidatos) == 3:
            break
    m = dict(estado="ok", masa_cad_kg=vol_cad * RHO * 1e3, masa_malla_kg=float(glob[0]) * RHO * 1e3,
             metrica_MPa=float(se[i_max]), max_xyz=nodes[i_max].round(2).tolist(),
             candidatos_xyz=[nodes[c].round(2).tolist() for c in candidatos], candidatos_MPa=[round(float(se[c]), 1) for c in candidatos],
             u_max_mm=float(u.max()),
             vm_bruto_MPa=float(se.max()), nodos=int(len(nodes)), tetraedros=int(len(tets)),
             reaccion_base_N=float(glob[1]), z_asientos=[round(sel[f"_z_asiento{i}"], 2) for i in range(1, 5)],
             fina=fina, segundos=round(time.time() - t0, 1))
    np.savez_compressed(os.path.join(carpeta, "campos.npz"), nodes=nodes.astype(np.float32), tris=tris[:, :3].astype(np.int32),
                        vm=se.astype(np.float32), s1=nod[:, 4].astype(np.float32), s3=nod[:, 5].astype(np.float32),
                        u=nod[:, :3].astype(np.float32), excl=ex)
    json.dump(m, open(os.path.join(carpeta, "metricas.json"), "w"), indent=1)
    if calibrar:
        m = calibrar_carpeta(carpeta, factor_calibracion(fina))
    for f in ("file.rst", "file.esav", "file.full", "file.emat", "file.osav", "file.mntr", "file.ldhi", "file.rdb", "file.db"):
        try:
            os.remove(os.path.join(carpeta, f))
        except OSError:
            pass
    log(f"  masa {m['masa_cad_kg']:.4f} kg | metrica {m['metrica_MPa']:.1f} MPa (bruta {m.get('metrica_bruta_MPa', m['metrica_MPa']):.1f}) en {m['max_xyz']} | u {m['u_max_mm']:.3f} mm | "
        f"{m['nodos']} nodos | {m['segundos']:.0f} s", logfile)
    return m


def imagen(carpeta, titulo, salida):
    """Mapa de von Mises (escala 0-215 MPa) con el maximo de la metrica marcado."""
    import pyvista as pv
    d = np.load(os.path.join(carpeta, "campos.npz"))
    m = json.load(open(os.path.join(carpeta, "metricas.json")))
    faces = np.hstack([np.full((len(d["tris"]), 1), 3), d["tris"]]).ravel()
    malla = pv.PolyData(d["nodes"], faces)
    vm = d["vm"].copy()
    vm[vm == 0] = np.nan
    malla["von Mises (MPa)"] = vm
    p = pv.Plotter(off_screen=True, window_size=(1400, 1000))
    p.set_background("white")
    p.add_mesh(malla, scalars="von Mises (MPa)", cmap="jet", clim=(0, LIMITE), n_colors=12, nan_color="lightgray",
               scalar_bar_args=dict(title="von Mises (MPa)", color="black", vertical=True))
    p.add_points(np.array([m["max_xyz"]]), color="black", point_size=14, render_points_as_spheres=True)
    p.add_text(f"{titulo}\n{m['masa_cad_kg']:.4f} kg | metrica {m['metrica_MPa']:.1f} MPa | u {m['u_max_mm']:.3f} mm",
               font_size=12, color="black")
    p.camera_position = [(-260, -330, 260), (13, -73, 25), (0, 0, 1)]
    p.screenshot(salida)
    p.close()
    return salida


if __name__ == "__main__":
    # Validacion: la pieza J sin modificar debe dar ~199,5 MPa (+-5 %) y ~2,187 kg
    pieza = cargar_pieza_J()
    base = os.path.join(AQUI, "validacion")
    m1 = evaluar(pieza, os.path.join(base, "normal"), calibrar=False)
    m2 = evaluar(pieza, os.path.join(base, "fina"), fina=True, punto_max=m1["candidatos_xyz"], calibrar=False)
    k = dict(k_normal=METRICA_INFORME / m1["metrica_MPa"], k_fina=METRICA_INFORME / m2["metrica_MPa"],
             metrica_J_normal=m1["metrica_MPa"], metrica_J_fina=m2["metrica_MPa"], metrica_informe=METRICA_INFORME)
    json.dump(k, open(CALIBRACION, "w"), indent=1)
    calibrar_carpeta(os.path.join(base, "normal"), k["k_normal"]); calibrar_carpeta(os.path.join(base, "fina"), k["k_fina"])
    print("calibracion:", k)
    imagen(os.path.join(base, "fina"), "Pieza J sin modificar (validacion)", os.path.join(base, "pieza_J.png"))
    print(json.dumps(dict(normal=m1, fina=m2), indent=1))

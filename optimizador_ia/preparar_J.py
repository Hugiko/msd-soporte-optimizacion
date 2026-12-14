"""Prepara la pieza J como malla de superficie estanca y limpia (geometria/pieza_J_superficie_limpia.npz).

Por que: el STEP que exporta SpaceClaim (geometria/pieza_J.step) tiene caras B-rep defectuosas (la cara 93, un
redondeo B-spline junto al perno trasero 4, con una arista de longitud cero que se solapa con sus vecinas). Con ella
fallan gmsh, Netgen y las booleanas de OpenCascade, y las reparaciones de OpenCascade y de SpaceClaim no la arreglan.
Cadena: triangulacion de OpenCascade -> cierre de los 2 agujeros (pymeshlab) -> fTetWild (garantiza una superficie sin
autointersecciones, envolvente 0,04 mm) -> comprobaciones -> npz.
"""
import os, sys, time
import numpy as np

AQUI = os.path.dirname(os.path.abspath(__file__))
GEO = os.path.join(AQUI, "geometria")
CACHE = os.path.join(AQUI, "tmp", "J_tetwild_superficie.npz")


def paso(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def main():
    import pymeshlab, manifold3d as mf
    sys.path.insert(0, AQUI)
    import geometria_ops as go
    if os.path.exists(CACHE):
        paso(f"Se reutiliza la superficie de fTetWild ya calculada ({os.path.basename(CACHE)})")
        d = np.load(CACHE); P, T = d["P"], d["T"]
    else:
        import cadquery as cq, pyvista as pv, pytetwild
        paso("Leyendo el STEP de SpaceClaim y triangulando")
        s = cq.importers.importStep(os.path.join(GEO, "pieza_J.step")).val()
        v, t = s.tessellate(0.01, 0.1)
        P = np.array([[q.x, q.y, q.z] for q in v]); T = np.array(t)
        sup = pv.PolyData(P, np.hstack([np.full((len(T), 1), 3), T]).ravel()).clean(tolerance=1e-4, absolute=True)
        ms = pymeshlab.MeshSet(); ms.add_mesh(pymeshlab.Mesh(sup.points, sup.faces.reshape(-1, 4)[:, 1:]))
        paso(f"Triangulacion: {ms.current_mesh().face_number()} triangulos; agujeros: {ms.get_topological_measures().get('number_holes')}")
        ms.meshing_remove_duplicate_vertices(); ms.meshing_remove_duplicate_faces(); ms.meshing_remove_null_faces()
        ms.meshing_close_holes(maxholesize=1000, selfintersection=False)
        m = ms.current_mesh()
        paso("fTetWild (unos 25 minutos): reconstruye una superficie sin autointersecciones")
        g = pytetwild.tetrahedralize_pv(pv.PolyData(m.vertex_matrix(), np.hstack([np.full((m.face_number(), 1), 3), m.face_matrix()]).ravel()),
                                        edge_length_abs=3.0, epsilon=2e-4)
        sup = g.extract_surface().triangulate()
        P, T = sup.points, sup.faces.reshape(-1, 4)[:, 1:]
        np.savez_compressed(CACHE, P=P, T=T)
    # fTetWild deja un hueco interior espurio en la zona de la cara 93 (en la pieza real es macizo): se rellena
    # quedandose solo con la superficie exterior
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    i = np.concatenate([T[:, 0], T[:, 1], T[:, 2]]); j = np.concatenate([T[:, 1], T[:, 2], T[:, 0]])
    n, lab = connected_components(coo_matrix((np.ones(len(i)), (i, j)), shape=(len(P), len(P))), directed=False)
    if n > 1:
        tam = np.bincount(lab[T[:, 0]], minlength=n)
        k = int(np.argmax(tam))
        v_antes = go.desde_malla(P, T).volume()
        T = T[lab[T[:, 0]] == k]
        usados = np.unique(T); remap = -np.ones(len(P), int); remap[usados] = np.arange(len(usados))
        P, T = P[usados], remap[T]
        paso(f"Se elimina un hueco interior espurio ({n - 1} superficie(s) interior(es)): "
             f"{go.desde_malla(P, T).volume() - v_antes:+.1f} mm3")
    ms = pymeshlab.MeshSet(); ms.add_mesh(pymeshlab.Mesh(np.asarray(P, float), np.asarray(T, np.int32)))
    ms.compute_selection_by_self_intersections_per_face()
    n_auto = ms.current_mesh().selected_face_number()
    tm = ms.get_topological_measures()
    M = go.desde_malla(P, T)
    paso(f"Comprobaciones: autointersecciones {n_auto}, bordes libres {tm.get('boundary_edges')}, "
         f"superficies {go.n_superficies(M)}, masa {go.masa_kg(M):.4f} kg (Workbench: 2,1868 kg)")
    bb = M.bounding_box()
    paso(f"Caja envolvente: X {bb[0]:.2f}..{bb[3]:.2f}  Y {bb[1]:.2f}..{bb[4]:.2f}  Z {bb[2]:.2f}..{bb[5]:.2f}")
    if tm.get("boundary_edges") or go.n_superficies(M) != 1:
        raise SystemExit("La superficie no queda limpia: no se guarda")
    Pm, Tm = go.a_malla(M)
    # prueba de verdad: remallado de la superficie y malla de volumen con gmsh (malla gruesa, rapida)
    import evaluador as ev
    paso("Prueba de mallado del volumen con el tamano del evaluador (remallado de superficie + gmsh)")
    ref = [(tuple(c), 2.2, 16.0) for c in ev.BULON_C] + [((x, y, 10.0), 2.6, 14.0) for x, y, _ in ev.PERNOS]
    P2, T2 = ev.remallar_superficie(Pm, Tm, 3.5, ref)
    paso(f"Superficie remallada: {len(T2)} triangulos")
    nodes, tets, *_ = ev.mallar_superficie(P2, T2, 3.5, ref)
    paso(f"Malla de prueba correcta: {len(nodes)} nodos, {len(tets)} tetraedros")
    np.savez_compressed(os.path.join(GEO, "pieza_J_superficie_limpia.npz"), P=Pm, T=Tm)
    paso("Guardada geometria/pieza_J_superficie_limpia.npz")


if __name__ == "__main__":
    main()

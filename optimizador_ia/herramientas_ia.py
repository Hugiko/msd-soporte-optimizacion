"""Herramientas que la IA puede usar MIENTRAS piensa su propuesta (tool calling de Ollama).

La IA no ve la geometria: con estas funciones la "toca" como un ingeniero con el CAD abierto.
  - medir_material(punto, direccion): tramos de material a lo largo de una recta (espesores reales);
  - tension_en(punto, radio): tension de von Mises del ultimo calculo alrededor de un punto;
  - probar_cambio(operacion): aplica y valida un cambio sin calcular con MAPDL (cumple o no, gramos que quita,
    tension del material que quitaria o de la zona donde se anade).
Todo es lectura o simulacion en memoria: nada de lo que haga aqui la IA modifica la pieza.
"""
import json
import numpy as np

import evaluador as ev
import geometria_ops as go

DEFINICIONES = [
    {"type": "function", "function": {
        "name": "medir_material",
        "description": "Mide donde hay material a lo largo de una recta que pasa por 'punto' con direccion 'direccion'. "
                       "Devuelve cada tramo de material (desde, hasta, espesor en mm). Sirve para saber el espesor de una "
                       "placa o nervio y donde empieza y acaba antes de colocar un hueco.",
        "parameters": {"type": "object", "properties": {
            "punto": {"type": "array", "items": {"type": "number"}, "description": "[x, y, z] en mm"},
            "direccion": {"type": "array", "items": {"type": "number"}, "description": "[dx, dy, dz], por ejemplo [1,0,0]"}},
            "required": ["punto", "direccion"]}}},
    {"type": "function", "function": {
        "name": "tension_en",
        "description": "Tension de von Mises (MPa) del ultimo calculo en el material a menos de 'radio' mm de 'punto': "
                       "media, maximo y numero de nodos. Si no hay material cerca lo dice.",
        "parameters": {"type": "object", "properties": {
            "punto": {"type": "array", "items": {"type": "number"}, "description": "[x, y, z] en mm"},
            "radio": {"type": "number", "description": "radio en mm (por defecto 6)"}},
            "required": ["punto"]}}},
    {"type": "function", "function": {
        "name": "probar_cambio",
        "description": "Prueba UNA operacion del lenguaje geometrico sobre la pieza actual sin calcular con Ansys: dice si "
                       "cumple todas las restricciones (y si no, por que), cuantos gramos quita o anade y a que tension "
                       "trabajaba el material que quitaria. Usala antes de proponer: solo propon cambios que hayan salido VALIDOS.",
        "parameters": {"type": "object", "properties": {
            "operacion": {"type": "object", "description": "una operacion con el mismo formato que en la respuesta final "
                                                          "(tipo, formas / cerca_de, distancia); sin zona ni porque"}},
            "required": ["operacion"]}}},
]


class Herramientas:
    def __init__(self, solido, ref, carpeta_calculo):
        self.solido, self.ref = solido, ref
        d = np.load(f"{carpeta_calculo}/campos.npz")
        self.X, self.vm = d["nodes"].astype(float), d["vm"].astype(float)
        self.esq = self.vm > 0
        import vtk
        self._obb = vtk.vtkOBBTree(); self._obb.SetDataSet(go.a_polydata(solido)); self._obb.BuildLocator()
        self.usos = 0
        self.revisiones = 0
        self.reparaciones = 0
        self.forzar_json = False
        self.cache, self.repetidas = {}, 0

    # ------------------------------------------------------------------ herramientas
    def medir_material(self, punto, direccion):
        import vtk
        p = np.asarray(punto, float).reshape(3)
        e = np.asarray(direccion, float).reshape(3)
        if np.linalg.norm(e) < 1e-9:
            return "direccion nula"
        e = e / np.linalg.norm(e)
        a, b = p - 400 * e, p + 400 * e                    # la recta empieza y acaba fuera de la pieza
        pts = vtk.vtkPoints()
        self._obb.IntersectWithLine(tuple(a), tuple(b), pts, None)
        t = sorted({round(float(np.dot(np.array(pts.GetPoint(i)) - p, e)), 3) for i in range(pts.GetNumberOfPoints())})
        if len(t) < 2:
            return f"la recta por {np.round(p, 1).tolist()} segun {np.round(e, 2).tolist()} no atraviesa material"
        tramos = []
        for k in range(0, len(t) - 1, 2):                  # entra-sale-entra-sale...
            t0, t1 = t[k], t[k + 1]
            q0, q1 = p + t0 * e, p + t1 * e
            tramos.append(f"material desde {np.round(q0, 1).tolist()} hasta {np.round(q1, 1).tolist()} ({t1 - t0:.1f} mm)")
        dentro = any(t[k] <= 0 <= t[k + 1] for k in range(0, len(t) - 1, 2))
        return (f"recta por {np.round(p, 1).tolist()} segun {np.round(e, 2).tolist()} "
                f"(el punto esta {'DENTRO' if dentro else 'FUERA'} del material): " + "; ".join(tramos[:8]))

    def tension_en(self, punto, radio=6.0):
        p = np.asarray(punto, float).reshape(3)
        r = float(radio or 6.0)
        m = self.esq & (np.linalg.norm(self.X - p, axis=1) <= r)
        if m.sum() == 0:
            return f"no hay material a menos de {r:.0f} mm de {np.round(p, 1).tolist()}"
        return (f"alrededor de {np.round(p, 1).tolist()} (r {r:.0f} mm): von Mises medio {self.vm[m].mean():.0f} MPa, "
                f"maximo {self.vm[m].max():.0f} MPa ({int(m.sum())} nodos); limite {ev.LIMITE:.0f} MPa")

    def probar_cambio(self, operacion):
        if not isinstance(operacion, dict):
            return "NO VALIDO: 'operacion' tiene que ser un objeto JSON"
        try:
            op2, s2, err, notas = go.ajustar(self.solido, operacion, self.ref)
            if not err:
                err = go.validar(s2, self.ref)      # la pieza entera contra la J, como hara el programa
        except go.OperacionInvalida as e:
            return f"NO VALIDO: {e}"
        except Exception as e:
            return f"NO VALIDO: el modelador geometrico fallo ({type(e).__name__})"
        dm = (s2.volume() - self.solido.volume()) * ev.RHO * 1e6
        quitado = self.esq & (np.asarray(self.solido.winding_number(self.X), int) != 0) & \
            (np.asarray(s2.winding_number(self.X), int) == 0)
        tens = (f"; el material que quitaria trabaja a {self.vm[quitado].mean():.0f} MPa de media (max "
                f"{self.vm[quitado].max():.0f})" if quitado.sum() >= 3 else "")
        try:
            anadido = s2 - self.solido
            if anadido.volume() > 1.0:
                from scipy.spatial import cKDTree
                Pa, _ = go.a_malla(anadido)
                d, _ = cKDTree(Pa).query(self.X, distance_upper_bound=4.0)
                junto = self.esq & np.isfinite(d)
                if junto.sum() >= 3:
                    tens += (f"; el material que anade se apoya en una zona que trabaja a {self.vm[junto].mean():.0f} MPa de "
                             f"media (max {self.vm[junto].max():.0f}): reforzar sirve donde la tension es alta")
        except Exception:
            pass
        aj = (" [" + "; ".join(notas) + "; usa esta forma ajustada: " +
              json.dumps({c: v for c, v in op2.items()}, ensure_ascii=False) + "]") if notas else ""
        if err:
            return f"NO VALIDO ({dm:+.1f} g): " + "; ".join(err) + aj
        if abs(dm) < 0.1:
            return (f"VALIDO PERO SIN EFECTO ({dm:+.2f} g): la forma apenas toca material, queda casi toda fuera de la "
                    f"pieza. Muevela con medir_material hasta donde hay material.{aj}")
        return f"VALIDO: {dm:+.1f} g{tens}{aj}"

    # ------------------------------------------------------------------ despacho
    def ejecutar(self, nombre, args):
        self.usos += 1
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except Exception:
                return "argumentos no son JSON"
        try:
            if nombre == "medir_material":
                return self.medir_material(args.get("punto"), args.get("direccion"))
            if nombre == "tension_en":
                return self.tension_en(args.get("punto"), args.get("radio", 6.0))
            if nombre == "probar_cambio":
                return self.probar_cambio(args.get("operacion"))
        except Exception as e:
            return f"error en {nombre}: {type(e).__name__}: {e}"
        return f"herramienta desconocida: {nombre}"

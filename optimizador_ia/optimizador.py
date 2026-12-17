"""Optimizador del Soporte 6 guiado por una IA local (Qwen 3 14B en Ollama).

Bucle: la IA recibe el resumen fisico, el estado de la pieza, las zonas que mas y menos trabajan y el historial,
y propone LIBREMENTE las operaciones geometricas que quiera (sin limite de numero) (lenguaje abierto de geometria_ops.py) con su porque (zona y dato, razon fisica y efecto esperado).
El programa las aplica, comprueba las restricciones fijas del encargo, calcula con MAPDL (evaluador.py) y le
devuelve el resultado. Se acepta si la metrica es <= 215 MPa y (la masa baja, o la tension baja mas de 8 MPa y la
masa sube como mucho 2 g por MPa ganado, con un tope de 40 g).

Uso:  python optimizador.py [--iteraciones N] [--sin-mejora N] [--horas H] [--mensaje-app ID] [--prueba]
Para pararlo: crear el fichero optimizador_ia/PARAR (lo hace el bot con !parar) o cerrar la ventana.
"""
import os, sys, json, time, math, re, argparse, datetime, traceback, shutil
import numpy as np
import requests

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(AQUI)
sys.path.insert(0, AQUI)
sys.path.insert(0, os.path.join(RAIZ, "scripts"))
import evaluador as ev            # noqa: E402
import geometria_ops as go        # noqa: E402
import vision                     # noqa: E402
import automatico                 # noqa: E402

MODELO = "qwen3:14b"
OLLAMA = "http://127.0.0.1:11434"
PARAR = os.path.join(AQUI, "PARAR")
ESTADO = os.path.join(AQUI, "estado.json")          # lo lee el bot para !estado
VALIDACION = os.path.join(AQUI, "validacion", "normal", "metricas.json")
RUIDO_MPA = 8.0                                      # ruido de la metrica entre mallas
G_POR_MPA = 2.0                                      # si baja la tension, se acepta que la masa suba hasta 2 g por MPa ganado
MAX_MASA_POR_TENSION_G = 40.0                        # ... con un tope de 40 g por paso
MARGEN_FINA = 10.0                                   # a menos de 10 MPa del limite se confirma con malla fina
MARGEN_AUTO = 12.0                                   # pasos automaticos (ESO, amplificacion) solo con mas margen que esto
ESO_K0 = 3                                           # celdas que quita el primer paso ESO
ESO_K_MAX = 12                                       # ... y como mucho (se dobla tras cada paso aceptado)
ESO_PAUSA = 3                                        # vueltas de IA sin ESO cuando ESO no encuentra nada o falla el calculo
AMPL_MAX = 3                                         # ampliaciones seguidas de un mismo recorte

RESUMEN_FISICO = """PART: S235 steel bracket (E = 210 GPa, nu = 0.3, density 7850 kg/m3), made (3D printed) as a single piece.
Axes: Z up; the support face is the plane z = 0 (base). Units: mm, N, MPa.
LOAD: 42 258 N in -X (practically horizontal) applied by a 19 mm diameter pin that passes through the two holes of the
lugs (pin centre at (-20.9; -74.7; 44.7), axis almost parallel to Y). It is distributed over the faces of both holes.
LOAD PATH: pin -> two vertical lugs (6.4 mm thick) -> gussets, webs and dome -> base -> 4 M10 bolts.
SUPPORTS (the same as in the Ansys Workbench model): the base rests on a rigid plate in compression only (it can lift
off), and also two 1 mm high strips at the bottom of the front face; the 4 bolt holes prevent radial and tangential
movement (axial free); the bolt heads fix uz = 0 on the seat face of each bolt (ring r 5.3 to 8 on the front bolts,
counterbore face up to r ~10 on the rear ones). Bolts 1 (0; 0) and 3 (0; -148.1) are at the front with a collar;
bolts 2 (52.0; 1.6) and 4 (38.1; -147.0) are at the rear in a counterbore.
CRITERION: max von Mises <= 215 MPa (outside the excluded zones, the same as in Workbench: z < 2 mm; r < 10.3 mm around
bolts 1 and 3 and r < 14 mm around bolts 2 and 4 up to z = 25; r < 12.5 mm around the pin in the lugs; 5 mm around the
front support strips). GOAL: reduce the mass as much as possible without exceeding 215 MPa.
PREVIOUS EXPERIENCE (report): cutting the gussets, the central web or the lugs makes the stress shoot up; surplus
material is usually in lightly loaded zones far from the load path (for example parts of the base between bolts, or
solid zones with low mean stress). Removing a little material in highly loaded zones does not pay off.
LANGUAGE: these instructions are in English, but the data and the program's messages may be in Spanish. Write ALL your
text fields ("analisis", "zona", "porque", "explicacion" and lessons) IN SPANISH. JSON keys and values stay exactly as
specified (Spanish keys such as "tipo", "restar", "formas")."""

REGLAS = """FIXED CONSTRAINTS (whatever the program cannot fix by itself is rejected without being calculated):
- UNTOUCHABLE (the program enforces it by construction: you do not need to avoid it): the 4 bolts do not move; the whole
  solid around each bolt (radius 13.5 mm for bolts 1 and 3 and 17 mm for bolts 2 and 4, at any height: material under
  the washer and the collar around the head), the space above each seat (washer and head), the 2 pin holes and the
  ring of the lugs around them, and the front support strips with 5 mm around them. Do not waste changes there: they
  remove nothing. You can cut or add right next to them: your shape is automatically trimmed against those zones.
- The bounding box cannot grow in X or Z and cannot exceed 180 mm in Y.
- Loose pieces and closed cavities: do not worry, the program removes any piece left loose after a cut and fills any
  closed cavity (it tells you in the adjustment notes).
- Hole ceilings must be at 45 degrees or more from the horizontal (3D printable): a round horizontal hole does NOT
  comply; use shapes with a pointed top (for example an extrusion with a rhombus or teardrop profile) or vertical
  holes / holes open upwards.
- Pure geometric shapes (the primitives of the language), no dimension smaller than 1.5 mm.
FREEDOMS:
- There is no minimum wall thickness: if a wall or a piece of plate is surplus, remove it entirely; the calculation
  will tell whether it holds. (Only remnants thinner than 1.5 mm left by a cut are removed automatically: they cannot be meshed.)
- There is no minimum mass: a change that removes little but LOWERS the stress is also valid.
- Use the tools as many times as you need.
YOU ARE A DESIGNER, NOT JUST SOMEONE WHO REMOVES MATERIAL. You have full design freedom within the constraints above:
you can add ribs, gussets or reinforcements, remove an ENTIRE part of the piece (a plate, a rib, a solid block) and
replace it with a different geometry (ribs, lattice, arch, thinner plate with ribs...), or completely change the shape
of a zone. There is no need to go step by step: a large redesign in a single proposal (with all the "restar" and
"sumar" operations it needs) is valid; the calculation decides whether it holds. Any modification is valid if in the
end there is less mass or less stress. The program's automatic steps (ESO) already keep removing lightly loaded
material: YOU BRING THE DESIGN IDEAS that a trimming algorithm cannot see.
NO SHARP CORNERS: everything you subtract is automatically rounded at its corners (radius 3 mm, or the largest that
fits; hole ceilings end in a 45 degree point so they are printable). What you ADD needs its fillet where it joins the
piece: add a gusset or a triangular extrusion in the inner corner where the rib grows out of the material.
No "teeth" either: a cut that bites the edge of a plate or passes almost tangent to a face leaves a knife-like wedge
(edge sharper than 40 degrees). That is rejected like a thin wall; the program tries to remove the tooth, otherwise
move the cut clearly away from that edge or make it bigger so it swallows the whole edge.
FINAL JUDGE = ANSYS WORKBENCH. Every change accepted by the calculation is rebuilt as a real CAD part and computed in
Workbench with the same conditions; if Workbench gives more than 215 MPa the change is discarded. Workbench sees the
peak at SHARP RE-ENTRANT (inner, concave) EDGES much more than our mesh does (e.g. 320 MPa where we see 175 MPa).
Inner sharp edges appear with: blind pockets (floor meets wall), steps that cut only part of a plate thickness,
added ribs/blocks without a gusset at their root, and two cuts that meet at an inner corner. So prefer cuts that go
THROUGH the whole plate (their edges on the plate faces are outer edges, harmless), keep inner corners rounded (the
rounded shapes, or a gusset in the corner of what you add), and keep cuts away from loaded inner corners.
Ideas (combine them as you like; there is NO limit of operations per proposal: as many as needed):
- Reinforce and lighten at the same time: "sumar" a rib, gusset or fillet where the stress is high and, in the SAME
  proposal, "restar" more material elsewhere that now works less. Count the net mass.
- Reinforce now to lighten later: a rib that lowers the maximum gives you margin to remove more in the next rounds.
- Redistribute: replace a thick plate with a thin one with ribs, hollow out a solid block leaving a lattice, etc.
- Smooth stress concentrations: a fillet/chamfer (triangular extrusion added in an inner corner) lowers the local peak.
- Move faces with "desplazar_cara" to thin or thicken a plate.
ACCEPTANCE CRITERION after the calculation: metric <= 215 MPa and also (the net mass goes down) or (the stress goes
  down by more than 8 MPa, which is the mesh noise, and the mass goes up by at most 2 g per MPa gained, capped at 40 g).
HOW TO MAKE HOLES THAT COMPLY THE FIRST TIME (ceilings >= 45 degrees):
- Ceilings comply because of how you draw the shape, not afterwards. There are only three ways for a hole not to have
  a flat ceiling: (1) it is vertical and goes through; (2) it is open upwards; (3) its top is pointed (rhombus/teardrop).
- What you ADD must also comply: its lower faces at 45 degrees or more (a rib growing upwards out of the material, or a
  triangular gusset, comply; a horizontal shelf hanging in the air does not).
- EXAMPLE 4, 8 mm triangular gusset added in the inner corner between the vertical rib (face x = 19.3) and the base
  (face z = 2.5) at y = -112, 6 mm wide (VALID, +1.2 g, in a zone working at 27 MPa mean):
  {"tipo": "sumar", "formas": [{"forma": "extrusion", "origen": [19, -109, 2.3], "normal": [0, -1, 0],
  "eje_x": [1, 0, 0], "puntos": [[0, 0], [8, 0], [0, 8]], "profundidad": 6}]}
  Before adding, locate the corner with medir_material (where the material ends in two directions).
- EXAMPLE 1, vertical through hole in the base plate (from z 0 to ~11):
  {"tipo": "restar", "formas": [{"forma": "cilindro", "centro": [25, -15, 5], "eje": [0, 0, 1], "radio": 6, "altura": 40}]}
- EXAMPLE 2, rhombus window through a vertical rib with normal X (rhombus centre at y=-140, z=12):
  {"tipo": "restar", "formas": [{"forma": "extrusion", "origen": [-25, -140, 12], "normal": [1, 0, 0], "eje_x": [0, 1, 0],
   "puntos": [[0, -8], [6, 0], [0, 8], [-6, 0]], "profundidad": 30}]}
  (the points are [u, v] in the plane: u along eje_x, v upwards; the depth goes through the whole rib)
- EXAMPLE 3, pocket open upwards in a plate: a box ("caja") whose upper face sticks out above the material.
- A "blind" hole inside a plate leaves a flat ceiling above it: make it a THROUGH hole (longer than the thickness,
  sticking out on both sides) or open upwards.
- In the base plate (z from 0 to ~11) the natural choice is VERTICAL through holes or windows (eje [0,0,1], altura 30).
- In a vertical rib or wall, a horizontal through window needs a pointed ceiling: an extrusion with a rhombus or
  teardrop profile whose long axis is vertical ("normal" perpendicular to the rib and depth larger than its thickness).
- Use the material ranges of each zone and medir_material to know where the material is and how big it is.

OPERATION LANGUAGE (you freely choose what to do, where and with which shape; combine the primitives as you like):
  {"tipo": "restar" | "sumar", "formas": [<forma>, ...], ...porque...}     (the shapes of one operation are united)
  {"tipo": "desplazar_cara", "cerca_de": [x,y,z], "distancia": d, ...porque...}   (flat face; d > 0 outwards, d < 0 inwards)
  ("restar" = subtract material, "sumar" = add material)
Shapes ("forma"): cilindro = cylinder, cono = cone, caja = box, ranura = slot, esfera = sphere, extrusion, revolucion = revolution:
  {"forma": "cilindro", "centro": [x,y,z], "eje": [ex,ey,ez], "radio": r, "altura": h}
  {"forma": "cono", "centro": [x,y,z], "eje": [...], "radio1": r1, "radio2": r2, "altura": h}
  {"forma": "caja", "centro": [x,y,z], "tamano": [a,b,c], "giro": [rx,ry,rz]}
  {"forma": "ranura", "centro": [x,y,z], "eje_largo": [...], "normal": [...], "longitud": L, "ancho": w, "profundidad": p}
  {"forma": "esfera", "centro": [x,y,z], "radio": r}
  {"forma": "extrusion", "origen": [x,y,z], "normal": [...], "eje_x": [...], "puntos": [[u,v], ...], "profundidad": p}
  {"forma": "revolucion", "origen": [x,y,z], "eje": [...], "eje_r": [...], "puntos": [[r,h], ...], "angulo": degrees}
Any shape also accepts "barrido": [dx,dy,dz], which stretches it in that direction (for example so that a hole exits
 through a face). If a hole of yours leaves a thin skin, the program stretches it by itself until it is removed and tells you.
 If something you ADD has its lower face hanging in the air, the program extends it downwards until it rests on the piece.
(the centre of cilindro, cono, caja, ranura and esfera is the geometric centre of the shape; the extrusion starts at the
 plane through "origen" and advances "profundidad" along "normal". In the extrusion, u goes along "eje_x" and v along the
 cross product normal x eje_x: normal [1,0,0] with eje_x [0,1,0] gives v towards +Z (up); normal [0,-1,0] with
 eje_x [1,0,0] also gives v towards +Z; normal [0,1,0] with eje_x [1,0,0] gives v towards -Z (down). A fillet or a
 chamfer is made with these same primitives: for example "sumar" a triangular-profile extrusion in an inner corner.)"""

FORMATO = """EVERY OPERATION CARRIES ITS REASON, with three mandatory fields (written in Spanish):
  "zona": which zone you touch and the DATA that justifies it, quoted from the list of zones (centre and mean/max stress),
  "porque": the physical reason (load path, which material works and which does not, why the stress or the mass goes down),
  "efecto_esperado": {"masa_g": expected mass change in grams (negative if you remove),
                      "tension": "baja" | "igual" | "sube poco" | "sube", "explicacion": "one sentence"}
  ("tension": baja = goes down, igual = same, sube poco = goes up a little, sube = goes up)
The predictions are compared afterwards with the calculation and returned to you: learn from the ones that fail.
TOOLS (if available, USE THEM before answering; they do not cost an Ansys calculation):
  medir_material(punto, direccion): where the material starts and ends along that line (real thicknesses);
  tension_en(punto, radio): stress of the last calculation around a point;
  probar_cambio(operacion): applies and validates ONE operation and says whether it complies, how many grams it
    removes and at what stress that material was working. Measure first, test afterwards and deliver ONLY changes that came out VALID.
ANSWER ONLY with a JSON:
{"analisis": "2-4 sentences in Spanish: what you see in the data (and in the description of the stress map) and which strategy you follow",
 "operaciones": [ {"tipo": ..., ...geometry..., "zona": "...", "porque": "...", "efecto_esperado": {...}}, ... ]}   (as many as you want, at least 1)
 For many identical changes with the same reason (for example 20 lightening holes in a plate) use a single operation
 with many shapes in "formas": they are united and share the reason. Keep the reason short and concrete."""

# ---------------------------------------------------------------- utilidades
def ahora():
    return datetime.datetime.now().strftime("%H:%M:%S")


class Registro:
    def __init__(self, carpeta):
        self.path = os.path.join(carpeta, "progreso.log")

    def __call__(self, msg):
        linea = f"[{ahora()}] {msg}"
        print(linea, flush=True)
        self.archivo(linea)

    def archivo(self, texto):
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(texto + "\n")

    espejo = None            # funcion (titulo, texto) que lo copia a Discord (#razonamiento)
    NO_ESPEJO = ("INSTRUCCIONES FIJAS", "LO QUE SE LE MANDA", "LECCIONES QUE LEE", "LECCIONES GUARDADAS")

    def bloque(self, titulo, texto, color="36"):
        """Texto largo (lo que se manda a la IA o lo que responde) en pantalla y en el registro."""
        if self.espejo and not titulo.startswith(self.NO_ESPEJO):
            try:
                self.espejo(titulo, texto)
            except Exception:                              # noqa: BLE001
                pass
        cab = f"\n----- {titulo} " + "-" * max(0, 70 - len(titulo))
        print(f"\033[{color}m{cab}\033[0m\n{texto}\n", flush=True)
        self.archivo(f"{cab}\n{texto}\n")


def guardar_estado(**k):
    st = json.load(open(ESTADO, encoding="utf-8")) if os.path.exists(ESTADO) else {}
    st.update(k)
    st["actualizado"] = datetime.datetime.now().isoformat(timespec="seconds")
    tmp = ESTADO + ".tmp"
    json.dump(st, open(tmp, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    os.replace(tmp, ESTADO)


def ansys_ocupado():
    """La licencia Student solo admite una sesion: no calcular si Workbench/MAPDL ya esta abierto."""
    import subprocess
    out = subprocess.run(["tasklist"], capture_output=True, text=True).stdout.lower()
    return [p for p in ("ansys.exe", "ansyswbu.exe", "ansysfww.exe", "ansyscl", "mapdl.exe") if p in out]


# ---------------------------------------------------------------- IA local
def ollama_listo(log):
    try:
        requests.get(f"{OLLAMA}/api/tags", timeout=5).raise_for_status()
        return True
    except Exception:
        exe = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Ollama", "ollama.exe")
        if os.path.exists(exe):
            import subprocess
            log("Ollama no responde: se arranca 'ollama serve'")
            subprocess.Popen([exe, "serve"], creationflags=0x08000000)
            for _ in range(30):
                time.sleep(2)
                try:
                    requests.get(f"{OLLAMA}/api/tags", timeout=5); return True
                except Exception:
                    pass
    return False


def chat_en_directo(modelo, mensajes, log, titulo, **extra):
    """Llama a Ollama en modo streaming y va escribiendo la respuesta en la ventana segun llega."""
    t0 = time.time()
    print(f"\n\033[33m----- {titulo} (escribiendo en directo) " + "-" * 30 + "\033[0m", flush=True)
    partes, n_prompt = [], 0
    extra.setdefault("options", {}).setdefault("num_predict", 2500)   # tope: que no escriba sin fin
    with requests.post(f"{OLLAMA}/api/chat", json=dict(model=modelo, messages=mensajes, stream=True, think=False, **extra),
                       stream=True, timeout=900) as r:
        r.raise_for_status()
        for linea in r.iter_lines():
            if not linea:
                continue
            d = json.loads(linea)
            trozo = d.get("message", {}).get("content", "")
            if trozo:
                partes.append(trozo)
                sys.stdout.write(trozo); sys.stdout.flush()
            if d.get("done"):
                n_prompt = d.get("prompt_eval_count") or 0
                break
    texto = "".join(partes)
    print(flush=True)
    log.archivo(f"----- {titulo}\n{texto}\n")
    ctx = (extra.get("options") or {}).get("num_ctx", 2048)
    log(f"  {titulo}: respuesta en {time.time() - t0:.0f} s (prompt de {n_prompt} tokens de {ctx})")
    if n_prompt >= ctx - 300:
        log(f"  AVISO: el prompt llena la ventana de contexto ({n_prompt}/{ctx} tokens): Ollama recorta el principio")
    return texto


def mostrar_propuesta(d, log):
    lineas = [f"ANALISIS: {d.get('analisis', '')}"]
    for k, o in enumerate(d.get("operaciones") or [], 1):
        if not isinstance(o, dict):
            continue
        ef = o.get("efecto_esperado") or {}
        geo = {c: v for c, v in o.items() if c not in ("zona", "porque", "efecto_esperado", "motivo")}
        lineas += [f"CAMBIO {k}: {o.get('tipo')}",
                   f"   zona:    {o.get('zona', '')}",
                   f"   porque:  {o.get('porque', '')}",
                   f"   espera:  {ef.get('masa_g', '?')} g, tension {ef.get('tension', '?')} - {ef.get('explicacion', '')}",
                   f"   forma:   {json.dumps(geo, ensure_ascii=False)}"]
    log.bloque("PROPUESTA DE QWEN (ordenada)", "\n".join(lineas), "32")


def _buscar_operaciones(d):
    """Lista de operaciones aunque el modelo la meta bajo otra clave ('propuesta', 'cambios'...) o entregue una sola."""
    if isinstance(d, dict):
        if isinstance(d.get("operaciones"), list):
            return d["operaciones"]
        if d.get("tipo") in ("restar", "sumar", "desplazar_cara"):
            return [d]
        for v in d.values():
            r = _buscar_operaciones(v)
            if r:
                return r
    if isinstance(d, list) and d and all(isinstance(x, dict) and x.get("tipo") for x in d):
        return d
    return None


def _extraer_json(texto):
    try:
        return json.loads(texto)
    except Exception:
        i, j = texto.find("{"), texto.rfind("}")
        if i >= 0 and j > i:
            return json.loads(texto[i:j + 1])
        raise


MAX_PENSAR_S = 20 * 60      # tope de tiempo de la IA por respuesta (con herramientas)


def chat_con_herramientas(mensajes, log, herr, max_usos=40):
    """La IA puede llamar a las herramientas (medir, tension, probar cambio) antes de dar su JSON final.
    Todo se ve en directo: lo que pide, lo que contesta el programa y su respuesta."""
    import herramientas_ia
    msgs = list(mensajes)
    opciones = dict(num_ctx=CTX, temperature=0.6, top_p=0.9, num_predict=-2)     # puede escribir hasta llenar el contexto
    t_inicio = time.time()
    while True:
        t0 = time.time()
        if t0 - t_inicio > MAX_PENSAR_S and herr.usos < max_usos:
            # tope de tiempo por respuesta: se le quitan las herramientas y se le pide la respuesta final
            log(f"  lleva {(t0 - t_inicio) / 60:.0f} min pensando: se le pide ya la respuesta final")
            herr.usos = max_usos
            msgs.append(dict(role="user", content="Se acabo el tiempo para usar herramientas: entrega YA tu respuesta final "
                                                  "en JSON con 'analisis' y 'operaciones', con lo que ya sabes."))
        print(f"\n\033[33m----- {MODELO} piensa (escribiendo en directo) " + "-" * 30 + "\033[0m", flush=True)
        partes, llamadas, n_prompt = [], [], 0
        cuerpo = dict(model=MODELO, messages=msgs, stream=True, think=False, options=opciones)
        if herr.usos < max_usos and not herr.forzar_json:
            cuerpo["tools"] = herramientas_ia.DEFINICIONES
        else:
            cuerpo["format"] = "json"
        herr.forzar_json = False
        with requests.post(f"{OLLAMA}/api/chat", json=cuerpo, stream=True, timeout=900) as r:
            r.raise_for_status()
            for linea in r.iter_lines():
                if not linea:
                    continue
                d = json.loads(linea)
                msg = d.get("message", {})
                if msg.get("content"):
                    partes.append(msg["content"]); sys.stdout.write(msg["content"]); sys.stdout.flush()
                llamadas += msg.get("tool_calls") or []
                if d.get("done"):
                    n_prompt = d.get("prompt_eval_count") or 0
                    break
        texto = "".join(partes)
        print(flush=True)
        log.archivo(f"----- {MODELO} piensa\n{texto}\n")
        log(f"  {MODELO}: {time.time() - t0:.0f} s, prompt de {n_prompt} tokens de {CTX}"
            + (f", pide {len(llamadas)} herramienta(s)" if llamadas else ""))
        if n_prompt >= CTX - 300:
            log(f"  AVISO: el prompt llena la ventana de contexto ({n_prompt}/{CTX} tokens)")
        if n_prompt > 0.5 * CTX:
            # se compactan los resultados de herramientas antiguos (los 2 ultimos quedan enteros) para que pueda
            # seguir usando herramientas sin que se pierdan las instrucciones del principio
            idx = [i for i, mm in enumerate(msgs) if mm.get("role") == "tool"]
            for i in idx[:-2]:
                if len(msgs[i]["content"]) > 130:
                    msgs[i] = dict(msgs[i], content=msgs[i]["content"][:120] + " [...]")
        if not llamadas:
            # comprobacion automatica: los cambios que entrega se prueban; si alguno no vale, se le devuelve aqui mismo
            try:
                ops = _buscar_operaciones(_extraer_json(texto)) or []
            except Exception as e:
                if herr.reparaciones >= 2:
                    return texto
                herr.reparaciones += 1
                herr.forzar_json = True               # la siguiente respuesta va con la gramatica JSON de Ollama
                log(f"  la respuesta no es JSON valido ({e}); se le pide que la repita en JSON")
                msgs += [dict(role="assistant", content=texto),
                         dict(role="user", content=f"Tu respuesta no es JSON valido ({e}). Repite EXACTAMENTE la misma "
                                                   "propuesta como un JSON valido, con el formato pedido, sin texto fuera.")]
                continue
            malos = []
            for k, o in enumerate(ops):
                if isinstance(o, dict):
                    geo = {c: v for c, v in o.items() if c not in ("zona", "porque", "efecto_esperado", "motivo")}
                    res = herr.probar_cambio(geo)
                    if not res.startswith("VALIDO"):
                        malos.append(f"cambio {k + 1}: {res}")
            if not malos or herr.revisiones >= 4:
                return texto
            herr.revisiones += 1
            log.bloque(f"EL PROGRAMA PRUEBA LA RESPUESTA: hay cambios que no valen (revision {herr.revisiones}/4)",
                       "\n".join(malos), "35")
            msgs += [dict(role="assistant", content=texto),
                     dict(role="user", content="He probado tu propuesta con probar_cambio y no vale:\n" + "\n".join(malos) +
                          "\nUsa medir_material y probar_cambio para corregirla (mide el espesor y la posicion del material "
                          "antes de colocar el hueco) y entrega solo cambios VALIDOS, en el mismo formato JSON.")]
            continue
        msgs.append(dict(role="assistant", content=texto, tool_calls=llamadas))
        for c in llamadas:
            f = c.get("function", {})
            nombre, args = f.get("name", "?"), f.get("arguments", {})
            clave = nombre + json.dumps(args, sort_keys=True, ensure_ascii=False)
            if clave in herr.cache:
                herr.repetidas += 1
                res = ("YA HICISTE ESTA MISMA LLAMADA y el resultado fue: " + herr.cache[clave][:300] +
                       ". No la repitas: si el cambio es VALIDO, entrega YA tu respuesta final en JSON con 'operaciones'.")
                if herr.repetidas >= 3:
                    herr.forzar_json = True
            else:
                res = herr.ejecutar(nombre, args)
                herr.cache[clave] = res
            log.bloque(f"HERRAMIENTA {nombre} (uso {herr.usos}/{max_usos})",
                       f"pide:      {json.dumps(args, ensure_ascii=False)[:600]}\nresultado: {res}", "35")
            msgs.append(dict(role="tool", content=res, tool_name=nombre))
        if herr.usos >= max_usos:
            msgs.append(dict(role="user", content="Ya has usado todas las herramientas de esta vuelta. Responde AHORA solo "
                                                  "con el JSON final de tu propuesta, con el formato pedido."))


def preguntar_ia(mensajes, log, herr=None):
    if herr is not None:
        herr.usos = 0                        # hasta 40 usos (solo para evitar un bucle infinito) de herramientas por intento
        herr.revisiones = 0
        herr.reparaciones = 0
        herr.forzar_json = False
        herr.cache, herr.repetidas = {}, 0
        texto = chat_con_herramientas(mensajes, log, herr)
    else:
        texto = chat_en_directo(MODELO, mensajes, log, f"Respuesta de {MODELO}", format="json",
                                options=dict(num_ctx=CTX, temperature=0.7, top_p=0.9))
    try:
        d = _extraer_json(texto)
    except Exception:
        raise go.OperacionInvalida("la respuesta no es JSON valido")
    ops = _buscar_operaciones(d)
    if ops is not None:
        d["operaciones"] = ops
        if not isinstance(d.get("analisis"), str):
            d["analisis"] = str(d.get("analisis", ""))
    if not isinstance(ops, list) or not ops:
        raise go.OperacionInvalida("'operaciones' debe ser una lista con al menos una operacion")
    for k, o in enumerate(ops):
        if not isinstance(o, dict):
            raise go.OperacionInvalida(f"la operacion {k + 1} no es un objeto JSON")
        falta = [c for c in ("zona", "porque") if len(str(o.get(c, "")).strip()) < 10]
        ef = o.get("efecto_esperado")
        if not isinstance(ef, dict) or "masa_g" not in ef or str(ef.get("tension", "")) not in ("baja", "igual", "sube poco", "sube"):
            falta.append("efecto_esperado (masa_g y tension: baja | igual | sube poco | sube)")
        if falta:
            raise go.OperacionInvalida(f"a la operacion {k + 1} le falta el porque: {', '.join(falta)}")
    mostrar_propuesta(d, log)
    return d, texto


def texto_porque(o):
    ef = o.get("efecto_esperado") or {}
    return (f"{o.get('tipo')} en {str(o.get('zona', ''))[:140]} | porque: {str(o.get('porque', ''))[:220]} | "
            f"espera {ef.get('masa_g', '?')} g y tension {ef.get('tension', '?')}")


def comprobar_porque(prop, antes, despues, campos_npz):
    """Contrasta el porque de la IA con los datos ANTES de calcular. Devuelve (errores, notas para la IA).
    - material quitado: tension de los nodos del calculo anterior que quedan fuera de la pieza nueva;
    - masa: cambio real frente al que predijo."""
    errores, notas = [], []
    d = np.load(campos_npz)
    X, vm, ex = d["nodes"].astype(float), d["vm"].astype(float), d["excl"]
    esq = vm > 0                                           # nodos de esquina (los intermedios no tienen tension)
    fuera = esq & ~(np.asarray(despues.winding_number(X), int) != 0) & (np.asarray(antes.winding_number(X), int) != 0)
    dm_g = (despues.volume() - antes.volume()) * ev.RHO * 1e6
    pred = sum(float((o.get("efecto_esperado") or {}).get("masa_g", 0) or 0) for o in prop["operaciones"])
    notas.append(f"masa: predijiste {pred:+.0f} g y el cambio real es {dm_g:+.0f} g")
    if fuera.sum() >= 3:
        media, maxi = vm[fuera].mean(), vm[fuera].max()
        notas.append(f"el material que quitas trabajaba a {media:.0f} MPa de media (maximo {maxi:.0f} MPa, {int(fuera.sum())} nodos)")
        espera_igual = all(str((o.get("efecto_esperado") or {}).get("tension")) in ("baja", "igual") for o in prop["operaciones"])
        if espera_igual and (media > 80 or maxi > 0.8 * ev.LIMITE):   # aviso, no rechazo: que decida el calculo
            notas.append(f"OJO: dices que la tension no sube, pero el material que quitas trabajaba a {media:.0f} MPa de media "
                         f"y {maxi:.0f} MPa de maximo (camino de la carga)")
    return errores, notas


# ---------------------------------------------------------------- lectura de resultados para la IA
def zonas(carpeta, superficie, celda=12.0, n=8, ref=None):
    """Celdas de 12 mm con la tension media y maxima de sus nodos (fuera de zonas excluidas) y el espesor de material
    medido desde el centro de la celda en las 6 direcciones (para que la IA pueda dimensionar huecos)."""
    d = np.load(os.path.join(carpeta, "campos.npz"))
    X, vm, ex = d["nodes"].astype(float), d["vm"].astype(float), d["excl"]
    if ref is not None:
        # el material protegido (macizo de los pernos, orejetas) no se ofrece: cortar ahi no quita nada
        ex = ex | (np.asarray(ref.reservado.winding_number(X), int) != 0)
    k = np.floor(X / celda).astype(int)
    claves, inv = np.unique(k, axis=0, return_inverse=True)
    inv = inv.ravel()
    filas = []
    for i in range(len(claves)):
        m = (inv == i) & ~ex
        if m.sum() < 15:
            continue
        filas.append((float(vm[m].mean()), float(vm[m].max()), X[m], int(m.sum())))
    altas = sorted(filas, key=lambda f: -f[1])[:n]
    bajas = [f for f in sorted(filas, key=lambda f: f[0]) if f[0] < 25.0][:n]
    loc = _localizador(superficie)
    import vtk
    dist = vtk.vtkImplicitPolyDataDistance(); dist.SetInput(superficie)
    def fmt(f):
        # punto de muestra: el nodo de la celda mas metido en el material (uno de la superficie daria espesor 0)
        Xc = f[2] if len(f[2]) <= 400 else f[2][np.linspace(0, len(f[2]) - 1, 400).astype(int)]
        c = Xc[int(np.argmax([abs(dist.EvaluateFunction(*map(float, q))) for q in Xc]))]
        ext = _extension(loc, c)
        cerca = [f"perno {i + 1} en ({x:.0f}; {y:.0f})" for i, (x, y, _) in enumerate(ev.PERNOS)
                 if math.hypot(c[0] - x, c[1] - y) < 40]
        aviso = (f"; OJO, cerca esta el {' y el '.join(cerca)}: su macizo (r 13,5 mm en los pernos 1 y 3, 17 mm en "
                 f"los 2 y 4) esta protegido y lo que cortes dentro no quita nada") if cerca else ""
        return (f"centro ({c[0]:.0f}; {c[1]:.0f}; {c[2]:.0f}) vm medio {f[0]:.0f} MPa, max {f[1]:.0f} MPa; "
                f"{ext}{aviso}")
    return [fmt(f) for f in altas], [fmt(f) for f in bajas]


def _localizador(sup):
    import vtk
    obb = vtk.vtkOBBTree(); obb.SetDataSet(sup); obb.BuildLocator()
    return obb


def _extension(obb, c):
    """Desde un punto del material, hasta donde llega el material en cada eje (espesor) y cual es la direccion
    mas fina: ahi hay una placa o nervio, y un hueco PASANTE tiene que ir en esa direccion."""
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
    if not lims:
        return "(sin datos de espesor)"
    txt = "material " + ", ".join(f"{k} {a:.0f}..{b:.0f} ({b - a:.0f} mm)" for k, (a, b) in lims.items())
    if len(lims) == 3:
        fino = min(lims, key=lambda k: lims[k][1] - lims[k][0])
        a, b = lims[fino]
        otros = [k for k in "XYZ" if k != fino]
        util = [lims[k] for k in otros]
        txt += (f"; es una placa de {b - a:.0f} mm de espesor con normal {fino}" +
                (f"; un hueco pasante segun {fino} cabe en {otros[0]} {util[0][0]:.0f}..{util[0][1]:.0f} y "
                 f"{otros[1]} {util[1][0]:.0f}..{util[1][1]:.0f} (la placa entera)"
                 if all(u[1] - u[0] >= 3 for u in util) else "; demasiado pequena para un hueco pasante"))
    return txt


def describir_geometria(sup, z_asientos):
    bb = sup.bounds
    return (f"Caja envolvente actual: X {bb[0]:.1f}..{bb[1]:.1f}, Y {bb[2]:.1f}..{bb[3]:.1f}, Z {bb[4]:.1f}..{bb[5]:.1f} mm.\n"
            f"Taladros de perno (eje vertical, radio ~5,2): " +
            "; ".join(f"{i + 1}: ({x:.1f}; {y:.1f}) asiento a z = {z:.1f}" for i, ((x, y, _), z) in enumerate(zip(ev.PERNOS, z_asientos))) +
            f".\nOrificios del bulon (radio 9,56, eje (-0,03; 1; 0)): centros (-21,4; -60,4; 44,7) y (-20,5; -89,0; 44,7); "
            "las orejetas de 6,4 mm de espesor rodean esos orificios.")


# ---------------------------------------------------------------- continuar desde la ejecucion anterior
def pieza_de_partida(pieza_J, val, base_actual, log, ref):
    """Mejor pieza de la ultima ejecucion que tenga receta: se reconstruye aplicando sobre la J las operaciones
    aceptadas (exacto, a diferencia de leer el STL) y se comprueba que la masa coincide. Si no hay o no cuadra: la J."""
    runs = os.path.join(AQUI, "runs")
    previas = sorted((d for d in os.listdir(runs) if os.path.isdir(os.path.join(runs, d))
                      and os.path.join(runs, d) != base_actual
                      and os.path.exists(os.path.join(runs, d, "mejor_receta.json"))), reverse=True)
    for d in previas:
        try:
            receta = json.load(open(os.path.join(runs, d, "mejor_receta.json"), encoding="utf-8"))
            pasos = receta.get("pasos") or []
            if not pasos:
                continue
            s = pieza_J
            for p in pasos:
                p.setdefault("ejecucion", d)
                for o in p["operaciones"]:
                    s = go.aplicar(s, o, ref)
            ult = pasos[-1]
            stl = os.path.join(runs, d, "mejor_pieza.stl")
            if os.path.exists(stl):
                # (con reglas nuevas tampoco se reaplica la receta: reaplicar 80 cambios con otras reglas, p. ej. con
                # esquinas redondeadas, deja aletas de 0,01 mm donde las limpiezas antiguas ya no encajan; las reglas
                # nuevas se aplican a los cambios desde aqui)
                # la pieza se toma de su STL (malla exacta del solido) y, si quito material en zonas que ahora estan
                # protegidas, ese material se repone tal como estaba en la J. Si eso o las condiciones de calculo han
                # cambiado, se recalcula antes de seguir (sin reajustar los cambios: eso alteraria la geometria)
                import pyvista as pv
                mm = pv.read(stl)
                s2 = go.desde_malla(np.asarray(mm.points, float), np.asarray(mm.faces).reshape(-1, 4)[:, 1:])
                if abs(go.masa_kg(s2) - ult["masa_kg"]) <= 0.0005:
                    s3 = s2 + (pieza_J ^ ref.reservado)
                    repuesto_g = (go.masa_kg(s3) - go.masa_kg(s2)) * 1000
                    otras_cond = (receta.get("condiciones", 1) != CONDICIONES_VERSION
                                  or receta.get("reglas", 1) != REGLAS_VERSION)
                    if repuesto_g > 0.05 or otras_cond:
                        log(f"  la mejor pieza de {d} ({go.masa_kg(s2):.4f} kg)"
                            + (f" se hizo con reglas/condiciones anteriores (reglas v{receta.get('reglas', 1)}, condiciones v{receta.get('condiciones', 1)})" if otras_cond else "")
                            + (f"{' y' if otras_cond else ''} habia quitado {repuesto_g:.1f} g en zonas ahora protegidas "
                               f"(entorno de las franjas de apoyo y del bulon): se reponen como en la J" if repuesto_g > 0.05 else "")
                            + f"; se recalcula ({go.masa_kg(s3):.4f} kg) con las condiciones identicas a Workbench J")
                        return s3, None, None, pasos
                    s = s2                     # la pieza es la del STL (exacta), no la de reaplicar la receta
            problema = None
            if abs(go.masa_kg(s) - ult["masa_kg"]) > 0.0005:
                problema = f"no reproduce su masa ({go.masa_kg(s):.4f} frente a {ult['masa_kg']:.4f} kg)"
            elif receta.get("reglas", 1) != REGLAS_VERSION:
                problema = f"se hizo con reglas antiguas (version {receta.get('reglas', 1)}, ahora {REGLAS_VERSION})"
            elif receta.get("condiciones", 1) != CONDICIONES_VERSION:
                problema = (f"se calculo con condiciones antiguas (version {receta.get('condiciones', 1)}, ahora "
                            f"{CONDICIONES_VERSION}: identicas a Workbench J); se vuelve a calcular")
            if problema:
                log(f"  la mejor pieza de {d} {problema}: se reaplican sus cambios tal cual con las reglas actuales")
                return reaplicar(pieza_J, pasos, ref, log)
            it_dir = os.path.join(runs, ult["ejecucion"], f"{ult['iteracion']:03d}")
            carpeta = os.path.join(it_dir, "calculo_fino" if os.path.isdir(os.path.join(it_dir, "calculo_fino")) else "calculo")
            m = json.load(open(os.path.join(it_dir, "metricas.json")))
            if not os.path.exists(os.path.join(carpeta, "campos.npz")):
                log(f"  (falta el calculo de la mejor pieza de {d}; se ignora)")
                continue
            log(f"Se continua desde la mejor pieza de la ejecucion {d}: {m['masa_cad_kg']:.4f} kg, {m['metrica_MPa']:.1f} MPa "
                f"({len(pasos)} pasos aceptados desde la J)")
            return s, carpeta, m, pasos
        except Exception as e:
            log(f"  (no se puede continuar desde {d}: {type(e).__name__}: {e})")
    log("Se parte de la pieza J")
    return pieza_J, os.path.dirname(VALIDACION), val, []


REGLAS_VERSION = 3      # subir cuando cambien las reglas geometricas: las recetas viejas se reaplican solas
                        # (3: esquinas redondeadas en todo lo que se quita y nuevas zonas protegidas)
CONDICIONES_VERSION = 2  # condiciones de calculo; 2 = identicas a Workbench J (SYS-9): las piezas heredadas se recalculan


ACABADO_POR_DEFECTO = False   # acabado sin esquinas (suavizado.py) en cada pieza candidata
TECHO_TOL_ACABADO = 20.0   # mm2 de techo casi a 45 grados que se toleran en los acuerdos del acabado (no en los cortes)


def _tipo_error(e):
    return "techo" if "de techo" in e else ("lamina" if "lamina" in e else e[:60])


def acabado_sin_esquinas(nuevo, previo, ref, log, base_validar="previo"):
    """Redondea la pieza ya cortada alrededor de lo cambiado respecto a `previo` (suavizado.py): picos y aristas vivas
    fuera, acuerdos en las esquinas entrantes. Si el acabado crea un defecto que la pieza sin redondear no tenia (salvo
    unos pocos mm2 de techo casi a 45 grados en los acuerdos), se prueba solo con la apertura y, si tampoco, se deja
    la pieza como estaba. Nunca rompe la iteracion: ante cualquier fallo devuelve la pieza sin redondear."""
    try:
        import suavizado as sv
        t = time.time()
        bv = previo if base_validar == "previo" else base_validar
        antes = {_tipo_error(e) for e in go.validar(nuevo, ref, base=bv)}
        for kw in (dict(), dict(cerrar=False)):
            R, q, p = sv.suavizar(nuevo, previo, ref, log=log, **kw)
            if R is nuevo or (q < 0.05 and p < 0.05):
                log(f"  acabado sin esquinas: nada que redondear ({time.time() - t:.0f} s)")
                return nuevo
            malos = []
            for e in go.validar(R, ref, base=bv):
                if _tipo_error(e) in antes:
                    continue
                mm2 = re.search(r"hay (\d+(?:\.\d+)?) mm2 de techo", e)
                if mm2 and float(mm2.group(1)) <= TECHO_TOL_ACABADO:
                    continue
                malos.append(e)
            if not malos:
                log(f"  acabado sin esquinas aplicado{' (solo apertura)' if kw else ''}: "
                    f"{(go.masa_kg(R) - go.masa_kg(nuevo)) * 1000:+.1f} g ({time.time() - t:.0f} s)")
                return R
            log(f"  el acabado{' (solo apertura)' if kw else ''} crea defectos ({'; '.join(malos)[:200]}): se descarta")
        return nuevo
    except Exception as e:
        log(f"  acabado sin esquinas no aplicado (error: {e})")
        return nuevo


def acabado_heredada(solido0, carpeta0, met0, pieza_J, receta, ref, base, log):
    """Una sola vez por cadena de piezas: redondea toda la pieza heredada respecto a la J (sus cortes se hicieron sin
    acabado) y la calcula (iteracion 000). Si no cumple, sigue con la pieza sin redondear."""
    log("Acabado sin esquinas de la pieza heredada (una sola vez): se redondea todo lo cambiado respecto a la J")
    try:
        s_ac = acabado_sin_esquinas(solido0, pieza_J, ref, log, base_validar=None)
        if s_ac is solido0:
            return solido0, carpeta0, met0
        it0 = os.path.join(base, "000")
        if os.path.exists(it0):
            it0 = os.path.join(base, "000_acabado")
        os.makedirs(it0, exist_ok=True)
        go.a_polydata(s_ac).save(os.path.join(it0, "pieza.stl"))
        while ansys_ocupado():
            log("  Ansys esta abierto: se espera a que se cierre para calcular (licencia de una sesion)")
            time.sleep(60)
        m = ev.evaluar(s_ac, os.path.join(it0, "calculo"), logfile=log.path)
        json.dump(m, open(os.path.join(it0, "metricas.json"), "w"), indent=1)
        if m["metrica_MPa"] > ev.LIMITE:
            log(f"  la pieza redondeada da {m['metrica_MPa']:.1f} MPa (> {ev.LIMITE:.0f}): se sigue con la pieza sin redondear")
            return solido0, carpeta0, met0
        receta.append(dict(ejecucion=os.path.basename(base), iteracion=0, operaciones=[], automatico="acabado",
                           masa_kg=m["masa_cad_kg"], metrica_MPa=m["metrica_MPa"]))
        log(f"  pieza heredada redondeada: {m['masa_cad_kg']:.4f} kg ({(m['masa_cad_kg'] - met0['masa_cad_kg']) * 1000:+.1f} g), "
            f"{m['metrica_MPa']:.1f} MPa (antes {met0['metrica_MPa']:.1f}); se continua desde ella")
        return s_ac, os.path.join(it0, "calculo"), m
    except Exception as e:
        log(f"  acabado de la pieza heredada no aplicado (error: {e}); se sigue sin redondear")
        return solido0, carpeta0, met0


def limpieza_final(s, nuevos, ref):
    """Restos finos que solo aparecen al mirar la pieza entera se quitan con envolventes (se anaden al ultimo paso)."""
    for _ in range(6):
        err = go.validar(s, ref)
        if not err or not go.ULTIMOS_FINOS or not nuevos:
            break
        formas = []
        for g in go._grupos_finos(go.ULTIMOS_FINOS):
            try:
                go.forma({"forma": "envolvente", "puntos": g}); formas.append({"forma": "envolvente", "puntos": g})
            except go.OperacionInvalida:
                pass
        if not formas:
            break
        op = {"tipo": "restar", "formas": formas, "zona": "limpieza automatica", "porque": "restos de lamina fina que no trabajan",
              "efecto_esperado": {"masa_g": 0, "tension": "igual"}}
        s = go.aplicar(s, op, ref)
        nuevos[-1] = dict(nuevos[-1], operaciones=nuevos[-1]["operaciones"] + [op], masa_kg=go.masa_kg(s))
    return s, nuevos


def reaplicar(pieza_J, pasos, ref, log):
    """Vuelve a aplicar sobre la J los cambios de una receta TAL CUAL (sin reajustarlos) con las reglas actuales (zonas
    protegidas, esquinas redondeadas...); los que ya no se pueden aplicar se quitan y al final se limpian los restos
    finos. La pieza resultante hay que calcularla (carpeta None)."""
    s, nuevos, quitados = pieza_J, [], 0
    for p in pasos:
        ops = []
        for o in p["operaciones"]:
            try:
                s = go.aplicar(s, o, ref)
                ops.append(o)
            except Exception:
                quitados += 1
        if ops:
            nuevos.append(dict(p, operaciones=ops, masa_kg=go.masa_kg(s)))
    s, nuevos = limpieza_final(s, nuevos, ref)
    if not nuevos:
        log("  (ningun cambio de la receta se puede aplicar); se parte de la J")
        return pieza_J, os.path.dirname(VALIDACION), json.load(open(VALIDACION)), []
    log(f"  reaplicada con las reglas actuales: {go.masa_kg(s):.4f} kg con {sum(len(p['operaciones']) for p in nuevos)} cambios "
        f"({quitados} ya no se pueden aplicar y se quitan); hay que calcularla")
    return s, None, None, nuevos


def reconstruir(pieza_J, pasos, ref, log):
    """Vuelve a aplicar sobre la J, uno a uno y con el ajuste automatico, los cambios de una receta que no cumple las
    reglas actuales; los que no se pueden arreglar se quitan. La pieza resultante hay que calcularla (carpeta None)."""
    s, nuevos, quitados = pieza_J, [], 0
    for p in pasos:
        ops = []
        for o in p["operaciones"]:
            try:
                o2, s2, err, _ = go.ajustar(s, o, ref)
            except Exception as e:
                err = [str(e)]
            if err:
                quitados += 1
            else:
                s = s2
                ops.append(o2)
        if ops:
            nuevos.append(dict(p, operaciones=ops, masa_kg=go.masa_kg(s)))
    s, nuevos = limpieza_final(s, nuevos, ref)
    if not nuevos:
        log("  (ningun cambio de la receta cumple las reglas actuales); se parte de la J")
        return pieza_J, os.path.dirname(VALIDACION), json.load(open(VALIDACION)), []
    log(f"  reconstruida: {go.masa_kg(s):.4f} kg con {sum(len(p['operaciones']) for p in nuevos)} cambios "
        f"({quitados} no se pudieron arreglar y se quitan); hay que calcularla")
    return s, None, None, nuevos


# ---------------------------------------------------------------- memoria entre ejecuciones
MEMORIA = os.path.join(AQUI, "memoria")
MAX_LECCIONES = 10
CTX_POR_MODELO = {"nemotron": 32768}    # modelos hibridos Mamba: la memoria por token es muy pequena
CTX = 12288            # ventana de contexto de qwen3:14b (el prompt con memoria ronda 7-9k tokens)

PROMPT_LECCIONES = """You are the same engineer who proposes the modifications of the bracket (part J, S235, 42 258 N, limit 215 MPa).
You keep a list of LESSONS that is saved to disk and that you will read at the start of every future optimisation.
Rules for the list (WRITE THE LESSONS IN SPANISH):
- At most """ + str(MAX_LECCIONES) + """ lessons, each ONE sentence (under 200 characters), concrete and with places and measures
  (coordinates, thicknesses, type of shape, grams, MPa). No generalities such as "be careful".
- Only what the results PROVE: which type of hole passes the checks or not and where, which zones raise the stress
  when lightened and which do not, how much a change really weighs compared with what you expected.
- A POSITIVE lesson ("this works") only if the change was CALCULATED and ACCEPTED (it lowered the mass or the stress);
  quote the real mass, not the one you expected. If the real mass was ~0 g, the shape was outside the material: that is
  YOUR placement ERROR and is recorded as a negative lesson (where it fell outside and why).
- Proposals REJECTED without calculation only give negative lessons (what not to do and why it was rejected).
- A single lesson per zone: if there is already one for that zone, rewrite it instead of adding another.
- Stress variations below 8 MPa are mesh noise, not an effect of your change.
- If what just happened contradicts a lesson, correct it. Merge repeated ones. If there are too many, drop the least useful.
- Also keep lessons about DESIGN changes (ribs, gussets, replacing a zone): which ones lowered the stress and by how much.
RULES IN FORCE (any lesson that contradicts them comes from an old version of the program: DELETE IT):
- There is NO minimum wall thickness: a surplus wall can be removed entirely. Only remnants thinner than 1.5 mm are
  removed automatically. Old rejections for "walls thinner than 4 mm" are no longer valid.
- Bolts, washer seats and pin are protected automatically; loose pieces are removed and cavities are filled automatically.
- Everything subtracted gets rounded corners automatically (radius 3 mm); you have full freedom to add material and redesign zones.
- Still in force: ceilings >= 45 degrees, bounding box and the 215 MPa limit.
ANSWER ONLY with a JSON: {"lecciones": ["...", "..."]}"""


_OBSOLETA = re.compile(r"(pared|espesor)[^.]*(?<![\d,.])4 ?mm|(?<![\d,.])4 ?mm[^.]*(pared|espesor)|espesor minimo|espesor mínimo|"
                       r"pared(es)? (menores|minima|mínima)", re.I)


def _leccion_vigente(l):
    """Las lecciones de la regla antigua de 4 mm de pared minima ya no valen."""
    return not _OBSOLETA.search(l)


def _centros_op(prop):
    """Centro aproximado (centro u origen de la primera forma) de cada operacion de una propuesta."""
    res = []
    for o in (prop or {}).get("operaciones", []) or []:
        if not isinstance(o, dict):
            continue
        c = None
        for f in o.get("formas") or []:
            if isinstance(f, dict):
                c = f.get("centro") or f.get("origen")
                if c is not None:
                    break
        c = c or o.get("cerca_de")
        try:
            res.append(np.asarray(c, float)[:3])
        except Exception:
            pass
    return res


def _tipo_fallo(texto):
    t = texto.lower()
    for clave, nombre in (("lamina", "lamina fina"), ("techo", "techo plano"), ("superficies separadas", "trozo suelto"),
                          ("caja", "caja envolvente"), ("supera", "tension"), ("json", "formato")):
        if clave in t:
            return nombre
    return "otro"


ZONA_MM = 20.0          # dos propuestas a menos de esto se consideran la misma zona


def sugerencia_diseno(resultados_g, tipos_usados, m0):
    """Si los recortes se agotan (poca masa ganada) o solo se ha restado, se le empuja a disenar: reforzar + aligerar."""
    margen = ev.LIMITE - m0["metrica_MPa"]
    ultimo_suma = next((g for g in reversed(resultados_g) if g != 0.0), 0.0) > 0.1
    if (ultimo_suma and margen > 15) or margen > 25:
        # ya se reforzo y hay margen: toca cobrarlo quitando material, no seguir sumando
        return (f"\nPROGRAM HINT: there are now {margen:.0f} MPa of margin up to 215 (perhaps because an earlier "
                "reinforcement relieved the part). Use it this round: REMOVE material (holes, thinner plates, lower ribs) "
                "in the low-stress zones, especially those the reinforcement relieved, or REDESIGN a whole zone more "
                "lightly. With this margin do not limit yourself to 1 g trims: go for LARGE holes, pockets or redesigns "
                "(10-30 g, many shapes at once) and check the mass with probar_cambio; if it exceeds 215 the calculation "
                "simply discards it.\n")
    solo_restar = len(tipos_usados) >= 2 and all(t <= {"restar"} for t in tipos_usados[-3:])
    agotado = len(resultados_g) >= 2 and all(-3.0 < g <= 0.0 for g in resultados_g[-2:])
    if not (solo_restar or agotado):
        return ""
    return ("\nPROGRAM HINT: " + ("the last changes hardly remove any mass; " if agotado else "") +
            ("so far you have only subtracted. " if solo_restar else "") + "This round try a DESIGN IDEA: for example "
            f"add a rib or gusset that relieves the zone of the maximum ({m0['max_xyz']}) and, in the SAME proposal, "
            "subtract a large hole in a wide low-stress zone that the reinforcement allows you to remove; replace a thick "
            "plate with a thin one with ribs; or remove a whole part and rebuild it with a lighter geometry. Check the "
            "net mass with probar_cambio.\n")


class Memoria:
    """Lo que Qwen aprende y que sobrevive a la ejecucion:
    - experiencias.jsonl: registro objetivo de cada vuelta (propuesta y resultado), lo escribe el programa;
    - lecciones.md: reglas que Qwen redacta y reescribe tras cada vuelta a partir de esos resultados."""

    def __init__(self, log, ejecucion):
        os.makedirs(MEMORIA, exist_ok=True)
        self.f_exp = os.path.join(MEMORIA, "experiencias.jsonl")
        self.f_lec = os.path.join(MEMORIA, "lecciones.md")
        self.log, self.ejecucion = log, ejecucion
        self.lecciones = []
        if os.path.exists(self.f_lec):
            self.lecciones = [l[2:].strip() for l in open(self.f_lec, encoding="utf-8")
                              if l.startswith("- ") and _leccion_vigente(l)]
        self.previas = []
        if os.path.exists(self.f_exp):
            for l in open(self.f_exp, encoding="utf-8"):
                try:
                    self.previas.append(json.loads(l))
                except Exception:
                    pass
        log(f"Memoria: {len(self.lecciones)} lecciones y {len(self.previas)} experiencias de ejecuciones anteriores "
            f"(en {MEMORIA})")

    @staticmethod
    def _ops_corto(prop):
        """Descripcion en palabras (sin JSON, para que el modelo no la copie como respuesta)."""
        def num(v):
            try:
                return "(" + ", ".join(f"{float(x):.0f}" for x in v) + ")"
            except Exception:
                return str(v)
        res = []
        for o in (prop or {}).get("operaciones", []) or []:
            if not isinstance(o, dict):
                continue
            fs = []
            for f in o.get("formas") or []:
                if not isinstance(f, dict):
                    continue
                t = str(f.get("forma"))
                if "centro" in f:
                    t += f" en {num(f['centro'])}"
                if "origen" in f:
                    t += f" desde {num(f['origen'])} hacia {num(f.get('normal', []))} prof {f.get('profundidad')}"
                for c in ("tamano", "radio", "radio1", "radio2", "altura", "longitud", "ancho"):
                    if c in f:
                        t += f" {c} {num(f[c]) if isinstance(f[c], list) else f[c]}"
                if "puntos" in f:
                    try:
                        P = np.asarray(f["puntos"], float)
                        t += f" perfil de {len(P)} puntos de {np.ptp(P[:, 0]):.0f}x{np.ptp(P[:, 1]):.0f} mm"
                    except Exception:
                        pass
                fs.append(t)
            if o.get("tipo") == "desplazar_cara":
                fs.append(f"cara cerca de {num(o.get('cerca_de', []))} distancia {o.get('distancia')}")
            res.append(f"{o.get('tipo')} " + " + ".join(fs))
        return "; ".join(res)

    def texto(self):
        """Bloque para el prompt fijo: lecciones y ultimas experiencias de ejecuciones anteriores."""
        if not self.lecciones and not self.previas:
            return ""
        partes = ["LO QUE HAS APRENDIDO EN EJECUCIONES ANTERIORES (memoria en disco):"]
        if self.lecciones:
            partes.append("Tus lecciones:\n" + "\n".join(f"- {l}" for l in self.lecciones))
        dif = self.zonas_dificiles()
        if dif:
            partes.append("ZONAS DONDE TE HAS ATASCADO ANTES (varios intentos rechazados en el mismo sitio). Si vuelves a "
                          "una, cambia de forma o de tamano respecto a lo que fallo, y pruebalo con probar_cambio:\n" + "\n".join(dif))
        prev = [e for e in self.previas if e.get("ejecucion") != self.ejecucion][-8:]
        if prev:
            partes.append("Ultimas experiencias (solo como referencia; NO las copies como respuesta):\n" + "\n".join(
                f"- {e['propuesta'][:160]} => {e['resultado'][:170]}" for e in prev))
        return "\n".join(partes)

    def zonas_dificiles(self, minimo=2):
        """Resumen objetivo de las zonas con varios rechazos en ejecuciones anteriores (sale del registro, no de la IA)."""
        import re
        grupos = []
        for e in self.previas:
            if "RECHAZADA" not in e.get("resultado", "") and "DESCARTADA" not in e.get("resultado", ""):
                continue
            m = re.search(r"(?:desde|en) \((-?[\d.]+), (-?[\d.]+), (-?[\d.]+)\)", e.get("propuesta", ""))
            if not m:
                continue
            c = np.array([float(x) for x in m.groups()])
            for g in grupos:
                if np.linalg.norm(g["c"] - c) < ZONA_MM:
                    g["n"] += 1; g["tipos"].add(_tipo_fallo(e["resultado"])); g["ultimo"] = e
                    break
            else:
                grupos.append(dict(c=c, n=1, tipos={_tipo_fallo(e["resultado"])}, ultimo=e))
        return [f"- cerca de ({g['c'][0]:.0f}; {g['c'][1]:.0f}; {g['c'][2]:.0f}): {g['n']} rechazos por "
                f"{', '.join(sorted(g['tipos']))}; el ultimo fue: {g['ultimo']['propuesta'][:110]}"
                for g in sorted(grupos, key=lambda g: -g["n"]) if g["n"] >= minimo][:6]

    def guardar(self, n, masa_partida, prop, resultado):
        e = dict(ejecucion=self.ejecucion, iteracion=n, fecha=ahora(), masa_partida_kg=masa_partida,
                 propuesta=self._ops_corto(prop), analisis=str((prop or {}).get("analisis", ""))[:400],
                 resultado=resultado)
        with open(self.f_exp, "a", encoding="utf-8") as f:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")

    def actualizar_lecciones(self, n, suceso):
        actuales = "\n".join(f"- {l}" for l in self.lecciones) or "(ninguna todavia)"
        mensajes = [dict(role="system", content=PROMPT_LECCIONES),
                    dict(role="user", content=f"LECCIONES ACTUALES:\n{actuales}\n\nLO QUE ACABA DE PASAR (iteracion {n}):\n"
                                              f"{suceso}\n\nDevuelve la lista de lecciones actualizada.")]
        try:
            texto = chat_en_directo(MODELO, mensajes, self.log, f"{MODELO} actualiza sus lecciones", format="json",
                                    options=dict(num_ctx=CTX, temperature=0.3))
            nuevas = json.loads(texto).get("lecciones")
            if not isinstance(nuevas, list):
                raise ValueError("sin lista")
            nuevas = [str(l).strip().replace("\n", " ")[:240] for l in nuevas
                      if str(l).strip() and _leccion_vigente(str(l))][:MAX_LECCIONES]
            if not nuevas:
                raise ValueError("lista vacia")
        except Exception as e:
            self.log(f"  (no se actualizan las lecciones: {type(e).__name__}; se conservan las anteriores)")
            return
        self.lecciones = nuevas
        if getattr(self, "avisos", None):
            self.avisos.texto(f"Iteracion {n}: lecciones actualizadas", "\n".join(f"• {l}" for l in nuevas)[:3500], 0x6A1B9A,
                              canal="razonamiento")
        with open(self.f_lec, "w", encoding="utf-8") as f:
            f.write(f"# Lecciones de Qwen (actualizado {datetime.datetime.now():%Y-%m-%d %H:%M}, ejecucion {self.ejecucion}, "
                    f"iteracion {n})\n\n" + "\n".join(f"- {l}" for l in nuevas) + "\n")
        self.log.bloque("LECCIONES GUARDADAS EN memoria\\lecciones.md", "\n".join(f"- {l}" for l in nuevas), "36")


# ---------------------------------------------------------------- Discord
def _ruta_git():
    """git no siempre esta en el PATH de Windows (solo en el de Git Bash): se busca en las rutas tipicas."""
    import shutil
    for c in (shutil.which("git"), r"C:\Program Files\Git\cmd\git.exe",
              r"C:\Program Files\Git\mingw64\bin\git.exe", r"C:\Program Files (x86)\Git\cmd\git.exe"):
        if c and os.path.exists(c):
            return c
    return "git"


class GitHub:
    """Sube a GitHub (repositorio del proyecto) la carpeta del optimizador tras cada iteracion: sirve de almacenamiento.
    Solo hace commit de optimizador_ia/ y .gitignore (no toca otros cambios del proyecto); los secretos y los ficheros
    pesados estan en .gitignore. Va en un hilo aparte para no frenar el bucle; si falla, se apunta y se reintenta en
    la siguiente subida."""

    RUTAS = ["optimizador_ia", ".gitignore"]

    def __init__(self, log, activo=True):
        import threading
        self.log, self.activo = log, activo
        self.cerrojo = threading.Lock()
        self.hilo = None
        if activo:
            try:
                self._git("rev-parse", "--is-inside-work-tree")
            except Exception as e:
                self.log(f"(GitHub desactivado: {e})")
                self.activo = False

    def _git(self, *args, timeout=300):
        import subprocess
        r = subprocess.run([_ruta_git(), *args], cwd=RAIZ, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace")
        if r.returncode != 0:
            raise RuntimeError(f"git {args[0]}: {(r.stderr or r.stdout).strip()[-300:]}")
        return r.stdout

    def _subir(self, mensaje):
        with self.cerrojo:
            try:
                self._git("add", "-A", "--", *self.RUTAS)
                if not self._git("diff", "--cached", "--name-only", "--", *self.RUTAS).strip():
                    return
                self._git("commit", "-q", "-m", mensaje, "--", *self.RUTAS)
                self._git("push", "-q", timeout=600)
                self.log(f"  GitHub: subido ({mensaje})")
            except Exception as e:
                self.log(f"  (GitHub: no se pudo subir: {e}; se reintenta en la siguiente)")

    def subir(self, mensaje):
        import panel, importlib                      # datos del panel web publico (panel/, GitHub Pages)
        importlib.reload(panel)                      # un arreglo del panel vale sin reiniciar la optimizacion
        panel.exportar(self.log)
        if not self.activo:
            return
        import threading
        self.hilo = threading.Thread(target=self._subir, args=(mensaje,), daemon=True)
        self.hilo.start()

    def esperar(self, segundos=600):
        if self.hilo is not None:
            self.hilo.join(segundos)


class Avisos:
    """Mensajes a Discord, cada tipo en su canal (webhooks en discord_webhooks.json; si falta uno, va a 'todo'):
      estado        UN mensaje que se edita: masa, tension, fase, iteracion (lo que se mira desde el movil)
      mejoras       solo los cambios ACEPTADOS, con su imagen
      ejecuciones   canal de FORO: un post por ejecucion con todas sus iteraciones, el resumen y el STL final
      alertas       caidas, errores, ejecucion terminada o que no arranca
      razonamiento  el detalle: herramientas de Qwen, ajustes automaticos, rechazos, lecciones (agrupado)
    Y ademas el estado en vivo en el mensaje del boton de la app (bot de Discord)."""
    PANEL = "https://hugiko.github.io/msd-soporte-optimizacion/"
    J_KG, J_MPA = 2.187, 199.5

    def __init__(self, log, prueba=False, mensaje_app=None, ejecucion=""):
        self.log = log
        self.n = None
        self.ejecucion = ejecucion
        self.hilo = None
        self.razones = []
        self.img_estado = None
        self.vivo = dict(iteracion=0, masa=None, metrica=None, fase="arrancando", decision="", terminado=False)
        try:
            import discord_notify
            hooks = json.load(open(os.path.join(RAIZ, "discord_webhooks.json"), encoding="utf-8-sig"))
            self.n = discord_notify.DiscordNotifier(
                {k: hooks.get(k) for k in ("todo", "estado", "mejoras", "ejecuciones", "alertas", "razonamiento")},
                os.path.join(AQUI, "discord_estado.json"), log, prefix="[PRUEBA] " if prueba else "")
        except Exception as e:
            log(f"(Discord desactivado: {type(e).__name__})")
        self.app = None
        if mensaje_app:
            try:
                cfg = json.load(open(os.path.join(AQUI, "discord_bot.json"), encoding="utf-8-sig"))
                if cfg.get("webhook_app"):
                    self.app = (cfg["webhook_app"].rstrip("/"), str(mensaje_app))
            except Exception:
                pass

    # ------------------------------------------------------------------ envio
    def _canal(self, c):
        return c if self.n and c in self.n.hooks else "todo"

    def _enviar(self, canal, titulo, color, campos=(), descripcion="", imagen=None, archivos=(), contenido=None):
        if not self.n:
            return
        c = self._canal(canal)
        emb = dict(title=(self.n.prefix + titulo)[:256], color=color, fields=list(campos), description=descripcion[:4000],
                   timestamp=datetime.datetime.utcnow().isoformat())
        files = [f for f in archivos if f and os.path.exists(f)]
        if imagen and os.path.exists(imagen):
            emb["image"] = dict(url=f"attachment://{os.path.basename(imagen)}")
            files = [imagen] + files
        payload = dict(embeds=[emb])
        if contenido:
            payload["content"] = contenido[:1900]
        hilo = None
        if c == "ejecuciones" and self.ejecucion:
            hilo = (f"hilo_{self.ejecucion}", self.hilo or f"Ejecucion {self.ejecucion}")
        self.n.q.put((c, payload, files, None, hilo))

    # ------------------------------------------------------------------ tipos de mensaje
    def inicio(self, titulo, descripcion, masa, metrica):
        """Abre el post de esta ejecucion en el foro (su nombre lleva la pieza de partida)."""
        self.hilo = f"{self.ejecucion} · desde {masa:.4f} kg / {metrica:.0f} MPa"
        self._enviar("ejecuciones", titulo, 0x1F6FB5, descripcion=descripcion + f"\n\n[Panel en directo]({self.PANEL})")

    def iteracion(self, titulo, color, campos, descripcion, imagen):
        self.vaciar_razonamiento()
        self._enviar("ejecuciones", titulo, color, campos, descripcion, imagen)
        if "ACEPTADA" in titulo:
            # en #mejoras, solo lo esencial: que cambio, cuanto y por que (sin el contraste largo)
            corto = descripcion.split("\n**PREDICCION")[0].split("\n**Prediccion")[0][:1500]
            self._enviar("mejoras", titulo.replace("Iteracion", f"{self.ejecucion} · it"), color, campos, corto, imagen)

    def texto(self, titulo, descripcion, color=0x1F6FB5, canal="ejecuciones"):
        self._enviar(canal, titulo, color, descripcion=descripcion)

    def alerta(self, titulo, descripcion, color=0xC0392B):
        self._enviar("alertas", titulo, color, descripcion=f"**Ejecucion {self.ejecucion}**\n" + descripcion)

    def razonar(self, titulo, texto):
        """El detalle va agrupado: un mensaje cada ~3500 caracteres o al acabar la iteracion."""
        if not self.n or "razonamiento" not in self.n.hooks:
            return
        trozo = f"**{titulo[:120]}**\n{texto.strip()[:1200]}"
        if sum(len(r) for r in self.razones) + len(trozo) > 3600:
            self.vaciar_razonamiento()
        self.razones.append(trozo)

    def vaciar_razonamiento(self):
        if self.razones:
            self._enviar("razonamiento", f"{self.ejecucion} · it {self.vivo['iteracion']}", 0x546E7A,
                         descripcion="\n\n".join(self.razones))
            self.razones = []

    def archivo(self, titulo, descripcion, ruta):
        if ruta and os.path.exists(ruta) and os.path.getsize(ruta) < 9.5e6:
            self._enviar("ejecuciones", titulo, 0x1E3A5F, descripcion=descripcion, archivos=[ruta])

    def estado(self, fase=None, **k):
        """Actualiza el mensaje unico de #estado (se edita, no se repite)."""
        if fase:
            self.vivo["fase"] = fase
        self.vivo.update({c: v for c, v in k.items() if v is not None})
        if not self.n or "estado" not in self.n.hooks:
            return
        v = self.vivo
        campos = []
        if v["masa"]:
            dg = (v["masa"] - self.J_KG) * 1000
            campos += [dict(name="Masa", value=f"**{v['masa']:.4f} kg**\n{dg:+.1f} g ({dg / self.J_KG / 10:+.1f} %) frente a J", inline=True),
                       dict(name="Von Mises max.", value=f"**{v['metrica']:.1f} MPa**\nmargen {ev.LIMITE - v['metrica']:.1f} MPa hasta 215", inline=True)]
        campos += [dict(name="Iteracion", value=str(v["iteracion"]), inline=True),
                   dict(name="Ahora", value=str(v["fase"])[:300] or "-", inline=False)]
        if v["decision"]:
            campos.append(dict(name="Ultima decision", value=str(v["decision"])[:300], inline=False))
        emb = dict(title=f"Optimizador Soporte 6 · {'terminado' if v['terminado'] else 'en marcha'}",
                   url=self.PANEL, color=0x1E3A5F if v["terminado"] else 0x1A9850, fields=campos,
                   description=f"Ejecucion {self.ejecucion} · [panel en directo]({self.PANEL})",
                   footer=dict(text="Se edita solo · resultado experimental: verificar en Workbench"),
                   timestamp=datetime.datetime.utcnow().isoformat())
        files = []
        if self.img_estado and os.path.exists(self.img_estado):
            emb["image"] = dict(url=f"attachment://{os.path.basename(self.img_estado)}")
            files = [self.img_estado]
        self.n.q.put(("estado", dict(embeds=[emb]), files, "estado_mensaje_id", None))

    def app_estado(self, iteracion, masa, metrica, decision, imagen=None, terminado=False):
        if imagen:
            self.img_estado = imagen
        self.vivo["iteracion"] = iteracion
        if decision.startswith("Iteracion") or terminado:
            self.vivo["decision"] = decision
        calculando = "alculando" in decision            # la masa de una pieza que se esta calculando no es la actual
        try:
            self.estado(fase=decision, masa=None if calculando else (masa or None),
                        metrica=None if calculando else (metrica or None), terminado=terminado)
        except Exception as e:                             # noqa: BLE001
            self.log(f"  (Discord estado: {type(e).__name__})")
        """Edita el mensaje '!optimizar' que envio la app (mismo webhook dedicado): la app lo consulta cada 5 s."""
        if not self.app:
            return
        url, mid = self.app
        emb = dict(title="Optimizacion con IA local" + (" - terminada" if terminado else " - en marcha"),
                   color=0x1E3A5F, fields=[dict(name="Iteración", value=str(iteracion), inline=True),
                                           dict(name="Masa", value=f"{masa:.4f} kg", inline=True),
                                           dict(name="Métrica", value=f"{metrica:.1f} MPa", inline=True),
                                           dict(name="Decisión", value=decision[:1000], inline=False)])
        files = []
        if imagen and os.path.exists(imagen):
            emb["image"] = dict(url=f"attachment://{os.path.basename(imagen)}")
            files = [imagen]
        payload = dict(embeds=[emb], attachments=[{"id": i, "filename": os.path.basename(f)} for i, f in enumerate(files)])
        try:
            fh = [open(f, "rb") for f in files]
            mp = {"payload_json": (None, json.dumps(payload), "application/json")}
            for i, (f, p) in enumerate(zip(fh, files)):
                mp[f"files[{i}]"] = (os.path.basename(p), f)
            r = requests.patch(f"{url}/messages/{mid}", files=mp, timeout=60)
            for f in fh:
                f.close()
            if not r.ok:
                self.log(f"  (app: no se pudo actualizar el estado [codigo {r.status_code}])")
        except Exception as e:
            self.log(f"  (app: {type(e).__name__})")

    def fin(self):
        if self.n:
            self.vaciar_razonamiento()
            self.n.flush()


# ---------------------------------------------------------------- bucle
def puerta_workbench(pasos, n, log, avisos):
    """Juez final de un paso aceptado por MAPDL: la pieza en CAD (SpaceClaim, incremental en cad_vivo/) calculada en
    Workbench con las condiciones de la J. Devuelve el resultado (cumple = metrica de Workbench <= 215 MPa), o None
    si la comprobacion no se ha podido hacer (error del programa: no se bloquea el optimizador)."""
    try:
        import cad_workbench as cw
        guardar_estado(fase=f"comprobacion en Workbench (it {n})")
        log(f"  comprobacion en Workbench de la pieza de la it {n} (CAD incremental + malla + calculo, unos 5-15 min)")
        r = cw.comprobar(pasos, os.path.join(AQUI, "cad_vivo"), os.path.join(AQUI, "cad_vivo", "cad_workbench.log"))
        if r.get("ok"):
            log(f"  Workbench: {r['metrica_MPa']:.1f} MPa en {r['max_xyz']}, {r['masa_kg']:.4f} kg -> "
                f"{'cumple' if r['cumple'] else 'NO cumple'}")
        else:
            log("  Workbench no ha podido mallar la pieza en CAD ni moviendo las herramientas: no vale")
        return r
    except Exception:
        log("  ERROR en la comprobacion en Workbench (no se tiene en cuenta):\n" + traceback.format_exc())
        avisos.alerta("Error en la comprobacion en Workbench (el optimizador sigue)", traceback.format_exc()[-1200:])
        return None


def partida_verificada(receta, log, avisos):
    """La pieza de partida debe valer en Workbench. Si sus ultimos pasos no se comprobaron (ejecuciones antiguas o
    pasos automaticos de antes de que tambien pasaran el juez), se comprueba la receta entera y, si no cumple, se
    busca por biseccion el prefijo mas largo que cumple (entre el ultimo paso ya verificado y el final).
    Devuelve el numero de pasos que se quedan (len(receta) si vale toda), o None si no se pudo comprobar."""
    k = max((i + 1 for i, p in enumerate(receta) if p.get("workbench_MPa") is not None), default=0)
    if k == len(receta):
        return k
    log(f"La pieza de partida tiene {len(receta) - k} paso(s) sin comprobar en Workbench (del {k + 1} al {len(receta)}): se comprueba")

    def prueba(j):
        r = puerta_workbench(receta[:j], f"partida {j} pasos", log, avisos)
        if r is None:
            raise RuntimeError("comprobacion no disponible")
        if r.get("ok") and r.get("cumple"):
            receta[j - 1]["workbench_MPa"] = r["metrica_MPa"]
            return True
        return False

    try:
        if prueba(len(receta)):
            return len(receta)
        bien, mal = k, len(receta)
        while mal - bien > 1:
            mitad = (bien + mal) // 2
            if prueba(mitad):
                bien = mitad
            else:
                mal = mitad
        log(f"  Workbench: valen los {bien} primeros pasos; se descartan los {len(receta) - bien} siguientes")
        return bien
    except RuntimeError:
        log("  no se pudo comprobar la pieza de partida en Workbench: se sigue con ella tal cual")
        return None


def cargar_paso(receta, j, pieza_J, val):
    """Solido, carpeta de calculo y metricas de la pieza que deja el paso j de la receta (j = 0: la J)."""
    if j == 0:
        return pieza_J, os.path.dirname(VALIDACION), val
    p = receta[j - 1]
    it_dir = os.path.join(AQUI, "runs", p["ejecucion"], f"{p['iteracion']:03d}")
    carpeta = os.path.join(it_dir, "calculo_fino" if os.path.isdir(os.path.join(it_dir, "calculo_fino")) else "calculo")
    import pyvista as pv
    mm = pv.read(os.path.join(it_dir, "pieza.stl"))
    s = go.desde_malla(np.asarray(mm.points, float), np.asarray(mm.faces).reshape(-1, 4)[:, 1:])
    return s, carpeta, json.load(open(os.path.join(it_dir, "metricas.json")))


def main():
    if os.name == "nt":
        os.system("")                 # activa los colores ANSI en la consola de Windows
        try:                          # sin modo seleccion (QuickEdit): un clic en la ventana congelaba el optimizador
            import ctypes
            _k = ctypes.windll.kernel32
            _h = _k.GetStdHandle(-10)
            _m = ctypes.c_uint()
            if _k.GetConsoleMode(_h, ctypes.byref(_m)):
                _k.SetConsoleMode(_h, (_m.value & ~0x0040) | 0x0080)
        except Exception:
            pass
    import signal
    def _ctrl_c(*_):
        # Ctrl+C en la consola se usa a menudo para COPIAR texto: no debe parar una optimizacion de horas
        print("\n\033[33m(Ctrl+C ignorado: para copiar texto no pasa nada. Para parar la optimizacion ejecuta "
              "parar_optimizacion.bat o cierra esta ventana)\033[0m", flush=True)
    signal.signal(signal.SIGINT, _ctrl_c)
    ap = argparse.ArgumentParser()
    ap.add_argument("--iteraciones", type=int, default=300)
    ap.add_argument("--sin-mejora", type=int, default=12)
    ap.add_argument("--horas", type=float, default=24.0)
    ap.add_argument("--mensaje-app", default=None)
    ap.add_argument("--prueba", action="store_true")
    ap.add_argument("--relanzado", type=int, default=0, help=argparse.SUPPRESS)   # lo pone vigilante.py tras una caida
    ap.add_argument("--sin-github", action="store_true", help="no subir los resultados a GitHub")
    ap.add_argument("--modelo", default=None, help="modelo de Ollama que propone (por defecto MODELO)")
    ap.add_argument("--sin-herramientas", dest="herramientas", action="store_false",
                    help="la IA propone sin poder medir ni probar cambios antes")
    ap.add_argument("--sin-acabado", dest="acabado", action="store_false",
                    help="no redondear las esquinas vivas de la pieza cortada (suavizado.py)")
    ap.add_argument("--acabado", dest="acabado", action="store_true")
    ap.set_defaults(acabado=ACABADO_POR_DEFECTO)
    ap.add_argument("--sin-eso", dest="eso", action="store_false",
                    help="sin el paso automatico ESO (quitar el material menos cargado sin preguntar a la IA)")
    ap.add_argument("--sin-ampliar", dest="ampliar", action="store_false",
                    help="sin la ampliacion automatica de los recortes aceptados")
    ap.add_argument("--desde-J", dest="desde_J", action="store_true",
                    help="empezar de la pieza J en vez de continuar desde la mejor pieza de la ejecucion anterior")
    ap.add_argument("--sin-workbench", dest="cad", action="store_false",
                    help="no comprobar en Workbench (CAD + calculo) cada paso aceptado")
    a = ap.parse_args()
    global MODELO, CTX
    if a.modelo:
        MODELO = a.modelo
    for clave, c in CTX_POR_MODELO.items():
        if clave in MODELO:
            CTX = c

    fecha = datetime.datetime.now().strftime("%Y-%m-%d_%H%M")
    base = os.path.join(AQUI, "runs", fecha)
    os.makedirs(base, exist_ok=True)
    log = Registro(base)
    if os.path.exists(PARAR):
        os.remove(PARAR)
    guardar_estado(en_marcha=True, carpeta=base, iteracion=0, iteraciones=a.iteraciones, inicio=fecha, fase="arrancando")
    avisos = Avisos(log, a.prueba, a.mensaje_app, ejecucion=fecha)
    log.espejo = avisos.razonar
    if a.relanzado:
        log(f"*** El optimizador se cayo de golpe (fallo de memoria en una libreria nativa) y el vigilante lo ha "
            f"relanzado (caida {a.relanzado}); continua desde la mejor pieza guardada")
        avisos.alerta("Optimizador relanzado tras una caida",
                     f"El proceso se cerro de golpe (fallo nativo, caida {a.relanzado}). Se ha relanzado solo y continua "
                     "desde la mejor pieza guardada.", color=0xE67E22)
    github = GitHub(log, activo=not a.sin_github)
    t_ini = time.time()
    try:
        if not (os.path.exists(VALIDACION) and os.path.exists(ev.CALIBRACION)):
            raise SystemExit("El evaluador no esta validado ni calibrado con la pieza J: ejecuta evaluador.py primero")
        val = json.load(open(VALIDACION))
        cal = json.load(open(ev.CALIBRACION))
        if abs(val["masa_cad_kg"] - 2.187) > 0.05 * 2.187:
            raise SystemExit(f"La masa de la J ({val['masa_cad_kg']:.4f} kg) no reproduce la del informe: no se arranca el bucle")
        if not (0.70 <= cal["k_normal"] <= 1.05 and 0.70 <= cal["k_fina"] <= 1.05):
            raise SystemExit(f"Factores de calibracion fuera de lo razonable ({cal}): no se arranca el bucle")
        log(f"Evaluador calibrado con la J: k normal {cal['k_normal']:.3f} ({cal['metrica_J_normal']:.1f} MPa en bruto), "
            f"k fina {cal['k_fina']:.3f} ({cal['metrica_J_fina']:.1f} MPa en bruto) -> 199,5 MPa del informe")
        ocupado = ansys_ocupado()
        if ocupado:
            raise SystemExit(f"Ansys ya esta abierto ({', '.join(ocupado)}); la licencia Student solo admite una sesion. Cierralo y vuelve a lanzar.")
        if not ollama_listo(log):
            raise SystemExit("Ollama no responde")

        pieza = ev.cargar_pieza_J()
        ref = go.Referencia(pieza, ev.PERNOS, ev.BULON_C, ev.BULON_EJE, ev.BULON_R, val["z_asientos"],
                            franjas=ev.condiciones_J()["franjas"])
        log(f"Pieza J: {go.masa_kg(pieza):.4f} kg; {len(ref.puntos)} puntos protegidos (taladros, asientos, bulon)")

        # estado actual: la mejor pieza de la ejecucion anterior (o la J con su calculo de validacion)
        if a.desde_J:
            log("Se parte de la pieza J (--desde-J)")
            solido0, carpeta0, met0, receta = pieza, os.path.dirname(VALIDACION), val, []
        else:
            solido0, carpeta0, met0, receta = pieza_de_partida(pieza, val, base, log, ref)
            if carpeta0 is None:
                # pieza reconstruida con las reglas actuales: se calcula antes de seguir (iteracion 000)
                it0 = os.path.join(base, "000"); os.makedirs(it0, exist_ok=True)
                go.a_polydata(solido0).save(os.path.join(it0, "pieza.stl"))
                try:
                    m_r = ev.evaluar(solido0, os.path.join(it0, "calculo"), logfile=log.path)
                except Exception as e:
                    m_r = None
                    log(f"  fallo el calculo de la pieza reconstruida ({e})")
                if m_r is not None and m_r["metrica_MPa"] <= ev.LIMITE:
                    json.dump(m_r, open(os.path.join(it0, "metricas.json"), "w"), indent=1)
                    receta[-1] = dict(receta[-1], ejecucion=os.path.basename(base), iteracion=0,
                                      masa_kg=m_r["masa_cad_kg"], metrica_MPa=m_r["metrica_MPa"])
                    solido0, carpeta0, met0 = solido0, os.path.join(it0, "calculo"), m_r
                    log(f"Se continua desde la pieza reconstruida: {m_r['masa_cad_kg']:.4f} kg, {m_r['metrica_MPa']:.1f} MPa")
                else:
                    log("  la pieza reconstruida no vale (supera el limite o no se pudo calcular): se parte de la J")
                    solido0, carpeta0, met0, receta = pieza, os.path.dirname(VALIDACION), val, []
            if a.cad and receta:
                j = partida_verificada(receta, log, avisos)
                if j is not None and j < len(receta):
                    try:
                        solido0, carpeta0, met0 = cargar_paso(receta, j, pieza, val)
                        receta = receta[:j]
                        log(f"Se continua desde la pieza de {j} pasos (verificada en Workbench): "
                            f"{met0['masa_cad_kg']:.4f} kg, {met0['metrica_MPa']:.1f} MPa")
                    except Exception as e:
                        log(f"  no se pudo cargar la pieza de {j} pasos ({type(e).__name__}: {e}): se parte de la J")
                        solido0, carpeta0, met0, receta = pieza, os.path.dirname(VALIDACION), val, []
        if a.acabado and receta and not any(p.get("automatico") == "acabado" for p in receta):
            solido0, carpeta0, met0 = acabado_heredada(solido0, carpeta0, met0, pieza, receta, ref, base, log)
        actual = dict(solido=solido0, carpeta=carpeta0, metricas=met0, n=0)
        mejor_masa = val["masa_cad_kg"]
        historial, sin_mejora, n = [], 0, 0
        ya_rechazados = {}          # firma geometrica de cada cambio rechazado -> motivo (para que no los repita)
        if receta:   # la cadena heredada queda ya en esta ejecucion: la siguiente continuara aunque esta no mejore
            json.dump(dict(partida="pieza J (Workbench SYS-9)", reglas=REGLAS_VERSION, condiciones=CONDICIONES_VERSION, pasos=receta), open(os.path.join(base, "mejor_receta.json"), "w", encoding="utf-8"),
                      indent=1, ensure_ascii=False)
            go.a_polydata(solido0).save(os.path.join(base, "mejor_pieza.stl"))
        memoria = Memoria(log, fecha)
        memoria.avisos = avisos
        avisos.inicio("Inicio de la ejecucion",
                     f"Modelo {MODELO}. Pieza de partida ({'J' if not receta else str(len(receta)) + ' pasos aceptados desde la J'}): "
                     f"{met0['masa_cad_kg']:.4f} kg, metrica {met0['metrica_MPa']:.1f} MPa "
                     f"(limite {ev.LIMITE:.0f}). Hasta {a.iteraciones} iteraciones. Pasos automaticos: "
                     f"{'ESO' if a.eso else 'sin ESO'}, {'ampliacion' if a.ampliar else 'sin ampliacion'}.",
                     met0["masa_cad_kg"], met0["metrica_MPa"])
        avisos.app_estado(0, met0["masa_cad_kg"], met0["metrica_MPa"], "Arrancando: la IA estudia la pieza de partida")

        errores_seguidos = 0
        resultados_g = []          # masa ganada por iteracion calculada (para ver si los recortes se agotan)
        tipos_usados = []          # tipos de operacion de cada propuesta calculada
        # pasos automaticos sin IA (automatico.py): ESO y amplificacion de los recortes aceptados
        eso = dict(k=ESO_K0, pausa=0, vetadas=set(), tam=10.0, activo=a.eso)
        turno = dict(ultimo_auto=False)
        ampl = dict(ops=None, veces=0)

        def calcular_auto(nuevo, ops, etiqueta, analisis):
            """Calcula una pieza generada por un paso automatico y decide (mismo criterio que las propuestas de la IA)."""
            nonlocal actual, n
            m0 = actual["metricas"]
            if a.acabado:
                nuevo = acabado_sin_esquinas(nuevo, actual["solido"], ref, log)
            n += 1
            it = os.path.join(base, f"{n:03d}")
            os.makedirs(it, exist_ok=True)
            prop = dict(analisis=analisis, operaciones=ops, automatico=etiqueta)
            json.dump(prop, open(os.path.join(it, "ia.json"), "w", encoding="utf-8"), indent=1, ensure_ascii=False)
            dm_prev = (go.masa_kg(nuevo) - m0["masa_cad_kg"]) * 1000
            log(f"=== Iteracion {n} ({etiqueta}, sin IA): pieza actual {m0['masa_cad_kg']:.4f} kg, {m0['metrica_MPa']:.1f} MPa; "
                f"{len(ops)} recorte(s), {dm_prev:+.1f} g")
            log.bloque(f"PASO AUTOMATICO: {etiqueta}", analisis + "\n" + "\n".join(f"- {o.get('zona', '')}" for o in ops), "36")
            step = os.path.join(it, "pieza.stl")
            go.a_polydata(nuevo).save(step)
            guardar_estado(iteracion=n, fase=f"{etiqueta}: calculando con MAPDL")
            avisos.app_estado(n, go.masa_kg(nuevo), m0["metrica_MPa"], f"{etiqueta}: calculando")
            while ansys_ocupado():
                log("  Ansys esta abierto: se espera a que se cierre para calcular (licencia de una sesion)")
                time.sleep(60)
            try:
                m = ev.evaluar(nuevo, os.path.join(it, "calculo"), logfile=log.path)
                carpeta_calc = os.path.join(it, "calculo")
                if m["metrica_MPa"] <= ev.LIMITE and ev.LIMITE - m["metrica_MPa"] < MARGEN_FINA:
                    log("  cerca del limite: confirmacion con malla fina")
                    m = ev.evaluar(nuevo, os.path.join(it, "calculo_fino"), fina=True, punto_max=m["candidatos_xyz"], logfile=log.path)
                    carpeta_calc = os.path.join(it, "calculo_fino")
            except Exception as e:
                log(f"  fallo del calculo: {e}")
                json.dump(dict(decision="FALLO DEL CALCULO", historial=f"it {n} ({etiqueta}): fallo del calculo"),
                          open(os.path.join(it, "decision.json"), "w", encoding="utf-8"), indent=1, ensure_ascii=False)
                return False, None
            img = ev.imagen(carpeta_calc, f"Iteracion {n} ({etiqueta})", os.path.join(it, "vonmises.png"))
            json.dump(m, open(os.path.join(it, "metricas.json"), "w"), indent=1)
            dm = m["masa_cad_kg"] - m0["masa_cad_kg"]
            acepta = m["metrica_MPa"] <= ev.LIMITE and dm * 1000 < -0.1
            r_wb, no_wb = None, ""
            if acepta and a.cad:        # los pasos automaticos pasan el mismo juez que los de la IA
                r_wb = puerta_workbench(receta + [dict(ejecucion=fecha, iteracion=n, operaciones=ops, masa_kg=m["masa_cad_kg"],
                                                       metrica_MPa=m["metrica_MPa"], automatico=etiqueta)], n, log, avisos)
                if r_wb is not None and not r_wb.get("cumple"):
                    acepta = False
                    no_wb = (f"DESCARTADA (Workbench da {r_wb['metrica_MPa']:.0f} MPa en {r_wb['max_xyz']})" if r_wb.get("ok")
                             else "DESCARTADA (no se puede mallar en Workbench)")
            decision = "ACEPTADA" if acepta else (no_wb or ("DESCARTADA (supera 215 MPa)" if m["metrica_MPa"] > ev.LIMITE else "DESCARTADA"))
            log(f"  {decision}: {m['masa_cad_kg']:.4f} kg ({dm * 1000:+.1f} g), {m['metrica_MPa']:.1f} MPa (maximo en {m['max_xyz']})")
            texto_h = (f"it {n}: {decision} [{etiqueta}, paso automatico del programa, no tuyo]: masa {dm * 1000:+.1f} g, "
                       f"{m0['metrica_MPa']:.1f} -> {m['metrica_MPa']:.1f} MPa (maximo en {m['max_xyz']}). Recortes en: "
                       + "; ".join(str(o.get("zona", "")) for o in ops)[:400])
            historial.append(texto_h)
            if acepta:
                actual = dict(solido=nuevo, carpeta=carpeta_calc, metricas=m, n=n)
                shutil.copy(step, os.path.join(base, "mejor_pieza.stl"))
                receta.append(dict(ejecucion=fecha, iteracion=n, operaciones=ops, masa_kg=m["masa_cad_kg"], metrica_MPa=m["metrica_MPa"],
                                   automatico=etiqueta))
                if r_wb and r_wb.get("ok"):
                    receta[-1]["workbench_MPa"] = r_wb["metrica_MPa"]
                    shutil.copy(r_wb["scdocx"], os.path.join(base, "mejor_pieza_workbench.scdocx"))
                    json.dump(dict(r_wb, iteracion=n), open(os.path.join(base, "cad_workbench.json"), "w"), indent=1)
                json.dump(dict(partida="pieza J (Workbench SYS-9)", reglas=REGLAS_VERSION, condiciones=CONDICIONES_VERSION, pasos=receta),
                          open(os.path.join(base, "mejor_receta.json"), "w", encoding="utf-8"), indent=1, ensure_ascii=False)
            json.dump(dict(decision=decision, historial=texto_h), open(os.path.join(it, "decision.json"), "w", encoding="utf-8"),
                      indent=1, ensure_ascii=False)
            memoria.guardar(n, m0["masa_cad_kg"], prop, texto_h[:700])
            campos = [dict(name="Masa", value=f"{m['masa_cad_kg']:.4f} kg ({dm * 1000:+.1f} g)", inline=True),
                      dict(name="Métrica", value=f"{m['metrica_MPa']:.1f} MPa", inline=True),
                      dict(name="Decisión", value=decision, inline=True)]
            avisos.iteracion(f"Iteracion {n} ({etiqueta}): {decision}", 0x1A9850 if acepta else 0xD73027, campos,
                             f"**Paso automatico (sin IA):** {analisis[:900]}\n**Recortes:** " +
                             "; ".join(str(o.get("zona", "")) for o in ops)[:900], img)
            mm = actual["metricas"]
            avisos.app_estado(n, mm["masa_cad_kg"], mm["metrica_MPa"], f"Iteracion {n} ({etiqueta}): {decision}", img)
            github.subir(f"Optimizador IA {fecha}, iteracion {n} ({etiqueta}): {decision.split(' (')[0].lower()}, "
                         f"{mm['masa_cad_kg']:.4f} kg, {mm['metrica_MPa']:.1f} MPa")
            guardar_estado(masa_kg=mm["masa_cad_kg"], metrica_MPa=mm["metrica_MPa"], ultima_decision=f"{decision} ({etiqueta})")
            return acepta, m

        def preparar_ampliacion(ops, metrica):
            """Tras aceptar un recorte con margen, la siguiente vuelta prueba el mismo recorte mas grande."""
            ok = (a.ampliar and ops and all(isinstance(o, dict) and o.get("tipo") == "restar" for o in ops)
                  and ev.LIMITE - metrica > MARGEN_AUTO)
            ampl.update(ops=ops if ok else None, veces=ampl["veces"] if ok else 0)

        def paso_automatico():
            """Hace un paso automatico si toca. Devuelve True si ha gastado una iteracion."""
            m0 = actual["metricas"]
            margen = ev.LIMITE - m0["metrica_MPa"]
            # 1. amplificacion del ultimo recorte aceptado
            if ampl["ops"] is not None and ampl["veces"] < AMPL_MAX:
                ops_prev, ampl["ops"] = ampl["ops"], None
                guardar_estado(iteracion=n + 1, fase="amplificacion automatica: preparando")
                r = automatico.ampliar(actual["solido"], ops_prev, ref)
                if r is not None:
                    nuevo, ops = r
                    ampl["veces"] += 1
                    acepta, m = calcular_auto(nuevo, ops, "amplificacion",
                                              f"El recorte anterior se acepto con {margen:.0f} MPa de margen: se prueba el mismo con la "
                                              f"seccion {automatico.F_AMPLIAR:.1f} veces mayor (busqueda en linea, intento {ampl['veces']}).")
                    if acepta:
                        preparar_ampliacion(ops, m["metrica_MPa"])
                    else:
                        ampl["veces"] = 0
                    return True
                ampl["veces"] = 0
            # 2. ESO: quitar el material menos cargado
            if not eso["activo"] or margen <= MARGEN_AUTO:
                return False
            if eso["pausa"] > 0:
                eso["pausa"] -= 1
                return False
            guardar_estado(iteracion=n + 1, fase="ESO: buscando el material menos cargado")
            nuevo, ops, claves, notas = automatico.candidatos_eso(actual["solido"], actual["carpeta"], ref, eso["vetadas"],
                                                                  eso["k"], eso["tam"], log=log)
            if not ops:
                log(f"  ESO: no quedan celdas poco cargadas donde quepa un hueco; se deja a la IA ({ESO_PAUSA} vueltas)")
                eso["pausa"] = ESO_PAUSA
                return False
            acepta, m = calcular_auto(
                nuevo, ops, "ESO",
                f"Optimizacion estructural evolutiva (ESO): se quitan las {len(ops)} celdas de 12 mm con menos tension del "
                f"ultimo calculo (por debajo de {automatico.VM_MAX_CELDA:.0f} MPa en todos sus nodos) con huecos de forma pura "
                f"que atraviesan la placa por su direccion mas fina. Margen antes del paso: {margen:.0f} MPa."
                + (f" Ajustes: {' | '.join(notas)[:300]}" if notas else ""))
            if acepta:
                eso["k"] = min(eso["k"] * 2, ESO_K_MAX)
                preparar_ampliacion(ops, m["metrica_MPa"])
            elif m is None:
                eso["pausa"] = ESO_PAUSA
            elif len(ops) == 1:
                eso["vetadas"].update(claves)          # ni solo: esa celda no se puede quitar
                eso["k"] = ESO_K0
            else:
                eso["k"] = max(1, len(ops) // 2)       # tasa evolutiva: la mitad de celdas en el siguiente paso
            if not acepta:
                eso["pausa"] = max(eso["pausa"], 1)    # entre dos intentos fallidos de ESO, una vuelta de la IA
            return True

        while True:
            # una excepcion inesperada en una iteracion no para la optimizacion: se apunta, se espera y se sigue
            # (si falla 3 veces seguidas, algo va mal de verdad y se para)
            try:
                while n < a.iteraciones:
                    if os.path.exists(PARAR):
                        log("Orden de parar recibida"); break
                    if time.time() - t_ini > a.horas * 3600:
                        log("Tiempo maximo alcanzado"); break
                    if sin_mejora >= a.sin_mejora:
                        log(f"{sin_mejora} iteraciones seguidas sin mejora"); break
                    try:
                        # los pasos automaticos (ESO, ampliacion) solo quitan material: se alternan con la IA, que tiene
                        # siempre su turno despues de cada uno para disenar (nervios, refuerzos, cambiar zonas enteras)
                        if not turno["ultimo_auto"] and paso_automatico():
                            turno["ultimo_auto"] = True
                            continue
                        turno["ultimo_auto"] = False
                    except Exception:
                        # un fallo del paso automatico no para nada: se apaga un rato y sigue la IA
                        log("  fallo del paso automatico; se deja a la IA unas vueltas:\n" + traceback.format_exc()[-1500:])
                        eso["pausa"], ampl["ops"] = ESO_PAUSA, None
                    n += 1
                    it = os.path.join(base, f"{n:03d}")
                    os.makedirs(it, exist_ok=True)
                    m0 = actual["metricas"]
                    guardar_estado(iteracion=n, fase="preguntando a la IA", masa_kg=m0["masa_cad_kg"], metrica_MPa=m0["metrica_MPa"])
                    log(f"=== Iteracion {n}: pieza actual {m0['masa_cad_kg']:.4f} kg, {m0['metrica_MPa']:.1f} MPa")
                    avisos.vivo["iteracion"] = n
                    avisos.estado(fase=f"Iteracion {n}: Qwen estudia la pieza y propone un cambio")

                    sup = go.a_polydata(actual["solido"])
                    altas, bajas = zonas(actual["carpeta"], sup, ref=ref)
                    guardar_estado(fase="la IA con vision mira el mapa de tensiones")
                    desc = vision.describir(actual["carpeta"], os.path.join(it, "vision"), log, chat_en_directo)
                    hist = "\n".join(historial[-12:]) or "(ninguno todavia)"
                    usuario = (f"ESTADO ACTUAL: masa {m0['masa_cad_kg']:.4f} kg, metrica {m0['metrica_MPa']:.1f} MPa "
                               f"(margen {ev.LIMITE - m0['metrica_MPa']:.1f} MPa) con el maximo en {m0['max_xyz']}.\n"
                               f"{describir_geometria(sup, m0['z_asientos'])}\n"
                               f"ZONAS QUE MAS TRABAJAN (tension alta: cuidado al quitar material aqui):\n- " + "\n- ".join(altas) +
                               f"\nZONAS QUE MENOS TRABAJAN (vm medio < 25 MPa, candidatas a aligerar):\n- " + ("\n- ".join(bajas) or "(ninguna)") +
                               (f"\nDESCRIPCION DEL MAPA DE TENSIONES (otro modelo que ha mirado las imagenes):\n{desc}" if desc else "") +
                               f"\nHISTORIAL (con tus predicciones frente a los resultados):\n{hist}\n" + sugerencia_diseno(resultados_g, tipos_usados, m0) +
                               "\nPropon la siguiente modificacion.")
                    sistema = RESUMEN_FISICO + "\n\n" + REGLAS + "\n\n" + FORMATO
                    if memoria.texto():
                        sistema += "\n\n" + memoria.texto()
                    mensajes = [dict(role="system", content=sistema),
                                dict(role="user", content=usuario)]
                    if n == 1:
                        log.bloque("INSTRUCCIONES FIJAS PARA QWEN (fisica, reglas, lenguaje, formato y memoria)", mensajes[0]["content"], "90")
                    elif memoria.lecciones:
                        log.bloque("LECCIONES QUE LEE QWEN EN ESTA ITERACION", "\n".join(f"- {l}" for l in memoria.lecciones), "36")
                    log.bloque(f"LO QUE SE LE MANDA A QWEN EN LA ITERACION {n}", usuario)
                    # hasta 4 intentos para que la IA corrija propuestas que no pasan las comprobaciones geometricas
                    nuevo, prop, errores, notas_porque, notas_descartes = None, None, [], [], []
                    herr = None
                    if a.herramientas:
                        import herramientas_ia
                        herr = herramientas_ia.Herramientas(actual["solido"], ref, actual["carpeta"])
                    intentos_fallidos = []
                    fallos_zona = []            # (centro, tipo de fallo) de cada cambio rechazado en esta vuelta
                    zonas_bloqueadas = []       # zonas con 3 fallos en esta vuelta: se cierran para salir del atasco
                    for intento in range(4):
                        try:
                            prop, texto = preguntar_ia(mensajes, log, herr)
                            json.dump(prop, open(os.path.join(it, f"ia{'' if intento == 0 else '_' + str(intento)}.json"), "w", encoding="utf-8"),
                                      indent=1, ensure_ascii=False)
                            # cada cambio se aplica y se valida por separado: los que no cumplen se quitan y los demas siguen
                            s, validas, descartes = actual["solido"], [], []
                            for k, op in enumerate(prop["operaciones"]):
                                firma = json.dumps({c: v for c, v in op.items() if c not in ("zona", "porque", "efecto_esperado", "motivo")},
                                                   sort_keys=True, ensure_ascii=False) if isinstance(op, dict) else str(op)
                                c_op = (_centros_op({"operaciones": [op]}) or [None])[0]
                                if c_op is not None and any(np.linalg.norm(c_op - z) < ZONA_MM for z in zonas_bloqueadas):
                                    descartes.append(f"cambio {k + 1}: esta en una zona donde ya fallaste 3 veces en esta vuelta "
                                                     f"(cerca de {np.round(c_op).tolist()}); queda cerrada hasta la siguiente vuelta")
                                    continue
                                if firma in ya_rechazados:
                                    descartes.append(f"cambio {k + 1}: es IDENTICO a uno que ya propusiste y se rechazo "
                                                     f"({ya_rechazados[firma][:160]}); no lo repitas, cambia de forma, tamano o sitio")
                                    continue
                                try:
                                    op, s2, e_op, notas_aj = go.ajustar(s, op, ref)
                                    if notas_aj:
                                        log.bloque(f"AJUSTE AUTOMATICO DEL CAMBIO {k + 1}", "\n".join(notas_aj) +
                                                   ("\n-> ahora cumple" if not e_op else "\n-> sigue sin cumplir"), "36")
                                        notas_descartes = notas_descartes + notas_aj
                                except go.OperacionInvalida as e:
                                    e_op = [str(e)]
                                except Exception as e:
                                    e_op = [f"el modelador geometrico fallo ({type(e).__name__})"]
                                if e_op:
                                    ya_rechazados[firma] = "; ".join(e_op)
                                    descartes.append(f"cambio {k + 1} ({op.get('zona', '')[:60]}): " + "; ".join(e_op))
                                else:
                                    s = s2
                                    validas.append(op)
                            if descartes and validas:
                                log.bloque("CAMBIOS QUITADOS DE LA PROPUESTA (los demas se calculan)", "\n".join(descartes), "33")
                                notas_descartes = descartes
                            if validas:
                                # siempre las operaciones AJUSTADAS: son las que se calculan y las que reproduce la receta
                                prop = dict(prop, operaciones=validas)
                            errores = [] if validas else descartes
                            if not errores and abs(go.masa_kg(s) - go.masa_kg(actual["solido"])) * 1000 < 0.1:
                                # no se gasta un calculo de MAPDL en una pieza que es la misma
                                errores = [f"la propuesta casi no cambia la pieza ({(go.masa_kg(s) - go.masa_kg(actual['solido'])) * 1000:+.2f} g): "
                                           "tus formas quedan fuera del material o dentro de zonas protegidas (macizo de los "
                                           "pernos, orejetas). Usa medir_material para colocarlas donde hay material"]
                            if not errores:
                                errores, notas_porque = comprobar_porque(prop, actual["solido"], s,
                                                                         os.path.join(actual["carpeta"], "campos.npz"))
                        except go.OperacionInvalida as e:
                            errores = [str(e)]
                        except requests.RequestException as e:
                            errores = [f"fallo de comunicacion con la IA ({type(e).__name__})"]
                        if not errores:
                            nuevo = s
                            break
                        log.bloque("PROPUESTA RECHAZADA ANTES DE CALCULAR (se le explica a Qwen)", "\n".join(errores), "31")
                        intentos_fallidos.append(f"intento {intento + 1}: {Memoria._ops_corto(prop)[:350]} -> RECHAZADO: {'; '.join(errores)[:450]}")
                        # el siguiente intento parte del prompt original + un resumen compacto de lo ya rechazado
                        # (arrastrar toda la conversacion con herramientas llenaria la ventana de contexto)
                        rechazos_txt = "\n".join(f"- {r[:420]}" for r in intentos_fallidos[-4:])
                        # deteccion de atasco: varios fallos en la misma zona
                        atasco = ""
                        tipo = _tipo_fallo("; ".join(errores))
                        for c in _centros_op(prop):
                            fallos_zona.append((c, tipo))
                            previos = [t for z, t in fallos_zona if np.linalg.norm(z - c) < ZONA_MM]
                            if len(previos) >= 3 and not any(np.linalg.norm(z - c) < ZONA_MM for z in zonas_bloqueadas):
                                zonas_bloqueadas.append(c)
                                atasco = (f"\nATASCO: es el intento {len(previos)} que falla cerca de {np.round(c).tolist()} "
                                          f"({', '.join(sorted(set(previos)))}). El programa ya intento arreglarlo solo (alargar, alejar "
                                          f"y encoger la forma) sin exito. Esa zona queda CERRADA en esta vuelta: propon en otra zona.")
                                log.bloque("ATASCO DETECTADO: se cierra la zona en esta vuelta", atasco.strip(), "35")
                                avisos.texto(f"Iteracion {n}: atasco, se cierra la zona", atasco.strip(), 0xE65100)
                            elif len(previos) == 2 and not atasco:
                                atasco = (f"\nCUIDADO, TE ESTAS ATASCANDO: es el segundo intento que falla cerca de {np.round(c).tolist()} "
                                          f"por {', '.join(sorted(set(previos)))}. No repitas la misma idea con retoques: cambia de "
                                          f"estrategia (otra forma, p. ej. un cilindro vertical pasante; otro tamano; o alejate de la cara "
                                          f"que da problemas) y comprueba con probar_cambio que sale VALIDO antes de responder.")
                                log.bloque("POSIBLE ATASCO", atasco.strip(), "35")
                                avisos.texto(f"Iteracion {n}: posible atasco", atasco.strip(), 0xFB8C00, canal="razonamiento")
                        mensajes = mensajes[:2] + [dict(role="user", content=
                            "INTENTOS ANTERIORES DE ESTA VUELTA, YA RECHAZADOS (no los repitas; aprende del motivo):\n" + rechazos_txt +
                            atasco + "\nPropon otra modificacion distinta (usa medir_material y probar_cambio) con el mismo formato JSON.")]
                    resumen_ops = " || ".join(texto_porque(o) for o in (prop or {}).get("operaciones", []) if isinstance(o, dict))
                    if nuevo is None:
                        historial.append(f"it {n}: RECHAZADA sin calcular ({'; '.join(errores)[:200]}). Propuesta: {resumen_ops[:300]}")
                        memoria.guardar(n, m0["masa_cad_kg"], prop, "RECHAZADA sin calcular: " + "; ".join(errores)[:500])
                        memoria.actualizar_lecciones(n, "Ningun intento paso las comprobaciones previas:\n" + "\n".join(intentos_fallidos))
                        sin_mejora += 1
                        avisos.iteracion(f"Iteracion {n}: propuesta no valida", 0x9E9E9E, [],
                                         f"**Analisis de la IA:** {(prop or {}).get('analisis', '')[:600]}\n**Porque:** {resumen_ops[:800]}\n"
                                         f"**Por que se rechaza:** {'; '.join(errores)[:800]}", None)
                        avisos.app_estado(n, m0["masa_cad_kg"], m0["metrica_MPa"], "Propuesta no valida: " + "; ".join(errores)[:300])
                        continue

                    # acabado: sin esquinas vivas alrededor de lo cambiado
                    if a.acabado:
                        guardar_estado(fase="acabado sin esquinas")
                        nuevo = acabado_sin_esquinas(nuevo, actual["solido"], ref, log)
                    # calculo: malla rapida y, si esta cerca del limite, confirmacion con malla fina
                    step = os.path.join(it, "pieza.stl")
                    go.a_polydata(nuevo).save(step)
                    guardar_estado(fase="calculando con MAPDL")
                    avisos.app_estado(n, go.masa_kg(nuevo), m0["metrica_MPa"], "Calculando: " + resumen_ops[:300])
                    avisos.texto(f"Iteracion {n}: propuesta valida, calculando con MAPDL",
                                 f"**Masa si se acepta:** {go.masa_kg(nuevo):.4f} kg ({(go.masa_kg(nuevo) - m0['masa_cad_kg']) * 1000:+.1f} g)"
                                 + (f" tras {len(intentos_fallidos)} intento(s) rechazado(s)" if intentos_fallidos else "") +
                                 f"\n**Analisis de la IA:** {prop.get('analisis', '')[:700]}\n**Porque:** {resumen_ops[:1500]}"
                                 + (f"\n**Ajustes automaticos:** {' | '.join(notas_descartes)[:600]}" if notas_descartes else ""), 0x1565C0)
                    while ansys_ocupado():
                        log("  Ansys esta abierto: se espera a que se cierre para calcular (licencia de una sesion)")
                        time.sleep(60)
                    try:
                        m = ev.evaluar(nuevo, os.path.join(it, "calculo"), logfile=log.path)
                        if m["metrica_MPa"] <= ev.LIMITE and ev.LIMITE - m["metrica_MPa"] < MARGEN_FINA:
                            log("  cerca del limite: confirmacion con malla fina")
                            m = ev.evaluar(nuevo, os.path.join(it, "calculo_fino"), fina=True, punto_max=m["candidatos_xyz"], logfile=log.path)
                            carpeta_calc = os.path.join(it, "calculo_fino")
                        else:
                            carpeta_calc = os.path.join(it, "calculo")
                    except Exception as e:
                        log(f"  fallo del calculo: {e}")
                        historial.append(f"it {n}: FALLO DEL CALCULO ({str(e)[:120]}). Propuesta: {resumen_ops[:300]}")
                        memoria.guardar(n, m0["masa_cad_kg"], prop, f"FALLO DEL CALCULO: {str(e)[:200]}")
                        sin_mejora += 1
                        avisos.iteracion(f"Iteracion {n}: fallo del calculo", 0x777777, [], str(e)[:1500], None)
                        continue
                    img = ev.imagen(carpeta_calc, f"Iteracion {n}", os.path.join(it, "vonmises.png"))
                    json.dump(m, open(os.path.join(it, "metricas.json"), "w"), indent=1)
                    dm_g = (m["masa_cad_kg"] - actual["metricas"]["masa_cad_kg"]) * 1000
                    dt_mpa = m["metrica_MPa"] - actual["metricas"]["metrica_MPa"]
                    baja_masa = dm_g < -0.1          # menos de 0,1 g es ruido numerico de la geometria, no un cambio real
                    baja_tension = dt_mpa < -RUIDO_MPA and dm_g <= min(G_POR_MPA * -dt_mpa, MAX_MASA_POR_TENSION_G)
                    acepta = m["metrica_MPa"] <= ev.LIMITE and (baja_masa or baja_tension)
                    dm = m["masa_cad_kg"] - m0["masa_cad_kg"]
                    r_wb, no_wb = None, ""
                    if acepta and a.cad:
                        r_wb = puerta_workbench(receta + [dict(ejecucion=fecha, iteracion=n, operaciones=prop["operaciones"],
                                                               masa_kg=m["masa_cad_kg"], metrica_MPa=m["metrica_MPa"])], n, log, avisos)
                        if r_wb is not None and not r_wb.get("cumple"):
                            acepta = False
                            no_wb = (f" (Workbench, que es la referencia, da {r_wb['metrica_MPa']:.0f} MPa en {r_wb['max_xyz']}: "
                                     "suele ser una arista viva entrante que deja el cambio)" if r_wb.get("ok") else
                                     " (la pieza no se puede mallar en Workbench: el cambio deja caras o aristas diminutas)")
                    decision = ("ACEPTADA" if acepta else "DESCARTADA") + (
                        (" (baja la tension)" if not baja_masa else "") if acepta else no_wb or
                        (" (supera 215 MPa)" if m["metrica_MPa"] > ev.LIMITE else " (ni baja la masa ni baja la tension mas que el ruido)"))
                    log(f"  {decision}: {m['masa_cad_kg']:.4f} kg ({dm * 1000:+.1f} g), {m['metrica_MPa']:.1f} MPa")
                    dt = m["metrica_MPa"] - m0["metrica_MPa"]
                    real = "baja" if dt < -2 else "igual" if dt <= 2 else "sube poco" if dt <= 10 else "sube"
                    esperado = ", ".join(sorted({str((o.get("efecto_esperado") or {}).get("tension")) for o in prop["operaciones"]}))
                    contraste = (f"PREDICCION frente a RESULTADO: {'; '.join(notas_porque)}; tension: esperabas '{esperado}' y "
                                 f"{'ha ido' if real in esperado else 'NO ha ido'} asi ('{real}': {m0['metrica_MPa']:.1f} -> {m['metrica_MPa']:.1f} MPa, "
                                 f"maximo en {m['max_xyz']})")
                    log("  " + contraste)
                    quitados = f" Cambios quitados antes de calcular: {' | '.join(notas_descartes)[:300]}." if notas_descartes else ""
                    historial.append(f"it {n}: {decision}: masa {dm * 1000:+.1f} g. Porque de la IA: {resumen_ops[:500]}. {contraste}{quitados}")
                    resultados_g.append(dm * 1000 if acepta else 0.0)
                    tipos_usados.append({o.get("tipo") for o in prop["operaciones"] if isinstance(o, dict)})
                    # la pieza aceptada se guarda ANTES de lo lento (lecciones, Discord): si se corta aqui, no se pierde
                    if acepta:
                        actual = dict(solido=nuevo, carpeta=carpeta_calc, metricas=m, n=n)
                        if baja_masa:
                            preparar_ampliacion(prop["operaciones"], m["metrica_MPa"])
                        eso["pausa"] = 0          # pieza nueva, campo de tensiones nuevo: ESO vuelve a mirar
                        shutil.copy(step, os.path.join(base, "mejor_pieza.stl"))
                        receta.append(dict(ejecucion=fecha, iteracion=n, operaciones=prop["operaciones"], masa_kg=m["masa_cad_kg"], metrica_MPa=m["metrica_MPa"]))
                        if r_wb and r_wb.get("ok"):
                            receta[-1]["workbench_MPa"] = r_wb["metrica_MPa"]
                            shutil.copy(r_wb["scdocx"], os.path.join(base, "mejor_pieza_workbench.scdocx"))
                            json.dump(dict(r_wb, iteracion=n), open(os.path.join(base, "cad_workbench.json"), "w"), indent=1)
                        json.dump(dict(partida="pieza J (Workbench SYS-9)", reglas=REGLAS_VERSION, condiciones=CONDICIONES_VERSION, pasos=receta), open(os.path.join(base, "mejor_receta.json"), "w", encoding="utf-8"),
                                  indent=1, ensure_ascii=False)
                        sin_mejora = 0
                    else:
                        sin_mejora += 1
                    memoria.guardar(n, m0["masa_cad_kg"], prop,
                                    f"{decision}: masa {dm * 1000:+.1f} g, metrica {m0['metrica_MPa']:.1f} -> {m['metrica_MPa']:.1f} MPa "
                                    f"(maximo en {m['max_xyz']}). {contraste[:350]}{quitados[:250]}")
                    memoria.actualizar_lecciones(n, ("Intentos rechazados antes de calcular:\n" + "\n".join(intentos_fallidos) + "\n" if intentos_fallidos else "")
                                                 + f"Se calculo: {Memoria._ops_corto(prop)[:500]}\nResultado: {historial[-1][:900]}\n"
                                                 "(Ojo: entre mallas la metrica tiene un ruido de unos +-8 MPa; una bajada de pocos MPa no es una mejora fisica.)")
                    json.dump(dict(decision=decision, historial=historial[-1]), open(os.path.join(it, "decision.json"), "w", encoding="utf-8"),
                              indent=1, ensure_ascii=False)
                    campos = [dict(name="Masa", value=f"{m['masa_cad_kg']:.4f} kg ({dm * 1000:+.1f} g)", inline=True),
                              dict(name="Métrica", value=f"{m['metrica_MPa']:.1f} MPa", inline=True),
                              dict(name="Decisión", value=decision, inline=True)]
                    avisos.iteracion(f"Iteracion {n}: {decision}", 0x1A9850 if acepta else 0xD73027, campos,
                                     f"**Analisis de la IA:** {prop.get('analisis', '')[:600]}\n**Porque:** {resumen_ops[:1400]}\n**{contraste[:900]}**", img)
                    mm = actual["metricas"]
                    avisos.app_estado(n, mm["masa_cad_kg"], mm["metrica_MPa"], f"Iteracion {n}: {decision}. {resumen_ops[:250]}", img)
                    github.subir(f"Optimizador IA {fecha}, iteracion {n}: {decision.split(' (')[0].lower()}, "
                                 f"{mm['masa_cad_kg']:.4f} kg, {mm['metrica_MPa']:.1f} MPa")
                    guardar_estado(masa_kg=mm["masa_cad_kg"], metrica_MPa=mm["metrica_MPa"], ultima_decision=decision)
                    errores_seguidos = 0
                break
            except Exception:
                errores_seguidos += 1
                log(f"ERROR en la iteracion {n} ({errores_seguidos} seguido(s)); se continua con la siguiente:\n" + traceback.format_exc())
                avisos.alerta(f"Error en la iteracion {n} (se sigue con la siguiente)", traceback.format_exc()[-1200:])
                if errores_seguidos >= 3:
                    raise
                sin_mejora += 1
                time.sleep(30)

        mm = actual["metricas"]
        txt = (f"{n} iteraciones en {(time.time() - t_ini) / 60:.0f} min. Pieza final: {mm['masa_cad_kg']:.4f} kg "
               f"({(mm['masa_cad_kg'] - mejor_masa) * 1000:+.1f} g respecto a J), metrica {mm['metrica_MPa']:.1f} MPa. "
               + ("Mejor pieza en mejor_pieza.stl y receta de operaciones en mejor_receta.json (resultado experimental: verificar en Workbench antes de usarla)."
                  if actual["n"] else "En esta ejecucion ninguna propuesta mejoro la pieza de partida."))
        log(txt)
        avisos.texto("Fin de la ejecucion", txt, 0x1E3A5F)
        avisos.archivo("Mejor pieza de esta ejecucion (STL)", "Resultado experimental: verificar en Workbench antes de usarla.",
                       os.path.join(base, "mejor_pieza.stl"))
        avisos.alerta("Ejecucion terminada", txt, 0x1E3A5F)
        avisos.app_estado(n, mm["masa_cad_kg"], mm["metrica_MPa"], "Terminada. " + txt[:400], terminado=True)
    except SystemExit as e:
        log(f"PARADA: {e}")
        avisos.alerta("El optimizador no arranca", str(e))
        avisos.app_estado(0, 0, 0, f"No arranca: {e}", terminado=True)
    except Exception:
        log("ERROR:\n" + traceback.format_exc())
        avisos.alerta("El optimizador se ha parado por un error", traceback.format_exc()[-1500:])
    finally:
        guardar_estado(en_marcha=False, fase="terminada")
        avisos.fin()
        github.subir(f"Optimizador IA {fecha}: fin de la ejecucion")
        github.esperar()
        # (el fichero PARAR se deja: lo lee y lo borra vigilante.py para no relanzar; al arrancar se borra igualmente)


if __name__ == "__main__":
    main()

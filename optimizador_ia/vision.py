"""Paso de vision: el modelo Qwen3-VL mira el mapa de tensiones de la pieza (4 vistas con ejes graduados en mm) y
escribe una descripcion de donde trabaja y donde no trabaja. Esa descripcion se suma a los datos numericos que recibe
el modelo que decide los cambios (qwen3:14b, que razona mejor pero solo lee texto)."""
import os, json, time, base64
import numpy as np
import requests

MODELO_VISION = "qwen3-vl:8b-instruct"   # la variante "thinking" (qwen3-vl:8b) gasta todos los tokens razonando y no responde
OLLAMA = "http://127.0.0.1:11434"
LIMITE = 215.0

VISTAS = {                         # nombre: (posicion de camara, punto de mira, vertical)
    "iso_delantera": [(-260, -330, 260), (13, -73, 25), (0, 0, 1)],
    "iso_trasera":   [(300, 180, 260), (13, -73, 25), (0, 0, 1)],
    "superior":      [(13, -73, 400), (13, -73, 25), (0, 1, 0)],
    "inferior":      [(13, -73, -400), (13, -73, 25), (0, 1, 0)],
}

PROMPT = """Son 4 vistas de un soporte de acero con su mapa de tension de von Mises (escala de 0 a 215 MPa: azul = casi
no trabaja, verde/amarillo = trabaja, rojo = cerca del limite). Los ejes estan graduados en mm (Z hacia arriba,
la base apoya en z = 0). Las vistas son, por orden: isometrica delantera, isometrica trasera, superior e inferior.
Describe en espanol, en 8-12 lineas concretas:
1) donde estan las zonas rojas y amarillas (que parte de la pieza son y coordenadas aproximadas x, y, z leidas en los ejes);
2) que partes estan azules (material que casi no trabaja), su forma y coordenadas aproximadas;
3) por donde ves que pasa la carga desde las orejetas hasta la base.
No propongas cambios: solo describe lo que ves."""


def renderizar_vistas(carpeta, salida_dir):
    """4 PNG del mapa de von Mises con ejes graduados. Devuelve la lista de rutas."""
    import pyvista as pv
    d = np.load(os.path.join(carpeta, "campos.npz"))
    faces = np.hstack([np.full((len(d["tris"]), 1), 3), d["tris"]]).ravel()
    malla = pv.PolyData(d["nodes"], faces)
    vm = d["vm"].astype(float).copy()
    vm[vm == 0] = np.nan                                    # nodos intermedios sin tension: se interpolan visualmente
    malla["vm"] = vm
    os.makedirs(salida_dir, exist_ok=True)
    rutas = []
    for nombre, cam in VISTAS.items():
        p = pv.Plotter(off_screen=True, window_size=(900, 700))
        p.set_background("white")
        p.add_mesh(malla, scalars="vm", cmap="jet", clim=(0, LIMITE), n_colors=12, nan_color="lightgray",
                   show_scalar_bar=True, scalar_bar_args=dict(title="MPa", color="black", vertical=True))
        p.show_grid(color="black", font_size=10, xtitle="X (mm)", ytitle="Y (mm)", ztitle="Z (mm)")
        p.camera_position = cam
        p.add_text(nombre.replace("_", " "), font_size=12, color="black")
        ruta = os.path.join(salida_dir, f"vista_{nombre}.png")
        p.screenshot(ruta)
        p.close()
        rutas.append(ruta)
    return rutas


def describir(carpeta, salida_dir, log, chat):
    """Descripcion del mapa de tensiones hecha por el modelo con vision ('' si falla: el bucle sigue sin ella).
    chat: funcion que llama a Ollama en directo (optimizador.chat_en_directo)."""
    try:
        rutas = renderizar_vistas(carpeta, salida_dir)
        log(f"  vision: 4 vistas del mapa de tensiones en {salida_dir}")
        imgs = [base64.b64encode(open(r, "rb").read()).decode() for r in rutas]
        texto = chat(MODELO_VISION, [dict(role="user", content=PROMPT, images=imgs)], log,
                     f"Lo que ve {MODELO_VISION} en el mapa de tensiones",
                     keep_alive=0,                                         # se descarga al acabar: deja la GPU a qwen3:14b
                     options=dict(num_ctx=8192, temperature=0.2, num_predict=900)).strip()
        open(os.path.join(salida_dir, "descripcion_vision.txt"), "w", encoding="utf-8").write(texto)
        return texto
    except Exception as e:
        log(f"  (vision no disponible: {type(e).__name__}; se sigue solo con los datos numericos)")
        return ""

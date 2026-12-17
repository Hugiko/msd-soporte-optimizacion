"""Lanza optimizador.py y, si el proceso muere de golpe (un fallo de memoria en una libreria nativa: gmsh, pymeshlab,
manifold3d...), lo vuelve a lanzar. El optimizador continua solo desde la mejor pieza guardada.

MODO CONTINUO: cuando una ejecucion termina (12 iteraciones sin mejora, horas, iteraciones) empieza otra a los 30 s
desde la mejor pieza; tras un error controlado (codigo 1: Ansys abierto, Ollama sin responder...) reintenta a los
5 min. Solo para si se pide (fichero PARAR: parar_optimizacion.bat o !parar en Discord), si se cierra la ventana o
tras MAX_RELANZAMIENTOS caidas de golpe seguidas.

Reanudacion tras un reinicio del PC (p. ej. Windows Update): mientras la optimizacion esta en marcha existe el
fichero EN_CURSO con sus argumentos. Si el PC se apaga o reinicia a mitad, el fichero se queda y, al iniciar
sesion, reanudar_optimizacion.bat (tarea programada que instala instalar_reanudacion.bat) la relanza. Si termina
de forma normal, se pide parar o se cierra la ventana a mano, el fichero se borra y no se reanuda nada.

Uso: python vigilante.py [los mismos argumentos que optimizador.py]"""
import ctypes
import os
import signal
import subprocess
import sys
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
PARAR = os.path.join(AQUI, "PARAR")
EN_CURSO = os.path.join(AQUI, "EN_CURSO")
MAX_RELANZAMIENTOS = 5
SM_SHUTTINGDOWN = 0x2000


def _borrar_en_curso():
    try:
        os.remove(EN_CURSO)
    except OSError:
        pass


def _instalar_manejador_cierre():
    """Si se cierra la ventana a mano, la optimizacion no debe reanudarse al reiniciar; si lo que la cierra es un
    apagado o reinicio del sistema, si."""
    if os.name != "nt":
        return None
    tipo = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)

    def manejador(evento):
        if evento == 2 and not ctypes.windll.user32.GetSystemMetrics(SM_SHUTTINGDOWN):   # CTRL_CLOSE_EVENT
            _borrar_en_curso()
        return 0                                     # que siga el tratamiento normal (cerrar el proceso)

    f = tipo(manejador)
    ctypes.windll.kernel32.SetConsoleCtrlHandler(f, True)
    return f                                         # hay que conservar la referencia


def _quitar_modo_seleccion():
    """Un clic en la consola de Windows (modo QuickEdit) la pone en 'Seleccionar' y congela cualquier proceso que
    escriba en ella hasta pulsar Esc: el optimizador se quedaba parado horas. Se desactiva para esta consola."""
    if os.name != "nt":
        return
    try:
        k = ctypes.windll.kernel32
        h = k.GetStdHandle(-10)                        # STD_INPUT_HANDLE
        modo = ctypes.c_uint()
        if k.GetConsoleMode(h, ctypes.byref(modo)):
            k.SetConsoleMode(h, (modo.value & ~0x0040) | 0x0080)   # sin ENABLE_QUICK_EDIT_MODE, con EXTENDED_FLAGS
    except Exception:
        pass


def main():
    _quitar_modo_seleccion()
    signal.signal(signal.SIGINT, signal.SIG_IGN)      # Ctrl+C (para copiar) no debe matar al vigilante
    _h = _instalar_manejador_cierre()                 # noqa: F841
    args = sys.argv[1:]
    with open(EN_CURSO, "w", encoding="utf-8") as f:
        f.write(subprocess.list2cmdline(args))
    caidas = 0
    vuelta = 0
    try:
        while True:
            extra = ["--relanzado", str(caidas)] if caidas else []
            t0 = time.time()
            r = subprocess.call([sys.executable, "-u", os.path.join(AQUI, "optimizador.py"), *args, *extra], cwd=AQUI)
            if os.path.exists(PARAR):
                print(f"\n[vigilante] el optimizador termino (codigo {r}) y se habia pedido parar: no se relanza", flush=True)
                try:
                    os.remove(PARAR)
                except OSError:
                    pass
                return r
            if time.time() - t0 > 1800:
                caidas = 0                        # una ejecucion larga y sana: el contador de caidas vuelve a cero
            if r in (0, 1):
                # MODO CONTINUO: al acabar una ejecucion (sin mejora, horas, iteraciones) o tras un error controlado
                # (Ansys abierto, Ollama sin responder...) se empieza otra desde la mejor pieza. Solo para con PARAR
                # (parar_optimizacion.bat o !parar en Discord) o cerrando la ventana.
                vuelta += 1
                espera = 30 if r == 0 else 300
                print(f"\n[vigilante] la ejecucion termino (codigo {r}); modo continuo: se empieza otra en {espera} s "
                      f"(vuelta {vuelta}). Para parar: parar_optimizacion.bat", flush=True)
                for _ in range(espera):
                    if os.path.exists(PARAR):
                        break
                    time.sleep(1)
                if os.path.exists(PARAR):
                    print("[vigilante] se pidio parar: no se relanza", flush=True)
                    os.remove(PARAR)
                    return r
                continue
            caidas += 1
            print(f"\n[vigilante] el optimizador se cayo de golpe (codigo {r}, {r & 0xFFFFFFFF:#x}); "
                  f"caida {caidas} de {MAX_RELANZAMIENTOS}", flush=True)
            if caidas > MAX_RELANZAMIENTOS:
                print("[vigilante] demasiadas caidas: no se relanza mas", flush=True)
                return r
            print("[vigilante] se relanza en 10 s y continua desde la mejor pieza guardada", flush=True)
            time.sleep(10)
    finally:
        _borrar_en_curso()


if __name__ == "__main__":
    sys.exit(main())

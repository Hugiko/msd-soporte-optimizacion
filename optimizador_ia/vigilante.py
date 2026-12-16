"""Lanza optimizador.py y, si el proceso muere de golpe (un fallo de memoria en una libreria nativa: gmsh, pymeshlab,
manifold3d...), lo vuelve a lanzar. El optimizador continua solo desde la mejor pieza guardada.

No relanza si termino bien (codigo 0), si paro por un error controlado (codigo 1: Ansys abierto, Ollama sin
responder, 3 errores seguidos...), si se le pidio parar (fichero PARAR) o tras MAX_RELANZAMIENTOS caidas.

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


def main():
    signal.signal(signal.SIGINT, signal.SIG_IGN)      # Ctrl+C (para copiar) no debe matar al vigilante
    _h = _instalar_manejador_cierre()                 # noqa: F841
    args = sys.argv[1:]
    with open(EN_CURSO, "w", encoding="utf-8") as f:
        f.write(subprocess.list2cmdline(args))
    caidas = 0
    try:
        while True:
            extra = ["--relanzado", str(caidas)] if caidas else []
            r = subprocess.call([sys.executable, "-u", os.path.join(AQUI, "optimizador.py"), *args, *extra], cwd=AQUI)
            if r in (0, 1):
                return r
            if os.path.exists(PARAR):
                print(f"\n[vigilante] el optimizador termino con codigo {r} y se habia pedido parar: no se relanza", flush=True)
                return r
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

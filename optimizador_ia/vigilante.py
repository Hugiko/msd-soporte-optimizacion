"""Lanza optimizador.py y, si el proceso muere de golpe (un fallo de memoria en una libreria nativa: gmsh, pymeshlab,
manifold3d...), lo vuelve a lanzar. El optimizador continua solo desde la mejor pieza guardada.

No relanza si termino bien (codigo 0), si paro por un error controlado (codigo 1: Ansys abierto, Ollama sin
responder, 3 errores seguidos...), si se le pidio parar (fichero PARAR) o tras MAX_RELANZAMIENTOS caidas.

Uso: python vigilante.py [los mismos argumentos que optimizador.py]"""
import os
import signal
import subprocess
import sys
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
PARAR = os.path.join(AQUI, "PARAR")
MAX_RELANZAMIENTOS = 5


def main():
    signal.signal(signal.SIGINT, signal.SIG_IGN)      # Ctrl+C (para copiar) no debe matar al vigilante
    args = sys.argv[1:]
    caidas = 0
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


if __name__ == "__main__":
    sys.exit(main())

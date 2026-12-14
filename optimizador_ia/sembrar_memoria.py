"""Siembra la memoria de Qwen (memoria/experiencias.jsonl y lecciones.md) con ejecuciones ya hechas.

Uso:  python sembrar_memoria.py runs/2026-12-14_1721 runs/2026-12-14_1723
Lee de cada iteracion las propuestas (ia*.json), los motivos de rechazo (progreso.log) y la decision (decision.json),
los anade a experiencias.jsonl y le pide a Qwen que redacte sus lecciones con todo ello (se ve en directo).
"""
import json, os, re, sys
AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
import optimizador as op  # noqa: E402


def rechazos_del_log(log_txt):
    """Bloques 'PROPUESTA RECHAZADA ANTES DE CALCULAR' por iteracion, en orden."""
    por_it, it = {}, 0
    lineas = log_txt.splitlines()
    for i, l in enumerate(lineas):
        m = re.search(r"=== Iteracion (\d+)", l)
        if m:
            it = int(m.group(1))
        if "PROPUESTA RECHAZADA ANTES DE CALCULAR" in l:
            bloque = []
            for l2 in lineas[i + 1:]:
                if not l2.strip() or l2.startswith("-----") or l2.startswith("["):
                    break
                bloque.append(l2.strip())
            por_it.setdefault(it, []).append("; ".join(bloque))
    return por_it


def main():
    if os.name == "nt":
        os.system("")
    log = op.Registro(os.path.join(AQUI, "memoria"))
    memoria = op.Memoria(log, "siembra")
    sucesos = []
    for carpeta in sys.argv[1:]:
        carpeta = os.path.abspath(carpeta)
        ejec = os.path.basename(carpeta)
        rech = rechazos_del_log(open(os.path.join(carpeta, "progreso.log"), encoding="utf-8").read())
        for d in sorted(x for x in os.listdir(carpeta) if x.isdigit()):
            it_dir, n = os.path.join(carpeta, d), int(d)
            props = sorted((f for f in os.listdir(it_dir) if re.fullmatch(r"ia(_\d+)?\.json", f)),
                           key=lambda f: 0 if f == "ia.json" else int(f[3:-5]))
            if not props:
                continue
            motivos = rech.get(n, [])
            dec_f = os.path.join(it_dir, "decision.json")
            met_f = os.path.join(it_dir, "metricas.json")
            for k, f in enumerate(props):
                prop = json.load(open(os.path.join(it_dir, f), encoding="utf-8"))
                ultimo = k == len(props) - 1
                if ultimo and os.path.exists(dec_f):
                    dec = json.load(open(dec_f, encoding="utf-8"))
                    resultado = dec["historial"][:900]
                elif k < len(motivos):
                    resultado = "RECHAZADA sin calcular: " + motivos[k][:600]
                else:
                    continue            # intento sin resultado conocido (ejecucion cortada)
                masa = 2.187
                e = dict(ejecucion=ejec, iteracion=n, fecha="", masa_partida_kg=masa,
                         propuesta=op.Memoria._ops_corto(prop), analisis=str(prop.get("analisis", ""))[:400],
                         resultado=resultado)
                with open(memoria.f_exp, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(e, ensure_ascii=False) + "\n")
                sucesos.append(f"[{ejec} it {n} intento {k + 1}] {e['propuesta'][:300]} -> {resultado[:450]}")
    log(f"{len(sucesos)} experiencias anadidas a {memoria.f_exp}")
    if sucesos:
        memoria.actualizar_lecciones(0, "Resultados de las ejecuciones de prueba anteriores:\n" + "\n".join(sucesos[-20:]) +
                                     "\n(Ojo: entre mallas la metrica tiene un ruido de unos +-8 MPa.)")


if __name__ == "__main__":
    main()

"""Bot de Discord del optimizador con IA local.

Ordenes (solo en el canal del proyecto, y solo de tu usuario o del webhook dedicado de la app de la presentacion):
  !optimizar [iteraciones]   lanza una optimizacion (una sola a la vez) en una ventana visible
  !estado                    iteracion, masa, metrica y ultima decision
  !parar                     pide al optimizador que pare al acabar el paso en curso

Configuracion en optimizador_ia/discord_bot.json (SECRETO, fuera de git):
  {"token": "...", "canal_id": 123, "usuario_id": 456, "webhook_app": "https://discord.com/api/webhooks/<id>/<token>"}
"""
import os, sys, json, re, subprocess, datetime
import discord

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(AQUI)
PY = os.path.join(RAIZ, ".venv", "Scripts", "python.exe")
CFG = os.path.join(AQUI, "discord_bot.json")
ESTADO = os.path.join(AQUI, "estado.json")
PARAR = os.path.join(AQUI, "PARAR")
MAX_IT = 200

cfg = json.load(open(CFG, encoding="utf-8-sig"))
CANAL, USUARIO = int(cfg["canal_id"]), int(cfg["usuario_id"])
m = re.match(r"^https://(?:discord|discordapp)\.com/api/webhooks/(\d+)/", cfg.get("webhook_app", "") or "")
WEBHOOK_APP = int(m.group(1)) if m else None

intents = discord.Intents.default()
intents.message_content = True
cliente = discord.Client(intents=intents)
proceso = None


def log(msg):
    print(f"[{datetime.datetime.now():%H:%M:%S}] {msg}", flush=True)


def en_marcha():
    return proceso is not None and proceso.poll() is None


def autorizado(msg):
    if msg.channel.id != CANAL:
        return False
    if msg.webhook_id is not None:
        return WEBHOOK_APP is not None and msg.webhook_id == WEBHOOK_APP
    return msg.author.id == USUARIO and not msg.author.bot


@cliente.event
async def on_ready():
    log(f"Bot conectado como {cliente.user}; esperando ordenes en el canal del proyecto")


@cliente.event
async def on_message(msg):
    global proceso
    if msg.author == cliente.user or not msg.content.startswith("!"):
        return
    if not autorizado(msg):
        return                                    # en silencio: no se da pista a otros usuarios o canales
    partes = msg.content.strip().split()
    orden = partes[0].lower()
    if orden == "!optimizar":
        if en_marcha():
            await msg.reply("Ya hay una optimizacion en marcha. Usa `!estado` o `!parar`.")
            return
        n = 10
        if len(partes) > 1:
            try:
                n = max(1, min(MAX_IT, int(partes[1])))
            except ValueError:
                await msg.reply("Uso: `!optimizar [iteraciones]`"); return
        args = [PY, "-u", os.path.join(AQUI, "vigilante.py"), "--iteraciones", str(n)]
        if msg.webhook_id is not None:
            args += ["--mensaje-app", str(msg.id)]          # el optimizador ira editando ese mensaje con el progreso
        if os.path.exists(PARAR):
            os.remove(PARAR)
        proceso = subprocess.Popen(args, cwd=AQUI, creationflags=subprocess.CREATE_NEW_CONSOLE)
        log(f"Optimizacion lanzada ({n} iteraciones, {'desde la app' if msg.webhook_id else 'desde Discord'})")
        await msg.reply(f"Optimizacion lanzada: hasta {n} iteraciones. Iran llegando los avisos al canal de iteraciones.")
    elif orden == "!estado":
        st = json.load(open(ESTADO, encoding="utf-8")) if os.path.exists(ESTADO) else {}
        if not st:
            await msg.reply("Todavia no se ha lanzado ninguna optimizacion."); return
        txt = (f"{'En marcha' if en_marcha() or st.get('en_marcha') else 'Parada'} | iteracion {st.get('iteracion', 0)}"
               f"/{st.get('iteraciones', '?')} | fase: {st.get('fase', '?')}\n"
               f"Pieza actual: {st.get('masa_kg', 0):.4f} kg, metrica {st.get('metrica_MPa', 0):.1f} MPa\n"
               f"Ultima decision: {st.get('ultima_decision', '-')} | actualizado {st.get('actualizado', '?')}")
        await msg.reply(txt)
    elif orden == "!parar":
        if not en_marcha():
            await msg.reply("No hay ninguna optimizacion en marcha."); return
        open(PARAR, "w").close()
        log("Orden de parar")
        await msg.reply("Parando: el optimizador terminara el paso en curso (si esta calculando, puede tardar unos minutos).")


if __name__ == "__main__":
    cliente.run(cfg["token"], log_handler=None)

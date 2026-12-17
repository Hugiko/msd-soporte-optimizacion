# Optimizador del Soporte 6 con IA local (Qwen)

Programa que parte de la pieza final **J** y le pregunta a una IA local (Qwen 3 14B en Ollama, en la RTX 3060) qué
modificar y por qué. La IA elige **libremente** la geometría: quita o añade material combinando primitivas
(cilindros, conos, cajas giradas, ranuras, esferas, perfiles extruidos o revolucionados) en cualquier posición y
orientación, o desplaza caras planas. No hay un catálogo cerrado de modificaciones. El programa interpreta su JSON
(nunca ejecuta código de la IA), comprueba las restricciones fijas, calcula con MAPDL y le devuelve el resultado.

> Lo que salga de aquí es **experimental**: no sustituye a la pieza J del informe. Si aparece una pieza mejor, hay que
> verificarla en Workbench antes de usarla (la receta de operaciones queda en `runs\<fecha>\mejor_receta.json`).

## Archivos

| Archivo | Qué hace |
|---|---|
| `optimizador.py` | El bucle con la IA (una ejecución = una optimización) |
| `evaluador.py` | Cálculo MAPDL con las condiciones del informe; `python evaluador.py` repite la validación con la J |
| `geometria_ops.py` | Lenguaje geométrico abierto y comprobaciones previas |
| `preparar_J.py` | Convierte el STEP de SpaceClaim en la malla estanca de la J (ya hecho; solo si cambia la J) |
| `bot_discord.py` | Bot de Discord: `!optimizar [n]`, `!estado`, `!parar` |
| `bot_discord.bat` | Arranca el bot en una ventana visible (se reinicia solo si se cae) |
| `instalar_autoarranque_bot.bat` / `desinstalar_autoarranque_bot.bat` | El bot arranca solo al iniciar sesión en Windows |
| `memoria\` | Lo que Qwen ha aprendido: `experiencias.jsonl` y `lecciones.md` (ver «Memoria y continuidad») |
| `sembrar_memoria.py` | Añade ejecuciones antiguas a la memoria (uso puntual) |
| `vision.py` | Renderiza 4 vistas del mapa de tensiones y se las enseña a `qwen3-vl:8b-instruct`, que las describe |
| `optimizar_ia.bat [n]` | Lanza una optimización a mano, sin Discord, en una ventana donde se ve todo en directo. Sin argumentos ya va con lo adecuado para toda la noche: hasta 300 iteraciones, 24 h, para tras 12 vueltas seguidas sin mejora, `qwen3:14b` |
| `discord_bot.json` | **Secreto** (token del bot): fuera de git, no se comparte |
| `runs\<fecha>\progreso.log` | Registro completo: prompts, respuestas de Qwen, rechazos, MAPDL, decisiones |
| `runs\<fecha>\<nnn>\` | Por iteración: `ia*.json` (respuestas de la IA), `vision\` (vistas y descripción), `pieza.stl`, `metricas.json`, `vonmises.png`, `decision.json` |
| `runs\<fecha>\mejor_pieza.stl`, `mejor_receta.json` | Mejor pieza aceptada y la lista de operaciones que llevan de la J a ella |
| `validacion\` | Validación del evaluador con la J sin modificar y factores de calibración |

## Qué recibe Qwen en cada vuelta y qué tiene que contestar

1. **Datos numéricos** del último cálculo: masa, métrica, dónde está el máximo y las 8 zonas que más y que menos
   trabajan. Para cada zona se da la tensión media y máxima, cuánto mide el material en X, Y y Z, el espesor y la
   orientación de la placa, y en qué rango atraviesa el material (la placa entera).
2. **Descripción del mapa de tensiones** hecha por un modelo con visión (`qwen3-vl:8b-instruct`) a partir de 4 vistas
   coloreadas. Es una ayuda cualitativa; sus coordenadas son aproximadas.
3. **Historial** de todas las vueltas anteriores, con su predicción frente al resultado real.

Responde con un JSON. Cada cambio lleva su **porqué estructurado**:
- `zona`: el dato que lo justifica;
- `porque`: la razón física;
- `efecto_esperado`: gramos y si la tensión baja, se queda igual o sube.

El programa contrasta esa predicción con el cálculo: la masa real, la tensión que tenía el material quitado y si la
tensión subió o bajó. Se la devuelve en la siguiente vuelta.

## Herramientas de la IA y ajuste automático

Mientras piensa, la IA puede usar tres herramientas (`herramientas_ia.py`), sin coste de Ansys:
- `medir_material(punto, dirección)`: tramos de material a lo largo de una recta, con su espesor real;
- `tension_en(punto, radio)`: tensión media y máxima del último cálculo alrededor de un punto;
- `probar_cambio(operación)`: aplica y valida un cambio y dice si cumple, cuántos gramos quita y a qué tensión
  trabajaba ese material.

Puede usarlas hasta 40 veces por respuesta; los resultados antiguos se resumen para no llenar el contexto, y si
repite una llamada idéntica se le recuerda el resultado y se le pide la respuesta final. Si entrega cambios sin
probar, el programa los prueba y le devuelve los fallos para que los corrija (hasta 4 veces). Si su respuesta no es
JSON válido, se le pide que la repita en modo JSON forzado; también se aceptan las operaciones bajo otra clave
(`propuesta`, `cambios`) o una operación suelta.

**Zonas protegidas por construcción.** Los taladros de los pernos, todo el macizo de cada perno (r 13,5 mm en los
pernos 1 y 3 y 17 mm en los 2 y 4, a cualquier altura: material bajo la arandela y collar alrededor de la cabeza; es la
zona excluida de la métrica más 3 mm, para que ningún corte deje una entalla que la métrica no ve), el espacio libre encima de cada asiento y los orificios y el anillo del bulón se respetan solos: lo que la
IA reste nunca quita material de ahí y lo que sume nunca invade el espacio libre. La IA puede cortar o añadir pegado a
ellos sin preocuparse; su forma se recorta automáticamente. Las coordenadas de los pernos no cambian nunca.

**Ajuste automático** (`geometria_ops.ajustar`). No hay espesor mínimo de pared: si una pared sobra, se quita entera.
Solo se eliminan los restos de menos de 1,5 mm, que no se pueden mallar. Si un corte deja un trozo suelto, se quita también (salvo que lleve material protegido), y si
deja una cavidad cerrada, se rellena. Si un hueco solo falla por eso o por un
techo:
- si deja una lámina, el programa alarga la forma de la IA en la dirección de la lámina hasta que sale por esa cara;
- si deja un techo plano, la alarga hacia arriba hasta que queda abierta.

Lo hace con `"barrido"`, que forma parte del lenguaje y la IA también puede usar, y le cuenta qué ha ajustado. La
receta guarda la forma ajustada, así que la pieza se puede reconstruir exactamente. Las instrucciones incluyen tres ejemplos de huecos que ya
cumplen a la primera (pasante vertical, rombo pasante en un nervio y bolsillo abierto hacia arriba).

Se puede usar cualquier modelo de Ollama con herramientas: `--modelo nemotron-3.5-lightning`. Para que proponga sin
herramientas: `--sin-herramientas`.

**Si se atasca.** Cuando un hueco falla por lámina, techo o trozo suelto, el programa prueba tres arreglos por orden:
alargar la forma, alejarla de la cara que da problemas y encoger su sección (85, 70 y 55 %). Si dos intentos de una
vuelta fallan en la misma zona (a menos de 20 mm), se le avisa de que se está atascando y se le pide cambiar de
estrategia. Al tercero, esa zona se cierra hasta la vuelta siguiente para que salga del atasco. Las zonas con varios
rechazos en ejecuciones anteriores se le muestran al arrancar ("zonas donde te has atascado antes").

**No solo quita material.** Se le pide que diseñe: sumar nervios, cartelas o redondeos donde la tensión es alta y
restar en otro sitio en la misma propuesta (cuenta la masa neta), reforzar ahora para aligerar después, redistribuir
material o mover caras. Lo que suma también tiene que ser imprimible (caras de abajo a 45° o más). `probar_cambio`
le dice a qué tensión trabaja la zona donde añade. Si lo que suma queda con la cara de abajo en el aire, el programa lo prolonga hacia
abajo hasta apoyarlo en la pieza (y elimina las láminas finas igual que en los huecos).

**Comprobación de la pieza entera.** Cada cambio se valida contra la pieza actual y además la pieza entera contra
la J, para que la combinación de varios cortes no deje restos. Una cara de corte paralela a otra a menos de 0,6 mm cuenta
como superficie nueva (antes se colaba y dejaba láminas de 0,1-0,3 mm). Si la receta de la ejecución anterior no cumple
las reglas actuales, el programa la reconstruye cambio a cambio, quita los que no se pueden arreglar y calcula la pieza
resultante (iteración 000) antes de seguir.

## Diseño libre, sin esquinas vivas e instrucciones en inglés (16/12/2026)

- **Turnos:** los pasos automáticos (ESO y ampliación) solo quitan material, así que se alternan con la IA: después
  de cada paso automático la siguiente vuelta es siempre de Qwen. Sus instrucciones le dan libertad total de diseño
  dentro de las restricciones: poner nervios y cartelas, quitar una parte entera y sustituirla por otra geometría o
  rediseñar una zona en una sola propuesta.
- **Sin esquinas vivas:** todo lo que se resta (de la IA o de ESO) sale con las esquinas redondeadas por
  construcción, con radio 3 mm (o el mayor que quepa). Es una apertura morfológica exacta de la forma con una "gota":
  círculo con punta a 45° hacia arriba, de modo que el techo de los huecos sigue siendo imprimible (esa punta de 45°
  es la única esquina que queda). En extrusiones solo se redondea el perfil, para que el hueco siga atravesando.
- **Acabado de la pieza cortada (`suavizado.py`, 17/12/2026):** redondear la herramienta no basta. Donde un taladro
  redondo muerde el borde de una placa quedan picos ("dientes") y aristas vivas, y en la unión de lo que se suma
  quedan esquinas entrantes. Por eso, antes de calcular, cada pieza candidata (de la IA, ESO o ampliación) se
  redondea en el entorno de lo que ha cambiado respecto a la pieza anterior:
  - una apertura morfológica de radio 1 mm quita picos y aristas salientes;
  - un cierre de radio 2 mm pone acuerdos en las esquinas entrantes.

  **Método.** Para cada cambio se toma una caja a su alrededor y se calcula la distancia con signo a la pieza, en
  vóxeles de 0,25 mm (exacta cerca de la superficie). A ese campo se le aplican la apertura y el cierre, y se mezcla
  con el original mediante un peso:
  - el peso vale 1 junto a la superficie nueva;
  - baja suavemente a 0 lejos de ella, en lo protegido, en los espacios libres, en la zona de apoyo (z < 2,5 mm) y
    en las caras de la caja.

  La superficie de nivel 0 de ese campo sustituye a la pieza dentro de la caja. La rejilla tiene un plano en z = 0,
  así que la cara de apoyo sale exacta. Sin redondear nada, reconstruir una caja cambia la pieza en menos de 1 mm³.
  Los elementos son "gotas" con la punta hacia arriba o hacia abajo, para no crear techos.

  Una primera versión sumaba y restaba los acuerdos como sólidos aparte. Sus uniones quedaban casi tangentes a la
  pieza y dejaban cuchillas y rendijas de 0,02 mm, con un pico falso de 776 MPa en MAPDL. El método del campo no
  tiene esas uniones.

  **Coste y comprobaciones.** Tarda unos 5-40 s por pieza. Si el acabado crea un defecto que la pieza sin redondear
  no tenía, se prueba solo la apertura; si tampoco cumple, se calcula la pieza sin acabado. Se toleran hasta 20 mm²
  de techo casi a 45°: las facetas de la reconstrucción en caras que ya estaban a 45°. La masa que se compara es la
  de la pieza ya redondeada, así que los acuerdos cuentan. Se desactiva con `--sin-acabado`.
- **Pieza heredada:** al arrancar, si la cadena de piezas aún no tiene acabado, se redondea una vez toda la pieza
  respecto a la J (unos 5 min) y se calcula como iteración 000. Si cumple, se sigue desde ella y la receta lo anota
  como paso `"automatico": "acabado"`; si no, se sigue sin redondear. No se reaplica la receta desde la J con
  redondeo: reaplicar 80 cambios con otras reglas deja aletas de 0,01 mm donde las limpiezas antiguas ya no encajan.
- **Mallado aislado:** gmsh a veces se caía con un fallo nativo al mallar el volumen y cerraba el optimizador entero
  (dos veces la noche del 16 al 17/12). Ahora el mallado de volumen va en un proceso aparte: si se cae, solo falla
  ese intento y se prueba otro algoritmo o tamaño.
- **Zonas protegidas nuevas:** anillo del bulón hasta r 13 mm y el entorno de 5 mm de las franjas de apoyo
  delanteras (zonas excluidas de la métrica). Si una pieza heredada había quitado material ahí, se repone como en la
  J al arrancar y se recalcula.
- **Idioma:** las instrucciones fijas de Qwen (pieza, reglas, formato, lecciones, sugerencias y herramientas) están
  en inglés, que sigue mejor; contesta el análisis, el porqué y las lecciones en español. Las claves del JSON no cambian.

## Pasos automáticos sin IA: ESO y ampliación (`automatico.py`)

Antes de cada vuelta de Qwen, si la pieza tiene más de 12 MPa de margen hasta 215, el programa puede hacer un paso por su cuenta:

- **Ampliación (búsqueda en línea).** Si se acaba de aceptar un recorte (de Qwen o de ESO) y queda margen, se prueba el mismo recorte con la sección 1,3 veces mayor. Hasta 3 veces seguidas, o hasta que el cálculo diga que no.
- **ESO (Evolutionary Structural Optimization, Xie y Steven, 1993).** Con el campo de tensiones del último cálculo, el programa busca las celdas de 12 mm cuyos nodos están todos por debajo de 60 MPa, empezando por las menos cargadas. En cada una abre un hueco de forma pura que atraviesa la placa por su dirección más fina: un cilindro vertical si la placa es horizontal, un rombo con techos a más de 45° si es vertical.
  - Como en ESO, quita k celdas a la vez: empieza con 3 y dobla tras cada paso aceptado, hasta 12.
  - Si el resultado pasa de 215 MPa, k se reduce a la mitad. Si falla incluso con una sola celda, esa celda se descarta.
  - Si no quedan celdas, ESO descansa 3 vueltas y sigue Qwen.

Los huecos se escriben en el mismo lenguaje geométrico que usa Qwen: pasan las mismas comprobaciones y ajustes automáticos, la receta se reconstruye igual y las zonas protegidas se respetan por construcción. A Qwen le llegan en el historial marcados como «paso automático del programa». En el panel aparecen con la etiqueta «automático».

Para desactivarlos: `--sin-eso` y `--sin-ampliar`.

## Panel web público

**https://hugiko.github.io/msd-soporte-optimizacion/**: cualquiera con el enlace lo ve, también desde el móvil.
Muestra:
- la pieza actual en 3D, coloreada por von Mises (0–215 MPa), con el máximo marcado;
- la masa y la tensión frente a la J;
- la evolución de cada cambio aceptado;
- las últimas vueltas, con lo que propuso Qwen y lo que decidió el cálculo;
- las lecciones de la memoria.

Cómo se actualiza:
1. Antes de cada subida a GitHub, `panel.py` regenera `panel/datos.json`, `panel/pieza.bin` (superficie con la
   tensión en cada vértice) y `panel/pieza.png`.
2. El workflow `.github/workflows/panel.yml` publica `optimizador_ia/panel` en GitHub Pages, en aproximadamente
   1 minuto.

No hace falta tener ningún servidor encendido, y solo se muestran ejecuciones con las reglas actuales.

## Reanudación tras un apagado o reinicio

Mientras hay una optimización en marcha existe el fichero `EN_CURSO`, con sus argumentos.

Para que se reanude sola:
1. Ejecuta **una vez** `instalar_reanudacion.bat`. Crea la tarea de Windows «MSD optimizador IA - reanudar», que se
   lanza al iniciar sesión.
2. Si el PC se reinicia a mitad (por ejemplo, por Windows Update, como el 15-12 a las 04:11), al volver a entrar
   en Windows se espera 90 s a que arranque Ollama y se relanza con los mismos argumentos. Continúa desde la mejor
   pieza guardada.

Cuándo no se reanuda:
- si se cierra la ventana a mano;
- si se pide parar (`parar_optimizacion.bat` o `!parar`);
- si termina de forma normal.

Para quitar la tarea: `desinstalar_reanudacion.bat`.

## Copia en GitHub (automática)

Tras cada iteración y al terminar, el programa sube `optimizador_ia/` al repositorio del proyecto
(`Hugiko/msd-soporte-optimizacion`, rama `main`) a modo de almacenamiento: código, memoria, registros, recetas y la
mejor pieza de cada ejecución. Solo hace commit de esa carpeta y de `.gitignore`, así que no arrastra otros cambios del
proyecto. No se suben los secretos (`discord_webhooks.json`, `discord_bot.json`) ni los ficheros pesados que se pueden
regenerar: resultados brutos de MAPDL, `campos.npz` y el STL de cada iteración, que se reconstruye con la receta. Va en
segundo plano, y si falla se reintenta en la siguiente subida. Para no subir nada: `--sin-github`.

## Memoria y continuidad (todo automático)

Qwen no cambia sus pesos. Lo que aprende se guarda en disco, en `memoria\`, y se carga en cada ejecución:
- `experiencias.jsonl`: lo escribe el programa tras cada vuelta. Recoge qué se propuso (forma, zona, porqué,
  predicción) y qué pasó: el motivo del rechazo, o la masa y la tensión calculadas y la decisión. Es objetivo.
- `lecciones.md`: tras cada vuelta, Qwen reescribe su lista de 10 lecciones como máximo, concretas y con lugares y
  medidas. Solo cuenta como positivo lo que se calculó y se aceptó (bajó la masa o bajó la tensión).

Al arrancar, las lecciones y las 8 últimas experiencias (resumidas en palabras, sin JSON) van en sus instrucciones fijas. Dentro de la ejecución
también ve el historial completo.

**Cada ejecución continúa desde la mejor pieza de la anterior.** No carga el STL: reconstruye la pieza aplicando
sobre la J la receta de operaciones aceptadas y comprueba que la masa coincide. Para volver a empezar desde la J:
`optimizar_ia.bat --desde-J`. Para borrar lo aprendido: borrar la carpeta `memoria\`.
`sembrar_memoria.py runs\<fecha> ...` añade a la memoria ejecuciones antiguas; solo se usó una vez, con las pruebas.

Cada cambio se valida **por separado**: los que no cumplen se quitan de la propuesta y se le explica el motivo, y los
demás se calculan. Si no queda ninguno, tiene hasta 4 intentos por iteración.

## Calibración del evaluador (desviación respecto al enunciado)

El evaluador no da exactamente los 199,5 MPa de Workbench con la J:
- 227 MPa en bruto con la malla normal;
- 250 MPa con la malla fina.

La diferencia está en zonas de concentración muy localizadas: un filo convexo de 22° real del CAD y la zona del
máximo de Workbench, donde la esfera de refinado de Workbench quedaba a unos 13 mm. Se aplica un factor de calibración
`k = 199,5 / métrica_bruta` (0,879 en malla normal, 0,797 en fina), guardado en `validacion\calibracion.json`. Todas
las tensiones que se muestran están en "MPa equivalentes al informe"; el valor bruto se guarda en `metricas.json`.

Además, como cada pieza se remalla entera, la métrica tiene un **ruido de unos ±8 MPa entre mallas** (en la prueba,
quitar 0,2 g la bajó de 199,5 a 191,8 MPa). Una bajada de pocos MPa no es una mejora física.

**Comprobación recomendada en Workbench:** poner en la J una esfera de refinado de 1 mm en (−14,6; −112,6; 20,6) y
ver si la tensión sube hacia 250 MPa. Si sube, el 199,5 del informe no está convergido ahí.

## Ver lo que hace en directo

La ventana del optimizador (la abre `optimizar_ia.bat` o el bot) muestra en directo y en color:
- lo que se le manda a Qwen (las instrucciones fijas solo en la primera vuelta);
- lo que escribe `qwen3-vl` al mirar el mapa;
- la respuesta de Qwen según la va generando y su propuesta ordenada;
- los rechazos con su motivo;
- el mallado y MAPDL;
- la decisión y la comparación entre predicción y resultado.

Todo queda también en `runs\<fecha>\progreso.log`.

## Condiciones de cálculo (iguales que la pieza J del informe)

Copiadas del `ds.dat` de Workbench del sistema J (SYS-9) y comprobadas resolviendo **la malla exacta de la J** con
las condiciones que escribe el evaluador (`tmp/verificar_condiciones_J.py`): 199,2 MPa frente a 199,5 de Workbench, en el
mismo nodo, y diferencia nodo a nodo p99 = 0,13 MPa.

- 42 258 N en −X en el centro del bulón, repartida a los dos orificios con un RBE3 (contacto MPC deformable).
- Base (BASE_APOYO de Workbench): apoyo solo a compresión (contacto sin fricción, keyopt 10 = 1 y 18 = 1) contra un
  objetivo rígido fijo. Incluye la cara z = 0 **y dos franjas verticales de 1 mm** en la parte baja de la cara delantera
  (y −11,5…4,5 e y −152,3…−139,6), igual que la selección del grupo en Workbench.
- Taladros de los pernos: apoyo cilíndrico (radial y tangencial fijos, axial libre).
- Cabezas de los pernos: Remote Displacement uz = 0 en **las mismas caras que en Workbench** (corona r 5,3–8 del collar
  en los pernos 1 y 3; cara del cajeado en los 2 y 4), con el piloto en el mismo punto que Workbench (centroide de la cara).
  Las caras y pilotos se guardan en `geometria/condiciones_J.npz`.
- S235: E = 210 GPa, ν = 0,3, ρ = 7850 kg/m³; SOLID187, ≤ 128 000 nodos.
- Métrica: von Mises máximo en la selección METRICA de Workbench: todo menos z < 2 mm, r < 10,3 mm (pernos 1 y 3) y
  r < 14 mm (pernos 2 y 4) hasta z = 25 mm, y r < 12,5 mm alrededor del bulón en las orejetas. Cada nodo toma la etiqueta
  del nodo más cercano de la malla de la J (en la J coincide nodo a nodo con Workbench). Además se excluyen 5 mm
  alrededor de las franjas delanteras: el borde del contacto es una singularidad que crece al refinar (hasta 900 MPa
  con malla fina), mientras que con la malla de Workbench esa zona no pasa de 94 MPa en la J. Esas zonas excluidas
  están protegidas: ningún corte llega a ellas.
- Calibración: con su propia malla, el evaluador da para la J 205,5 MPa (normal) y 232,7 MPa (fina), en el mismo punto
  que Workbench (escotadura inferior, (−14,6; −112,6; 20,6)). Los factores k = 0,971 y 0,857 llevan la J a los 199,5 del informe.
- Se acepta si ≤ 215 MPa y además baja la masa, o baja la
  tensión más que el ruido de malla (8 MPa) añadiendo como mucho 2 g por MPa ganado (tope 40 g); si queda a menos de 10 MPa del límite se
  confirma con malla fina.

## Comprobaciones antes de calcular (si fallan, se le explica a la IA y lo corrige)

Las reglas van en las instrucciones de la IA para que las cumpla al proponer; el programa solo comprueba lo que no
puede garantizar por construcción: caja envolvente sin crecer en X ni Z y ≤ 180 mm en Y · techos ≥ 45° (imprimible) · sin restos de menos de 1,5 mm · primitivas puras con cotas ≥ 1,5 mm.
Pernos, asientos y bulón no se comprueban: están protegidos por construcción. No hay mínimo de masa quitada. Si la
predicción del porqué no cuadra con la tensión del material quitado, se le avisa, pero no se rechaza.

Además, sin gastar un cálculo de MAPDL, se rechaza una propuesta que casi no cambia la pieza (menos de 0,1 g): suele
pasar cuando las formas caen fuera del material o dentro de zonas protegidas. Las zonas de baja tensión que se le
pasan a Qwen ya excluyen el material protegido.

## Arreglos automáticos (para que no se pierdan propuestas)

- **Restos finos:** si un corte deja láminas de menos de 1,5 mm, se quitan enteras con formas «envolvente» que se
  añaden a la operación. En tensión plana, una lámina tan fina no trabaja.
- **Trozos sueltos y cavidades:** se quita el trozo suelto y se rellena la cavidad, salvo que el trozo toque material
  protegido.
- **Material añadido que queda suelto** (solo apoyado en una cara, sin volumen común): se desplaza 0,6–3 mm hacia la
  pieza hasta que se une. Las caras inferiores en el aire se prolongan hacia abajo hasta apoyar.
- **Mallado:**
  - aristas no manifold tras el remallado: se reparan antes de refinar;
  - triángulos que se cortan: se borran y se cierra el agujero;
  - fallo de HXT: se pasa a Delaunay.
- **MAPDL rechaza la forma de algún elemento:**
  - se vuelve a mallar con h ×0,97 y, si sigue fallando, con Delaunay y h ×1,03;
  - como último recurso se calcula con `SHPP,WARN`. Son unos pocos elementos de 60 000–70 000, y si falsean algo es
    al alza (pico local), así que nunca hacen aceptar una pieza peor.
- **Avisos de diseño a Qwen:**
  - con más de 25 MPa de margen, o tras un refuerzo aceptado, se le pide quitar material en huecos grandes;
  - cerca del límite y con mejoras pequeñas, se le propone reforzar y aligerar en la misma propuesta.
- **Bloqueos:** Ctrl+C no corta la ejecución, porque se usa para copiar. Para pararla, `parar_optimizacion.bat`: termina
  la iteración en curso y guarda.
- **Reconstrucción:** si cambian las reglas (`REGLAS_VERSION`) o la receta no reproduce la masa, la mejor pieza se
  reconstruye desde J con las reglas actuales y se recalcula antes de seguir.
- **Caídas nativas:** `vigilante.py` lanza el optimizador (lo usan `optimizar_ia.bat` y el bot de Discord). Si el
  proceso muere de golpe, lo relanza y continúa desde la mejor pieza guardada, hasta 5 veces, y avisa por Discord.
  - Una caída así es un fallo de memoria de una librería nativa (gmsh, pymeshlab): el 15-12 hubo uno, código
    0xc0000374, al mallar.
  - No relanza si se pidió parar ni si el optimizador paró por un error controlado.
- **Git:** si `git` no está en el PATH de Windows, se busca en `C:\Program Files\Git`.

## Canales de Discord

Los webhooks están en `discord_webhooks.json` (secreto, fuera de git). Si falta uno, sus mensajes van a `todo`.

| Canal | Qué llega |
|---|---|
| `estado` | **Un único mensaje que se edita**: masa (y % frente a J), von Mises y margen, iteración, qué está haciendo, última decisión, imagen de la pieza actual y enlace al panel. |
| `mejoras` | Solo los cambios **aceptados**, con la imagen de tensiones y el porqué. |
| `ejecuciones` | Todas las iteraciones (también descartadas y rechazadas), inicio, fin y el STL de la mejor pieza. Si el canal es de tipo **foro**, se crea un post por ejecución; si es de texto, van seguidos. |
| `alertas` | Caídas y relanzamientos, errores, ejecución terminada o que no arranca. |
| `razonamiento` | El detalle agrupado: herramientas de Qwen, ajustes automáticos, rechazos, lecciones. |

## Crear el bot de Discord (una sola vez, unos 10 minutos)

1. Entra en <https://discord.com/developers/applications> con tu cuenta y pulsa **New Application**. Nombre, por
   ejemplo, «Optimizador Soporte 6». Acepta.
2. Menú **Bot**:
   - pulsa **Reset Token** y copia el token (solo se ve una vez);
   - activa **Message Content Intent** (en *Privileged Gateway Intents*) y guarda.
3. Menú **OAuth2 › URL Generator**: marca el scope **bot** y, en *Bot Permissions*, **View Channels**, **Send
   Messages**, **Read Message History** y **Manage Webhooks** (esta última solo si quieres que el bot pueda ver los
   webhooks; no es imprescindible). Abre la URL generada y añade el bot a tu servidor.
4. En Discord, **Ajustes de usuario › Avanzado › Modo desarrollador**: actívalo. Así puedes copiar identificadores:
   - clic derecho en el canal del proyecto › **Copiar ID del canal**;
   - clic derecho en tu nombre › **Copiar ID de usuario**.
5. Webhook **nuevo** para la app de la presentación (no uses el del programa antiguo): en el canal del proyecto,
   **Editar canal › Integraciones › Webhooks › Nuevo webhook**, nómbralo «App presentación» y **Copiar URL del
   webhook**.
6. Crea `optimizador_ia\discord_bot.json` con el Bloc de notas:

   ```json
   {"token": "TOKEN_DEL_BOT", "canal_id": 123456789012345678, "usuario_id": 123456789012345678,
    "webhook_app": "URL_DEL_WEBHOOK_NUEVO"}
   ```

   Este archivo es secreto: ya está en `.gitignore`.
7. Doble clic en `bot_discord.bat`. Debe decir «Bot conectado». Para que arranque solo con Windows:
   `instalar_autoarranque_bot.bat`.
8. En la app de la presentación (diapositiva 16 › «Configurar conexión»), pega la **misma URL del webhook nuevo**.

El bot solo obedece en el canal del proyecto, y solo a tu usuario o a los mensajes del webhook de la app.
Ejecuta una única optimización a la vez.

## Uso

- **Desde Discord:** `!optimizar 10` (10 iteraciones; máximo 200), `!estado`, `!parar`.
- **Desde la presentación:** botón «Lanzar optimización» de la diapositiva 16.
  - La app manda `!optimizar N` por el webhook nuevo.
  - El optimizador va editando ese mismo mensaje con la iteración, la masa, la métrica, la decisión y la imagen.
  - La app lo consulta cada 5 s.
  - Así la app solo conoce la URL de su webhook y no necesita ningún token del bot.
- **A mano:** `optimizar_ia.bat 5`, o con opciones: `optimizar_ia.bat --iteraciones 5 --sin-mejora 4 --horas 8`
  (`--prueba` pone "[PRUEBA]" en los mensajes de Discord).
- **Parar:** `!parar` en Discord, o cerrar la ventana del optimizador. Con `!parar` termina el paso en curso; si está
  calculando con MAPDL, puede tardar unos minutos.
- **Requisitos en el PC:** Ollama abierto (si no responde, el optimizador lo arranca) y Ansys Workbench **cerrado**,
  porque la licencia Student admite una sola sesión. Si Workbench está abierto, el optimizador avisa y espera.

Cada iteración dura unos 5 minutos (medido en la prueba):
- visión: 10–20 s;
- Qwen: unos 30 s por intento, hasta 4 intentos;
- mallado: unos 10 s;
- MAPDL: unos 3,5 minutos;
- malla fina, solo si la pieza queda cerca del límite: unos 4 minutos más.

Por defecto se para:
- tras 4 iteraciones seguidas sin mejora;
- a las 8 horas;
- o al llegar al número pedido.

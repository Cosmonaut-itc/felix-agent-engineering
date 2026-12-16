# Preparar el brief de revisión

1. Tras **Riesgo** y **Pre-vuelo** de [Revisión](revision.md), abre con
   `Nivel: <nivel> por <señal o ruta>`. Copia el brief original y su condición
   de terminado sin reescribir. Añade las decisiones registradas, la ronda,
   el checkout accesible, base y SHA exactos, los checks pendientes o ya
   rotos y las condiciones del despacho. Da a cada revisor contexto nuevo
   y acceso a los objetos Git y artefactos. Deja fuera conversaciones privadas,
   el razonamiento del autor y cualquier veredicto sugerido.
2. Incluye en el propio encargo la matriz y definiciones de **Clase**, la
   regla **Diferible** cuando corresponda y las peticiones de **Prueba** y
   **Hallazgos**. Toma el texto vigente de Revisión. Conserva las respuestas
   y objeciones abiertas junto a los hallazgos previos.
3. Adjunta el diff que debe leer. En completa entrega a cada asiento todo
   `git diff BASE HEAD_NUEVO`. En delta incluye el **Registro** según esa
   regla y `git diff ÚLTIMO_REVISADO HEAD_NUEVO` desde el último SHA que
   juzgó ese asiento. Tras rebase añade
   `git range-diff BASE_ANTERIOR..ÚLTIMO_REVISADO BASE..HEAD_NUEVO`.
   Pide el estado de cada id. Si hay dudas, sigue los llamadores y abre
   el diff completo. Aplica **Ronda delta** para decidir cuándo volver a
   completa y qué reportar fuera del delta.
4. Por cada evidencia vigente, da una sola referencia que el revisor pueda
   abrir, con SHA, comando, entradas, alcance y resultado. Evita pegar el
   log o pedir otra lectura idéntica. Si cambia la instantánea, falta una
   entrada o hay que reproducir un hallazgo, recupera la fuente y verifica
   de nuevo lo afectado. Conserva los comandos y salidas que exige **Prueba**.
   El orquestador sigue leyendo el diff completo en el veto.

## Dos ejemplos reproducibles

Desde la raíz de PAO en el host de pruebas, ejecuta
`bash tests/briefs-revision.sh`. Abre los archivos `completa.despues` y
`delta.despues` en la carpeta indicada. El primero introduce un filtro
que falla para cero. El segundo lo corrige tras un rebase y pierde el uno.
La prueba reconstruye ambos filtros desde sus SHA y comprueba esos límites.

Cada `.antes` contiene el mismo encargo más una copia del fuente ya incluido
en el diff y el log completo de la prueba dirigida. El guion mide bytes con
`wc -c` y cuenta los dos bloques extra que el lector deja de recibir por
ronda. Es una comparación sintética del material enviado, independiente
del proxy. El tamaño cambia con las reglas vigentes.

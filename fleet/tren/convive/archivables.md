# Poda y compresión de `archivables`: conviven

La poda, la compresión y el informe son de la pasada horaria. Un tick de la
versión anterior encuentra cada copia en su ruta de siempre o la vuelve a
crear, y no mira ni los apartados ni el taller. Mientras poda, la pasada tiene
el candado del repo, igual que el tick.

Las tres preguntas del README:

1. ¿Cambia el contenido de un evento u otro dato que este código entrega a otro
   módulo para guardarlo? **No.** Sólo imprime su informe y escribe las sumas
   junto a los paquetes entregados.
2. ¿Cambia el significado de un campo guardado, aunque sólo cambie quien lo
   lee? **No.** Lee las mismas fases y referencias. Las cuarentenas de versiones
   anteriores se informan y quedan intactas.
3. ¿Cambia algo de lo que el tick y sus coordinadores se pasan: archivos,
   argumentos, descriptores, variables de entorno, señales o códigos de salida?
   **No.** `pao-tren archivables` puede salir ahora con 65, pero ni el tick ni
   los coordinadores lo ejecutan. Lo lanza launchd por intervalo, que no
   interpreta el código, y ningún guion del repositorio lo lee.

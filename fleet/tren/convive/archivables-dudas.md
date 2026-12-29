# `archivables` conserva en tres dudas más: conviven

La pasada horaria conserva una copia si sus atributos de Git cambian los bytes
al crearla, no toca un registro de sumas ajeno e informa de los apartados
aunque no pueda leer el inventario. Un tick de la versión anterior no ejecuta
nada de esto y sigue encontrando o creando cada copia en la misma ruta.

Las tres preguntas del README:

1. ¿Cambia el contenido de un evento u otro dato que este código entrega a otro
   módulo para guardarlo? **No.** Las filas de sumas son las mismas.
2. ¿Cambia el significado de un campo guardado, aunque sólo cambie quien lo
   lee? **No.** Lee las mismas fases y referencias.
3. ¿Cambia algo de lo que el tick y sus coordinadores se pasan: archivos,
   argumentos, descriptores, variables de entorno, señales o códigos de salida?
   **No.** El 65 de `pao-tren archivables` cubre ahora un caso más, pero ni el
   tick ni los coordinadores lo ejecutan.

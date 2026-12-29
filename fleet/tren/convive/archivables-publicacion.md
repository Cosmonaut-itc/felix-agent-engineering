# `archivables` publica las sumas sin pisar lo ajeno: convive

La pasada horaria ya no cuenta como retenido un almacén de apartados vacío, y
publica el registro de sumas sin perder lo que otro escriba a la vez. Un tick de
la versión anterior no ejecuta nada de esto ni lee ese registro.

Las tres preguntas del README:

1. ¿Cambia el contenido de un evento u otro dato que este código entrega a otro
   módulo para guardarlo? **No.** El registro conserva nombre, sitio y formato.
2. ¿Cambia el significado de un campo guardado, aunque sólo cambie quien lo
   lee? **No.** Lee las mismas fases y referencias.
3. ¿Cambia algo de lo que el tick y sus coordinadores se pasan: archivos,
   argumentos, descriptores, variables de entorno, señales o códigos de salida?
   **No.** El 65 de `pao-tren archivables` deja de salir en un caso, pero ni el
   tick ni los coordinadores lo ejecutan.

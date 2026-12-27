# `archivables` revisa cada checkout y comprime lo entregado

Cambia sólo la pasada de `archivables`. Un tick no lee nada de lo que
comprime: ya salió de `hasito/` y su lote está cerrado y sin referencias.
Tampoco cambia el ledger, la config ni lo que el tick acuerda con sus
coordinadores. Un checkout conservado se queda donde el tick ya sabe
tratarlo: lo reutiliza si está limpio y lo rechaza con `worktree-no-valido`
si alguien cambió un archivo versionado, igual que antes de la poda.

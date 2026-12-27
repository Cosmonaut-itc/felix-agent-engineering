# `archivables` revisa cada checkout y comprime lo entregado

Cambia sólo la pasada de `archivables`. Un tick no lee nada de lo que
comprime: ya salió de `hasito/` y su lote está cerrado y sin referencias.
Tampoco cambia el ledger, la config ni lo que el tick acuerda con sus
coordinadores. Conservar un checkout de más no afecta al tick, que lo
reutiliza o lo vuelve a crear como hasta ahora.

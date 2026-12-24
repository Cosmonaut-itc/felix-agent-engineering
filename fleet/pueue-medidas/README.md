# Medidas del desk por grupo

Cada minuto anota la carga del desk, cuántas tareas corren y esperan en cada
grupo de Pueue, y la memoria de cada corrida. Sirve para decidir después sobre
cupos y pausas con datos. `guardia.log` rota por tamaño y guarda unos dos días.

Sólo lee. No decide, no pausa, no usa el candado ni el estado de la guardia, y
la guardia no lo lee a él.

## Qué guarda

Un archivo por día en `~/.local/state/pao/pueue-medidas/AAAA-MM-DD.jsonl`, con
la fecha en UTC. Al escribir, quita los de más de 14 días. Cada línea trae:

| Campo | Contenido |
| --- | --- |
| `utc` | Hora de la lectura. |
| `cpu_some`, `io_some`, `io_full`, `memory_some` | Presión PSI a 10 y a 60 segundos. |
| `libre_mib`, `carga` | Memoria disponible y carga de un minuto. |
| `grupos` | Por grupo: `abierto`, `fila` y `corren`, con el número de tarea y sus MiB. |
| `error` | Tipo del error, si no pudo leer la fila. La presión se anota igual. |

La memoria suma la residente de cada proceso del árbol de la tarea. Cuenta más
de una vez la que comparten, y no incluye los contenedores ni los procesos que
se separaron del árbol. Es `null` si no hay un solo proceso raíz reconocible.

No guarda órdenes, etiquetas, rutas ni variables de entorno.

## Instalar en el desk

```sh
install -D -m 644 fleet/pueue-medidas/medidas.py ~/.local/lib/pao-pueue-medidas/medidas.py
install -D -m 644 -t ~/.config/systemd/user fleet/pueue-medidas/units/*
systemctl --user daemon-reload
systemctl --user enable --now pao-pueue-medidas.timer
```

Para pausarlo, crea `~/.local/state/pao/pueue-medidas/apagado`. Para quitarlo:

```sh
systemctl --user disable --now pao-pueue-medidas.timer
```

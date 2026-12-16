#!/usr/bin/env bash
# Ejemplos sintéticos. Conserva el repositorio para inspeccionar los briefs.
set -euo pipefail
reglas="$PWD/skills/felix-mode/references/revision.md"
cd "$(mktemp -d)"
echo "Ejemplos en $PWD"
git init -q
git config user.name Ejemplo
git config user.email ejemplo@example.org
git config commit.gpgsign false
export GIT_AUTHOR_DATE=2025-01-01T00:00:00Z GIT_COMMITTER_DATE=2025-01-01T00:00:00Z
echo '0 1 2' > entradas
git add entradas
git commit -qm entradas
base=$(git rev-parse HEAD)

filtro() {
    echo "import sys
print(int(sys.argv[1]) $1)" > filtro.py
    git add filtro.py
    git commit -qm filtro
}

brief() {
    local ronda=$1 desde=$2 head log antes despues
    head=$(git rev-parse HEAD)
    log="$head.log"
    for n in {2..50}; do
        resultado=$(python3 filtro.py "$n")
        test "$resultado" = True
        echo "python3 filtro.py $n -> $resultado"
    done > "$log"
    {
        cat <<TEXTO
Nivel: normal por filtro local de ejemplo sin persistencia.
Original: añade filtro.py para indicar si el entero recibido es positivo.
Terminado: imprime False para cero y negativos, True para todo positivo.
Ronda $ronda. Revisión independiente en contexto nuevo, sólo lectura desde esta carpeta.
Base $base_actual, SHA $head. Lee el diff adjunto y consulta git show $head:ruta.
Sin descendientes ni tope duro. Prima completar. Inicio $(date -u +%FT%TZ), reloj date -u +%FT%TZ.
Dirigida en $head: python3 filtro.py n para n de 2 a 50, 49 True en $log.
Sin checks pendientes ni fallos previos conocidos. Emite veredicto sobre el SHA.
TEXTO
        sed -n '/^- \*\*Prueba\./,/^- \*\*Rondas\./{ /^- \*\*Rondas\./!p; }
                /^- \*\*Hallazgos\./,/^- \*\*Registro\./{ /^- \*\*Registro\./!p; }' "$reglas"
        if [[ $ronda == delta ]]; then
            echo "Último revisado $primero sobre $base. Registro de la ronda 1:"
            printf 'id\tronda\tprobabilidad\tgravedad\tseveridad\testado\tevidencia\n'
            printf 'F1\t1\talta\tmedia\twarning\tcorregido\tentradas:1, python3 filtro.py 0 en %s dio True, se exige False, en %s dio False\n' "$primero" "$head"
            echo 'Respuesta F1: se cambió el límite. Objeción abierta: ¿se conservan los positivos de entradas:1?'
            sed -n '/^- \*\*Ronda delta\./,/^$/p' "$reglas"
            echo 'Amplía a los llamadores y al diff completo si el riesgo lo pide.'
            git range-diff --no-color "$base..$primero" "$base_actual..$head"
        fi
        git diff "$desde" "$head"
        echo 'Cierra con Fricción del entorno.'
    } > "$ronda.despues"
    for regla in Prueba Clase Diferible Hallazgos; do
        grep -Fq -- "- **$regla." "$ronda.despues"
    done
    if [[ $ronda == delta ]]; then
        grep -Fq -- '- **Ronda delta.' "$ronda.despues"
    fi
    cat "$ronda.despues" filtro.py "$log" > "$ronda.antes"
    antes=$(wc -c < "$ronda.antes")
    despues=$(wc -c < "$ronda.despues")
    echo "$ronda: $antes -> $despues bytes, ahorro $((antes - despues)), 2 lecturas redundantes evitadas"
}

comprobar() {
    local observado
    observado=$(git show "$1:filtro.py" | python3 - "$2")
    echo "$1 entrada $2: $observado, intención $3"
    test "$observado" = "$4"
}

git checkout -qb cambio
filtro '>= 0'
primero=$(git rev-parse HEAD)
base_actual=$base
brief completa "$base"
comprobar "$primero" 0 False True
comprobar "$primero" 1 True True

git checkout -qb destino "$base"
echo 'Ejemplo' > README
git add README
git commit -qm contexto
base_actual=$(git rev-parse HEAD)
git checkout -q cambio
git rebase -q destino
filtro '> 1'
brief delta "$primero"
comprobar HEAD 0 False False
comprobar HEAD 1 True False

#!/bin/bash
# Run from the checkout root, under the runner's Bash (including macOS Bash 3).
set -euo pipefail

# Only external commands go through run. Keep the failure even if later suites pass.
failed=0
run() {
    printf '+ %s\n' "$*"
    "$@" || { printf '::error::Failed: %s\n' "$*" >&2; failed=1; }
}

fleet() {
    run tests/pao-worktree-test.sh
    run python3 -I -m unittest discover -s fleet/deskpolicy/tests -v
    run python3 -I -m unittest discover -s fleet/gha-runner/tests -v
    run python3 -I -m unittest discover -s fleet/pueue-vigilante/tests -v
    if [ "$RUNNER_OS" = macOS ]; then
        run /usr/bin/python3 --version
        run /usr/bin/python3 -I -m unittest discover -s fleet/pueue-vigilante/tests -v
        run /usr/bin/python3 -I -m unittest discover -s scripts/hosts/aviso-disco/tests -v
    else
        run python3 -I -m unittest discover -s fleet/pueue-medidas/tests -v
    fi
}

temporales() {
    run /usr/bin/python3 -I -m unittest discover -s scripts/hosts/temporales/tests -v
}

pao() {
    run bin/pao check
    run tests/pstack-refs-test.sh
    run env PAO_TEST_JOBS="$1" PAO_TEST_GROUP="$2" tests/pao-test.sh
}

macos_parallel() {
    local root group i
    local groups=(fleet pao) pids=()
    root=$(mktemp -d "$RUNNER_TEMP/check.XXXXXX")
    for group in "${groups[@]}"; do
        printf 'Starting %s\n' "$group"
        (
            SECONDS=0
            export HOME="$root/$group/home" TMPDIR="$root/$group/tmp"
            export XDG_STATE_HOME="$HOME/state" XDG_CACHE_HOME="$HOME/cache"
            export XDG_CONFIG_HOME="$HOME/config" XDG_DATA_HOME="$HOME/data"
            mkdir -p "$HOME" "$TMPDIR"
            case "$group" in
                fleet) fleet ;;
                pao) pao 2 macos-main ;;
                *) exit 2 ;;
            esac
            printf '%s took %ss\n' "$group" "$SECONDS"
            exit "$failed"
        ) > "$root/$group.log" 2>&1 &
        pids+=("$!")
    done
    for i in "${!pids[@]}"; do
        group=${groups[$i]}
        wait "${pids[$i]}" || { printf '::error::Failed group: %s\n' "$group"; failed=1; }
        printf '::group::%s\n' "$group"
        cat "$root/$group.log" || failed=1
        printf '::endgroup::\n'
    done
}

desk_cleanup() {
    run python3 -I -m unittest discover -s scripts/hosts/limpieza-desk/tests -v
}

check_home() {
    export HOME="$RUNNER_TEMP/pao-check-home"
    export XDG_STATE_HOME="$HOME/state"
    mkdir -p "$HOME"
}

case "$RUNNER_OS:${1:-}" in
    Linux:)
        fleet
        temporales
        desk_cleanup
        check_home
        pao 3 all
        ;;
    macOS:)
        macos_parallel
        # Timing-sensitive suites must not overlap the background jobs or each other.
        # The real lsof scan in temporales can time out under load.
        printf '::group::temporales\n'
        SECONDS=0
        temporales
        printf 'temporales took %ss\n::endgroup::\n' "$SECONDS"
        run /usr/bin/python3 -I -m unittest discover -s fleet/git-memoria/tests -v
        desk_cleanup
        check_home
        run env PAO_TEST_GROUP=macos-serial tests/pao-test.sh
        ;;
    Windows:)
        desk_cleanup
        check_home
        pao 3 windows-main
        exit "$failed"
        ;;
    Windows:felix)
        check_home
        run env PAO_TEST_JOBS=3 PAO_TEST_GROUP=windows-felix tests/pao-test.sh
        ;;
    *) echo 'Unknown CI partition' >&2; exit 2 ;;
esac
run tests/felix-mode-scripts-test.sh
run tests/duplicate-session-guard-test.sh
exit "$failed"

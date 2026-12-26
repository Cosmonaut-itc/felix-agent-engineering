#!/bin/bash

# Cases and their helpers are invoked through the test-case dispatch loop.
# shellcheck disable=SC2329

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P) || exit 1
TEST_BASH=${PAO_TEST_BASH:-$BASH}
TEST_TMP=$(mktemp -d "${TMPDIR:-/tmp}/pao-test.XXXXXX") || exit 1
export HOME=$TEST_TMP/bootstrap-home
export XDG_STATE_HOME=$HOME/state
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null
export GIT_AUTHOR_NAME=pao-test GIT_AUTHOR_EMAIL=pao-test@example.invalid
export GIT_COMMITTER_NAME=$GIT_AUTHOR_NAME GIT_COMMITTER_EMAIL=$GIT_AUTHOR_EMAIL
export MSYS=winsymlinks:nativestrict
unset PAO_MANIFEST PAO_NO_PLUGINS PAO_LOCK_PID PAO_UPDATE_ERROR PAO_UPDATE_WARN
mkdir -p "$HOME" "$TEST_TMP/guards"
trap 'rm -rf "$TEST_TMP"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

for guarded in launchctl crontab schtasks claude codex; do
    cat > "$TEST_TMP/guards/$guarded" <<'GUARD'
#!/bin/bash
printf 'forbidden external command: %s\n' "$0" >&2
exit 99
GUARD
    chmod +x "$TEST_TMP/guards/$guarded"
done
printf '#!/bin/bash\nexit 0\n' > "$TEST_TMP/guards/osascript"
chmod +x "$TEST_TMP/guards/osascript"
REAL_RM=$(command -v rm)
cat > "$TEST_TMP/guards/rm" <<GUARD
#!/bin/bash
if [ -e "\$HOME/fail-rm" ]; then
    for arg in "\$@"; do case "\$arg" in *pao-readme) exit 1 ;; esac; done
fi
exec "$REAL_RM" "\$@"
GUARD
chmod +x "$TEST_TMP/guards/rm"
export PATH=$TEST_TMP/guards:$PATH

prepare_template() {
    git clone --quiet --no-local "$REPO" "$TEST_TMP/template" || return 1
    local path
    for path in bin tests manifest vendor .gitattributes .github README.md docs configs skills; do
        [ ! -e "$REPO/$path" ] || cp -R "$REPO/$path" "$TEST_TMP/template/" || return 1
    done
    git -C "$TEST_TMP/template" add -A || return 1
    git -C "$TEST_TMP/template" -c core.hooksPath=/dev/null commit --quiet --allow-empty -m 'test fixture' || return 1
    git -C "$TEST_TMP/template" checkout --quiet -B main || return 1
}

fixture() {
    local dir=${1:-$TEST_TMP/case-$CASE}
    mkdir -p "$dir/home space"
    export HOME=$dir/home\ space XDG_STATE_HOME=$dir/home\ space/state
    export PAO_ROOT=$dir/clone\ space
    git clone --quiet --bare "$TEST_TMP/template" "$dir/origin.git"
    git clone --quiet "$dir/origin.git" "$PAO_ROOT"
    PAO_ROOT=$(cd "$PAO_ROOT" && pwd -P)
    export PAO_MANIFEST=$PAO_ROOT/manifest
    STATE=$XDG_STATE_HOME/pao
}

pao() { "$TEST_BASH" "$PAO_ROOT/bin/pao" "$@"; }
install_pao() { pao install --no-schedule --no-plugins; }
assert_no() { if "$@"; then printf 'assertion failed: ! %s\n' "$*" >&2; return 1; fi; }
assert() { "$@" || { printf 'assertion failed: %s\n' "$*" >&2; return 1; }; }

clean_install() {
    fixture
    install_pao
    local kind src dest _extra count=0
    while read -r kind src dest _extra; do
        case "$kind" in
            file)
                dest=$HOME/${dest#\~/}
                if [ "$_extra" = si-existe ]; then
                    assert test ! -e "$(dirname "$dest")"
                    assert grep -F $'skipped\t'"$dest"$'\tdirectorio ausente' "$STATE/status"
                    continue
                fi
                assert test -L "$dest"
                assert test "$(readlink "$dest")" = "$PAO_ROOT/$src"
                count=$((count + 1)) ;;
            skill)
                assert test "$(readlink "$HOME/.agents/skills/$dest")" = "$PAO_ROOT/$src"
                assert test "$(readlink "$HOME/.claude/skills/$dest")" = "$PAO_ROOT/$src"
                count=$((count + 2)) ;;
            ref)
                assert test "$(readlink "$HOME/.agents/$src")" = "$PAO_ROOT/$src"
                assert test "$(readlink "$HOME/.claude/$src")" = "$PAO_ROOT/$src"
                count=$((count + 2)) ;;
        esac
    done < "$PAO_MANIFEST"
    assert test "$count" = 89
    assert test ! -e "$HOME/.agents/skills/animate-expo"
    assert test ! -e "$HOME/.codex/opencode.json"
    assert test ! -e "$HOME/Library/LaunchAgents/com.github.cosmonaut-itc.pao.plist"
    assert grep -q '^overall ok$' "$STATE/status"
    assert grep -F $'skipped\tpstack-refs\t--no-plugins' "$STATE/status"
}

file_if_present() {
    fixture
    mkdir -p "$HOME/.config/codex-cli"
    install_pao
    assert test "$(readlink "$HOME/.config/codex-cli/AGENTS.md")" = "$PAO_ROOT/configs/codex/AGENTS.md"
    assert grep -q '^overall ok$' "$STATE/status"
    install_pao > "$HOME/second"
    assert grep -qx unchanged "$HOME/second"
    pao uninstall
    assert test ! -L "$HOME/.config/codex-cli/AGENTS.md"
    assert test -d "$HOME/.config/codex-cli"
}

idempotent_install() {
    fixture
    install_pao
    install_pao > "$HOME/second"
    assert grep -qx unchanged "$HOME/second"
    assert test ! -e "$STATE/backups"
    assert grep -q '^overall ok$' "$STATE/status"
}

backup_real_files() {
    fixture
    mkdir -p "$HOME/.codex" "$HOME/.claude"
    cp "$PAO_ROOT/configs/codex/AGENTS.md" "$HOME/.codex/AGENTS.md"
    printf 'personal rules\n' > "$HOME/.claude/CLAUDE.md"
    install_pao
    local identical different
    identical=$(find "$STATE/backups" -path '*/.codex/AGENTS.md')
    different=$(find "$STATE/backups" -path '*/.claude/CLAUDE.md')
    assert cmp -s "$identical" "$PAO_ROOT/configs/codex/AGENTS.md"
    assert grep -qx 'personal rules' "$different"
    assert test -L "$HOME/.codex/AGENTS.md"
    assert test -L "$HOME/.claude/CLAUDE.md"
}

backup_real_directory() {
    fixture
    mkdir -p "$HOME/.agents/skills/felix-mode"
    printf 'preserve\n' > "$HOME/.agents/skills/felix-mode/local"
    install_pao
    local saved
    saved=$(find "$STATE/backups" -path '*/felix-mode/local')
    assert grep -qx preserve "$saved"
    assert test -L "$HOME/.agents/skills/felix-mode"
}

held_file() {
    fixture
    install_pao
    rm "$HOME/.codex/AGENTS.md"
    printf 'local\n' > "$HOME/.codex/AGENTS.md"
    pao sync
    assert test ! -L "$HOME/.codex/AGENTS.md"
    assert grep -qx local "$HOME/.codex/AGENTS.md"
    assert grep -q '^held' "$STATE/status"
    assert grep -q '^overall warn$' "$STATE/status"
    assert test ! -d "$STATE/backups"
}

retire_both() {
    fixture
    mkdir -p "$HOME/.agents/skills/tdd" "$HOME/.claude/skills" "$HOME/.agents/skills-retired/tdd"
    printf 'retired\n' > "$HOME/.agents/skills/tdd/local"
    ln -s "$PAO_ROOT/skills/felix-mode" "$HOME/.claude/skills/tdd"
    install_pao
    assert test ! -e "$HOME/.agents/skills/tdd"
    assert test ! -L "$HOME/.claude/skills/tdd"
    local saved
    saved=$(find "$HOME/.agents/skills-retired" -name local)
    assert grep -qx retired "$saved"
    assert test -d "$HOME/.agents/skills-retired/tdd"
}

prune_removed() {
    fixture
    install_pao
    printf '\nfile README.md ~/.custom/pao-readme\n' >> "$PAO_MANIFEST"
    install_pao
    sed '/^skill .* research$/d; /^ref .* gestures$/d; /file README.md /d; /file docs\/agent-routing.md /d' "$PAO_MANIFEST" > "$HOME/manifest-altered"
    export PAO_MANIFEST=$HOME/manifest-altered
    ln -s "$HOME/outside" "$HOME/.agents/skills/unmanaged"
    ln -s "$PAO_ROOT/README.md" "$HOME/.codex/unmanaged-file"
    ln -s "$PAO_ROOT/../outside" "$HOME/.agents/skills/outside-via-dotdot"
    ln -s "$PAO_ROOT/missing" "$HOME/.agents/skills/stale"
    ln -s '../../../clone space/missing' "$HOME/.claude/skills/relative-stale"
    pao sync
    assert test ! -L "$HOME/.agents/skills/research"
    assert test ! -L "$HOME/.claude/skills/research"
    assert test ! -L "$HOME/.agents/docs/agent-routing.md"
    assert test ! -L "$HOME/.agents/vendor/emilkowalski/gestures"
    assert test ! -L "$HOME/.claude/vendor/emilkowalski/gestures"
    assert test -L "$HOME/.claude/vendor/emilkowalski/choreograph"
    assert test ! -L "$HOME/.custom/pao-readme"
    assert test ! -L "$HOME/.agents/skills/stale"
    assert test ! -L "$HOME/.claude/skills/relative-stale"
    assert test -L "$HOME/.agents/skills/unmanaged"
    assert test -L "$HOME/.agents/skills/outside-via-dotdot"
    assert test -L "$HOME/.codex/unmanaged-file"
}

incoming() {
    local dir=$TEST_TMP/case-$CASE
    git clone --quiet "$dir/origin.git" "$dir/producer"
    printf '\nincoming change\n' >> "$dir/producer/docs/orchestration.md"
    printf 'new file\n' > "$dir/producer/docs/pao-new.md"
    printf '\nfile docs/pao-new.md ~/.agents/docs/pao-new.md\n' >> "$dir/producer/manifest"
    sed '$d; s/^main() {/main_before_update() {/' "$dir/producer/bin/pao" > "$dir/updated-pao"
    cat >> "$dir/updated-pao" <<'RELEASE'
main() {
    if [ "${1:-}" = sync ]; then printf 'new script\n' > "$HOME/new-script-ran"; fi
    main_before_update "$@"
}
main "$@"; exit $?
RELEASE
    cat "$dir/updated-pao" > "$dir/producer/bin/pao"
    git -C "$dir/producer" add .
    git -C "$dir/producer" -c core.hooksPath=/dev/null commit --quiet -m incoming
    git -C "$dir/producer" push --quiet origin main
}

update_clean() {
    fixture
    install_pao
    local before
    before=$(git -C "$PAO_ROOT" rev-parse HEAD)
    incoming
    pao update
    assert test "$(git -C "$PAO_ROOT" rev-parse HEAD)" != "$before"
    assert grep -q 'incoming change' "$HOME/.agents/docs/orchestration.md"
    assert grep -qx 'new script' "$HOME/new-script-ran"
    assert test "$(readlink "$HOME/.agents/docs/pao-new.md")" = "$PAO_ROOT/docs/pao-new.md"
    assert grep -q '^overall ok$' "$STATE/status"
    assert test ! -d "$STATE/lock"
}

update_conflict() {
    fixture
    install_pao
    printf '\nlocal change\n' >> "$PAO_ROOT/docs/orchestration.md"
    cp "$PAO_ROOT/docs/orchestration.md" "$HOME/expected"
    local before result
    before=$(git -C "$PAO_ROOT" rev-parse HEAD)
    incoming
    set +e
    pao update
    result=$?
    set -e
    assert test "$result" != 0
    assert test "$(git -C "$PAO_ROOT" rev-parse HEAD)" = "$before"
    assert cmp -s "$HOME/expected" "$PAO_ROOT/docs/orchestration.md"
    assert grep -q '^overall error$' "$STATE/status"
    assert grep -q 'docs/orchestration.md' "$STATE/status"
    assert test ! -d "$STATE/lock"
}

bad_manifest() {
    fixture
    local row
    for row in 'unknown whatever' 'skill skills/felix-mode other-name' 'retire felix-mode' 'file README.md ~/.codex/AGENTS.md' 'file ../README.md ~/.bad' 'file README.md /tmp/escape' 'file README.md ~/.other/AGENTS.md siempre' 'file README.md ~/.other/AGENTS.md si-existe extra' \
        'ref skills/felix-mode felix-mode' 'ref vendor/emilkowalski/gestures other-name' 'skill vendor/emilkowalski/gestures gestures' \
        'upstream mattpocock https://example.invalid/skills tags' 'upstream extra https://example.invalid/skills weekly' 'upstream extra ssh://example.invalid/skills head'; do
        cp "$PAO_ROOT/manifest" "$HOME/broken"
        printf '%s\n' "$row" >> "$HOME/broken"
        if PAO_MANIFEST=$HOME/broken pao check; then return 1; fi
    done
}

install_branch_guard() {
    fixture
    git -C "$PAO_ROOT" checkout -qb feature
    if install_pao; then return 1; fi
    assert test ! -e "$STATE/env"
    assert test ! -e "$HOME/.codex/AGENTS.md"
}

lock_behavior() {
    fixture
    install_pao
    sleep 300 &
    local owner=$!
    mkdir "$STATE/lock"
    printf '%s\n' "$owner" > "$STATE/lock/pid"
    pao update > "$HOME/locked"
    assert grep -qx locked "$HOME/locked"
    kill "$owner"
    wait "$owner" 2>/dev/null || true
    pao update
    assert test ! -d "$STATE/lock"
}

update_feature_branch() {
    fixture
    install_pao
    git -C "$PAO_ROOT" checkout -qb feature
    local before
    before=$(git -C "$PAO_ROOT" rev-parse HEAD)
    incoming
    pao update
    assert test "$(git -C "$PAO_ROOT" rev-parse HEAD)" = "$before"
    assert grep -q '^overall warn$' "$STATE/status"
}

uninstall_safe() {
    fixture
    mkdir -p "$HOME/.codex"
    printf 'saved\n' > "$HOME/.codex/AGENTS.md"
    install_pao
    ln -s "$HOME/outside" "$HOME/.agents/skills/unmanaged"
    pao uninstall
    assert test ! -L "$HOME/.codex/AGENTS.md"
    assert test ! -L "$HOME/.agents/skills/felix-mode"
    assert test ! -L "$HOME/.claude/vendor/emilkowalski/gestures"
    assert test -L "$HOME/.agents/skills/unmanaged"
    local saved
    saved=$(find "$STATE/backups" -path '*/.codex/AGENTS.md')
    assert grep -qx saved "$saved"
}


sync_invalid_manifest() {
    fixture
    install_pao
    printf 'unknown broken\n' >> "$PAO_MANIFEST"
    if pao sync; then return 1; fi
    assert grep -q '^overall error$' "$STATE/status"
    assert grep -q 'manifest' "$STATE/status"
    assert test -L "$HOME/.codex/AGENTS.md"
}

update_divergence() {
    fixture
    install_pao
    printf 'local commit\n' > "$PAO_ROOT/local.txt"
    git -C "$PAO_ROOT" add local.txt
    git -C "$PAO_ROOT" -c core.hooksPath=/dev/null commit --quiet -m local
    local before
    before=$(git -C "$PAO_ROOT" rev-parse HEAD)
    incoming
    if pao update; then return 1; fi
    assert test "$(git -C "$PAO_ROOT" rev-parse HEAD)" = "$before"
    assert grep -qx 'local commit' "$PAO_ROOT/local.txt"
    assert grep -q '^overall error$' "$STATE/status"
    assert test ! -d "$STATE/lock"
}

update_fetch_failure() {
    fixture
    install_pao
    git -C "$PAO_ROOT" remote set-url origin "$HOME/missing-origin"
    rm "$HOME/.codex/AGENTS.md"
    if pao update; then return 1; fi
    assert test -L "$HOME/.codex/AGENTS.md"
    assert grep -q '^overall error$' "$STATE/status"
    assert grep -q fetch "$STATE/status"
    assert test ! -d "$STATE/lock"
}

update_fetch_failure_recent() {
    fixture
    install_pao
    git -C "$PAO_ROOT" remote set-url origin "$HOME/missing-origin"
    date +%s > "$STATE/last-fetch"
    pao update
    assert grep -q '^overall warn$' "$STATE/status"
    assert grep -q fetch "$STATE/status"
}

install_locked() {
    fixture
    sleep 300 &
    local owner=$! result=0
    mkdir -p "$STATE/lock"
    printf '%s\n' "$owner" > "$STATE/lock/pid"
    if install_pao 2> "$HOME/err"; then result=1; fi
    kill "$owner"
    wait "$owner" 2>/dev/null || true
    [ "$result" = 0 ] || return 1
    assert grep -q 'en curso' "$HOME/err"
    assert test ! -e "$HOME/.codex/AGENTS.md"
    assert test -d "$STATE/lock"
}

uninstall_locked() {
    fixture
    install_pao
    sleep 300 &
    local owner=$! result=0
    mkdir "$STATE/lock"
    printf '%s\n' "$owner" > "$STATE/lock/pid"
    if pao uninstall 2> "$HOME/err"; then result=1; fi
    kill "$owner"
    wait "$owner" 2>/dev/null || true
    [ "$result" = 0 ] || return 1
    assert grep -q 'en curso' "$HOME/err"
    assert test -L "$HOME/.codex/AGENTS.md"
}

vendor_sync_dirty() {
    fixture
    printf 'local edit\n' >> "$PAO_ROOT/vendor/mattpocock/grilling/SKILL.md"
    if pao vendor-sync 2> "$HOME/err"; then return 1; fi
    assert grep -q 'cambios locales' "$HOME/err"
    assert grep -q 'local edit' "$PAO_ROOT/vendor/mattpocock/grilling/SKILL.md"
}

update_ignored_file() {
    fixture
    install_pao
    local dir=$TEST_TMP/case-$CASE
    git clone --quiet "$dir/origin.git" "$dir/producer"
    mkdir -p "$dir/producer/node_modules"
    printf 'upstream\n' > "$dir/producer/node_modules/pao-ignored"
    git -C "$dir/producer" add -f node_modules/pao-ignored
    git -C "$dir/producer" -c core.hooksPath=/dev/null commit --quiet -m ignored
    git -C "$dir/producer" push --quiet origin main
    mkdir -p "$PAO_ROOT/node_modules"
    printf 'local\n' > "$PAO_ROOT/node_modules/pao-ignored"
    if pao update; then return 1; fi
    assert grep -qx local "$PAO_ROOT/node_modules/pao-ignored"
    assert grep -q '^overall error$' "$STATE/status"
}

prune_retry() {
    fixture
    printf '\nfile README.md ~/.custom/pao-readme\n' >> "$PAO_MANIFEST"
    install_pao
    sed '/file README.md /d' "$PAO_MANIFEST" > "$HOME/manifest-altered"
    export PAO_MANIFEST=$HOME/manifest-altered
    touch "$HOME/fail-rm"
    pao sync || true
    rm "$HOME/fail-rm"
    assert test -L "$HOME/.custom/pao-readme"
    pao sync
    assert test ! -L "$HOME/.custom/pao-readme"
}

vendor_sync_ignored() {
    fixture
    mkdir -p "$PAO_ROOT/vendor/mattpocock/grilling/node_modules"
    printf 'local\n' > "$PAO_ROOT/vendor/mattpocock/grilling/node_modules/pao-local"
    if pao vendor-sync 2> "$HOME/err"; then return 1; fi
    assert grep -q 'cambios locales' "$HOME/err"
    assert test -f "$PAO_ROOT/vendor/mattpocock/grilling/node_modules/pao-local"
}

fake_upstream() {
    local repo=$1 path
    shift
    git init --quiet -b main "$repo"
    printf 'MIT\n' > "$repo/LICENSE"
    for path in "$@"; do
        mkdir -p "$repo/skills/$path"
        printf -- '---\nname: %s\n---\n' "${path##*/}" > "$repo/skills/$path/SKILL.md"
    done
    git -C "$repo" add -A
    git -C "$repo" -c core.hooksPath=/dev/null commit --quiet -m upstream
}

vendor_sync_upstreams() {
    fixture
    local dir=$TEST_TMP/case-$CASE head_commit
    fake_upstream "$dir/released" core/alpha core/omega
    git -C "$dir/released" tag v1.2.0
    git -C "$dir/released" tag v1.10.0
    git -C "$dir/released" tag latest
    fake_upstream "$dir/rolling" beta gamma unlisted
    grep -v '^upstream \|^skill vendor/\|^ref vendor/' "$PAO_MANIFEST" > "$HOME/manifest-vendor"
    printf '%s\n' "upstream released file://$dir/released tags" 'skill vendor/released/alpha alpha' \
        "upstream rolling file://$dir/rolling head" 'skill vendor/rolling/beta beta' 'ref vendor/rolling/gamma gamma' >> "$HOME/manifest-vendor"
    export PAO_MANIFEST=$HOME/manifest-vendor
    pao vendor-sync > "$HOME/out"
    head_commit=$(git -C "$dir/rolling" rev-parse HEAD)
    assert grep -qx 'released changed none -> v1.10.0' "$HOME/out"
    assert grep -qx "rolling changed none -> ${head_commit:0:12}" "$HOME/out"
    assert grep -qx 'tag=v1.10.0' "$PAO_ROOT/vendor/released/UPSTREAM"
    assert test -f "$PAO_ROOT/vendor/released/alpha/SKILL.md"
    assert test ! -e "$PAO_ROOT/vendor/released/omega"
    assert grep -qx "commit=$head_commit" "$PAO_ROOT/vendor/rolling/UPSTREAM"
    if grep -q '^tag=' "$PAO_ROOT/vendor/rolling/UPSTREAM"; then return 1; fi
    assert test -f "$PAO_ROOT/vendor/rolling/gamma/SKILL.md"
    assert test ! -e "$PAO_ROOT/vendor/rolling/unlisted"
    git -C "$PAO_ROOT" add vendor
    git -C "$PAO_ROOT" -c core.hooksPath=/dev/null commit --quiet -m vendor
    pao vendor-sync > "$HOME/out"
    assert grep -qx 'released unchanged' "$HOME/out"
    assert grep -qx 'rolling unchanged' "$HOME/out"
    printf 'updated\n' >> "$dir/rolling/skills/gamma/SKILL.md"
    git -C "$dir/rolling" -c core.hooksPath=/dev/null commit --quiet -am update
    pao vendor-sync > "$HOME/out"
    assert grep -qx "rolling changed ${head_commit:0:12} -> $(git -C "$dir/rolling" rev-parse --short=12 HEAD)" "$HOME/out"
    assert grep -qx updated "$PAO_ROOT/vendor/rolling/gamma/SKILL.md"
    git -C "$PAO_ROOT" add vendor
    git -C "$PAO_ROOT" -c core.hooksPath=/dev/null commit --quiet -m vendor
    printf 'next\n' >> "$dir/released/skills/core/alpha/SKILL.md"
    git -C "$dir/released" -c core.hooksPath=/dev/null commit --quiet -am next
    git -C "$dir/released" tag v1.11.0
    mv "$dir/rolling" "$dir/rolling-offline"
    if pao vendor-sync > "$HOME/out" 2> "$HOME/err"; then return 1; fi
    assert test -z "$(git -C "$PAO_ROOT" status --porcelain --ignored --untracked-files=all -- vendor)"
    mv "$dir/rolling-offline" "$dir/rolling"
    pao vendor-sync > "$HOME/out"
    assert grep -qx 'released changed v1.10.0 -> v1.11.0' "$HOME/out"
    assert grep -qx 'rolling unchanged' "$HOME/out"
    printf 'skill vendor/ghost/alpha alpha2\n' >> "$PAO_MANIFEST"
    if pao vendor-sync 2> "$HOME/err"; then return 1; fi
    assert grep -q 'fuente vendor inválida' "$HOME/err"
    sed -i.bak '$d' "$PAO_MANIFEST"
    printf 'skill vendor/ghost/alpha2 alpha2\n' >> "$PAO_MANIFEST"
    if pao vendor-sync 2> "$HOME/err"; then return 1; fi
    assert grep -q 'vendor/ghost no tiene fila upstream' "$HOME/err"
}

vendor_links() {
    fixture
    local doc=$PAO_ROOT/skills/felix-mode/references/zz-test.md
    printf 'Sigue [animate-expo](../../../vendor/emilkowalski/animate-expo/SKILL.md#reglas).\n' > "$doc"
    pao check > "$HOME/output"
    pao vendor-refs vendor/emilkowalski/animate-expo/RECIPES.md > "$HOME/refs"
    assert grep -qx 'skills/felix-mode/references/zz-test.md' "$HOME/refs"
    pao vendor-refs vendor/emilkowalski/choreograph/RECIPES.md vendor/emilkowalski/UPSTREAM > "$HOME/refs"
    if grep -q zz-test "$HOME/refs"; then return 1; fi
    local link
    for link in ../../../vendor/emilkowalski/gestures/MISSING.md ../../vendor/emilkowalski/gestures/SKILL.md ../../../vendor/emilkowalski/../emilkowalski/LICENSE/x.md; do
        printf 'Roto: [x](%s)\n' "$link" > "$doc"
        if pao check 2> "$HOME/error"; then return 1; fi
        assert grep -F "zz-test.md: enlace a vendor roto: $link" "$HOME/error"
    done
}

# An agent that reads a felix-mode reference by its installed path, without resolving
# the skill symlink, must still reach every vendor/ file the reference cites.
vendor_links_installed() {
    fixture
    install_pao
    local runtime doc dir link path count=0
    for runtime in .agents .claude; do
        for doc in "$PAO_ROOT/skills/felix-mode/SKILL.md" "$PAO_ROOT/skills/felix-mode/references"/*.md; do
            dir=$HOME/$runtime/skills/felix-mode/${doc#"$PAO_ROOT"/skills/felix-mode/}
            dir=${dir%/*}
            while IFS= read -r link; do
                link=${link#??} link=${link%?} link=${link%%#*} path=$dir
                while [ "${link#../}" != "$link" ]; do path=${path%/*} link=${link#../}; done
                assert test -f "$path/$link"
                count=$((count + 1))
            done < <(grep -oE '\]\([^)]*vendor/[^)]*\)' "$doc")
        done
    done
    assert test "$count" -gt 0
}

minimal_path() {
    fixture
    install_pao
    env PATH=/nonexistent "$TEST_BASH" "$PAO_ROOT/bin/pao" sync > "$HOME/out"
    assert grep -q '^overall ok$' "$STATE/status"
}

held_directory_and_foreign_link() {
    fixture
    install_pao
    rm "$HOME/.agents/skills/felix-mode" "$HOME/.claude/skills/felix-mode"
    mkdir "$HOME/.agents/skills/felix-mode"
    printf 'local\n' > "$HOME/.agents/skills/felix-mode/local"
    ln -s "$HOME/missing" "$HOME/.claude/skills/felix-mode"
    pao sync
    assert grep -qx local "$HOME/.agents/skills/felix-mode/local"
    assert test ! -L "$HOME/.agents/skills/felix-mode"
    assert test "$(readlink "$HOME/.claude/skills/felix-mode")" = "$PAO_ROOT/skills/felix-mode"
    assert grep -q '^overall warn$' "$STATE/status"
}

status_and_duplicate_warning() {
    fixture
    mkdir -p "$HOME/.claude"
    printf '{"enabledPlugins":{"mattpocock-skills@demo":\n true,"mattpocock-skills@off":false}}\n' > "$HOME/.claude/settings.json"
    cp "$HOME/.claude/settings.json" "$HOME/settings-original"
    install_pao
    assert grep -q '^overall warn$' "$STATE/status"
    assert grep -q 'claude plugin uninstall mattpocock-skills@demo' "$STATE/status"
    assert cmp -s "$HOME/settings-original" "$HOME/.claude/settings.json"
    printf 'dirty\n' >> "$PAO_ROOT/README.md"
    pao status > "$HOME/status-output"
    assert grep -q '^branch main$' "$HOME/status-output"
    assert grep -q '^ahead 0 behind 0$' "$HOME/status-output"
    assert grep -q 'README.md' "$HOME/status-output"
    assert grep -q '^job absent$' "$HOME/status-output"
}

uninstall_rm_failure() {
    fixture
    printf '\nfile README.md ~/.custom/pao-readme\n' >> "$PAO_MANIFEST"
    install_pao
    touch "$HOME/fail-rm"
    if pao uninstall > "$HOME/out" 2> "$HOME/err"; then return 1; fi
    rm "$HOME/fail-rm"
    assert grep -q 'pendiente: .*pao-readme' "$HOME/err"
    assert test ! -s "$HOME/out"
    assert test -L "$HOME/.custom/pao-readme"
    assert test ! -L "$HOME/.agents/skills/felix-mode"
    pao uninstall
    assert test ! -L "$HOME/.custom/pao-readme"
}

windows_job_backup() {
    # schtasks caps /TR at 261 characters, so this case needs a short root.
    # short stays global: the EXIT trap runs after the function returns.
    local saved
    short=$(mktemp -d /tmp/pao.XXXXXX)
    trap 'rm -rf "$short"' EXIT
    fixture "$short"
    install_pao
    mkdir "$short/stubs"
    cat > "$short/stubs/uname" <<'STUB'
#!/bin/bash
printf 'MINGW64_NT-10.0\n'
STUB
    cat > "$short/stubs/cygpath" <<'STUB'
#!/bin/bash
printf '%s\n' "$2"
STUB
    cat > "$short/stubs/schtasks" <<'STUB'
#!/bin/bash
case "$*" in
    *Create*) printf '%s\n' "$*" > "$HOME/task" ;;
    *XML*) [ ! -e "$HOME/xml-fail" ] || exit 1; [ -e "$HOME/xml-empty" ] || printf '<Task>%s</Task>\n' "$(cat "$HOME/task")" ;;
    *) [ -e "$HOME/task" ] ;;
esac
STUB
    chmod +x "$short/stubs/uname" "$short/stubs/cygpath" "$short/stubs/schtasks"
    export PATH=$short/stubs:$PATH
    printf 'foreign\n' > "$HOME/task"
    touch "$HOME/xml-fail"
    if pao install --no-plugins; then return 1; fi
    assert grep -q 'no se pudo respaldar la tarea' "$STATE/status"
    assert grep -qx foreign "$HOME/task"
    rm "$HOME/xml-fail"
    touch "$HOME/xml-empty"
    if pao install --no-plugins; then return 1; fi
    assert grep -qx foreign "$HOME/task"
    rm "$HOME/xml-empty"
    pao install --no-plugins
    assert grep -q Create "$HOME/task"
    saved=$(find "$STATE/backups" -name pao-update.xml)
    assert grep -qx '<Task>foreign</Task>' "$saved"
}

pstack_refs_status() {
    fixture
    install_pao
    # Isolate the post-plugin integration from real CLIs and installations.
    sed '/^plugin /d' "$PAO_MANIFEST" > "$HOME/without-plugins"
    export PAO_MANIFEST=$HOME/without-plugins
    rm "$STATE/env"
    cat > "$PAO_ROOT/skills/felix-mode/scripts/pstack-refs" <<'STUB'
#!/bin/bash
printf 'called\n' >> "$HOME/refs-calls"
printf '%s\n' "$REFS_MESSAGE"
exit "$REFS_EXIT"
STUB
    local code state
    for code in 0 1 2; do
        case "$code" in 0) state=ok ;; 1) state=warn ;; 2) state=skipped ;; esac
        REFS_EXIT=$code REFS_MESSAGE="refs result $code" pao sync > "$HOME/output"
        assert grep -F "$state"$'\tpstack-refs\t'"refs result $code" "$STATE/status"
    done
    assert test "$(wc -l < "$HOME/refs-calls" | tr -d ' ')" = 3
    PAO_OFFLINE=1 pao sync > "$HOME/output"
    assert grep -F $'skipped\tpstack-refs\tsin red' "$STATE/status"
    assert test "$(wc -l < "$HOME/refs-calls" | tr -d ' ')" = 3
    pao sync --no-plugins > "$HOME/output"
    assert grep -F $'skipped\tpstack-refs\t--no-plugins' "$STATE/status"
    assert test "$(wc -l < "$HOME/refs-calls" | tr -d ' ')" = 3
}

# Train lock: a synthetic train state (ledger file) plus the real pao-tren of the installed clone.
tren_fixture() {
    fixture
    install_pao
    export PAO_TREN=$PAO_ROOT/fleet/tren/pao-tren PYTHONDONTWRITEBYTECODE=1
    export PAO_TREN_PS=$HOME/ps-stub PAO_TREN_ESPERA_POOL=$HOME/pool-espera
    mkdir -p "$XDG_STATE_HOME/pao-tren"
    : > "$XDG_STATE_HOME/pao-tren/ledger.sqlite3"
    printf '#!/bin/bash\nprintf "1 /sbin/launchd\\n"\n' > "$PAO_TREN_PS"
    chmod +x "$PAO_TREN_PS"
}

# An incoming version that cannot coexist with live ticks: it changes the stored types.
incoming_exclusiva() {
    incoming
    local producer=$TEST_TMP/case-$CASE/producer
    printf '\n# exclusive change\n' >> "$producer/fleet/tren/dominio.py"
    git -C "$producer" -c core.hooksPath=/dev/null commit --quiet -am 'exclusive change'
    git -C "$producer" push --quiet origin main
}

# Holds a shared train lock until $1 appears; $1.ready marks the hold. A tick holds programa.lock
# only while it loads, and ticks.lock ($3) until it exits.
hold_tick() {
    python3 -I - "$XDG_STATE_HOME/pao-tren/${3:-programa.lock}" "$1" "${2:-}" <<'PY' &
import fcntl, os, sys, time
handle = open(sys.argv[1], "a")
fcntl.flock(handle, fcntl.LOCK_SH)
open(sys.argv[2] + ".ready", "w").close()
limit = time.time() + 120
while not os.path.exists(sys.argv[2]) and time.time() < limit:
    time.sleep(0.05)
if sys.argv[3]:
    open(sys.argv[3], "w").close()
PY
    HOLDER=$!
    local n=0
    while [ ! -e "$1.ready" ]; do n=$((n + 1)); [ "$n" -lt 400 ] || return 1; sleep 0.05; done
}

release_tick() {
    : > "$1"
    wait "$HOLDER"
}

update_tren_libre() {
    tren_fixture
    local before
    before=$(git -C "$PAO_ROOT" rev-parse HEAD)
    incoming
    pao update
    assert test "$(git -C "$PAO_ROOT" rev-parse HEAD)" != "$before"
    assert_no grep -q aplazado "$STATE/update.log"
    assert grep -q '^overall ok$' "$STATE/status"
    assert test ! -d "$STATE/lock"
}

update_tren_tick_abierto() {
    tren_fixture
    local before
    before=$(git -C "$PAO_ROOT" rev-parse HEAD)
    incoming
    hold_tick "$HOME/release"
    pao update
    assert test "$(git -C "$PAO_ROOT" rev-parse HEAD)" = "$before"
    assert grep -F $'warn\tgit\taplazado: candado del tren ocupado' "$STATE/status"
    assert grep -q 'aplazado: candado del tren ocupado' "$STATE/update.log"
    assert grep -q '^overall warn$' "$STATE/status"
    assert test ! -d "$STATE/lock"
    # Next pass, tick gone: the checkout advances and the deferral clears.
    release_tick "$HOME/release"
    pao update
    assert test "$(git -C "$PAO_ROOT" rev-parse HEAD)" != "$before"
    assert_no grep -q aplazado "$STATE/status"
    assert grep -q '^overall ok$' "$STATE/status"
}

update_tren_envio_en_vuelo() {
    tren_fixture
    local before
    before=$(git -C "$PAO_ROOT" rev-parse HEAD)
    incoming_exclusiva
    # A tick is mid-send to main: it keeps ticks.lock until the send lands ($HOME/sent).
    hold_tick "$HOME/release" "$HOME/sent" ticks.lock
    pao update
    assert test "$(git -C "$PAO_ROOT" rev-parse HEAD)" = "$before"
    assert test ! -e "$HOME/sent"
    release_tick "$HOME/release"
    assert test -e "$HOME/sent"
    pao update
    assert test "$(git -C "$PAO_ROOT" rev-parse HEAD)" != "$before"
}

update_tren_coordinador() {
    tren_fixture
    local before
    before=$(git -C "$PAO_ROOT" rev-parse HEAD)
    incoming_exclusiva
    printf '#!/bin/bash\nprintf "4242 python3 /x/ejecucion_jale.py desc reg\\n"\n' > "$PAO_TREN_PS"
    pao update
    assert test "$(git -C "$PAO_ROOT" rev-parse HEAD)" = "$before"
    assert grep -F $'warn\tgit\taplazado: coordinador de Jale abierto' "$STATE/status"
    printf '#!/bin/bash\nprintf "1 /sbin/launchd\\n"\n' > "$PAO_TREN_PS"
    mkdir -p "$PAO_TREN_ESPERA_POOL"
    : > "$PAO_TREN_ESPERA_POOL/espera-1"
    pao update
    assert test "$(git -C "$PAO_ROOT" rev-parse HEAD)" = "$before"
    assert grep -F $'warn\tgit\taplazado: espera del pool de Boat abierta' "$STATE/status"
    rm "$PAO_TREN_ESPERA_POOL/espera-1"
    pao update
    assert test "$(git -C "$PAO_ROOT" rev-parse HEAD)" != "$before"
}

update_tren_convive() {
    tren_fixture
    local before
    before=$(git -C "$PAO_ROOT" rev-parse HEAD)
    incoming
    # A tick waiting for a suite, its Jale coordinator and its pool wait do not read the checkout.
    hold_tick "$HOME/release" "" ticks.lock
    printf '#!/bin/bash\nprintf "4242 python3 /x/ejecucion_jale.py desc reg\\n"\n' > "$PAO_TREN_PS"
    mkdir -p "$PAO_TREN_ESPERA_POOL"
    : > "$PAO_TREN_ESPERA_POOL/espera-1"
    pao update
    assert test "$(git -C "$PAO_ROOT" rev-parse HEAD)" != "$before"
    assert_no grep -q aplazado "$STATE/update.log"
    assert grep -q '^overall ok$' "$STATE/status"
    release_tick "$HOME/release"
}

update_tren_exclusiva() {
    tren_fixture
    local before
    before=$(git -C "$PAO_ROOT" rev-parse HEAD)
    incoming_exclusiva
    hold_tick "$HOME/release" "" ticks.lock
    pao update
    assert test "$(git -C "$PAO_ROOT" rev-parse HEAD)" = "$before"
    assert grep -F $'warn\tgit\taplazado: candado del tren ocupado' "$STATE/status"
    release_tick "$HOME/release"
    pao update
    assert test "$(git -C "$PAO_ROOT" rev-parse HEAD)" != "$before"
}

update_tren_sin_clasificar() {
    tren_fixture
    local before
    before=$(git -C "$PAO_ROOT" rev-parse HEAD)
    incoming_exclusiva
    # The lock works, but it fails to classify the version, as when git cannot read an object.
    # shellcheck disable=SC2016
    printf '#!/bin/bash\n[ "$2" != --version ] || exit 2\nexec "%s" "$@"\n' "$PAO_TREN" > "$HOME/tren-sin-clase"
    chmod +x "$HOME/tren-sin-clase"
    hold_tick "$HOME/release" "" ticks.lock
    PAO_TREN=$HOME/tren-sin-clase pao update
    assert test "$(git -C "$PAO_ROOT" rev-parse HEAD)" = "$before"
    assert grep -F $'warn\tgit\taplazado: candado del tren ocupado' "$STATE/status"
    release_tick "$HOME/release"
    PAO_TREN=$HOME/tren-sin-clase pao update
    assert test "$(git -C "$PAO_ROOT" rev-parse HEAD)" != "$before"
    assert grep -q '^overall ok$' "$STATE/status"
}

update_tren_clase_ilegible() {
    local before real bin=$TEST_TMP/python-roto
    real=$(command -v python3)
    mkdir "$bin"
    # shellcheck disable=SC2016
    printf '#!/bin/bash\ncase "$*" in *"import exclusiva"*) exit 1 ;; esac\nexec "%s" "$@"\n' "$real" > "$bin/python3"
    chmod +x "$bin/python3"
    # `pao install` records PATH, and `pao update` runs with the recorded one.
    export PATH=$bin:$PATH
    tren_fixture
    before=$(git -C "$PAO_ROOT" rev-parse HEAD)
    incoming
    # The version coexists, but the check made under the lock fails: the gap still counts.
    printf '#!/bin/bash\nprintf "4242 python3 /x/ejecucion_jale.py desc reg\\n"\n' > "$PAO_TREN_PS"
    pao update
    assert test "$(git -C "$PAO_ROOT" rev-parse HEAD)" = "$before"
    assert grep -F $'warn\tgit\taplazado: coordinador de Jale abierto' "$STATE/status"
}

update_tren_ausente() {
    tren_fixture
    local before
    before=$(git -C "$PAO_ROOT" rev-parse HEAD)
    incoming
    PAO_TREN=$HOME/no-existe pao update
    assert test "$(git -C "$PAO_ROOT" rev-parse HEAD)" != "$before"
    assert grep -q 'sin pao-tren o sin ledger: avanza sin candado' "$STATE/update.log"
    assert grep -q '^overall ok$' "$STATE/status"
    # A train that never ran has no ledger, hence no tick to exclude, even with the real binary.
    git -C "$PAO_ROOT" reset --hard --quiet "$before"
    rm "$XDG_STATE_HOME/pao-tren/ledger.sqlite3"
    pao update
    assert test "$(git -C "$PAO_ROOT" rev-parse HEAD)" != "$before"
    assert grep -q '^overall ok$' "$STATE/status"
}

update_tren_candado_roto() {
    tren_fixture
    local before
    before=$(git -C "$PAO_ROOT" rev-parse HEAD)
    incoming
    printf '#!/bin/bash\nexit 2\n' > "$HOME/tren-roto"
    chmod +x "$HOME/tren-roto"
    hold_tick "$HOME/release"
    PAO_TREN=$HOME/tren-roto pao update
    # The lock tool failed: the checkout still advances, but status says so.
    assert test "$(git -C "$PAO_ROOT" rev-parse HEAD)" != "$before"
    assert grep -F $'warn\tgit\tcandado del tren no disponible (rc 2)' "$STATE/status"
    assert grep -q '^overall warn$' "$STATE/status"
    release_tick "$HOME/release"
}

update_tren_al_dia() {
    tren_fixture
    local before
    before=$(git -C "$PAO_ROOT" rev-parse HEAD)
    hold_tick "$HOME/release"
    pao update
    assert test "$(git -C "$PAO_ROOT" rev-parse HEAD)" = "$before"
    assert_no grep -q aplazado "$STATE/update.log"
    assert grep -q '^overall ok$' "$STATE/status"
    release_tick "$HOME/release"
}

pao_ligero() { python3 -I "$REPO/tests/test_pao_ligero.py"; }

# Each case has its own clone, HOME and log. Only the read-only template and
# guards are shared. Wait by pid (also works on macOS Bash 3) and count every failure.
jobs=${PAO_TEST_JOBS:-1}
case $jobs in 1|2|3) ;; *) echo 'PAO_TEST_JOBS must be 1, 2 or 3' >&2; exit 2 ;; esac
pids=() names=() next=0
record_case() {
    if [ "$2" = 0 ]; then
        printf 'PASS %s\n' "$1"
    else
        printf 'FAIL %s\n' "$1"
        cat "$TEST_TMP/$1.log"
        FAILURES=$((FAILURES + 1))
    fi
}
# Refill one slot at a time, without waiting for all three cases to finish.
wait_next() {
    wait "${pids[$next]}"
    record_case "${names[$next]}" "$?"
    next=$((next + 1))
}
wait_cases() {
    while (( next < ${#pids[@]} )); do wait_next; done
}

# Keep the local order. The smaller Windows job also runs the Felix suite.
install_cases=(
    pstack_refs_status clean_install file_if_present idempotent_install
    backup_real_files backup_real_directory held_file retire_both
)
other_cases=(
    prune_removed update_clean update_conflict bad_manifest install_branch_guard
    lock_behavior update_feature_branch uninstall_safe sync_invalid_manifest
    update_divergence update_fetch_failure update_fetch_failure_recent
    install_locked uninstall_locked vendor_sync_dirty vendor_sync_ignored
    vendor_sync_upstreams vendor_links vendor_links_installed update_ignored_file
    update_tren_libre update_tren_tick_abierto update_tren_envio_en_vuelo
    update_tren_coordinador update_tren_convive update_tren_exclusiva
    update_tren_sin_clasificar update_tren_clase_ilegible update_tren_ausente
    update_tren_candado_roto update_tren_al_dia prune_retry minimal_path
    held_directory_and_foreign_link status_and_duplicate_warning uninstall_rm_failure
    windows_job_backup
)
parallel_cases=("${install_cases[@]}" "${other_cases[@]}")
serial_cases=(pao_ligero)
case ${PAO_TEST_GROUP:-all} in
    all)           cases=("${parallel_cases[@]}" "${serial_cases[@]}") ;;
    windows-main)  cases=("${other_cases[@]}" "${serial_cases[@]}") ;;
    windows-felix) cases=("${install_cases[@]}") ;;
    macos-main)    cases=("${parallel_cases[@]}") ;;
    macos-serial)  cases=("${serial_cases[@]}") ;;
    *) echo "Unknown PAO_TEST_GROUP: $PAO_TEST_GROUP" >&2; exit 2 ;;
esac

# The standalone timing test doesn't use a clone.
if [ "${PAO_TEST_GROUP:-all}" != macos-serial ]; then
    if ! prepare_template > "$TEST_TMP/setup.log" 2>&1; then cat "$TEST_TMP/setup.log"; exit 1; fi
fi
FAILURES=0 CASE=0
for test_case in "${cases[@]}"; do
    CASE=$((CASE + 1))
    # These locks need fcntl, which Windows Python lacks; pao-tren and pao-ligero never run there.
    case $test_case in
        update_tren_ausente) ;;
        update_tren_*|pao_ligero) if ! python3 -c 'import fcntl' 2>/dev/null; then printf 'SKIP %s (sin fcntl)\n' "$test_case"; continue; fi ;;
    esac
    # pao_ligero checks timing and ordering of competing processes. Run it alone.
    if [ "$jobs" = 1 ] || [ "$test_case" = pao_ligero ]; then
        wait_cases
        (set -e; "$test_case") > "$TEST_TMP/$test_case.log" 2>&1
        record_case "$test_case" "$?"
    else
        if (( ${#pids[@]} - next >= jobs )); then wait_next; fi
        (set -e; "$test_case") > "$TEST_TMP/$test_case.log" 2>&1 &
        pids+=("$!")
        names+=("$test_case")
    fi
done
wait_cases
printf '%s cases, %s failures\n' "$CASE" "$FAILURES"
exit "$FAILURES"

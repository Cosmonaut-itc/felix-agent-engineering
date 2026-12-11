#!/usr/bin/env bash
# Uso: git-desk.sh [--seco]. Construye Git en un contenedor y lo deja en ~/.local/opt/git, sin sudo.
# Lo exige el papel migraciones de instalar.sh: con el Git 2.43 de Ubuntu 24.04 fallan las pruebas de migraciones de Jale.
set -euo pipefail
version=2.51.3
sha256=8e6ff1adf702c26e75de1846498d00575ff7e9919305b38b4e27c5514062b13d
base="$HOME/.local/opt"
prefijo="$base/git-$version"
fallo() { echo "git-desk: $1" >&2; exit "${2:-1}"; }

modo=${1:-}
case "$modo" in ''|--seco) ;; *) fallo 'Uso: git-desk.sh [--seco]' 2 ;; esac
[ "$#" -le 1 ] || fallo 'Uso: git-desk.sh [--seco]' 2
[ "$(uname -sm)" = 'Linux x86_64' ] || fallo "requiere el desk (Linux x64); este sistema es $(uname -sm)"

if [ "$modo" = --seco ]; then
  printf 'Construir Git %s en un contenedor ubuntu:24.04, tras comprobar el sha256 de su fuente\n' "$version"
  printf 'Extraerlo en %s y apuntar %s/git a esa carpeta\n' "$prefijo" "$base"
  exit
fi

if [ ! -x "$prefijo/bin/git" ]; then
  mkdir -p "$base"
  temporal=$(mktemp -d "$base/git-$version.tmp-XXXXXX")
  trap 'rm -rf "$temporal"' EXIT
  # Enlaza las mismas bibliotecas que el Git de Ubuntu 24.04: el host ya las tiene.
  # El prefijo es la ruta final: Git guarda en el binario dónde busca sus programas.
  docker run --rm -e version="$version" -e sha256="$sha256" -e prefijo="$prefijo" ubuntu:24.04 bash -c '
    set -euo pipefail
    export DEBIAN_FRONTEND=noninteractive
    {
      apt-get update -qq
      apt-get install -y -qq --no-install-recommends ca-certificates curl xz-utils make gcc libc6-dev \
        libcurl4-gnutls-dev libexpat1-dev zlib1g-dev libpcre2-dev
      cd /tmp
      curl -fsSLO "https://mirrors.edge.kernel.org/pub/software/scm/git/git-$version.tar.xz"
      printf "%s  git-%s.tar.xz\n" "$sha256" "$version" | sha256sum -c -
      tar -xf "git-$version.tar.xz"
      make -C "git-$version" -j4 prefix="$prefijo" NO_OPENSSL=1 NO_GETTEXT=1 NO_TCLTK=1 NO_PERL=1 NO_PYTHON=1 USE_LIBPCRE2=1 install
    } >&2
    tar -C "$prefijo" -cf - .
  ' | tar -C "$temporal" -xf -
  # actions/checkout descarga por https con el Git del PATH del runner.
  for binario in bin/git libexec/git-core/git-remote-https; do
    [ -x "$temporal/$binario" ] || fallo "la construcción no dejó $binario"
    enlaces=$(ldd "$temporal/$binario") || fallo "ldd no pudo leer $binario"
    case "$enlaces" in *'not found'*)
      fallo "a $binario le faltan bibliotecas en este host: $(printf '%s\n' "$enlaces" | grep 'not found' | tr -s '[:space:]' ' ')" ;;
    esac
  done
  mv "$temporal" "$prefijo"
  trap - EXIT
fi
ln -sfn "git-$version" "$base/git"
"$base/git/bin/git" --version

/* Reserva N MB compresibles, avisa por stdout y espera. Con un tercer
 * argumento «terco» ignora SIGTERM. */
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

int main(int argc, char **argv) {
    size_t bytes = (size_t)atoi(argv[1]) * 1024 * 1024;
    char *bloque = malloc(bytes);
    if (bloque == NULL) return 1;
    memset(bloque, 'a', bytes);
    if (argc > 2 && strcmp(argv[2], "terco") == 0) signal(SIGTERM, SIG_IGN);
    puts("listo");
    fflush(stdout);
    /* Sin padre que lo recoja, termina solo. */
    sleep(120);
    return bloque[bytes - 1] == 'a' ? 0 : 1;
}

# Borra las copias desechables que el emulador de Android deja al cerrarse.
# Sólo TMP*.qcow2 de esta carpeta, sin entrar en subcarpetas, con más de 6 h sin cambios.
param(
    [string]$Carpeta = (Join-Path $env:LOCALAPPDATA 'Temp\AndroidEmulator'),
    [double]$Horas = 6
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$borrados = 0; $bytes = 0; $en_uso = 0; $recientes = 0
if (Test-Path -LiteralPath $Carpeta -PathType Container) {
    $corte = [DateTime]::UtcNow.AddHours(-$Horas)
    $enlace = [IO.FileAttributes]::ReparsePoint
    if ((Get-Item -Force -LiteralPath $Carpeta).Attributes -band $enlace) { throw 'la carpeta es un enlace' }
    foreach ($f in @(Get-ChildItem -Force -File -LiteralPath $Carpeta | Where-Object { $_.Name -like 'TMP*.qcow2' })) {
        if ($f.Attributes -band $enlace) { continue }
        if ($f.LastWriteTimeUtc -gt $corte) { $recientes++; continue }
        try {
            # Abrir sin compartir falla si alguien lo tiene abierto. Si abre, el mismo
            # descriptor lo borra al cerrarse: nadie puede abrirlo entre la prueba y el borrado.
            $h = New-Object IO.FileStream($f.FullName, [IO.FileMode]::Open, [IO.FileAccess]::Read,
                [IO.FileShare]::None, 4096, [IO.FileOptions]::DeleteOnClose)
            $h.Dispose()
            $borrados++; $bytes += $f.Length
        } catch { $en_uso++ }
    }
}
'android borrados={0} gib={1:N1} en_uso={2} recientes={3}' -f $borrados, ($bytes / 1GB), $en_uso, $recientes

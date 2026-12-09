# Vigila el servidor Ollama y avisa cada vez que alguien usa un modelo.
# Uso:  powershell -ExecutionPolicy Bypass -File scripts\vigilar_ollama.ps1
# Para salir: Ctrl + C
#
# Ollama no dice quien hace cada peticion. Lo que se ve desde aqui:
#  - Cada uso de un modelo renueva su hora de expiracion (expires_at).
#  - Las conexiones abiertas desde ESTE PC (incluido Docker) al servidor.
# Si hay uso y este PC no tiene conexiones, lo esta usando otro equipo.

param(
    [string]$Servidor = "160.1.2.30",
    [int]$Puerto = 11434,
    [int]$Segundos = 3
)

$expiraciones = @{}
Write-Host "Vigilando http://${Servidor}:${Puerto}  (Ctrl + C para salir)" -ForegroundColor Cyan

while ($true) {
    $hora = Get-Date -Format "HH:mm:ss"
    $conexiones = @(Get-NetTCPConnection -RemoteAddress $Servidor -RemotePort $Puerto `
        -State Established -ErrorAction SilentlyContinue).Count
    try {
        $r = Invoke-RestMethod "http://${Servidor}:${Puerto}/api/ps" -TimeoutSec 5
        if (-not $r.models) {
            Write-Host "$hora  Sin modelos cargados: nadie lo ha usado en los ultimos minutos" -ForegroundColor DarkGray
        }
        foreach ($m in $r.models) {
            $antes = $expiraciones[$m.name]
            if ($antes -and $antes -ne $m.expires_at) {
                if ($conexiones -gt 0) {
                    $quien = "este PC tiene $conexiones conexion(es) abiertas (puede ser tuyo)"
                    $color = "Yellow"
                } else {
                    $quien = "este PC NO tiene conexiones: lo usa OTRO equipo"
                    $color = "Red"
                }
                Write-Host "$hora  USO de $($m.name) - $quien" -ForegroundColor $color
            }
            $expiraciones[$m.name] = $m.expires_at
        }
        if ($conexiones -gt 0) {
            Write-Host "$hora  Este PC esta esperando respuesta del modelo ($conexiones conexion(es))" -ForegroundColor Green
        }
    } catch {
        Write-Host "$hora  No se pudo consultar el servidor: $($_.Exception.Message)" -ForegroundColor Red
    }
    Start-Sleep -Seconds $Segundos
}

param(
    [string]$CloudflaredPath = ""
)

# 一鍵公網隧道啟動：取得暫時HTTPS網址、寫入start-public.ps1的變數、啟動伺服器
$ErrorActionPreference = "Stop"
Set-Location -Path "C:\Users\Procidens_Pulvis\Downloads\virtual_classroom_poc"

$port = 8000
$startScript = Join-Path (Get-Location).Path "start-public.ps1"
$outLog = Join-Path $env:TEMP "poc_tunnel_out.log"
$errLog = Join-Path $env:TEMP "poc_tunnel_err.log"

function Read-SharedText([string]$path) {
    if (-not (Test-Path $path)) { return "" }
    try {
        $stream = [System.IO.File]::Open($path, "Open", "Read", "ReadWrite")
        $reader = New-Object System.IO.StreamReader($stream)
        try { return $reader.ReadToEnd() } finally { $reader.Dispose() }
    } catch {
        return ""
    }
}

if (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) {
    Write-Error "連接埠 $port 已被佔用，請先關閉既有伺服器或改start-public.ps1的`$port"
}

if ($CloudflaredPath) {
    $cloudflared = $CloudflaredPath
} elseif (Test-Path "C:\Program Files (x86)\cloudflared\cloudflared.exe") {
    $cloudflared = "C:\Program Files (x86)\cloudflared\cloudflared.exe"
} else {
    $found = Get-Command cloudflared -ErrorAction SilentlyContinue
    if ($found) { $cloudflared = $found.Source } else { $cloudflared = "" }
}
if (-not $cloudflared -or -not (Test-Path $cloudflared)) {
    Write-Error "找不到cloudflared.exe，請安裝後再執行或用-CloudflaredPath指定路徑"
}

Remove-Item $outLog, $errLog -ErrorAction SilentlyContinue
Write-Host "正在取得對外網址，請稍候..." -ForegroundColor DarkGray
$tunnel = Start-Process -FilePath $cloudflared `
    -ArgumentList @("tunnel", "--url", "http://127.0.0.1:$port") `
    -RedirectStandardOutput $outLog -RedirectStandardError $errLog -PassThru

$url = ""
$hostName = ""
for ($i = 0; $i -lt 120; $i++) {
    Start-Sleep -Milliseconds 500
    $text = (Read-SharedText $outLog) + "`n" + (Read-SharedText $errLog)
    $match = [regex]::Match($text, "https://([A-Za-z0-9-]+\.trycloudflare\.com)", "IgnoreCase")
    if ($match.Success) {
        $url = $match.Value
        $hostName = $match.Groups[1].Value
        break
    }
    if ($tunnel.HasExited) {
        Write-Error "cloudflared提前結束，請查看 $errLog"
    }
}
if (-not $url) {
    Stop-Process -Id $tunnel.Id -Force -ErrorAction SilentlyContinue
    Write-Error "無法取得對外網址，請檢查網路連線或查看 $errLog"
}

$content = [System.IO.File]::ReadAllText($startScript, [System.Text.Encoding]::UTF8)
$content = [regex]::Replace($content, '\$publicHost\s*=\s*"[^"]*"', '$$publicHost = "' + $hostName + '"')
$content = [regex]::Replace($content, '\$publicScheme\s*=\s*"[^"]*"', '$$publicScheme = "https"')
[System.IO.File]::WriteAllText($startScript, $content, (New-Object System.Text.UTF8Encoding($true)))

Write-Host ""
Write-Host "對外網址：$url" -ForegroundColor Green
Write-Host "已寫入$startScript ：`$publicHost = `"$hostName`"，`$publicScheme = `"https`"" -ForegroundColor DarkGray
Write-Host "帳號與密碼：$((Get-Location).Path)\accounts.local.txt" -ForegroundColor Cyan
Write-Host "請保持本視窗開啟；按Ctrl+C會同時關閉伺服器與隧道。" -ForegroundColor Yellow
Write-Host "臨時網址每次啟動都會更換，請重新把上面的網址發給試用者。" -ForegroundColor Yellow
Write-Host ""

try {
    & $startScript
} finally {
    if (-not $tunnel.HasExited) {
        Stop-Process -Id $tunnel.Id -Force -ErrorAction SilentlyContinue
    }
}

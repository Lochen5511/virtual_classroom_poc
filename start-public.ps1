# 一鍵啟動 - 所有變數直接寫在本檔
# 帳號與密碼在 accounts.local.txt；手動新增一行後，重啟即生效
Set-Location -Path "C:\Users\Procidens_Pulvis\Downloads\virtual_classroom_poc"

# ===== 直接修改以下變數 =====
$publicHost = "slowly-municipal-jake-observer.trycloudflare.com"
$publicScheme = "https"
$listenHost = "127.0.0.1"      # 若要程式自己提供 TLS，改為 0.0.0.0
$certPath = ""                 # 程式自己提供 TLS 的憑證路徑
$keyPath = ""                  # 程式自己提供 TLS 的金鑰路徑
$port = 8000
# ===========================

$env:POC_HOST = $listenHost
$env:POC_PUBLIC_HOST = $publicHost
$env:POC_PUBLIC_SCHEME = $publicScheme
if ($certPath -and $keyPath) {
    $env:POC_CERT = $certPath
    $env:POC_KEY = $keyPath
}

$displaySuffix = if ($publicHost -match ":\d+$") { "" } elseif ($certPath -eq "" -and $publicScheme -eq "https") { "" } else { ":$port" }
Write-Host "啟動網址：$($publicScheme)://$($publicHost)$displaySuffix"
Write-Host "帳號檔案：$((Get-Location).Path)\accounts.local.txt"
py -3.12 server.py $port

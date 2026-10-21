# Pha 2 của nhánh shadow Decisions: gửi THẬT crop của 3 clip phiên 1 tới OpenAI (kế hoạch mục 8.1, hàng 2).
# Chạy bằng GUI_ANH_DECISIONS.bat ở thư mục worktree. Chủ dự án tự chạy; agent không chạy file này.
#
# - Key chỉ nằm trong tiến trình này: nhập lúc chạy (không hiện chữ), không ghi ra file, xóa khi xong.
# - Lô preflight 20 crop của do.mp4 trước; chỉ chạy tiếp khi lô đó lành (tools/decisions_run_check.py).
# - Mỗi hạt gửi tối đa một lần (sổ gửi theo file duyệt); chạy lại script không gửi lại hạt nào đã gửi.
# - Cuối cùng quét mọi file kết quả và file log: không được có key.

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$W = Split-Path -Parent $PSScriptRoot
Set-Location $W
$PY = "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe"
$env:PYTHONPATH = "D:\coffee-sorter-work\py312-app-stubs;D:\coffee-sorter-work\py312-app;D:\Project\coffee-sorter-ai\.venv\Lib\site-packages"
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:PYTHONIOENCODING = "utf-8"
$env:QT_QPA_PLATFORM = "offscreen"
$B = "D:\Project\belt-videos\2026-10-09-buoi1"
$SET = "D:\Project\CoffeeSorter_AI\data\settings.json"
$P2 = Join-Path $W "data\decisions\phase2"
$CFG = Join-Path $P2 "decisions_shadow_phase2.json"
$APPROVAL = "D:\Project\coffee-sorter-ai\reports\approvals\coffee-v3-decisions-shadow-owner-request.json"
$MANIFEST = Join-Path $P2 "upload-manifest-lo1.json"
$OUT = Join-Path $P2 "real"
$REPORTS = Join-Path $P2 "real-reports"
$LOG = Join-Path $P2 ("gui-that-" + (Get-Date -Format "yyyyMMdd-HHmmss") + ".log")

foreach ($path in @($PY, $CFG, $APPROVAL, $MANIFEST)) {
    if (-not (Test-Path $path)) { Write-Host "Thiếu file: $path"; Read-Host "Bấm Enter để đóng"; exit 1 }
}

Write-Host "Pha 2: gửi crop của do, xanh_vang, nau_den (phiên 2026-10-09-buoi1) tới OpenAI /v1/decisions."
Write-Host "Trần: 200 request, 1 USD. Mỗi hạt một lần. Không điều khiển máy."
$secure = Read-Host "Dán OPENAI_API_KEY rồi bấm Enter (chữ không hiện ra)" -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try {
    $env:OPENAI_API_KEY = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
}
if (-not $env:OPENAI_API_KEY) { Write-Host "Không có key: dừng."; Read-Host "Bấm Enter để đóng"; exit 1 }

function Send-Clip([string]$Name, [string]$Group, [int]$Count, [string[]]$Extra) {
    Write-Host ""
    Write-Host "=== $Name $Extra"
    $arguments = @("tools\replay.py", "$B\$Name.mp4", "--group", $Group, "--count", "$Count", "--settings", $SET,
                   "--mode", "all", "--decisions-config", $CFG, "--decisions-client", "http", "--allow-network",
                   "--allow-upload", "--confirmation", "SEND_CROPS_TO_OPENAI_DECISIONS", "--decisions-approval", $APPROVAL,
                   "--decisions-upload-manifest", $MANIFEST, "--decisions-out", $OUT, "--out", $REPORTS) + $Extra
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & $PY @arguments 2>&1 | ForEach-Object { "$_" } | Tee-Object -FilePath $LOG -Append |
        Select-String -Pattern "Lệnh ITEM|Shadow Decisions|Lý do review|Không có mạng|ngắt mạch|KHÔNG|Traceback" |
        Out-Host
    $ErrorActionPreference = $previous
}

function Test-LastRun {
    # Chỉ trả về đúng một giá trị true/false; các dòng báo được in thẳng ra màn hình và vào log.
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & $PY tools\decisions_run_check.py $OUT 2>&1 | ForEach-Object { "$_" } | Tee-Object -FilePath $LOG -Append | Out-Host
    $code = $LASTEXITCODE
    $ErrorActionPreference = $previous
    return [bool]($code -eq 0)
}

$ok = $true
try {
    Send-Clip "do" "chin" 33 @("--decisions-max-requests", "20")
    if (-not (Test-LastRun)) { $ok = $false; Write-Host "Lô preflight có vấn đề: KHÔNG chạy tiếp." }
    if ($ok) {
        foreach ($clip in @(@("do", "chin", 33), @("xanh_vang", "chua-chin", 57), @("nau_den", "kho", 68))) {
            Send-Clip $clip[0] $clip[1] $clip[2] @()
            if (-not (Test-LastRun)) { $ok = $false; Write-Host "Lượt $($clip[0]) có vấn đề: dừng."; break }
        }
    }
} finally {
    # Quét key: chỉ in tên file chứa key (nếu có), không bao giờ in dòng chứa nó.
    $files = @()
    foreach ($folder in @($OUT, $REPORTS)) { if (Test-Path $folder) { $files += Get-ChildItem $folder -Recurse -File } }
    if (Test-Path $LOG) { $files += Get-Item $LOG }
    $hits = @($files | Where-Object { Select-String -Path $_.FullName -SimpleMatch -Pattern $env:OPENAI_API_KEY -Quiet })
    Remove-Item Env:\OPENAI_API_KEY -ErrorAction SilentlyContinue
    Write-Host ""
    if ($hits.Count -eq 0) {
        Write-Host "Quét key: KHÔNG thấy key trong $($files.Count) file kết quả và log." | Tee-Object -FilePath $LOG -Append
    } else {
        Write-Host "QUÉT KEY: THẤY KEY trong $($hits.Count) file: $($hits.Name -join ', ')." | Tee-Object -FilePath $LOG -Append
        Write-Host "Hãy thu hồi (revoke) key này trên platform.openai.com và báo Claude."
    }
}
Write-Host ""
Write-Host "Xong. Log: $LOG"
Write-Host "Báo Claude 'xong' để đọc kết quả và chấm điểm."
Read-Host "Bấm Enter để đóng"

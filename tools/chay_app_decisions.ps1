# Chạy app (bản trong worktree decisions-shadow) với nhánh shadow Decisions cho camera thật (kế hoạch pha 3a).
# Chạy bằng CHAY_APP_DECISIONS.bat ở thư mục worktree. Chủ dự án tự chạy; agent không chạy file này.
#
# - Thư mục máy D:\Project\CoffeeSorter_AI không bị sửa: app chạy từ worktree, chỉ CHÉP settings.json của máy sang
#   (model, vùng làn, camera), và ghi phiên vào cơ sở dữ liệu riêng của worktree.
# - Key chỉ nằm trong tiến trình này: nhập lúc chạy (không hiện chữ), không ghi ra file, xóa khi app đóng.
# - Shadow chỉ bật khi: phiên "Chỉ xem AI", camera thật, ô "Gửi crop tới OpenAI (shadow)" được chọn, và cổng mạng
#   (cấu hình + file duyệt + key) mở. Câu trả lời chỉ được ghi lại, không điều khiển máy.
# - Khi app đóng: quét các file kết quả, cơ sở dữ liệu của worktree và log; không được có key.

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$W = Split-Path -Parent $PSScriptRoot
Set-Location $W
$PY = "D:\Project\CoffeeSorter_AI\.venv\Scripts\python.exe"
$MACHINE_SETTINGS = "D:\Project\CoffeeSorter_AI\data\settings.json"
$DATA = Join-Path $W "data"
$CFG = Join-Path $DATA "decisions_shadow.json"
$LIVE = Join-Path $DATA "decisions\live"

foreach ($path in @($PY, $MACHINE_SETTINGS, $CFG)) {
    if (-not (Test-Path $path)) { Write-Host "Thiếu file: $path"; Read-Host "Bấm Enter để đóng"; exit 1 }
}
Copy-Item $MACHINE_SETTINGS (Join-Path $DATA "settings.json") -Force

Write-Host "App máy phân loại, bản thử nhánh shadow OpenAI Decisions (chạy từ worktree)."
Write-Host "Cách thử: tick 'Chỉ xem AI' và 'Gửi crop tới OpenAI (shadow)', rồi bấm Bắt đầu."
Write-Host "Câu trả lời của OpenAI hiện ở khung log; máy KHÔNG nhận lệnh nào từ OpenAI."
Write-Host "Không cho quả của túi kiểm tra lên băng khi đang gửi crop."
$secure = Read-Host "Dán OPENAI_API_KEY rồi bấm Enter (chữ không hiện ra; bỏ trống = không gửi gì)" -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try {
    $env:OPENAI_API_KEY = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
}
if (-not $env:OPENAI_API_KEY) {
    Remove-Item Env:\OPENAI_API_KEY -ErrorAction SilentlyContinue
    Write-Host "Không có key: app vẫn chạy, nhưng shadow sẽ báo TẮT."
}

try {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & $PY main.py
    $ErrorActionPreference = $previous
} finally {
    if ($env:OPENAI_API_KEY) {
        # Quét key: chỉ in tên file chứa key (nếu có), không bao giờ in dòng chứa nó.
        $files = @()
        if (Test-Path $LIVE) { $files += Get-ChildItem $LIVE -Recurse -File }
        foreach ($name in @("coffee_sorter.sqlite3", "settings.json")) {
            $path = Join-Path $DATA $name
            if (Test-Path $path) { $files += Get-Item $path }
        }
        $hits = @($files | Where-Object { Select-String -Path $_.FullName -SimpleMatch -Pattern $env:OPENAI_API_KEY -Quiet })
        Write-Host ""
        if ($hits.Count -eq 0) {
            Write-Host "Quét key: KHÔNG thấy key trong $($files.Count) file kết quả, cơ sở dữ liệu và cài đặt."
        } else {
            Write-Host "QUÉT KEY: THẤY KEY trong $($hits.Count) file: $($hits.Name -join ', ')."
            Write-Host "Hãy thu hồi (revoke) key này trên platform.openai.com và báo Claude."
        }
    }
    Remove-Item Env:\OPENAI_API_KEY -ErrorAction SilentlyContinue
}
Write-Host ""
Write-Host "App đã đóng. Kết quả shadow: $LIVE"
Write-Host "Báo Claude 'xong' để đọc kết quả."
Read-Host "Bấm Enter để đóng"

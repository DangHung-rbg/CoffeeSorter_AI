# Chạy app chính (từ 27/10/2026) với nhánh shadow Decisions cho camera thật (kế hoạch pha 3a).
# Chạy bằng CHAY_APP_DECISIONS.bat ở thư mục app. Chủ dự án tự chạy; agent không chạy file này.
#
# - App chạy ngay trong thư mục của nó (D:\Project\CoffeeSorter_AI): dùng data\settings.json và cơ sở dữ liệu của app
#   như CHAY_APP.bat; không chép gì qua lại.
# - Key chỉ nằm trong tiến trình này: nhập lúc chạy (không hiện chữ), không ghi ra file, xóa khi app đóng.
# - Shadow chỉ bật khi: phiên "Chỉ xem AI", camera thật, ô "Gửi crop tới OpenAI (shadow)" được chọn, và cổng mạng
#   (cấu hình + file duyệt + key) mở. Câu trả lời chỉ được ghi lại, không điều khiển máy. Phiên "Chạy máy" chạy y như
#   CHAY_APP.bat.
# - Khi app đóng: quét các file kết quả, cơ sở dữ liệu và cài đặt của app; không được có key.

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$W = Split-Path -Parent $PSScriptRoot
Set-Location $W
$PY = Join-Path $W ".venv\Scripts\python.exe"
$DATA = Join-Path $W "data"
$CFG = Join-Path $DATA "decisions_shadow.json"
$LIVE = Join-Path $DATA "decisions\live"

if (-not (Test-Path $PY)) { Write-Host "Thiếu file: $PY"; Read-Host "Bấm Enter để đóng"; exit 1 }
if (-not (Test-Path $CFG)) {
    # Không có cấu hình shadow thì app vẫn chạy bình thường; ô "Gửi crop" sẽ báo TẮT (decisions_shadow.live).
    Write-Host "Chưa có $CFG : app chạy bình thường, shadow OpenAI TẮT."
}

Write-Host "App máy phân loại, có nhánh shadow OpenAI Decisions."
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

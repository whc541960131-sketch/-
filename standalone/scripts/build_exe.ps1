# GW4.1 PyInstaller 打包脚本
#
# 用法:
#   powershell -ExecutionPolicy Bypass -File scripts/build_exe.ps1
#
# 产出: dist/ai-shadowbot.exe（onefile）
# 说明: --hidden-import ai_shadowbot.* 确保子模块（workers/observers）被打包；
#       dry_run 模式不依赖真执行库，其余按需 lazy import。
param(
    [switch]$NoInstall
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

Write-Host "[build_exe] 工作目录: $root"

# 1. 依赖检查
$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) {
    Write-Error "未找到 python，请先安装 Python 3.10+ 并加入 PATH"
    exit 1
}

# 2. PyInstaller 检查/安装
python -c "import PyInstaller" 2>$null
if ($LASTEXITCODE -ne 0) {
    if ($NoInstall) {
        Write-Error "缺少 PyInstaller，请先安装: pip install pyinstaller"
        exit 1
    }
    Write-Host "[build_exe] 安装 PyInstaller ..."
    python -m pip install pyinstaller
    if ($LASTEXITCODE -ne 0) {
        Write-Error "PyInstaller 安装失败"
        exit 1
    }
}

# 3. 版本号（project-spec.json -> meta.version）
$spec = Get-Content project-spec.json -Raw -Encoding UTF8 | ConvertFrom-Json
$version = $spec.meta.version
Write-Host "[build_exe] 版本: $version"

# 4. 构建（onefile）
Write-Host "[build_exe] 执行 PyInstaller ..."
python -m PyInstaller --onefile --name ai-shadowbot --version-file "" --hidden-import "ai_shadowbot.*" run_server.py
if ($LASTEXITCODE -ne 0) {
    Write-Error "PyInstaller 构建失败"
    exit 1
}

# 5. 输出
$exe = Join-Path $root "dist\ai-shadowbot.exe"
if (-not (Test-Path $exe)) {
    Write-Error "构建产物不存在: $exe"
    exit 1
}
Write-Host "[build_exe] 构建成功: $exe"
Write-Host "[build_exe] 可运行: $exe --version"

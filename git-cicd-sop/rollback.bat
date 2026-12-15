@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ============================================================
echo  Git 分支与 CICD 上线流程 SOP - 版本回滚
echo ============================================================
echo.

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "try { Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:8000/api/health' -TimeoutSec 3 | Out-Null } catch { Write-Host '[ERROR] 服务未运行，请先执行 start.bat 启动 Demo。'; exit 1 }"
if errorlevel 1 exit /b 1

echo [1/3] 读取本地版本记录 data\version.json ...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$p = Join-Path (Get-Location) 'data\version.json'; if (Test-Path $p) { $v = Get-Content -Raw -Encoding UTF8 $p | ConvertFrom-Json; Write-Host ('  当前版本：' + $v.current_version); Write-Host ('  上一稳定版本：' + $v.previous_stable) } else { Write-Host '  未找到版本记录文件'; exit 1 }"
if errorlevel 1 exit /b 1
echo.

echo [2/3] 调用回滚接口，切换到上一个稳定版本 ...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "try { $r = Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8000/api/rollback' -TimeoutSec 10; $r | ConvertTo-Json -Depth 8 } catch { $detail = $_.ErrorDetails.Message; if (-not $detail) { $detail = $_.Exception.Message }; Write-Host ('[ERROR] 回滚失败：' + $detail); exit 1 }"
if errorlevel 1 exit /b 1
echo.

echo [3/3] 当前版本清单：
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$r = Invoke-RestMethod -Uri 'http://127.0.0.1:8000/api/versions' -TimeoutSec 5; $r | ConvertTo-Json -Depth 8"
echo.
echo [OK] 回滚操作完成，可在页面查看最新流水线状态。
exit /b 0

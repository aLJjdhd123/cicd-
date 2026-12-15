@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ============================================================
echo  Git 分支与 CICD 上线流程 SOP - Windows 一键启动
echo ============================================================
echo.

where docker >nul 2>nul
if errorlevel 1 (
  echo [ERROR] 未检测到 Docker，请先安装并启动 Docker Desktop。
  echo         下载地址：https://www.docker.com/products/docker-desktop/
  exit /b 1
)

docker info >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Docker 未运行，请先启动 Docker Desktop，并确认使用 Linux 容器模式。
  exit /b 1
)

echo [1/3] 构建镜像并启动容器（首次构建需要下载依赖）...
docker compose up -d --build
if errorlevel 1 (
  echo [ERROR] 容器启动失败，请查看上方日志。
  exit /b 1
)

echo [2/3] 等待服务健康检查...
set /a WAIT_COUNT=0
:wait_loop
curl.exe -s -o NUL --max-time 3 http://127.0.0.1:8000/api/health
if not errorlevel 1 goto ready
set /a WAIT_COUNT+=1
if %WAIT_COUNT% geq 60 goto timeout
timeout /t 2 /nobreak >nul
goto wait_loop

:ready
echo [3/3] 服务已就绪。
echo.
docker compose ps
echo.
echo [OK] 访问地址：http://localhost:8000
echo       停止服务：docker compose down
start "" "http://localhost:8000"
exit /b 0

:timeout
echo [ERROR] 服务在 120 秒内未就绪，最近日志：
docker compose logs --tail=50
exit /b 1

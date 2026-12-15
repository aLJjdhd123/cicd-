#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

BASE_URL="${BASE_URL:-http://127.0.0.1:8000}"

info() { printf '\033[36m==> %s\033[0m\n' "$1"; }
fail() { printf '\033[31m[ERROR] %s\033[0m\n' "$1"; }

if ! curl -fsS "${BASE_URL}/api/health" >/dev/null 2>&1; then
  fail "服务未运行，请先执行 ./start.sh"
  exit 1
fi

info "读取本地版本记录 data/version.json ..."
if [ -f data/version.json ]; then
  if command -v python3 >/dev/null 2>&1; then
    python3 - <<'PY'
import json
with open("data/version.json", encoding="utf-8") as file:
    data = json.load(file)
print("  当前版本：", data.get("current_version"))
print("  上一稳定版本：", data.get("previous_stable"))
PY
  else
    cat data/version.json
  fi
else
  echo "  未找到 data/version.json"
fi

info "调用回滚接口，切换到上一个稳定版本 ..."
rollback_response="$(curl -s -X POST "${BASE_URL}/api/rollback")"
if ! printf '%s' "${rollback_response}" | grep -q '"ok"[[:space:]]*:[[:space:]]*true'; then
  fail "回滚失败：${rollback_response}"
  exit 1
fi
if command -v python3 >/dev/null 2>&1; then
  printf '%s' "${rollback_response}" | python3 -m json.tool
else
  printf '%s\n' "${rollback_response}"
fi

info "当前版本清单："
if command -v python3 >/dev/null 2>&1; then
  curl -s "${BASE_URL}/api/versions" | python3 -m json.tool
else
  curl -s "${BASE_URL}/api/versions"
  echo
fi

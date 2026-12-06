#!/usr/bin/env bash
set -euo pipefail

# --- 基础配置 ---
APP_NAME="HoshinoBot (凯留 + Yobot)"
SERVICE_NAME="hoshino.service"
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON_BIN="/root/.pyenv/versions/3.11.8/bin/python"
PYTHON_SCRIPT="run.py"
PORT=8081

# 自动适配 root / 普通用户
SUDO=""
if [[ "${EUID}" -ne 0 ]]; then
  SUDO="sudo"
fi

info()  { printf '\033[1;34m[INFO]\033[0m %s\n' "$*"; }
ok()    { printf '\033[1;32m[OK]\033[0m   %s\n' "$*"; }
warn()  { printf '\033[1;33m[WARN]\033[0m %s\n' "$*"; }
err()   { printf '\033[1;31m[ERR]\033[0m  %s\n' "$*" >&2; }

wait_port() {
  local timeout="${1:-15}"
  for ((i = 1; i <= timeout; i++)); do
    if ss -tln 2>/dev/null | grep -qE ":${PORT}\b"; then
      return 0
    fi
    sleep 1
  done
  return 1
}

cleanup_stray_port() {
  local pids
  pids=$(ss -tlnp 2>/dev/null | awk -v p=":${PORT}" '$4 ~ p"$" {print $6}' | grep -oE 'pid=[0-9]+' | cut -d= -f2 | sort -u || true)
  if [[ -n "${pids}" ]]; then
    warn "发现非 systemd 残留进程占用端口 ${PORT} (PID: ${pids})，正在优雅终止..."
    ${SUDO} kill ${pids} 2>/dev/null || true
    sleep 2
    for pid in ${pids}; do
      if kill -0 "${pid}" 2>/dev/null; then
        warn "进程 ${pid} 未退出，强制结束..."
        ${SUDO} kill -9 "${pid}" 2>/dev/null || true
      fi
    done
  fi
}

cmd_start() {
  info "正在启动 ${APP_NAME} (${SERVICE_NAME})..."
  if ! systemctl is-active --quiet "${SERVICE_NAME}"; then
    cleanup_stray_port
  fi
  ${SUDO} systemctl start "${SERVICE_NAME}"
  if wait_port 15; then
    ok "${APP_NAME} 已启动，端口 ${PORT} 监听正常。"
  else
    err "启动超时，请查看日志：journalctl -u ${SERVICE_NAME} -n 30 --no-pager"
    exit 1
  fi
}

cmd_stop() {
  info "正在优雅停止 ${APP_NAME}..."
  ${SUDO} systemctl stop "${SERVICE_NAME}" || true
  cleanup_stray_port
  ok "${APP_NAME} 已停止。"
}

cmd_restart() {
  info "正在重启 ${APP_NAME}..."
  ${SUDO} systemctl restart "${SERVICE_NAME}"
  if wait_port 15; then
    ok "${APP_NAME} 重启完成，端口 ${PORT} 已就绪。"
  else
    err "重启后端口 ${PORT} 未就绪，请检查日志。"
    exit 1
  fi
}

cmd_status() {
  echo "=== ${APP_NAME} 运行状态 ==="
  systemctl status "${SERVICE_NAME}" --no-pager -n 5 || true
  echo ""
  echo "=== 监听端口 (${PORT} / 9222) ==="
  ss -tlnp 2>/dev/null | grep -E ":(${PORT}|9222)\b" || warn "未检测到监听端口"
  echo ""
  echo -n "=== Yobot WebUI 自检 === "
  local code
  code=$(curl -s -o /dev/null -w "%{http_code}" --max-time 3 "http://127.0.0.1:${PORT}/" || echo "000")
  if [[ "${code}" == "200" ]]; then
    ok "http://127.0.0.1:${PORT}/ -> HTTP ${code}"
  else
    warn "http://127.0.0.1:${PORT}/ -> HTTP ${code}"
  fi
}

cmd_logs() {
  info "正在实时追踪 ${SERVICE_NAME} 日志（按 Ctrl+C 退出）..."
  exec ${SUDO} journalctl -u "${SERVICE_NAME}" -f -n 50
}

cmd_fg() {
  warn "即将停止后台 ${SERVICE_NAME} 并切换为前台调试模式（Ctrl+C 退出）..."
  ${SUDO} systemctl stop "${SERVICE_NAME}" || true
  cleanup_stray_port
  cd "${APP_DIR}"
  set +e
  "${PYTHON_BIN}" "${PYTHON_SCRIPT}"
  set -e
  echo ""
  read -r -p "前台调试已结束，是否重新拉起后台 ${SERVICE_NAME}？(Y/n): " ans
  if [[ ! "${ans}" =~ ^[Nn]$ ]]; then
    cmd_start
  fi
}

show_menu() {
  echo "========================================"
  echo "  ${APP_NAME} 管理脚本"
  echo "========================================"
  echo "  1) 启动服务 (start)"
  echo "  2) 停止服务 (stop)"
  echo "  3) 重启服务 (restart)"
  echo "  4) 查看状态 (status)"
  echo "  5) 实时日志 (logs)"
  echo "  6) 前台调试 (fg)"
  echo "  0) 退出"
  echo "----------------------------------------"
  read -r -p "请选择 [0-6]: " choice
  case "${choice}" in
    1) cmd_start ;;
    2) cmd_stop ;;
    3) cmd_restart ;;
    4) cmd_status ;;
    5) cmd_logs ;;
    6) cmd_fg ;;
    0) exit 0 ;;
    *) err "无效选项: ${choice}"; exit 1 ;;
  esac
}

case "${1:-}" in
  start)   cmd_start ;;
  stop)    cmd_stop ;;
  restart) cmd_restart ;;
  status)  cmd_status ;;
  logs)    cmd_logs ;;
  fg)      cmd_fg ;;
  -h|--help|help)
    echo "用法: $0 [start|stop|restart|status|logs|fg]"
    echo "无参数运行时进入交互菜单。"
    ;;
  "")      show_menu ;;
  *)
    err "未知命令: $1（支持: start|stop|restart|status|logs|fg）"
    exit 1
    ;;
esac

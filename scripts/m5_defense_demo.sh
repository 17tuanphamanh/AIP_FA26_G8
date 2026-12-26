#!/usr/bin/env bash
# Bộ test chọn lọc cho buổi bảo vệ M5. Giải thích: docs/spec/build/M5-defense-demo-20261226.md
#
#   bash scripts/m5_defense_demo.sh unit   # mặc định, không cần Docker
#   bash scripts/m5_defense_demo.sh e2e    # Postgres + Qdrant test trên socket Colima riêng
#   bash scripts/m5_defense_demo.sh all    # unit rồi e2e
#   bash scripts/m5_defense_demo.sh list   # chỉ in danh sách test
#
# Không gọi API thật: môi trường được dựng lại từ đầu (env -i) nên key trong shell không lọt vào, APP_ENV_FILE rỗng nên không đọc .env.
# Script không bật Colima, không tải image, không cài gói: thiếu thì dừng. Nhóm e2e để testcontainers tạo container dùng một lần
# trên socket riêng, chạy xong tự xoá.
# Ghi đè được: M5_DEMO_VENV, M5_DEMO_DOCKER_CONFIG. Socket cố định, không nhận DOCKER_HOST từ ngoài.

set -euo pipefail

cd "$(dirname "$0")/.."

MODE="${1:-unit}"
VENV="${M5_DEMO_VENV:-$HOME/.cache/aitha-m5-20261224-venv}"
SOCK="$HOME/.colima/aitha-m5-test/docker.sock"
DOCKER_CFG="${M5_DEMO_DOCKER_CONFIG:-$HOME/Documents/AITHA-M5-chuan-bi-24-12-2026/docker-test-config}"
RYUK=testcontainers/ryuk:0.8.1 # container dọn dẹp của testcontainers, ghim để kiểm có sẵn trước khi chạy

U=backend/tests/unit
E=backend/tests/e2e
UNIT=(
  "$U/test_q5_phan_mem_cam.py::test_prohibited_is_rejected_no_approval_no_l2[uTorrent-danh-sach]"
  "$U/test_q5_phan_mem_cam.py::test_b20_control_r12_deny_sends_its_own_reason"
  "$U/test_b17_llm_auto.py::test_c11_llm_auto_access_r12_deny_is_e5"
  "$U/test_b17_llm_auto.py::test_c9_env_control_rule_or_approval_paths_execute[access-R08-da-duyet]"
  "$U/test_m5_demo.py"
)
E2E=(
  "$E/test_gate3_vpn.py::test_h1_tc02_renew_auto_one_write_then_confirm_resolved"
  "$E/test_gate3_vpn.py::test_h10_r19_probation_hitl_no_write"
  "$E/test_gate4_hitl.py::test_i1_tc07_approve_execute_confirm_resolved_points_1_to_8"
  "$E/test_gate3_vpn.py::test_h11_g02_other_persons_device_no_rule_review_no_write[10]"
)

stop() {
  echo "DỪNG: $*" >&2
  exit 2
}

run_tests() {
  [[ -x "$VENV/bin/pytest" ]] || stop "không thấy $VENV/bin/pytest (đặt M5_DEMO_VENV)"
  env -i HOME="$HOME" PATH="$VENV/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin" TMPDIR="${TMPDIR:-/tmp}" \
    LANG=en_US.UTF-8 PYTHONDONTWRITEBYTECODE=1 APP_ENV_FILE= \
    DOCKER_HOST="unix://$SOCK" DOCKER_CONFIG="$DOCKER_CFG" TESTCONTAINERS_DOCKER_SOCKET_OVERRIDE=/var/run/docker.sock \
    RYUK_CONTAINER_IMAGE="$RYUK" \
    "$VENV/bin/pytest" -o addopts= --import-mode=importlib -p no:cacheprovider -v --tb=short "$@"
}

check_docker() {
  [[ -S "$SOCK" ]] || stop "không thấy socket test $SOCK. Không dùng Docker mặc định"
  [[ -d "$DOCKER_CFG" ]] || stop "không thấy cấu hình Docker test $DOCKER_CFG (đặt M5_DEMO_DOCKER_CONFIG)"
  [[ "$(cd "$DOCKER_CFG" && pwd -P)" != "$(cd "$HOME/.docker" 2>/dev/null && pwd -P)" ]] || stop "đang trỏ vào cấu hình Docker cá nhân"
  # testcontainers ưu tiên tc.host trong file này hơn DOCKER_HOST
  if grep -Eq '^[[:space:]]*tc\.host' "$HOME/.testcontainers.properties" 2>/dev/null; then
    stop "~/.testcontainers.properties có tc.host, có thể đè socket test"
  fi
  local qdrant image
  qdrant="$(sed -n 's/^QDRANT_IMAGE = "\(.*\)"$/\1/p' backend/tests/integration/qdrant.py)"
  [[ -n "$qdrant" ]] || stop "không đọc được QDRANT_IMAGE"
  for image in postgres:16 "$qdrant" "$RYUK"; do
    env -u DOCKER_CONTEXT DOCKER_HOST="unix://$SOCK" DOCKER_CONFIG="$DOCKER_CFG" docker image inspect "$image" >/dev/null 2>&1 \
      || stop "socket test không trả lời hoặc chưa có image $image. Script không tự tải"
  done
}

case "$MODE" in
  list) printf '%s\n' "${UNIT[@]}" "${E2E[@]}" ;;
  unit) run_tests "${UNIT[@]}" ;;
  e2e) check_docker && run_tests "${E2E[@]}" ;;
  all) check_docker && run_tests "${UNIT[@]}" && run_tests "${E2E[@]}" ;;
  *) stop "chế độ '$MODE' không có. Dùng: unit | e2e | all | list" ;;
esac

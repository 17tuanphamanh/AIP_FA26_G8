P4 — ml-service, cổng 8200 (chỉ mạng nội bộ compose). Thiết kế Phase 3: docs/spec/build/phase3-thiet-ke-chi-tiet.md mục 4.

- Endpoint: `/embed` (bge-m3), `/rerank` (bge-reranker-v2-m3), `/count_tokens`, `/health`; `/classify`
  (model chặn tấn công, `GUARD_MODEL_DIR`) trả 503 `model_missing` khi không đặt thư mục model. Mọi endpoint trừ `/health`
  cần `X-Service-Token` (`ML_SERVICE_TOKEN`, bắt buộc); body > 256 KB → 413.
- Model intent của B3 đã gỡ khỏi ml-service (D-103, 07/12): B3 do LLM phân loại; ml-service nhẹ hơn ~1,2 GB RAM. Mã nạp
  model và số đo cũ nằm ở nhánh `doi-chieu-intent` và commit `bf94df2`.
- Model: `make models` tải về `./models/<repo>@<sha>` (ghim ở `models.lock.json` — commit file này), compose
  mount read-only; image chạy offline (`HF_HUB_OFFLINE=1`).
- Test: `make test` (loader giả, không torch) · `make test-ml` (model thật, cần `make models`) · đo: `make ml-bench`.
- Package `app` trùng tên với backend → pytest/mypy chạy riêng (`-o pythonpath=ml_service`).

# M5 · Bộ demo cho buổi bảo vệ AITHA (26/12/2026)

> **Trạng thái 26/12/2026.** Nội dung bên dưới giữ nguyên theo lúc viết. Sau đó mục B2 đã được xử lý ở B17: ca từng chờ L1 phải đọc lại dữ kiện mà luật dùng và `cert_status`, đúng cùng hành động, rồi mới được ghi. Các chỗ ghi "B2 chờ nhóm" bên dưới đã cũ. R-D vẫn chờ nhóm. Nhánh chưa gộp vào `main`, chưa triển khai; kết quả test bên dưới có trước lần cập nhật tài liệu này.

Chỉ áp dụng cho nhánh `m5-rework-20261224`. D-104/R0 được Tuấn Anh duyệt để làm trên nhánh này, còn chờ nhóm rà soát và chưa áp dụng cho `main` (`decisions.md`). Tài liệu này chỉ thêm test, script và hướng dẫn. Không đổi runtime, schema hay `config/policy.json`, không nối nguồn bằng chứng và không xử lý mục B2 đang chờ nhóm.

**Trạng thái: đã chạy xanh 33/33 test chọn lọc** (29 unit + 4 E2E cô lập). Các bảng dưới ghi điều kiện kiểm tra; kết quả quan sát được là assertion đã đạt, không phải log thô của hệ thống thật.

## Chạy

**Dành cho máy của thành viên nhóm:** mở thư mục gốc của repo đã checkout nhánh `m5-rework-20261224`,
tạo môi trường Python theo [hướng dẫn phát triển](../../PHAT-TRIEN.md), rồi chạy nhóm unit đã chọn. Script hỗ trợ chỉ định
venv khác mặc định; ví dụ sau là cách cấu hình để chạy trên repo clone, chưa xác nhận trên mọi hệ điều hành.

```bash
uv sync --locked
M5_DEMO_VENV="$PWD/.venv" bash scripts/m5_defense_demo.sh unit
```

Nhóm unit này dùng ScriptedLLM, không cần Docker. Hướng dẫn e2e dưới đây là cấu hình Colima test riêng trên máy dùng để
nghiệm thu, không dùng Docker mặc định hoặc DB đang có. Nếu chạy toàn bộ backend unit, cần tokenizer bge-m3 cục bộ (repo có lệnh `make tokenizer` để tải phần tokenizer, không tải trọng số); xem thêm [hướng dẫn phát triển](../../PHAT-TRIEN.md).

```zsh
cd ~/Documents/AIP_FA26_G8-m5-rework
bash scripts/m5_defense_demo.sh list   # in danh sách test
bash scripts/m5_defense_demo.sh unit   # 29 ca, không cần Docker
bash scripts/m5_defense_demo.sh e2e    # 4 ca, cần Colima aitha-m5-test đang chạy
```

- Script dựng lại môi trường từ đầu, không đọc `.env` và không chuyển API key trong shell vào test. Model là ScriptedLLM.
- Nhóm e2e chỉ dùng socket `~/.colima/aitha-m5-test/docker.sock` và cấu hình Docker test riêng. Thiếu socket, cấu hình hoặc image thì dừng với mã 2. Script không bật Colima và không tải image.
- Khi e2e chạy, testcontainers tạo Postgres và Qdrant dùng một lần trên socket đó rồi xoá.

## Phần 1. Luật thật trong `config/policy.json`

Hệ thống đích là mock, số lần ghi đếm tại nơi nhận. Ở e2e, API, graph, B15, B16, B17, Postgres và Qdrant đều chạy thật.

| Tình huống | Test | Kỳ vọng |
|---|---|---|
| R20, tự chạy | `test_gate3_vpn.py::test_h1_tc02_renew_auto_one_write_then_confirm_resolved` | Route AUTO, 1 lần ghi, xác nhận xong thì `S_RESOLVED` |
| R19, cần duyệt | `test_gate3_vpn.py::test_h10_r19_probation_hitl_no_write` | Khớp R19 và R20, R19 thắng. `S_PENDING_APPROVAL`, 0 ghi |
| R19, sau khi L1 duyệt | `test_gate4_hitl.py::test_i1_tc07_approve_execute_confirm_resolved_points_1_to_8` | B15 → B16 → B17, đúng 1 lần ghi, đủ 8 điểm log |
| R21, cấm phần mềm | `test_q5_phan_mem_cam.py::test_prohibited_is_rejected_no_approval_no_l2[uTorrent-danh-sach]` | R21 thắng R13. `S_REJECTED`, 0 phiếu duyệt, 0 chuyển L2 |
| R12, cấm cấp quyền | `test_q5_phan_mem_cam.py::test_b20_control_r12_deny_sends_its_own_reason` | `S_REJECTED`, một tin nêu lý do của R12 |
| R12, chặn lại ở B17 | `test_b17_llm_auto.py::test_c11_llm_auto_access_r12_deny_is_e5` | Checkpoint cũ vẫn bị chặn: E5, 0 ghi |
| Thiếu căn cứ (h11) | `test_gate3_vpn.py::test_h11_g02_other_persons_device_no_rule_review_no_write[10]` | Không có nguồn bằng chứng: 0 lượt gọi model B14, 0 phiếu duyệt, 0 ghi, chờ xử lý thủ công |

- Test i1 không tự kiểm mã luật. h10 kiểm R19 với cùng người gửi và cùng máy, nên trình bày hai test này cùng nhau.
- R21 và R12 chạy chuỗi node ở mức unit với dữ liệu mock, không qua API. Luật là luật thật.
- **Không dùng `test_i10_deny_rule_rejected_no_approval_queue` để minh hoạ R12.** Kết quả luật ở test đó được tiêm bằng monkeypatch.
- h11 bật cờ `ENABLE_RISK_REVIEW` trong test. L1 gửi xác minh được (202), nhưng hồ sơ mới vẫn thiếu dữ kiện nên không xác minh tiếp được. Nhân viên mở danh sách này bị 403.

### Dấu vết audit cần chỉ ra

Cột `step` là bước. Phần còn lại nằm trong `event` và `detail`.

| Tình huống | `step` / `event` | Trường kỳ vọng |
|---|---|---|
| R20 | `B13/B14` / `risk_decided` | `matched_rule_id=R20`, `route=AUTO`, `decided_by=rule` |
| | `B18` / `executed_ok` | `success=true`, `steps_done=[renew_vpn_cert]`, `write_calls=1` |
| R19 | `B13/B14` / `risk_decided` | `matched_rule_id=R19`, `all_matched` gồm R19 và R20 |
| | `B15` / `queued`, `B16` / `approved`, `B18` / `executed_ok`, `B20` / `closed` | Theo đúng thứ tự này |
| R21 | `B13/B14` / `risk_decided` | `all_matched=[R13, R21]`, không có dòng B15 |
| h11 | `B14` / `review_requested` | Không có `risk_decided`, trạng thái vẫn là `S_ASSESSING` |
| R91 tới B17 thật | `B17` / `recheck_failed` | `recheck=approval_without_rule`, `matched_rule_id=null`, `write_calls=0` |

B17 chạy thành công thì ghi dòng audit mang `step=B18`, không có dòng thành công mang `step=B17`.

## Phần 2. Luật giả P1/P2, tách khỏi policy thật

R91 (P1, cần duyệt) và R92 (P2, kỹ thuật L2) chỉ nằm trong `backend/tests/fixtures/m5_demo.py`. Ghi chú, phiếu model và nguồn bằng chứng đều viết sẵn. Chạy bằng `backend/tests/unit/test_m5_demo.py`.

| Kịch bản | Đường đi | Kỳ vọng |
|---|---|---|
| A | B14 gợi ý → L1 gắn F2→R, F3→S → B12 xét lại | R91, bước kế tiếp là B15 |
| B | B14 gợi ý → L1 gắn F2→S, F3→R → B12 xét lại | R92, `technical_l2`, bước kế tiếp là B20 |
| wrong-majority | 5/5 phiếu gợi ý L2, L1 gắn đúng | Vẫn R91. Phiếu model không quyết định |
| wrong-binding, C | L1 gắn sai, hoặc ghi chú không đủ | Không kết luận, chờ thủ công |

- **Tách bằng chứng.** Model chỉ gợi ý. L1 gắn dữ kiện với tài nguyên. Luật giả chỉ cho kết quả khi liên kết khớp dữ liệu của fixture.
- **Tách vai trò.** Xác minh không phải là duyệt: sau khi L1 xác minh vẫn có 0 phiếu duyệt. Người yêu cầu không tự xác minh được ca của mình (`test_requester_cannot_verify_their_own_case`).
- **Không thực thi.** Fixture dừng ở quyết định bước kế tiếp. Node B15 và B20 không chạy trong phần này, và số lần ghi là 0.

### R91 không vượt được policy thật ở B17

Test mới `test_r91_approval_is_refused_by_real_policy_at_b17` (ca `bound` và `A`) lấy state R91 từ demo, tạo một phiếu đã duyệt có hash khớp rồi đưa vào B17 thật. B17 đọc `config/policy.json`, không thấy luật nào khớp. Kỳ vọng: E5 `recheck_failed`, `approval_without_rule`, 0 ghi, 0 dòng `begun`.

Phiếu trong test này tạo thẳng trong kho giả, không đi qua B15 và B16. Ca đối chứng `test_c9_env_control_rule_or_approval_paths_execute[access-R08-da-duyet]` cũng là cấp quyền đã duyệt, dùng cùng môi trường và khớp luật thật R08, nên thực thi được. Ca này bỏ bước đọc lại dữ kiện ở B17, bước đó có test riêng.

## Không được kết luận từ bộ này

- Không có model thật, nên không nói gì về chất lượng, độ chính xác hay chi phí. Tỉ lệ 5/5 và 4/5 là dữ liệu viết sẵn.
- P1/P2 không phải quy định của công ty và không chạy được trong ứng dụng.
- Runtime chưa nối nguồn bằng chứng. Chưa có ca P1/P2 nào đi trọn từ xác minh đến ký duyệt và ghi đích.

## Kết quả chạy

`test_m5_demo.py` nay có 25 ca (23 ca cũ và 2 ca R91). Số 23/23 trong `M5-R6-demo-20261225.md` là kết quả trước khi thêm.

| Nhóm | Số ca | Kết quả | Ngày, người chạy |
|---|---|---|---|
| unit | 29 | 29/29 đạt (4,33 giây) | 26/12/2026, Codex |
| e2e | 4 | 4/4 đạt (7,83 giây) | 26/12/2026, Codex |

Lệnh đã chạy: `bash scripts/m5_defense_demo.sh all`; bash -n, Ruff, mypy test mới và git diff --check đều đạt. Hai ca R91 đã duyệt bị chặn tại B17 thật, không ghi. Các assertion thực tế: R20/AUTO/rule, một lần ghi renew_vpn_cert; R19 thắng R20 và chờ duyệt 0 ghi, i1 đủ 8 điểm audit và chỉ một lần ghi sau duyệt; R21 thắng R13, R12 bị từ chối, h11 ở S_ASSESSING không có phiếu hay ghi; 25 ca mô phỏng M5 đạt. Đây là lượt chọn lọc trùng với hồi quy cũ, không cộng vào tổng 13.741 test trước đó. Không gọi model thật.

Nghiệm thu độc lập Astra 6.2 Ultra: 29/29 unit, 4/4 E2E cùng danh sách đạt; không cộng trùng vào tổng. B2 và R-D vẫn chờ nhóm, chưa thay runtime.

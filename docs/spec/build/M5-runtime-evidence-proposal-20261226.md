# AITHA M5 — phương án hoàn thiện runtime và xác minh dữ kiện

> **Trạng thái 26/12/2026: vẫn là đề xuất, chưa chốt.** Một phần đã có trên nhánh: B17 nay đọc lại dữ kiện mà luật dùng và `cert_status` cho cả ca đã chờ L1, và kiểm cùng hành động. Vì vậy các câu bên dưới nói B17 chỉ đọc lại khi `via_approval` đã cũ. Bước này không xác nhận lại nguồn bằng chứng của L1. Vẫn chưa có nguồn bằng chứng thật (`risk_evidence=None`), cờ mặc định tắt, R-D chưa chốt.

**26/12/2026 · [Đề xuất, chưa chốt] · Dành cho nhóm rà soát**

Nhánh đề xuất: `m5-rework-20261224`. Không thay đổi code, policy, bảng, migration, trạng thái, mã thoát hay dữ liệu thật theo tài liệu này. Cần nhóm thống nhất các câu hỏi cuối tài liệu trước khi mở phase triển khai.

## Ba quyết định quan trọng nhất nhóm cần chốt

1. **Dữ kiện:** backend read-only, ghi chú L1 có chứng cứ, điều khoản của chủ quy định; chỉ mở 5 lượt cho NOTE_LINK. Chọn cách chứng minh liên kết C1 (backend truy vấn lại) hay C2 (L1 có thẩm quyền xác nhận relation với provenance). Không AUTO sau L1 khi B17 chưa kiểm mới toàn bộ nguồn.
2. **Manual:** chọn người điều phối/chủ quy định, lối đánh giá lại/đóng, SLA. Khuyến nghị marker DB hẹp (phương án B, phải duyệt P7/migration riêng) vì không phá P1/D-17; không dùng checkpoint con cho worker hoặc cha.
3. **Độ bền:** 202 chỉ sau lưu receipt; một pending event mỗi wait generation, recovery giữ event/turn ID, xử lý race timeout/takeover đúng quyền. Nếu thiết kế hiện có không đáp ứng, duyệt hợp đồng lưu trữ riêng trước khi triển khai.

## 1. Vấn đề hiện tại và phạm vi

M5 là lớp **đánh giá rủi ro để phân luồng xử lý** sau khi có hành động chuẩn hóa, không phải chatbot hỏi đáp, không tự cấp quyền. L1 xác minh dữ kiện; B15/B16 là ký duyệt; B17 là nơi duy nhất ghi đích.

| Đã có ở R0–R6 trên nhánh riêng | Còn thiếu để chạy runtime thật |
|---|---|
| Rule Engine ưu tiên trước; `deny > approval_required > technical_l2 > allow`; chỉ rule `allow` ra AUTO | Nhóm cần duyệt D-104 và các tên/mapping riêng của nhánh trước khi áp dụng main |
| B14 sampler K=5, ngưỡng 4/5 chỉ gợi ý; schema/vote/version/guard chặn lỗi | `graph/wiring.py` vẫn đặt `risk_evidence=None`; cờ review mặc định tắt, chỉ dev/test; dữ kiện đầu vào thật chưa có |
| `risk_review_wait` trong S_ASSESSING, claim/verify có version/hash, quyền `risk:review`, bảng `risk_reviews` migration 0019 | UI mới có mã và metadata; chưa có nơi đọc nội dung đã che, nguồn L1 và điều khoản có thể xác minh độc lập |
| Demo P1/P2 cho thấy binding giả có thể đổi tuyến rule A/B/C | `ScriptedReviewSource.rule(...bindings)` chỉ fixture. Engine thực tế đọc `action.facts`, chưa áp binding đã xác minh; không gọi test này là runtime hoàn chỉnh |
| Hàng chờ thủ công có row unknown hoặc chỉ audit/checkpoint khi không dựng row | Chưa có người chịu trách nhiệm, SLA, đường làm mới nguồn; manual không row có thể chặn ticket cha |
| 202 hiện nghĩa tiếp nhận tác vụ nền | Event có thể mất trước khi task bắt đầu, hoặc giữa ghi turn và checkpoint; marker injection bản gốc chỉ sống trong RAM ở cửa sổ lỗi |

**Nguồn:** D-104 trong [decisions.md](decisions.md) (dòng tiến độ ở đây là lịch sử, trước khi R4b–R6 qua gate), [R0–R5](M5-rework-R0-20261225.md) mục 1, 2, 7–8, [R6](M5-R6-demo-20261225.md), PROGRESS.md và báo cáo ngoài repo *AITHA_Bao_cao_Audit_20261225.md* (đã giao cho Tuấn Anh): A-01 nguồn chưa nối, A-02 manual child không dừng, A-04 mất event, A-05 marker injection, A-06 quyền và TTL, A-07 manual SLA, A-08 freshness. Phase sửa 26/12 đã xử lý UI phiếu 6 attempts, RAG anchor, quyền sở hữu escalation, B10/B11; hồi quy toàn backend unit **11.429/11.429**, frontend **1.414/1.414** (59 file, cảnh báo ECONNREFUSED localhost:3000 đã có trước), kiểm thử phần mềm bằng mock, không chứng minh độ đúng model thật. Các điều khoản của main không thay đổi.

## 2. Luồng đề xuất (giữ 14 trạng thái)

1. B6/B11 lấy thông tin từ adapter chỉ đọc → tạo `Action` (frozen, fact trong danh sách đóng).
2. B12/B13 xét Rule Engine với context hiện thời. Luật khớp: **0 lần gọi mô hình**. Rule cấm kết thúc, rule yêu cầu duyệt sang B15, rule cần L2 sang B20, rule cho phép mới được xét AUTO.
3. Không khớp rule → đọc snapshot evidence có nguồn/phiên bản. Cổng B14 **chỉ mở cho ca NOTE_LINK** đủ toàn bộ điều kiện ở mục 3. Không đủ hoặc chưa biết → 0 gọi, chờ L1/điều phối thủ công; không đoán. Nếu guard không đảm bảo, không lưu định danh/ghi chú nhạy cảm.
4. Cổng mở + chiến lược cho phép → B14 5 lượt song song; chỉ có gợi ý Approval/L2 nếu 4/5 hoặc 5/5 phiếu hợp lệ. 3–2, schema lỗi, trích dẫn sai, thiếu phiếu, timeout/stale → không có gợi ý. Tất cả đường B14 vẫn REVIEW_REQUIRED.
5. `risk_review_wait`: L1 xác minh dữ kiện bằng nguồn độc lập, **không ký duyệt**, không chọn tuyến. Sau nhận event hợp lệ, làm mới dữ kiện có binding và xét B12 từ đầu.
6. Chỉ kết quả rule hiện hành mới quyết định. Approval vẫn qua B15/B16; **đề xuất** B17 kiểm lại người, target, facts, policy/plan và quyền trước ghi. Hiện B17 chỉ refresh facts ở nhánh via_approval, không đủ cho ca qua L1 rồi AUTO hoặc nguồn fact mới; chưa được bật các đường này trước khi có preflight đúng nguồn (mục 4). Nếu binding không khớp hoặc policy còn thiếu, giữ chờ, không đưa sang L2 kỹ thuật vì “AI không biết”.

Khi tắt cờ hoặc rollback, trước hết phải xử lý hết checkpoint đang chờ `risk_review_wait` theo quy trình đã duyệt; không bật flag mặc định hoặc đổi main để “chạy cho có”.

## 3. Hợp đồng nguồn evidence trước B14 [Đề xuất]

### 3.1. Ai cung cấp, ai xác nhận

| Nguồn được phép | Chứa gì | Xác nhận/cách kiểm |
|---|---|---|
| Backend (adapter read-only B6/B11 hoặc truy vấn nguồn đã được phép) | ID bất biến; phạm vi user/device/account/resource; fact typed; result thật; thời điểm đọc, nguồn và version | Backend kiểm actor/scope, định danh, trường/giá trị theo `FACT_KEYS`, nguồn thành công, TTL; không lấy từ slot, lời người dùng, đoạn KB RAG hay suy diễn LLM |
| Ghi chú L1 trước B14 | ID/revision; note do L1 đã đăng nhập viết sau khi kiểm tra; nội dung tối thiểu đã che; tham chiếu nguồn mà L1 thực sự đã kiểm tra; liên hệ mục cần xác minh | Server lấy author/role từ phiên xác thực, không từ payload. Không chấp nhận note của requester/requested_for; cần quyền đọc đúng tài nguyên; kiểm privacy/injection và dấu vết tác giả; không xem note tự tạo là fact backend |
| Chủ quy định | ID điều khoản, phạm vi action/resource/đối tượng, revision/hash, hiệu lực và trích đoạn đã che, hai tuyến Approval và L2 kỹ thuật | Chủ quy định được nhóm chỉ định, xác nhận cả hai căn cứ còn hiệu lực, không mâu thuẫn; không để LLM gán `supports_route` hoặc tự sinh rule |
| L1 xác minh sau B14 | Binding item → target, căn cứ hiển thị, phiên bản/hash; người xác minh từ token | Độc lập với gợi ý model, không xác minh ca của mình. Đề xuất nhóm chốt có cần tách người lập note và người xác minh với ca nhạy cảm (không suy đoán đây là quyền đã có) |

**Chưa có nguồn thật trong repo.** Không sử dụng P1/P2 fixture làm luật nghiệp vụ. Phải chỉ ra kho hệ thống ghi chú, dữ kiện và điều khoản được ủy quyền, ai quản lý. Phương án tối thiểu: adapter tới kho ghi chú/metadata và policy có phiên bản mà nhóm xác nhận tồn tại; nếu không có, nhóm mới cân nhắc bổ sung lưu trữ intake/note riêng. Không tự tạo bảng hoặc nhét chữ note vào audit. Quy trình intake trước B14 là một thao tác riêng với màn xác minh sau B14; chưa có UI/API cho intake.

**Quyền điều phối:** đề xuất Trưởng IT làm điều phối viên nếu nhóm đồng ý, nhưng không mặc nhiên là chủ quy định. Chủ quy định có thể là người khác có thẩm quyền theo phạm vi; L1/L2 không được tự sửa chính sách trong ticket.

### 3.2. Snapshot phiên bản

Bản minh họa hình thức (không phải schema đã phê duyệt, không dùng ID/tài khoản thật):

```text
dossier_ref, ticket_id, action_ref, target_ref (opaque ID có mapping nội bộ)
fact: id, fact_key, typed_value | UNKNOWN, subject_ref, target_ref | null,
      source_ref, source_revision, captured_at, expires_at,
      supports_route {APPROVAL | ESCALATE_L2 | null} (backend gán theo mapping chủ quy định duyệt)
note: id, author_ref, role, revision, redacted_text, source_ref, captured_at, expires_at
policy: id, applicability_scope, redacted_excerpt, revision/full_hash, valid_from/to,
        confirmed_by_ref, supports_route {APPROVAL | ESCALATE_L2}
flags: policy_confirmed, auto_excluded, diagnosis_allowed, facts_trusted, notes_sourced
open_point: NOTE_LINK | MISSING_FACT | OTHER
```

TTL do chủ từng nguồn xác nhận theo tính chất (trạng thái thiết bị/quyền cần mới hơn quy định); không chọn thời gian cụ thể thiếu căn cứ. Thời gian máy chủ UTC, so tại lúc đọc, trước gửi model, khi L1 verify, khi B12 resume và B17 preflight. Dữ kiện chưa biết/hết hạn là không dùng; không đổi UNKNOWN thành YES.

Hash phiên bản phải gắn ticket, action/params, requester scope, target, note revision/nội dung đã che, fact value/subject/source_revision, policy revision/confirmation/scope và mapping supports_route. Dùng snapshot bất biến hoặc hash nội dung/revision ổn định; timestamp truy vấn mới không phải revision mới, nếu không lần nào đọc sống cũng thành STALE. TTL kiểm riêng bằng thời gian hiện tại và timestamp/expiry gốc đáng tin; nguồn thay phiên bản/nội dung mới thì hash đổi. Hash hồ sơ L1 hiện chỉ phủ mã/metadata/tên tài nguyên, **chưa phủ nội dung fact/note hiển thị**: contract mới phải đảm bảo đúng snapshot được xem và ký xác minh, không chỉ so id hay hash ngắn 16 ký tự. Có thể giữ fingerprint rút gọn để hiển thị, server đối chiếu hash đầy đủ. Giờ hành chính không nằm trong version; B12 luôn xét giờ hiện tại.

### 3.3. Cổng B14 đúng nghĩa

| Điều kiện cùng đúng | Nếu sai |
|---|---|
| Rule UNDETERMINED | Rule đã quyết → 0 lượt; không để evidence lỗi che luật cấm |
| Điều khoản Approval và L2 kỹ thuật đều được chủ quy định xác nhận, đúng phạm vi, còn hiệu lực, không mâu thuẫn | POLICY_GAP, chờ chủ quy định, 0 lượt |
| AUTO bị loại bởi điều kiện được xác nhận; không suy ra từ “không thấy rule”; L1 có quyền chẩn đoán; facts trusted; notes sourced | UNKNOWN/NO → MISSING_CONTEXT, 0 lượt |
| Mọi dữ kiện quyết định ngoài quan hệ note–tài nguyên đã rõ; có ít nhất một fact chưa gắn target; note độc lập có thể giúp liên kết duy nhất; không có fact đã bound đúng target đủ để rule xét | Chỉ NOTE_LINK hợp lệ. MISSING_FACT, OTHER, thiếu nguồn, mơ hồ ngoài quan hệ → 0 lượt; đọc lại/xác minh thủ công |
| Privacy guard hoạt động; không có định danh bí mật chưa che; model chỉ nhận dữ liệu đã che và alias ổn định; phiên bản chưa đổi | INVALID_DATA/STALE, không dùng phiếu. Định danh không thể bảo vệ → manual, không bịa alias để L1 xác minh |

Cổng hiện tại ở `risk/review_vote.py:gate_review` kiểm flags, coverage và fact chưa gắn có supports_route, **không hiểu nghĩa note**. Chủ quy định chốt mapping từ fact key/value/phạm vi sang supports_route (hoặc null nếu không làm căn cứ); chỉ backend adapter được gán theo mapping đó, không từ client hoặc LLM. Cần có cả supports_route trên fact và policy đúng phạm vi. Adapter không được gán NOTE_LINK tự động bằng LLM. Nếu không có cách xác nhận ngữ nghĩa/provenance, giữ cờ UNKNOWN. Không mở rộng B14 ra mọi no-rule case.

Giữ tham số nhánh R4: 5 mẫu, ngưỡng 4/5, T=0,7, timeout từng lần 20 s/cả lô 50 s, 1 tầng gọi bù do lỗi transport/provider đủ điều kiện theo D08; stale được đọc lại đúng một lần trong ngân sách. Tối đa 10 attempts/lô, 20 tổng nếu xét lại; lượt gọi bù chỉ thay thế mẫu lỗi, không tăng mẫu hợp lệ vượt 5. Không gọi bù cho vote JSON/quote sai, split, thiếu căn cứ. Không coi 4/5 là xác suất đúng.

### 3.4. Privacy và phân quyền

- Server lập snapshot bằng nguồn đã kiểm, không nhận text yêu cầu trực tiếp. Ghi chú/căn cứ qua privacy guard; dữ liệu mang tính chỉ dẫn trong note được xem là dữ liệu, không phải system prompt. Nếu nghi injection đáng kể, cổng đóng; giữ D-92 marker có mã/nhóm chứ không lưu chữ gốc.
- API L1 chi tiết chỉ trả đoạn **đã che**, nguồn/version/time/expiry, danh tính tài nguyên trong phạm vi đọc được; không cho requester, target self-review, L2 không có quyền hoặc manager ngoài phạm vi. Chặn cả truy cập route trực tiếp; kiểm lại claim/verify. **R6 chưa có mô hình quyền đọc theo tài nguyên** đầy đủ (hiện role và không tự xác minh); chủ quy định cần chốt bảng scope/authority hoặc dùng dịch vụ quyền đã tồn tại trước khi mở rộng DTO.
- Model không nhận `supports_route` như nhãn đáp án từ client; backend tự kiểm gợi ý đối chiếu policy refs, fact refs, quote và target. Không lưu prompt/raw completion hoặc ghi chú thô ở audit/span/checkpoint. Nếu cần lưu redacted note để L1 kiểm được phiên bản thì phải chốt retention, quyền xóa và nơi lưu riêng; audit chỉ ID, revision/hash, lý do, đếm phiếu và trạng thái.
- Alias opaque phải map nội bộ theo đúng snapshot, không thay tên giả đoán; khi guard/nguồn không bảo đảm, không chuyển nội dung ra model, không cho xác minh mù.

## 4. L1 xác minh và đưa binding vào luật (không copy dữ kiện mù)

UI hiện có danh sách, claim và verify nhưng chỉ mã mục, trạng thái và tên tài nguyên. Đề xuất màn chi tiết trước khi chọn binding:

| L1 thấy | L1 được làm |
|---|---|
| Yêu cầu chuẩn hóa, target trong quyền đọc; nguồn/backend facts đã che; trạng thái known/unknown/expired, thời hạn và revision; note đã che và policy refs | So đối chiếu nguồn độc lập, chọn mỗi mục thực sự cần xác minh → target được phép; không cho chọn mục unknown/expired, không nhập fact tùy ý. Hiện check_bindings yêu cầu gắn đủ mọi mục known, kể cả đã bound; đề nghị nhóm chốt cho phép bỏ xác minh mục đã rõ/không xác nhận được thay vì gắn bừa hoặc treo. |
| Hai điều khoản và vì sao cần xác minh NOTE_LINK; kết quả đồng thuận chỉ là gợi ý, không phải quyết định | Đề xuất mặc định ẩn gợi ý đến khi L1 hoàn thành lựa chọn độc lập; nếu không xác nhận được chọn lý do nghiệp vụ và yêu cầu làm mới nguồn (luồng mới phải nhóm duyệt) |
| Hash/version hiện thời, người nhận, trạng thái chờ và SLA | Gửi binding + version/hash; không gửi route, kết quả phê duyệt, actor_id tự khai hay dữ liệu gốc |

**Áp binding:** mã hiện nay kiểm đủ mục/còn hạn và target thuộc case; đó mới là hợp lệ cấu trúc, chưa đủ ngữ nghĩa để rule tin. Đề xuất tại B12 resume dưới khóa ticket:

1. Đọc row đã verify; xác nhận actor đủ quyền tại thời điểm làm và còn hợp lệ theo chính sách nhóm, không self; kiểm version/hash, ticket, requester/target, TTL, policy và snapshot mới khớp.
2. Với từng binding, resolve item ID → fact đã có giá trị typed và provenance; note chỉ làm chứng cứ liên hệ, không chuyển text/LLM rationale thành fact. Khi mở NOTE_LINK, fact chưa gắn target; nếu backend đã biết target chính xác thì không cần B14. Nhóm cần chọn cách chứng minh liên kết, không yêu cầu backend biết điều chưa biết từ trước:
   - **C1 (khuyến nghị nếu có truy vấn xác nhận):** L1 chọn target chỉ như khóa cho một truy vấn read-only theo adapter cụ thể do nhóm chốt; backend đọc lại fact có target và source_revision; thiếu khả năng xác nhận → manual.
   - **C2 (nếu không có truy vấn máy):** nhóm có thể cấp quyền cho L1 xác nhận *quan hệ* item–target sau kiểm chứng nguồn độc lập, lưu provenance riêng (verifier, nguồn đã đối chiếu, thời điểm/TTL, revision/hash và scope). Backend chấp nhận relation chỉ theo schema/mapping allowlist được chủ quy định duyệt, không chấp nhận note text là fact. C2 cần hợp đồng trách nhiệm và tái xác nhận rõ; chưa được tự áp.
3. Cả C1/C2: kiểm scope/target, hạn và provenance, không nhận chỉ vì target có tên trong list. Nếu mâu thuẫn với fact đã bound hoặc thiếu bằng chứng → đọc lại/manual, không ghi đè. Tập fact mới chỉ gồm key/value chính xác kiểu thuộc FACT_KEYS đã chốt. Mục đã bound không đổi tùy ý.
4. Dựng lại immutable `Action` + context qua `check_facts`, đánh giá policy; ghi Action mới vào `intended_action` **cùng goto** với kết quả (B15/B17 đọc từ state), invalidate plan cũ và tạo/hash lại. Không mở rộng FACT_KEYS khi chưa nhóm duyệt. Nếu không biểu diễn được relation hoặc rule thiếu điều kiện, ghi POLICY_GAP; không tạo rule theo gợi ý.
5. Rule `deny` thắng; rule Approval tạo hồ sơ duyệt riêng B15, không dùng verify làm chữ ký; rule kỹ thuật mới được L2. **Đề xuất mặc định chưa cho AUTO sau L1** tới khi preflight đọc lại hết fact từ đúng nguồn đã chốt; không tự ép thành Approval nếu rule không yêu cầu, giữ manual. Sau khi đạt preflight, nhóm quyết cho rule allow AUTO hay bắt buộc duyệt riêng. Không có AUTO do LLM; metric qua L1 riêng.
6. Khoảng trống hiện có: `b17_execute.py` chỉ refresh facts nếu via_approval, và refresh qua B11 có thể không phủ fact nguồn mới/VPN DEVICE_FACTS. Vì review chờ lâu, cần preflight chung đọc lại cả fact gốc **và fact liên kết đúng nguồn** (C2 có thể cần L1 tái xác nhận), quyền, actor, target, policy/plan trước ghi, áp cả approval lẫn rule allow sau L1. Không đọc lại được hoặc stale thì fail closed theo hợp đồng hiện có/chờ quyết định, không phát lại ghi. Giữ idempotency/effect/txlog; chưa thay E-code/state.

A/B/C trong R6 minh họa gắn đúng/đảo/không đủ liên kết bằng fixture P1/P2. Không tuyên bố policy thực có P1/P2; trước runtime cần chủ quy định chỉ ra rule thật tương ứng, kiểm ngược fact mới có thể được chấp nhận.

## 5. Chờ thủ công và parent–child: không treo vô hạn, không cấp tự động

| Tình huống | Đề xuất ai xử lý, hành vi |
|---|---|
| POLICY_GAP | Trưởng IT điều phối tới chủ quy định đã chỉ định; giữ S_ASSESSING + risk_review_wait. Người có quyền cập nhật quy định qua quy trình nhóm, revision mới, backend đánh giá lại |
| NO_ASSIGNEE | Điều phối tìm L1/manager đủ quyền. Không auth bypass, không tự xác minh. Không có người thì vẫn mở, cảnh báo đích phụ trách |
| MISSING_CONTEXT/UNKNOWN/expired | L1 yêu cầu backend/nguồn intake bổ sung hoặc đọc mới; không gắn mục chưa biết. Khi mới đủ dữ kiện, re-open/reassess tối đa theo giới hạn đã chốt; chưa đủ giữ manual |
| Quá hạn | R0/R2 hiện đề xuất 24 giờ qua `RISK_REVIEW_HOURS`, lần đầu quá hạn nhả người nhận, không tự tiếp tục; `mark_overdue` chỉ lọc overdue_at IS NULL nên reclaim sau đó có thể giữ mãi, cần xử lý sau khi SLA được chốt. Đề nghị nhóm chốt SLA, chủ nhận cảnh báo, nhắc/bàn giao và cách kết thúc hành chính mà không nhận nhầm là duyệt/deny/L2 kỹ thuật. Đề xuất giữ hạn 24h cho thử demo nếu nhóm thống nhất, không công bố SLA doanh nghiệp |
| Không được lập hồ sơ (unsafe identifier/cap/invalid binding) | Giữ marker chờ thủ công theo ticket_id an toàn, không lưu target nhạy cảm hoặc tạo hồ sơ giả. Điều phối thủ công có quyền xử lý theo hợp đồng mới đã chốt |

**A-02/B-02/B-09**: `domain/children.stopped` và `db/runtime._PARENTS_TO_WAKE` nhận row risk_review open/claimed + lượt đã đóng. Manual thiếu row (review_id=None) không thỏa, khiến sibling B11 đã hỏi nhưng cha không tổng hợp. **Manual có row unknown cũng chưa có đường thoát**: risk_review_wait chỉ nhận review_verified, không xác minh được mục known=False. Phải chốt event đánh giá lại khi nguồn/policy cập nhật, ai có quyền gửi, version/TTL, giới hạn lặp và đường kết thúc hành chính; không tự thêm event/mã/state. Cần một biểu diễn chờ có nguồn sự thật duy nhất; audit không là hàng đợi thao tác.

- **A — phương án không migration, nhưng vướng đặc tả**: dùng row manual unknown hiện có khi an toàn, song cap và định danh không an toàn vẫn không tạo row. Có thể nghiên cứu checkpoint đã commit ở risk_review_wait cho nhánh không row, adapter snapshot dưới khóa + không open turn; nhưng P1/D-17 đã chốt worker không đọc checkpoint và cha không đọc checkpoint con. Vì vậy A **không được thực hiện nếu nhóm chưa duyệt đổi P1/D-17**; nếu nhóm muốn cân nhắc thì chứng minh atomicity, pagination và không N+1 quá mức. Không dùng child_notices giả hoặc audit suy đoán, không tạo row giả người bị tác động hoặc nới cap.
- **B — khuyến nghị giữ P1/D-17 hiện hành**: nhóm duyệt một marker chờ thủ công bền vững trong application DB (column hoặc record hẹp, chỉ ticket_id, wait reason, thời điểm/version, owner/SLA đã chốt). Không tạo S_* mới. Giữ marker đồng bộ commit node chờ, resume/close xóa hoặc kết thúc đúng phiên bản. SQL dùng trực tiếp; đổi schema/P7, migration/roll back và OpenAPI phải PR riêng. Chỉ đề xuất, không thực hiện.

Cả hai: parent vẫn tổng hợp **một tin mỗi lượt**, manual con được coi là “đã dừng chờ” khi có marker + không open turn, không phải terminal; sibling còn chạy chưa gửi; khi có notice sibling thì gửi 1 lần, không vòng rỗng; manual con hoàn tất thì wake parent, có cả replay worker và orphan check. API hiển thị “Chờ L1 xác minh/chủ quy định”, không processing giả; không lộ note/target cho requester. Dashboard phân biệt chờ vs terminal và AUTO thực vs có L1.

## 6. 202 và phục hồi event — đề xuất chặn mất thao tác

`api/risk_reviews.verify` hiện gửi `start_event`, 202 sau khi chuyển khóa cho task RAM; chưa có commit payload. `Runner.resume_locked` tạo turn rồi gửi Command vào graph; `turns` hiện không có payload/idempotency event, `side_effects.result_ref` là tham chiếu chống trùng ≤128 ký tự chứ không phải hàng đợi. Không nhét JSON vào audit/side_effects để lách schema.

**Mục tiêu:** 202 = sự kiện **đã được tiếp nhận bền vững**, chưa phải áp dụng/hoàn thành. UI giữ trạng thái đang xét, cho tải lại; lỗi trước commit không 202; sau commit có event_id/receipting theo contract nhóm. Không ký duyệt hoặc ghi đích từ API.

**Phương án:** ưu tiên nghiên cứu checkpointer/resume transaction hiện có với khả năng lưu event cùng phiên bản và khóa; chỉ chọn nếu chứng minh atomicity/replay. Nếu không, đề xuất nhóm duyệt inbox durable (có thể mở rộng turn record hoặc bảng nhỏ riêng trong P7; chưa được phép thêm). Các bước cần test:

1. Guard/auth/actor/claimed-version, expected state/node **và wait generation**, payload sanitized trong khóa ticket; cùng transaction bền vững ghi event ID và payload tối thiểu (binding IDs/version/hash, actor ref/session policy, expected node/generation, marker, accepted_at) + trạng thái. Unique idempotency key **và tối đa một pending event cho mỗi wait generation**, sự kiện mâu thuẫn khác ID cũng bị conflict. Exact duplicate cùng hash trả receipt cũ; cùng ID payload khác hoặc stale/late xử lý conflict, không replay mù.
2. Chỉ trả 202 sau commit. Consumer claim transactional/lease, re-check actor/permission/ticket/version/TTL dưới khóa trước áp. Timeout/mark_overdue/takeover phải phối hợp cùng lock/version/pending predicate, không chen vào sau commit receipt; chốt hạn được xét accepted_at hay applied_at (đề xuất xác nhận receipt trước hạn, nhưng quyền, TTL, policy/facts còn hợp lệ lúc áp, nếu không thì không thực thi). **Worker hiện dùng RefusingExecutor, không credentials ghi**: chỉ API process vốn có quyền B17 tiêu thụ event có thể dẫn đến execute (approval, resume có rule allow), worker chỉ đánh thức/điều phối/tiếp nhận ca không ghi theo contract, không cấp thêm credentials cho worker. Nếu API chết, API process tiếp theo phải phục hồi accepted event, không coi E7 do consumer sai là nghiệm thu thành công. Không dùng token thô, không thực thi trực tiếp từ inbox.
3. Chọn turn_id cố định theo event và checkpoint consumer marker; liên kết inbox/turn/checkpoint. Nếu không thể cùng transaction giữa app DB và LangGraph checkpoint, dùng protocol replay có deterministic event_id + turn_id, xác nhận apply marker ở checkpoint/side-effect ledger trước mark applied, crash giữa các commit vẫn nhận diện applied/đang làm. Không mở turn mới khi replay. B16/B17 idempotency và txlog hiện có giữ nguyên; không lặp bất kỳ ghi đích nào khi chưa chắc.
4. Sau applied/stale/rejected xác nhận kết quả hợp lệ và wake parent nếu cần; ghi audit tối thiểu; cleanup theo retention/lease/retry đã nhóm chốt. Hết lượt phục hồi dùng đường hiện có, không tự cấp quyền. 202 phía người dùng phải khác “đã xác minh thành công”.
5. D-92: lưu **mã pattern + nhóm** `raw_screen_hit` với initial accepted turn trước checkpoint đầu; reply event lưu marker `screen_hit`, parent `screen_hits` đúng con. Không lưu raw user text, không reconstruct từ chuỗi đã che, backend worker đọc lại marker khi recover. Nếu E0 reopen tạo ticket mới, đề xuất giữ marker hoặc yêu cầu quy trình override rõ được duyệt; không làm mất guard khi phục hồi.

Sự kiện khác (approve/deny, confirm/reply và parent) dùng cùng `start_event`: cần một cơ chế có test chung thay vì vá riêng verify. Không thêm bảng/state/exit code cho đến khi nhóm chốt phương án và privacy/retention.

## 7. Cổng nghiệm thu và kiểm chất lượng output

Tập C01–C20 trong R6 giữ nguyên, thêm evidence thật theo mô hình nguồn đã chốt *trước tiên dùng fake adapter có hợp đồng tương đương*, chạy ScriptedLLM và PG/Qdrant/mocks cô lập.

| Căn cứ/case | Kiểm bắt buộc khi mở runtime theo hợp đồng |
|---|---|
| C01–04 rule precedence, thiếu nguồn/đã bound | 0 gọi B14 khi rule quyết, deny không approval/L2; missing/expired/ngoài NOTE_LINK 0 gọi, không ghi |
| C05–09 | A đúng binding/Approval, B technical L2 do rule, C thiếu liên hệ → manual; 4/5 chỉ gợi ý, 3/2 hoặc đa số sai không quyết định. Không lấy luật demo làm luật thật |
| C10–14 | Giữ C10 gốc: 4 phiếu hợp lệ + 1 mẫu hết lượt bù, 6 attempts → INCOMPLETE, không gợi ý; ca bổ sung gọi bù thành công đủ 5 phiếu dù 6 attempts → advisory đúng. Invalid quote/fact/policy/JSON, missing versions, null/stale/late/duplicate, role/TTL đổi giữa các lượt; model/gateway lỗi không AUTO |
| C15–17 | UI hiển thị căn cứ thực đọc được; L1 không tự xác minh, binding sai/ID lạ/target không hợp lệ/permission revoke → fail closed; approval riêng, B17 preflight revalidate dù đã duyệt |
| C18 | Claim/verify race hai actor, expired/reclaim, no assignee, manual row/không row; parent 2 con manual+clarify, 1 notice, restart worker/PG, không processing vô hạn, không orphan/duplicate |
| C19 | Giữ kiểm C19 hiện tại: note/nguồn injection bị vote guard chặn (ca cũ có thể gọi 5 rồi INVALID_DATA); tiêu chí mới nếu source guard phát hiện trước thì đóng cổng 0 calls, cần nhóm duyệt. PII synthetic, raw-screen marker giữ khi crash trước checkpoint; API/LLM/trace không lộ text gốc hoặc bí mật |
| C20 | Ghi một lần, E7 khi mất kết quả ghi; không retry write nếu txlog chưa đối soát. Bắn mock đích, không hệ thống thật |
| Crash bổ sung | Fault trước/ sau durable acceptance, trước task, sau turn trước checkpoint, sau checkpoint trước ack/applied, worker kill/restart, lease hết, replay event đã áp, late event sai node; approve/reject tranh cùng điểm chờ, approve sát hạn vs timeout/overdue/takeover, API chết sau accepted approval rồi API khác tiêu thụ đúng quyền. Mỗi receipt có kết cục/audit đúng nghiệp vụ, không mất/nhân đôi, không ghi trước duyệt; E7 do chạy nhầm worker không phải đạt. |
| Output | Phase 1–2 đã có regression cho anchor, blank answer, B10 promise, B11 fallback, các biến thể ScriptedLLM. Giữ các test cũ + 67 ca matrix. Kiểm UI output/route/dữ kiện trước–sau, không chỉ mã JSON |

**Đánh giá model thật là bước riêng, chưa chạy:** xin 2–3 utterance lỗi nguyên văn (đã che) và expected route/nội dung nhóm thống nhất; đóng băng role, facts/KB/policy/prompt/model snapshot, cùng điều kiện mock đích. Chạy lặp trên ticket/session mới, tắt cache app/model khi có thể, kiểm trace B03/B10/B11/B14: intent/slot, evidence/citation IDs và ground truth, need/action, vote, route/E-code, output câu hỏi/đáp, thời gian/tokens. Đo đúng route và đúng căn cứ/nội dung theo người soát, tỷ lệ không nhất quán và nguyên nhân theo node; không lấy đồng thuận/temperature=0 làm bảo đảm. Eval/scenarios 106 ca chưa có expected_route; the100 có 100 nhãn theo policy cũ. **Giữ bộ khóa và scorer**, thêm test riêng qua nhóm duyệt; không dùng test để calibration/ngưỡng. Chỉ chạy live API khi có phê duyệt riêng về nguồn dữ kiện, budget và môi trường.

## 8. Kế hoạch chia phase sau khi nhóm duyệt

| Phase | Phạm vi file dự kiến (không phải lệnh sửa) | Phụ thuộc và điều kiện qua cổng |
|---|---|---|
| P0 — hợp đồng | Tài liệu D-104/R0, P1/P7/P10 và đặc tả B12/B14 | Chốt các câu hỏi A–H ở dưới, nguồn/owner/TTL/action binding, schema decision; không code nếu còn mâu thuẫn |
| P1 — adapter và gate | `graph/review_source.py`, `risk/review_models.py`, wiring, adapter chỉ đọc | Fake contract trước; source/flags/provenance/TTL/version/privacy, rule precedence và gate sai → 0 calls; không mở cờ ngoài dev/test |
| P2 — xác minh thật | `domain/risk_review.py`, `api/risk_reviews.py`, `db/risk_reviews.py`, `frontend/src/routes/l1/RiskReviews.tsx`, B12 resume/Action và B17 preflight | UI/route authorization, verified binding→backend fact, sai/unknown/stale fail closed, P1/P2/C15–C17; nếu cần schema/FACT_KEYS rõ PR duyệt riêng |
| P3 — manual/parent/SLA | `domain/children.py`, `db/{tickets,runtime,risk_reviews}.py`, `graph/runner.py`, `api/{tickets,events,risk_reviews}.py`, UI/metrics | Nhóm chọn A/B mục 5 và đường reassess/close manual, C18 PG E2E 2 con + restart/cảnh báo đúng chủ; không thông báo trùng, không coi chờ terminal |
| P4 — accepted event durable | `graph/{late_event,runner}.py`, `db/runtime.py`, `api/{tickets,risk_reviews,...}.py`, worker, D-92 guard/marker | Chốt thiết kế storage/transaction, crash/replay tests mục 6; policy privacy, migration nếu được phép; mock destination no duplicate |
| P5 — nghiệm thu đầu cuối | Test unit/integration/E2E, Chromium UI, docs demo và OpenAPI/schema sinh lại nếu cần | C01–C20 + regression/crash/race/late/stale; lint/types/arch; 10 ca demo, không claim production; đo live riêng chỉ khi phê duyệt |

Các phase có thể tách nhánh riêng và fresh Claude session sau khi phase trước qua cổng, Codex review độc lập. Không tự thêm bảng/mã thoát/trạng thái mới. Nếu phase cần thay hợp đồng chung, dừng và nhóm duyệt trước.

## 9. Câu hỏi nhóm cần trả lời (có thể trả lời ngay A–H)

| Mã | Đề xuất để nhóm chọn Có/Không và bổ sung |
|---|---|
| A | **Nguồn thật:** đồng ý backend read-only facts + note L1 đã xác thực + policy owner xác nhận cả Approval/L2, chỉ NOTE_LINK đủ điều kiện B14? Nếu có, ghi cụ thể kho/adapter nào đang tồn tại, người quản lý, nguồn nào không được dùng. |
| B | **Provenance và TTL:** đồng ý snapshot có revision/hash nội dung đã xem, time/expiry, scope quyền, source ID đầy đủ; UNKNOWN/expired không được xác minh? Chốt TTL, retention, mapping quyền đọc từng tài nguyên và supports_route fact, tách người lập note/verify nếu cần. |
| C | **Binding:** chọn C1 (L1 chọn khóa để backend reread, nêu truy vấn thật) hay C2 (L1 xác nhận relation từ nguồn độc lập với provenance riêng, schema/mapping được duyệt)? Chốt chỉ xác minh mục chưa bound và cách báo không xác minh được. Đồng ý cập nhật intended_action khi rerun; chưa AUTO sau L1 cho tới khi preflight tất cả fact đúng nguồn đạt. Sau đó nhóm chọn rule allow AUTO hay duyệt riêng. |
| D | **Owner/SLA:** đồng ý Trưởng IT điều phối với chủ quy định được chỉ định, manual còn chờ không tự chuyển L2/duyệt, 24h chỉ SLA demo đề xuất? Chốt chủ quy định, cảnh báo, reclaim khi lại quá hạn, event reassess khi nguồn mới (actor/version/số lần) và cách đóng hành chính không cấp quyền; mức SLA thực. |
| E | **Manual marker:** chọn B (giữ P1/D-17, marker DB hẹp cần duyệt P7/migration riêng) hay A (phải duyệt thay P1/D-17 worker/cha đọc checkpoint, test PG restart/hiệu năng)? |
| F | **Durable acceptance:** đồng ý 202 chỉ sau commit receipt; ưu tiên chứng minh checkpointer/turn có thể replay, nếu không mới phê duyệt mở rộng durable inbox/turn? Chốt một pending event/wait generation, timeout/overdue/takeover, accepted_at vs applied_at, quyền consumer API-only cho luồng có thể ghi, revoke actor, retention/idempotency; migration phê duyệt riêng. |
| G | **Guard:** đồng ý giữ D-92 marker mã/nhóm qua phục hồi, không lưu raw; E0 reopen giữ marker mặc định, nếu override cần quy trình có audit riêng? |
| H | **Nghiệm thu:** đồng ý test fake/PG/UI toàn C01–C20 trước, đánh giá model thật bằng case lỗi có ground truth riêng và budget/nguồn được phép; không đổi corpus khóa hay đo trên dữ liệu thật khi chưa duyệt? |

**Khuyến nghị:** trước mắt thống nhất A–D và G; chọn B ở E vì giữ P1/D-17, thiết kế marker/migration hẹp để nhóm duyệt, chưa triển khai. F chứng minh durable receipt và consumer đúng quyền, kho hiện có không đáp ứng thì xin duyệt migration hẹp. H cho phép kiểm mock trước. Sau khi chốt, mới triển khai theo từng phase; tuyệt đối không bật runtime M5 chỉ bằng thay flag.

**Rà soát độc lập:** phiên Claude Code Opus 5.6 High đọc-only đối chiếu source và đặc tả; bổ sung các điều kiện C1/C2, B17 facts nguồn mới, version/TTL ổn định, một pending event/generation và consumer đúng quyền, phương án marker không mâu thuẫn P1/D-17, cùng các ca nghiệm thu nêu trên. Không có source change từ phase thiết kế.

# Đồng bộ trạng thái nghiệp vụ giữa các màn hình

**Phạm vi:** ứng viên nhánh kiểm thử độc lập, sau phần xác nhận thao tác của người gửi. Đây là một lớp hiển thị/đọc dữ liệu, không thay đổi Policy Engine, các bước B1–B20, ngưỡng M5/RAG, quyền IT hoặc cơ chế ghi thật. Không có migration, trạng thái graph hay mã thoát mới. `ENABLE_REQUESTER_CHOICE=false` vẫn là mặc định; chỉ bật trong môi trường dev/test theo tài liệu phần xác nhận. Nhánh kiểm thử chưa phải quyết định hợp nhất của nhóm.

## Nguyên nhân và cách xử lý

| Vấn đề | Cách xử lý |
| --- | --- |
| B20 đã ghi `tickets.final_state` nhưng chưa lưu hội thoại, thông báo và kết thúc turn | `settled` của GET chi tiết chỉ true khi checkpoint đã dừng, turn đã kết thúc và không có turn con đang chạy. UI không mở thao tác cũ, giữ SSE/poll tới lúc kết quả được lưu. Stream không phát done chỉ dựa vào dòng DB. |
| Thanh Gần đây từ lần tải đầu, màu session cũ thắng server | Dùng projection của server; cập nhật khi tạo/đổi bước, quay lại tab hoặc có mạng, polling chậm trên màn hình đang hiện. Khóa cache theo người dùng, giữ cơ chế che thông tin/ẩn ticket. |
| B14 chờ xác minh dễ bị hiểu thành chờ phê duyệt | GET phản ánh checkpoint `risk_review_wait` bằng `waiting_for: risk_review` và nhãn riêng. Không có nút phê duyệt hoặc xác nhận của nhân viên trong trạng thái này. |
| Ticket lịch sử `S_ESCALATED` giữ nguyên sau khi L2/L3 đã xử lý | Hiển thị riêng ca IT chờ, đang xử lý, hoàn tất hoặc đã kết thúc xem xét theo bảng escalations. Giữ nguyên final_state, log và nghiệp vụ đóng ca. Ca từ chối/mở lại không biến thành thành công; cha nhiều ý không xanh khi có kết quả không thành công. |
| Đã hết 48h chờ người gửi xác nhận nhưng được gọi như người dùng đã xác nhận | Nhãn và ghi chú nêu đã tự đóng do hết thời gian xác nhận. Không đổi quy tắc 48h. |
| Thông báo B16 phê duyệt ngụ ý đang thực hiện | Lời nhắn mới chỉ xác nhận đã phê duyệt, nói hệ thống kiểm tra lại điều kiện trước khi thực hiện. Kết quả vẫn đọc từ yêu cầu. |

## Hợp đồng đọc bổ sung

- `GET /api/tickets/{id}`: thêm `settled` (boolean tùy chọn tương thích dữ liệu cũ) và `display_status` (projection nghiệp vụ). Quyền đọc cũ không thay đổi; `status`, `final_state`, `exit_code`, `close_reason` giữ nghĩa cũ. `waiting_for` vẫn lấy từ checkpoint; thêm giá trị chỉ đọc `risk_review`. Từng mục `children_progress` có thêm `display_status`, không thay đổi digest/điều kiện cho phép phản hồi.
- `GET /api/tickets`: hai trường tùy chọn trên từng mục. Chỉ danh sách giới hạn ticket gốc của người đang đăng nhập: một truy vấn danh sách và một truy vấn theo lô lấy trạng thái của những gốc đã được phép đọc cùng con trực tiếp cùng chủ. Không đọc checkpoint từng ticket, không trả dossier/note/actor/secret. Danh sách không tự suy ra quyền thao tác. UI cũ bỏ qua trường bổ sung; UI mới có fallback hữu hạn cho thân cũ.
- Nhãn hiển thị được gom trong `domain/ticket_display.py` và `frontend/.../employee/status.ts`. Chỉ dữ kiện xác thực từ DB/checkpoint quyết định nhãn; không gọi LLM.
- Nếu phần đọc chi tiết IT bị lỗi tạm thời, vẫn trả projection giai đoạn/kết quả đã lưu, `handling=null` chứ không dựng lời nhắn IT. Ca có hàng xử lý mở tiếp tục cập nhật theo nhịp chậm; nếu chưa có hàng xử lý, projection null, không nói IT đang chờ, chỉ thử lại nhanh trong hai phút đầu. Kết quả đã đóng không tạo yêu cầu xử lý lại.
- Đọc hội thoại, danh sách và phiếu duyệt có dấu chặn theo khóa dữ liệu/người dùng sau lỗi quyền/xóa dứt khoát (phiếu duyệt cả khi hash đã đổi). Lỗi mạng hoặc 5xx tiếp theo không mở lại dữ liệu/nút thao tác đã bị chặn, kể cả khi đổi màn hình rồi quay lại. Chỉ GET hợp lệ mới thay dữ liệu và bỏ dấu chặn; đăng xuất dọn cache.
- SSE và GET chi tiết có nghĩa mạnh hơn danh sách (kiểm checkpoint thực tế), còn danh sách sử dụng hàng turn đang mở; không mở quyền thực hiện dựa trên nhãn.

## Cách kiểm thử

- `backend/tests/unit/test_ticket_business_sync.py`, `test_sse_events.py`: giữ B20 lại giữa ghi dòng cuối và lưu thông báo; khẳng định list/detail chưa settled, SSE không kết thúc; sau giải phóng, kết quả đúng, có đúng một ca và không gọi executor. Kiểm B14, 48h auto-close, IT nhận/đóng, lỗi đọc handling, nhóm nhiều ý, truy vấn batch và quyền chủ.
- `backend/tests/integration/test_tickets_http_pg.py`: vòng đời thật trên PostgreSQL kiểm thử biệt lập, qua HTTP; list/detail đồng nhất từ IT waiting -> processing -> completed. Không sử dụng cơ sở dữ liệu của nhóm.
- `frontend/src/components/Sidebar.recent.test.tsx`, `routes/employee/{ChatPage,status}.test.*`: quay lại tab, màu server thắng session, giữ cập nhật khi B20 đang lưu và chỉ hiển thị một khối kết quả cuối.
- Các cổng đọc quyền/dữ liệu đã che, checkpoint, SSE, cảnh báo và kiểm thử hồi quy toàn repo vẫn phải chạy.

## Hạn chế / việc chốt cùng nhóm

Đây là hợp đồng đọc bổ sung cần nhóm đồng ý trước khi merge, không thay đổi nguồn thẩm quyền. Lỗi B20 vĩnh viễn sau khi ghi dòng cuối có thể giữ chi tiết ở chưa settled cho tới khi cơ chế khôi phục xử lý; không tự nhận đã hoàn tất. SSE của cha kết thúc theo checkpoint cha, còn GET giữ cập nhật nếu turn con vẫn mở. Chưa đo EXPLAIN tại quy mô dữ liệu sản xuất. Dashboard quản trị vẫn là snapshot theo thiết kế, danh sách cá nhân vẫn giới hạn 20 gần nhất (tối đa 50 theo API). Chưa thêm cơ chế đồng bộ trạng thái đã đọc chuông giữa các tab hay loại thông báo mới; các thông báo lịch sử không được sửa hồi tố. Trạng thái hiển thị không chứng minh hệ IT sản xuất đã thực hiện thao tác: các hành động trong demo vẫn qua mock và không gọi hệ thống người dùng thật. Các vấn đề ngoài phạm vi về nguồn/ủy quyền M5 thực tế (R-D) không được coi là đã giải quyết.

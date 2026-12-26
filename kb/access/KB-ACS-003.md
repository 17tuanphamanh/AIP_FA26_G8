---
doc_id: KB-ACS-003
version: 3
request_type: access
doc_type: policy
owner: it_mgr01
updated_at: 2026-12-26
sensitivity: internal
enabled: true
title: "Quyền truy cập có thời hạn và gia hạn quyền"
distractor: false
tags: [access, quyền có thời hạn, gia hạn quyền, thư mục]
---

## Cấp quyền mới, gia hạn quyền cũ và xem quyền hiện có

Xem quyền hiện có của chính mình không cần phê duyệt. Cấp quyền mới (kể cả chỉ quyền đọc read) không được hệ thống tự thực hiện: yêu cầu được chuyển cho người duyệt hoặc IT xem xét. Quyền mới vào thư mục có mức độ nhạy high, quyền toàn quyền hoặc quyền mới vào thư mục thuộc phòng ban khác luôn cần phê duyệt. Quyền mới vào thư mục high cần phê duyệt kể cả khi nhân viên cùng phòng ban sở hữu thư mục.

Gia hạn quyền truy cập đã có khác với cấp quyền mới. Tài khoản bị vô hiệu hóa vì lý do bảo mật không được cấp mới hoặc gia hạn quyền.

## Xác định đúng tài nguyên, phòng ban và mức độ nhạy

Các thư mục hiện có và thông tin tương ứng:

- engineering/specs thuộc Engineering, độ nhạy medium.
- finance/Q3 thuộc Finance, độ nhạy high.
- finance/public-reports thuộc Finance, độ nhạy low.
- hr/salaries thuộc HR, độ nhạy high.
- shared/templates thuộc IT, độ nhạy low.

Phòng ban sở hữu và mức độ nhạy là hai thông tin riêng; xác định cùng phòng ban theo phòng ban của người dùng và tài nguyên thực tế. Ghi đúng thư mục, không dùng tài nguyên khác để thay thế. Nếu chưa biết tài nguyên, liên hệ IT để kiểm tra.

## Khi nào quyền được gia hạn tự động và khi nào cần người duyệt

Gia hạn quyền cũ chỉ được hệ thống tự xử lý khi đồng thời đủ các điều kiện:

- Người dùng gia hạn cho chính mình, không làm thay người khác.
- Đã từng có quyền trên đúng thư mục (còn hạn hoặc đã hết hạn), mức quyền hiện có là read hoặc write; quyền toàn quyền không tự gia hạn.
- Thư mục thuộc phòng ban của chính người dùng và có mức độ nhạy low hoặc medium.
- Tài khoản đang hoạt động hoặc đang thử việc.
- Thời hạn gia hạn không quá 90 ngày.

Gia hạn thư mục thuộc phòng ban khác luôn cần người duyệt. Tài khoản bị vô hiệu hóa vì bảo mật không được gia hạn quyền. Thư mục high không tự gia hạn. Trường hợp khác không đủ điều kiện tự động được chuyển cho người duyệt hoặc IT xem xét, không tự thực hiện.

## Quyền truy cập có thời hạn và gia hạn quyền đã hết hạn

Mỗi yêu cầu quyền truy cập phải ghi rõ số ngày cần sử dụng quyền. Quyền có thời hạn tự hết hiệu lực vào ngày hết hạn. Một số quyền cũ không ghi thời hạn; nghĩa là "Không thời hạn", không phải thiếu dữ liệu, chưa thiết lập hoặc quyền đã hết hạn.

Người dùng nên gửi yêu cầu gia hạn cho đúng tài nguyên trước ngày hết hạn để không gián đoạn công việc. Nếu quyền đã hết hạn, vẫn có thể gửi yêu cầu gia hạn thư mục mà trước đây mình đã có quyền; không mặc định được gia hạn tự động.

## Gửi yêu cầu, phê duyệt và hỗ trợ

Nêu đúng tài nguyên, nhu cầu tiếp tục sử dụng và số ngày cần gia hạn. Không cung cấp thông tin bí mật trong yêu cầu. Nếu chưa xác định được tài nguyên, thời hạn hoặc cách gia hạn phù hợp, liên hệ IT (máy lẻ 1234).

Người duyệt có 30 phút để phản hồi; quá hạn, yêu cầu được chuyển cho kỹ thuật viên IT xử lý tiếp, không tự thực hiện. Không tạo nhiều yêu cầu gia hạn giống nhau khi yêu cầu trước đang được xử lý.

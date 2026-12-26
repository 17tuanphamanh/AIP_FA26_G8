# Tài liệu AITHA · Documentation

Cập nhật / Updated: 26/12/2026. Chọn lối đọc theo nhu cầu. *Pick the path that fits you; most documents are in Vietnamese.*

## Giảng viên, hội đồng · Professors

1. [Kiến trúc gọn](kien-truc.md): xem sơ đồ và đặc tả. *Architecture and specifications.*
2. [Demo 10 ca (PDF)](anh-demo/AITHA-anh-chup-demo-10-ca.pdf): giao diện bản nộp. *The submitted build, in screenshots.*
3. [Bản nộp và bản đo](PHAT-TRIEN.md#bản-nộp-và-bản-đo): số liệu đo trên bản nào, tính lại ra sao. *Which build each figure comes from.*
4. [Quyết định thiết kế](spec/build/decisions.md): các quyết định D-xx và lý do. *Design decisions.*
5. [Demo M5 trên nhánh thử nghiệm](spec/build/M5-defense-demo-20261226.md): kiểm chứng luồng, không phải số đo model. *Scripted branch-only demo.*

## Nhà tuyển dụng · Recruiters

1. [README tiếng Việt](../README.md) · [English README](../README.en.md): bài toán, cách hoạt động, kết quả, giới hạn. *Problem, approach, results, limits.*
2. [Kiến trúc một trang](kien-truc/kien-truc-gon.svg). *One-page architecture (historical).*
3. [Demo 10 ca (PDF)](anh-demo/AITHA-anh-chup-demo-10-ca.pdf). *Ten demo cases.*

## Người phát triển · Developers

1. [Hướng dẫn chạy](HUONG-DAN-CHAY.md): dựng hệ thống từ đầu. *Setup from scratch.*
2. [Hướng dẫn phát triển](PHAT-TRIEN.md): môi trường, test, quy ước. *Dev environment, tests, conventions.*
3. [Kiến trúc](kien-truc.md): đặc tả hiện hành và sơ đồ lịch sử. *Current specs and historical diagrams.*
4. [Demo kiểm thử M5](spec/build/M5-defense-demo-20261226.md): nhánh riêng, dùng fixture. *Branch-only scripted demo.*
5. [M5 rework, R0–R6](spec/build/M5-rework-R0-20261225.md): chỉ áp dụng cho nhánh `m5-rework-20261224`. *Branch-only proposal.*

## Trạng thái các bản · Version status

| Bản / Version | Trạng thái | Status |
| --- | --- | --- |
| `v1.0-freeze` | Bản đo. Nguồn của số liệu RQ | Measured build, source of the RQ figures |
| `v1.2-nop-1511` | Bản nộp 15/11/2026. PDF, GIF của bản nộp; sơ đồ minh họa lịch sử | Submitted build; the PDF and GIFs show it; diagrams are historical |
| `main` | Bản nộp cộng thay đổi sau hạn, có đổi code chạy (D-98 đến D-103, sửa lý do trên phiếu duyệt). Chưa đo lại | Later runtime changes; not re-measured |
| `m5-rework-20261224` | Đề xuất D-104. Chưa gộp, chưa triển khai, còn mục R-D chờ nhóm | Proposal; not merged or deployed, item R-D open |

## Quyền truy cập · Access

Repo riêng tư. Người chấm được mời làm collaborator theo [mục 2 của hướng dẫn chạy](HUONG-DAN-CHAY.md#2-lấy-mã-nguồn-và-quyền-truy-cập-repo).
File `.env` và model của nhóm được gửi riêng, không nằm trong repo. Đừng đưa key hay thông tin cá nhân vào issue hoặc tài liệu.

*The repository is private and reviewers are invited as collaborators. The `.env` file and team models are shared separately.
Please keep keys and personal data out of issues and documents.*

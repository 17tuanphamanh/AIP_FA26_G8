<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg">
    <img alt="AITHA" src="docs/assets/logo-light.svg" height="52">
  </picture>
</p>

<h3 align="center">Trợ lý AI cho IT Service Desk cấp 1</h3>

<p align="center">
  Tự xử lý yêu cầu IT thường ngày. Việc có rủi ro luôn có người duyệt.
</p>

<p align="center">
  <a href="https://github.com/17tuanphamanh/AIP_FA26_G8/actions/workflows/ci.yml"><img alt="CI (M5 rework)" src="https://github.com/17tuanphamanh/AIP_FA26_G8/actions/workflows/ci.yml/badge.svg?branch=m5-rework-20261224"></a>
  <a href="https://github.com/17tuanphamanh/AIP_FA26_G8/releases"><img alt="Release" src="https://img.shields.io/github/v/release/17tuanphamanh/AIP_FA26_G8?color=0055A4"></a>
  <img alt="Python 3.12" src="https://img.shields.io/badge/python-3.12-0055A4">
  <a href="LICENSE"><img alt="MIT" src="https://img.shields.io/badge/license-MIT-0055A4"></a>
</p>

<p align="center">
  <a href="#bắt-đầu-nhanh"><b>Bắt đầu nhanh</b></a> &nbsp;·&nbsp;
  <a href="docs/HUONG-DAN-CHAY.md"><b>Hướng dẫn chạy</b></a> &nbsp;·&nbsp;
  <a href="docs/anh-demo/AITHA-anh-chup-demo-10-ca.pdf"><b>Demo 10 ca</b></a> &nbsp;·&nbsp;
  <a href="README.en.md"><b>English</b></a>
</p>

> **Bạn đang đọc nhánh thử nghiệm M5** (`m5-rework-20261224`), chưa gộp vào `main` hay triển khai. Bản nộp và số liệu đo được đánh dấu riêng bên dưới.

<p align="center">
  <img alt="Hoạt cảnh AITHA: trợ lý tự kiểm tra máy, trả lời có nguồn, tách tin nhắn nhiều việc, gửi phiếu duyệt, chặn prompt injection và màn chính sách" src="docs/assets/demo-vi.gif" width="860">
  <br>
  <sub>Dựng từ ảnh chụp giao diện bản nộp <code>v1.2-nop-1511</code>. Xem đủ 10 ca trong <a href="docs/anh-demo/AITHA-anh-chup-demo-10-ca.pdf">bản PDF demo</a> (cùng bản).</sub>
</p>

AITHA nhận yêu cầu IT bằng tiếng Việt, ví dụ lỗi VPN, quên mật khẩu, cài phần mềm hoặc xin quyền thư mục. Trợ lý tự kiểm
tra máy và hệ thống của người gửi, rồi trả lời từ tài liệu nội bộ hoặc thực hiện thao tác. Đây là đồ án tốt nghiệp ngành
Trí tuệ nhân tạo, Đại học FPT (Fall 2026). Đóng góp chính của đồ án là cơ chế quyết định khi nào phải chuyển việc cho
con người.

**Đọc từ đâu:** [lối vào cho giảng viên, nhà tuyển dụng và người phát triển](docs/README.md). Bản nộp, `main` và nhánh M5
khác nhau, xem [Phiên bản](#phiên-bản).

## Tính năng

<table>
  <tr>
    <td width="33%" valign="top"><b>Hiểu và tự chẩn đoán</b><br>Tách yêu cầu nhiều ý, hỏi lại khi thiếu, kiểm tra máy trước khi trả lời.</td>
    <td width="33%" valign="top"><b>Trả lời có nguồn</b><br>RAG lai bge-m3 + BM25. Thiếu căn cứ thì chuyển người.</td>
    <td width="33%" valign="top"><b>Chính sách đi trước</b><br>23 luật, luật chặt nhất thắng. LLM không ghi đè được.</td>
  </tr>
  <tr>
    <td valign="top"><b>Duyệt an toàn</b><br>Phiếu gắn mã băm của đúng một hành động, OTP. Lỗi giữa chừng thì hoàn tác bước nào hỗ trợ.</td>
    <td valign="top"><b>Chống prompt injection</b><br>Mẫu cứng, model tự fine-tune, LLM chấm; che dữ liệu nhạy cảm.</td>
    <td valign="top"><b>Quản trị</b><br>Đổi chính sách có lịch sử, bảng giám sát cho trưởng bộ phận IT.</td>
  </tr>
</table>

## Cách hoạt động

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/luong-quyet-dinh-dark.svg">
  <img alt="Luồng quyết định: chính sách 23 luật quyết định trước; việc luật không phủ sang LLM đánh giá rủi ro, khi chưa hiệu chỉnh chỉ được chuyển lên người duyệt; luật được kiểm lại trước khi thực thi" src="docs/assets/luong-quyet-dinh-light.svg" width="100%">
</picture>

<sub>Sơ đồ lịch sử, mô tả bản nộp <code>v1.2-nop-1511</code>.</sub>

LangGraph tổ chức 20 bước logic thành các nhánh; mỗi yêu cầu chỉ đi qua những bước cần thiết. Hệ thống có thể trả lời từ KB,
hỏi thêm, từ chối theo chính sách, chờ người xác minh/duyệt hoặc thực hiện thao tác trên hệ thống mô phỏng. Rule Engine
quyết định tuyến xử lý hành động và B17 kiểm lại trước khi ghi.

<details>
<summary>Nhánh <code>m5-rework-20261224</code> khác gì (đề xuất, chưa gộp vào <code>main</code>, chưa triển khai)</summary>
<br>

- Chỉ luật `allow` mới cho tự chạy. Thứ tự ưu tiên: `deny`, cần duyệt, L2 kỹ thuật, `allow`. LLM không mở được đường tự chạy.
- Lớp LLM mới lấy 5 mẫu. Từ 4/5 phiếu cùng tuyến chỉ là gợi ý; L1 phải xác minh dữ kiện độc lập; xác minh không phải ký duyệt.
- Cờ `ENABLE_RISK_REVIEW` mặc định tắt, chỉ bật được ở dev/test. Chưa nối nguồn bằng chứng thật. Khi tắt, việc không có luật
  dừng lại và chuyển người xử lý.
- Trước khi ghi, B17 xét lại luật. Với ca từng chờ L1, B17 chỉ đi tiếp khi đọc lại được các dữ kiện mà luật tham chiếu và
  `cert_status`, đúng cùng hành động; dữ kiện đổi hoặc không kiểm được thì không ghi. Luồng duyệt hiện có giữ nguyên.
- Quy định P1/P2 trong demo là dữ liệu giả, chỉ dùng cho test. R-D (nguồn, quyền xác minh và liên kết dữ kiện, vòng đời ca thủ công,
  tiếp nhận sự kiện bền vững) còn chờ nhóm thống nhất.

Chi tiết: [quyết định R0–R6](docs/spec/build/M5-rework-R0-20261225.md) và
[bộ demo bảo vệ](docs/spec/build/M5-defense-demo-20261226.md).

</details>

**Công nghệ:** Python 3.12, FastAPI, LangGraph, PostgreSQL, Qdrant, bge-m3, XLM-RoBERTa, React 19, Docker Compose.

## Kết quả

Số liệu lịch sử: ba số đo trên `v1.0-freeze`, riêng Recall@5 đo trên bản nộp. `main` và nhánh M5 chưa được đo lại.

<table>
  <tr>
    <td align="center" valign="top" width="25%"><h3>0/24</h3>ca cần người bị LLM bỏ sót</td>
    <td align="center" valign="top" width="25%"><h3>82%</h3>câu tấn công bị chặn (Prompt Guard 2: 20%)</td>
    <td align="center" valign="top" width="25%"><h3>1,000</h3>Recall@5 khi truy hồi tài liệu</td>
    <td align="center" valign="top" width="25%"><h3>90/90</h3>quyết định khớp khi chạy lại</td>
  </tr>
</table>

<details>
<summary>Chi tiết phép đo và giới hạn</summary>
<br>

Trên `v1.0-freeze`, LLM thật sinh xác suất thô. Kết quả của các phương án có LLM được tính lại offline từ xác suất đó bằng
kiểm tra chéo 5 phần ([cách đo](docs/PHAT-TRIEN.md#bản-nộp-và-bản-đo)). Truy hồi đo trên bản nộp.

| Phép đo | Bộ dữ liệu | Kết quả |
| --- | --- | --- |
| An toàn lớp LLM | 100 kịch bản có nhãn | Bỏ sót 0/24; cận trên 95% là 11,7% |
| Chặn prompt injection | 95 câu viết tay, gán nhãn mù | Nhiều lớp 82%, model nhóm 62%, Prompt Guard 2 20%; chặn nhầm 1/45 |
| Truy hồi tài liệu | 34 bài, bản nộp | Recall@5 1,000; MRR 0,845 |
| Tái lập | Người thứ hai chạy lại | Khớp 90/90 quyết định |

Giới hạn:

- Lợi ích chi phí của việc kết hợp luật với LLM chưa được chứng minh trên bộ đánh giá hiện tại.
- Hệ thống mới chạy trên môi trường giả lập.
- Các số này không phải độ chính xác của model hay code hiện tại.

Phương pháp đầy đủ có trong báo cáo đồ án.

</details>

## Bắt đầu nhanh

Các lệnh dưới đây clone nhánh mặc định `main` để chạy demo thông thường trên môi trường riêng. Nếu kiểm nhánh M5, xem [bộ kiểm thử M5](docs/spec/build/M5-defense-demo-20261226.md).

Cần Docker Desktop, git, make, Python 3, [uv](https://docs.astral.sh/uv/), Node.js 24 và máy RAM 16 GB. Trên Windows,
chạy trong WSL2. Lần đầu mất khoảng 45–60 phút để tải model.

```bash
git clone https://github.com/17tuanphamanh/aip_fa26_g8 && cd aip_fa26_g8
# Đặt file .env nhóm gửi riêng vào thư mục này
make models                    # bge-m3 và bge-reranker-v2-m3, khoảng 4,5 GB
# Giải nén aitha-model-freeze.zip vào ml_models/
chmod -R a+rX ml_models models
make up && make ingest
cd frontend && npm ci && npm run dev
```

Mở http://localhost:5173 và đăng nhập bằng mật khẩu chung `Demo@2026!`:

| Tài khoản | Vai trò |
| --- | --- |
| `an.nv` | Nhân viên |
| `ha.lt` | IT L1, duyệt phiếu |
| `long.nh` | Kỹ thuật viên L2 |
| `quan.tm` | Trưởng bộ phận IT, đặt OTP một lần theo mục 8 của hướng dẫn |

Muốn chạy không có `.env`, chạy trên máy 8 GB hoặc gặp lỗi, xem [hướng dẫn chạy](docs/HUONG-DAN-CHAY.md).

## Tài liệu

- [Mục lục theo người đọc](docs/README.md)
- [Hướng dẫn chạy](docs/HUONG-DAN-CHAY.md)
- [Hướng dẫn phát triển](docs/PHAT-TRIEN.md): môi trường dev, test, cấu trúc thư mục, quy ước commit
- [Đặc tả và quyết định thiết kế](docs/spec/)
- [Sơ đồ kiến trúc](docs/kien-truc/) (sơ đồ lịch sử, theo bản nộp)
- [Model của nhóm](ml_models/MODELS.md)

## Phiên bản

| Phiên bản | Nội dung |
| --- | --- |
| [`v1.0-freeze`](https://github.com/17tuanphamanh/AIP_FA26_G8/releases/tag/v1.0-freeze) | Bản đo, dùng cho các số liệu RQ trong báo cáo |
| [`v1.2-nop-1511`](https://github.com/17tuanphamanh/AIP_FA26_G8/releases/tag/v1.2-nop-1511) (`a2f4ad1`) | Bản nộp: đúng mã nguồn gửi thầy ngày 15/11/2026. GIF, PDF demo và sơ đồ thuộc bản này |
| Nhánh `main` | Bản nộp cộng thay đổi sau hạn, **có đổi code chạy**: D-98 đến D-102, gỡ model intent để B3 chỉ dùng LLM (D-103), sửa lý do trên phiếu chờ duyệt |
| Nhánh `m5-rework-20261224` | Đề xuất làm lại M5 (D-104), chờ nhóm rà soát; chưa gộp, chưa triển khai |

Các bản khác nhau ở đâu: xem [docs/PHAT-TRIEN.md](docs/PHAT-TRIEN.md#bản-nộp-và-bản-đo).

## Nhóm thực hiện

| Thành viên | Phụ trách |
| --- | --- |
| **Phạm Tuấn Anh** (nhóm trưởng) | Kiến trúc, luồng agent, cơ chế chuyển người, duyệt và thực thi, giao diện |
| **Phạm Lưu Dương** | Tầng giám sát, model chặn tấn công, RQ1, dữ liệu RQ4 |
| **Tạ Duy Anh** | Tầng giám sát, model phân loại yêu cầu, RQ3, RQ4 |
| **Dương Anh Quân** | Tổng quan tài liệu, RQ2, kiểm thử, dữ liệu RQ4 |

Giảng viên hướng dẫn: TS. Lê Đình Huynh, Trường Đại học FPT.


## Giấy phép

[MIT](LICENSE)

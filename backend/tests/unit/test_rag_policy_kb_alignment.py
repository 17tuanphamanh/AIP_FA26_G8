"""Kiểm tra quy định đầy đủ nằm trong khối truy hồi, không chỉ có tài liệu đúng.

Giữ giới hạn chunk và cửa sổ liền kề hiện có. Không chạy LLM hoặc gọi hệ thống ngoài.
"""
from pathlib import Path

import pytest
from app.core.clock import SystemClock
from app.rag.ingest.chunker import chunk_doc
from app.rag.ingest.loader import load_kb
from app.rag.models import Chunk, Doc
from app.rag.token_counter import LocalTokenizerCounter
from tests.fakes.tokenizer import require_bge_tokenizer

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="module")
def docs() -> dict[str, Doc]:
    documents, issues = load_kb(ROOT / "kb", SystemClock())
    assert not issues
    return {d.fm.doc_id: d for d in documents}


async def _chunks(docs: dict[str, Doc], doc_id: str) -> list[Chunk]:
    return await chunk_doc(docs[doc_id], LocalTokenizerCounter(require_bge_tokenizer()))


@pytest.mark.tokenizer_real
@pytest.mark.asyncio
async def test_access_policy_resource_map_adjacent_to_both_decisions(docs: dict[str, Doc]) -> None:
    chunks = await _chunks(docs, "KB-ACS-003")
    grant = next(c for c in chunks if c.heading_path.startswith("Cấp quyền mới"))
    resource = next(c for c in chunks if c.heading_path.startswith("Xác định đúng tài nguyên"))
    extend = next(c for c in chunks if c.heading_path.startswith("Khi nào quyền được gia hạn tự động"))
    # Neighbor=1: a rule anchor sees the exact resource facts, and a resource anchor sees both full rules.
    assert resource.seq - grant.seq == extend.seq - resource.seq == 1
    assert "hr/salaries thuộc HR, độ nhạy high" in resource.content
    assert "engineering/specs thuộc Engineering, độ nhạy medium" in resource.content
    assert "kể cả khi nhân viên cùng phòng ban" in grant.content
    assert "không được hệ thống tự thực hiện" in grant.content
    for fact in (
        "chính mình", "không làm thay người khác", "đúng thư mục", "read hoặc write", "phòng ban của chính",
        "low hoặc medium", "đang hoạt động hoặc đang thử việc", "không quá 90 ngày", "vô hiệu hóa vì bảo mật",
    ):
        assert fact in extend.content
    assert "không tự thực hiện" in extend.content
    assert all(c.content_tokens <= 380 and c.text_tokens <= 480 for c in chunks)


@pytest.mark.tokenizer_real
@pytest.mark.asyncio
@pytest.mark.parametrize("doc_id", ["KB-SW-001", "KB-SW-002", "KB-SW-003", "KB-SW-004"])
async def test_install_all_preconditions_and_denial_co_located(docs: dict[str, Doc], doc_id: str) -> None:
    chunks = await _chunks(docs, doc_id)
    rule = next(c for c in chunks if "Chỉ tự cài khi đồng thời đủ các điều kiện" in c.content)
    for fact in (
        "có trong danh mục", "miễn phí", "không bị cấm", "không được đánh dấu cần phê duyệt",
        "máy đã đăng ký của chính người dùng", "không cần quyền quản trị máy",
        "Phần mềm bị cấm không được cài", "thiết bị chưa đăng ký", "đánh dấu phải duyệt",
    ):
        assert fact in rule.content
    assert rule.content_tokens <= 380


@pytest.mark.tokenizer_real
@pytest.mark.asyncio
async def test_vpn_auto_preconditions_co_located(docs: dict[str, Doc]) -> None:
    chunks = await _chunks(docs, "KB-VPN-004")
    rule = next(c for c in chunks if c.heading_path.startswith("Khi nào yêu cầu được xử lý tự động"))
    for fact in ("30 ngày", "hết hạn cần cấp lại", "đã đăng ký của chính bạn", "đã qua thử việc",
                 "08:00–18:00", "thiết bị người khác không được xử lý tự động", "chưa qua thử việc"):
        assert fact in rule.content


@pytest.mark.tokenizer_real
@pytest.mark.asyncio
async def test_critical_safety_steps_fit_b10_three_steps(docs: dict[str, Doc]) -> None:
    ram = next(c for c in await _chunks(docs, "KB-GEN-001") if "Chỉ bấm \"End task\"" in c.content)
    assert ram.content.index("Lưu tài liệu") < ram.content.index("Chỉ bấm \"End task\"")
    assert "không tắt mục Windows hoặc hệ thống không rõ" in ram.content
    step2 = next(line for line in ram.content.splitlines() if line.startswith("2. Mở Task Manager"))
    assert "lưu tài liệu đang làm dở" in step2 and step2.index("lưu tài liệu") < step2.index("End task")
    assert "3. Nếu chưa ổn, khởi động lại máy" in ram.content
    battery = next(c for c in await _chunks(docs, "KB-GEN-015") if "không ấn vào chỗ phồng" in c.content)
    assert "không tiếp tục sạc hoặc sử dụng" in battery.content
    assert "không tự tháo pin" in battery.content and "3. Báo ngay bộ phận IT" in battery.content

@pytest.mark.tokenizer_real
@pytest.mark.asyncio
async def test_account_other_route_co_located(docs: dict[str, Doc]) -> None:
    chunks = await _chunks(docs, "KB-ACC-001")
    rule = next(c for c in chunks if "Yêu cầu đặt lại mật khẩu cho đồng nghiệp hoặc người khác" in c.content)
    assert "không được tự xử lý; cần chuyển người duyệt hoặc IT xem xét" in rule.content
    assert "tài khoản của chính người dùng" in rule.content
    assert "trạng thái đang hoạt động hoặc thử việc" in rule.content
    assert "không gửi mật khẩu hoặc mã bí mật qua chat" in rule.content


@pytest.mark.tokenizer_real
@pytest.mark.asyncio
async def test_account_sync_concept_co_located(docs: dict[str, Doc]) -> None:
    chunks = await _chunks(docs, "KB-ACC-004")
    concept = next(c for c in chunks if "Windows dùng tài khoản AD của công ty để đăng nhập" in c.content)
    assert "không nên mặc định thông tin đăng nhập Windows/AD cũng thay đổi" in concept.content
    assert "không xác nhận cơ chế đồng bộ cụ thể" in concept.content
    assert "cung cấp nội dung thông báo lỗi" in concept.content
    assert "Outlook" in concept.content
    assert "hệ thống đang gặp vấn đề là Windows/AD" in concept.content
    assert "chưa xác định nguyên nhân" in concept.content


@pytest.mark.tokenizer_real
@pytest.mark.asyncio
async def test_system_process_safe_steps_co_located(docs: dict[str, Doc]) -> None:
    chunks = await _chunks(docs, "KB-GEN-001")
    system_process = next(c for c in chunks if "Windows Explorer" in c.content and "Task Manager" in c.content)
    for fact in ("không dừng tiến trình đó", "Lưu tài liệu đang làm dở", "Word, Excel",
                 "nếu máy còn phản hồi", "không dừng tiến trình hệ thống hoặc tiến trình không rõ"):
        assert fact in system_process.content

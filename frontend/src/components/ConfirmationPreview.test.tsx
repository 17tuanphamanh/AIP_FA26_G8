import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { ConfirmationPreview } from "./ConfirmationPreview.tsx";

afterEach(cleanup);
const header = "Xác nhận trước khi thực hiện";
const next = "Sau xác nhận, hệ thống mới kiểm tra lại điều kiện thực hiện.";
const itNext = "Sau xác nhận, hệ thống còn phải xin IT duyệt; chưa tự thực hiện.";
const caution = "Chưa có thao tác nào được thực hiện. Nếu thông tin không đúng, hãy hủy và tạo yêu cầu mới.";
const legacy = "Chưa có thao tác nào được thực hiện. Bạn kiểm tra lại nội dung trên nhé.";
const lead = (statement: string, route = next) => `${header}\n${statement}\nNgười yêu cầu: nv001. ${route}\n${caution}`;

const examples: [string, string[], string?][] = [
  ["Đặt lại mật khẩu tài khoản đăng nhập (AD) của nv001. Thông tin đăng nhập cũ có thể không còn hiệu lực.", ["Đặt lại mật khẩu", "nv001", "đăng nhập (AD)", "Thông tin đăng nhập cũ có thể không còn hiệu lực."]],
  ["Mở khóa tài khoản email của nv002.", ["Mở khóa tài khoản", "nv002", "email"]],
  ["Cài Visual Studio Code (vscode) trên máy LAP-0417, người sử dụng nv002.", ["Cài phần mềm", "Visual Studio Code (vscode)", "LAP-0417", "nv002"]],
  ["Gia hạn chứng chỉ VPN cho máy LAP-0342, người sử dụng nv001.", ["Gia hạn chứng chỉ VPN", "LAP-0342", "nv001"]],
  ["Cấp lại quyền truy cập VPN cho máy LAP-0342, người sử dụng nv001.", ["Cấp lại quyền truy cập VPN", "LAP-0342", "nv001"]],
  ["Cấp quyền full trong 30 ngày cho nv001 tại thư mục finance/public-reports.", ["Cấp quyền", "Toàn quyền (full)", "30 ngày", "finance/public-reports", "nv001"], itNext],
  ["Gia hạn quyền read hiện có thêm 91 ngày cho nv001 tại thư mục finance/Q3.", ["Gia hạn quyền hiện có", "Chỉ đọc (read)", "Thêm 91 ngày", "finance/Q3", "nv001"], itNext],
  ["Gia hạn quyền hiện có thêm 30 ngày cho nv001 tại thư mục finance/Q3.", ["Gia hạn quyền hiện có", "Thêm 30 ngày", "finance/Q3", "nv001"]],
];

describe("Code-owned confirmation preview", () => {
  it.each(examples)("cấu trúc: %s", (sentence, expected, route) => {
    const source = lead(sentence, route);
    render(<ConfirmationPreview lead={source} />);
    const card = screen.getByTestId("requester-confirmation-preview");
    expect(card.getAttribute("data-canonical-lead")).toBe(source);
    expect(within(card).queryByTestId("confirmation-preview-fallback")).toBeNull();
    for (const value of expected) expect(within(card).getAllByText(value).length).toBeGreaterThan(0);
    expect(within(card).getByText(route ?? next)).toBeTruthy();
    expect(within(card).getByText(caution)).toBeTruthy();
    expect(within(card).getByText("Người yêu cầu")).toBeTruthy();
    if (route === itNext) expect(within(card).getByText("Bước tiếp theo: IT phê duyệt")).toBeTruthy();
  });
  it("legacy giữ chi tiết nhưng không tự thêm requester, tuyến IT hay thời hạn", () => {
    render(<ConfirmationPreview lead={`${header}\nGia hạn quyền hiện có thêm 30 ngày cho nv001 tại thư mục finance/Q3.\n${legacy}`} />);
    expect(screen.getByText("Thêm 30 ngày")).toBeTruthy();
    expect(screen.queryByText("Người yêu cầu")).toBeNull();
    expect(screen.queryByText(/Bước tiếp theo/)).toBeNull();
    expect(screen.queryByText("Quyền hiện có")).toBeNull();
  });
  it.each([
    lead("Cấp quyền superuser trong 30 ngày cho nv001 tại thư mục finance/public-reports."),
    lead("Đặt lại mật khẩu tài khoản đăng nhập (AD) của nv001. Thông tin đăng nhập cũ có thể không còn hiệu lực. Thêm cảnh báo mới."),
    `${header}\nGia hạn quyền read hiện có thêm 91 ngày cho nv001 tại thư mục finance/Q3.\nNgười yêu cầu: nv001. Tuyến mới.\n${caution}`,
    `${header}\nDữ liệu mới chưa có mẫu.\nMã tài nguyên XYZ-123.\n${caution}`,
  ])("ngữ liệu chưa nhận biết → nguyên văn không mất thông tin: %s", (source) => {
    render(<ConfirmationPreview lead={source} />);
    const node = screen.getByTestId("confirmation-preview-fallback");
    expect(node.textContent).toBe(source);
  });
});

describe("Hiển thị mã thiết bị theo đúng đối tượng và yêu cầu", () => {
  const own = lead("Cài Zoom (zoom) trên máy LAP-0342, người sử dụng nv001.");
  it("mặc định tóm tắt hậu tố thiết bị của cùng người yêu cầu, mở được nguyên mã, giữ nguyên nội dung nguồn", () => {
    render(<ConfirmationPreview lead={own} />);
    expect(screen.getByRole("heading", { name: "Thông tin dưới đây có đúng với yêu cầu của bạn không?" })).toBeTruthy();
    expect(screen.getByText("Mã kết thúc 0342")).toBeTruthy();
    const card = screen.getByTestId("requester-confirmation-preview");
    expect(card.getAttribute("data-canonical-lead")).toBe(own);
    const exact = screen.getByTestId("requester-device-exact") as HTMLElement;
    const open = screen.getByRole("button", { name: "Xem mã máy đầy đủ" });
    expect(exact.hidden).toBe(true);
    expect(open.getAttribute("aria-expanded")).toBe("false");
    expect(open.getAttribute("aria-controls")).toBe(exact.id);
    fireEvent.click(open);
    expect(exact.hidden).toBe(false);
    expect(exact.textContent).toBe("LAP-0342");
    expect(screen.getByRole("button", { name: "Ẩn mã máy đầy đủ" }).getAttribute("aria-expanded")).toBe("true");
    fireEvent.click(screen.getByRole("button", { name: "Ẩn mã máy đầy đủ" }));
    expect(exact.hidden).toBe(true);
  });
  it("người yêu cầu khác người sử dụng: không rút gọn mã đích, không thay đối tượng", () => {
    render(<ConfirmationPreview lead={lead("Cài Zoom (zoom) trên máy LAP-0417, người sử dụng nv002.")} />);
    expect(screen.getByText("LAP-0417")).toBeTruthy();
    expect(screen.getByText("nv002")).toBeTruthy();
    expect(screen.getByText("nv001")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Xem mã máy đầy đủ" })).toBeNull();
  });
  it("legacy hoặc dữ liệu chưa biết: hiển thị nguyên mã, không gán người sở hữu", () => {
    const legacySource = `${header}\nGia hạn chứng chỉ VPN cho máy LAP-0342, người sử dụng nv001.\n${legacy}`;
    const rendered = render(<ConfirmationPreview lead={legacySource}/>);
    expect(screen.getByText("LAP-0342")).toBeTruthy();
    expect(screen.queryByTestId("requester-device-details")).toBeNull();
    const unknown = `${header}\nThiết bị chưa nhận diện: ABC-111.\n${caution}`;
    rendered.rerender(<ConfirmationPreview lead={unknown}/>);
    expect(screen.getByTestId("confirmation-preview-fallback").textContent).toBe(unknown);
    expect(screen.queryByTestId("requester-device-details")).toBeNull();
  });
});


describe("Phiếu xem trước trong lịch sử không mô tả trạng thái hiện tại", () => {
  const source = lead("Cấp quyền full trong 30 ngày cho nv001 tại thư mục finance/public-reports.", itNext);
  it("đã lưu: nhãn quá khứ, giữ nguyên nguồn và chi tiết, không hiện nút xác nhận cũ", () => {
    render(<ConfirmationPreview lead={source} historical action={<button>Đúng, thực hiện</button>} />);
    const card = screen.getByTestId("requester-confirmation-preview");
    expect(card.getAttribute("data-historical")).toBe("true");
    expect(card.getAttribute("data-canonical-lead")).toBe(source);
    expect(screen.getByRole("heading", { name: "Thông tin trước khi xác nhận" })).toBeTruthy();
    expect(screen.getByText("Bản xem trước đã lưu, không phải trạng thái hiện tại. Xem kết quả bên dưới.")).toBeTruthy();
    expect(screen.getByText("Bước tiếp theo dự kiến lúc đó: IT phê duyệt")).toBeTruthy();
    expect(screen.getByText("Tại thời điểm xem trước:")).toBeTruthy();
    expect(screen.getByText(caution)).toBeTruthy();
    expect(screen.getByText("finance/public-reports")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Đúng, thực hiện" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Thông tin dưới đây có đúng với yêu cầu của bạn không?" })).toBeNull();
  });
  it("mẫu chưa biết được giữ nguyên văn bên dưới nhãn lịch sử", () => {
    const unknown = `${header}\nBổ sung định dạng mới.\n${caution}`;
    render(<ConfirmationPreview lead={unknown} historical />);
    expect(screen.getByRole("heading", { name: "Thông tin trước khi xác nhận" })).toBeTruthy();
    expect(screen.getByTestId("confirmation-preview-fallback").textContent).toBe(unknown);
  });
  it("phiếu đang xác nhận giữ nguyên câu hỏi hiện hành và điều khiển", () => {
    render(<ConfirmationPreview lead={source} action={<button>Đúng, thực hiện</button>} />);
    expect(screen.getByRole("heading", { name: "Thông tin dưới đây có đúng với yêu cầu của bạn không?" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Đúng, thực hiện" })).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Thông tin trước khi xác nhận" })).toBeNull();
  });
});

import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { normalizeConversation, parseRequesterChoice } from "./messages.ts";
import { ScopeChoice } from "./ScopeChoice.tsx";
import { Conversation } from "./Conversation.tsx";
const HEADER = "Bạn gửi hai việc. Chỉ chọn một việc cho yêu cầu này; việc còn lại cần tạo yêu cầu mới. Chưa thực hiện thao tác nào.";
const multi = `${HEADER}\n1. Đặt lại mật khẩu AD\n2. cài Zoom trên máy LAP-0342\nChọn: CHỌN 1 0123456789ab | CHỌN 2 0123456789ab`;
const sep = "\nTrả lời bằng số hoặc nhập giá trị chính xác theo mẫu bên dưới.\nChỉ bổ sung thông tin còn thiếu theo mẫu; không đổi thông tin cũ.\n";
const end = "\nCó thể chỉ nhập một giá trị đúng.\nMuốn đổi yêu cầu: tạo yêu cầu mới.";
const device = `Mình đã tra thiết bị thuộc tài khoản của bạn. Chọn số để xác định máy:\n1. LAP-0417 (đã đăng ký)\n2. PC-0977 (chưa đăng ký)${sep}Mã máy: LAP-1234${end}`;
const folder = `Bạn yêu cầu 91 ngày; quy tắc gia hạn tự động thư mục phòng mình tối đa 90 ngày. Trường hợp khác có thể cần IT duyệt; mình không tự giảm thời hạn. Mình bỏ những quyền không khớp quy định gia hạn. Mình đã kiểm tra quyền hiện có phù hợp của bạn. Có một thư mục phù hợp; chọn 1 để dùng thư mục này:\n1. finance/Q3 (chỉ đọc, hết hạn 06/10/2026, cần IT duyệt)${sep}Đường dẫn: phong-ban/thu-muc${end}`;
afterEach(cleanup);
describe("Exact origin and numbered scope forms", () => {
  it("renders multi literal segments, hides nonce and sends only the selected command", () => {
    const choice = parseRequesterChoice(multi, "strict_multi_choice")!;
    expect(choice.scopeKind).toBe("multi");
    const click = vi.fn();
    const p = render(<ScopeChoice choice={choice} onSelect={click} />);
    expect(p.container.textContent).not.toContain("0123456789ab");
    expect(click).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button",{name:"Chọn 2: cài Zoom trên máy LAP-0342"}));
    expect(click).toHaveBeenCalledExactlyOnceWith("CHỌN 2 0123456789ab");
  });
  it("masks unique device suffix until explicit disclosure; choosing sends digit only", () => {
    const choice = parseRequesterChoice(device, "smart_scope_hint")!;
    const click = vi.fn();
    render(<ScopeChoice choice={choice} onSelect={click} />);
    const exact = screen.getAllByTestId("scope-device-exact")[0]!;
    expect(exact.hidden).toBe(true);
    const disclosure = screen.getByRole("button",{name:"Xem mã máy đầy đủ (0417)"});
    fireEvent.click(disclosure);
    expect(exact.hidden).toBe(false);
    expect(exact.textContent).toBe("LAP-0417");
    expect(click).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button",{name:"Chọn 2: Máy có mã kết thúc 0977, chưa đăng ký"}));
    expect(click).toHaveBeenCalledExactlyOnceWith("2");
    expect(screen.getByText("Cách nhập thủ công")).toBeTruthy();
  });
  it("suffix collision preserves exact distinct codes", () => {
    const choice = parseRequesterChoice(device.replace("PC-0977","PC-0417"), "smart_scope_hint")!;
    render(<ScopeChoice choice={choice} onSelect={vi.fn()} />);
    expect(screen.getByRole("button",{name:"Chọn 1: LAP-0417, đã đăng ký"})).toBeTruthy();
    expect(screen.getByRole("button",{name:"Chọn 2: PC-0417, chưa đăng ký"})).toBeTruthy();
    expect(screen.queryAllByTestId("scope-device-exact")).toHaveLength(0);
  });
  it("accepts exact indefinite-right warning with remaining finite options without losing the warning", () => {
    const prefix = "Quyền không thời hạn hiện có không cần gia hạn; mình không tự đổi thành quyền có hạn. ";
    const choice = parseRequesterChoice(prefix + folder,"smart_scope_hint")!;
    expect(choice.lead).toContain(prefix);
    expect(choice.choices[0]?.label).toBe("finance/Q3");
    expect(parseRequesterChoice(prefix.replace("không cần", "cần") + folder,"smart_scope_hint")).toBeNull();
  });
  it("retains ACL path, rights, expiry, policy and duration warning", () => {
    const choice = parseRequesterChoice(folder,"smart_scope_hint")!;
    expect(choice.lead).toContain("91 ngày");
    const click = vi.fn();
    render(<ScopeChoice choice={choice} onSelect={click} />);
    fireEvent.click(screen.getByRole("button",{name:"Chọn 1: finance/Q3, chỉ đọc, hết hạn 06/10/2026, cần IT duyệt"}));
    expect(click).toHaveBeenCalledExactlyOnceWith("1");
  });
  it.each([
    [multi, undefined],
    [multi.replace("CHỌN 2 0123456789ab","CHỌN 2 ba9876543210"),"strict_multi_choice"],
    [multi.replace("2. cài","3. cài"),"strict_multi_choice"],
    [device.replace("2. PC","3. PC"),"smart_scope_hint"],
    [device.replace("PC-0977","LAP-0417"),"smart_scope_hint"],
    [device.replace("Mã máy: LAP-1234","Mã máy: PC-0000"),"smart_scope_hint"],
    [device,"strict_multi_choice"],
    [folder.replace("finance/Q3","finance/.."),"smart_scope_hint"],
  ] as const)("unknown or malformed contract remains plain: %s", (text, origin) => {
    expect(parseRequesterChoice(text,origin)).toBeNull();
  });
  it("old question shows static options, no clickable stale selection; wrong role does not preserve origin", () => {
    const p = render(<Conversation messages={normalizeConversation([{role:"assistant",kind:"question",origin:"strict_multi_choice",text:multi},{role:"user",text:"Chọn việc 1"}])} />);
    expect(p.container.textContent).not.toContain("0123456789ab");
    expect(screen.getByText("Đặt lại mật khẩu AD")).toBeTruthy();
    expect(screen.queryByRole("button",{name:/Chọn 1:/})).toBeNull();
    expect(normalizeConversation([{role:"user",kind:"question",origin:"smart_scope_hint",text:device}])[0]?.origin).toBeUndefined();
  });
});

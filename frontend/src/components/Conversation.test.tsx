// t22: hội thoại theo `kind` (12b Q-fe-2) — kind lạ hiện như tin thường, phần tử hỏng bị bỏ, không throw.
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { Conversation } from "./Conversation.tsx";
import { normalizeConversation, stripSourcesBlock } from "./messages.ts";

afterEach(cleanup);

// t27 (12b Q-fe-19): khối "Nguồn:" backend nối vào cuối câu trả lời (domain/answer.py render_answer) trùng ô nguồn →
// cắt CHỈ khi khớp đúng từng ký tự; lệch một ký tự → giữ nguyên (lặp chấp nhận được, mất nguồn thì không).
describe("t27: cắt khối Nguồn: lặp", () => {
  const vpn = { chunk_id: "KB-VPN-001#v1#1", title: "Tổng quan dịch vụ VPN", heading_path: "Địa chỉ máy chủ và cổng kết nối" };
  const block = "Nguồn:\n- Tổng quan dịch vụ VPN › Địa chỉ máy chủ và cổng kết nối";

  it("khớp đúng → cắt (có bước đánh số; nguồn trùng chuỗi chỉ một dòng; câu chỉ có khối nguồn → rỗng)", () => {
    expect(stripSourcesBlock(`VPN dùng IKEv2.\n\n${block}`, [vpn])).toBe("VPN dùng IKEv2.");
    expect(stripSourcesBlock(`Làm như sau.\n\n1. Mở ABC Connect\n2. Kết nối lại\n\n${block}`, [vpn])).toBe(
      "Làm như sau.\n\n1. Mở ABC Connect\n2. Kết nối lại",
    );
    expect(stripSourcesBlock(`VPN dùng IKEv2.\n\n${block}`, [vpn, { ...vpn, chunk_id: "KB-VPN-001#v1#2" }])).toBe(
      "VPN dùng IKEv2.",
    );
    expect(stripSourcesBlock(block, [vpn])).toBe("");
  });

  it("khối nguồn mới có dấu chấm phân cách → cắt chính xác, tin cũ vẫn đọc được", () => {
    const acc = { chunk_id: "KB-ACC-001#v4#2", title: "Tự đặt lại mật khẩu tài khoản cá nhân", heading_path: "Sau khi đặt lại mật khẩu" };
    const other = { chunk_id: "KB-ACC-002#v3#0", title: "Tài khoản bị khóa: nguyên nhân và cách mở", heading_path: "Xác định tình trạng tài khoản" };
    const first = `- ${acc.title} › ${acc.heading_path}`;
    const second = `- ${other.title} › ${other.heading_path}`;
    const modern = `Nguồn:\n${first}.\n${second}.`;
    const historical = `Nguồn:\n${first}\n${second}`;
    for (const suffix of [modern, historical]) {
      expect(stripSourcesBlock(`Thông tin.\n\n${suffix}`, [acc, other])).toBe("Thông tin.");
      expect(stripSourcesBlock(suffix, [acc, other])).toBe("");
    }
    const malformed = `Thông tin.\n\nNguồn:\n${first}.\n${second}`;
    expect(stripSourcesBlock(malformed, [acc, other])).toBe(malformed);
    const msgs = normalizeConversation([{ role: "assistant", kind: "answer", text: `Thông tin.\n\n${modern}`, sources: [acc, other] }]);
    const { container } = render(<Conversation messages={msgs} />);
    const answer = container.querySelector('[data-kind="answer"]');
    expect(answer?.textContent).not.toContain("Nguồn:");
    expect(answer?.querySelectorAll('[data-testid="source"]')).toHaveLength(2);
  });

  it.each([
    ["dấu phân cách khác", `VPN dùng IKEv2.\n\nNguồn:\n- Tổng quan dịch vụ VPN > Địa chỉ máy chủ và cổng kết nối`],
    ["tiêu đề lệch một ký tự", `VPN dùng IKEv2.\n\nNguồn:\n- Tổng quan dịch vụ VPn › Địa chỉ máy chủ và cổng kết nối`],
    ["thừa khoảng trắng cuối", `VPN dùng IKEv2.\n\n${block} `],
    ["tiêu đề khối khác", `VPN dùng IKEv2.\n\nNguồn :\n- Tổng quan dịch vụ VPN › Địa chỉ máy chủ và cổng kết nối`],
    ["thiếu dòng trống trước khối", `VPN dùng IKEv2.\n${block}`],
  ])("lệch (%s) → giữ nguyên", (_label, text) => {
    expect(stripSourcesBlock(text, [vpn])).toBe(text);
  });

  it("trên màn: tin answer không còn dòng \"Nguồn:\", ô nguồn vẫn có", () => {
    const messages = normalizeConversation([{ role: "assistant", kind: "answer", text: `VPN dùng IKEv2.\n\n${block}`, sources: [vpn] }]);
    const { container } = render(<Conversation messages={messages} />);
    const answer = container.querySelector('[data-kind="answer"]');
    expect(answer?.textContent).not.toContain("Nguồn:");
    expect(answer?.querySelectorAll('[data-testid="source"]')).toHaveLength(1);
  });
});

describe("t22: Conversation", () => {
  it("kind lạ → hiện text như tin thường; dữ liệu hỏng bị bỏ; không throw", () => {
    const raw: unknown = [
      { role: "user", text: "VPN công ty dùng cổng nào?" },
      { role: "assistant", kind: "kieu_moi_cua_backend", text: "Tin kiểu mới" },
      null,
      42,
      "chuỗi trần",
      [],
      { role: "assistant" }, // thiếu text → bỏ
      { role: "assistant", kind: "question", text: 12 },
      { role: "assistant", kind: { lạ: true }, text: "kind không phải chuỗi" },
      {
        role: "assistant",
        kind: "answer",
        text: "Dùng **IKEv2**.",
        sources: [{ chunk_id: "KB-VPN-001#v1#1", title: "Tổng quan dịch vụ VPN", heading_path: "Cổng kết nối" }, { hỏng: 1 }, null],
      },
      { role: "assistant", kind: "escalation", text: "Mình chuyển cho kỹ thuật viên." },
    ];
    const messages = normalizeConversation(raw);
    expect(messages.map((m) => m.kind)).toEqual(["user", "kieu_moi_cua_backend", "question", "text", "answer", "escalation"]);
    expect(normalizeConversation("không phải mảng")).toEqual([]);

    const { container } = render(<Conversation messages={messages} />);
    expect(container.querySelector('[data-kind="kieu_moi_cua_backend"]')?.textContent).toContain("Tin kiểu mới");
    expect(screen.getByText("12")).toBeTruthy();
    expect(container.querySelector('[data-role="user"]')?.textContent).toBe("VPN công ty dùng cổng nào?");
    // Nguồn: title · heading_path; nguồn hỏng bị bỏ.
    const sources = container.querySelector('[data-testid="sources"]');
    expect(sources?.textContent).toContain("Tổng quan dịch vụ VPN · Cổng kết nối");
    expect(sources?.querySelectorAll('[data-testid="source"]')).toHaveLength(1);
    expect(container.querySelector('[data-kind="answer"] strong')?.textContent).toBe("IKEv2");
  });
});

describe("xác nhận của người gửi: `origin` chỉ nhận đúng vai trò, đúng kind; mã chỉ ẩn khi đúng nguyên mẫu", () => {
  const A = "0123456789ab";
  const B = "ba9876543210";
  const ask = (first = A, second = first) =>
    `Xác nhận trước khi thực hiện\nĐặt lại mật khẩu.\nLựa chọn: XÁC NHẬN ${first} | HỦY ${second}`;

  it.each([
    ["assistant", "question", "action_consent", "action_consent"],
    ["assistant", "question", "need_choice", "need_choice"],
    ["assistant", "rejection", "requester_cancelled", "requester_cancelled"],
    ["assistant", "rejection", "requester_expired", "requester_expired"],
    ["assistant", "question", "requester_cancelled", undefined],
    ["assistant", "rejection", "action_consent", undefined],
    ["assistant", "question", "triage", undefined],
    ["assistant", "rejection", "__proto__", undefined],
    ["user", "rejection", "requester_cancelled", undefined],
  ])("%s / %s / %s → %s", (role, kind, origin, expected) => {
    expect(normalizeConversation([{ role, kind, origin, text: "x" }])[0]?.origin).toBe(expected);
  });

  const shown = (message: Record<string, unknown>) =>
    render(<Conversation messages={normalizeConversation([{ role: "assistant", kind: "question", ...message }])} />).container.textContent;

  it("đúng nguyên mẫu + đúng origin → ẩn dòng lựa chọn có mã", () => {
    const text = shown({ text: ask(), origin: "action_consent" });
    expect(text).toContain("Đặt lại mật khẩu.");
    expect(text).not.toContain(A);
    expect(text).not.toContain("Lựa chọn");
  });

  it.each([
    ["thiếu origin", { text: ask() }],
    ["origin của câu hỏi khác", { text: ask(), origin: "need_choice" }],
    ["hai mã lệch nhau", { text: ask(A, B), origin: "action_consent" }],
    ["có chữ sau mã", { text: `${ask()}\nthêm`, origin: "action_consent" }],
  ])("%s → hiện nguyên văn", (_name, message) => {
    expect(shown(message)).toContain(`XÁC NHẬN ${A}`);
  });
});


it("confirmation lịch sử có ngữ cảnh trước xác nhận và không thêm nút; hiện hành vẫn là câu hỏi", () => {
  const raw = {role:"assistant",kind:"question",origin:"action_consent",text:"Xác nhận trước khi thực hiện\nĐặt lại mật khẩu tài khoản đăng nhập (AD) của nv001. Thông tin đăng nhập cũ có thể không còn hiệu lực.\nNgười yêu cầu: nv001. Sau xác nhận, hệ thống mới kiểm tra lại điều kiện thực hiện.\nChưa có thao tác nào được thực hiện. Nếu thông tin không đúng, hãy hủy và tạo yêu cầu mới.\nLựa chọn: XÁC NHẬN 0123456789ab | HỦY 0123456789ab"};
  const messages = normalizeConversation([raw]);
  const ui = render(<Conversation messages={messages} latestAction={<button>Đúng, thực hiện</button>} />);
  expect(screen.getByRole("heading", {name:"Thông tin dưới đây có đúng với yêu cầu của bạn không?"})).toBeTruthy();
  ui.rerender(<Conversation messages={normalizeConversation([raw,{role:"user",text:"Xác nhận thực hiện"},{role:"assistant",kind:"result",text:"Đã thực hiện."}])}/>);
  expect(screen.getByRole("heading", {name:"Thông tin trước khi xác nhận"})).toBeTruthy();
  expect(screen.getByText("Đã thực hiện.")).toBeTruthy();
  expect(screen.queryByRole("button", {name:"Đúng, thực hiện"})).toBeNull();
});


it("known result origin strict_fact_read is preserved only for assistant result",()=>{
  const result=normalizeConversation([{role:"assistant",kind:"result",origin:"strict_fact_read",text:"Kết quả demo"}]);
  expect(result[0]?.origin).toBe("strict_fact_read");
  expect(normalizeConversation([{role:"user",kind:"result",origin:"strict_fact_read",text:"Kết quả demo"}])[0]?.origin).toBeUndefined();
  expect(normalizeConversation([{role:"assistant",kind:"question",origin:"strict_fact_read",text:"Kết quả demo"}])[0]?.origin).toBeUndefined();
});

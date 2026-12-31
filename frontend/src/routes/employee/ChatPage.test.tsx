// t25: luồng hỏi thêm (clarify) trên màn hội thoại — verify F2-3 BỎ QUA trên backend vì không có preset tất định, nên
// giả lập ở đây: waiting_for=clarify → ô trả lời mở → gửi → ĐÚNG 1 POST /messages với {text} → tải lại ticket ngay.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PURGED_TEXT } from "../../api/errors.ts";
import type { Me, TicketView } from "../../api/types.ts";
import { Sidebar } from "../../components/Sidebar.tsx";
import { ChatHome } from "./ChatHome.tsx";
import { ChatRoute, FOLLOW_UP_LABEL } from "./ChatPage.tsx";
import { DEFAULT_TITLE, REDACTED_NOTE, sessionTickets } from "./sessionTickets.ts";
import { FINAL_NOTE, L2_CLOSED_NOTE, POLICY_REJECTED_NOTE, REQUESTER_STOP_LABEL, REQUESTER_STOP_NOTE, finalNoteOf } from "./status.ts";
import { SUGGESTIONS } from "./suggestions.ts";

afterEach(() => {
  cleanup();
  sessionTickets.clear();
});

const ID = "0811f300-6bb8-4cd1-8366-a6dcb8a17655";
const QUESTION = { role: "assistant", kind: "question", text: "Bạn cho mình xin mã thiết bị (ví dụ LAP-0342) nhé.", needs: "answer" };

const view = (over: Partial<TicketView>): TicketView => ({
  ticket_id: ID,
  status: "S_CLARIFYING",
  waiting_for: "clarify",
  conversation: [QUESTION],
  exit_code: null,
  close_reason: null,
  final_state: null,
  created_at: "2026-09-30T13:00:00Z",
  closed_at: null,
  ...over,
});

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

describe("t25: ChatPage — hỏi thêm → trả lời → đi tiếp", () => {
  it("waiting_for=clarify → ô trả lời hiện; gửi → đúng 1 POST /messages {text} → tải lại ticket; ô trả lời đóng", async () => {
    const calls: { method: string; url: string; body: string | null }[] = [];
    let answered = false;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init: RequestInit = {}) => {
        const method = init.method ?? "GET";
        calls.push({ method, url, body: typeof init.body === "string" ? init.body : null });
        if (method === "POST" && url === `/api/tickets/${ID}/messages`) {
          answered = true;
          return json(202, { ticket_id: ID, status: "S_CLARIFYING", notices: [] });
        }
        if (method === "GET" && url === `/api/tickets/${ID}`) {
          return json(
            200,
            answered
              ? view({ status: "S_DIAGNOSING", waiting_for: null, conversation: [QUESTION, { role: "user", text: "LAP-0342" }] })
              : view({}),
          );
        }
        return json(404, { detail: "not_found" });
      }),
    );
    const queryClient = new QueryClient();
    const { unmount } = render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={[`/chat/${ID}`]}>
          <Routes>
            <Route path="/chat/:ticketId" element={<ChatRoute />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    try {
      // Ô trả lời hiện và mở khi waiting_for=clarify; câu hỏi nằm trong hội thoại.
      const box = (await screen.findByLabelText("Trả lời")) as HTMLTextAreaElement;
      expect(box.disabled).toBe(false);
      expect(screen.getByText(QUESTION.text)).toBeTruthy();

      fireEvent.change(box, { target: { value: "  LAP-0342  " } });
      fireEvent.click(screen.getByRole("button", { name: "Gửi" }));

      await waitFor(() => expect(calls.filter((c) => c.method === "POST")).toHaveLength(1));
      const post = calls.find((c) => c.method === "POST")!;
      expect(post.url).toBe(`/api/tickets/${ID}/messages`);
      expect(JSON.parse(post.body ?? "null")).toStrictEqual({ text: "LAP-0342" });

      // Sau 202: gọi lại GET ngay (không chờ nhịp 10 s của waiting_for) → thấy tin người dùng, ô trả lời đóng.
      await waitFor(() =>
        expect(calls.slice(calls.indexOf(post) + 1).some((c) => c.method === "GET" && c.url === `/api/tickets/${ID}`)).toBe(true),
      );
      await waitFor(() => expect(document.querySelector('[data-role="user"]')?.textContent).toBe("LAP-0342"));
      expect(screen.queryByLabelText("Trả lời")).toBeNull();
      expect(calls.filter((c) => c.method === "POST")).toHaveLength(1); // không gửi lặp
    } finally {
      unmount();
      queryClient.clear(); // dừng polling trước khi gỡ fetch giả
    }
  });
});

// t26 (12b Q-fe-18): câu yêu cầu chỉ hiện khi 202 có notices rỗng; notices có → câu gốc KHÔNG ở đâu cả (bong bóng,
// tiêu đề, thanh bên). Tiêu đề / "Gần đây" chỉ từ câu yêu cầu, không từ câu trả lời.
// Sửa có chủ ý (Q-fe-18 (a), Nợ API #8): tải lại / mở bằng URL mà ticket có `request_text` (câu ĐÃ CHE) → đúng 1 bong
// bóng + tiêu đề từ nó; có bộ nhớ phiên → giữ (b), không nhân đôi; `request_text` null hoặc thiếu khoá → như cũ.
describe("t26: câu yêu cầu trong bộ nhớ phiên", () => {
  const EMPLOYEE: Me = {
    user_id: "nv001",
    role: "employee",
    permissions: ["ticket:create", "ticket:read:own", "ticket:message", "ticket:confirm"],
  };
  const REPLY = { role: "user", text: "LAP-0342" }; // câu TRẢ LỜI khi hỏi thêm — không được thành tiêu đề

  function mount(notices: string[], at = "/chat", request_text?: string | null) {
    const extra = request_text === undefined ? {} : { request_text };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init: RequestInit = {}) => {
        if ((init.method ?? "GET") === "POST" && url === "/api/tickets") {
          return json(202, { ticket_id: ID, status: "S_NEW", notices });
        }
        if (url === `/api/tickets/${ID}`) {
          return json(200, view({ status: "S_DIAGNOSING", waiting_for: null, conversation: [QUESTION, REPLY], ...extra }));
        }
        return json(404, { detail: "not_found" });
      }),
    );
    const queryClient = new QueryClient();
    const rendered = render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={[at]}>
          <Sidebar me={EMPLOYEE} onSignOut={async () => true} />
          <Routes>
            <Route path="/chat" element={<ChatHome />} />
            <Route path="/chat/:ticketId" element={<ChatRoute />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    return () => {
      rendered.unmount();
      queryClient.clear();
    };
  }

  async function send(text: string) {
    fireEvent.change(await screen.findByLabelText("Mô tả vấn đề"), { target: { value: text } });
    fireEvent.click(screen.getByRole("button", { name: "Gửi" }));
    await screen.findByText(QUESTION.text); // đã sang màn hội thoại và tải xong ticket
  }

  const heading = () => screen.getByRole("heading", { level: 1 }).textContent;
  const recent = () => screen.getByRole("list", { name: "Yêu cầu gần đây" }).textContent;
  const bubble = () => document.querySelector('[data-role="request"]')?.textContent;
  const bubbles = () => document.querySelectorAll('[data-role="request"]').length;

  it("notices rỗng → hiện câu vừa gõ ở bong bóng, tiêu đề, thanh bên; câu trả lời không thành tiêu đề", async () => {
    const unmount = mount([]);
    try {
      await send("VPN công ty dùng cổng nào?");
      expect(bubble()).toBe("VPN công ty dùng cổng nào?");
      expect(heading()).toBe("VPN công ty dùng cổng nào?");
      expect(recent()).toBe("VPN công ty dùng cổng nào?");
      expect(heading()).not.toBe(REPLY.text);
    } finally {
      unmount();
    }
  });

  it("notices có → câu gốc không xuất hiện ở bất kỳ đâu; bong bóng = câu đã ẩn, tiêu đề + thanh bên = mặc định", async () => {
    const secret = "Xk9#pq2Lm7";
    const typed = `mật khẩu AD của mình là ${secret}, sao không vào được VPN`;
    const unmount = mount(["Vui lòng không gửi mật khẩu qua chat"]);
    try {
      await send(typed);
      expect(bubble()).toBe(REDACTED_NOTE);
      expect(heading()).toBe(DEFAULT_TITLE);
      expect(recent()).toBe(DEFAULT_TITLE);
      expect(document.body.textContent).not.toContain(secret);
      expect(document.body.textContent).not.toContain("mật khẩu AD của mình");
      expect(screen.getByText("Vui lòng không gửi mật khẩu qua chat")).toBeTruthy(); // notice vẫn hiện
    } finally {
      unmount();
    }
  });

  it("tải lại trang, ticket thiếu khoá request_text (backend cũ) → tiêu đề \"Yêu cầu của bạn\", không bong bóng, câu trả lời không thành tiêu đề", async () => {
    const unmount = mount([], `/chat/${ID}`);
    try {
      await screen.findByText(QUESTION.text);
      expect(heading()).toBe(DEFAULT_TITLE);
      expect(bubble()).toBeUndefined();
      expect(screen.getByText("Chưa có yêu cầu nào.")).toBeTruthy();
    } finally {
      unmount();
    }
  });
  it("tải lại trang, có request_text → đúng 1 bong bóng người dùng (trên hội thoại) + tiêu đề từ câu đã che", async () => {
    const masked = "Không vào được VPN, gọi giúp em số <SĐT_1>";
    const unmount = mount([], `/chat/${ID}`, masked);
    try {
      await screen.findByText(QUESTION.text);
      expect(bubbles()).toBe(1);
      expect(bubble()).toBe(masked);
      expect(heading()).toBe(masked);
      expect(heading()).not.toBe(REPLY.text);
      const req = document.querySelector('[data-role="request"]')!;
      expect(req.compareDocumentPosition(screen.getByText(QUESTION.text)) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(screen.getByText("Chưa có yêu cầu nào.")).toBeTruthy(); // GET /api/tickets 404 ở fetch giả → chỉ ticket trong phiên (rỗng)
    } finally {
      unmount();
    }
  });

  it("có bộ nhớ phiên (mine) + ticket có request_text → giữ hành vi (b), không nhân đôi bong bóng", async () => {
    const unmount = mount([], "/chat", "bản che từ backend — không được hiện");
    try {
      await send("VPN công ty dùng cổng nào?");
      expect(bubbles()).toBe(1);
      expect(bubble()).toBe("VPN công ty dùng cổng nào?");
      expect(heading()).toBe("VPN công ty dùng cổng nào?");
      expect(document.body.textContent).not.toContain("bản che từ backend");
    } finally {
      unmount();
    }
  });

  it("tải lại trang, request_text toàn khoảng trắng → như null: \"Yêu cầu của bạn\", không bong bóng", async () => {
    const unmount = mount([], `/chat/${ID}`, "  \n\t  ");
    try {
      await screen.findByText(QUESTION.text);
      expect(bubbles()).toBe(0);
      expect(heading()).toBe(DEFAULT_TITLE);
    } finally {
      unmount();
    }
  });

  it("tải lại trang, request_text đúng 500 ký tự (backend đã cắt) → bong bóng thêm \"…\" ở cuối; dưới 500 → không thêm", async () => {
    const cut = `${"Không vào được VPN từ nhà. ".repeat(20)}`.slice(0, 500);
    expect(Array.from(cut).length).toBe(500);
    let unmount = mount([], `/chat/${ID}`, cut);
    try {
      await screen.findByText(QUESTION.text);
      expect(bubbles()).toBe(1);
      expect(bubble()).toBe(`${cut}…`);
      expect(heading()!.endsWith("…")).toBe(true);
      expect(heading()!.length).toBeLessThanOrEqual(60); // tiêu đề vẫn cắt riêng ở 60 như cũ
    } finally {
      unmount();
    }
    const short = cut.slice(0, 499);
    unmount = mount([], `/chat/${ID}`, short);
    try {
      await screen.findByText(QUESTION.text);
      expect(bubble()).toBe(short);
    } finally {
      unmount();
    }
  });

  it("tải lại trang, request_text null → như cũ: \"Yêu cầu của bạn\", không bong bóng", async () => {
    const unmount = mount([], `/chat/${ID}`, null);
    try {
      await screen.findByText(QUESTION.text);
      expect(bubbles()).toBe(0);
      expect(heading()).toBe(DEFAULT_TITLE);
    } finally {
      unmount();
    }
  });
});

// ------------------------------------------------------------------------------------------------ t76 (F6 P4)

describe("t76: nút gợi ý nhanh (B4EmpHome) — điền câu mẫu + focus ô nhập, KHÔNG gửi", () => {
  it("4 nút đúng chữ Bản 4; bấm 'Lỗi VPN' → ô có câu mẫu, con trỏ cuối câu, focus ô nhập; 0 lời gọi mạng", async () => {
    const fetchSpy = vi.fn(async () => json(500, {}));
    vi.stubGlobal("fetch", fetchSpy);
    const queryClient = new QueryClient();
    const rendered = render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={["/chat"]}>
          <Routes>
            <Route path="/chat" element={<ChatHome />} />
            <Route path="/chat/:ticketId" element={<p>trang ticket</p>} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    try {
      const labels = SUGGESTIONS.map((s) => s.label);
      expect(labels).toStrictEqual(["Quên mật khẩu", "Lỗi VPN", "Cài phần mềm", "Xin quyền truy cập"]);
      for (const label of labels) expect(screen.getByRole("button", { name: label })).toBeTruthy();
      const box = screen.getByLabelText("Mô tả vấn đề") as HTMLTextAreaElement;
      (document.activeElement as HTMLElement | null)?.blur();

      fireEvent.click(screen.getByRole("button", { name: "Lỗi VPN" }));
      const sample = SUGGESTIONS.find((s) => s.label === "Lỗi VPN")!.text;
      await waitFor(() => expect(box.value).toBe(sample));
      expect(document.activeElement).toBe(box);
      expect(box.selectionStart).toBe(sample.length);
      // Bấm chip khác → THAY câu (không nối), vẫn không gửi; người dùng sửa được.
      fireEvent.click(screen.getByRole("button", { name: "Quên mật khẩu" }));
      await waitFor(() => expect(box.value).toBe(SUGGESTIONS[0]!.text));
      fireEvent.change(box, { target: { value: `${box.value} Tài khoản email.` } });
      await new Promise((r) => setTimeout(r, 30));
      expect(fetchSpy).not.toHaveBeenCalled();
      expect(screen.queryByText("trang ticket")).toBeNull();
    } finally {
      rendered.unmount();
      queryClient.clear();
    }
  });

  it("câu mẫu là câu đầy đủ, không chứa dữ liệu cá nhân (tên tài khoản, mã máy, email, số)", () => {
    for (const { label, text } of SUGGESTIONS) {
      expect(text.length).toBeGreaterThan(label.length);
      expect(text).toMatch(/^Tôi .+\.$/);
      expect(text).not.toMatch(/\d|@|LAP-|PC-|an\.nv|nv0/i);
    }
  });
});

// ------------------------------------------------------------------------------------------------ t121, t123 (N-PROTO)

/** Mở /chat/:id với GET ticket trả `respond()`; trả hàm gỡ. Ghi console.error để bắt cảnh báo "not valid as a React child". */
function mountTicket(respond: () => Response, queryClient = new QueryClient(), ticketId = ID) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => (url === `/api/tickets/${ticketId}` ? respond() : json(404, { detail: "not_found" }))),
  );
  const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
  const rendered = render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[`/chat/${ticketId}`]}>
        <Routes>
          <Route path="/chat/:ticketId" element={<ChatRoute />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  const reactChildErrors = () => consoleError.mock.calls.filter((args) => args.some((a) => String(a).includes("React child")));
  return {
    client: queryClient,
    unmount: rendered.unmount,
    reactChildErrors,
    done: () => {
      rendered.unmount();
      queryClient.clear();
    },
  };
}
const noLeak = () => expect(document.body.textContent).not.toMatch(/function |\[object /);

describe("t121 (render): lỗi tải ticket với mã '__proto__' / 'constructor' / 'toString' → câu chung theo status", () => {
  it.each(["__proto__", "constructor", "toString"])("500 {detail: %j} → 'Có lỗi xảy ra, vui lòng thử lại.'", async (code) => {
    const page = mountTicket(() => json(500, { detail: code }));
    try {
      expect((await screen.findByRole("heading", { name: "Chưa tải được yêu cầu." })).nextElementSibling?.textContent).toBe(
        "Có lỗi xảy ra, vui lòng thử lại.",
      );
      expect(page.reactChildErrors()).toHaveLength(0);
      noLeak();
    } finally {
      page.done();
    }
  });

  it("mã hợp lệ (503 ticket_busy) vẫn ra câu riêng", async () => {
    const page = mountTicket(() => json(503, { detail: "ticket_busy" }));
    try {
      expect((await screen.findByRole("heading", { name: "Chưa tải được yêu cầu." })).nextElementSibling?.textContent).toBe(
        "Hệ thống đang bận, sẽ tự thử lại.",
      );
    } finally {
      page.done();
    }
  });
});

describe("t123: final_state '__proto__' / 'constructor' / 'toString' → câu kết thúc = nhãn trạng thái lạ, màn không vỡ", () => {
  it.each(["__proto__", "constructor", "toString"])("final_state %j → 'Đang xử lý yêu cầu' (câu cuối + nhãn header)", async (state) => {
    const page = mountTicket(() => json(200, view({ status: state, waiting_for: null, final_state: state })));
    try {
      expect((await screen.findByTestId("final-note")).firstElementChild?.textContent).toBe("Đang xử lý yêu cầu");
      expect(document.querySelector('header [role="status"]')?.textContent).toBe("Đang xử lý yêu cầu");
      expect(page.reactChildErrors()).toHaveLength(0);
      noLeak();
    } finally {
      page.done();
    }
  });

  it("final_state hợp lệ (S_RESOLVED) vẫn ra câu kết thúc cũ", async () => {
    const page = mountTicket(() => json(200, view({ status: "S_RESOLVED", waiting_for: null, final_state: "S_RESOLVED" })));
    try {
      expect((await screen.findByTestId("final-note")).firstElementChild?.textContent).toBe(
        "Yêu cầu đã hoàn tất. Cần thêm gì, bạn tạo yêu cầu mới nhé.",
      );
    } finally {
      page.done();
    }
  });
});

describe("S_REJECTED: người gửi hủy / hết hạn, IT từ chối, chính sách cấm → nhãn và câu kết thúc khác nhau", () => {
  const rejection = (origin?: string) => ({ role: "assistant", kind: "rejection", text: "Tin kết thúc.", ...(origin ? { origin } : {}) });

  it.each([
    ["hủy", null, "requester_cancelled", REQUESTER_STOP_LABEL.requester_cancelled, REQUESTER_STOP_NOTE.requester_cancelled],
    ["hết hạn", null, "requester_expired", REQUESTER_STOP_LABEL.requester_expired, REQUESTER_STOP_NOTE.requester_expired],
    ["IT từ chối", "rejected_by_approver", undefined, "Bị từ chối", FINAL_NOTE.S_REJECTED],
    ["chính sách", "rejected_by_policy", undefined, "Bị từ chối", POLICY_REJECTED_NOTE],
    ["origin lạ", null, "requester_unknown", "Bị từ chối", FINAL_NOTE.S_REJECTED],
  ])("%s", async (_name, close_reason, origin, label, note) => {
    const page = mountTicket(() =>
      json(200, view({ status: "S_REJECTED", waiting_for: null, final_state: "S_REJECTED", close_reason, conversation: [rejection(origin)] })),
    );
    try {
      expect((await screen.findByTestId("final-note")).firstElementChild?.textContent).toBe(note);
      expect(document.querySelector('header [role="status"]')?.textContent).toBe(label);
      expect(page.reactChildErrors()).toHaveLength(0);
    } finally {
      page.done();
    }
  });
});

// Kiểm thử 12/11: L2 đã đóng ca → câu kết thúc không còn hứa "Kỹ thuật viên sẽ liên hệ bạn" (cuộc trò chuyện không có tin đóng ca).
describe("12/11: ca đã chuyển L2 rồi được đóng → câu kết thúc trung tính", () => {
  it.each(["resolved_after_escalation", "resolved_after_deny_review"])("close_reason %j → L2_CLOSED_NOTE", async (reason) => {
    const page = mountTicket(() =>
      json(200, view({ status: "S_ESCALATED", waiting_for: null, final_state: "S_ESCALATED", exit_code: "E1", close_reason: reason })),
    );
    try {
      expect((await screen.findByTestId("final-note")).firstElementChild?.textContent).toBe(L2_CLOSED_NOTE);
    } finally {
      page.done();
    }
  });

  it("chưa đóng (close_reason null) → câu cũ 'Kỹ thuật viên sẽ liên hệ bạn để hỗ trợ tiếp.'", async () => {
    const page = mountTicket(() =>
      json(200, view({ status: "S_ESCALATED", waiting_for: null, final_state: "S_ESCALATED", exit_code: "E1", close_reason: null })),
    );
    try {
      expect((await screen.findByTestId("final-note")).firstElementChild?.textContent).toBe("Kỹ thuật viên sẽ liên hệ bạn để hỗ trợ tiếp.");
    } finally {
      page.done();
    }
  });

  it("close_reason lạ hoặc của ca khác (resolved_user_confirmed trên S_RESOLVED) → không đổi câu", () => {
    expect(finalNoteOf({ final_state: "S_RESOLVED", close_reason: "resolved_user_confirmed" })).toBe(
      "Yêu cầu đã hoàn tất. Cần thêm gì, bạn tạo yêu cầu mới nhé.",
    );
    expect(finalNoteOf({ final_state: "S_ESCALATED", close_reason: "__proto__" })).toBe("Kỹ thuật viên sẽ liên hệ bạn để hỗ trợ tiếp.");
  });
});

// ------------------------------------------------------------------------------------------------ t201 (hợp đồng sửa lần 3, ĐP 26/10 23:51)

describe("t201: tạo ticket 503 `strategy_unavailable` → đúng câu, giữ chữ đã gõ, KHÔNG tự gửi lại (kể cả có Retry-After), không lộ mã", () => {
  it("1 lần gọi; câu đúng chữ; ô nhập giữ nguyên; người dùng bấm Gửi lại → gọi lần 2", async () => {
    const TEXT = "Tôi không vào được VPN từ sáng nay.";
    const fetchSpy = vi.fn(
      async () => new Response(JSON.stringify({ detail: "strategy_unavailable" }), { status: 503, headers: { "Content-Type": "application/json", "Retry-After": "1" } }),
    );
    vi.stubGlobal("fetch", fetchSpy);
    const queryClient = new QueryClient();
    const rendered = render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={["/chat"]}>
          <Routes>
            <Route path="/chat" element={<ChatHome />} />
            <Route path="/chat/:ticketId" element={<p>trang ticket</p>} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    try {
      const box = screen.getByLabelText("Mô tả vấn đề") as HTMLTextAreaElement;
      fireEvent.change(box, { target: { value: TEXT } });
      fireEvent.click(screen.getByRole("button", { name: "Gửi" }));
      const alert = await screen.findByRole("alert");
      expect(alert.textContent).toBe("Hệ thống tạm thời chưa nhận yêu cầu, vui lòng thử lại sau ít phút.");
      expect(box.value).toBe(TEXT);
      expect(document.body.textContent).not.toMatch(/strategy_unavailable|503|tự thử lại/);
      // Quá Retry-After (1 giây) mà vẫn chỉ 1 lần gọi — không tự gửi lại.
      await new Promise((r) => setTimeout(r, 1_200));
      expect(fetchSpy).toHaveBeenCalledTimes(1);
      expect(screen.queryByText("trang ticket")).toBeNull();
      // Người dùng tự bấm gửi lại → đúng 1 lần gọi nữa, cùng chữ.
      fireEvent.click(screen.getByRole("button", { name: "Gửi" }));
      await waitFor(() => expect(fetchSpy).toHaveBeenCalledTimes(2));
      const [, init] = fetchSpy.mock.calls[1] as unknown as [string, RequestInit];
      expect(JSON.parse(String(init.body))).toStrictEqual({ text: TEXT });
      await new Promise((r) => setTimeout(r, 50));
      expect(fetchSpy).toHaveBeenCalledTimes(2);
      expect(box.value).toBe(TEXT);
    } finally {
      rendered.unmount();
      queryClient.clear();
    }
  });
});

// ------------------------------------------------------------------------------------------------ M2 bn-a: hội thoại đã dọn (410)

describe("M2: GET ticket 410 conversation_purged → câu chính sách lưu trữ, dừng polling", () => {
  it("410 → tiêu đề đúng câu ĐP chốt, không 'Chưa tải được', không alert; chỉ 1 lần GET (không hỏi lại)", async () => {
    const page = mountTicket(() => json(410, { detail: "conversation_purged" }));
    try {
      const heading = await screen.findByRole("heading", { name: PURGED_TEXT });
      expect(heading).toBeTruthy();
      expect(PURGED_TEXT).toBe("Nội dung hội thoại đã được dọn theo chính sách lưu trữ.");
      expect(screen.queryByText("Chưa tải được yêu cầu.")).toBeNull();
      expect(screen.queryByRole("alert")).toBeNull();
      expect(document.body.textContent).not.toMatch(/410|conversation_purged/);
      await new Promise((r) => setTimeout(r, 2500));
      const gets = (fetch as unknown as { mock: { calls: unknown[][] } }).mock.calls.filter((c) => c[0] === `/api/tickets/${ID}`);
      expect(gets).toHaveLength(1);
    } finally {
      page.done();
    }
  });
});

// ------------------------------------------------------------------------------------------------ Q13b (D-79): "Hỏi tiếp"
describe("Q13b: ticket đã kết thúc + can_follow_up → ô 'Hỏi tiếp về yêu cầu này' tạo ticket MỚI kèm follows_ticket_id", () => {
  const NEW_ID = "1111f300-6bb8-4cd1-8366-a6dcb8a17655";
  const closed = (over: Partial<TicketView> = {}) =>
    view({ status: "S_ESCALATED", waiting_for: null, final_state: "S_ESCALATED", exit_code: "E3", conversation: [], ...over });

  function mount(ticket: TicketView) {
    const calls: { method: string; url: string; body: string | null }[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init: RequestInit = {}) => {
        const method = init.method ?? "GET";
        calls.push({ method, url, body: typeof init.body === "string" ? init.body : null });
        if (method === "POST" && url === "/api/tickets") return json(202, { ticket_id: NEW_ID, status: "S_NEW", notices: [] });
        if (method === "GET" && url === `/api/tickets/${ID}`) return json(200, ticket);
        if (method === "GET" && url === `/api/tickets/${NEW_ID}`)
          return json(200, view({ ticket_id: NEW_ID, status: "S_DIAGNOSING", waiting_for: null, conversation: [] }));
        return json(404, { detail: "not_found" });
      }),
    );
    const queryClient = new QueryClient();
    const r = render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={[`/chat/${ID}`]}>
          <Routes>
            <Route path="/chat/:ticketId" element={<ChatRoute />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    return {
      calls,
      done: () => {
        r.unmount();
        queryClient.clear();
      },
    };
  }

  it("can_follow_up=true → ô mở; gửi → 1 POST /api/tickets {text, follows_ticket_id} → sang ticket mới", async () => {
    const page = mount(closed({ can_follow_up: true }));
    try {
      const box = (await screen.findByLabelText(FOLLOW_UP_LABEL)) as HTMLTextAreaElement;
      expect(box.disabled).toBe(false);
      expect(screen.getByTestId("final-note")).toBeTruthy(); // nút "Tạo yêu cầu mới" vẫn còn
      fireEvent.change(box, { target: { value: "  vẫn chưa được  " } });
      fireEvent.click(screen.getByRole("button", { name: "Gửi" }));
      await waitFor(() => expect(page.calls.filter((c) => c.method === "POST")).toHaveLength(1));
      const post = page.calls.find((c) => c.method === "POST")!;
      expect(post.url).toBe("/api/tickets");
      expect(JSON.parse(post.body ?? "null")).toStrictEqual({ text: "vẫn chưa được", follows_ticket_id: ID });
      await waitFor(() => expect(page.calls.some((c) => c.method === "GET" && c.url === `/api/tickets/${NEW_ID}`)).toBe(true));
      expect(sessionTickets.getSnapshot().some((t) => t.ticket_id === NEW_ID)).toBe(true);
    } finally {
      page.done();
    }
  });

  it.each([
    ["false", { can_follow_up: false }],
    ["thiếu khoá (backend cũ / cờ tắt)", {}],
  ])("can_follow_up %s → không có ô nhập (như trước lô)", async (_name, over) => {
    const page = mount(closed(over as Partial<TicketView>));
    try {
      await screen.findByTestId("final-note");
      expect(screen.queryByLabelText(FOLLOW_UP_LABEL)).toBeNull();
      expect(screen.queryByRole("button", { name: "Gửi" })).toBeNull();
    } finally {
      page.done();
    }
  });
});

describe("B20 terminal row is not a settled conversation", () => {
  it("keeps updating until the final notice arrives; then shows one final panel", async () => {
    let released = false;
    const notice = "Đã chuyển yêu cầu để kỹ thuật viên kiểm tra.";
    const calls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === `/api/tickets/${ID}`) {
        calls.push(url);
        return json(200, view({
          status: "S_ESCALATED", final_state: "S_ESCALATED", exit_code: "E1", waiting_for: null,
          settled: released, display_status: released ? "it_waiting" : "processing",
          conversation: released ? [{ role: "assistant", kind: "escalation", text: notice }] : [],
          closed_at: "2026-09-30T13:00:00Z",
        }));
      }
      return json(404, { detail: "not_found" });
    }));
    const client = new QueryClient();
    const { unmount } = render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[ `/chat/${ID}` ]}>
          <Routes><Route path="/chat/:ticketId" element={<ChatRoute />} /></Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    try {
      await screen.findByText("Đang cập nhật yêu cầu");
      expect(screen.queryByTestId("final-note")).toBeNull();
      expect(screen.queryByRole("button", { name: "Đã ổn" })).toBeNull();
      released = true;
      await waitFor(() => expect(screen.getByText("Chờ kỹ thuật viên")).toBeTruthy(), { timeout: 5_000 });
      expect(screen.getByText(notice)).toBeTruthy();
      expect(screen.getAllByTestId("final-note")).toHaveLength(1);
      expect(calls.length).toBeGreaterThan(1);
    } finally {
      unmount();
      client.clear();
      vi.unstubAllGlobals();
    }
  });
});

describe("GET definitive refusal vs retryable read error after an authorized conversation", () => {
  it.each([401, 403, 404, 410, 503])("refetch %s does not expose stale controls after definitive denial", async (status) => {
    let failed = false;
    const answer = "Kết quả kiểm tra riêng của yêu cầu";
    const page = mountTicket(() => failed
      ? json(status, { detail: status === 410 ? "conversation_purged" : "not_found" })
      : json(200, view({ status: "S_CONFIRMING", waiting_for: "confirm", conversation: [{ role: "assistant", kind: "answer", text: answer }] })));
    try {
      await screen.findByText(answer);
      expect(screen.getByRole("button", { name: "Đã ổn" })).toBeTruthy();
      failed = true;
      await page.client.refetchQueries({ queryKey: ["ticket", ID], exact: true });
      if (status === 503) {
        await screen.findByText("Tạm mất kết nối tới máy chủ — đang thử lại…");
        expect(screen.getByText(answer)).toBeTruthy();
        expect(screen.getByRole("button", { name: "Đã ổn" })).toBeTruthy();
      } else {
        const title = status === 401 ? "Phiên đăng nhập đã hết." : status === 403 ? "Bạn không còn quyền xem yêu cầu này." : status === 404 ? "Không tìm thấy yêu cầu này." : PURGED_TEXT;
        await screen.findByRole("heading", { name: title });
        expect(screen.queryByText(answer)).toBeNull();
        expect(screen.queryByRole("button", { name: "Đã ổn" })).toBeNull();
        expect(screen.queryByText("Tạm mất kết nối tới máy chủ — đang thử lại…")).toBeNull();
      }
    } finally { page.done(); }
  });
});

it("definitive denial persists through 503 and remount; only valid GET for same ticket restores fresh controls", async () => {
  const old = "Nội dung cũ phải ẩn";
  const fresh = "Nội dung mới đã được phép xem";
  let status = 200;
  let answer = old;
  const respond = () => status === 200
    ? json(200, view({ status: "S_CONFIRMING", waiting_for: "confirm", conversation: [{ role: "assistant", kind: "answer", text: answer }] }))
    : json(status, { detail: "not_found" });
  let page = mountTicket(respond);
  const client = page.client;
  const refetch = () => client.refetchQueries({ queryKey: ["ticket", ID], exact: true });
  try {
    await screen.findByText(old);
    status = 403; await refetch();
    await screen.findByRole("heading", { name: "Bạn không còn quyền xem yêu cầu này." });
    status = 503; await refetch();
    await screen.findByRole("heading", { name: "Bạn không còn quyền xem yêu cầu này." });
    expect(screen.queryByText(old)).toBeNull();
    expect(screen.queryByRole("button", { name: "Đã ổn" })).toBeNull();
    page.unmount();
    page = mountTicket(respond, client);
    await screen.findByRole("heading", { name: "Bạn không còn quyền xem yêu cầu này." });
    expect(screen.queryByText(old)).toBeNull();
    expect(screen.queryByRole("button", { name: "Đã ổn" })).toBeNull();
    answer = fresh; status = 200; await refetch();
    await screen.findByText(fresh);
    expect(screen.queryByText(old)).toBeNull();
    expect(screen.getByRole("button", { name: "Đã ổn" })).toBeTruthy();
  } finally { page.done(); }
});

it("denial marker cannot block a different ticket identity", async () => {
  const other = "ticket-new";
  let page = mountTicket(() => json(403, { detail: "forbidden" }));
  const client = page.client;
  try {
    await screen.findByRole("heading", { name: "Bạn không còn quyền xem yêu cầu này." });
    page.unmount();
    page = mountTicket(() => json(200, view({ ticket_id: other, conversation: [{ role: "assistant", kind: "question", text: "Câu mới được phép đọc" }] })), client, other);
    await screen.findByText("Câu mới được phép đọc");
  } finally { page.done(); }
});

describe("Strict: người gửi có thể hủy yêu cầu đang chờ IT duyệt", () => {
  const pending = (over: Partial<TicketView> = {}) => view({
    status: "S_PENDING_APPROVAL", waiting_for: "approval", conversation: [], ...over,
  });

  it("chỉ gửi một tin hủy, không tự duyệt và không mở ô nhập tùy ý", async () => {
    let withdrawn = false;
    const posts: { url: string; body: unknown }[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit = {}) => {
      if (init.method === "POST") {
        posts.push({ url, body: JSON.parse(String(init.body)) });
        withdrawn = true;
        return json(202, { ticket_id: ID, status: "accepted", notices: [] });
      }
      if (url !== `/api/tickets/${ID}`) return json(404, { detail: "not_found" });
      return json(200, pending(withdrawn
        ? { status: "S_REJECTED", final_state: "S_REJECTED", waiting_for: null, strict_can_withdraw: false }
        : { strict_can_withdraw: true }));
    }));
    const client = new QueryClient();
    const page = render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[`/chat/${ID}`]}>
          <Routes><Route path="/chat/:ticketId" element={<ChatRoute />} /></Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    try {
      const withdraw = await screen.findByRole("button", { name: "Hủy yêu cầu này" });
      expect((screen.getByLabelText("Tin nhắn") as HTMLTextAreaElement).disabled).toBe(true);
      fireEvent.click(withdraw);
      await waitFor(() => expect(posts).toHaveLength(1));
      expect(posts[0]).toStrictEqual({ url: `/api/tickets/${ID}/messages`, body: { text: "HỦY YÊU CẦU" } });
      await waitFor(() => expect(screen.queryByRole("button", { name: "Hủy yêu cầu này" })).toBeNull());
    } finally {
      page.unmount();
      client.clear();
      vi.unstubAllGlobals();
    }
  });

  it.each([undefined, false])("chế độ cũ (%s) không hiện nút hủy", async (strict_can_withdraw) => {
    const page = mountTicket(() => json(200, pending({ strict_can_withdraw })));
    try {
      await screen.findByText("Yêu cầu cần IT duyệt trước khi thực hiện.");
      expect(screen.queryByRole("button", { name: "Hủy yêu cầu này" })).toBeNull();
    } finally {
      page.done();
      vi.unstubAllGlobals();
    }
  });

  it("không hiện nút hủy chỉ vì nhãn trạng thái cũ còn approval", async () => {
    const page = mountTicket(() => json(200, pending({
      waiting_for: null, display_status: "approval", strict_can_withdraw: true,
    })));
    try {
      await screen.findByText("Yêu cầu cần IT duyệt trước khi thực hiện.");
      expect(screen.queryByRole("button", { name: "Hủy yêu cầu này" })).toBeNull();
    } finally {
      page.done();
      vi.unstubAllGlobals();
    }
  });
});

describe("Lựa chọn mục đích: đặt ngay dưới câu hỏi hiện tại", () => {
  const nonce = "0123456789ab";
  const mode = { role: "assistant", kind: "question", origin: "need_choice",
    text: `Bạn muốn được hướng dẫn hay thực hiện?\nLựa chọn: HƯỚNG DẪN ${nonce} | THỰC HIỆN ${nonce}`, needs: "answer" };

  it.each([
    ["Hướng dẫn", "HƯỚNG DẪN"],
    ["Thực hiện", "THỰC HIỆN"],
  ])("%s: thẻ nằm cùng câu hỏi, không tự chọn, gửi đúng nonce một lần", async (label, command) => {
    const posts: unknown[] = [];
    let replied = false;
    vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit = {}) => {
      if (url === `/api/tickets/${ID}/messages` && init.method === "POST") {
        posts.push(JSON.parse(String(init.body)));
        replied = true;
        return json(202, { ticket_id: ID, status: "accepted", notices: [] });
      }
      if (url === `/api/tickets/${ID}`) return json(200, replied
        ? view({ status: "S_DIAGNOSING", waiting_for: null, conversation: [mode, { role: "user", text: label }] })
        : view({ conversation: [mode] }));
      return json(404, { detail: "not_found" });
    }));
    const client = new QueryClient();
    const page = render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[`/chat/${ID}`]}>
          <Routes><Route path="/chat/:ticketId" element={<ChatRoute />} /></Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    try {
      const question = await screen.findByText("Bạn muốn được hướng dẫn hay thực hiện?");
      const group = screen.getByRole("group", { name: "Lựa chọn của bạn" });
      expect(question.closest('[data-kind="question"]')?.contains(group)).toBe(true);
      expect(screen.getAllByTestId("requester-mode-options")).toHaveLength(1);
      const guide = screen.getByRole("button", { name: "Hướng dẫn" });
      const action = screen.getByRole("button", { name: "Thực hiện" });
      expect(guide.getAttribute("aria-pressed")).not.toBe("true");
      expect(action.getAttribute("aria-pressed")).not.toBe("true");
      expect(document.getElementById(guide.getAttribute("aria-describedby")!)?.textContent).toBe("Xem cách tự xử lý.");
      expect(document.getElementById(action.getAttribute("aria-describedby")!)?.textContent).toBe("Nhờ hệ thống xử lý.");
      expect(posts).toHaveLength(0);
      fireEvent.click(screen.getByRole("button", { name: label }));
      await waitFor(() => expect(posts).toStrictEqual([{ text: `${command} ${nonce}` }]));
      await waitFor(() => expect(screen.queryByTestId("requester-mode-options")).toBeNull());
      expect(screen.getByText("Bạn muốn được hướng dẫn hay thực hiện?")).toBeTruthy();
    } finally {
      page.unmount(); client.clear(); vi.unstubAllGlobals();
    }
  });

  it("preview xác nhận nằm ngay trong thẻ riêng; câu hỏi mode cũ không có nút", async () => {
    const preview = { role: "assistant", kind: "question", origin: "action_consent", needs: "answer",
      text: `Xác nhận trước khi thực hiện\nXem thao tác AD.\nLựa chọn: XÁC NHẬN ${nonce} | HỦY ${nonce}` };
    const page = mountTicket(() => json(200, view({ conversation: [mode, { role: "user", text: "Thực hiện" }, preview] })));
    try {
      const confirmation = await screen.findByRole("button", { name: "Đúng, thực hiện" });
      expect(screen.queryByTestId("requester-mode-options")).toBeNull();
      expect(screen.getByRole("button", { name: "Không đúng, hủy" })).toBeTruthy();
      expect(confirmation.closest('[data-testid="requester-confirmation-preview"]')).toBeTruthy();
      expect(screen.getAllByTestId("requester-confirmation-actions")).toHaveLength(1);
    } finally { page.done(); vi.unstubAllGlobals(); }
  });
});

describe("Thẻ preview: xác nhận và hủy gửi đúng nonce, không tự thực hiện", () => {
  const nonce = "0123456789ab";
  const lead = "Xác nhận trước khi thực hiện\nCấp quyền full trong 30 ngày cho nv001 tại thư mục finance/public-reports.\nNgười yêu cầu: nv001. Sau xác nhận, hệ thống còn phải xin IT duyệt; chưa tự thực hiện.\nChưa có thao tác nào được thực hiện. Nếu thông tin không đúng, hãy hủy và tạo yêu cầu mới.";
  const preview = { role: "assistant", kind: "question", origin: "action_consent", needs: "answer", text: `${lead}\nLựa chọn: XÁC NHẬN ${nonce} | HỦY ${nonce}` };
  it.each([["Đúng, thực hiện", "XÁC NHẬN"], ["Không đúng, hủy", "HỦY"]])("%s", async (label, command) => {
    const posts: unknown[] = []; let replied = false;
    vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit = {}) => {
      if (url === `/api/tickets/${ID}/messages` && init.method === "POST") {
        posts.push(JSON.parse(String(init.body))); replied = true; return json(202, { ticket_id: ID, status: "accepted", notices: [] });
      }
      if (url === `/api/tickets/${ID}`) return json(200, replied
        ? view({ status: "S_DIAGNOSING", waiting_for: null, conversation: [preview, { role: "user", text: label }] })
        : view({ conversation: [preview] }));
      return json(404, { detail: "not_found" });
    }));
    const client = new QueryClient();
    const page = render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[`/chat/${ID}`]}><Routes><Route path="/chat/:ticketId" element={<ChatRoute />} /></Routes></MemoryRouter></QueryClientProvider>);
    try {
      const card = await screen.findByTestId("requester-confirmation-preview");
      expect(card.getAttribute("data-canonical-lead")).toBe(lead);
      expect(screen.getByText("Toàn quyền (full)")).toBeTruthy();
      expect(screen.getByText("Bước tiếp theo: IT phê duyệt")).toBeTruthy();
      expect(screen.getByText("finance/public-reports")).toBeTruthy();
      const button = screen.getByRole("button", { name: label });
      expect(card.contains(button)).toBe(true);
      expect(posts).toHaveLength(0);
      fireEvent.click(button);
      await waitFor(() => expect(posts).toStrictEqual([{ text: `${command} ${nonce}` }]));
      await waitFor(() => expect(screen.queryByTestId("requester-confirmation-actions")).toBeNull());
      expect(card).toBeTruthy();
    } finally { page.unmount(); client.clear(); vi.unstubAllGlobals(); }
  });
});

describe("Strict smart choice in active chat", () => {
  const nonce="0123456789ab";
  const multi={role:"assistant",kind:"question",origin:"strict_multi_choice",text:`Bạn gửi hai việc. Chỉ chọn một việc cho yêu cầu này; việc còn lại cần tạo yêu cầu mới. Chưa thực hiện thao tác nào.\n1. Đặt lại mật khẩu AD\n2. cài Zoom trên máy LAP-0342\nChọn: CHỌN 1 ${nonce} | CHỌN 2 ${nonce}`};
  const device={role:"assistant",kind:"question",origin:"smart_scope_hint",text:"Mình đã tra thiết bị thuộc tài khoản của bạn. Chọn số để xác định máy:\n1. LAP-0417 (đã đăng ký)\n2. PC-0977 (chưa đăng ký)\nTrả lời bằng số hoặc nhập giá trị chính xác theo mẫu bên dưới.\nChỉ bổ sung thông tin còn thiếu theo mẫu; không đổi thông tin cũ.\nMã máy: LAP-1234\nCó thể chỉ nhập một giá trị đúng.\nMuốn đổi yêu cầu: tạo yêu cầu mới."};
  it.each([
    [multi,"Chọn 2: cài Zoom trên máy LAP-0342",`CHỌN 2 ${nonce}`,false],
    [device,"Chọn 1: Máy có mã kết thúc 0417, đã đăng ký","1",true],
    [device,null,"Mã máy: LAP-0417",true],
  ] as const)("only sends exact selection or manual input; hides stale controls", async (question,label,command,manual) => {
    const posts:unknown[]=[]; let sent=false;
    vi.stubGlobal("fetch",vi.fn(async (url:string, init:RequestInit={}) => {
      if(url===`/api/tickets/${ID}/messages` && init.method==="POST"){
        posts.push(JSON.parse(String(init.body))); sent=true;
        return json(202,{ticket_id:ID,status:"accepted",notices:[]});
      }
      if(url===`/api/tickets/${ID}`) return json(200,sent?view({status:"S_DIAGNOSING",waiting_for:null,conversation:[question,{role:"user",text:"Đã chọn"}]}):view({conversation:[question]}));
      return json(404,{detail:"not_found"});
    }));
    const client=new QueryClient();
    const page=render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[`/chat/${ID}`]}><Routes><Route path="/chat/:ticketId" element={<ChatRoute/>}/></Routes></MemoryRouter></QueryClientProvider>);
    try{
      const card=await screen.findByTestId("requester-scope-options");
      expect(card.closest('[data-kind="question"]')).toBeTruthy();
      expect(screen.queryByLabelText("Trả lời")!==null).toBe(manual);
      expect(posts).toHaveLength(0);
      if(label) fireEvent.click(screen.getByRole("button",{name:label}));
      else {fireEvent.change(screen.getByLabelText("Trả lời"),{target:{value:command}});fireEvent.click(screen.getByRole("button",{name:"Gửi"}));}
      await waitFor(()=>expect(posts).toStrictEqual([{text:command}]));
      await waitFor(()=>expect(screen.queryAllByRole("button",{name:/^Chọn [12]:/})).toHaveLength(0));
    }finally{page.unmount();client.clear();vi.unstubAllGlobals();}
  });
});


describe("Business UX: feedback không phải rào cản hỏi việc khác", () => {
  it.each([
    ["answer", "câu trả lời đủ thông tin"],
    ["result", "kết quả đáp ứng yêu cầu"],
  ])("%s: copy đúng bản chất, có link hỏi khác không tự đánh giá", async (kind, hint) => {
    const page=mountTicket(()=>json(200,view({status:"S_CONFIRMING",waiting_for:"confirm",conversation:[{role:"assistant",kind,text:"Thông tin cung cấp"}]})));
    try {
      await screen.findByText("Thông tin cung cấp");
      expect(screen.getByText(new RegExp(hint))).toBeTruthy();
      const other=screen.getByRole("link",{name:"Hỏi câu khác (tạo yêu cầu mới)"});
      expect(other.getAttribute("href")).toBe("/chat");
      expect(screen.getByRole("button",{name:"Đã ổn"})).toBeTruthy();
      expect(screen.getByRole("button",{name:"Chưa ổn"})).toBeTruthy();
      expect(screen.queryByRole("button",{name:"Gửi"})).toBeNull();
      fireEvent.click(other);
      expect(vi.mocked(fetch).mock.calls.filter(([,init])=>init?.method==="POST")).toHaveLength(0);
    }finally{page.done();}
  });
  it("ticket đóng + can_follow_up mới giải thích rõ yêu cầu liên quan",async()=>{
    const page=mountTicket(()=>json(200,view({status:"S_RESOLVED",final_state:"S_RESOLVED",waiting_for:null,can_follow_up:true})));
    try{
      await screen.findByText("Bạn có thể hỏi tiếp ở ô bên dưới. Hệ thống sẽ tạo một yêu cầu mới có liên quan; yêu cầu đã đóng được giữ nguyên.");
      expect(screen.getByLabelText(FOLLOW_UP_LABEL)).toBeTruthy();
    }finally{page.done();}
  });
});


it("verified fact read uses information feedback wording, unknown result stays neutral",async()=>{
  const page=mountTicket(()=>json(200,view({status:"S_CONFIRMING",waiting_for:"confirm",conversation:[{role:"assistant",kind:"result",origin:"strict_fact_read",text:"Thông tin đã kiểm tra"}]})));
  try{
    await screen.findByText("Câu trả lời trên đã đủ thông tin bạn cần chưa?");
    expect(screen.queryByText("Kết quả trên đã đáp ứng yêu cầu của bạn chưa?")).toBeNull();
    expect(screen.getByRole("link",{name:"Hỏi câu khác (tạo yêu cầu mới)"})).toBeTruthy();
    expect(screen.getByRole("button",{name:"Đã ổn"})).toBeTruthy();
  }finally{page.done();}
});

describe("Info feedback pill (presentation only)", () => {
  const INFORMATION = "Chờ bạn phản hồi thông tin";
  const GENERIC = "Chờ bạn xác nhận kết quả";
  const cases = [
    ["answer", undefined, null, INFORMATION],
    ["answer", undefined, "result_confirmation", INFORMATION],
    ["result", "strict_fact_read", null, INFORMATION],
    ["result", "strict_fact_read", "result_confirmation", INFORMATION],
    ["result", undefined, null, GENERIC],
    ["result", undefined, "result_confirmation", GENERIC],
  ] as const;

  it.each(cases)("%s (%s), display_status=%s → %s", async (kind, origin, display_status, label) => {
    const page = mountTicket(() => json(200, view({
      status: "S_CONFIRMING",
      waiting_for: "confirm",
      display_status,
      conversation: [{ role: "assistant", kind, origin, text: "Thông tin cung cấp" }],
    })));
    try {
      await screen.findByText("Thông tin cung cấp");
      expect((await screen.findByText(label)).getAttribute("role")).toBe("status");
      expect(screen.queryByText(label === INFORMATION ? GENERIC : INFORMATION)).toBeNull();
      expect(screen.getByText(label === INFORMATION
        ? "Câu trả lời trên đã đủ thông tin bạn cần chưa?"
        : "Kết quả trên đã đáp ứng yêu cầu của bạn chưa?")).toBeTruthy();
      expect(screen.getByRole("button", { name: "Đã ổn" })).toBeTruthy();
      expect(screen.getByRole("button", { name: "Chưa ổn" })).toBeTruthy();
      expect(screen.getByRole("link", { name: "Hỏi câu khác (tạo yêu cầu mới)" })).toBeTruthy();
      expect(screen.queryByRole("button", { name: "Gửi" })).toBeNull();
      expect(vi.mocked(fetch).mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(0);
    } finally { page.done(); }
  });

  // Replay the saved literal outputs from the previously verified synthetic lookups. This is an offline DOM test, not a new provider run.
  it.each([
    ["kiểm tra hộ PDFView đã cài chưa để em mở file", "Mình đã kiểm tra: PDFView (phiên bản 1.0) có sẵn trên máy LAP-0342. Mình chưa cài lại. Bạn có thể tìm tên ứng dụng trong menu Start. Mình chưa kiểm tra giấy phép hay lỗi khi mở ứng dụng."],
    ["máy của tôi có ứng dụng Zoom chưa", "Mình đã kiểm tra: Zoom (phiên bản 6.1) có sẵn trên máy LAP-0342. Mình chưa cài lại. Bạn có thể tìm tên ứng dụng trong menu Start. Mình chưa kiểm tra giấy phép hay lỗi khi mở ứng dụng."],
  ])("renders the verified literal reply without new provider calls: %s", async (request_text, text) => {
    const page = mountTicket(() => json(200, view({
      request_text, status: "S_CONFIRMING", waiting_for: "confirm", display_status: "result_confirmation",
      conversation: [{ role: "assistant", kind: "result", origin: "strict_fact_read", text }],
    })));
    try {
      await screen.findByText(text);
      expect(screen.getByRole("log").textContent).toBe(text);
      expect((await screen.findByText(INFORMATION)).getAttribute("role")).toBe("status");
      expect(screen.queryByText(GENERIC)).toBeNull();
      expect(vi.mocked(fetch).mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(0);
    } finally { page.done(); }
  });

  it("a closed informational request retains its closed label", async () => {
    const page = mountTicket(() => json(200, view({
      status: "S_RESOLVED", final_state: "S_RESOLVED", waiting_for: null,
      display_status: "resolved", conversation: [{ role: "assistant", kind: "answer", text: "Thông tin cung cấp" }],
    })));
    try {
      expect((await screen.findByText("Đã giải quyết")).getAttribute("role")).toBe("status");
      expect(screen.queryByText(INFORMATION)).toBeNull();
      expect(vi.mocked(fetch).mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(0);
    } finally { page.done(); }
  });
});

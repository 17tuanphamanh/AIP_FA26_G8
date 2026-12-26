import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, it, vi } from "vitest";
import type { Review } from "../../api/riskReviews.ts";
import type { Me } from "../../api/types.ts";
import { AuthContext } from "../../auth/context.ts";
import { RequirePerm } from "../../auth/RequireAuth.tsx";
import { demoReviews } from "../../mocks/fixtures/riskReviews.ts";
import { RiskReviews } from "./RiskReviews.tsx";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

function mount(role: Me["role"], fetch = vi.fn()) {
  vi.stubGlobal("fetch", fetch);
  const me = { role, user_id: "u", permissions: ["l1", "manager"].includes(role) ? ["risk:review"] : ["approval:decide"] };
  render(<MemoryRouter><QueryClientProvider client={new QueryClient()}>
    <AuthContext.Provider value={{ state: {status: "signedIn", me}, signIn: vi.fn(), signOut: vi.fn() }}>
      <RequirePerm perm="risk:review"><RiskReviews /></RequirePerm>
    </AuthContext.Provider>
  </QueryClientProvider></MemoryRouter>);
  return fetch;
}

it.each(["employee", "l2"] as const)("blocks %s even with approval permission", role => {
  const fetch = mount(role);
  expect(screen.getByText("Lỗi 403")).toBeTruthy();
  expect(fetch).not.toHaveBeenCalled();
});

it("claims the displayed version, binds only known items and reloads on 202", async () => {
  const mock = demoReviews(false);
  const before = await mock.list();
  const claimed = await mock.claim(1, {version:1});
  const after = await mock.list();
  after.items[0]!.items.push({id:"N1",source:"l1",kind:"note",state:"unknown",expires_at:null});
  const fetch = mount("l1", vi.fn().mockResolvedValueOnce(Response.json(before))
    .mockResolvedValueOnce(Response.json(claimed)).mockResolvedValueOnce(Response.json(after))
    .mockResolvedValueOnce(Response.json({review_id:1,ticket_id:"DEMO-M5-1",status:"accepted"},{status:202}))
    .mockResolvedValueOnce(Response.json({...after, items:[]})));
  fireEvent.click(await screen.findByText("DEMO-M5-1"));
  expect(screen.getByText(/Chỉ tham khảo.*4\/5/)).toBeTruthy();
  fireEvent.click(screen.getByText("Nhận hồ sơ"));
  const button = await screen.findByText("Gửi xác minh");
  expect(fetch.mock.calls[1]![0]).toBe("/api/risk-reviews/1/claim");
  expect(JSON.parse(fetch.mock.calls[1]![1].body)).toEqual({version:1});
  expect(screen.getAllByRole("combobox")).toHaveLength(2);
  fireEvent.change(screen.getByLabelText("Tài nguyên cho F2"), {target:{value:"R"}});
  expect((button as HTMLButtonElement).disabled).toBe(true);
  fireEvent.change(screen.getByLabelText("Tài nguyên cho F3"), {target:{value:"S"}});
  fireEvent.click(button);
  await screen.findByText(/202/);
  await waitFor(() => expect(screen.queryByText("DEMO-M5-1")).toBeNull());
  expect(fetch.mock.calls[3]![0]).toBe("/api/risk-reviews/1/verify");
  expect(JSON.parse(fetch.mock.calls[3]![1].body)).toEqual({version:2,dossier_hash:claimed.dossier_hash,
    bindings:[{item_id:"F2",target:"R"},{item_id:"F3",target:"S"}]});
  expect(fetch).toHaveBeenCalledTimes(5);
});

it("allows manager takeover but discards stale details after conflict", async () => {
  const page = await demoReviews(true).list();
  mount("manager", vi.fn().mockResolvedValueOnce(Response.json(page))
    .mockResolvedValueOnce(Response.json({detail:"already_claimed"},{status:409}))
    .mockResolvedValueOnce(Response.json(page)));
  fireEvent.click(await screen.findByText("DEMO-M5-2"));
  expect(screen.getByText(/Chỉ tham khảo.*5\/5/)).toBeTruthy();
  fireEvent.click(screen.getByText("Nhận lại hồ sơ"));
  await screen.findByText(/409/);
  expect(screen.queryByText("Nhận lại hồ sơ")).toBeNull();
});

it("keeps split, null, unavailable and expired cases advisory", async () => {
  mount("l1", vi.fn().mockResolvedValueOnce(Response.json(await demoReviews(false).list())));
  await screen.findByText(/DEMO-M5-7/);
  expect(screen.getByText(/Quá hạn/)).toBeTruthy();
  expect(screen.getByText(/Không có người/)).toBeTruthy();
  expect(screen.getByText(/chủ quy định/)).toBeTruthy();
  fireEvent.click(screen.getByText("DEMO-M5-2"));
  expect(screen.queryByText("Nhận lại hồ sơ")).toBeNull();
  for (const n of [3,4,5,6]) {
    fireEvent.click(screen.getByText("DEMO-M5-" + n));
    expect(screen.getByText(/Không có gợi ý/)).toBeTruthy();
    expect(screen.queryByText("Gửi xác minh")).toBeNull();
  }
  expect(screen.getAllByText(/Hết hạn/)).toHaveLength(2);
});

// B-01: `calls` đếm lần gọi model (có gọi bù), không phải số phiếu. Gợi ý dựa trên lý do + đủ 5 phiếu + đa số khớp gợi ý.
async function adviceOf(over: Partial<Review>) {
  const page = await demoReviews(false).list();
  mount("l1", vi.fn().mockResolvedValueOnce(Response.json({...page, items: [{...page.items[0]!, ...over}]})));
  fireEvent.click(await screen.findByText("DEMO-M5-1"));
  return screen.getByText(/Phiên bản 1/).textContent ?? "";
}

const pending = { reason: "PENDING_CONFIRMATION", calls: 6, votes_approval: 5, votes_escalate_l2: 0, suggested_route: "APPROVAL" } satisfies Partial<Review>;

const shown: { over: Partial<Review>; text: string }[] = [
  { over: pending, text: "Gợi ý phiếu duyệt (5/5 phiếu cùng tuyến)" },
  { over: {...pending, calls: 5}, text: "Gợi ý phiếu duyệt (5/5 phiếu cùng tuyến)" },
  { over: {...pending, votes_approval: 4, votes_escalate_l2: 1}, text: "Gợi ý phiếu duyệt (4/5 phiếu cùng tuyến)" },
  { over: {...pending, calls: 10, votes_approval: 0, votes_escalate_l2: 5, suggested_route: "ESCALATE_L2"}, text: "Gợi ý L2 (5/5 phiếu cùng tuyến)" },
  { over: {...pending, votes_approval: 1, votes_escalate_l2: 4, suggested_route: "ESCALATE_L2"}, text: "Gợi ý L2 (4/5 phiếu cùng tuyến)" },
];

it.each(shown)("keeps the advisory after a transport retry: %j", async ({ over, text }) => {
  const line = await adviceOf(over);
  // Số phiếu chỉ nói các mẫu chọn cùng tuyến, không nói chứng cứ đã gắn đúng tài nguyên.
  expect(line.endsWith(" · Chỉ tham khảo · " + text + " · Liên hệ giữa chứng cứ và tài nguyên chưa được xác minh")).toBe(true);
  expect(screen.getByText("Nhận hồ sơ")).toBeTruthy(); // vẫn chờ L1, gợi ý không thay bước xác minh
  expect(screen.queryByText("Gửi xác minh")).toBeNull();
});

const hidden: Partial<Review>[] = [
  ...["STALE", "INVALID_DATA", "INCOMPLETE", "UNVERIFIED", "MISSING_CONTEXT", "POLICY_GAP", "SPLIT"].map(reason => ({...pending, reason})),
  {...pending, suggested_route: null},
  {...pending, suggested_route: "ESCALATE_L2"},
  {...pending, votes_approval: 3, votes_escalate_l2: 2},
  {...pending, votes_approval: 4, votes_escalate_l2: 0},
  {...pending, votes_approval: null, votes_escalate_l2: null},
  {...pending, votes_approval: 5, votes_escalate_l2: null},
  {...pending, votes_approval: 6, votes_escalate_l2: -1},
  {...pending, votes_approval: 4.5, votes_escalate_l2: 0.5},
];

it.each(hidden)("hides the advisory when reason, votes or route do not hold: %j", async over => {
  const line = await adviceOf(over);
  expect(line).toContain("Không có gợi ý");
  expect(line).not.toContain("Chỉ tham khảo");
  expect(line).not.toContain("phiếu cùng tuyến");
});

it("still shows the vote split after a retry without suggesting a route", async () => {
  const line = await adviceOf({...pending, reason: "SPLIT", votes_approval: 3, votes_escalate_l2: 2, suggested_route: null});
  expect(line).toContain("Không có gợi ý · 3 phiếu duyệt, 2 L2");
});

it("shows flag-off 404", async () => {
  mount("l1", vi.fn().mockResolvedValueOnce(Response.json({detail:"not_found"},{status:404})));
  await screen.findByText(/chưa bật/);
});

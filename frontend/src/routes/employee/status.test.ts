// t18–t20: nhãn trạng thái cho nhân viên (KH mục 5, 4.2) và nhịp polling [Chốt P10 §3.1].
import { describe, expect, it } from "vitest";
import type { HandlingView, TicketView } from "../../api/types.ts";
import {
  BLOCKED_E0_NOTE,
  displayLabel,
  displayTone,
  POLL_HANDLING_MS,
  FINAL_NOTE,
  finalNoteOf,
  HANDLING_TEXT,
  POLICY_REJECTED_NOTE,
  POLL_PROCESSING_MS,
  POLL_WAITING_MS,
  POLL_REQUESTER_CHOICE_MS,
  requesterWaitChoice,
  pollDelay,
  REQUESTER_STOP_LABEL,
  REQUESTER_STOP_NOTE,
  requesterStopOf,
  STATUS_LABEL,
  statusLabel,
  UNKNOWN_STATUS_LABEL,
} from "./status.ts";

// 14 trạng thái — backend/app/domain/states.py ALL_STATES.
const ALL_STATES = [
  "S_NEW", "S_SCREENING", "S_CLASSIFYING", "S_DIAGNOSING", "S_RETRIEVING", "S_CLARIFYING", "S_ASSESSING",
  "S_PENDING_APPROVAL", "S_EXECUTING", "S_CONFIRMING", "S_ESCALATED", "S_RESOLVED", "S_REJECTED", "S_BLOCKED",
];
const FINAL = ["S_RESOLVED", "S_ESCALATED", "S_REJECTED", "S_BLOCKED"];
const WAITING_FOR = ["clarify", "approval", "confirm", "reply", "risk_review"] as const;

describe("trạng thái ticket (nhân viên)", () => {
  it("t18: đủ nhãn cho 14 trạng thái; không nhãn / câu kết thúc nào chứa \"S_\"; trạng thái lạ không lộ mã", () => {
    expect(Object.keys(STATUS_LABEL).sort()).toEqual([...ALL_STATES].sort());
    for (const state of ALL_STATES) {
      expect(statusLabel(state).trim()).not.toBe("");
      expect(statusLabel(state)).not.toContain("S_");
    }
    for (const note of Object.values(FINAL_NOTE)) expect(note).not.toContain("S_");
    expect(statusLabel("S_TRANG_THAI_MOI")).toBe(UNKNOWN_STATUS_LABEL);
    expect(statusLabel(null)).toBe(UNKNOWN_STATUS_LABEL);
    expect(UNKNOWN_STATUS_LABEL).not.toContain("S_");
  });

  it("t19: E0 (S_BLOCKED) chỉ câu trung tính — không \"tấn công | injection | phát hiện | chặn\"", () => {
    const shown = [statusLabel("S_BLOCKED"), FINAL_NOTE.S_BLOCKED];
    expect(shown.every((text) => typeof text === "string" && text.length > 0)).toBe(true);
    for (const text of shown) expect(text).not.toMatch(/tấn công|injection|phát hiện|chặn/i);
  });

  it("kiểm thử 17/11: E0 không bảo 'liên hệ IT' khi bot đã nói đã chuyển IT; có bước xử lý của IT thì hiện bước đó", () => {
    const e0 = { final_state: "S_BLOCKED", close_reason: null, exit_code: "E0" };
    expect(finalNoteOf(e0)).toBe(BLOCKED_E0_NOTE);
    expect(BLOCKED_E0_NOTE).not.toMatch(/tấn công|injection|phát hiện|chặn|liên hệ bộ phận IT/i);
    const waiting = { ticket_id: "t1", stage: "waiting", tier: 2, updated_at: "2026-11-17T10:00:00Z" } as unknown as HandlingView;
    expect(finalNoteOf({ ...e0, handling: [waiting] })).toBe(HANDLING_TEXT.waiting);
    // B1 (phiên/danh tính, không mã thoát) giữ câu cũ
    expect(finalNoteOf({ final_state: "S_BLOCKED", close_reason: "invalid_credentials", exit_code: null })).toBe(FINAL_NOTE.S_BLOCKED);
  });

  it("D-104 R3: luật từ chối (rejected_by_policy) có câu riêng, không mã; người duyệt từ chối giữ câu cũ", () => {
    expect(finalNoteOf({ final_state: "S_REJECTED", close_reason: "rejected_by_policy" })).toBe(POLICY_REJECTED_NOTE);
    expect(POLICY_REJECTED_NOTE).not.toMatch(/không được duyệt|kỹ thuật viên|S_|_/);
    for (const close_reason of [null, "rejected_by_approver"]) {
      expect(finalNoteOf({ final_state: "S_REJECTED", close_reason })).toBe(FINAL_NOTE.S_REJECTED);
    }
    expect(finalNoteOf({ final_state: "S_ESCALATED", close_reason: "rejected_by_policy" })).toBe(FINAL_NOTE.S_ESCALATED);
  });

  it("người gửi tự dừng: chỉ khi S_REJECTED không close_reason / mã thoát và tin trợ lý cuối có origin; không lẫn IT / chính sách", () => {
    const stopMsg = { role: "assistant", origin: "requester_cancelled" } as const;
    const user = { role: "user" } as const;
    const rejected = { final_state: "S_REJECTED", close_reason: null, exit_code: null };
    expect(requesterStopOf(rejected, [user, stopMsg])).toBe("requester_cancelled");
    expect(requesterStopOf(rejected, [{ role: "assistant", origin: "requester_expired" }, user])).toBe("requester_expired");
    expect(requesterStopOf(rejected, [])).toBeUndefined();
    expect(requesterStopOf(rejected, [stopMsg, { role: "assistant" }])).toBeUndefined();
    expect(requesterStopOf(rejected, [{ role: "assistant", origin: "action_consent" }])).toBeUndefined();
    for (const close_reason of ["rejected_by_policy", "rejected_by_approver"]) {
      expect(requesterStopOf({ ...rejected, close_reason }, [stopMsg])).toBeUndefined();
    }
    expect(requesterStopOf({ ...rejected, final_state: "S_ESCALATED" }, [stopMsg])).toBeUndefined();
    expect(requesterStopOf({ ...rejected, exit_code: "E5" }, [stopMsg])).toBeUndefined();

    for (const stop of ["requester_cancelled", "requester_expired"] as const) {
      expect(finalNoteOf(rejected, stop)).toBe(REQUESTER_STOP_NOTE[stop]);
      expect(REQUESTER_STOP_NOTE[stop]).toContain("Chưa có thao tác nào được thực hiện.");
      expect(`${REQUESTER_STOP_LABEL[stop]} ${REQUESTER_STOP_NOTE[stop]}`).not.toMatch(/từ chối|không được duyệt|chính sách|kỹ thuật viên|S_|_/);
    }
    expect(finalNoteOf({ final_state: "S_RESOLVED", close_reason: null }, "requester_cancelled")).toBe(FINAL_NOTE.S_RESOLVED);
  });

  it("t20: nhịp polling — 2 s đang xử lý, 10 s khi waiting_for ≠ null, dừng khi có final_state", () => {
    expect(pollDelay(undefined)).toBe(POLL_PROCESSING_MS); // lần tải đầu
    expect(pollDelay({ final_state: null, waiting_for: null })).toBe(POLL_PROCESSING_MS);
    expect(POLL_PROCESSING_MS).toBe(2_000);
    for (const waiting of WAITING_FOR) expect(pollDelay({ final_state: null, waiting_for: waiting })).toBe(POLL_WAITING_MS);
    expect(POLL_WAITING_MS).toBe(10_000);
    for (const final of FINAL) {
      expect(pollDelay({ final_state: final, waiting_for: null })).toBe(false);
      expect(pollDelay({ final_state: final, waiting_for: "confirm" })).toBe(false); // final thắng waiting_for cũ
    }
  });
});

// t122 (N-PROTO P2): trạng thái do server trả tra theo khoá riêng — khoá prototype = trạng thái lạ.
describe("t122: statusLabel — '__proto__' / 'constructor' / 'toString' → câu chung", () => {
  it("3 khoá prototype → UNKNOWN_STATUS_LABEL (chuỗi); trạng thái hợp lệ giữ nhãn cũ", () => {
    for (const status of ["__proto__", "constructor", "toString"]) expect(statusLabel(status)).toBe(UNKNOWN_STATUS_LABEL);
    expect(statusLabel("S_RESOLVED")).toBe("Đã giải quyết"); // N-NGU (NGU-1): nhãn theo bảng
  });
});

it("business projection: unsettled terminal keeps polling; IT result and risk review have separate meanings", () => {
  const base = { final_state: "S_ESCALATED", waiting_for: null } as const;
  expect(pollDelay({ ...base, settled: false })).toBe(POLL_PROCESSING_MS);
  expect(pollDelay({ ...base, settled: true, display_status: "it_waiting" })).toBe(POLL_HANDLING_MS);
  expect(pollDelay({ ...base, settled: true, display_status: "it_completed" })).toBe(false);
  expect(displayTone("it_completed")).toBe("done");
  expect(displayTone("it_closed")).toBe("closed");
  expect(pollDelay({ final_state: null, waiting_for: null, display_status: "risk_review" })).toBe(POLL_WAITING_MS);
  expect(displayLabel("risk_review")).toBe("Chờ IT xác minh dữ kiện");
  expect(finalNoteOf({ final_state: "S_RESOLVED", close_reason: "resolved_auto_timeout_48h" })).toContain("bạn chưa xác nhận");
});

it("missing durable handling is unknown and recovery polling is bounded", () => {
  const base = { final_state: "S_ESCALATED", waiting_for: null, settled: true, display_status: null, handling: null,
    closed_at: "2026-12-27T00:00:00Z" } as const;
  expect(pollDelay({ ...base, server_now: "2026-12-27T00:00:30Z" })).toBe(5_000);
  expect(pollDelay({ ...base, server_now: "2026-12-27T00:03:00Z" })).toBe(false);
  expect(pollDelay({ ...base, server_now: "2026-12-27T00:03:00Z", display_status: "it_waiting" })).toBe(POLL_HANDLING_MS);
  expect(finalNoteOf({ ...base, close_reason: null })).toContain("chưa có thông tin tiến độ IT");
});


it("chỉ tăng nhịp cho nút xác nhận/choice hiện hành, không cho tin cũ hay câu hỏi thường", () => {
  const nonce = "0123456789ab";
  const choice = {role:"assistant",kind:"question",origin:"need_choice",text:`Bạn muốn được hướng dẫn hay thực hiện?\nLựa chọn: HƯỚNG DẪN ${nonce} | THỰC HIỆN ${nonce}`};
  const consent = {role:"assistant",kind:"question",origin:"action_consent",text:`Xác nhận trước khi thực hiện\nPhạm vi.\nLựa chọn: XÁC NHẬN ${nonce} | HỦY ${nonce}`};
  const b = (over: Record<string,unknown>) => ({final_state:null,waiting_for:"clarify",conversation:[choice],...over}) as unknown as TicketView;
  expect(POLL_REQUESTER_CHOICE_MS).toBe(2500);
  expect(requesterWaitChoice(b({}))).toBe(true);
  expect(requesterWaitChoice(b({conversation:[consent]}))).toBe(true);
  expect(requesterWaitChoice(b({waiting_for:"confirm",conversation:[]}))).toBe(true);
  expect(requesterWaitChoice(b({final_state:"S_RESOLVED"}))).toBe(false);
  expect(requesterWaitChoice(b({waiting_for:"approval"}))).toBe(false);
  expect(requesterWaitChoice(b({waiting_for:null}))).toBe(false);
  expect(requesterWaitChoice(b({conversation:[choice,{role:"user",text:"Đã chọn"}]}))).toBe(false);
  expect(requesterWaitChoice(b({conversation:[{role:"assistant",kind:"question",text:"Bạn nhập mã máy"}]}))).toBe(false);
  expect(requesterWaitChoice(undefined)).toBe(false);
});

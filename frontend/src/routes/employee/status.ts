// Trạng thái ticket cho NHÂN VIÊN (KH mục 5, 4.2): nhãn thường, KHÔNG BAO GIỜ hiện mã `S_*`; E0 (`S_BLOCKED`) chỉ câu
// trung tính, không chữ nào gợi ý đã phát hiện tấn công [Chốt 7.1]. 14 trạng thái: backend/app/domain/states.py. 4 trạng thái
// kết thúc đổi theo bảng từ ngữ ĐP 26/10 23:10 (NGU-1: "Đã giải quyết", "Đã chuyển kỹ thuật viên", "Chờ IT duyệt", "Bị từ chối").
import type { DisplayStatus } from "../../api/contracts-tam.ts";
import type { HandlingView, RequesterStop, TicketView } from "../../api/types.ts";
import { normalizeConversation, parseRequesterChoice, type Message } from "../../components/messages.ts";
import { ownEntry } from "../../lib/lookup.ts";

export const STATUS_LABEL: Readonly<Record<string, string>> = {
  S_NEW: "Đang tiếp nhận yêu cầu",
  S_SCREENING: "Đang tiếp nhận yêu cầu",
  S_CLASSIFYING: "Đang tiếp nhận yêu cầu",
  S_DIAGNOSING: "Đang kiểm tra hệ thống",
  S_RETRIEVING: "Đang tra cứu hướng dẫn",
  S_ASSESSING: "Đang đánh giá yêu cầu",
  S_EXECUTING: "Đang thực hiện",
  S_CLARIFYING: "Cần bạn bổ sung thông tin",
  S_PENDING_APPROVAL: "Chờ IT duyệt",
  S_CONFIRMING: "Chờ bạn xác nhận kết quả",
  S_ESCALATED: "Đã chuyển kỹ thuật viên",
  S_RESOLVED: "Đã giải quyết",
  S_REJECTED: "Bị từ chối",
  S_BLOCKED: "Yêu cầu này không thể xử lý tự động",
};

/** Trạng thái lạ (backend thêm sau) → câu chung, không lộ mã. */
export const UNKNOWN_STATUS_LABEL = "Đang xử lý yêu cầu";

export function statusLabel(status: string | null | undefined): string {
  return (status && ownEntry(STATUS_LABEL, status, "")) || UNKNOWN_STATUS_LABEL;
}

export const DISPLAY_LABEL: Readonly<Record<DisplayStatus, string>> = {
  processing: "Đang cập nhật yêu cầu",
  clarification: "Cần bạn bổ sung thông tin",
  requester_confirmation: "Chờ bạn xác nhận thao tác",
  approval: "Chờ IT duyệt",
  risk_review: "Chờ IT xác minh dữ kiện",
  result_confirmation: "Chờ bạn xác nhận kết quả",
  reply: "Cần bạn phản hồi",
  it_waiting: "Chờ kỹ thuật viên",
  it_processing: "IT đang xử lý",
  it_completed: "IT đã xử lý xong",
  it_closed: "IT đã kết thúc xem xét",
  resolved: "Đã giải quyết",
  auto_closed: "Đã đóng do hết thời gian xác nhận",
  policy_denied: "Không được phép theo chính sách",
  rejected: "Bị từ chối",
  cancelled: "Bạn đã hủy yêu cầu",
  expired: "Đã hết thời gian xác nhận",
  blocked: "Yêu cầu này không thể xử lý tự động",
  mixed: "Các ý đã có kết quả",
};
const WAITING_PHASES = new Set<DisplayStatus>([
  "clarification", "requester_confirmation", "approval", "risk_review", "result_confirmation", "reply", "it_waiting", "it_processing",
]);
const DONE_PHASES = new Set<DisplayStatus>(["resolved", "auto_closed", "it_completed"]);
export function displayTone(status: DisplayStatus | null | undefined): Tone | undefined {
  if (!status || !Object.hasOwn(DISPLAY_LABEL, status)) return undefined;
  return status === "processing" ? "processing" : WAITING_PHASES.has(status) ? "waiting" : DONE_PHASES.has(status) ? "done" : "closed";
}
export function displayLabel(status: DisplayStatus | null | undefined): string | undefined {
  return status && Object.hasOwn(DISPLAY_LABEL, status) ? DISPLAY_LABEL[status] : undefined;
}
export const UNKNOWN_HANDLING_LABEL = "Chưa cập nhật tiến độ IT";
export function unknownHandling(view: Pick<TicketView, "final_state" | "exit_code" | "settled" | "display_status">): boolean {
  return view.settled === true && view.display_status === null && (view.final_state === "S_ESCALATED" || view.exit_code === "E0");
}
export function isFinal(view: Pick<TicketView, "final_state" | "settled">): boolean {
  return Boolean(view.final_state) && view.settled !== false;
}

/** Câu dưới hội thoại khi ticket đã kết thúc (B4EmpStates). Nhãn nào không có ở đây → dùng `statusLabel`. */
export const FINAL_NOTE: Readonly<Record<string, string>> = {
  S_RESOLVED: "Yêu cầu đã hoàn tất. Cần thêm gì, bạn tạo yêu cầu mới nhé.",
  S_ESCALATED: "Kỹ thuật viên sẽ liên hệ bạn để hỗ trợ tiếp.",
  S_REJECTED: "Yêu cầu không được duyệt. Lý do (nếu có) nằm trong cuộc trò chuyện ở trên.",
  S_BLOCKED: "Yêu cầu này không thể xử lý tự động. Vui lòng liên hệ bộ phận IT nếu bạn vẫn cần hỗ trợ.",
};

/** D-104 R3: luật từ chối (`close_reason = rejected_by_policy`) — không người nào từ chối, nên không dùng câu "không được duyệt". */
export const POLICY_REJECTED_NOTE = "Yêu cầu không được phép theo chính sách. Lý do nằm trong cuộc trò chuyện ở trên.";

/** Người gửi tự hủy / để hết hạn xác nhận: cũng `S_REJECTED` nhưng không phải IT hay luật từ chối. */
export const REQUESTER_STOP_LABEL: Readonly<Record<RequesterStop, string>> = {
  requester_cancelled: "Bạn đã hủy yêu cầu",
  requester_expired: "Đã hết thời gian xác nhận",
};
export const REQUESTER_STOP_NOTE: Readonly<Record<RequesterStop, string>> = {
  requester_cancelled: "Bạn đã hủy yêu cầu. Chưa có thao tác nào được thực hiện.",
  requester_expired: "Đã hết thời gian xác nhận. Chưa có thao tác nào được thực hiện.",
};

/** Người gửi tự dừng ticket: CHỈ khi `S_REJECTED` không có `close_reason` / mã thoát (người duyệt và luật từ chối luôn có `close_reason`) và
 *  tin trợ lý CUỐI mang `origin` do backend đặt. Không đoán từ chữ. */
export function requesterStopOf(
  view: Pick<TicketView, "final_state" | "close_reason"> & { exit_code?: string | null },
  messages: readonly Pick<Message, "role" | "origin">[],
): RequesterStop | undefined {
  if (view.final_state !== "S_REJECTED" || view.close_reason != null || view.exit_code != null) return undefined;
  const origin = messages.findLast((m) => m.role === "assistant")?.origin;
  return origin === "requester_cancelled" || origin === "requester_expired" ? origin : undefined;
}

/** Kiểm thử 17/11: E0 (B2) — tin của bot đã nói "đã chuyển bộ phận IT kiểm tra… kỹ thuật viên sẽ liên hệ lại" (escalation_templates E0),
 *  câu `FINAL_NOTE.S_BLOCKED` "Vui lòng liên hệ bộ phận IT" mâu thuẫn. Câu trung tính (t19: không chữ nào gợi ý phát hiện tấn công).
 *  S_BLOCKED của B1 (phiên/danh tính, không mã thoát, không chuyển IT) giữ câu cũ. */
export const BLOCKED_E0_NOTE = "Bộ phận IT sẽ kiểm tra yêu cầu này và liên hệ lại bạn nếu cần.";

/** Kiểm thử 12/11: ca đã chuyển kỹ thuật viên mà L2 ĐÃ đóng (`close_reason` của B20 4.3) — câu cũ "Kỹ thuật viên sẽ liên hệ bạn…" không
 *  còn đúng, cuộc trò chuyện cũng không có tin nào (thông báo đóng ca chỉ ở chuông). Câu trung tính, đúng cho cả 3 kết quả đóng và ca
 *  nghi tấn công (như `NEUTRAL_TEXT` của backend/app/api/notifications.py) — không đoán kết quả cụ thể. */
export const L2_CLOSED_NOTE = "Bộ phận IT đã xem xét xong yêu cầu này. Kết quả có trong thông báo (biểu tượng chuông).";
const L2_CLOSE_REASONS: ReadonlySet<string> = new Set(["resolved_after_escalation", "resolved_after_deny_review"]);

// D-99 (17/11): tiến độ xử lý của bộ phận IT (`TicketView.handling`) — câu theo bước, lời nhắn của IT (đã qua cổng ở server) nối sau.
export const HANDLING_TEXT = {
  waiting: "Yêu cầu đang chờ kỹ thuật viên nhận xử lý.",
  claimed2: "Kỹ thuật viên đã nhận yêu cầu và đang xử lý.",
  claimed3: "Trưởng bộ phận IT đã nhận yêu cầu và đang xử lý.",
  raised_it_manager: "Yêu cầu cần Trưởng bộ phận IT quyết định nên kỹ thuật viên đã chuyển lên cấp cao hơn. Kết quả sẽ báo bạn tại đây.",
  raised_vendor: "Yêu cầu cần bộ phận chuyên trách hoặc nhà cung cấp xử lý nên kỹ thuật viên đã chuyển tiếp. Kết quả sẽ báo bạn tại đây.",
  completed: "Bộ phận IT đã xử lý xong yêu cầu này.",
  confirmed_denial: "Bộ phận IT đã xem xét và xác nhận không thực hiện yêu cầu này.",
  reopened_new: "Kỹ thuật viên đã mở lại yêu cầu thành một yêu cầu mới, hệ thống đang xử lý lại từ đầu.",
  reopened: "Kỹ thuật viên đề nghị bạn gửi một yêu cầu mới cho việc này.",
} as const;
export const HANDLING_MESSAGE_PREFIX = "Lời nhắn từ bộ phận IT:";

export function handlingText(h: HandlingView): string {
  let base: string;
  if (h.stage === "waiting") base = HANDLING_TEXT.waiting;
  else if (h.stage === "claimed") base = h.tier === 3 ? HANDLING_TEXT.claimed3 : HANDLING_TEXT.claimed2;
  else if (h.stage === "raised") base = h.raise_target === "vendor" ? HANDLING_TEXT.raised_vendor : HANDLING_TEXT.raised_it_manager;
  else if (h.close_result === "completed") base = HANDLING_TEXT.completed;
  else if (h.close_result === "confirmed_denial") base = HANDLING_TEXT.confirmed_denial;
  else base = h.new_ticket_id ? HANDLING_TEXT.reopened_new : HANDLING_TEXT.reopened;
  const msg = h.stage === "closed" ? h.user_message?.trim() : "";
  return msg ? `${base} ${HANDLING_MESSAGE_PREFIX} ${msg}` : base;
}

/** Câu ở khối kết thúc của ticket lá (ticket cha dùng câu riêng). D-99: ticket đã chuyển IT mà có `handling` → câu theo bước xử lý.
 *  `stop`: kết quả `requesterStopOf` — người gửi tự dừng thì không nói "không được duyệt". */
export function finalNoteOf(
  view: Pick<TicketView, "final_state" | "close_reason"> & { exit_code?: string | null; handling?: HandlingView[] | null; display_status?: TicketView["display_status"]; settled?: TicketView["settled"] },
  stop?: RequesterStop,
): string {
  const state = view.final_state ?? "";
  if (state === "S_RESOLVED" && view.close_reason === "resolved_auto_timeout_48h") return "Đã đóng do hết thời gian xác nhận; bạn chưa xác nhận kết quả.";
  if (state === "S_REJECTED" && stop) return REQUESTER_STOP_NOTE[stop];
  if (state === "S_REJECTED" && view.close_reason == null && view.exit_code == null) {
    if (view.display_status === "cancelled") return REQUESTER_STOP_NOTE.requester_cancelled;
    if (view.display_status === "expired") return REQUESTER_STOP_NOTE.requester_expired;
  }
  const e0 = state === "S_BLOCKED" && view.exit_code === "E0";
  const last = state === "S_ESCALATED" || e0 ? view.handling?.at(-1) : undefined; // E0 cũng là một ca của bộ phận IT
  if (last) return handlingText(last);
  if (unknownHandling({ ...view, exit_code: view.exit_code ?? null })) return "Hệ thống tự động không xử lý tiếp; chưa có thông tin tiến độ IT.";
  if (view.display_status === "it_completed") return HANDLING_TEXT.completed;
  if (view.display_status === "it_closed") return L2_CLOSED_NOTE;
  if (view.display_status === "it_processing") return "Bộ phận IT đang xử lý yêu cầu này.";
  if (state === "S_ESCALATED" && view.close_reason != null && L2_CLOSE_REASONS.has(view.close_reason)) return L2_CLOSED_NOTE;
  if (e0) return BLOCKED_E0_NOTE;
  if (state === "S_REJECTED" && view.close_reason === "rejected_by_policy") return POLICY_REJECTED_NOTE;
  return ownEntry(FINAL_NOTE, state, statusLabel(state));
}

/** D-99: ticket đã kết thúc nhưng bộ phận IT còn đang xử lý (có ca chưa đóng) → hỏi lại chậm để thấy bước mới. */
export const POLL_HANDLING_MS = 30_000;
const handlingOpen = (view: { handling?: HandlingView[] | null }): boolean => !!view.handling?.some((h) => h.stage !== "closed");

/** Màu chấm (KH mục 5): cam = chờ con người, xanh lá = xong, xám = đã chuyển / không xử lý, xanh FPT = đang chạy. */
export type Tone = "processing" | "waiting" | "done" | "closed";

export function statusTone(view: Pick<TicketView, "final_state" | "waiting_for" | "settled" | "display_status"> | undefined): Tone {
  if (view?.final_state && !isFinal(view)) return "processing";
  const projected = displayTone(view?.display_status);
  if (projected) return projected;
  if (view?.final_state) return view.final_state === "S_RESOLVED" ? "done" : "closed";
  if (view?.waiting_for) return "waiting";
  return "processing";
}

export const POLL_PROCESSING_MS = 2_000;
export const POLL_WAITING_MS = 10_000;
export const POLL_REQUESTER_CHOICE_MS = 2_500;

/** Chỉ tăng nhịp đọc cùng ticket đang có nút quyết định của người gửi, để tab khác không giữ CTA cũ.
 * Các câu hỏi văn bản thường, duyệt IT, ticket đã đóng và route khác giữ nhịp hiện có. */
export function requesterWaitChoice(view: TicketView | undefined): boolean {
  if (!view || view.final_state) return false;
  if (view.waiting_for === "confirm") return true; // xác nhận kết quả B19
  if (view.waiting_for !== "clarify") return false;
  const latest = normalizeConversation(view.conversation).at(-1);
  return latest?.role === "assistant" && latest.kind === "question" && parseRequesterChoice(latest.text, latest.origin) !== null;
}

/** Nhịp polling [Chốt P10 §3.1]: 2 s khi đang xử lý, 10 s khi chờ người (`waiting_for ≠ null`), dừng khi kết quả cuối đã ghi xong và IT không còn xử lý. */
export function pollDelay(
  view: (Pick<TicketView, "final_state" | "waiting_for"> & Partial<Pick<TicketView, "settled" | "closed_at" | "server_now" | "exit_code" | "display_status">> & { handling?: HandlingView[] | null }) | undefined,
): number | false {
  if (view?.final_state) {
    if (!isFinal(view)) return POLL_PROCESSING_MS;
    if (handlingOpen(view) || view.display_status === "it_waiting" || view.display_status === "it_processing") return POLL_HANDLING_MS;
    // Escalation row/reply can briefly be absent due a retryable read failure. Only recent closures
    // get a bounded fast recovery; old cases refresh on focus/reconnect rather than polling forever.
    const expectsHandling = view.final_state === "S_ESCALATED" || view.exit_code === "E0";
    const closed = Date.parse(view.closed_at ?? "");
    const now = Date.parse(view.server_now ?? "");
    if (expectsHandling && view.handling == null && Number.isFinite(closed) && Number.isFinite(now) &&
        now >= closed && now - closed < 120_000) return 5_000;
    return false;
  }
  return view?.waiting_for || view?.display_status === "risk_review" || view?.display_status === "approval" ? POLL_WAITING_MS : POLL_PROCESSING_MS;
}

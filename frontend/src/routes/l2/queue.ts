// Hàm thuần cho màn L2 (B4L2Queue, B4L2Detail). Thứ tự hàng đợi: backend ĐÃ sắp theo `priority`, `created_at`,
// `escalation_id` với `priority` lấy từ bảng seed `exit_code_priority` — nguồn duy nhất (B20 §5.1). Frontend KHÔNG sắp
// lại và KHÔNG giữ bảng ưu tiên/nhãn/màu theo mã E nào của riêng mình: chỉ gom các dòng LIÊN TIẾP cùng `priority`.
import { CLOSE_NOTE_MAX, type QueueTier } from "../../api/escalations.ts";
import type { EscalationCloseResult, EscalationQueueItem, HandoffNote } from "../../api/types.ts";
import { labelOf } from "../../lib/lookup.ts";
import { KHAC, maKetThuc } from "../../lib/nhan.ts";
import { FLASH } from "../../components/flash.ts";

/** Nhãn seed có thể kèm phần phụ sau dấu phẩy ("Thường, cần bổ sung KB") → tên nhóm "Thường" + huy hiệu trên dòng. */
export function splitLabel(label: string): { base: string; extra: string | null } {
  const comma = label.indexOf(",");
  if (comma < 0) return { base: label.trim(), extra: null };
  const extra = label.slice(comma + 1).trim();
  return {
    base: label.slice(0, comma).trim(),
    extra: extra ? extra.charAt(0).toLocaleUpperCase("vi") + extra.slice(1) : null,
  };
}

export type QueueGroup = { priority: number; name: string; items: EscalationQueueItem[] };

/** Gom dòng LIÊN TIẾP cùng `priority`, giữ nguyên thứ tự server. Cùng hạng mà khác nhãn (seed: E2 "Hạ tầng", E9 "Lỗi hệ
 *  thống" cùng hạng 4) → tên nhóm nối các nhãn gốc khác nhau theo thứ tự xuất hiện. */
export function groupQueue(items: readonly EscalationQueueItem[]): QueueGroup[] {
  const groups: QueueGroup[] = [];
  for (const item of items) {
    const last = groups.at(-1);
    if (last && last.priority === item.priority) last.items.push(item);
    else groups.push({ priority: item.priority, name: "", items: [item] });
  }
  for (const group of groups) {
    group.name = [...new Set(group.items.map((i) => splitLabel(i.label).base))].join(" / ");
  }
  return groups;
}

/** "chờ N phút" tính từ `created_at` (giờ máy chủ) tới `now` (lần tải hàng đợi gần nhất). Lệch đồng hồ âm → "vừa xong". */
export function waitingText(createdAt: string, now: number): string {
  const created = Date.parse(createdAt);
  if (Number.isNaN(created)) return "";
  const minutes = Math.floor((now - created) / 60_000);
  if (minutes < 1) return "chờ dưới 1 phút";
  if (minutes < 60) return `chờ ${minutes} phút`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `chờ ${hours} giờ`;
  return `chờ ${Math.floor(hours / 24)} ngày`;
}

export const EMPTY_NOTE = "(không có)";
/** Chi tiết: ca không còn trong hàng đợi (đã đóng, hoặc id sai) — P2. */
export const GONE_TEXT = "Ca đã đóng hoặc không còn trong hàng đợi";
/** Chi tiết ca đã đóng (`?status=closed`) không có trong các trang đã tải và không còn trang nào. */
export const CLOSED_GONE_TEXT = "Không tìm thấy ca đã đóng này";
/** Chi tiết: không thấy ca trong các trang ĐÃ tải mà server còn trang (`next_cursor`) → KHÔNG khẳng định là đã đóng. */
export const notLoadedText = (n: number): string => `Không tìm thấy ca trong ${n} ca đã tải`;
export const NOT_LOADED_NOTE = "Ca có thể nằm ở phần chưa tải — bấm “Tải thêm” để tải tiếp danh sách.";

export const HANDOFF_FIELDS: readonly { key: keyof HandoffNote; label: string }[] = [
  { key: "request", label: "Yêu cầu (đã che)" },
  { key: "done_so_far", label: "Hệ thống đã làm" },
  { key: "why_escalated", label: "Lý do chuyển" },
  { key: "next_for_l2", label: "Việc cần làm" },
];

const isRecord = (v: unknown): v is Record<string, unknown> => v !== null && typeof v === "object" && !Array.isArray(v);

/** Một phần của ghi chú bàn giao dưới dạng CHỮ THÔ (không Markdown, không HTML). Thiếu / rỗng / không phải chuỗi → null. */
export function noteText(note: unknown, key: keyof HandoffNote): string | null {
  const value = isRecord(note) ? note[key] : undefined;
  return typeof value === "string" && value.trim() ? value : null;
}

/** Nhãn mở đầu các phần của `why_escalated` (backend `audit/handoff.py::_why` nối các câu bằng một dấu cách). */
const WHY_PART = /\s+(?=(?:Mức ưu tiên|Chi tiết|Đánh giá rủi ro|Người dùng báo|Cờ an ninh):)/u;

/** Mã máy sau dấu "·" (snake_case thường, hoặc HOA có gạch dưới như ESCALATE_L2). Giữ mã ngắn có nghĩa: E0, R21, B8. */
const RAW_CODE = /\s·\s(?:[a-z][a-z0-9]*_[a-z0-9_]+|[a-z]{3,}|[A-Z][A-Z0-9]*_[A-Z0-9_]+)(?=[\s.,;)]|$)/gu;

/** Gọn 13/11 (TA): bỏ mã máy thô khỏi chữ hiện cho người (nhãn tiếng Việt đứng trước đã đủ nghĩa). */
export function stripRawCodes(text: string): string {
  return text.replace(RAW_CODE, "");
}

/** Gọn 13/11 (TA): `why_escalated` một khối dài → mỗi phần một dòng (chỉ tách trước nhãn đã biết), bỏ mã máy thô. */
export function whyLines(text: string): string {
  return stripRawCodes(text).split(WHY_PART).join("\n");
}

/** 4 khối ghi chú bàn giao đúng thứ tự B20 §4.2; `text = null` → hiện "(không có)". */
export function handoffRows(note: unknown): { key: keyof HandoffNote; label: string; text: string | null }[] {
  return HANDOFF_FIELDS.map((f) => {
    const text = noteText(note, f.key);
    return { ...f, text: f.key === "why_escalated" && text !== null ? whyLines(text) : text };
  });
}

/** Phần đầu "Lý do chuyển: <nhãn mã E>. Mức ưu tiên: <hạng>." — hàng đợi đã có cột mã E và nhóm theo ưu tiên. */
const WHY_HEAD = /^Lý do chuyển:[^]*?\.\s+Mức ưu tiên:[^.]*\.\s*/u;

/**
 * Tóm tắt 1 dòng cho hàng đợi (CSS cắt phần thừa). Gọn 13/11 (TA): bỏ phần đầu trùng cột mã E / nhóm ưu tiên, giữ phần sau
 * ("Chi tiết…", "Người dùng báo…"); không còn gì → yêu cầu (đã che) → `reason_detail`. Chữ đầy đủ ở `title` (dùng `fullReason`).
 */
export function reasonLine(item: EscalationQueueItem): string {
  const why = noteText(item.handoff_note, "why_escalated");
  const request = noteText(item.handoff_note, "request");
  // Lý do không theo mẫu "Lý do chuyển: …" (ca E6 hết hạn duyệt do worker ghi: "E6 — Có SLA. Quyết định rủi ro: … (bởi llm) — …")
  // → dòng tóm tắt hiện yêu cầu (đã che) cho dễ đọc; chữ đầy đủ vẫn ở `title` và màn chi tiết.
  const standard = why ? WHY_HEAD.test(why) : false;
  const rest = why && standard ? why.replace(WHY_HEAD, "").trim() : "";
  const text = rest || request || why || item.reason_detail || EMPTY_NOTE;
  return stripRawCodes(text).replace(/\s+/g, " ").trim();
}

/** `why_escalated` đầy đủ một dòng (tooltip hàng đợi). */
export function fullReason(item: EscalationQueueItem): string {
  return (noteText(item.handoff_note, "why_escalated") ?? item.reason_detail ?? EMPTY_NOTE).replace(/\s+/g, " ").trim();
}

export const DENY_BADGE = "Không thực hiện lại";
export const DENY_BANNER = {
  strong: "Ca không đủ điều kiện tự xử lý — không thực hiện lại hành động.",
  rest: "Chỉ xác nhận từ chối hoặc mở yêu cầu mới.",
};

/** Nhãn mã kết thúc của một ca cho nhân sự IT (bảng ĐP 23:10; E1 + `injection_suspected` → nhãn riêng); mã lạ → "Khác". */
export function exitNhan(item: Pick<EscalationQueueItem, "exit_code" | "reason_detail">): { nhan: string; ma: string; goiY?: string } {
  const n = maKetThuc(item.exit_code, item.reason_detail);
  return n ? { nhan: n.nhan, ma: item.exit_code, ...(n.goiY ? { goiY: n.goiY } : {}) } : { nhan: KHAC, ma: item.exit_code };
}

export const CLOSE_OPTIONS: readonly { value: EscalationCloseResult; title: string; desc: string }[] = [
  { value: "completed", title: "Đã hoàn tất", desc: "Đã làm xong việc hệ thống định làm" }, // 18/11: dùng chung cấp 2 và cấp 3
  { value: "confirmed_denial", title: "Xác nhận từ chối", desc: "Giữ nguyên quyết định không thực hiện" },
  { value: "reopened_as_new", title: "Mở yêu cầu mới", desc: "Xử lý lại từ đầu, có liên kết tới yêu cầu này" },
];
const CLOSE_TITLE: Record<string, string> = Object.fromEntries(CLOSE_OPTIONS.map((o) => [o.value, o.title]));
/** Nhãn kết quả đóng theo khoá (đã kiểm enum ở api/escalations.ts; khoá lạ → hiện nguyên). */
export const closeResultLabel = (value: string): string => labelOf(CLOSE_TITLE, value);

export const CLOSED_TEXT = "Đã đóng ca — ca đã rời danh sách Mở.";
/** Đóng thành công với "Mở ticket mới" mà server KHÔNG tạo ticket mới (`new_ticket_id` null — D-100: phiên người gửi đã hết) — chỉ ghi
 *  nhận, nhân viên được báo tự gửi yêu cầu mới. Không mã, không link. */
export const REOPENED_TEXT = "Đã ghi. Nhân viên sẽ được báo gửi yêu cầu mới.";
/** D-99 (A) / D-100: server ĐÃ tạo ticket mới cùng người gửi + cùng nội dung và đang chạy lại từ đầu. Vẫn không mã, không link. */
export const REOPENED_NEW_TEXT = "Đã ghi. Hệ thống đã mở yêu cầu mới cho nhân viên và đang xử lý lại từ đầu.";
/** 409 `already_closed` (ĐP 02/11): cùng câu với flash khi chuyển sang `?status=closed`. */
export const ALREADY_CLOSED_TEXT = FLASH.escalation_already_closed;

export const STATUS_TABS: readonly { key: "open" | "closed"; label: string }[] = [
  { key: "open", label: "Mở" },
  { key: "closed", label: "Đã đóng" },
];

/**
 * Lý do KHOÁ "Đã hoàn tất" (null = mở):
 * - `is_deny_case`, hoặc E5 với lý do KHÁC `technical_l2`: B20 [Chốt] nguyên tắc 5, server trả 422. Chỉ ca luật `technical_l2` giao
 *   kỹ thuật viên điều tra (D-104 R3) là E5 hoàn tất được; ca E5 cũ (`policy_deny`, `recheck_failed`…) vẫn khoá.
 * - E6 (hết hạn duyệt): B20 §4.3 + decisions.md mục 2 Q2 [Chốt] — L2 không hoàn tất tay (12b Q-fe-21).
 * Cùng luật với `cannot_complete` ở backend/app/domain/escalation_close.py (server vẫn là nơi quyết định).
 */
export function completedLock(item: Pick<EscalationQueueItem, "is_deny_case" | "exit_code" | "reason_detail">): string | null {
  if (item.is_deny_case || (item.exit_code === "E5" && item.reason_detail !== "technical_l2"))
    return "Không dùng với ca không đủ điều kiện tự xử lý — không thực hiện lại hành động";
  if (item.exit_code === "E6") return "Không dùng với ca quá hạn chờ duyệt — L2 không hoàn tất tay";
  return null;
}

/** Kiểm form đóng TRƯỚC khi gửi. Trả câu lỗi, hoặc null khi gửi được. */
export function closeProblem(result: EscalationCloseResult | null, note: string, lock: string | null): string | null {
  if (result === null) return "Chọn một kết quả đóng.";
  if (result === "completed" && lock !== null) return `“Đã hoàn tất” bị khoá: ${lock}.`;
  const text = note.trim();
  if (!text) return "Nhập ghi chú đóng (bắt buộc).";
  if (text.length > CLOSE_NOTE_MAX) return `Ghi chú đóng tối đa ${CLOSE_NOTE_MAX} ký tự.`;
  return null;
}

// ---- Tìm nhanh + phân trang trong nhóm (phía trình duyệt, CHỈ trên các ca đã tải; không sắp lại thứ tự server) ----

/** Cỡ trang trong MỘT nhóm của hàng đợi. */
export const GROUP_PAGE_SIZE = 10;
/** Ô tìm tối đa 100 ký tự. Chữ tìm chỉ dùng để so chuỗi — không thành RegExp, không dựng HTML. */
export const SEARCH_MAX = 100;
/** Đang tìm mà server còn trang chưa tải (`next_cursor`) → nói rõ phạm vi tìm. */
export const searchScopeNote = (loaded: number): string => ` · chỉ tìm trong ${loaded} ca đã tải`;
export const NO_MATCH_TEXT = "Không có ca nào khớp ô tìm";
/** 0 ca khớp khi còn trang chưa tải: KHÔNG khẳng định ca không tồn tại. */
export const noMatchPartialText = (loaded: number): string =>
  `Không có ca nào khớp trong ${loaded} ca đã tải — ca cần tìm có thể nằm ngoài danh sách.`;

/** Chữ thường, bỏ dấu tiếng Việt, đ → d: gõ "an ninh" khớp "An ninh", "tu choi" khớp "từ chối". */
export function foldText(text: string): string {
  return text
    .normalize("NFD")
    .replace(/\p{M}/gu, "")
    .replace(/[đĐ]/g, "d")
    .toLowerCase()
    .trim();
}

/** Các từ của ô tìm (đã `foldText`). Rỗng = không tìm. Dùng chung cho "đang tìm" và bộ lọc. */
export function searchWords(query: string): string[] {
  return foldText(query).split(/\s+/).filter(Boolean);
}

/** Chuỗi để tìm của một ca: mã E, nhãn nhóm, lý do (1 dòng), mã ticket, số ca, người đang xử lý. */
export function searchText(item: EscalationQueueItem): string {
  return foldText(
    [item.exit_code, item.label, fullReason(item), reasonLine(item), item.ticket_id, `#${item.escalation_id}`, item.assigned_to ?? ""].join(" "),
  );
}

/** Lọc theo ô tìm: MỌI từ (cách nhau bằng khoảng trắng) phải có trong `searchText`. Ô trống → giữ nguyên. Giữ thứ tự server. */
export function filterQueue(items: readonly EscalationQueueItem[], query: string): EscalationQueueItem[] {
  const words = searchWords(query);
  if (words.length === 0) return [...items];
  return items.filter((item) => {
    const hay = searchText(item);
    return words.every((w) => hay.includes(w));
  });
}

export function pageCount(total: number, size = GROUP_PAGE_SIZE): number {
  return Number.isFinite(total) && total > 0 ? Math.ceil(total / size) : 1;
}

/** Trang hợp lệ gần nhất (số ca đổi sau khi lọc / tự tải lại → trang đang đứng có thể vượt trang cuối). Không phải số hữu
 *  hạn → 1; số lẻ → cắt phần lẻ. */
export function clampPage(page: number, total: number, size = GROUP_PAGE_SIZE): number {
  if (!Number.isFinite(page)) return 1;
  return Math.min(Math.max(1, Math.trunc(page)), pageCount(total, size));
}

/** Trạng thái xem hàng đợi — CHỈ trong bộ nhớ, khoá theo `priority`: nhóm thu gọn, trang đang đứng (vắng = trang 1), thẻ
 *  nhóm đang chọn (null = "Tất cả"). */
export type QueueView = {
  collapsed: ReadonlySet<number>;
  pages: Readonly<Record<number, number>>;
  active: number | null;
};
/** Mặc định: mọi nhóm mở, trang 1, thẻ "Tất cả". */
export const EMPTY_VIEW: QueueView = { collapsed: new Set<number>(), pages: {}, active: null };

/**
 * Dọn trạng thái xem theo danh sách `list` vừa tải: nhóm không còn → bỏ khỏi `collapsed` và `pages` (hết ca rồi có ca mới
 * thì nhóm sinh ra MỞ, trang 1); trang vượt trang cuối → LƯU trang hợp lệ gần nhất (nhóm lớn lại không tự nhảy về trang
 * cũ); thẻ đang chọn không còn → "Tất cả". Không có gì đổi → trả CHÍNH `view` (màn so tham chiếu, không setState lặp).
 */
export function pruneQueueView(view: QueueView, list: readonly EscalationQueueItem[]): QueueView {
  const sizes = new Map<number, number>();
  for (const group of groupQueue(list)) sizes.set(group.priority, Math.max(sizes.get(group.priority) ?? 0, group.items.length));
  const collapsed = [...view.collapsed].filter((priority) => sizes.has(priority));
  const pages: Record<number, number> = {};
  for (const [key, page] of Object.entries(view.pages)) {
    const size = sizes.get(Number(key));
    if (size !== undefined) pages[Number(key)] = clampPage(page, size);
  }
  const active = view.active !== null && sizes.has(view.active) ? view.active : null;
  const samePages =
    Object.keys(pages).length === Object.keys(view.pages).length &&
    Object.entries(pages).every(([key, page]) => view.pages[Number(key)] === page);
  if (collapsed.length === view.collapsed.size && samePages && active === view.active) return view;
  return { collapsed: new Set(collapsed), pages, active };
}

// ---- Ca mới ở nhóm đang khuất (Q-fe-43): thẻ nhóm + thu gọn có thể che ca mới đến lúc tự tải lại → con số là tín hiệu duy
// nhất, nên báo thành một dòng riêng. Chỉ theo trạng thái ĐÃ LƯU; "nằm ở trang sau" KHÔNG tính (ca mới vốn ở cuối nhóm, đã có
// "· N ca" + thanh trang). Không dùng bảng hạng ưu tiên nào ở frontend.

/** Nhóm `priority` có bị che theo trạng thái đã lưu: đang thu gọn, hoặc đang chọn thẻ của nhóm khác. */
export function isHidden(priority: number, view: QueueView): boolean {
  return view.collapsed.has(priority) || (view.active !== null && view.active !== priority);
}

export const NO_IDS: ReadonlySet<number> = new Set<number>();

/**
 * Tập `escalation_id` của ca mới còn phải báo. `before` = danh sách chưa lọc lần trước (null = lần tải đầu → không ca nào là
 * mới), `after` = danh sách chưa lọc hiện tại, `view` = trạng thái đã lưu. Ca mới = có trong `after`, không có trong `before`
 * (so theo id) và đang khuất → thêm (cộng dồn). Ca đã báo mà nay hiện ra (tự mở nhóm / đổi thẻ) hoặc rời hàng đợi → bỏ HẲN (ẩn
 * lại sau đó không báo lại). Không đổi → trả đúng `missed` (màn so tham chiếu, không setState lặp).
 */
export function trackMissed(
  missed: ReadonlySet<number>,
  before: readonly EscalationQueueItem[] | null,
  after: readonly EscalationQueueItem[],
  view: QueueView,
): ReadonlySet<number> {
  const old = before === null ? null : new Set(before.map((item) => item.escalation_id));
  const next = new Set<number>();
  for (const item of after) {
    if (!isHidden(item.priority, view)) continue;
    const id = item.escalation_id;
    if (missed.has(id) || (old !== null && !old.has(id))) next.add(id);
  }
  if (next.size === missed.size && [...next].every((id) => missed.has(id))) return missed;
  return next;
}


// ---- D-99 (17/11): vòng xử lý sau khi chuyển IT — nhận ca, chuyển lên Trưởng IT, lời nhắn người dùng, hạn xử lý ----------------

/** Đường dẫn gốc theo cấp: cấp 2 = hàng đợi L1/L2 (như cũ), cấp 3 = ca đã chuyển lên Trưởng bộ phận IT. */
export const queueBase = (tier: QueueTier): string => (tier === 3 ? "/escalations-l3" : "/escalations");
export const QUEUE_TITLE: Record<QueueTier, string> = { 2: "Hàng chờ chuyển L2", 3: "Ca chuyển lên Trưởng IT" };

export const RAISE_TARGETS: readonly { key: "it_manager" | "vendor"; label: string; hint: string }[] = [
  { key: "it_manager", label: "Trưởng bộ phận IT", hint: "An ninh, ngoại lệ chính sách, quyết định vượt quyền L2" },
  { key: "vendor", label: "Bộ phận chuyên trách / nhà cung cấp", hint: "Phần cứng, bản quyền, hệ thống bên ngoài" },
];
export const raiseTargetLabel = (target: string | null | undefined): string =>
  RAISE_TARGETS.find((t) => t.key === target)?.label ?? "Cấp cao hơn";

/** Dòng "ai đang giữ ca" cho hàng đợi / chi tiết. */
export function holderText(item: EscalationQueueItem): string {
  if (item.assigned_to) return `${item.assigned_to} đang xử lý`;
  return item.tier === 3 ? "Trưởng IT chưa nhận" : "Chưa ai nhận";
}

export const OVERDUE_BADGE = "Quá hạn";
export const CLAIM_DONE_TEXT = "Bạn đã nhận ca này. Người gửi được báo là đã có kỹ thuật viên xử lý.";
export const RAISE_DONE_TEXT = "Đã chuyển ca lên cấp cao hơn. Người gửi được báo lý do chuyển.";
export const CLAIM_CONFLICT_TEXT = "Ca này đã có người khác nhận.";
export const USER_MESSAGE_HINT = "Người gửi sẽ đọc câu này trong thông báo và trong yêu cầu của họ. Không ghi mật khẩu hay mã nội bộ.";

/** Lỗi nhận ca / chuyển cấp → câu cho người xử lý (không lộ mã). */
export function flowErrorText(status: number, detail: string | null): string {
  if (status === 409 && detail === "already_claimed") return CLAIM_CONFLICT_TEXT;
  if (status === 409 && detail === "already_closed") return "Ca này đã được đóng trước đó.";
  if (status === 409 && (detail === "already_raised" || detail === "tier_changed")) return "Ca này vừa được chuyển cấp — tải lại hàng đợi.";
  if (status === 403) return "Bạn không xử lý được ca ở cấp này.";
  if (status === 422) return "Kiểm tra lại nơi chuyển và ghi chú lý do (1–1000 ký tự).";
  return "Chưa gửi được — thử lại sau ít phút.";
}

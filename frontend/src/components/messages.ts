// Kiểm dạng `conversation` (list[dict], không có schema — contracts-tam.ts TicketView). Phần tử hỏng bị bỏ, không làm
// vỡ màn; `kind` lạ giữ nguyên để hiện như tin thường (12b Q-fe-2). `kind:"digest"` (tin tổng hợp nhiều ý, D-31 — T20b
// 5df24c7): hình dạng ĐÃ kiểm chặt ở api/tickets.ts `parseTicketView` (sai → cả ticket lỗi 502, không tới đây); ở đây chỉ
// chuẩn hoá giá trị lạ. `items: []` (vòng cuối chỉ có câu tổng kết) → hiện `text` như tin thường.
import type { DigestItem, DigestItemKind, DigestNeeds, RequesterStop, Source } from "../api/types.ts";

/** `summary`: câu tổng kết (bảng 5.2.5) ở dòng cuối `text` của vòng cuối còn khối — chỉ khi tách được chính xác. */
export type Digest = { round: number; items: DigestItem[]; summary?: string };
export type ChoiceOrigin = "need_choice" | "action_consent";
export type RequesterChoice = {
  lead: string;
  choices: readonly { label: string; value: string }[];
};
/** `origin`: chỉ giá trị do code backend đặt và đúng `kind` của nó — câu xác nhận (`question`) hoặc tin người gửi tự dừng (`rejection`). */
export type Message = {
  role: "user" | "assistant";
  kind: string;
  text: string;
  sources: Source[];
  digest?: Digest;
  origin?: ChoiceOrigin | RequesterStop;
};

const isRecord = (v: unknown): v is Record<string, unknown> => v !== null && typeof v === "object" && !Array.isArray(v);

function toText(v: unknown): string {
  if (typeof v === "string") return v;
  if (typeof v === "number" || typeof v === "boolean") return String(v);
  return "";
}

function toSources(v: unknown): Source[] {
  if (!Array.isArray(v)) return [];
  return v.filter(
    (s): s is Source =>
      isRecord(s) && typeof s.chunk_id === "string" && typeof s.title === "string" && typeof s.heading_path === "string",
  );
}

// Backend tự nối danh sách nguồn vào cuối câu trả lời (backend/app/domain/answer.py render_answer: "\n\n" + "Nguồn:"
// + mỗi dòng "- {title} › {heading_path}." (bản cũ không có dấu chấm), bỏ trùng theo chuỗi và giữ thứ tự).
export const SOURCES_HEADER = "Nguồn:";
export const PATH_SEP = " › ";

/** Cắt khối "Nguồn:" ở CUỐI câu trả lời CHỈ khi khớp đúng từng ký tự với `sources`. Lệch (định dạng backend đổi, nguồn
 *  khác) → giữ nguyên: lặp thì chấp nhận được, mất nguồn thì không. */
export function stripSourcesBlock(text: string, sources: readonly Source[]): string {
  if (sources.length === 0) return text;
  const lines = [...new Set(sources.map((s) => `${s.title}${PATH_SEP}${s.heading_path}`))].map((line) => `- ${line}`);
  // Khớp nguyên văn cả hai định dạng để tin mới và lịch sử đều không lặp nguồn.
  for (const sourceLines of [lines.map((line) => `${line}.`), lines]) {
    const block = `${SOURCES_HEADER}\n${sourceLines.join("\n")}`;
    if (text === block) return "";
    if (text.endsWith(`\n\n${block}`)) return text.slice(0, -(block.length + 2));
  }
  return text;
}

// Tin từ chối của người duyệt là MẪU CỐ ĐỊNH, không LLM (backend/app/domain/messages.py `rejection_text`):
// "Yêu cầu … chưa được duyệt. Lý do: {nhãn}." + " Ghi chú của người duyệt: {ghi chú đã che}" — API chỉ trả một chuỗi phẳng.
export const NOTE_LABEL = "Ghi chú của người duyệt:";
const NOTE_SEP = ` ${NOTE_LABEL} `;
const REJECTION_START = "Yêu cầu ";
const REASON_SEP = " chưa được duyệt. Lý do: ";

/** Tách ghi chú để TRÌNH BÀY (không suy ra quyết định) — chỉ gọi với `kind === "rejection"`. Cắt ở dấu phân cách ĐẦU TIÊN: phần
 *  trước do mẫu sinh, nên ghi chú tự chứa dấu đó vẫn nguyên vẹn. Không ghi chú / ghi chú trắng / phần đầu lệch mẫu → `null`
 *  (nơi gọi hiện nguyên tin như cũ). */
export function splitRejectionNote(text: string): { head: string; note: string } | null {
  const at = text.indexOf(NOTE_SEP);
  if (at < 0) return null;
  const head = text.slice(0, at);
  const note = text.slice(at + NOTE_SEP.length);
  const reasonAt = head.indexOf(REASON_SEP);
  if (!head.startsWith(REJECTION_START) || reasonAt < 0 || !note.trim()) return null;
  const reason = head.slice(reasonAt + REASON_SEP.length); // đúng một câu: "không đủ thẩm quyền."
  return reason.length > 1 && reason.indexOf(".") === reason.length - 1 ? { head, note } : null;
}

const ITEM_KINDS: ReadonlySet<string> = new Set<DigestItemKind>(["result", "question", "rejection", "escalation"]);
const NEEDS: ReadonlySet<string> = new Set<DigestNeeds>(["confirm", "answer", "none"]);
const isIndex = (v: unknown): v is number => typeof v === "number" && Number.isInteger(v) && v >= 1;
const isRequesterStop = (v: unknown): v is RequesterStop => v === "requester_cancelled" || v === "requester_expired";
const isChoiceOrigin = (v: unknown): v is ChoiceOrigin => v === "need_choice" || v === "action_consent";

/** Explicit local-demo choices. Server validates owner, exact receipt and nonce; UI never authorizes a write.
 *  Only a question origin can carry choices; a requester stop (cancelled / expired) never does. */
export function parseRequesterChoice(text: string, origin: Message["origin"]): RequesterChoice | null {
  if (!isChoiceOrigin(origin)) return null;
  const split = text.lastIndexOf("\nLựa chọn: ");
  if (split < 0) return null;
  const lead = text.slice(0, split);
  const suffix = text.slice(split + "\nLựa chọn: ".length);
  const match = origin === "need_choice"
    ? /^HƯỚNG DẪN ([0-9a-f]{12}) \| THỰC HIỆN \1$/.exec(suffix)
    : /^XÁC NHẬN ([0-9a-f]{12}) \| HỦY \1$/.exec(suffix);
  if (!match) return null;
  const token = match[1];
  if (origin === "need_choice" && lead === "Bạn muốn được hướng dẫn hay thực hiện?") {
    return { lead, choices: [{ label: "Hướng dẫn", value: `HƯỚNG DẪN ${token}` }, { label: "Thực hiện", value: `THỰC HIỆN ${token}` }] };
  }
  if (origin === "action_consent" && lead.startsWith("Xác nhận trước khi thực hiện\n")) {
    return { lead, choices: [{ label: "Xác nhận thực hiện", value: `XÁC NHẬN ${token}` }, { label: "Hủy thao tác", value: `HỦY ${token}` }] };
  }
  return null;
}

/** Một khối của tin tổng hợp. Thiếu `child_id`/`index`/`title`/`text` → bỏ khối (lớp phòng thủ — thân đi qua
 *  `parseTicketView` thì không xảy ra). `kind` lạ → như kết quả; `needs` lạ → `none` (không mở ô nhập cho thứ không hiểu). */
function toDigestItem(raw: unknown): DigestItem | null {
  if (!isRecord(raw)) return null;
  const { child_id, index, title, text } = raw;
  if (typeof child_id !== "string" || !child_id || !isIndex(index) || typeof title !== "string" || typeof text !== "string") {
    return null;
  }
  const kind = ITEM_KINDS.has(String(raw.kind)) ? (raw.kind as DigestItemKind) : "result";
  const needs = NEEDS.has(String(raw.needs)) ? (raw.needs as DigestNeeds) : "none";
  // `step` (Q6 c2): chỉ nhận chuỗi; thiếu / sai kiểu → bỏ khoá (khối cũ hiện như trước).
  const item: DigestItem = { child_id, index, title, kind, text, needs };
  if (typeof raw.step === "string") item.step = raw.step;
  if (raw.kind === "rejection" && raw.step === "B12" && isRequesterStop(raw.origin)) item.origin = raw.origin;
  return item;
}

/** Dòng của một khối trong `text` của tin — đúng mẫu `compose_digest` (backend/app/domain/messages.py). */
export const digestLine = (item: Pick<DigestItem, "index" | "title" | "text">) => `Ý ${item.index} – ${item.title}: ${item.text}`;

/** Câu tổng kết = phần `text` SAU các dòng khối, CHỈ khi phần đầu khớp từng ký tự và phần sau là đúng một dòng không rỗng
 *  (Q-fe-48). Lệch (mẫu backend đổi, khối bị bỏ…) → không hiện thêm gì — không đoán. */
export function digestSummary(text: string, items: readonly DigestItem[]): string | undefined {
  const head = `${items.map(digestLine).join("\n")}\n`;
  if (items.length === 0 || !text.startsWith(head)) return undefined;
  const rest = text.slice(head.length);
  return rest.trim() && !rest.includes("\n") ? rest : undefined;
}

/** `round` nguyên ≥ 1 + ít nhất một khối; sắp theo `index` (giữ thứ tự server trong cùng một ý — một con có thể có nhiều
 *  khối, chỉ một khối cần trả lời: api/tickets.ts). Câu tổng kết tính trên thứ tự server gửi. */
function toDigest(raw: Record<string, unknown>): Digest | null {
  if (!isIndex(raw.round) || !Array.isArray(raw.items)) return null;
  const items = raw.items.map(toDigestItem).filter((i): i is DigestItem => i !== null);
  if (items.length === 0) return null;
  const summary = items.length === raw.items.length ? digestSummary(toText(raw.text), items) : undefined;
  const sorted = [...items].sort((a, b) => a.index - b.index); // sort ổn định: cùng ý giữ thứ tự server
  return summary === undefined ? { round: raw.round, items: sorted } : { round: raw.round, items: sorted, summary };
}

function toOrigin(role: Message["role"], kind: string, origin: unknown): Message["origin"] {
  if (role !== "assistant") return undefined;
  if (kind === "question" && isChoiceOrigin(origin)) return origin;
  return kind === "rejection" && isRequesterStop(origin) ? origin : undefined;
}

export function normalizeMessage(raw: unknown): Message | null {
  if (!isRecord(raw)) return null;
  const role = raw.role === "user" ? "user" : "assistant";
  const kind = role === "user" ? "user" : typeof raw.kind === "string" ? raw.kind : "text";
  if (kind === "digest") {
    const digest = toDigest(raw);
    if (digest) return { role, kind, text: toText(raw.text), sources: [], digest };
  }
  const sources = kind === "answer" ? toSources(raw.sources) : [];
  const text = kind === "answer" ? stripSourcesBlock(toText(raw.text), sources) : toText(raw.text);
  if (!text.trim() && sources.length === 0) return null;
  const origin = toOrigin(role, kind, raw.origin);
  return origin ? { role, kind, text, sources, origin } : { role, kind, text, sources };
}

export function normalizeConversation(raw: unknown): Message[] {
  return Array.isArray(raw) ? raw.map(normalizeMessage).filter((m): m is Message => m !== null) : [];
}

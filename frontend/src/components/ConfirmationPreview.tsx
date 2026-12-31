import { type ReactNode, useId, useState } from "react";

const HEADER = "Xác nhận trước khi thực hiện";
const QUESTION = "Thông tin dưới đây có đúng với yêu cầu của bạn không?";
const AUTO_NEXT = "Sau xác nhận, hệ thống mới kiểm tra lại điều kiện thực hiện.";
const IT_NEXT = "Sau xác nhận, hệ thống còn phải xin IT duyệt; chưa tự thực hiện.";
const STRICT_CAUTION = "Chưa có thao tác nào được thực hiện. Nếu thông tin không đúng, hãy hủy và tạo yêu cầu mới.";
const LEGACY_CAUTION = "Chưa có thao tác nào được thực hiện. Bạn kiểm tra lại nội dung trên nhé.";
const OLD_PASSWORD = "Thông tin đăng nhập cũ có thể không còn hiệu lực.";

type Field = { label: string; value: string };
type Scope = { fields: Field[]; warning?: string };
const field = (label: string, value: string): Field => ({ label, value });
const rights: Record<string, string> = { full: "Toàn quyền (full)", read: "Chỉ đọc (read)", write: "Chỉnh sửa (write)" };

/** Chỉ tách nguyên mẫu code-owned của domain/action_preview.py. Không suy luận từ câu hỏi người dùng/LLM.
 *  Bất kỳ định dạng mới hoặc không khớp toàn câu → giữ nguyên văn, không bỏ chi tiết. */
function operationFields(statement: string): Scope | null {
  const reset = /^Đặt lại mật khẩu tài khoản (đăng nhập \(AD\)|email|ERP) của ([a-z0-9_]{3,64})\. Thông tin đăng nhập cũ có thể không còn hiệu lực\.$/.exec(statement);
  if (reset) return { fields: [field("Thao tác", "Đặt lại mật khẩu"), field("Đối tượng", reset[2]!), field("Tài khoản", reset[1]!)], warning: OLD_PASSWORD };
  const unlock = /^Mở khóa tài khoản (đăng nhập \(AD\)|email|ERP) của ([a-z0-9_]{3,64})\.$/.exec(statement);
  if (unlock) return { fields: [field("Thao tác", "Mở khóa tài khoản"), field("Đối tượng", unlock[2]!), field("Tài khoản", unlock[1]!)] };
  const software = /^Cài ([^()\n]+) \(([a-z0-9][a-z0-9.+#-]{0,63})\) trên máy ([A-Z]{2,4}-[0-9]{3,5}), người sử dụng ([a-z0-9_]{3,64})\.$/.exec(statement);
  if (software) return { fields: [field("Thao tác", "Cài phần mềm"), field("Đối tượng", software[4]!), field("Phần mềm", `${software[1]} (${software[2]})`), field("Máy", software[3]!)] };
  const vpn = /^(Gia hạn chứng chỉ VPN|Cấp lại quyền truy cập VPN) cho máy ([A-Z]{2,4}-[0-9]{3,5}), người sử dụng ([a-z0-9_]{3,64})\.$/.exec(statement);
  if (vpn) return { fields: [field("Thao tác", vpn[1]!), field("Đối tượng", vpn[3]!), field("Máy", vpn[2]!)] };
  const grant = /^Cấp quyền (read|write|full) trong ([1-9][0-9]{0,2}) ngày cho ([a-z0-9_]{3,64}) tại thư mục ([A-Za-z0-9_./-]+)\.$/.exec(statement);
  if (grant) return { fields: [field("Thao tác", "Cấp quyền"), field("Đối tượng", grant[3]!), field("Tài nguyên", grant[4]!), field("Quyền", rights[grant[1]!]!), field("Thời hạn", `${grant[2]} ngày`)] };
  const extend = /^Gia hạn quyền (read |write |full )?hiện có thêm ([1-9][0-9]{0,2}) ngày cho ([a-z0-9_]{3,64}) tại thư mục ([A-Za-z0-9_./-]+)\.$/.exec(statement);
  if (extend) return { fields: [field("Thao tác", "Gia hạn quyền hiện có"), field("Đối tượng", extend[3]!), field("Tài nguyên", extend[4]!), ...(extend[1] ? [field("Quyền hiện có", rights[extend[1].trim()]!)] : []), field("Thời hạn", `Thêm ${extend[2]} ngày`)] };
  return null;
}

type Layout = Scope & { next?: string; caution: string; needsIT: boolean; ownDevice: boolean };
function parseLayout(lead: string): Layout | null {
  const lines = lead.split("\n");
  if (lines[0] !== HEADER || (lines.length !== 3 && lines.length !== 4)) return null;
  const scope = operationFields(lines[1]!);
  if (!scope) return null;
  if (lines.length === 3) return lines[2] === LEGACY_CAUTION ? { ...scope, caution: LEGACY_CAUTION, needsIT: false, ownDevice: false } : null;
  const requester = /^Người yêu cầu: ([a-z0-9_]{3,64})\. (.+)$/.exec(lines[2]!);
  if (!requester || (requester[2] !== IT_NEXT && requester[2] !== AUTO_NEXT) || lines[3] !== STRICT_CAUTION) return null;
  // Chỉ giảm chi tiết hiển thị cho thiết bị trong mẫu Strict xác thực, khi mã người yêu cầu và người sử dụng khớp nhau.
  // Đây KHÔNG phải kiểm quyền: vẫn có thể mở đúng mã máy do backend chốt trước khi xác nhận.
  const ownDevice = scope.fields.some((f) => f.label === "Máy") && scope.fields.some((f) => f.label === "Đối tượng" && f.value === requester[1]);
  return { ...scope, fields: [...scope.fields, field("Người yêu cầu", requester[1]!)], next: requester[2], caution: STRICT_CAUTION, needsIT: requester[2] === IT_NEXT, ownDevice };
}

/** Mã máy thật vẫn sẵn một thao tác, vùng mở/đóng dùng nút bàn phím chuẩn. */
function DeviceDetails({ device }: { device: string }) {
  const detailsId = useId();
  const [expanded, setExpanded] = useState(false);
  const suffix = /^[A-Z]{2,4}-([0-9]{3,5})$/.exec(device)?.[1]?.slice(-4);
  if (!suffix) return <span>{device}</span>; // Không đoán nếu mã không đúng mẫu.
  return (
    <div className="flex min-w-0 flex-col items-start gap-1" data-testid="requester-device-details">
      <span>Mã kết thúc {suffix}</span>
      <button type="button" aria-controls={detailsId} aria-expanded={expanded}
        onClick={() => setExpanded((old) => !old)}
        className="min-h-8 rounded text-label font-semibold text-fpt-blue underline underline-offset-2 hover:text-fpt-blue/80 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-fpt-blue max-sm:min-h-11">
        {expanded ? "Ẩn mã máy đầy đủ" : "Xem mã máy đầy đủ"}
      </button>
      <span id={detailsId} hidden={!expanded} className="text-secondary font-semibold wrap-anywhere" data-testid="requester-device-exact">{device}</span>
    </div>
  );
}

/** Văn bản nguồn giữ nguyên ở thuộc tính để kiểm đối chiếu; KHÔNG đọc thuộc tính này lúc gửi/duyệt.
 *  Mọi giá trị nghiệp vụ và cảnh báo nguồn được hiển thị đúng; định dạng chưa biết hiển thị nguyên văn. */
export function ConfirmationPreview({ lead, action, historical = false }: { lead: string; action?: ReactNode; historical?: boolean }) {
  const layout = parseLayout(lead);
  return (
    <section data-testid="requester-confirmation-preview" data-canonical-lead={lead}
      aria-label={historical ? "Phiếu xem trước đã lưu" : "Chi tiết xác nhận thao tác"} data-historical={historical ? "true" : "false"}
      className="flex w-full max-w-2xl flex-col gap-3 rounded-group border border-fpt-blue/30 bg-white p-4 shadow-input sm:gap-4 sm:p-5">
      {historical ? <div className="border-b border-line pb-2">
        <h2 className="text-body font-semibold text-ink">Thông tin trước khi xác nhận</h2>
        <p className="mt-1 text-secondary text-ink-2">Bản xem trước đã lưu, không phải trạng thái hiện tại. Xem kết quả bên dưới.</p>
      </div> : null}
      {layout ? (
        <>
          {!historical ? <h2 className="text-body font-semibold text-ink">{QUESTION}</h2> : null}
          <dl className="grid grid-cols-1 gap-x-5 gap-y-2 rounded-lg bg-group p-3 sm:grid-cols-2 sm:gap-y-3 sm:p-4">
            {layout.fields.map(({ label, value }) => {
              const privateDevice = layout.ownDevice && label === "Máy";
              return (
                <div key={label} className="flex min-w-0 items-baseline gap-2 sm:flex-col sm:gap-1">
                  <dt className="w-24 shrink-0 text-label text-ink-2 sm:w-auto">{privateDevice ? "Thiết bị" : label}</dt>
                  <dd className="min-w-0 grow break-words text-secondary font-semibold text-ink wrap-anywhere">{privateDevice ? <DeviceDetails key={value} device={value} /> : value}</dd>
                </div>
              );
            })}
          </dl>
          {layout.warning ? <p className="text-secondary text-ink-2">{layout.warning}</p> : null}
          {layout.next ? (
            <div className={`rounded-lg border-l-3 px-3 py-2.5 text-secondary ${layout.needsIT ? "border-l-fpt-orange bg-orange-bg text-orange-ink" : "border-l-fpt-blue bg-selected text-ink"}`}>
              <p className="mb-0.5 font-semibold">{historical ? "Bước tiếp theo dự kiến lúc đó" : "Bước tiếp theo"}{layout.needsIT ? ": IT phê duyệt" : ""}</p>
              <p>{layout.next}</p>
            </div>
          ) : null}
          <div className="text-secondary text-ink-2">{historical ? <p className="font-semibold">Tại thời điểm xem trước:</p> : null}<p>{layout.caution}</p></div>
        </>
      ) : <p data-testid="confirmation-preview-fallback" className="whitespace-pre-line wrap-anywhere">{lead}</p>}
      {!historical ? action : null}
    </section>
  );
}

import { type QueryClient, useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router";
import { decideApproval, getApproval, inboxQuery, INBOX_REFRESH_MS } from "../../api/approvals.ts";
import { withBusyRetry } from "../../api/tickets.ts";
import { ApiError, errorMessage } from "../../api/errors.ts";
import { useReadAccess } from "../../api/readAccess.ts";
import { serverNow } from "../../api/serverClock.ts";
import type { ApprovalListItem, ApprovalViewP4, DecisionIn, ReasonCode } from "../../api/types.ts";
import { hasPerm, ROLE_LABEL } from "../../auth/permissions.ts";
import { useMe } from "../../auth/useAuth.ts";
import { ActionView, FactTable, FlatTable } from "../../components/ActionView.tsx";
import { useServerNow } from "../../components/clock.ts";
import { Modal } from "../../components/Modal.tsx";
import { RejectSheet } from "../../components/RejectSheet.tsx";
import { ownEntry } from "../../lib/lookup.ts";
import { MatchedRules } from "../shared/MatchedRules.tsx";
import { NhanMa } from "../../components/MaNhan.tsx";
import {
  actionLabel,
  AFFECTED_OTHER_TEXT,
  AFFECTED_SELF_TEXT,
  approveBody,
  BACKUP_TEXT,
  DECISION_SENT,
  deadlineText,
  decisionRole,
  isReflex,
  isUrgent,
  managerText,
  MISSING_VALUE,
  NOTICES_TEXT,
  PLAN_CHANGED_TEXT,
  readonlyText,
  reflexText,
  rejectBody,
  remainingClock,
  RISK_MISSING_TEXT,
  riskSummary,
  STATUS_LABEL,
  VIEW_NOT_FOUND_TEXT,
  viewedSeconds,
  VIEWER_TEXT,
} from "./inbox.ts";

// B4L1Detail — `GET /api/approvals/{id}` (route THẬT 4c P6; dev:mock chỉ giả id phiếu minh hoạ). Hiện ĐÚNG object `action`
// đã băm (Bảng/JSON) + mã băm đủ; căn cứ quy trình; risk/facts khoá–giá trị chung. Trạng thái KH 4.6: 409 `plan_changed`
// (chỉ một câu, không object, không nút — G4-13), 404, dự phòng; N4c: người xem giám sát (`viewer`, hoặc `role_as` lạ) →
// một dòng thông tin, KHÔNG có đường quyết định nào. Trường null (phòng ban, rủi ro, căn cứ) → "—" / câu thay, không khoá
// quyết định: căn cứ để duyệt là object đã băm + mã băm. Quyết định: `POST …/decision` THẬT (MSW chỉ chặn id phiếu minh
// hoạ, Q-fe-5). Phiếu không còn `pending` → chỉ đọc. F6: chống duyệt theo phản xạ (P10 §3.2) — "Đồng ý" khi mới xem < 5 giây
// → hỏi lại; thanh quyết định nằm NGOÀI vùng cuộn, nền đặc (12b Q-fe-32 — như Bản 4: không bao giờ đè nội dung).

const BACK = (
  <Link to="/approvals" className="text-secondary text-fpt-blue max-lg:inline-flex max-lg:min-h-11 max-lg:items-center">
    ‹ Chờ tôi duyệt
  </Link>
);

const isPlanChanged = (e: unknown) => e instanceof ApiError && e.status === 409 && e.code === "plan_changed";

/** Route `/approvals/:approvalId` — `key` theo id để nháp từ chối không mang sang phiếu khác. */
export function ApprovalDetailRoute() {
  const { approvalId = "" } = useParams();
  return <ApprovalDetail key={approvalId} id={approvalId} />;
}

function Blocked({ text }: { text: string }) {
  return (
    <section className="flex flex-col gap-2 px-12 py-10 max-lg:px-4 max-lg:py-6" data-testid="approval-blocked">
      {BACK}
      <h1 className="text-heading">{text}</h1>
    </section>
  );
}

function ApprovalDetail({ id }: { id: string }) {
  const me = useMe();
  const key = ["approvals", "view", id, me.user_id] as const;
  const access = useReadAccess(key, (error) => isPlanChanged(error) || [401, 403, 404, 410].includes(error.status));
  const query = useQuery({
    queryKey: key,
    queryFn: ({ signal }) => access.read(() => getApproval(id), signal), retry: false,
    refetchInterval: (q) => access.denied() || (q.state.error instanceof ApiError && [401, 403, 404, 409, 410].includes(q.state.error.status))
      ? false : q.state.data?.status === "pending" ? INBOX_REFRESH_MS : false,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: true,
    refetchOnReconnect: true,
  });
  // Hash lệch → KHÔNG hiện bản nào, kể cả bản đã tải trước đó (fail-closed, G4-13).
  const readError = access.denial ?? query.error;
  if (isPlanChanged(readError)) return <Blocked text={PLAN_CHANGED_TEXT} />;
  if (readError instanceof ApiError && [401, 403, 404, 410].includes(readError.status)) return <Blocked text={VIEW_NOT_FOUND_TEXT} />;
  if (query.data) return <Detail view={query.data} />;
  if (query.isPending) return <p className="px-12 py-10 text-ink-2 motion-safe:animate-pulse max-lg:px-4 max-lg:py-6">Đang tải phiếu…</p>;
  return (
    <section className="flex flex-col gap-2 px-12 py-10 max-lg:px-4 max-lg:py-6">
      {BACK}
      <h1 className="text-heading">Chưa tải được phiếu</h1>
      <p role="alert" className="text-ink-2">
        {errorMessage(query.error instanceof ApiError ? query.error : null)}
      </p>
    </section>
  );
}

/** created_at: xem phiếu không trả (4c P6) → lấy từ hộp thư đã tải; chưa có (mở thẳng trang) → gọi lại hộp thư. */
function cachedCreatedAt(client: QueryClient, approvalId: string): string | null {
  for (const [, items] of client.getQueriesData<ApprovalListItem[]>({ queryKey: ["approvals", "list"] })) {
    const hit = items?.find((i) => i.approval_id === approvalId);
    if (hit) return hit.created_at;
  }
  return null;
}

function useCreatedAt(view: ApprovalViewP4): string | null {
  const client = useQueryClient();
  const cached = cachedCreatedAt(client, view.approval_id);
  const list = useQuery({ ...inboxQuery(view.status), enabled: cached === null });
  return cached ?? list.data?.find((i) => i.approval_id === view.approval_id)?.created_at ?? null;
}

function Deadline({ view, createdAt }: { view: ApprovalViewP4; createdAt: string | null }) {
  const now = useServerNow();
  if (view.status !== "pending") {
    return (
      <span data-testid="approval-status" className="shrink-0 rounded-full bg-group px-3.5 py-1.5 text-secondary font-semibold">
        {ownEntry(STATUS_LABEL, view.status, "")}
      </span>
    );
  }
  const urgent = isUrgent(createdAt, view.deadline, now);
  // Phần thời gian còn lại (0–1) — chỉ khi biết lúc tạo phiếu; không biết thì chỉ hiện chữ.
  const end = Date.parse(view.deadline);
  const start = createdAt === null ? Number.NaN : Date.parse(createdAt);
  const left = end > start ? Math.min(1, Math.max(0, (end - now) / (end - start))) : null;
  return (
    <div className="flex shrink-0 flex-col items-end gap-2 max-lg:items-start">
      <span
        data-testid="approval-deadline"
        data-urgent={urgent}
        className={`font-semibold tabular-nums ${urgent ? "text-danger" : "text-ink"}`}
      >
        {remainingClock(view.deadline, now, createdAt)}
      </span>
      {left !== null ? (
        <span aria-hidden="true" className="block h-1 w-44 overflow-hidden rounded-full bg-line">
          <span className={`block h-full rounded-full ${urgent ? "bg-danger" : "bg-fpt-orange"}`} style={{ width: `${left * 100}%` }} />
        </span>
      ) : null}
    </div>
  );
}

function Block({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-2">
      <h2 className="pl-1 text-label text-ink-2">{title}</h2>
      {children}
    </section>
  );
}

function Detail({ view }: { view: ApprovalViewP4 }) {
  const factCount = view.facts && typeof view.facts === "object" && !Array.isArray(view.facts) ? Object.keys(view.facts).length : 0;
  const me = useMe();
  const queryClient = useQueryClient();
  const createdAt = useCreatedAt(view);
  const startedAt = useRef<string | null>(null); // giờ (máy chủ) bắt đầu xem — chỉ để backend ghi log
  const viewStart = useRef<number | null>(null); // mốc performance.now() khi chi tiết hiện xong — chống duyệt theo phản xạ
  const inFlight = useRef(false); // chặn bấm 2 lần trong cùng một nhịp (state chưa kịp cập nhật)
  const [sending, setSending] = useState(false);
  const [sheet, setSheet] = useState(false);
  const [sheetError, setSheetError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [sent, setSent] = useState<{ redacted: boolean } | null>(null);
  const [reflex, setReflex] = useState<number | null>(null); // số giây đã xem khi hộp "xem lại" đang mở
  const pending = view.status === "pending";
  const role = decisionRole(view.role_as);
  // Chỉ người được giao / dự phòng, phiếu còn chờ, mới có đường quyết định (thanh, hộp hỏi lại, sheet, hàm gửi).
  const canDecide = pending && role !== "viewer";

  // `Detail` chỉ render khi GET phiếu 200 → effect đầu tiên = lúc khối chi tiết hiện xong.
  useEffect(() => {
    startedAt.current ??= new Date(serverNow()).toISOString();
    viewStart.current ??= performance.now();
  }, []);

  const reload = () => void queryClient.invalidateQueries({ queryKey: ["approvals"] });

  async function send(body: DecisionIn, fromSheet: boolean) {
    if (inFlight.current || sent || !canDecide) return;
    inFlight.current = true;
    setSending(true);
    setError(null);
    setSheetError(null);
    try {
      // Kiểm thử 12/11: 503 `ticket_busy` (có Retry-After) báo "Hệ thống đang bận, sẽ tự thử lại." nhưng trước đây KHÔNG thử lại —
      // phiếu nằm chờ tới hết hạn. 503 bận nghĩa là backend CHƯA nhận quyết định → gửi lại an toàn (đã nhận rồi thì lần sau 409).
      const res = await withBusyRetry(
        () => decideApproval(view.approval_id, body),
        () => (fromSheet ? setSheetError : setError)(errorMessage(new ApiError(503, "ticket_busy"))),
      );
      setError(null);
      setSheetError(null);
      setSent({ redacted: Array.isArray(res.notices) && res.notices.length > 0 });
      setSheet(false);
      reload();
    } catch (e) {
      const message = errorMessage(e instanceof ApiError ? e : null);
      if (e instanceof ApiError && e.status === 409) {
        // Phiếu đã chuyển bước (quyết rồi / quá hạn): báo câu của server + tải lại phiếu và hộp thư.
        setSheet(false);
        setError(message);
        reload();
      } else if (fromSheet) {
        setSheetError(message); // giữ sheet + lựa chọn + ghi chú để sửa rồi gửi lại
      } else {
        setError(message);
      }
    } finally {
      inFlight.current = false;
      setSending(false);
    }
  }

  // CHỈ hỏi lại khi ĐỒNG Ý: đồng ý vội là chiều gây hại (hệ thống thực hiện hành động). Từ chối là hướng an toàn — không
  // chặn thêm bước nào, để người duyệt không ngại từ chối khi còn nghi ngờ (không đẩy tăng ca bỏ sót).
  function approve() {
    if (inFlight.current || sent || !canDecide) return;
    const seconds = viewedSeconds(viewStart.current, performance.now());
    if (isReflex(seconds)) {
      setReflex(seconds);
      return;
    }
    void send(approveBody(startedAt.current), false);
  }

  const actionType = view.action.type;
  const title = typeof actionType === "string" ? actionLabel(actionType) : "Hành động";
  const requesterRole = ownEntry(ROLE_LABEL, view.requester.role, view.requester.role || MISSING_VALUE);
  const department = view.requester.department || MISSING_VALUE;
  const deadlineAt = deadlineText(view.deadline);
  const { affected } = view;
  const risk = view.risk_view ? riskSummary(view.risk_view, view.matched_rules) : null;
  // Thiếu cả `procedure` (lệch spec) → không vỡ màn: hiện "(không có)".
  const procedureTitle = view.procedure?.title?.trim();
  const procedureDoc = view.procedure?.doc_id ?? "(không có)";

  return (
    <div className="flex h-full min-h-0 flex-col">
      {/* Đầu phiếu đứng yên khi cuộn: tên phiếu + đồng hồ hạn duyệt luôn trong tầm mắt. Hàng nút quay lại ngang hàng nút
          "Nhật ký quyết định" (nổi ở góc phải). */}
      <header className="shrink-0 border-b border-line bg-white px-12 pt-6 pb-4 max-lg:px-4 max-lg:pt-3 max-lg:pb-3">
        <div className="flex h-9 items-center max-lg:h-11">{BACK}</div>
        <div className="mt-1 flex items-end gap-6 max-lg:flex-col max-lg:items-stretch max-lg:gap-2">
          <div className="flex min-w-0 grow flex-col gap-1">
            {/* B1 (ĐP 01/11 12:25): tiêu đề = tên hành động cần duyệt; mã phiếu xuống dòng dưới. */}
            <h1 className="min-w-0 text-title">{title}</h1>
            <p className="text-label font-normal text-ink-2">
              Phiếu <span className="font-mono">{view.approval_id}</span> · Mã yêu cầu{" "}
              {/* Mã yêu cầu dài (UUID): rút gọn khi HIỂN THỊ — chữ đủ vẫn trong trang, chọn/sao chép được, hiện khi rê chuột. */}
              <span className="inline-block max-w-[10ch] truncate align-bottom font-mono select-all" title={view.ticket_id}>
                {view.ticket_id}
              </span>
              {deadlineAt ? (
                <>
                  {" "}
                  · Hạn duyệt <span data-testid="approval-deadline-at">{deadlineAt}</span>
                </>
              ) : null}
            </p>
          </div>
          <Deadline view={view} createdAt={createdAt} />
        </div>
      </header>
      <div data-testid="approval-scroll" className="min-h-0 grow overflow-y-auto">
        <section className="flex flex-col gap-6 px-12 pt-6 pb-6 max-lg:px-4 max-lg:pt-4 max-lg:pb-4">
          {role === "backup" ? (
            <div role="note" data-testid="backup-banner" className="rounded-group bg-orange-bg px-5 py-3.5 text-orange-ink">
              <b className="font-semibold">{BACKUP_TEXT}</b> — người duyệt chính chưa quyết sau lần nhắc thứ hai.
            </div>
          ) : null}
          {role === "viewer" ? (
            <p role="note" data-testid="viewer-note" className="rounded-group bg-group px-5 py-3.5">
              {VIEWER_TEXT}
            </p>
          ) : null}
          {!pending ? (
            <div className="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-group bg-group px-5 py-3.5">
              <p role="status" data-testid="approval-readonly" className="grow">
                {readonlyText(view.status)}
              </p>
              {/* Q-fe-24: lối vào ghi đè theo quyền + `ticket_id` của phiếu (ticket đã rời bước duyệt); server quyết. */}
              {hasPerm(me, "decision:override") ? (
                <Link
                  to={`/approvals/ticket/${encodeURIComponent(view.ticket_id)}`}
                  data-testid="override-link"
                  className="shrink-0 text-secondary font-semibold text-fpt-blue max-lg:inline-flex max-lg:min-h-11 max-lg:items-center"
                >
                  Xem yêu cầu · Ghi đè…
                </Link>
              ) : null}
            </div>
          ) : null}

          {/* Thứ tự theo cách người duyệt đọc: người gửi xin gì → hệ thống sẽ làm gì → các luật khớp. Cột phải: rủi ro trước,
              rồi người bị ảnh hưởng, người gửi, căn cứ, dữ kiện. Chỉ đổi vị trí — nội dung từng khối giữ nguyên. */}
          <div className="grid items-start gap-x-8 gap-y-6 xl:grid-cols-[minmax(0,1fr)_380px]">
            <div className="flex min-w-0 flex-col gap-6">
                <Block title="Yêu cầu của người gửi">
                  <p data-testid="request-summary" className="rounded-group border border-line px-5 py-3 whitespace-pre-line wrap-anywhere">
                    {view.request_summary}
                  </p>
                </Block>
              <Block title="Hệ thống sẽ thực hiện chính xác">
                <ActionView action={view.action} hash={view.action_plan_hash} title={title} />
              </Block>
              {/* N-PA P4: các luật khớp (khoá gốc `matched_rules`, tuỳ chọn) — số luật áp dụng sai chỉ báo tại bảng. */}
              <MatchedRules rules={view.matched_rules} />
            </div>
            <aside className="flex flex-col gap-6">
              <Block title="Đánh giá rủi ro">
                {view.risk ? (
                  <div className="flex flex-col gap-2">
                    {risk ? (
                      <dl data-testid="risk-summary" className="overflow-hidden rounded-group border border-line text-secondary">
                        <div className="flex justify-between gap-4 px-5 py-3">
                          <dt>Mức rủi ro</dt>
                          <dd data-testid="risk-level" data-level={view.risk_view?.risk_level} className="font-semibold">
                            {risk.level}
                          </dd>
                        </div>
                        <div className="flex justify-between gap-4 border-t border-line px-5 py-3">
                          <dt>Hướng xử lý</dt>
                          {/* Gọn 13/11 (TA): mã hướng xử lý / nguồn (HITL, rule, llm) chỉ ở `title` — nhãn đã đủ nghĩa. */}
                          <dd data-testid="risk-route" title={risk.route.ma} className="text-ink-2">
                            {risk.route.nhan}
                          </dd>
                        </div>
                        <div className="flex justify-between gap-4 border-t border-line px-5 py-3">
                          <dt>Lý do</dt>
                          <dd data-testid="risk-reason" className="text-right text-ink-2">
                            {risk.reason}
                          </dd>
                        </div>
                        <div className="flex justify-between gap-4 border-t border-line px-5 py-3">
                          <dt>Luật khớp</dt>
                          <dd data-testid="risk-rule" className="text-right text-ink-2">
                            {risk.rule ? <NhanMa {...risk.rule} /> : MISSING_VALUE}
                          </dd>
                        </div>
                        <div className="flex justify-between gap-4 border-t border-line px-5 py-3">
                          <dt>Nguồn đánh giá</dt>
                          <dd data-testid="risk-source" title={risk.source.ma} className="text-right text-ink-2">
                            {risk.source.nhan}
                          </dd>
                        </div>
                      </dl>
                    ) : null}
                    {risk?.note ? (
                      <p role="note" data-testid="risk-uncalibrated" className="rounded-group bg-orange-bg px-5 py-3 text-orange-ink">
                        {risk.note}
                      </p>
                    ) : null}
                    {/* NGU-2: bảng rủi ro thô (khoá kỹ thuật) thu vào khối đóng sẵn — tóm tắt phía trên đã đủ để quyết. */}
                    <details data-testid="risk-raw" className="overflow-hidden rounded-group border border-line">
                      <summary className="cursor-pointer px-5 py-2.5 text-secondary text-ink-2 max-lg:py-3">Chi tiết kỹ thuật</summary>
                      <div className="border-t border-line">
                        <FlatTable value={view.risk} testId="risk-row" />
                      </div>
                    </details>
                  </div>
                ) : (
                  <p data-testid="risk-missing" className="rounded-group border border-line px-5 py-3 text-ink-2">
                    {RISK_MISSING_TEXT}
                  </p>
                )}
              </Block>
              <Block title="Người bị ảnh hưởng">
                <div data-testid="affected" className="flex flex-col gap-2">
                  {!affected.is_requester ? (
                    <p role="note" data-testid="affected-other" className="rounded-group bg-orange-bg px-5 py-3 text-orange-ink">
                      <b className="font-semibold">{AFFECTED_OTHER_TEXT}</b> — hành động áp dụng lên tài khoản này, không phải người gửi.
                    </p>
                  ) : null}
                  <dl className="overflow-hidden rounded-group border border-line text-secondary">
                    <div className="flex justify-between gap-4 px-5 py-3">
                      <dt>Tài khoản</dt>
                      <dd data-testid="affected-user" className="font-mono text-ink-2">
                        {affected.user_id}
                      </dd>
                    </div>
                    <div className="flex justify-between gap-4 border-t border-line px-5 py-3">
                      <dt>Quan hệ với người gửi</dt>
                      <dd data-testid="affected-relation" className="text-ink-2">
                        {affected.is_requester ? AFFECTED_SELF_TEXT : AFFECTED_OTHER_TEXT}
                      </dd>
                    </div>
                    <div className="flex justify-between gap-4 border-t border-line px-5 py-3">
                      <dt>Phòng ban</dt>
                      <dd data-testid="affected-department" className="text-ink-2">
                        {affected.department || MISSING_VALUE}
                      </dd>
                    </div>
                    <div className="flex justify-between gap-4 border-t border-line px-5 py-3">
                      <dt>Quản lý</dt>
                      <dd data-testid="affected-manager" data-known={affected.manager.status === "known"} className="text-right text-ink-2">
                        {managerText(affected.manager)}
                      </dd>
                    </div>
                  </dl>
                </div>
              </Block>
              <Block title="Người gửi">
                <dl className="overflow-hidden rounded-group border border-line text-secondary">
                  <div className="flex justify-between gap-4 px-5 py-3">
                    <dt>Họ tên</dt>
                    <dd data-testid="requester-name" className="text-ink-2">
                      {view.requester.full_name || MISSING_VALUE}
                    </dd>
                  </div>
                  <div className="flex justify-between gap-4 border-t border-line px-5 py-3">
                    <dt>Tài khoản</dt>
                    <dd data-testid="requester-user" className="font-mono text-ink-2">
                      {view.requester.user_id || MISSING_VALUE}
                    </dd>
                  </div>
                  <div className="flex justify-between gap-4 border-t border-line px-5 py-3">
                    <dt>Vai trò</dt>
                    <dd className="text-ink-2">{requesterRole}</dd>
                  </div>
                  <div className="flex justify-between gap-4 border-t border-line px-5 py-3">
                    <dt>Phòng ban</dt>
                    <dd className="text-ink-2">{department}</dd>
                  </div>
                </dl>
              </Block>
              <Block title="Căn cứ quy trình">
                <p data-testid="procedure" className="flex flex-col rounded-group border border-line px-5 py-3">
                  <span>{procedureTitle || procedureDoc}</span>
                  {procedureTitle ? <span className="font-mono text-label font-normal text-ink-2">{procedureDoc}</span> : null}
                </p>
              </Block>
              {/* Gọn 13/11 (TA): dữ kiện thường trùng các dòng "dữ kiện" trong bảng hành động bên trái → thu vào khối đóng sẵn
                  (vẫn đủ dữ liệu, bấm là mở). Quyết định dựa trên bảng hành động + mã băm, không đổi. */}
              <section className="flex flex-col gap-2">
                <details data-testid="facts-block" className="group">
                  <summary className="cursor-pointer rounded-group border border-line px-5 py-2.5 text-secondary text-ink-2 group-open:mb-2 max-lg:py-3">
                    Dữ kiện đã kiểm{factCount ? ` (${factCount})` : ""}
                  </summary>
                  <FactTable facts={view.facts} />
                </details>
              </section>
            </aside>
          </div>

          {error ? (
            <p role="alert" className="text-danger">
              {error}
            </p>
          ) : null}
          {sent ? (
            <p role="status" data-testid="decision-sent" className="rounded-group bg-group px-5 py-3.5">
              <b className="font-semibold">{DECISION_SENT}</b>
              {sent.redacted ? ` · ${NOTICES_TEXT}` : ""}
            </p>
          ) : null}
        </section>
      </div>

      {canDecide && !sent ? (
        <div data-testid="decision-bar" className="flex h-19 shrink-0 items-center gap-3 border-t border-line bg-white px-12 max-lg:h-auto max-lg:flex-wrap max-lg:px-4 max-lg:pt-3 max-lg:pb-[calc(0.75rem+env(safe-area-inset-bottom))]">
          <button
            type="button"
            onClick={() => {
              setSheetError(null);
              setSheet(true);
            }}
            disabled={sending}
            className="h-11 rounded-full bg-danger-bg px-5.5 font-semibold text-danger disabled:opacity-60 max-lg:flex-1"
          >
            Từ chối
          </button>
          <span className="grow text-label font-normal text-ink-2 max-lg:order-first max-lg:basis-full">Quyết định được ghi vào nhật ký kiểm toán.</span>
          <button
            type="button"
            onClick={approve}
            disabled={sending}
            className="h-11 rounded-full bg-fpt-blue px-6 font-semibold text-white disabled:opacity-60 max-lg:flex-1"
          >
            {sending && !sheet ? "Đang gửi…" : "Đồng ý thực hiện"}
          </button>
        </div>
      ) : null}

      {canDecide && reflex !== null && !sent ? (
        <Modal label="Xác nhận đồng ý" onClose={() => setReflex(null)}>
          <h2 className="text-center text-heading">Xem kỹ trước khi đồng ý</h2>
          <p data-testid="reflex-text">{reflexText(reflex)}</p>
          <div className="grid grid-cols-2 gap-3">
            {/* Nút mặc định (focus) là "Xem lại": Enter / Esc vội không thành đồng ý. */}
            <button type="button" autoFocus onClick={() => setReflex(null)} className="h-11 rounded-full bg-fpt-blue font-semibold text-white">
              Xem lại
            </button>
            <button
              type="button"
              onClick={() => {
                setReflex(null);
                void send(approveBody(startedAt.current), false);
              }}
              className="h-11 rounded-full bg-button-2 font-semibold text-fpt-blue"
            >
              Vẫn đồng ý
            </button>
          </div>
        </Modal>
      ) : null}

      {canDecide && sheet && !sent ? (
        <RejectSheet
          sending={sending}
          serverError={sheetError}
          onCancel={() => setSheet(false)}
          onSubmit={(reason: ReasonCode, note: string) => void send(rejectBody(reason, note, startedAt.current), true)}
        />
      ) : null}
    </div>
  );
}

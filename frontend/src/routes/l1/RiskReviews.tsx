import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { ApiError } from "../../api/errors.ts";
import { reviews, type Review } from "../../api/riskReviews.ts";
import { useMe } from "../../auth/useAuth.ts";
import { useServerNow } from "../../components/clock.ts";
import { MOCK_ENABLED } from "../../mocks/flag.ts";

const primary = "min-h-11 rounded-full bg-fpt-blue px-6 font-semibold text-white disabled:opacity-60";
const secondary = "min-h-11 text-fpt-blue font-semibold";
const date = (value: string) => new Date(value).toLocaleString("vi-VN");

function reason(code: string | null) {
  if (!code) return "Chưa xác định nguyên nhân";
  if (code === "STALE") return "Hồ sơ cũ";
  if (code === "SPLIT") return "Ý kiến phân tán";
  if (code === "INCOMPLETE") return "Chưa đủ mẫu";
  if (code === "POLICY_GAP") return "Thiếu quy định · Đề xuất Trưởng IT điều phối với chủ quy định";
  if (code === "INVALID_DATA") return "Dữ liệu không hợp lệ";
  if (code === "MISSING_CONTEXT") return "Thiếu dữ kiện";
  return "Cần xác minh dữ kiện";
}

const isVote = (n: number | null): n is number => n !== null && Number.isInteger(n) && n >= 0 && n <= 5;

// `calls` đếm lần gọi model (gọi bù khi lỗi truyền → 6–10), không nói gì về số phiếu — không dùng để ẩn gợi ý.
function advice(row: Review) {
  const a = row.votes_approval;
  const b = row.votes_escalate_l2;
  if (!isVote(a) || !isVote(b) || a + b !== 5) return "Không có gợi ý";
  if (row.reason === "SPLIT" && Math.max(a, b) < 4) return "Không có gợi ý · " + a + " phiếu duyệt, " + b + " L2";
  if (row.reason !== "PENDING_CONFIRMATION") return "Không có gợi ý";
  const suggestion = row.suggested_route === "APPROVAL" && a >= 4 ? "phiếu duyệt"
    : row.suggested_route === "ESCALATE_L2" && b >= 4 ? "L2" : null;
  return suggestion ? "Chỉ tham khảo · Gợi ý " + suggestion + " (" + Math.max(a, b)
    + "/5 phiếu cùng tuyến) · Liên hệ giữa chứng cứ và tài nguyên chưa được xác minh" : "Không có gợi ý";
}

export function RiskReviews() {
  const me = useMe();
  const [demo, setDemo] = useState<typeof reviews>();
  return (
    <section className="flex flex-col gap-6 px-12 py-10 max-lg:px-4 max-lg:py-6">
      <header>
        <h1 className="text-title">Xác minh dữ kiện</h1>
        <p className="text-ink-2">Xác minh không phải phê duyệt. Hệ thống xét lại quy định sau khi nhận dữ kiện.</p>
        {import.meta.env.DEV && MOCK_ENABLED && <button className={secondary} onClick={async () => {
          if (demo) setDemo(undefined);
          else setDemo((await import("../../mocks/fixtures/riskReviews.ts")).demoReviews(me.role === "manager"));
        }}>{demo ? "Thoát giả lập" : "Mở dữ liệu giả lập"}</button>}
        {demo && <p role="note" className="bg-orange-bg p-3 text-orange-ink">Giả lập giao diện · Không gọi mô hình hoặc gửi xác minh thật.</p>}
      </header>
      <Queue key={me.user_id + String(!!demo)} client={demo ?? reviews} />
    </section>
  );
}

function Queue({ client }: { client: typeof reviews }) {
  const me = useMe();
  const [id, select] = useState<number>();
  const [accepted, setAccepted] = useState<string>();
  const [notice, notify] = useState("");
  const query = useQuery({
    queryKey: ["risk-reviews", me.user_id, me.role, client !== reviews],
    queryFn: () => client.list(), retry: false, gcTime: 0,
    staleTime: 15_000, refetchOnWindowFocus: true, refetchOnReconnect: true,
    refetchInterval: (q) => q.state.error instanceof ApiError && [401, 403, 404].includes(q.state.error.status)
      ? false : 30_000,
    refetchIntervalInBackground: false,
  });
  const action = useMutation({
    mutationFn: (send: () => Promise<Review | void>) => send(),
    retry: false,
    onSuccess: async result => {
      notify(result ? "Đã nhận hồ sơ." : "Đã tiếp nhận xác minh (202). Hệ thống đang xét lại. Tải lại để xem tiến trình.");
      if (!result) {
        setAccepted(row ? row.review_id + "-" + row.version : undefined);
        select(undefined);
      }
      await query.refetch();
    },
    onError: async error => {
      select(undefined);
      notify(error instanceof ApiError && error.status === 409
        ? "Hồ sơ đã thay đổi, hết hạn hoặc được người khác nhận (409). Mở lại và kiểm tra trước khi gửi."
        : "Chưa xác nhận được kết quả. Kiểm tra danh sách trước khi thử lại.");
      await query.refetch();
    },
  });
  const busy = action.isPending || query.isFetching;
  const row = query.data?.items.find(item => item.review_id === id);
  const now = useServerNow();
  return <>
    <div className="flex items-center justify-between gap-4">
      <h2 className="font-semibold">Hồ sơ đang chờ</h2>
      <button className={secondary} disabled={busy} onClick={() => { select(undefined); setAccepted(undefined); notify(""); void query.refetch(); }}>Tải lại</button>
    </div>
    {notice && <p role="status" className="rounded-lg bg-orange-bg p-3 text-orange-ink">{notice}</p>}
    {query.isError ? <p role="alert">{query.error instanceof ApiError && query.error.status === 404
      ? "Chức năng xác minh chưa bật." : "Không thể tải hồ sơ. Kiểm tra quyền truy cập và tải lại."}</p>
    : !query.data ? <p>Đang tải…</p> : <>
      {!query.data.items.length && !query.data.manual.length && <p>Không có hồ sơ chờ xác minh.</p>}
      {query.data.has_more && <p>Đang hiển thị 100 hồ sơ gần hạn nhất.</p>}
      {query.data.items.map(item => <article key={item.review_id} className="rounded-lg bg-white p-5 shadow-input">
        <button className="flex w-full flex-wrap items-center justify-between gap-3 text-left" disabled={busy || accepted === item.review_id + "-" + item.version}
          aria-expanded={row === item} onClick={() => { select(row === item ? undefined : item.review_id); notify(""); }}>
          <span className="font-semibold text-fpt-blue">{item.ticket_id}</span>
          <span>{reason(item.reason)}</span>
          <span>{item.no_assignee ? "Không có người đủ điều kiện khi mở" : item.status === "claimed" ? "Đã nhận" : "Chưa nhận"}</span>
          <span className="text-secondary">{item.overdue || Date.parse(item.deadline) <= now ? "Quá hạn" : "Hạn"} · {date(item.deadline)}</span>
        </button>
        {row === item && <Details key={row.version + row.dossier_hash} row={row} busy={busy} now={now}
          claim={() => action.mutate(() => client.claim(row.review_id, {version: row.version}))}
          verify={bindings => action.mutate(() => client.verify(row.review_id, {
            version: row.version, dossier_hash: row.dossier_hash, bindings,
          }))} />}
      </article>)}
      {query.data.manual.length > 0 && <aside className="rounded-lg bg-orange-bg p-5 text-orange-ink">
        <h2 className="font-semibold">Chờ xử lý thủ công · Chưa có hồ sơ để xác minh</h2>
        {query.data.manual.map(item => <p key={item.ticket_id}>{item.ticket_id} · {reason(item.reason)}</p>)}
      </aside>}
    </>}
  </>;
}

function Details({ row, busy, now, claim, verify }: {
  row: Review; busy: boolean; now: number; claim: () => void;
  verify: (bindings: { item_id: string; target: string }[]) => void;
}) {
  const [choices, choose] = useState(new Map<string, string>());
  const expired = (item: Review["items"][number]) => item.state === "expired" ||
    (item.state === "known" && item.expires_at !== null && Date.parse(item.expires_at) <= now);
  const known = row.items.filter(item => item.state === "known");
  const stale = known.some(expired);
  const bindings = known.map(item => ({ item_id: item.id, target: choices.get(item.id) ?? "" }));
  return <div className="mt-4 flex flex-col items-start gap-4">
    <p className="text-ink-2">Hồ sơ #{row.review_id} · Phiên bản {row.version} · {advice(row)}</p>
    {row.items.map(item => <label key={item.id} className="flex w-full flex-wrap items-center justify-between gap-2">
      <span>{item.id} · {item.kind === "note" ? "Ghi chú" : "Dữ kiện"} · {item.source === "backend" ? "Hệ thống" : "L1"} · {
        expired(item) ? "Hết hạn" : item.state === "unknown" ? "Chưa rõ" : "Đã biết"
      }{item.expires_at && " · " + date(item.expires_at)}</span>
      {row.can_verify && item.state === "known" && !stale && <select className="min-h-11 rounded-lg px-4 shadow-input"
        aria-label={"Tài nguyên cho " + item.id} disabled={busy} value={choices.get(item.id) ?? ""}
        onChange={event => choose(new Map(choices).set(item.id, event.target.value))}>
        <option value="">Chọn tài nguyên</option>
        {row.targets.map(target => <option key={target} value={target}>{target}</option>)}
      </select>}
    </label>)}
    {stale ? <p role="alert">Dữ kiện vừa hết hạn. Tải lại trước khi xác minh.</p>
      : !known.length ? <p>Chờ xử lý thủ công. Chưa có dữ kiện còn hiệu lực.</p>
      : row.can_claim ? <button className={primary} disabled={busy} onClick={claim}>{row.status === "claimed" ? "Nhận lại hồ sơ" : "Nhận hồ sơ"}</button>
      : row.can_verify ? <button className={primary} disabled={busy || bindings.some(b => !row.targets.includes(b.target))}
        onClick={() => verify(bindings)}>Gửi xác minh</button> : <p>Hồ sơ đã có người nhận.</p>}
  </div>;
}

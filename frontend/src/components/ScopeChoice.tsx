import { useId, useState } from "react";
import type { RequesterChoice } from "./messages.ts";

function ExactDevice({ device, suffix }: { device: string; suffix: string }) {
  const id = useId();
  const [open, setOpen] = useState(false);
  return <div className="flex flex-wrap items-center gap-x-2 text-label">
    <button type="button" aria-expanded={open} aria-controls={id} onClick={() => setOpen(!open)}
      className="min-h-9 rounded font-semibold text-fpt-blue underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-fpt-blue max-sm:min-h-11">
      {open ? "Ẩn mã máy đầy đủ" : "Xem mã máy đầy đủ"} ({suffix})
    </button>
    <span id={id} hidden={!open} className="wrap-anywhere font-semibold text-ink" data-testid="scope-device-exact">{device}</span>
  </div>;
}

/** Chọn dữ kiện / một việc, không phải xác nhận thao tác. Chỉ nhận tùy chọn từ mẫu backend đã kiểm tra. */
export function ScopeChoice({ choice, disabled = false, onSelect }: { choice: RequesterChoice; disabled?: boolean; onSelect?: (value: string) => void }) {
  const suffix = (value?: string) => value?.split("-").at(-1)?.slice(-4);
  const suffixes = choice.choices.map((row) => suffix(row.device));
  const heading = choice.scopeKind === "multi" ? "Chọn một việc" : choice.scopeKind === "device" ? "Chọn thiết bị" : "Chọn thư mục";
  return <section aria-label={heading} data-testid="requester-scope-options"
    className="flex w-full max-w-2xl flex-col gap-3 rounded-group border border-fpt-blue/30 bg-white p-4 shadow-input sm:p-5">
    <div>
      <h2 className="font-semibold text-ink">{heading}</h2>
      {onSelect ? <p className="mt-1 text-secondary text-ink-2">Chỉ xác định thông tin để tiếp tục. Chưa thực hiện thao tác nào.</p> : null}
    </div>
    <div role="group" aria-label={heading} className="flex flex-col gap-2">
      {choice.choices.map((row, index) => {
        const end = suffix(row.device);
        const mask = row.device && end && suffixes.filter((value) => value === end).length === 1;
        const label = mask ? `Máy có mã kết thúc ${end}` : row.label;
        const content = <>
          <span className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-selected font-semibold text-fpt-blue">{index + 1}</span>
          <span className="min-w-0 grow">
            <span className="block font-semibold text-ink wrap-anywhere">{label}</span>
            {row.detail ? <span className="mt-0.5 block text-secondary text-ink-2">{row.detail}</span> : null}
          </span>
        </>;
        return <div key={row.value} className="rounded-lg border border-line bg-white px-3 py-2">
          {onSelect ?
            <button type="button" disabled={disabled} onClick={() => onSelect(row.value)}
              aria-label={`Chọn ${index + 1}: ${label}${row.detail ? `, ${row.detail}` : ""}`}
              className="flex min-h-12 w-full min-w-0 items-center gap-3 rounded-md py-1 text-left disabled:opacity-60 hover:bg-group focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-fpt-blue">
              {content}
              <span aria-hidden="true" className="shrink-0 font-semibold text-fpt-blue">Chọn ›</span>
            </button> : <div className="flex min-w-0 items-center gap-3 py-1">{content}</div>}
          {mask ? <div className="ml-11"><ExactDevice device={row.device!} suffix={end!} /></div> : null}
        </div>;
      })}
    </div>
    {choice.remainder ? <p className="text-secondary text-ink-2">{choice.remainder}</p> : null}
    {choice.manual && onSelect ? <>
      <p className="text-secondary text-ink-2">Nếu chưa thấy thông tin đúng, bạn có thể nhập giá trị chính xác ở ô trả lời bên dưới.</p>
      <details className="text-secondary text-ink-2">
        <summary className="min-h-9 cursor-pointer font-semibold text-fpt-blue focus-visible:outline-2 focus-visible:outline-fpt-blue">Cách nhập thủ công</summary>
        <p className="mt-1 whitespace-pre-line wrap-anywhere">{choice.manual}</p>
      </details>
    </> : null}
  </section>;
}

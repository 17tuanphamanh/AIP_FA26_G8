import { type ReactNode, useId } from "react";
import { NOTE_LABEL, splitRejectionNote } from "./messages.ts";

// Tin `rejection`: câu từ chối + lý do giữ nguyên, ghi chú của người duyệt nằm trong khối riêng có nhãn. Ghi chú do người gõ →
// luôn là chữ thuần (không Markdown, không HTML). Không tách được → `fallback` (cách hiện cũ của nơi gọi).
export function RejectionText({ text, fallback }: { text: string; fallback: ReactNode }) {
  const labelId = useId();
  const parts = splitRejectionNote(text);
  if (!parts) return fallback;
  return (
    <>
      <p className="whitespace-pre-line wrap-anywhere">{parts.head}</p>
      <div
        role="note"
        aria-labelledby={labelId}
        data-testid="rejection-note"
        className="flex w-fit max-w-full min-w-0 flex-col gap-1 self-start rounded-xl border border-line bg-selected/40 px-3 py-2.5"
      >
        <p id={labelId} className="flex items-center gap-1.5 text-label text-fpt-blue">
          <svg
            aria-hidden="true"
            viewBox="0 0 16 16"
            className="size-3.5 shrink-0"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinejoin="round"
          >
            <path d="M4 2.5h8a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2H7.5L4.5 14v-2.5H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2Z" />
          </svg>
          {NOTE_LABEL}
        </p>
        <p className="text-secondary whitespace-pre-wrap text-ink wrap-anywhere">{parts.note}</p>
      </div>
    </>
  );
}

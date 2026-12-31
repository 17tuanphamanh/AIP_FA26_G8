import { useId } from "react";
import type { RequesterChoice } from "./messages.ts";
import { ScopeChoice } from "./ScopeChoice.tsx";

function ModeIcon({ guidance }: { guidance: boolean }) {
  return (
    <svg aria-hidden="true" className="size-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
      {guidance ? (
        <><path d="M12 6.5C9.8 5 6.5 4 3 4.5v14c3.5-.5 6.8.5 9 2 2.2-1.5 5.5-2.5 9-2v-14C17.5 4 14.2 5 12 6.5Z" /><path d="M12 6.5v14" /></>
      ) : (
        <><rect x="5" y="4" width="14" height="16" rx="2" /><path d="m8.5 11 2.2 2.2L15.5 8.5M9 16h6" /></>
      )}
    </svg>
  );
}

export function RequesterChoiceButtons({
  choice, selected, disabled, onSelect,
}: { choice: RequesterChoice; selected?: string; disabled: boolean; onSelect: (value: string) => void }) {
  const id = useId();
  // Chọn mục đích và xác nhận giao dịch là hai kiểu điều khiển riêng, không có lựa chọn mặc định.
  if (choice.scopeKind) return <ScopeChoice choice={choice} disabled={disabled} onSelect={onSelect} />;
  const mode = choice.choices.some((option) => option.label === "Hướng dẫn");
  if (mode) return (
    <div role="group" aria-label="Lựa chọn của bạn" className="grid w-full max-w-xl grid-cols-1 gap-3 sm:grid-cols-2" data-testid="requester-mode-options">
      {choice.choices.map((option, index) => {
        const guidance = option.label === "Hướng dẫn";
        const pressed = selected === option.value;
        const description = `${id}-${index}`;
        return (
          <button key={option.value} type="button" disabled={disabled}
            aria-label={option.label} aria-describedby={description}
            aria-pressed={selected === undefined ? undefined : pressed}
            onClick={() => onSelect(option.value)}
            className={`flex min-h-24 min-w-0 items-start gap-3 rounded-group border px-4 py-3 text-left disabled:opacity-60 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-fpt-blue ${pressed ? "border-fpt-blue bg-selected" : "border-fpt-blue/30 bg-white hover:border-fpt-blue hover:bg-group"}`}>
            <span className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-selected text-fpt-blue"><ModeIcon guidance={guidance} /></span>
            <span className="flex min-w-0 grow flex-col gap-1">
              <span className="font-semibold text-fpt-blue">{option.label}</span>
              <span id={description} className="text-secondary font-normal text-ink-2">{guidance ? "Xem cách tự xử lý." : "Nhờ hệ thống xử lý."}</span>
            </span>
            <svg aria-hidden="true" className="mt-1 size-4 shrink-0 text-fpt-blue" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"><path d="m8 5 5 5-5 5" /></svg>
          </button>
        );
      })}
    </div>
  );
  return (
    <div role="group" aria-label="Xác nhận thao tác" data-testid="requester-confirmation-actions"
      className="grid w-full grid-cols-1 gap-2 sm:grid-cols-2">
      {choice.choices.map((option) => {
        const confirm = option.label === "Xác nhận thực hiện";
        return (
          <button key={option.value} type="button" disabled={disabled}
            aria-pressed={selected === undefined ? undefined : selected === option.value}
            onClick={() => onSelect(option.value)}
            className={`min-h-12 rounded-lg border px-4 py-3 text-secondary font-semibold disabled:opacity-60 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-fpt-blue ${selected === option.value ? "border-fpt-blue bg-selected text-fpt-blue" : confirm ? "border-fpt-blue bg-fpt-blue text-white hover:bg-fpt-blue/90" : "border-line bg-white text-ink hover:border-fpt-blue hover:bg-group"}`}>
            {confirm ? "Đúng, thực hiện" : "Không đúng, hủy"}
          </button>
        );
      })}
    </div>
  );
}

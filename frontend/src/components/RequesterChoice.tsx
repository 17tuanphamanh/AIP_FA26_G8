import type { RequesterChoice } from "./messages.ts";

export function RequesterChoiceButtons({
  choice, selected, disabled, onSelect,
}: { choice: RequesterChoice; selected?: string; disabled: boolean; onSelect: (value: string) => void }) {
  return (
    <div role="group" aria-label="Lựa chọn của bạn" className="flex flex-wrap gap-2">
      {choice.choices.map((option) => (
        <button key={option.value} type="button" disabled={disabled}
          aria-pressed={selected === undefined ? undefined : selected === option.value}
          onClick={() => onSelect(option.value)}
          className={`min-h-11 rounded-full border border-line px-5 py-2 text-secondary font-semibold disabled:opacity-60 ${selected === option.value || (selected === undefined && option.label !== "Hủy thao tác") ? "bg-fpt-blue text-white" : "bg-white text-ink"}`}>
          {option.label}
        </button>
      ))}
    </div>
  );
}

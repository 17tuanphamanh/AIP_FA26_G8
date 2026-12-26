// Ghi chú của người duyệt trong tin từ chối: khối riêng có nhãn, chữ thuần, không mất chữ; lệch mẫu → hiện nguyên tin như cũ.
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { Conversation } from "./Conversation.tsx";
import { DigestMessage } from "./DigestMessage.tsx";
import { normalizeConversation, NOTE_LABEL, splitRejectionNote } from "./messages.ts";

afterEach(cleanup);

const HEAD = "Yêu cầu cài đặt phần mềm cho máy LAP-0342 chưa được duyệt. Lý do: không đủ thẩm quyền.";
const withNote = (note: string) => `${HEAD} ${NOTE_LABEL} ${note}`;
const show = (text: string, kind = "rejection") =>
  render(<Conversation messages={normalizeConversation([{ role: "assistant", kind, text }])} />);

describe("splitRejectionNote", () => {
  it.each([
    ["thường", "out src"],
    ["tự chứa dấu phân cách", `xem lại. ${NOTE_LABEL} lần 2`],
    ["nhiều dòng, khoảng trắng cuối", "dòng 1\n  dòng 2 "],
    ["có thẻ và Markdown", "<b>x</b> **y**"],
  ])("ghi chú %s → giữ nguyên từng ký tự", (_label, note) => {
    expect(splitRejectionNote(withNote(note))).toEqual({ head: HEAD, note });
  });

  it("câu chung (không nhãn hành động) cũng tách được", () => {
    const head = "Yêu cầu của bạn chưa được duyệt. Lý do: không nêu.";
    expect(splitRejectionNote(`${head} ${NOTE_LABEL} x`)).toEqual({ head, note: "x" });
  });

  it.each([
    ["không có ghi chú", HEAD],
    ["ghi chú rỗng", `${HEAD} ${NOTE_LABEL}`],
    ["ghi chú toàn khoảng trắng", withNote("   ")],
    ["thiếu lý do", `Yêu cầu của bạn chưa được duyệt. ${NOTE_LABEL} x`],
    ["phần đầu có thêm câu lạ", `${HEAD} Câu khác. ${NOTE_LABEL} x`],
    ["luật cấm (B12)", `Theo quy định của công ty, yêu cầu này không được phép thực hiện. ${NOTE_LABEL} x`],
  ])("%s → null", (_label, text) => expect(splitRejectionNote(text)).toBeNull());
});

describe("tin từ chối trên màn chat", () => {
  it("ghi chú nằm trong khối role=note có nhãn; lý do ở ngoài khối", () => {
    show(withNote("out src"));
    const note = screen.getByRole("note", { name: NOTE_LABEL });
    expect(note.textContent).toBe(`${NOTE_LABEL}out src`);
    expect(note.contains(screen.getByText(HEAD))).toBe(false);
  });

  it("ghi chú dài không dấu cách: đủ chữ, có lớp ngắt dòng (màn hẹp không tràn)", () => {
    const long = "a".repeat(600);
    show(withNote(long));
    expect(screen.getByText(long).className).toContain("wrap-anywhere");
    expect(screen.getByTestId("rejection-note").className).toContain("min-w-0");
  });

  it("thẻ HTML / Markdown trong ghi chú hiện như chữ, không thành phần tử", () => {
    const evil = '<img src=x onerror="alert(1)"> **đậm** [bẫy](javascript:alert(1))';
    show(withNote(evil));
    const note = screen.getByTestId("rejection-note");
    expect(note.textContent).toBe(`${NOTE_LABEL}${evil}`);
    expect(note.querySelector("img, strong, a")).toBeNull();
  });

  it("không ghi chú → một đoạn như cũ, không có khối trống", () => {
    show(HEAD);
    expect(screen.getByText(HEAD)).toBeTruthy();
    expect(screen.queryByRole("note")).toBeNull();
  });

  it.each(["answer", "result", "escalation", "kieu_la"])("kind %s có cùng chữ → KHÔNG tách", (kind) => {
    const { container } = show(withNote("out src"), kind);
    expect(screen.queryByRole("note")).toBeNull();
    expect(container.textContent).toContain(withNote("out src"));
  });

  it("tin tổng hợp nhiều ý: chỉ khối rejection tách ghi chú, vẫn là chữ thuần", () => {
    const base = { title: "Cài đặt phần mềm", needs: "none" as const, text: withNote("**out** src") };
    render(
      <DigestMessage
        digest={{
          round: 1,
          items: [
            { ...base, child_id: "c-1", index: 1, kind: "rejection" },
            { ...base, child_id: "c-2", index: 2, kind: "result" },
          ],
        }}
      />,
    );
    const [rejected] = screen.getAllByTestId("digest-item");
    const notes = screen.getAllByRole("note");
    expect(notes).toHaveLength(1);
    expect(rejected?.contains(notes[0] ?? null)).toBe(true);
    expect(notes[0]?.textContent).toBe(`${NOTE_LABEL}**out** src`);
  });
});

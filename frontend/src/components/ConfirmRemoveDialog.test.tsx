import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ConfirmRemoveDialog } from "./ConfirmRemoveDialog";
import type { Store } from "../types";

const store: Store = {
  id: "s1", name: "Nightfall", url: "https://nightfall.example", domain: "nightfall.example", logo_url: null,
  banner_url: null, accent_color: null, status: "ready", kind: "shopping", status_detail: null, product_count: 12,
  created_at: "", last_refresh_succeeded_at: null,
};

describe("dialog accessibility (ConfirmRemoveDialog)", () => {
  it("is a labelled modal dialog that takes focus", () => {
    render(<ConfirmRemoveDialog store={store} onCancel={() => {}} onConfirm={() => {}} isRemoving={false} />);
    const dialog = screen.getByRole("alertdialog", { name: 'Remove "Nightfall"?' });
    expect(dialog).toHaveAttribute("aria-modal", "true");
    expect(screen.getByRole("button", { name: "Cancel" })).toHaveFocus();
  });

  it("closes on Escape, but not while the removal is in progress", () => {
    const onCancel = vi.fn();
    const { rerender } = render(<ConfirmRemoveDialog store={store} onCancel={onCancel} onConfirm={() => {}} isRemoving={false} />);
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onCancel).toHaveBeenCalledTimes(1);
    rerender(<ConfirmRemoveDialog store={store} onCancel={onCancel} onConfirm={() => {}} isRemoving />);
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onCancel).toHaveBeenCalledTimes(1);
  });

  it("traps Tab focus inside the dialog", async () => {
    render(
      <>
        <button>outside</button>
        <ConfirmRemoveDialog store={store} onCancel={() => {}} onConfirm={() => {}} isRemoving={false} />
      </>,
    );
    const cancel = screen.getByRole("button", { name: "Cancel" });
    const remove = screen.getByRole("button", { name: "Remove Store" });
    expect(cancel).toHaveFocus();
    await userEvent.tab();
    expect(remove).toHaveFocus();
    await userEvent.tab();
    expect(cancel).toHaveFocus(); // wrapped, never reached "outside"
    await userEvent.tab({ shift: true });
    expect(remove).toHaveFocus();
  });

  it("restores focus to the opener when it closes", () => {
    const opener = document.createElement("button");
    opener.textContent = "open";
    document.body.appendChild(opener);
    opener.focus();
    const { unmount } = render(<ConfirmRemoveDialog store={store} onCancel={() => {}} onConfirm={() => {}} isRemoving={false} />);
    expect(opener).not.toHaveFocus();
    unmount();
    expect(opener).toHaveFocus();
    opener.remove();
  });
});

import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import PasswordInput from "./PasswordInput.jsx";

describe("PasswordInput", () => {
  it("masks the value by default and reveals it as plain text on toggle", () => {
    render(
      <PasswordInput label="Password" value="secret123" onChange={() => {}} />,
    );

    const input = screen.getByLabelText(/^password$/i);
    expect(input).toHaveAttribute("type", "password");

    fireEvent.click(screen.getByRole("button", { name: /show password/i }));
    expect(input).toHaveAttribute("type", "text");

    fireEvent.click(screen.getByRole("button", { name: /hide password/i }));
    expect(input).toHaveAttribute("type", "password");
  });

  it("doesn't submit the surrounding form when the toggle is clicked", () => {
    const onSubmit = vi.fn((e) => e.preventDefault());
    render(
      <form onSubmit={onSubmit}>
        <PasswordInput label="Password" value="secret123" onChange={() => {}} />
      </form>,
    );

    fireEvent.click(screen.getByRole("button", { name: /show password/i }));

    expect(onSubmit).not.toHaveBeenCalled();
  });
});

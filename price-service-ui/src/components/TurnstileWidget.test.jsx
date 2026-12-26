import { cleanup, render, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import TurnstileWidget from "./TurnstileWidget.jsx";

// window.turnstile pre-set (not loaded via the real Cloudflare script,
// which jsdom can't meaningfully fetch/execute): loadTurnstileScript's
// own `if (window.turnstile) return Promise.resolve();` short-circuit
// means the component behaves exactly as it would once the real
// script has already loaded.
describe("TurnstileWidget", () => {
  let renderMock;
  let removeMock;

  beforeEach(() => {
    renderMock = vi.fn(() => "widget-id-1");
    removeMock = vi.fn();
    window.turnstile = { render: renderMock, remove: removeMock };
  });

  afterEach(() => {
    cleanup();
    delete window.turnstile;
  });

  it("renders the widget with the given site key", async () => {
    render(<TurnstileWidget siteKey="0xTESTSITEKEY" onVerify={() => {}} />);
    await waitFor(() => expect(renderMock).toHaveBeenCalledTimes(1));
    const [, options] = renderMock.mock.calls[0];
    expect(options.sitekey).toBe("0xTESTSITEKEY");
  });

  it("calls onVerify with the solved token via the widget's own callback", async () => {
    const onVerify = vi.fn();
    render(<TurnstileWidget siteKey="0xTESTSITEKEY" onVerify={onVerify} />);
    await waitFor(() => expect(renderMock).toHaveBeenCalledTimes(1));
    const [, options] = renderMock.mock.calls[0];
    options.callback("solved-token");
    expect(onVerify).toHaveBeenCalledWith("solved-token");
  });

  it("calls onError on the widget's own error-callback", async () => {
    const onError = vi.fn();
    render(
      <TurnstileWidget
        siteKey="0xTESTSITEKEY"
        onVerify={() => {}}
        onError={onError}
      />,
    );
    await waitFor(() => expect(renderMock).toHaveBeenCalledTimes(1));
    const [, options] = renderMock.mock.calls[0];
    options["error-callback"]();
    expect(onError).toHaveBeenCalledTimes(1);
  });

  it("calls onError on token expiry", async () => {
    const onError = vi.fn();
    render(
      <TurnstileWidget
        siteKey="0xTESTSITEKEY"
        onVerify={() => {}}
        onError={onError}
      />,
    );
    await waitFor(() => expect(renderMock).toHaveBeenCalledTimes(1));
    const [, options] = renderMock.mock.calls[0];
    options["expired-callback"]();
    expect(onError).toHaveBeenCalledTimes(1);
  });

  it("removes the widget on unmount", async () => {
    const { unmount } = render(
      <TurnstileWidget siteKey="0xTESTSITEKEY" onVerify={() => {}} />,
    );
    await waitFor(() => expect(renderMock).toHaveBeenCalledTimes(1));
    unmount();
    expect(removeMock).toHaveBeenCalledWith("widget-id-1");
  });

  it("does not throw on unmount if the widget's own remove() throws", async () => {
    // `/code-review high` nit (2026-12-26): Cloudflare's remove() can
    // throw for an already-invalidated (e.g. auto-expired) widget id.
    removeMock.mockImplementation(() => {
      throw new Error("widget already invalidated");
    });
    const { unmount } = render(
      <TurnstileWidget siteKey="0xTESTSITEKEY" onVerify={() => {}} />,
    );
    await waitFor(() => expect(renderMock).toHaveBeenCalledTimes(1));
    expect(() => unmount()).not.toThrow();
  });

  it("invokes the latest onVerify closure without re-rendering the widget on a prop identity change alone", async () => {
    const firstOnVerify = vi.fn();
    const { rerender } = render(
      <TurnstileWidget siteKey="0xTESTSITEKEY" onVerify={firstOnVerify} />,
    );
    await waitFor(() => expect(renderMock).toHaveBeenCalledTimes(1));

    const secondOnVerify = vi.fn();
    rerender(
      <TurnstileWidget siteKey="0xTESTSITEKEY" onVerify={secondOnVerify} />,
    );
    // Still just the one render() call -- tearing the widget down and
    // recreating it on every parent re-render would discard a solve
    // already in progress.
    expect(renderMock).toHaveBeenCalledTimes(1);

    const [, options] = renderMock.mock.calls[0];
    options.callback("tok");
    expect(firstOnVerify).not.toHaveBeenCalled();
    expect(secondOnVerify).toHaveBeenCalledWith("tok");
  });

  it("re-renders the widget when the site key itself changes", async () => {
    const { rerender } = render(
      <TurnstileWidget siteKey="0xFIRSTKEY" onVerify={() => {}} />,
    );
    await waitFor(() => expect(renderMock).toHaveBeenCalledTimes(1));

    rerender(<TurnstileWidget siteKey="0xSECONDKEY" onVerify={() => {}} />);
    await waitFor(() => expect(renderMock).toHaveBeenCalledTimes(2));
    expect(removeMock).toHaveBeenCalledWith("widget-id-1");
    expect(renderMock.mock.calls[1][1].sitekey).toBe("0xSECONDKEY");
  });
});

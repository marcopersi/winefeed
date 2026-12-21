import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";

const ITEM_SELECTOR = '[role="menuitem"], [role="option"]';
const PANEL_SELECTOR = '[role="menu"], [role="listbox"]';
const VIEWPORT_MARGIN = 8;

/**
 * Shared open/close behaviour for the header's two dropdown menus
 * (language switcher, admin nav): click-outside-to-close, Escape
 * returns focus to the trigger, and arrow/Home/End move focus between
 * items while the menu is open. Each caller owns its own markup --
 * this only owns the interaction.
 */
export function useDropdown() {
  const [open, setOpen] = useState(false);
  const containerRef = useRef(null);
  const triggerRef = useRef(null);

  const close = useCallback(() => setOpen(false), []);
  const toggle = useCallback(() => setOpen((wasOpen) => !wasOpen), []);

  // The panel is right-aligned under its trigger by default (CSS `right:
  // 0`) -- correct when the trigger sits near the header's right edge
  // (the common desktop case), but on a narrow viewport the header wraps
  // and a trigger can end up near the LEFT edge instead, where a
  // right-aligned panel runs off-screen. Flips to left-aligned post-open
  // if the measured panel would overflow the viewport.
  useLayoutEffect(() => {
    if (!open) return undefined;
    const panel = containerRef.current?.querySelector(PANEL_SELECTOR);
    if (!panel) return undefined;
    panel.style.left = "";
    panel.style.right = "0";
    const { left } = panel.getBoundingClientRect();
    if (left < VIEWPORT_MARGIN) {
      panel.style.right = "auto";
      panel.style.left = "0";
    }
    return undefined;
  }, [open]);

  useEffect(() => {
    if (!open) return undefined;

    function handlePointerDown(event) {
      if (
        containerRef.current &&
        !containerRef.current.contains(event.target)
      ) {
        setOpen(false);
      }
    }

    function getItems() {
      return Array.from(
        containerRef.current?.querySelectorAll(ITEM_SELECTOR) ?? [],
      );
    }

    function focusByDelta(delta) {
      const items = getItems();
      if (items.length === 0) return;
      const currentIndex = items.indexOf(document.activeElement);
      const nextIndex =
        currentIndex === -1
          ? 0
          : (currentIndex + delta + items.length) % items.length;
      items[nextIndex].focus();
    }

    function focusEdge(end) {
      const items = getItems();
      if (items.length === 0) return;
      items[end === "start" ? 0 : items.length - 1].focus();
    }

    function handleKeyDown(event) {
      switch (event.key) {
        case "Escape":
          event.stopPropagation();
          setOpen(false);
          triggerRef.current?.focus();
          break;
        case "ArrowDown":
          event.preventDefault();
          focusByDelta(1);
          break;
        case "ArrowUp":
          event.preventDefault();
          focusByDelta(-1);
          break;
        case "Home":
          event.preventDefault();
          focusEdge("start");
          break;
        case "End":
          event.preventDefault();
          focusEdge("end");
          break;
        default:
          break;
      }
    }

    document.addEventListener("mousedown", handlePointerDown);
    containerRef.current?.addEventListener("keydown", handleKeyDown);
    const container = containerRef.current;
    return () => {
      document.removeEventListener("mousedown", handlePointerDown);
      container?.removeEventListener("keydown", handleKeyDown);
    };
  }, [open]);

  return { open, setOpen, close, toggle, containerRef, triggerRef };
}

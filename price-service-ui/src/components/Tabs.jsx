import { useEffect, useRef, useState } from "react";

export default function Tabs({ tabs, activeId, onChange }) {
  const listRef = useRef(null);
  const buttonRefs = useRef({});
  const [indicator, setIndicator] = useState(null);

  useEffect(() => {
    const button = buttonRefs.current[activeId];
    const list = listRef.current;
    if (!button || !list) {
      return;
    }
    const listRect = list.getBoundingClientRect();
    const buttonRect = button.getBoundingClientRect();
    setIndicator({
      left: buttonRect.left - listRect.left,
      width: buttonRect.width,
    });
  }, [activeId, tabs]);

  return (
    <div className="tabs" role="tablist" ref={listRef}>
      {tabs.map((tab) => (
        <button
          key={tab.id}
          ref={(el) => {
            buttonRefs.current[tab.id] = el;
          }}
          type="button"
          role="tab"
          id={`tab-${tab.id}`}
          aria-selected={activeId === tab.id}
          // Only the active route's panel div is actually mounted (App.jsx
          // renders one matching <Route> at a time) -- pointing the
          // inactive tab's aria-controls at a panel id that doesn't exist
          // in the DOM is itself an accessibility bug, so it's omitted
          // instead.
          aria-controls={activeId === tab.id ? `tabpanel-${tab.id}` : undefined}
          className="tab-button"
          onClick={() => onChange(tab.id)}
        >
          {tab.label}
        </button>
      ))}
      {indicator && (
        <span
          className="tab-indicator"
          style={{ left: indicator.left, width: indicator.width }}
        />
      )}
    </div>
  );
}

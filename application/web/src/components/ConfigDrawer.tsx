import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";

interface Props {
  title: string;
  options: string[];
  selected: string[];
  anchorEl: HTMLElement | null;
  mode?: "multi" | "single";
  onChange: (next: string[]) => void;
  onClose: () => void;
  footer?: ReactNode;
  /** "above" opens over the anchor, right-aligned (composer controls). */
  side?: "beside" | "above";
  /** "menu" is a compact macOS-style list for the composer model picker. */
  variant?: "default" | "menu";
}

const MENU_GAP = 8;
const VIEWPORT_PAD = 8;
/** Prefer this panel height when the viewport allows it. */
const MENU_PREFERRED_HEIGHT = 720;
const MENU_MIN_WIDTH = 280;
const MENU_ITEM_HEIGHT = 36;
const MENU_CHROME_HEIGHT = 56;
const MENU_FOOTER_HEIGHT = 88;

type Placement = "right" | "left" | "above";

function estimateMenuHeight(optionCount: number, hasFooter: boolean): number {
  return (
    MENU_CHROME_HEIGHT +
    Math.max(optionCount, 1) * MENU_ITEM_HEIGHT +
    (hasFooter ? MENU_FOOTER_HEIGHT : 0)
  );
}

function samePosition(
  prev: {
    left: number;
    top: number;
    width: number;
    maxHeight: number;
    placement: Placement;
  } | null,
  next: {
    left: number;
    top: number;
    width: number;
    maxHeight: number;
    placement: Placement;
  },
): boolean {
  return Boolean(
    prev &&
      prev.left === next.left &&
      prev.top === next.top &&
      prev.width === next.width &&
      prev.maxHeight === next.maxHeight &&
      prev.placement === next.placement,
  );
}

export function ConfigDrawer({
  title,
  options,
  selected,
  anchorEl,
  mode = "multi",
  onChange,
  onClose,
  footer,
  side = "beside",
  variant = "default",
}: Props) {
  const isMenu = variant === "menu";
  const menuRef = useRef<HTMLDivElement>(null);
  const didScrollSelectedRef = useRef(false);
  const [position, setPosition] = useState<{
    left: number;
    top: number;
    width: number;
    maxHeight: number;
    placement: Placement;
  } | null>(null);

  function toggle(option: string) {
    if (mode === "single") {
      onChange([option]);
      onClose();
      return;
    }
    if (selected.includes(option)) {
      onChange(selected.filter((s) => s !== option));
    } else {
      onChange([...selected, option]);
    }
  }

  function updatePosition() {
    if (!anchorEl) return;
    const rect = anchorEl.getBoundingClientRect();
    const preferredWidth = Math.max(rect.width, MENU_MIN_WIDTH);
    const preferred = Math.min(
      MENU_PREFERRED_HEIGHT,
      Math.floor(window.innerHeight - VIEWPORT_PAD * 2),
    );

    if (side === "above") {
      const measuredWidth = menuRef.current?.offsetWidth ?? 0;
      const width = isMenu
        ? Math.min(
            Math.max(measuredWidth || 196, 168),
            window.innerWidth - VIEWPORT_PAD * 2,
          )
        : Math.min(MENU_MIN_WIDTH, window.innerWidth - VIEWPORT_PAD * 2);
      const anchorTop = rect.top;
      const menuGap = isMenu ? 6 : MENU_GAP;
      const left = Math.max(VIEWPORT_PAD, Math.min(rect.right - width, window.innerWidth - width - VIEWPORT_PAD));
      const rowHeight = isMenu ? 26 : MENU_ITEM_HEIGHT;
      const chrome = isMenu ? 12 : estimateMenuHeight(0, Boolean(footer)) - MENU_ITEM_HEIGHT;
      const maxHeight = Math.max(120, Math.min(preferred, anchorTop - menuGap - VIEWPORT_PAD));
      const height = Math.min(
        menuRef.current?.offsetHeight || chrome + options.length * rowHeight,
        maxHeight,
      );
      const top = Math.max(VIEWPORT_PAD, anchorTop - menuGap - height);
      const next = { left, top, width, maxHeight, placement: "above" as const };
      setPosition((prev) => (samePosition(prev, next) ? prev : next));
      return;
    }

    const spaceRight = Math.max(0, window.innerWidth - rect.right - MENU_GAP - VIEWPORT_PAD);
    const spaceLeft = Math.max(0, rect.left - MENU_GAP - VIEWPORT_PAD);
    const placement: Placement =
      spaceRight >= Math.min(preferredWidth, 200) || spaceRight >= spaceLeft
        ? "right"
        : "left";
    const sideSpace = placement === "right" ? spaceRight : spaceLeft;
    const width = Math.min(preferredWidth, Math.max(220, sideSpace || preferredWidth));

    const left =
      placement === "right"
        ? Math.min(rect.right + MENU_GAP, window.innerWidth - width - VIEWPORT_PAD)
        : Math.max(VIEWPORT_PAD, rect.left - MENU_GAP - width);

    // Align with the clicked row. Shift up only when the real menu height
    // would overflow the viewport, not when a tall reserved panel would.
    const measuredHeight = menuRef.current?.offsetHeight ?? 0;
    const estimatedHeight = Math.min(
      preferred,
      estimateMenuHeight(options.length, Boolean(footer)),
    );
    const layoutHeight = measuredHeight > 0 ? measuredHeight : estimatedHeight;

    let top = rect.top;
    const overflowBottom = top + layoutHeight - (window.innerHeight - VIEWPORT_PAD);
    if (overflowBottom > 0) top -= overflowBottom;
    top = Math.max(VIEWPORT_PAD, top);

    const maxHeight = Math.min(
      preferred,
      Math.max(120, window.innerHeight - top - VIEWPORT_PAD),
    );

    const next = {
      left,
      top,
      width,
      maxHeight,
      placement,
    };
    setPosition((prev) => (samePosition(prev, next) ? prev : next));
  }

  useLayoutEffect(() => {
    updatePosition();
    if (!isMenu || didScrollSelectedRef.current) return;
    const selectedEl = menuRef.current?.querySelector<HTMLElement>("[aria-checked='true']");
    if (!selectedEl) return;
    selectedEl.scrollIntoView({ block: "nearest" });
    didScrollSelectedRef.current = true;
  }, [anchorEl, options.length, footer, position, isMenu]);

  useEffect(() => {
    if (!anchorEl) return;

    updatePosition();
    window.addEventListener("resize", updatePosition);
    window.addEventListener("scroll", updatePosition, true);

    function onPointerDown(e: MouseEvent) {
      const target = e.target as Node;
      if (menuRef.current?.contains(target)) return;
      if (anchorEl?.contains(target)) return;
      onClose();
    }

    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") onClose();
    }

    document.addEventListener("mousedown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("resize", updatePosition);
      window.removeEventListener("scroll", updatePosition, true);
      document.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [anchorEl, onClose]);

  if (!position) return null;

  return createPortal(
    <div
      ref={menuRef}
      className={`config-popover is-side is-${position.placement}${isMenu ? " is-menu" : ""}`}
      role={isMenu ? "menu" : "dialog"}
      aria-label={title}
      style={{
        left: position.left,
        top: position.top,
        width: isMenu ? "max-content" : position.width,
        maxWidth: isMenu ? "min(320px, calc(100vw - 16px))" : undefined,
        maxHeight: position.maxHeight,
      }}
    >
      {isMenu ? null : (
        <div className="config-popover-header">
          <span className="config-popover-title">{title}</span>
          <button
            type="button"
            className="config-popover-close"
            aria-label="닫기"
            onClick={onClose}
          >
            ×
          </button>
        </div>
      )}
      <div className="config-popover-list">
        {options.length === 0 ? (
          <div className="config-popover-empty">선택할 항목이 없습니다.</div>
        ) : (
          options.map((option) => {
            const isSelected = selected.includes(option);
            if (mode === "single") {
              return (
                <button
                  key={option}
                  type="button"
                  className={`config-popover-item config-popover-choice${isSelected ? " is-selected" : ""}`}
                  role="menuitemradio"
                  aria-checked={isSelected}
                  onClick={() => toggle(option)}
                >
                  {isMenu ? (
                    <span className="config-popover-check" aria-hidden="true">
                      {isSelected ? "✓" : ""}
                    </span>
                  ) : null}
                  <span>{option}</span>
                  {!isMenu && isSelected ? (
                    <span className="config-popover-check" aria-hidden="true">✓</span>
                  ) : null}
                </button>
              );
            }
            return (
              <label key={option} className="config-popover-item">
                <input
                  type="checkbox"
                  checked={isSelected}
                  onChange={() => toggle(option)}
                />
                <span>{option}</span>
              </label>
            );
          })
        )}
      </div>
      {footer ? <div className="config-popover-footer">{footer}</div> : null}
    </div>,
    document.body,
  );
}

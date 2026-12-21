import { useEffect } from "react";

const MOBILE_BREAKPOINT_PX = 768;
/** Ignore small visual-viewport shrink from the browser toolbar. */
const KEYBOARD_SHRINK_PX = 120;

function clearShellFit(shell: HTMLElement) {
  shell.style.height = "";
  shell.style.transform = "";
}

function resetDocumentScroll() {
  if (window.scrollY !== 0 || document.documentElement.scrollTop !== 0) {
    window.scrollTo(0, 0);
  }
}

/**
 * Keep the chat shell inside the visible viewport on phones.
 * iOS pans the visual viewport when the keyboard opens; Android may do the
 * same unless the viewport opts into interactive-widget=resizes-content.
 */
export function useVisualViewportShell() {
  useEffect(() => {
    const viewport = window.visualViewport;
    if (!viewport) return;

    const sync = () => {
      const shell = document.querySelector<HTMLElement>(".app-shell");
      if (!shell) return;

      resetDocumentScroll();

      const mobile = window.innerWidth <= MOBILE_BREAKPOINT_PX;
      const zoomed = viewport.scale > 1.01;
      if (!mobile || zoomed) {
        clearShellFit(shell);
        return;
      }

      const shrunkBy = window.innerHeight - viewport.height;
      const panned = viewport.offsetTop > 1 || shrunkBy > KEYBOARD_SHRINK_PX;
      if (!panned) {
        clearShellFit(shell);
        return;
      }

      shell.style.height = `${viewport.height}px`;
      shell.style.transform =
        viewport.offsetTop > 0 ? `translateY(${viewport.offsetTop}px)` : "";
    };

    sync();
    viewport.addEventListener("resize", sync);
    viewport.addEventListener("scroll", sync);
    window.addEventListener("resize", sync);
    return () => {
      viewport.removeEventListener("resize", sync);
      viewport.removeEventListener("scroll", sync);
      window.removeEventListener("resize", sync);
      const shell = document.querySelector<HTMLElement>(".app-shell");
      if (shell) clearShellFit(shell);
    };
  }, []);
}

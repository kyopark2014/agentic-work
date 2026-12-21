import { useVisualViewportShell } from "../hooks/useVisualViewportShell";

/** Mount with the chat shell so viewport listeners start after login. */
export function VisualViewportShell() {
  useVisualViewportShell();
  return null;
}

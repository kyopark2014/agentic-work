import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api } from "../api";
import { CloseIcon } from "./SidebarIcons";

interface Props {
  title?: string;
  onClose: () => void;
}

/**
 * Knowledge Wiki wikilink graph.
 *
 * Shows the same server-rendered pattern UI (Force Atlas / Neo4j / Holistic +
 * search/ask panel) as the LLM Wiki graph; only the data source differs.
 */
export function KnowledgeWikiGraphModal({
  title = "Knowledge Wiki Graph",
  onClose,
}: Props) {
  const [frameSrc, setFrameSrc] = useState(
    () => `/api/knowledge-wiki/graph?t=${Date.now()}`,
  );
  const [error, setError] = useState<string | null>(null);
  const busyRef = useRef(false);

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") onClose();
    }
    window.addEventListener("keydown", onKeyDown);
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      document.body.style.overflow = prev;
    };
  }, [onClose]);

  useEffect(() => {
    async function onMessage(e: MessageEvent) {
      const data = e.data;
      if (!data || data.type !== "graph-pattern") return;
      const pattern = String(data.pattern || "");
      if (!["pattern1", "pattern2", "pattern3"].includes(pattern)) return;
      if (busyRef.current) return;
      busyRef.current = true;
      try {
        await api.setKnowledgeWikiGraphPattern(pattern);
        setFrameSrc(`/api/knowledge-wiki/graph?t=${Date.now()}`);
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      } finally {
        busyRef.current = false;
      }
    }
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, []);

  return createPortal(
    <div
      className="modal-overlay knowledge-graph-modal"
      role="dialog"
      aria-modal="true"
      aria-label={title}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="knowledge-graph-panel">
        <button
          type="button"
          className="knowledge-graph-close"
          aria-label="닫기"
          onClick={onClose}
        >
          <CloseIcon className="sidebar-icon" />
        </button>
        <iframe
          className="knowledge-graph-frame"
          title="Knowledge Wiki graph"
          src={frameSrc}
          sandbox="allow-scripts allow-same-origin allow-popups allow-forms"
        />
        {error ? <div className="knowledge-graph-banner">{error}</div> : null}
      </div>
    </div>,
    document.body,
  );
}

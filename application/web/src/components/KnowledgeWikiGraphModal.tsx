import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api, type KnowledgeWikiGraph } from "../api";
import viewerHtml from "../assets/knowledge-wiki-graph.html?raw";
import { buildStyleVariables, currentTheme } from "../mcpAppHost";
import { CloseIcon } from "./SidebarIcons";

interface Props {
  title?: string;
  onClose: () => void;
}

type RpcMessage = {
  jsonrpc?: string;
  id?: string | number;
  method?: string;
  params?: Record<string, unknown>;
  result?: unknown;
};

const PROTOCOL_VERSION = "2026-01-26";

/**
 * Knowledge Wiki wikilink graph.
 *
 * Reuses the MCP App viewer (the same HTML `wiki_graph` shows in chat) inside a
 * sandboxed iframe and speaks the MCP Apps host protocol to it: answer
 * `ui/initialize`, then push the graph as a `ui/notifications/tool-result`.
 */
export function KnowledgeWikiGraphModal({
  title = "Knowledge Wiki Graph",
  onClose,
}: Props) {
  const iframeRef = useRef<HTMLIFrameElement>(null);
  const graphRef = useRef<KnowledgeWikiGraph | null>(null);
  const readyRef = useRef(false);
  const [graph, setGraph] = useState<KnowledgeWikiGraph | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const post = useCallback((msg: RpcMessage) => {
    iframeRef.current?.contentWindow?.postMessage({ jsonrpc: "2.0", ...msg }, "*");
  }, []);

  const deliver = useCallback(() => {
    const data = graphRef.current;
    if (!data || !readyRef.current) return;
    post({
      method: "ui/notifications/tool-result",
      params: {
        content: [{ type: "text", text: JSON.stringify({ ok: true, kind: "graph" }) }],
        structuredContent: { ok: true, kind: "graph", ...data },
      },
    });
  }, [post]);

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
    let cancelled = false;
    api
      .getKnowledgeWikiGraph()
      .then((data) => {
        if (cancelled) return;
        graphRef.current = data;
        setGraph(data);
        setLoading(false);
        deliver();
      })
      .catch((err) => {
        if (cancelled) return;
        setError(err instanceof Error ? err.message : String(err));
        setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [deliver]);

  useEffect(() => {
    function onMessage(e: MessageEvent) {
      // Only the iframe we own may drive the host side.
      if (e.source !== iframeRef.current?.contentWindow) return;
      const m = e.data as RpcMessage | null;
      if (!m || m.jsonrpc !== "2.0") return;
      if (m.method === "ui/initialize" && m.id != null) {
        post({
          id: m.id,
          result: {
            protocolVersion: PROTOCOL_VERSION,
            hostInfo: { name: "agentic-work", version: "1.0.0" },
            hostCapabilities: {},
            hostContext: {
              theme: currentTheme(),
              displayMode: "fullscreen",
              styles: { variables: buildStyleVariables() },
            },
          },
        } as RpcMessage);
        return;
      }
      if (m.method === "ui/notifications/initialized") {
        readyRef.current = true;
        deliver();
      }
      // size-changed and everything else: the modal is fixed-size, nothing to do.
    }
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [post, deliver]);

  const empty = !loading && !error && graph !== null && graph.nodes.length === 0;
  const showFrame = !error && !empty;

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
        {showFrame ? (
          <iframe
            ref={iframeRef}
            className="knowledge-graph-frame"
            title="Knowledge Wiki graph"
            // No allow-same-origin: the viewer runs in an opaque origin and cannot
            // reach this page's cookies or /api.
            sandbox="allow-scripts"
            srcDoc={viewerHtml}
          />
        ) : (
          <div className="knowledge-graph-placeholder">
            {error ? (
              <>
                <p className="knowledge-graph-placeholder-title">그래프 조회 실패</p>
                <p className="knowledge-graph-placeholder-body">{error}</p>
              </>
            ) : (
              <>
                <p className="knowledge-graph-placeholder-title">
                  Knowledge Wiki Graph 없음
                </p>
                <p className="knowledge-graph-placeholder-body">
                  표시할 위키링크가 없습니다. Settings → Wiki → Knowledge Wiki →
                  Sync로 먼저 위키를 만드세요.
                </p>
              </>
            )}
          </div>
        )}
        {loading ? <div className="knowledge-graph-banner">그래프를 불러오는 중…</div> : null}
      </div>
    </div>,
    document.body,
  );
}

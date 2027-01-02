import { useCallback, useEffect, useRef, type ReactNode } from "react";
import type { ElicitationAction, Message, ToolEvent } from "../types";
import { MessageBubble, MessageFromRecord } from "./MessageBubble";
import { MenuIcon, SidebarToggleIcon } from "./SidebarIcons";

const SCROLL_THRESHOLD_PX = 64;

function isNearBottom(el: HTMLElement): boolean {
  return el.scrollHeight - el.scrollTop - el.clientHeight <= SCROLL_THRESHOLD_PX;
}

/** Scroll only the chat pane. scrollIntoView also moves the document on mobile Chrome. */
function scrollThreadToBottom(el: HTMLElement | null) {
  if (!el) return;
  el.scrollTop = el.scrollHeight;
  if (window.scrollY !== 0 || document.documentElement.scrollTop !== 0) {
    window.scrollTo(0, 0);
  }
}

interface Props {
  messages: Message[];
  /** True while switching chats and fetching history. */
  loading?: boolean;
  streaming: boolean;
  streamText: string;
  streamEvents: ToolEvent[];
  taskTitle: string;
  onMenuClick?: () => void;
  sidebarHidden?: boolean;
  /** Show the context breakdown under each reply. */
  showContextUsage?: boolean;
  footer?: ReactNode;
  onElicitationAnswer?: (action: ElicitationAction) => void;
}

export function ChatThread({
  messages,
  loading = false,
  streaming,
  streamText,
  streamEvents,
  taskTitle,
  onMenuClick,
  sidebarHidden = false,
  showContextUsage = false,
  footer,
  onElicitationAnswer,
}: Props) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const shouldAutoScrollRef = useRef(true);

  const updateAutoScroll = useCallback(() => {
    const el = scrollRef.current;
    if (!el) return;
    shouldAutoScrollRef.current = isNearBottom(el);
  }, []);

  const taskId = messages[0]?.task_id ?? null;

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    el.addEventListener("scroll", updateAutoScroll, { passive: true });
    return () => el.removeEventListener("scroll", updateAutoScroll);
  }, [updateAutoScroll]);

  useEffect(() => {
    shouldAutoScrollRef.current = true;
    scrollThreadToBottom(scrollRef.current);
  }, [taskId]);

  useEffect(() => {
    if (!shouldAutoScrollRef.current) return;
    scrollThreadToBottom(scrollRef.current);
  }, [messages, streamText, streamEvents, streaming]);

  const lastMessage = messages[messages.length - 1];
  const lastIsStreamingDraft =
    lastMessage?.role === "assistant" && lastMessage.status === "streaming";
  const hasLiveStream =
    streamEvents.length > 0 || Boolean(streamText.trim());
  const draftAlreadyShowsProgress =
    lastIsStreamingDraft &&
    (Boolean(lastMessage.content?.trim()) ||
      (lastMessage.tool_events?.length ?? 0) > 0);

  return (
    <>
      <header className="main-header">
        <button
          type="button"
          className="menu-btn"
          aria-label={sidebarHidden ? "사이드바 열기" : "메뉴 열기"}
          title={sidebarHidden ? "사이드바 열기" : "메뉴 열기"}
          onClick={onMenuClick}
        >
          {sidebarHidden ? (
            <SidebarToggleIcon className="sidebar-icon" />
          ) : (
            <MenuIcon className="sidebar-icon" />
          )}
        </button>
        <span className="main-header-title">{taskTitle}</span>
      </header>
      <div className="chat-scroll" ref={scrollRef}>
        <div className="chat-thread">
          {loading && (
            <div className="chat-messages-loading" role="status" aria-live="polite">
              <div className="sync-progress-spinner" aria-hidden="true" />
              <p>메시지를 불러오는 중…</p>
            </div>
          )}
          {!loading && messages.length === 0 && !streaming && (
            <div className="empty-state">
              <p className="empty-state-title">Amazon Bedrock AgentCore 기반 에이전트입니다.</p>
              <p className="empty-state-sub">
                Settings에서 Skill과 MCP를, 입력창에서 모델을 고르고 대화를 시작하세요.
              </p>
            </div>
          )}
          {!loading &&
            messages.map((m, i) => (
              <MessageFromRecord
                key={m.id}
                message={m}
                showContext={showContextUsage}
                compactTaskId={
                  taskId && !streaming && i === messages.length - 1 ? taskId : undefined
                }
                onElicitationAnswer={
                  !streaming && i === messages.length - 1 ? onElicitationAnswer : undefined
                }
              />
            ))}
          {!loading && streaming && hasLiveStream && (
            <MessageBubble
              role="assistant"
              content={streamText}
              toolEvents={streamEvents}
              live
            />
          )}
          {!loading &&
            streaming &&
            !hasLiveStream &&
            !draftAlreadyShowsProgress && (
              <div className="message-row assistant">
                <div className="streaming-indicator" aria-label="Thinking">
                  Thinking
                  <span className="thinking-ellipsis" aria-hidden="true" />
                </div>
              </div>
            )}
        </div>
      </div>
      {footer}
    </>
  );
}

import { useCallback, useEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent } from "react";
import { uiError, uiLog } from "./debug";
import { formatBrandTitle } from "./formatBrandTitle";
import { useChatStream } from "./hooks/useChatStream";
import { appDataService } from "./services/appDataService";
import {
  applyPatchToConfigDefaults,
  applyTaskTitleFromPrompt,
  buildDraftTask,
  buildNewTaskDefaults,
  mostRecentlyUpdatedTask,
  sortTasks,
} from "./services/taskService";
import {
  applyRunDraftToMessages,
  buildDisplayPrompt,
  buildOptimisticUserMessage,
  buildPendingAssistantMessage,
  shouldAppendAssistantMessage,
  stabilizeMessageKeys,
} from "./services/messageService";
import { api } from "./api";
import { refreshGoogleDriveIfNeeded } from "./googleDriveAuth";
import { refreshGoogleGmailIfNeeded } from "./googleGmailAuth";
import { refreshGoogleCalendarIfNeeded } from "./googleCalendarAuth";
import type { AppConfig, ElicitationAction, Message, Task } from "./types";
import { hasAuthenticatedConfig } from "./types";
import { Sidebar, type DrawerKind } from "./components/Sidebar";
import { ChatThread } from "./components/ChatThread";
import { ChatInput } from "./components/ChatInput";
import { VisualViewportShell } from "./components/VisualViewportShell";
import { GoogleLoginModal } from "./components/GoogleLoginModal";
import { Dashboard } from "./components/Dashboard";
import {
  SIDEBAR_W_DEFAULT,
  clampSidebarWidth,
  getSidebarCollapsed,
  getSidebarWidth,
  setSidebarCollapsed as persistSidebarCollapsed,
  setSidebarWidth as persistSidebarWidth,
} from "./sidebarSettings";
import { dismissMcpAppFullscreen } from "./mcpAppDisplay";


type QueuedMessage = {
  id: string;
  text: string;
  files: string[];
};

const MOBILE_BREAKPOINT_PX = 768;
const BOOT_ERROR_MESSAGE =
  "Failed to load application configuration. Please try again.";
const TASK_ERROR_MESSAGE = "Task operation failed. Please try again.";
const CHAT_ERROR_MESSAGE = "Failed to send message. Please try again.";
const LOAD_MESSAGES_ERROR_MESSAGE =
  "Failed to load messages. Please try again.";
/** Poll interval while waiting for a background agent after refresh. */
const RUN_RECOVERY_POLL_MS = 2500;
/** Stop polling after this many attempts (~50 min at 2.5s). */
const RUN_RECOVERY_MAX_ATTEMPTS = 1200;

export default function App() {
  const [userId, setUserId] = useState<string | null>(null);
  const [knowledgeGraphEnabled, setKnowledgeGraphEnabled] = useState(true);
  const [authReady, setAuthReady] = useState(false);
  const [bootError, setBootError] = useState<string | null>(null);
  const [config, setConfig] = useState<AppConfig | null>(null);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [activeTaskId, setActiveTaskId] = useState<string | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [messagesLoading, setMessagesLoading] = useState(false);
  const [drawer, setDrawer] = useState<DrawerKind>(null);
  // MCP whose connection blocked the last send; the MCP drawer highlights its button.
  const [connectNeeded, setConnectNeeded] = useState<string | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(() => getSidebarCollapsed());
  const [isMobileViewport, setIsMobileViewport] = useState(
    () => window.innerWidth <= MOBILE_BREAKPOINT_PX,
  );
  const [sidebarWidth, setSidebarWidth] = useState(() => getSidebarWidth());
  const [sidebarResizing, setSidebarResizing] = useState(false);
  const sidebarWidthRef = useRef(sidebarWidth);
  sidebarWidthRef.current = sidebarWidth;
  const [view, setView] = useState<"chat" | "dashboard">("chat");
  const [tasksReady, setTasksReady] = useState(false);
  const [queuedByTaskId, setQueuedByTaskId] = useState<
    Record<string, QueuedMessage[]>
  >({});
  const [queuePausedByTaskId, setQueuePausedByTaskId] = useState<
    Record<string, boolean>
  >({});
  /** True while polling /run after refresh when the assistant turn is unfinished. */
  const [recoveringTaskId, setRecoveringTaskId] = useState<string | null>(null);
  /** Stops re-polling a draft once /run says the agent is no longer active. */
  const [recoverySettledKey, setRecoverySettledKey] = useState<string | null>(null);
  const { getStreamForTask, sendMessage, stopMessage } = useChatStream();
  const tasksBootstrappedForUserRef = useRef<string | null>(null);
  const activeTaskIdRef = useRef<string | null>(null);
  const queuedByTaskIdRef = useRef(queuedByTaskId);
  const creatingTaskRef = useRef<Promise<Task> | null>(null);
  /** Skip the activeTaskId→loadMessages effect after create-on-send (avoids wiping optimistic rows). */
  const skipNextMessageLoadRef = useRef(false);
  /** Latest task id requested for history load (ignore stale responses). */
  const loadingTaskIdRef = useRef<string | null>(null);
  const pendingSteerRef = useRef<{
    taskId: string;
    text: string;
    files: string[];
  } | null>(null);

  const selectedTask = tasks.find((t) => t.id === activeTaskId) ?? null;
  const isComposingNewTask =
    tasksReady && activeTaskId === null && hasAuthenticatedConfig(config);
  const draftTask = useMemo(
    () => (isComposingNewTask && config ? buildDraftTask(config) : null),
    [
      isComposingNewTask,
      config,
      config?.default_model,
      config?.default_skills,
      config?.default_mcp_servers,
      config?.default_guardrail_enabled,
      config?.default_memory_enabled,
      config?.default_llm_gateway_enabled,
    ],
  );
  const activeTask = selectedTask ?? draftTask;
  const activeStream = getStreamForTask(activeTaskId);
  const lastMessage = messages[messages.length - 1];
  const recoveryKey = lastMessage
    ? `${activeTaskId}:${lastMessage.id}:${lastMessage.status ?? "complete"}:${lastMessage.content.length}:${lastMessage.tool_events?.length ?? 0}`
    : "";
  const needsRecovery =
    Boolean(activeTaskId) &&
    !activeStream.streaming &&
    (lastMessage?.role === "user" || lastMessage?.status === "streaming") &&
    recoverySettledKey !== recoveryKey;
  const isRecovering =
    Boolean(activeTaskId) && recoveringTaskId === activeTaskId;
  const showWaiting = activeStream.streaming || isRecovering;
  const activeQueuedMessages = activeTaskId
    ? (queuedByTaskId[activeTaskId] ?? [])
    : [];
  const activeQueuePaused = Boolean(
    activeTaskId && queuePausedByTaskId[activeTaskId],
  );

  useEffect(() => {
    activeTaskIdRef.current = activeTaskId;
  }, [activeTaskId]);

  useEffect(() => {
    queuedByTaskIdRef.current = queuedByTaskId;
  }, [queuedByTaskId]);

  const loadMessages = useCallback(async (taskId: string) => {
    uiLog("messages:load start", { taskId });
    const rows = await appDataService.getMessages(taskId);
    uiLog("messages:load complete", {
      taskId,
      count: rows.length,
      roles: rows.map((m) => m.role),
    });
    setMessages((prev) => stabilizeMessageKeys(prev, rows));
    return rows;
  }, []);

  const refreshTasks = useCallback(async () => {
    const rows = await appDataService.listTasksSorted(sortTasks);
    setTasks(rows);
    return rows;
  }, []);

  const refreshConfig = useCallback(async () => {
    const latest = await api.getConfig();
    setConfig(latest);
    return latest;
  }, []);

  /** After refresh: poll until a streaming draft is finished or the agent is gone. */
  useEffect(() => {
    if (!activeTaskId) {
      setRecoveringTaskId(null);
      return;
    }
    if (!needsRecovery) {
      setRecoveringTaskId((prev) => (prev === activeTaskId ? null : prev));
      return;
    }

    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let attempts = 0;
    const taskId = activeTaskId;
    const settledKey = recoveryKey;

    setRecoveringTaskId(taskId);
    uiLog("run:recovery start", { taskId });

    function finishRecovery() {
      if (!cancelled && activeTaskIdRef.current === taskId) {
        setRecoverySettledKey(settledKey);
        setRecoveringTaskId((prev) => (prev === taskId ? null : prev));
      }
    }

    async function poll() {
      if (cancelled || activeTaskIdRef.current !== taskId) return;
      attempts += 1;
      try {
        const run = await appDataService.getTaskRun(taskId);
        if (cancelled || activeTaskIdRef.current !== taskId) return;

        if (run.status === "running") {
          // Avoid re-downloading the full transcript every poll; /run already
          // carries the live draft + tool_events.
          setMessages((prev) => applyRunDraftToMessages(prev, taskId, run));
        } else if (
          run.status === "done" ||
          run.status === "error" ||
          run.status === "idle" ||
          run.hydrated
        ) {
          uiLog("run:recovery complete", {
            taskId,
            status: run.status,
            source: run.source,
            hydrated: run.hydrated,
          });
          await loadMessages(taskId);
          finishRecovery();
          return;
        } else if (run.status === "pending") {
          // Last message is user and no live registry — abandoned / not running.
          uiLog("run:recovery pending (idle)", { taskId, attempts });
          finishRecovery();
          return;
        }

        if (attempts >= RUN_RECOVERY_MAX_ATTEMPTS) {
          uiLog("run:recovery timeout", { taskId, attempts });
          finishRecovery();
          return;
        }
      } catch (err) {
        uiError("run:recovery poll failed", err);
        if (attempts >= 5) {
          finishRecovery();
          return;
        }
      }

      timer = setTimeout(poll, RUN_RECOVERY_POLL_MS);
    }

    // Delay first poll so an in-flight sendMessage can mark streaming
    // before we treat a freshly appended user bubble as abandoned.
    timer = setTimeout(poll, RUN_RECOVERY_POLL_MS);

    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [activeTaskId, needsRecovery, loadMessages, recoveryKey]);

  useEffect(() => {
    (async () => {
      try {
        const boot = await appDataService.loadBootState();
        setConfig(boot.config);
        if (boot.userId) {
          setUserId(boot.userId);
          setKnowledgeGraphEnabled(boot.knowledgeGraphEnabled);
        }
      } catch (err) {
        uiError("boot failed", err);
        setBootError(BOOT_ERROR_MESSAGE);
      } finally {
        setAuthReady(true);
      }
    })();
  }, []);

  useEffect(() => {
    if (!config?.projectName || !userId) return;
    document.title = formatBrandTitle(config.projectName, userId);
  }, [config?.projectName, userId]);

  useEffect(() => {
    if (!userId || !hasAuthenticatedConfig(config)) return;
    if (tasksBootstrappedForUserRef.current === userId) return;

    let cancelled = false;

    (async () => {
      const rows = await refreshTasks();
      if (cancelled) return;

      if (rows.length === 0) {
        // Codex-style: empty composer, no sidebar placeholder until first send.
        setActiveTaskId(null);
        setMessages([]);
        setMessagesLoading(false);
      } else {
        const latest = mostRecentlyUpdatedTask(rows)!;
        setMessages([]);
        setMessagesLoading(true);
        loadingTaskIdRef.current = latest.id;
        setActiveTaskId(latest.id);
      }
      if (!cancelled) {
        tasksBootstrappedForUserRef.current = userId;
        setTasksReady(true);
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [userId, config, refreshTasks]);

  useEffect(() => {
    if (!activeTaskId) {
      setMessagesLoading(false);
      return;
    }
    if (skipNextMessageLoadRef.current) {
      skipNextMessageLoadRef.current = false;
      setMessagesLoading(false);
      return;
    }

    const taskId = activeTaskId;
    loadingTaskIdRef.current = taskId;
    setMessagesLoading(true);
    setMessages([]);

    let cancelled = false;
    (async () => {
      try {
        await loadMessages(taskId);
      } catch (err) {
        if (!cancelled) {
          uiError("task:select failed", err);
          setBootError(LOAD_MESSAGES_ERROR_MESSAGE);
        }
      } finally {
        if (!cancelled && loadingTaskIdRef.current === taskId) {
          setMessagesLoading(false);
        }
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [activeTaskId, loadMessages]);

  useEffect(() => {
    if (!sidebarOpen) return;
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") setSidebarOpen(false);
    }
    document.body.style.overflow = "hidden";
    window.addEventListener("keydown", onKeyDown);
    return () => {
      document.body.style.overflow = "";
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [sidebarOpen]);

  useEffect(() => {
    function onResize() {
      const mobile = window.innerWidth <= MOBILE_BREAKPOINT_PX;
      setIsMobileViewport(mobile);
      if (!mobile) setSidebarOpen(false);
    }
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);

  const onSidebarResizeStart = useCallback((e: ReactPointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    e.preventDefault();
    e.stopPropagation();
    const startX = e.clientX;
    const startW = sidebarWidthRef.current;
    setSidebarResizing(true);
    document.body.classList.add("is-resizing-sidebar");

    const onMove = (ev: PointerEvent) => {
      const next = clampSidebarWidth(startW + (ev.clientX - startX));
      sidebarWidthRef.current = next;
      setSidebarWidth(next);
    };
    const onUp = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onUp);
      document.body.classList.remove("is-resizing-sidebar");
      setSidebarResizing(false);
      persistSidebarWidth(sidebarWidthRef.current);
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onUp);
  }, []);

  const onSidebarResizeReset = useCallback(() => {
    setSidebarWidth(SIDEBAR_W_DEFAULT);
    persistSidebarWidth(SIDEBAR_W_DEFAULT);
  }, []);

  const hideDesktopSidebar = useCallback(() => {
    setSidebarCollapsed(true);
    persistSidebarCollapsed(true);
  }, []);

  const showDesktopSidebar = useCallback(() => {
    setSidebarCollapsed(false);
    persistSidebarCollapsed(false);
  }, []);

  const handleMenuClick = useCallback(() => {
    if (window.innerWidth > MOBILE_BREAKPOINT_PX) {
      showDesktopSidebar();
      return;
    }
    setSidebarOpen(true);
  }, [showDesktopSidebar]);

  const handleLocalUserId = useCallback(
    async (id: string) => {
      setBootError(null);
      try {
        const session = await appDataService.setLocalSession(id.trim());
        await refreshConfig();
        setUserId(session.user_id.trim());
        setKnowledgeGraphEnabled(session.knowledge_graph_enabled ?? true);
      } catch (err) {
        setBootError(err instanceof Error ? err.message : String(err));
      }
    },
    [refreshConfig],
  );

  async function handleLogout() {
    setBootError(null);
    const projectName = config?.projectName;
    try {
      await appDataService.logout();
    } catch (err) {
      uiError("logout failed", err);
    }
    try {
      window.google?.accounts?.id?.disableAutoSelect();
    } catch {
      // GSI may not be loaded yet
    }
    if (config?.cognito_login) {
      // Also end the Cognito Hosted UI session (it redirects back to "/"), otherwise
      // the next sign-in silently reuses the previous Google account.
      window.location.assign("/api/session/cognito/logout");
      return;
    }
    tasksBootstrappedForUserRef.current = null;
    creatingTaskRef.current = null;
    setUserId(null);
    setKnowledgeGraphEnabled(true);
    setTasksReady(false);
    setTasks([]);
    setActiveTaskId(null);
    setMessages([]);
    setDrawer(null);
    setView("chat");
    setQueuedByTaskId({});
    setQueuePausedByTaskId({});
    // Drop authenticated capability catalogs from memory / re-fetch public bootstrap.
    try {
      await refreshConfig();
    } catch (err) {
      uiError("config refresh after logout failed", err);
      setConfig((prev) =>
        prev
          ? {
              projectName: prev.projectName,
              google_client_id: prev.google_client_id,
              local_auth_bypass: prev.local_auth_bypass,
            }
          : null,
      );
    }
    if (projectName) {
      document.title = formatBrandTitle(projectName);
    }
  }

  function handleNewTask() {
    if (!hasAuthenticatedConfig(config)) return;
    dismissMcpAppFullscreen();
    // Codex-style: show the empty composer only — create the task on first send.
    setView("chat");
    loadingTaskIdRef.current = null;
    setMessagesLoading(false);
    setActiveTaskId(null);
    setMessages([]);
    setDrawer(null);
  }

  function handleSelectTask(id: string) {
    if (!tasks.some((task) => task.id === id)) {
      void api
        .getTask(id)
        .then((task) => {
          setTasks((prev) =>
            sortTasks([task, ...prev.filter((row) => row.id !== id)]),
          );
        })
        .catch((err) => {
          uiError("task:select failed", err);
        });
    }
    // Leave vault / MCP App fullscreen so the task chat is visible again.
    dismissMcpAppFullscreen();
    setView("chat");
    setSidebarOpen(false);
    if (id !== activeTaskId) {
      loadingTaskIdRef.current = id;
      setMessages([]);
      setMessagesLoading(true);
    }
    setActiveTaskId(id);
  }

  async function handlePatchTask(taskId: string, patch: Partial<Task>) {
    // Draft composer (no sidebar row yet): update defaults locally, and persist
    // through an existing task when one is available.
    if (!taskId) {
      setConfig((prev) =>
        prev ? applyPatchToConfigDefaults(prev, patch) : prev,
      );
      const proxy = mostRecentlyUpdatedTask(tasks);
      if (proxy) {
        await handlePatchTask(proxy.id, patch);
      }
      return;
    }

    const globalFields: Partial<
      Pick<
        Task,
        | "model_name"
        | "guardrail_enabled"
        | "memory_enabled"
        | "llm_gateway_enabled"
      >
    > = {};
    if (patch.model_name !== undefined) {
      globalFields.model_name = patch.model_name;
    }
    if (patch.guardrail_enabled !== undefined) {
      globalFields.guardrail_enabled = patch.guardrail_enabled;
    }
    if (patch.memory_enabled !== undefined) {
      globalFields.memory_enabled = patch.memory_enabled;
    }
    if (patch.llm_gateway_enabled !== undefined) {
      globalFields.llm_gateway_enabled = patch.llm_gateway_enabled;
    }
    const applyGlobal = Object.keys(globalFields).length > 0;

    // Optimistic update: checkbox is controlled by task state, so without this
    // the UI snaps back to the old value until the PATCH round-trip finishes
    // (looks like LLM Gateway "didn't stick" when reopening Settings / switching tasks).
    setTasks((prev) =>
      sortTasks(
        prev.map((t) => {
          if (t.id === taskId) {
            return { ...t, ...patch, ...(applyGlobal ? globalFields : {}) };
          }
          return applyGlobal ? { ...t, ...globalFields } : t;
        }),
      ),
    );

    try {
      const updated = await appDataService.patchTask(taskId, patch);
      setTasks((prev) =>
        sortTasks(
          prev.map((t) => {
            if (t.id === updated.id) {
              return applyGlobal ? { ...updated, ...globalFields } : updated;
            }
            return applyGlobal ? { ...t, ...globalFields } : t;
          }),
        ),
      );
      // Keep config defaults in sync with settings.json (server persists on patch).
      if (
        applyGlobal ||
        patch.skills !== undefined ||
        patch.mcp_servers !== undefined
      ) {
        setConfig((prev) =>
          prev
            ? {
                ...prev,
                ...(globalFields.model_name !== undefined
                  ? { default_model: globalFields.model_name }
                  : {}),
                ...(globalFields.guardrail_enabled !== undefined
                  ? {
                      default_guardrail_enabled:
                        globalFields.guardrail_enabled,
                    }
                  : {}),
                ...(globalFields.memory_enabled !== undefined
                  ? { default_memory_enabled: globalFields.memory_enabled }
                  : {}),
                ...(globalFields.llm_gateway_enabled !== undefined
                  ? {
                      default_llm_gateway_enabled:
                        globalFields.llm_gateway_enabled,
                    }
                  : {}),
                ...(patch.skills !== undefined
                  ? { default_skills: updated.skills }
                  : {}),
                ...(patch.mcp_servers !== undefined
                  ? { default_mcp_servers: updated.mcp_servers }
                  : {}),
              }
            : prev,
        );
      }
    } catch (err) {
      uiError("task:patch failed", err);
      try {
        await refreshTasks();
      } catch (refreshErr) {
        uiError("task:refresh after patch failed", refreshErr);
      }
      const message =
        err instanceof Error && err.message
          ? err.message
          : TASK_ERROR_MESSAGE;
      setBootError(message);
      if (patch.llm_gateway_enabled === true) {
        throw err instanceof Error ? err : new Error(message);
      }
    }
  }

  function handleRemoveQueued(queueId: string) {
    if (!activeTaskId) return;
    const taskId = activeTaskId;
    const nextList = (queuedByTaskIdRef.current[taskId] ?? []).filter(
      (item) => item.id !== queueId,
    );
    const next = { ...queuedByTaskIdRef.current, [taskId]: nextList };
    queuedByTaskIdRef.current = next;
    setQueuedByTaskId(next);
    if (nextList.length === 0) {
      clearQueuePaused(taskId);
    }
  }

  function clearQueuePaused(taskId: string) {
    setQueuePausedByTaskId((prev) => {
      if (!prev[taskId]) return prev;
      const next = { ...prev };
      delete next[taskId];
      return next;
    });
  }

  function handleStop() {
    if (!activeTaskId) return;
    stopMessage(activeTaskId);
  }

  async function handleResumeQueue() {
    if (!activeTaskId) return;
    const taskId = activeTaskId;
    if (getStreamForTask(taskId).streaming) return;
    clearQueuePaused(taskId);
    await drainQueue(taskId);
  }

  async function handleSteerQueued(queueId: string) {
    if (!activeTaskId) return;
    const taskId = activeTaskId;
    const queue = queuedByTaskIdRef.current[taskId] ?? [];
    const item = queue.find((entry) => entry.id === queueId);
    if (!item) return;

    const rest = queue.filter((entry) => entry.id !== queueId);
    const updated = { ...queuedByTaskIdRef.current, [taskId]: rest };
    queuedByTaskIdRef.current = updated;
    setQueuedByTaskId(updated);
    clearQueuePaused(taskId);
    uiLog("chat:queue steer", { taskId, queueId });

    if (getStreamForTask(taskId).streaming) {
      pendingSteerRef.current = {
        taskId,
        text: item.text,
        files: item.files,
      };
      stopMessage(taskId);
      return;
    }

    await dispatchSend(taskId, item.text, item.files);
  }

  async function handleDeleteTask(taskId: string) {
    try {
      await appDataService.deleteTask(taskId);
      setQueuedByTaskId((prev) => {
        if (!(taskId in prev)) return prev;
        const next = { ...prev };
        delete next[taskId];
        queuedByTaskIdRef.current = next;
        return next;
      });
      setQueuePausedByTaskId((prev) => {
        if (!prev[taskId]) return prev;
        const next = { ...prev };
        delete next[taskId];
        return next;
      });
      const rows = await refreshTasks();
      if (activeTaskId !== taskId) return;
      if (rows.length > 0) {
        const latest = mostRecentlyUpdatedTask(rows)!;
        loadingTaskIdRef.current = latest.id;
        setMessages([]);
        setMessagesLoading(true);
        setActiveTaskId(latest.id);
        return;
      }
      // Last task deleted — return to empty composer (no placeholder row).
      loadingTaskIdRef.current = null;
      setMessagesLoading(false);
      setActiveTaskId(null);
      setMessages([]);
    } catch (err) {
      uiError("task:delete failed", err);
      setBootError(TASK_ERROR_MESSAGE);
    }
  }

  async function ensureGoogleDriveToken(taskId: string) {
    const task = tasks.find((t) => t.id === taskId);
    const mcp = task?.mcp_servers ?? [];
    if (!mcp.includes("gdrive")) return;
    const clientId = config?.google_client_id?.trim();
    if (!clientId) return;
    try {
      const status = await refreshGoogleDriveIfNeeded(clientId, {
        connected: Boolean(config?.google_drive_connected),
        fresh: Boolean(config?.google_drive_fresh),
        refreshable: Boolean(config?.google_drive_refreshable),
        scopes: config?.google_drive_scopes,
      });
      if (status && (!config?.google_drive_connected || !config?.google_drive_fresh)) {
        await refreshConfig();
      }
    } catch (err) {
      uiError("google-drive:refresh failed", err);
      // Continue; backend may still have a usable stored token.
    }
  }

  /**
   * First selected Google MCP ("gmail" | "gdrive") that has no usable connection, or null.
   * A refreshable token renews on the server; a fresh one is usable as is.
   */
  function googleConnectionNeeded(taskId: string): "gmail" | "gdrive" | "gcalendar" | null {
    const selected = tasks.find((t) => t.id === taskId)?.mcp_servers ?? [];
    const usable = (c?: boolean, fresh?: boolean, refreshable?: boolean) =>
      Boolean(c && (refreshable || fresh));
    if (
      selected.includes("gmail") &&
      !usable(
        config?.google_gmail_connected,
        config?.google_gmail_fresh,
        config?.google_gmail_refreshable,
      )
    ) {
      return "gmail";
    }
    if (
      selected.includes("gdrive") &&
      !usable(
        config?.google_drive_connected,
        config?.google_drive_fresh,
        config?.google_drive_refreshable,
      )
    ) {
      return "gdrive";
    }
    if (
      selected.includes("gcalendar") &&
      !usable(
        config?.google_calendar_connected,
        config?.google_calendar_fresh,
        config?.google_calendar_refreshable,
      )
    ) {
      return "gcalendar";
    }
    return null;
  }

  async function ensureGoogleGmailToken(taskId: string) {
    const task = tasks.find((t) => t.id === taskId);
    const mcp = task?.mcp_servers ?? [];
    if (!mcp.includes("gmail")) return;
    const clientId = config?.google_client_id?.trim();
    if (!clientId) return;
    try {
      const status = await refreshGoogleGmailIfNeeded(clientId, {
        connected: Boolean(config?.google_gmail_connected),
        fresh: Boolean(config?.google_gmail_fresh),
        refreshable: Boolean(config?.google_gmail_refreshable),
        scopes: config?.google_gmail_scopes,
      });
      if (status && (!config?.google_gmail_connected || !config?.google_gmail_fresh)) {
        await refreshConfig();
      }
    } catch (err) {
      uiError("google-gmail:refresh failed", err);
    }
  }

  async function ensureGoogleCalendarToken(taskId: string) {
    const task = tasks.find((t) => t.id === taskId);
    if (!(task?.mcp_servers ?? []).includes("gcalendar")) return;
    const clientId = config?.google_client_id?.trim();
    if (!clientId) return;
    try {
      const status = await refreshGoogleCalendarIfNeeded(clientId, {
        connected: Boolean(config?.google_calendar_connected),
        fresh: Boolean(config?.google_calendar_fresh),
        refreshable: Boolean(config?.google_calendar_refreshable),
        scopes: config?.google_calendar_scopes,
      });
      if (status && (!config?.google_calendar_connected || !config?.google_calendar_fresh)) {
        await refreshConfig();
      }
    } catch (err) {
      uiError("google-calendar:refresh failed", err);
    }
  }

  async function dispatchSend(
    taskId: string,
    prompt: string,
    files: string[] = [],
    elicitationAction?: ElicitationAction,
  ) {
    await ensureGoogleDriveToken(taskId);
    await ensureGoogleGmailToken(taskId);
    await ensureGoogleCalendarToken(taskId);
    const displayPrompt = buildDisplayPrompt(prompt, files);
    uiLog("chat:handleSend", { taskId, prompt: displayPrompt, files, elicitationAction });
    if (activeTaskIdRef.current === taskId && !elicitationAction) {
      setMessages((prev) => [
        ...prev,
        buildOptimisticUserMessage(taskId, displayPrompt, files),
      ]);
    }
    if (!elicitationAction) {
      setTasks((prev) => applyTaskTitleFromPrompt(prev, taskId, displayPrompt));
    }

    try {
      await sendMessage(
        taskId,
        displayPrompt,
        async (final) => {
          if (activeTaskIdRef.current === taskId) {
            if (shouldAppendAssistantMessage(final)) {
              setMessages((prev) => [
                ...prev,
                buildPendingAssistantMessage(
                  taskId,
                  final!.content,
                  final!.images,
                  final!.tool_events,
                ),
              ]);
            }
            if (final?.stopped && shouldAppendAssistantMessage(final)) {
              try {
                // Belt-and-suspenders: ensure worker cancel even if stop raced.
                await appDataService.cancelTaskRun(taskId).catch(() => undefined);
                await appDataService.addMessage(taskId, {
                  role: "assistant",
                  content: final!.content,
                  images: final!.images,
                  tool_events: final!.tool_events,
                });
                await loadMessages(taskId);
              } catch (err) {
                uiError("chat:persist stop message failed", err);
              }
            } else if (!final?.stopped) {
              await loadMessages(taskId);
            }
          }
          await refreshTasks();
          if (final?.stopped) {
            const pending = pendingSteerRef.current;
            if (pending && pending.taskId === taskId) {
              pendingSteerRef.current = null;
              clearQueuePaused(taskId);
              await dispatchSend(pending.taskId, pending.text, pending.files);
              return;
            }
            if ((queuedByTaskIdRef.current[taskId] ?? []).length > 0) {
              setQueuePausedByTaskId((prev) => ({ ...prev, [taskId]: true }));
            }
            return;
          }
          clearQueuePaused(taskId);
          await drainQueue(taskId);
        },
        files,
        elicitationAction,
      );
    } catch (err) {
      uiError("chat:send failed", err);
      setBootError(CHAT_ERROR_MESSAGE);
    }
  }

  /** The user answered an approval card (e.g. deleting a calendar event). */
  async function answerElicitation(action: ElicitationAction) {
    const taskId = activeTaskIdRef.current;
    if (!taskId || getStreamForTask(taskId).streaming) return;
    await dispatchSend(taskId, "", [], action);
  }

  async function drainQueue(taskId: string) {
    const queue = queuedByTaskIdRef.current[taskId] ?? [];
    if (queue.length === 0) return;

    const [next, ...rest] = queue;
    const updated = { ...queuedByTaskIdRef.current, [taskId]: rest };
    queuedByTaskIdRef.current = updated;
    setQueuedByTaskId(updated);

    uiLog("chat:queue drain", { taskId, remaining: rest.length });
    await dispatchSend(taskId, next.text, next.files);
  }

  async function ensureTaskForSend(): Promise<string | null> {
    if (activeTaskId) return activeTaskId;
    if (!hasAuthenticatedConfig(config)) return null;

    try {
      if (!creatingTaskRef.current) {
        creatingTaskRef.current = appDataService
          .createTask(buildNewTaskDefaults(config))
          .finally(() => {
            creatingTaskRef.current = null;
          });
      }
      const task = await creatingTaskRef.current;
      setTasks((prev) => {
        if (prev.some((t) => t.id === task.id)) return prev;
        return sortTasks([task, ...prev]);
      });
      skipNextMessageLoadRef.current = true;
      // dispatchSend checks this ref right after we return, before the effect syncs it.
      activeTaskIdRef.current = task.id;
      setActiveTaskId(task.id);
      setConfig((prev) =>
        prev
          ? {
              ...prev,
              default_model: task.model_name,
              default_skills: task.skills,
              default_mcp_servers: task.mcp_servers,
              default_guardrail_enabled: task.guardrail_enabled,
              default_memory_enabled: task.memory_enabled,
              default_llm_gateway_enabled: task.llm_gateway_enabled,
            }
          : prev,
      );
      return task.id;
    } catch (err) {
      uiError("task:create failed", err);
      setBootError(TASK_ERROR_MESSAGE);
      return null;
    }
  }

  function handleSend(prompt: string, files: string[] = []): boolean | Promise<void> {
    // A selected Google MCP is not connected: do not run an agent that cannot use it.
    // Open the MCP drawer on the connect button and keep the draft for a retry.
    const current = activeTaskIdRef.current;
    const needed = current ? googleConnectionNeeded(current) : null;
    if (needed) {
      setConnectNeeded(needed);
      setDrawer("mcp");
      return false;
    }
    setConnectNeeded(null);
    return sendNow(prompt, files);
  }

  async function sendNow(prompt: string, files: string[] = []) {
    const taskId = await ensureTaskForSend();
    if (!taskId) {
      uiError("chat:send skipped — no active task");
      return;
    }

    if (getStreamForTask(taskId).streaming) {
      const item: QueuedMessage = {
        id: crypto.randomUUID(),
        text: prompt,
        files,
      };
      uiLog("chat:queue enqueue", { taskId, queueId: item.id });
      setQueuedByTaskId((prev) => {
        const next = {
          ...prev,
          [taskId]: [...(prev[taskId] ?? []), item],
        };
        queuedByTaskIdRef.current = next;
        return next;
      });
      return;
    }

    await dispatchSend(taskId, prompt, files);
  }

  function handleNewTaskAndCloseSidebar() {
    handleNewTask();
    setSidebarOpen(false);
  }

  if (!authReady) {
    return <div className="boot-loading">불러오는 중…</div>;
  }

  if (!userId) {
    return (
      <GoogleLoginModal
        onLocalUserId={handleLocalUserId}
        localAuthBypass={Boolean(config?.local_auth_bypass)}
        cognitoLogin={Boolean(config?.cognito_login)}
        error={bootError}
        projectName={config?.projectName}
      />
    );
  }

  return (
    <div
      className={`app-shell${sidebarOpen ? " sidebar-open" : ""}${sidebarCollapsed ? " sidebar-collapsed" : ""}${sidebarResizing ? " is-resizing-sidebar" : ""}`}
      style={{ ["--sidebar-width" as string]: `${sidebarWidth}px` }}
    >
      <VisualViewportShell />
      {sidebarOpen && (
        <button
          type="button"
          className="sidebar-backdrop"
          aria-label="메뉴 닫기"
          onClick={() => setSidebarOpen(false)}
        />
      )}
      <Sidebar
        userId={userId}
        tasks={tasks}
        activeTask={activeTask}
        config={config}
        drawer={drawer}
        open={sidebarOpen}
        onClose={() => setSidebarOpen(false)}
        onNewTask={handleNewTaskAndCloseSidebar}
        onSelectTask={handleSelectTask}
        onOpenDrawer={setDrawer}
        onCloseDrawer={() => {
          setDrawer(null);
          setConnectNeeded(null);
        }}
        connectNeeded={connectNeeded}
        onPatchTask={handlePatchTask}
        onDeleteTask={handleDeleteTask}
        onLogout={handleLogout}
        knowledgeGraphEnabled={knowledgeGraphEnabled}
        onPatchKnowledgeGraphEnabled={async (enabled) => {
          setKnowledgeGraphEnabled(enabled);
          try {
            const session = await api.patchSessionSettings({
              knowledge_graph_enabled: enabled,
            });
            setKnowledgeGraphEnabled(session.knowledge_graph_enabled ?? enabled);
          } catch (err) {
            setKnowledgeGraphEnabled(!enabled);
            uiError("conversation map setting failed", err);
            throw err;
          }
        }}
        onOpenDashboard={
          config?.is_admin
            ? () => {
                dismissMcpAppFullscreen();
                setView("dashboard");
                setSidebarOpen(false);
              }
            : undefined
        }
        onRefreshConfig={refreshConfig}
        sidebarResizing={sidebarResizing}
        onSidebarResizeStart={onSidebarResizeStart}
        onSidebarResizeReset={onSidebarResizeReset}
        onCollapse={hideDesktopSidebar}
      />
      <div className="main-panel">
        {view === "dashboard" ? (
          <Dashboard onBack={() => setView("chat")} currentUser={userId} onMenuClick={handleMenuClick} sidebarHidden={!isMobileViewport && sidebarCollapsed} />
        ) : (
          <ChatThread
            messages={messages}
            loading={messagesLoading}
            streaming={showWaiting}
            streamText={activeStream.streamText}
            streamEvents={activeStream.streamEvents}
            taskTitle={activeTask?.title ?? "New task"}
            onMenuClick={handleMenuClick}
            sidebarHidden={!isMobileViewport && sidebarCollapsed}
            onElicitationAnswer={(action) => void answerElicitation(action)}
            footer={
              <ChatInput
                disabled={!activeTask || messagesLoading}
                waiting={showWaiting}
                streamEvents={activeStream.streamEvents}
                streamText={activeStream.streamText}
                context={activeStream.context}
                queuedMessages={activeQueuedMessages}
                queuePaused={activeQueuePaused}
                onRemoveQueued={handleRemoveQueued}
                onSteerQueued={handleSteerQueued}
                onResumeQueue={handleResumeQueue}
                onStop={handleStop}
                onSend={handleSend}
                taskId={activeTaskId}
              />
            }
          />
        )}
      </div>
    </div>
  );
}

import { useEffect, useLayoutEffect, useRef, useState, type PointerEvent as ReactPointerEvent } from "react";
import { api, type KnowledgeWikiDistillStatus } from "../api";
import { formatBrandTitle } from "../formatBrandTitle";
import { BrandTitle } from "./BrandTitle";
import { connectGoogleDrive } from "../googleDriveAuth";
import { connectGoogleGmail } from "../googleGmailAuth";
import { connectGoogleCalendar } from "../googleCalendarAuth";
import { connectMcpOAuth } from "../mcpOAuth";
import { OAuthMcpFooter } from "./OAuthMcpFooter";
import { useTheme } from "../hooks/useTheme";
import type { Theme } from "../theme";
import type { AppConfig, Task } from "../types";
import { ConfigDrawer } from "./ConfigDrawer";
import { KnowledgeGraphModal } from "./KnowledgeGraphModal";
import { LlmGatewayModal } from "./LlmGatewayModal";
import { ScheduleListModal } from "./ScheduleListModal";
import { WikiGraphModal } from "./WikiGraphModal";
import { KnowledgeWikiGraphModal } from "./KnowledgeWikiGraphModal";
import { DocumentsListModal } from "./DocumentsListModal";
import { SyncProgressModal } from "./SyncProgressModal";
import { TaskListItem } from "./TaskListItem";
import {
  AppearanceIcon,
  ChevronIcon,
  DashboardIcon,
  GuardrailIcon,
  KnowledgeGraphIcon,
  LlmGatewayIcon,
  LogoutIcon,
  McpIcon,
  MemoryIcon,
  ModelIcon,
  NewTaskIcon,
  ScheduleIcon,
  SettingsIcon,
  SkillIcon,
  WikiIcon,
  DocumentsIcon,
  CloseIcon,
  SearchIcon,
  SidebarToggleIcon,} from "./SidebarIcons";

export type DrawerKind =
  | "skill"
  | "mcp"
  | "model"
  | "appearance"
  | "wiki"
  | "wiki-llm"
  | "wiki-knowledge"
  | "knowledge"
  | null;

const THEME_OPTIONS = ["Light", "Dark"] as const;
/** Wiki → sub menu: first level picks the wiki kind, second level its actions. */
const WIKI_KINDS = ["LLM Wiki", "Knowledge Wiki"] as const;
const LLM_WIKI_OPTIONS = ["Sync", "Rebuild", "Graph"] as const;
const KNOWLEDGE_WIKI_OPTIONS = ["Distill", "Graph"] as const;
const KNOWLEDGE_ACTIONS = ["Sync", "Rebuild", "Graph"] as const;

function themeToLabel(theme: Theme): string {
  return theme === "light" ? "Light" : "Dark";
}

function labelToTheme(label: string): Theme {
  return label === "Light" ? "light" : "dark";
}

interface Props {
  userId: string;
  tasks: Task[];
  activeTask: Task | null;
  config: AppConfig | null;
  drawer: DrawerKind;
  /** MCP whose missing connection blocked a send (highlighted in the MCP drawer). */
  connectNeeded?: string | null;
  open: boolean;
  onClose: () => void;
  onNewTask: () => void;
  onSelectTask: (id: string) => void;
  onOpenDrawer: (kind: DrawerKind) => void;
  onCloseDrawer: () => void;
  onPatchTask: (taskId: string, patch: Partial<Task>) => void | Promise<void>;
  onDeleteTask: (taskId: string) => void;
  onLogout: () => void;
  knowledgeGraphEnabled?: boolean;
  onPatchKnowledgeGraphEnabled?: (enabled: boolean) => void | Promise<void>;
  onOpenDashboard?: () => void;
  onRefreshConfig?: () => Promise<AppConfig | void> | AppConfig | void;
  sidebarResizing?: boolean;
  onSidebarResizeStart?: (e: ReactPointerEvent<HTMLDivElement>) => void;
  onSidebarResizeReset?: () => void;
  onCollapse?: () => void;
}

export function Sidebar({
  userId,
  tasks,
  activeTask,
  config,
  drawer,
  open,
  onClose,
  onNewTask,
  onSelectTask,
  onOpenDrawer,
  onCloseDrawer,
  connectNeeded,
  onPatchTask,
  onDeleteTask,
  onLogout,
  knowledgeGraphEnabled = true,
  onPatchKnowledgeGraphEnabled,
  onOpenDashboard,
  onRefreshConfig,
  sidebarResizing = false,
  onSidebarResizeStart,
  onSidebarResizeReset,
  onCollapse,
}: Props) {
  const skillBtnRef = useRef<HTMLButtonElement>(null);
  const mcpBtnRef = useRef<HTMLButtonElement>(null);
  const [driveBusy, setDriveBusy] = useState(false);
  const [driveError, setDriveError] = useState<string | null>(null);
  const [gmailBusy, setGmailBusy] = useState(false);
  const [gmailError, setGmailError] = useState<string | null>(null);
  const [calendarBusy, setCalendarBusy] = useState(false);
  const [calendarError, setCalendarError] = useState<string | null>(null);
  const [notionBusy, setNotionBusy] = useState(false);
  const [notionError, setNotionError] = useState<string | null>(null);
  const modelBtnRef = useRef<HTMLButtonElement>(null);
  const appearanceBtnRef = useRef<HTMLButtonElement>(null);
  const wikiBtnRef = useRef<HTMLButtonElement>(null);
  const knowledgeBtnRef = useRef<HTMLButtonElement>(null);
  const settingsSectionRef = useRef<HTMLDivElement>(null);
  const [llmGatewayOpen, setLlmGatewayOpen] = useState(false);
  const [scheduleListOpen, setScheduleListOpen] = useState(false);
  const [settingsExpanded, setSettingsExpanded] = useState(false);
  const [settingsMenuMaxHeight, setSettingsMenuMaxHeight] = useState<number | undefined>();
  const [knowledgeGraphOpen, setKnowledgeGraphOpen] = useState(false);
  const [wikiGraphOpen, setWikiGraphOpen] = useState(false);
  const [wikiSyncBusy, setWikiSyncBusy] = useState(false);
  const [wikiSyncFailed, setWikiSyncFailed] = useState(false);
  const [wikiSyncMessage, setWikiSyncMessage] = useState<string | null>(null);
  const [wikiSyncProgress, setWikiSyncProgress] = useState<{
    file?: string | null;
    file_i?: number | null;
    file_n?: number | null;
    page?: number | null;
    page_n?: number | null;
    pct?: number | null;
    aggregated?: boolean | null;
  } | null>(null);
  const [wikiSyncPopupOpen, setWikiSyncPopupOpen] = useState(false);
  const [wikiSyncTitle, setWikiSyncTitle] = useState("LLM Wiki Sync");
  const [documentsOpen, setDocumentsOpen] = useState(false);
  const [kwGraphOpen, setKwGraphOpen] = useState(false);
  const [kwSyncBusy, setKwSyncBusy] = useState(false);
  const [kwSyncFailed, setKwSyncFailed] = useState(false);
  const [kwSyncMessage, setKwSyncMessage] = useState<string | null>(null);
  const [kwSyncProgress, setKwSyncProgress] = useState<{
    file?: string | null;
    file_i?: number | null;
    file_n?: number | null;
    page?: number | null;
    page_n?: number | null;
    pct?: number | null;
    aggregated?: boolean | null;
  } | null>(null);
  const [kwSyncPopupOpen, setKwSyncPopupOpen] = useState(false);
  const [knowledgeSyncBusy, setKnowledgeSyncBusy] = useState(false);
  const [knowledgeSyncMessage, setKnowledgeSyncMessage] = useState<string | null>(null);
  const [knowledgeSyncPopupOpen, setKnowledgeSyncPopupOpen] = useState(false);
  const [knowledgeSyncTitle, setKnowledgeSyncTitle] = useState("Conversation Map Sync");
  const { theme, setTheme } = useTheme();
  const skills = activeTask?.skills ?? config?.default_skills ?? [];
  const mcpServers = activeTask?.mcp_servers ?? config?.default_mcp_servers ?? [];
  const modelName = activeTask?.model_name ?? config?.default_model ?? "";
  const projectTitle = formatBrandTitle(config?.projectName ?? "agent");
  const brandTitle = formatBrandTitle(config?.projectName ?? "agent", userId);
  const brandMenuRef = useRef<HTMLDivElement>(null);
  const [brandMenuOpen, setBrandMenuOpen] = useState(false);
  const searchInputRef = useRef<HTMLInputElement>(null);
  const searchRequestRef = useRef(0);
  const [searchOpen, setSearchOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const [searchResults, setSearchResults] = useState<Task[] | null>(null);
  const [searchBusy, setSearchBusy] = useState(false);
  const [searchError, setSearchError] = useState<string | null>(null);
  const trimmedSearchQuery = searchQuery.trim();
  const searchActive = searchOpen && trimmedSearchQuery.length > 0;
  const visibleTasks = searchActive ? (searchResults ?? []) : tasks;
  const pinnedTasks = visibleTasks.filter((task) => task.pinned);
  const regularTasks = visibleTasks.filter((task) => !task.pinned);
  const llmGatewayEnabled = activeTask?.llm_gateway_enabled ?? false;
  const gatewayModels = config?.gateway_models ?? [];
  const modelOptions =
    llmGatewayEnabled && gatewayModels.length > 0 ? gatewayModels : (config?.models ?? []);

  function collapseSettings() {
    setBrandMenuOpen(false);
    setSettingsExpanded(false);
    setLlmGatewayOpen(false);
    onCloseDrawer();
  }

  useEffect(() => {
    if (!activeTask || !llmGatewayEnabled || gatewayModels.length === 0) return;
    if (gatewayModels.includes(modelName)) return;
    const next =
      config?.default_gateway_model && gatewayModels.includes(config.default_gateway_model)
        ? config.default_gateway_model
        : gatewayModels[0];
    onPatchTask(activeTask.id, { model_name: next });
  }, [
    activeTask,
    llmGatewayEnabled,
    gatewayModels,
    modelName,
    config?.default_gateway_model,
    onPatchTask,
  ]);

  useLayoutEffect(() => {
    if (!settingsExpanded) {
      setSettingsMenuMaxHeight(undefined);
      return;
    }

    function updateSettingsMenuMaxHeight() {
      const section = settingsSectionRef.current;
      if (!section) return;
      const top = section.getBoundingClientRect().top;
      setSettingsMenuMaxHeight(Math.max(160, Math.floor(top - 16)));
    }

    updateSettingsMenuMaxHeight();
    window.addEventListener("resize", updateSettingsMenuMaxHeight);
    return () => window.removeEventListener("resize", updateSettingsMenuMaxHeight);
  }, [settingsExpanded]);

  useEffect(() => {
    if (!settingsExpanded) return;

    function onPointerDown(e: MouseEvent) {
      const target = e.target;
      if (!(target instanceof Element)) return;
      if (settingsSectionRef.current?.contains(target)) return;
      if (target.closest(".config-popover")) return;
      if (target.closest(".modal-overlay, .llm-gateway-modal, .knowledge-graph-modal, .documents-configure-modal, .documents-doc-list-modal, .documents-configure-overlay, .sync-progress-modal")) return;
      collapseSettings();
    }

    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") collapseSettings();
    }

    document.addEventListener("mousedown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [settingsExpanded, onCloseDrawer]);

  async function handleWikiAction(choice: string) {
    if (choice === "Graph") {
      setWikiGraphOpen(true);
      handleSettingApplied();
      return;
    }
    if (choice !== "Sync" && choice !== "Rebuild") return;
    const full = choice === "Rebuild";
    const label = full ? "Rebuild" : "Sync";
    setWikiSyncTitle(full ? "LLM Wiki Rebuild" : "LLM Wiki Sync");
    setWikiSyncPopupOpen(true);
    setWikiSyncBusy(true);
    setWikiSyncFailed(false);
    setWikiSyncMessage(
      full
        ? "Wiki 전체 재빌드를 시작합니다…"
        : "LLM Wiki Sync를 시작합니다…",
    );
    try {
      const result = await api.syncWiki(full, modelName || undefined);
      const status = result.status;
      if (status === "error") {
        setWikiSyncBusy(false);
        setWikiSyncFailed(true);
        setWikiSyncMessage(result.error || `Wiki ${label}에 실패했습니다.`);
      } else if (status === "empty") {
        setWikiSyncBusy(false);
        setWikiSyncFailed(false);
        setWikiSyncMessage(
          result.message ||
            "Sync할 문서가 없습니다. Settings → Documents에서 문서를 추가하고 Sync(OCR)로 markdown을 만든 뒤 다시 실행하세요.",
        );
      } else if (status === "unchanged") {
        setWikiSyncBusy(false);
        setWikiSyncFailed(false);
        setWikiSyncMessage(
          full
            ? "재빌드할 변경이 없습니다."
            : "변경된 파일이 없습니다.",
        );
      } else {
        // Keep syncing indicator; background poll clears it when done.
        setWikiSyncBusy(true);
        setWikiSyncFailed(false);
        setWikiSyncMessage(
          result.message ||
            (full
              ? "Wiki 전체 재빌드를 백그라운드에서 실행 중입니다."
              : "LLM Wiki Sync를 백그라운드에서 실행 중입니다."),
        );
      }
    } catch (err) {
      setWikiSyncBusy(false);
      setWikiSyncFailed(true);
      setWikiSyncMessage(
        err instanceof Error ? err.message : `Wiki ${label}에 실패했습니다.`,
      );
    } finally {
      handleSettingApplied();
    }
  }


  const wikiSwitchRef = useRef(false);

  function handleWikiKind(choice: string) {
    wikiSwitchRef.current = true;
    if (choice === "LLM Wiki") onOpenDrawer("wiki-llm");
    else if (choice === "Knowledge Wiki") onOpenDrawer("wiki-knowledge");
  }

  async function handleKnowledgeWikiAction(choice: string) {
    if (choice === "Graph") {
      setKwGraphOpen(true);
      handleSettingApplied();
      return;
    }
    if (choice !== "Distill") return;
    setKwSyncPopupOpen(true);
    setKwSyncBusy(true);
    setKwSyncFailed(false);
    setKwSyncProgress(null);
    setKwSyncMessage("Knowledge Wiki Distill을 시작합니다…");
    try {
      const result = await api.distillKnowledgeWiki();
      applyKwDistill(result);
    } catch (err) {
      setKwSyncBusy(false);
      setKwSyncFailed(true);
      setKwSyncMessage(
        err instanceof Error ? err.message : "Knowledge Wiki Distill에 실패했습니다.",
      );
    } finally {
      handleSettingApplied();
    }
  }

  function applyKwDistill(next: KnowledgeWikiDistillStatus): boolean {
    const busy = next.status === "queued" || next.status === "running";
    setKwSyncBusy(busy);
    const label =
      next.steps?.find((st) => st.status === "active")?.label ||
      (next.status === "ready" ? "완료" : null);
    const bi = next.progress?.batch_i;
    const bn = next.progress?.batch_n ?? next.progress?.batches;
    setKwSyncProgress({
      file: label,
      file_i: typeof bi === "number" ? bi : null,
      file_n: typeof bn === "number" ? bn : null,
      pct: typeof next.progress?.pct === "number" ? next.progress.pct : null,
    });
    if (busy) {
      setKwSyncFailed(false);
      setKwSyncMessage(
        next.message || "Knowledge Wiki Distill을 백그라운드에서 실행 중입니다.",
      );
    } else if (next.status === "error") {
      setKwSyncFailed(true);
      setKwSyncMessage(next.error || next.message || "Knowledge Wiki Distill에 실패했습니다.");
    } else if (next.status === "ready") {
      setKwSyncFailed(false);
      setKwSyncMessage(next.message || "Knowledge Wiki Distill이 완료되었습니다.");
    }
    return busy;
  }

  async function handleKnowledgeAction(choice: string) {
    if (choice === "On" || choice === "Off") {
      // Label shows current state; click toggles the opposite.
      const enabled = choice === "Off";
      try {
        await onPatchKnowledgeGraphEnabled?.(enabled);
      } finally {
        handleSettingApplied();
      }
      return;
    }
    if (choice === "Graph") {
      setKnowledgeGraphOpen(true);
      handleSettingApplied();
      return;
    }
    if (choice !== "Sync" && choice !== "Rebuild") return;
    const force = choice === "Rebuild";
    const label = force ? "Rebuild" : "동기화";
    setKnowledgeSyncTitle(force ? "Conversation Map Rebuild" : "Conversation Map Sync");
    setKnowledgeSyncPopupOpen(true);
    setKnowledgeSyncBusy(true);
    setKnowledgeSyncMessage(
      force
        ? "Conversation Map 전체 재빌드를 시작합니다…"
        : "Conversation Map 동기화를 시작합니다…",
    );
    try {
      const result = await api.rebuildGraph(force);
      const status = result.status;
      if (status === "error") {
        setKnowledgeSyncBusy(false);
        setKnowledgeSyncMessage(
          result.error || `Conversation Map ${label}에 실패했습니다.`,
        );
      } else if (status === "skipped_cooldown") {
        setKnowledgeSyncBusy(false);
        setKnowledgeSyncMessage(
          force
            ? "이미 재빌드가 진행 중이거나 잠시 대기 중입니다."
            : "잠시 후 다시 동기화할 수 있습니다.",
        );
      } else if (status === "disabled") {
        setKnowledgeSyncBusy(false);
        setKnowledgeSyncMessage(
          "Conversation Map이 Off 상태입니다. On으로 켠 뒤 다시 시도하세요.",
        );
      } else if (status === "queued" || status === "running") {
        setKnowledgeSyncBusy(true);
        setKnowledgeSyncMessage(
          result.message ||
            (force
              ? "Conversation Map 전체 재빌드를 백그라운드에서 실행 중입니다."
              : "Conversation Map 동기화를 백그라운드에서 실행 중입니다."),
        );
      } else {
        setKnowledgeSyncBusy(false);
        setKnowledgeSyncMessage(
          force
            ? "Conversation Map 재빌드가 완료되었습니다."
            : "Conversation Map 동기화가 완료되었습니다.",
        );
      }
    } catch (err) {
      setKnowledgeSyncBusy(false);
      setKnowledgeSyncMessage(
        err instanceof Error ? err.message : `Conversation Map ${label}에 실패했습니다.`,
      );
    } finally {
      handleSettingApplied();
    }
  }

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;

    async function pollWikiSync() {
      try {
        const next = await api.getWikiStatus();
        if (cancelled) return;
        const busy = next.status === "queued" || next.status === "running";
        setWikiSyncBusy(busy);
        if (next.progress) {
          setWikiSyncProgress(next.progress);
        }
        if (busy) {
          setWikiSyncFailed(false);
          setWikiSyncMessage(
            next.message || "LLM Wiki Sync를 백그라운드에서 실행 중입니다.",
          );
          timer = setTimeout(pollWikiSync, 1500);
          return;
        }
        if (next.status === "ready") {
          setWikiSyncFailed(false);
          setWikiSyncMessage(next.message || "Wiki 동기화가 완료되었습니다.");
        } else if (next.status === "unchanged") {
          setWikiSyncFailed(false);
          setWikiSyncMessage("변경된 파일이 없습니다.");
        } else if (next.status === "empty") {
          setWikiSyncFailed(false);
          setWikiSyncMessage(
            next.message ||
              "Sync할 문서가 없습니다. Settings → Documents에서 문서를 추가하고 Sync(OCR)로 markdown을 만든 뒤 다시 실행하세요.",
          );
        } else if (next.status === "error") {
          setWikiSyncFailed(true);
          setWikiSyncMessage(next.error || "Wiki 동기화에 실패했습니다.");
        }
      } catch {
        if (cancelled) return;
        // Keep polling while we believe a sync may be running.
        if (wikiSyncBusy) {
          timer = setTimeout(pollWikiSync, 4000);
        }
      }
    }

    void pollWikiSync();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [wikiSyncBusy]);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;

    async function pollKnowledgeWikiSync() {
      try {
        const next = await api.getKnowledgeWikiDistillStatus();
        if (cancelled) return;
        if (applyKwDistill(next)) {
          timer = setTimeout(pollKnowledgeWikiSync, 1500);
        }
      } catch {
        if (cancelled) return;
        if (kwSyncBusy) timer = setTimeout(pollKnowledgeWikiSync, 4000);
      }
    }

    void pollKnowledgeWikiSync();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [kwSyncBusy]);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;

    async function pollKnowledgeSync() {
      try {
        const next = await api.getGraphStatus();
        if (cancelled) return;
        const busy = next.status === "queued" || next.status === "running";
        setKnowledgeSyncBusy(busy);
        if (busy) {
          setKnowledgeSyncMessage(
            next.message || "Conversation Map 동기화를 백그라운드에서 실행 중입니다.",
          );
          timer = setTimeout(pollKnowledgeSync, 2500);
          return;
        }
        if (next.status === "ready") {
          setKnowledgeSyncMessage("Conversation Map 동기화가 완료되었습니다.");
        } else if (next.status === "error") {
          setKnowledgeSyncMessage(next.error || "Conversation Map 동기화에 실패했습니다.");
        }
      } catch {
        if (cancelled) return;
        if (knowledgeSyncBusy) {
          timer = setTimeout(pollKnowledgeSync, 4000);
        }
      }
    }

    void pollKnowledgeSync();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [knowledgeSyncBusy]);


  function closeSearch() {
    searchRequestRef.current += 1;
    setSearchOpen(false);
    setSearchQuery("");
    setSearchResults(null);
    setSearchBusy(false);
    setSearchError(null);
  }

  function toggleSearch() {
    if (searchOpen) {
      closeSearch();
      return;
    }
    collapseSettings();
    setBrandMenuOpen(false);
    setSearchOpen(true);
  }

  useEffect(() => {
    if (!searchOpen) return;
    searchInputRef.current?.focus();
  }, [searchOpen]);

  useEffect(() => {
    if (!searchOpen) return;
    function onKeyDown(e: KeyboardEvent) {
      if (e.key !== "Escape") return;
      e.preventDefault();
      e.stopPropagation();
      closeSearch();
    }
    document.addEventListener("keydown", onKeyDown, true);
    return () => document.removeEventListener("keydown", onKeyDown, true);
  }, [searchOpen]);

  useEffect(() => {
    if (!searchActive) {
      setSearchResults(null);
      setSearchBusy(false);
      setSearchError(null);
      return;
    }
    const localMatches = tasks.filter((task) =>
      (task.title || "").toLocaleLowerCase().includes(trimmedSearchQuery.toLocaleLowerCase()),
    );
    setSearchResults(localMatches);
    setSearchBusy(true);
    setSearchError(null);
    const requestId = ++searchRequestRef.current;
    const timer = window.setTimeout(() => {
      void api
        .searchTasks(trimmedSearchQuery)
        .then((data) => {
          if (searchRequestRef.current !== requestId) return;
          setSearchResults(data.tasks ?? []);
        })
        .catch((err) => {
          if (searchRequestRef.current !== requestId) return;
          setSearchError(err instanceof Error ? err.message : "검색에 실패했습니다.");
        })
        .finally(() => {
          if (searchRequestRef.current !== requestId) return;
          setSearchBusy(false);
        });
    }, 220);
    return () => window.clearTimeout(timer);
  }, [searchActive, trimmedSearchQuery, tasks]);

  function renderTask(task: Task, hidePinBadge = false) {
    return (
      <TaskListItem
        key={task.id}
        task={task}
        active={activeTask?.id === task.id}
        hidePinBadge={hidePinBadge}
        snippet={searchActive ? task.snippet : null}
        onSelect={() => {
          collapseSettings();
          closeSearch();
          onSelectTask(task.id);
        }}
        onDelete={() => onDeleteTask(task.id)}
        onRename={(title) => onPatchTask(task.id, { title })}
        onTogglePin={() => onPatchTask(task.id, { pinned: !task.pinned })}
      />
    );
  }

  function toggleDrawer(kind: Exclude<DrawerKind, null>) {
    onOpenDrawer(drawer === kind ? null : kind);
  }

  function handleSettingApplied() {
    collapseSettings();
  }

  function handleDrawerClose() {
    onCloseDrawer();
  }


  function toggleBrandMenu() {
    if (brandMenuOpen) {
      setBrandMenuOpen(false);
      return;
    }
    collapseSettings();
    closeSearch();
    setBrandMenuOpen(true);
  }

  useEffect(() => {
    if (!brandMenuOpen) return;

    function onPointerDown(e: MouseEvent) {
      const target = e.target;
      if (!(target instanceof Element)) return;
      if (brandMenuRef.current?.contains(target)) return;
      setBrandMenuOpen(false);
    }

    function onKeyDown(e: KeyboardEvent) {
      if (e.key !== "Escape") return;
      e.preventDefault();
      e.stopPropagation();
      setBrandMenuOpen(false);
    }

    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown, true);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown, true);
    };
  }, [brandMenuOpen]);

  return (
    <>
      <aside className={`sidebar${open ? " sidebar-panel-open" : ""}`}>
        <div className="sidebar-header">
          <div className="brand-row">
            <div className="brand-menu-wrap" ref={brandMenuRef}>
              <button
                type="button"
                className={`brand brand-menu-btn${brandMenuOpen ? " is-open" : ""}`}
                title={projectTitle}
                aria-label={`${projectTitle} 메뉴`}
                aria-haspopup="menu"
                aria-expanded={brandMenuOpen}
                onClick={toggleBrandMenu}
              >
                <span className="brand-menu-label">
                  <BrandTitle title={projectTitle} />
                </span>
                <ChevronIcon className="brand-menu-chevron" />
              </button>
              {brandMenuOpen && (
                <div className="brand-menu" role="menu" aria-label={`${projectTitle} 메뉴`}>
                  <div className="brand-menu-user" title={userId}>
                    {userId}
                  </div>
                  <button
                    type="button"
                    className="brand-menu-item"
                    role="menuitem"
                    disabled={!knowledgeGraphEnabled}
                    title={
                      knowledgeGraphEnabled
                        ? "Conversation Map 보기"
                        : "Conversation Map이 꺼져 있습니다"
                    }
                    onClick={() => {
                      if (!knowledgeGraphEnabled) return;
                      collapseSettings();
                      setKnowledgeGraphOpen(true);
                    }}
                  >
                    <KnowledgeGraphIcon className="sidebar-icon" />
                    <span>Graph</span>
                  </button>
                </div>
              )}
            </div>
            <div className="sidebar-header-actions">
              <button
                type="button"
                className="sidebar-close-btn"
                aria-label="메뉴 닫기"
                onClick={onClose}
              >
                <CloseIcon className="sidebar-icon" />
              </button>
              {onCollapse && (
                <button
                  type="button"
                  className="brand-collapse-btn"
                  aria-label="사이드바 숨기기"
                  title="사이드바 숨기기"
                  onClick={() => {
                    collapseSettings();
                    onCollapse();
                  }}
                >
                  <SidebarToggleIcon className="sidebar-icon" />
                </button>
              )}
              <button
                type="button"
                className={`brand-search-btn${searchOpen ? " is-active" : ""}`}
                aria-label="이전 task 검색"
                aria-pressed={searchOpen}
                title="검색"
                onClick={toggleSearch}
              >
                <SearchIcon className="sidebar-icon" />
              </button>
              <button
                type="button"
                className="brand-logout-btn"
                aria-label="나가기"
                title="나가기"
                onClick={onLogout}
              >
                <LogoutIcon className="sidebar-icon" />
              </button>
            </div>
          </div>
          {searchOpen && (
            <div className="task-search">
              <SearchIcon className="task-search-icon" />
              <input
                ref={searchInputRef}
                type="search"
                className="task-search-input"
                value={searchQuery}
                placeholder="이전 task 검색"
                aria-label="이전 task 검색"
                autoComplete="off"
                onChange={(e) => setSearchQuery(e.target.value)}
              />
              {searchQuery && (
                <button
                  type="button"
                  className="task-search-clear"
                  aria-label="검색어 지우기"
                  onClick={() => {
                    setSearchQuery("");
                    searchInputRef.current?.focus();
                  }}
                >
                  <CloseIcon className="sidebar-icon" />
                </button>
              )}
            </div>
          )}
        </div>

        <button
          type="button"
          className="sidebar-menu-btn"
          onClick={() => {
            collapseSettings();
            onNewTask();
          }}
        >
          <NewTaskIcon className="sidebar-icon" />
          <span>New task</span>
        </button>

        {config?.is_admin && onOpenDashboard && (
          <button
            type="button"
            className="sidebar-menu-btn"
            onClick={() => {
              collapseSettings();
              onOpenDashboard();
            }}
          >
            <DashboardIcon className="sidebar-icon" />
            <span>Dashboard</span>
          </button>
        )}

        <div className="task-list">
          {searchActive && searchError && (
            <div className="task-search-status is-error">{searchError}</div>
          )}
          {searchActive && !searchError && searchBusy && visibleTasks.length === 0 && (
            <div className="task-search-status">검색 중…</div>
          )}
          {searchActive &&
            !searchError &&
            !searchBusy &&
            visibleTasks.length === 0 && (
              <div className="task-search-status">검색 결과가 없습니다</div>
            )}
          {pinnedTasks.length > 0 && (
            <div className="task-list-section">
              <div className="section-label">{searchActive ? "검색 결과" : "Pinned"}</div>
              {pinnedTasks.map((task) => renderTask(task, true))}
            </div>
          )}
          {regularTasks.length > 0 && (
            <div className="task-list-section">
              {searchActive && pinnedTasks.length === 0 && (
                <div className="section-label">검색 결과</div>
              )}
              {!searchActive && pinnedTasks.length > 0 && (
                <div className="section-label">Tasks</div>
              )}
              {regularTasks.map((task) => renderTask(task))}
            </div>
          )}
        </div>


        <button
          ref={modelBtnRef}
          type="button"
          className={`sidebar-menu-btn${drawer === "model" ? " is-active" : ""}`}
          aria-expanded={drawer === "model"}
          aria-haspopup="dialog"
          title={modelName || "Model"}
          disabled={!activeTask}
          onClick={() => {
            setSettingsExpanded(false);
            setLlmGatewayOpen(false);
            if (drawer === "model") {
              onCloseDrawer();
            } else {
              onOpenDrawer("model");
            }
          }}
        >
          <ModelIcon className="sidebar-icon" />
          <span>{modelName || "Model"}</span>
        </button>

        <div
          ref={settingsSectionRef}
          className={`sidebar-section${settingsExpanded ? " is-expanded" : ""}`}
        >
          <button
            type="button"
            className={`section-toggle${settingsExpanded ? " is-active" : ""}`}
            aria-expanded={settingsExpanded}
            aria-haspopup="menu"
            onClick={() => {
              if (settingsExpanded) {
                collapseSettings();
                return;
              }
              setBrandMenuOpen(false);
              onCloseDrawer();
              setSettingsExpanded(true);
            }}
          >
            <SettingsIcon className="sidebar-icon" />
            <span>Settings</span>
            <ChevronIcon className="section-chevron" />
          </button>
          {settingsExpanded && (
            <div
              className="sidebar-section-body sidebar-settings-menu"
              role="menu"
              aria-label="Settings"
              style={settingsMenuMaxHeight ? { maxHeight: settingsMenuMaxHeight } : undefined}
            >
              <button
                ref={skillBtnRef}
                type="button"
                className={`sidebar-menu-btn${drawer === "skill" ? " is-active" : ""}`}
                aria-expanded={drawer === "skill"}
                aria-haspopup="dialog"
                onClick={() => toggleDrawer("skill")}
                disabled={!activeTask}
              >
                <SkillIcon className="sidebar-icon" />
                <span>Skill ({skills.length})</span>
              </button>
              <button
                ref={mcpBtnRef}
                type="button"
                className={`sidebar-menu-btn${drawer === "mcp" ? " is-active" : ""}`}
                aria-expanded={drawer === "mcp"}
                aria-haspopup="dialog"
                onClick={() => toggleDrawer("mcp")}
                disabled={!activeTask}
              >
                <McpIcon className="sidebar-icon" />
                <span>MCP ({mcpServers.length})</span>
              </button>
              <button
                ref={wikiBtnRef}
                type="button"
                className={`sidebar-menu-btn${drawer === "wiki" || drawer === "wiki-llm" || drawer === "wiki-knowledge" || wikiSyncBusy || kwSyncBusy ? " is-active" : ""}`}
                aria-expanded={drawer === "wiki" || drawer === "wiki-llm" || drawer === "wiki-knowledge"}
                aria-haspopup="dialog"
                title={wikiSyncMessage ?? kwSyncMessage ?? "Wiki"}
                onClick={() => toggleDrawer("wiki")}
              >
                <WikiIcon className="sidebar-icon" />
                <span>{wikiSyncBusy || kwSyncBusy ? "Wiki (Syncing…)" : "Wiki"}</span>
              </button>
              <button
                type="button"
                className={`sidebar-menu-btn${documentsOpen ? " is-active" : ""}`}
                aria-expanded={documentsOpen}
                aria-haspopup="dialog"
                title="Documents"
                onClick={() => {
                  onCloseDrawer();
                  setLlmGatewayOpen(false);
                  setDocumentsOpen(true);
                }}
              >
                <DocumentsIcon className="sidebar-icon" />
                <span>Documents</span>
              </button>
              <button
                ref={knowledgeBtnRef}
                type="button"
                className={`sidebar-menu-btn${drawer === "knowledge" || knowledgeSyncBusy ? " is-active" : ""}`}
                aria-expanded={drawer === "knowledge"}
                aria-haspopup="dialog"
                title={knowledgeSyncMessage ?? "Conversation Map"}
                onClick={() => toggleDrawer("knowledge")}
              >
                <KnowledgeGraphIcon className="sidebar-icon" />
                <span>{knowledgeSyncBusy ? "Conversation Map (Syncing…)" : "Conversation Map"}</span>
              </button>
              <label className="sidebar-menu-btn settings-toggle">
                <GuardrailIcon className="sidebar-icon" />
                <span>Guardrail</span>
                <input
                  type="checkbox"
                  checked={activeTask?.guardrail_enabled ?? false}
                  disabled={!activeTask}
                  onChange={(e) => {
                    if (!activeTask) return;
                    onPatchTask(activeTask.id, {
                      guardrail_enabled: e.target.checked,
                    });
                    handleSettingApplied();
                  }}
                />
              </label>
              <label className="sidebar-menu-btn settings-toggle">
                <MemoryIcon className="sidebar-icon" />
                <span>Memory</span>
                <input
                  type="checkbox"
                  checked={activeTask?.memory_enabled ?? true}
                  disabled={!activeTask}
                  onChange={(e) => {
                    if (!activeTask) return;
                    onPatchTask(activeTask.id, {
                      memory_enabled: e.target.checked,
                    });
                    handleSettingApplied();
                  }}
                />
              </label>
              <div className="sidebar-menu-btn settings-toggle">
                <button
                  type="button"
                  className="sidebar-llm-gateway-open"
                  disabled={!activeTask}
                  title="LLM Gateway URL/Key 설정"
                  onClick={() => setLlmGatewayOpen(true)}
                >
                  <LlmGatewayIcon className="sidebar-icon" />
                  <span>LLM Gateway</span>
                </button>
                <input
                  type="checkbox"
                  checked={llmGatewayEnabled}
                  disabled={
                    !activeTask ||
                    (!llmGatewayEnabled &&
                      !Boolean(config?.llm_gateway_configured))
                  }
                  title={
                    llmGatewayEnabled
                      ? "모든 태스크에서 LLM Gateway 끄기"
                      : Boolean(config?.llm_gateway_configured)
                        ? "모든 태스크에서 LLM Gateway 켜기"
                        : "먼저 LLM Gateway 이름으로 설정을 여세요"
                  }
                  onChange={(e) => {
                    if (!activeTask) return;
                    const next = e.target.checked;
                    if (next && !Boolean(config?.llm_gateway_configured)) {
                      e.preventDefault();
                      setLlmGatewayOpen(true);
                      return;
                    }
                    void onPatchTask(activeTask.id, {
                      llm_gateway_enabled: next,
                    });
                    handleSettingApplied();
                  }}
                />
              </div>
              <button
                type="button"
                className={`sidebar-menu-btn${scheduleListOpen ? " is-active" : ""}`}
                onClick={() => {
                  onCloseDrawer();
                  setScheduleListOpen(true);
                }}
              >
                <ScheduleIcon className="sidebar-icon" />
                <span>Schedule List</span>
              </button>
              <button
                ref={appearanceBtnRef}
                type="button"
                className={`sidebar-menu-btn${drawer === "appearance" ? " is-active" : ""}`}
                aria-expanded={drawer === "appearance"}
                aria-haspopup="dialog"
                onClick={() => toggleDrawer("appearance")}
              >
                <AppearanceIcon className="sidebar-icon" />
                <span>Appearance ({themeToLabel(theme)})</span>
              </button>
            </div>
          )}
        </div>
        {onSidebarResizeStart && (
          <div
            className={`sidebar-resizer${sidebarResizing ? " is-active" : ""}`}
            role="separator"
            aria-orientation="vertical"
            aria-label="Resize task panel"
            title="Drag to resize · double-click to reset"
            onPointerDown={onSidebarResizeStart}
            onDoubleClick={onSidebarResizeReset}
          />
        )}
      </aside>

      {drawer === "skill" && config?.skills && activeTask && (
        <ConfigDrawer
          title="Skill"
          options={config.skills}
          selected={skills}
          anchorEl={skillBtnRef.current}
          onChange={(next) => activeTask && onPatchTask(activeTask.id, { skills: next })}
          onClose={onCloseDrawer}
        />
      )}
      {drawer === "mcp" && config?.mcp_servers && activeTask && (
        <ConfigDrawer
          title="MCP"
          options={config.mcp_servers}
          selected={mcpServers}
          anchorEl={mcpBtnRef.current}
          onChange={async (next) => {
            if (!activeTask) return;
            const enablingDrive =
              next.includes("gdrive") && !mcpServers.includes("gdrive");
            const enablingGmail =
              next.includes("gmail") && !mcpServers.includes("gmail");
            const enablingCalendar =
              next.includes("gcalendar") && !mcpServers.includes("gcalendar");
            const enablingNotion =
              next.includes("notion-remote") &&
              !mcpServers.includes("notion-remote");
            await onPatchTask(activeTask.id, { mcp_servers: next });
            if (
              enablingNotion &&
              !(config.notion_connected && config.notion_fresh)
            ) {
              setNotionError(null);
              setNotionBusy(true);
              try {
                await connectMcpOAuth("notion");
                if (onRefreshConfig) await onRefreshConfig();
              } catch (err) {
                setNotionError(err instanceof Error ? err.message : String(err));
              } finally {
                setNotionBusy(false);
              }
            }
            if (
              enablingCalendar &&
              config.google_client_id &&
              !(config.google_calendar_connected && config.google_calendar_fresh)
            ) {
              setCalendarError(null);
              setCalendarBusy(true);
              try {
                await connectGoogleCalendar(
                  config.google_client_id,
                  config.google_calendar_scopes,
                );
                if (onRefreshConfig) await onRefreshConfig();
              } catch (err) {
                setCalendarError(err instanceof Error ? err.message : String(err));
              } finally {
                setCalendarBusy(false);
              }
            }
            if (
              enablingGmail &&
              config.google_client_id &&
              !(config.google_gmail_connected && config.google_gmail_fresh)
            ) {
              setGmailError(null);
              setGmailBusy(true);
              try {
                await connectGoogleGmail(
                  config.google_client_id,
                  config.google_gmail_scopes,
                );
                if (onRefreshConfig) await onRefreshConfig();
              } catch (err) {
                setGmailError(err instanceof Error ? err.message : String(err));
              } finally {
                setGmailBusy(false);
              }
            }
            if (
              enablingDrive &&
              config.google_client_id &&
              !(config.google_drive_connected && config.google_drive_fresh)
            ) {
              setDriveError(null);
              setDriveBusy(true);
              try {
                const status = await connectGoogleDrive(
                  config.google_client_id,
                  config.google_drive_scopes,
                );
                if (onRefreshConfig) await onRefreshConfig();
                else {
                  // Keep local config in sync if parent refresh is unavailable.
                  void status;
                }
              } catch (err) {
                setDriveError(err instanceof Error ? err.message : String(err));
              } finally {
                setDriveBusy(false);
              }
            }
          }}
          onClose={handleDrawerClose}
          footer={
            <>
            {mcpServers.includes("notion-remote") ? (
              <OAuthMcpFooter
                label="Notion"
                mcpName="notion-remote"
                connected={Boolean(config.notion_connected)}
                fresh={Boolean(config.notion_fresh)}
                busy={notionBusy}
                error={notionError}
                onConnect={async () => {
                  setNotionError(null);
                  setNotionBusy(true);
                  try {
                    await connectMcpOAuth("notion");
                    if (onRefreshConfig) await onRefreshConfig();
                  } catch (err) {
                    setNotionError(err instanceof Error ? err.message : String(err));
                  } finally {
                    setNotionBusy(false);
                  }
                }}
                onDisconnect={async () => {
                  setNotionError(null);
                  setNotionBusy(true);
                  try {
                    await api.disconnectOAuthMcp("notion");
                    if (onRefreshConfig) await onRefreshConfig();
                  } catch (err) {
                    setNotionError(err instanceof Error ? err.message : String(err));
                  } finally {
                    setNotionBusy(false);
                  }
                }}
              />
            ) : null}
            {mcpServers.includes("gdrive") ? (
              <OAuthMcpFooter
                label="Google Drive"
                mcpName="gdrive"
                attention={connectNeeded === "gdrive"}
                connectLabel="Drive"
                connected={Boolean(config.google_drive_connected)}
                fresh={Boolean(config.google_drive_fresh)}
                busy={driveBusy}
                error={
                  driveError ||
                  (!config.google_client_id ? "Google client id가 설정되지 않았습니다." : null)
                }
                onConnect={async () => {
                  if (!config.google_client_id) {
                    setDriveError("Google client id가 설정되지 않았습니다.");
                    return;
                  }
                  setDriveError(null);
                  setDriveBusy(true);
                  try {
                    await connectGoogleDrive(
                      config.google_client_id,
                      config.google_drive_scopes,
                    );
                    if (onRefreshConfig) await onRefreshConfig();
                  } catch (err) {
                    setDriveError(err instanceof Error ? err.message : String(err));
                  } finally {
                    setDriveBusy(false);
                  }
                }}
                onDisconnect={async () => {
                  setDriveError(null);
                  setDriveBusy(true);
                  try {
                    await api.disconnectGoogleDrive();
                    if (onRefreshConfig) await onRefreshConfig();
                  } catch (err) {
                    setDriveError(err instanceof Error ? err.message : String(err));
                  } finally {
                    setDriveBusy(false);
                  }
                }}
              />
            ) : null}
            {mcpServers.includes("gcalendar") ? (
              <OAuthMcpFooter
                label="Google Calendar"
                mcpName="gcalendar"
                attention={connectNeeded === "gcalendar"}
                connectLabel="Calendar"
                connected={Boolean(config.google_calendar_connected)}
                fresh={Boolean(config.google_calendar_fresh)}
                busy={calendarBusy}
                error={
                  calendarError ||
                  (!config.google_client_id ? "Google client id가 설정되지 않았습니다." : null)
                }
                onConnect={async () => {
                  if (!config.google_client_id) {
                    setCalendarError("Google client id가 설정되지 않았습니다.");
                    return;
                  }
                  setCalendarError(null);
                  setCalendarBusy(true);
                  try {
                    await connectGoogleCalendar(
                      config.google_client_id,
                      config.google_calendar_scopes,
                    );
                    if (onRefreshConfig) await onRefreshConfig();
                  } catch (err) {
                    setCalendarError(err instanceof Error ? err.message : String(err));
                  } finally {
                    setCalendarBusy(false);
                  }
                }}
                onDisconnect={async () => {
                  setCalendarError(null);
                  setCalendarBusy(true);
                  try {
                    await api.disconnectGoogleCalendar();
                    if (onRefreshConfig) await onRefreshConfig();
                  } catch (err) {
                    setCalendarError(err instanceof Error ? err.message : String(err));
                  } finally {
                    setCalendarBusy(false);
                  }
                }}
              />
            ) : null}
            {mcpServers.includes("gmail") ? (
              <OAuthMcpFooter
                label="Gmail"
                mcpName="gmail"
                attention={connectNeeded === "gmail"}
                connectLabel="Gmail"
                connected={Boolean(config.google_gmail_connected)}
                fresh={Boolean(config.google_gmail_fresh)}
                busy={gmailBusy}
                error={
                  gmailError ||
                  (!config.google_client_id ? "Google client id가 설정되지 않았습니다." : null)
                }
                onConnect={async () => {
                  if (!config.google_client_id) {
                    setGmailError("Google client id가 설정되지 않았습니다.");
                    return;
                  }
                  setGmailError(null);
                  setGmailBusy(true);
                  try {
                    await connectGoogleGmail(
                      config.google_client_id,
                      config.google_gmail_scopes,
                    );
                    if (onRefreshConfig) await onRefreshConfig();
                  } catch (err) {
                    setGmailError(err instanceof Error ? err.message : String(err));
                  } finally {
                    setGmailBusy(false);
                  }
                }}
                onDisconnect={async () => {
                  setGmailError(null);
                  setGmailBusy(true);
                  try {
                    await api.disconnectGoogleGmail();
                    if (onRefreshConfig) await onRefreshConfig();
                  } catch (err) {
                    setGmailError(err instanceof Error ? err.message : String(err));
                  } finally {
                    setGmailBusy(false);
                  }
                }}
              />
            ) : null}
            </>
          }
        />
      )}
      {drawer === "model" && config && activeTask && (
        <ConfigDrawer
          title={llmGatewayEnabled ? "Model (LLM Gateway)" : "Model"}
          options={modelOptions}
          selected={modelName ? [modelName] : []}
          mode="single"
          anchorEl={modelBtnRef.current}
          onChange={(next) =>
            activeTask && next[0] && onPatchTask(activeTask.id, { model_name: next[0] })
          }
          onClose={onCloseDrawer}
        />
      )}
      {drawer === "appearance" && (
        <ConfigDrawer
          title="Appearance"
          options={[...THEME_OPTIONS]}
          selected={[themeToLabel(theme)]}
          mode="single"
          anchorEl={appearanceBtnRef.current}
          onChange={(next) => {
            if (next[0]) setTheme(labelToTheme(next[0]));
          }}
          onClose={handleDrawerClose}
        />
      )}
      {drawer === "wiki" && (
        <ConfigDrawer
          title="Wiki"
          options={[...WIKI_KINDS]}
          selected={[]}
          mode="single"
          anchorEl={wikiBtnRef.current}
          onChange={(next) => {
            if (next[0]) handleWikiKind(next[0]);
          }}
          onClose={() => {
            if (wikiSwitchRef.current) {
              wikiSwitchRef.current = false;
              return;
            }
            handleDrawerClose();
          }}
        />
      )}
      {drawer === "wiki-llm" && (
        <ConfigDrawer
          title="Wiki › LLM Wiki"
          options={[...LLM_WIKI_OPTIONS]}
          selected={[]}
          mode="single"
          anchorEl={wikiBtnRef.current}
          onChange={(next) => {
            if (next[0]) void handleWikiAction(next[0]);
          }}
          onClose={handleDrawerClose}
        />
      )}
      {drawer === "wiki-knowledge" && (
        <ConfigDrawer
          title="Wiki › Knowledge Wiki"
          options={[...KNOWLEDGE_WIKI_OPTIONS]}
          selected={[]}
          mode="single"
          anchorEl={wikiBtnRef.current}
          onChange={(next) => {
            if (next[0]) void handleKnowledgeWikiAction(next[0]);
          }}
          onClose={handleDrawerClose}
        />
      )}
      {drawer === "knowledge" && (
        <ConfigDrawer
          title="Conversation Map"
          options={[
            ...KNOWLEDGE_ACTIONS,
            knowledgeGraphEnabled ? "On" : "Off",
          ]}
          selected={[]}
          mode="single"
          anchorEl={knowledgeBtnRef.current}
          onChange={(next) => {
            if (next[0]) void handleKnowledgeAction(next[0]);
          }}
          onClose={handleDrawerClose}
        />
      )}

      {llmGatewayOpen && activeTask && (
        <LlmGatewayModal
          enabled={llmGatewayEnabled}
          isAdmin={Boolean(config?.is_admin)}
          gatewayConfigured={Boolean(config?.llm_gateway_configured)}
          onSaved={async () => {
            await onRefreshConfig?.();
          }}
          onClose={() => {
            setLlmGatewayOpen(false);
            setSettingsExpanded(false);
            onCloseDrawer();
          }}
        />
      )}

      <ScheduleListModal
        open={scheduleListOpen}
        tasks={tasks}
        onSelectTask={onSelectTask}
        onClose={() => {
          setScheduleListOpen(false);
          setSettingsExpanded(false);
          onCloseDrawer();
        }}
      />

      {knowledgeGraphOpen && (
        <KnowledgeGraphModal
          userId={userId}
          title={`${brandTitle} Conversation Map`}
          onClose={() => setKnowledgeGraphOpen(false)}
        />
      )}

      {wikiGraphOpen && (
        <WikiGraphModal onClose={() => setWikiGraphOpen(false)} />
      )}

      {kwGraphOpen && (
        <KnowledgeWikiGraphModal onClose={() => setKwGraphOpen(false)} />
      )}


      {documentsOpen && (
        <DocumentsListModal onClose={() => setDocumentsOpen(false)} />
      )}

      {wikiSyncPopupOpen && (
        <SyncProgressModal
          title={wikiSyncTitle}
          busy={wikiSyncBusy}
          failed={wikiSyncFailed}
          message={wikiSyncMessage}
          progress={wikiSyncProgress}
          onClose={() => setWikiSyncPopupOpen(false)}
        />
      )}

      {kwSyncPopupOpen && (
        <SyncProgressModal
          title="Knowledge Wiki Distill"
          busy={kwSyncBusy}
          failed={kwSyncFailed}
          message={kwSyncMessage}
          progress={kwSyncProgress}
          onClose={() => setKwSyncPopupOpen(false)}
        />
      )}

      {knowledgeSyncPopupOpen && (
        <SyncProgressModal
          title={knowledgeSyncTitle}
          busy={knowledgeSyncBusy}
          message={knowledgeSyncMessage}
          onClose={() => setKnowledgeSyncPopupOpen(false)}
        />
      )}
    </>
  );
}

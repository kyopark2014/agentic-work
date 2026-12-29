import { api, type GoogleDriveStatus } from "./api";
import { connectViaServer, ServerOAuthUnavailable } from "./googleServerOAuth";
import type { AppConfig } from "./types";

/**
 * One Google connection for Gmail, Calendar and Drive: a single consent grants all
 * scopes and the server stores one shared token. Any service route starts the same
 * flow; the gmail route is used because its redirect URI is registered in Google.
 */
const SCOPE = "https://www.googleapis.com/auth/";
export const DEFAULT_GOOGLE_SCOPES = [
  "gmail.readonly",
  "gmail.compose",
  "gmail.modify",
  "calendar.calendarlist.readonly",
  "calendar.events.freebusy",
  "calendar.events.readonly",
  "calendar.events",
  "drive.readonly",
  "drive.file",
].map((s) => SCOPE + s);

export interface GoogleServiceState {
  mcp: "gmail" | "gcalendar" | "gdrive";
  label: string;
  connected: boolean;
  fresh: boolean;
  refreshable: boolean;
}

/** Per-service status. They differ only after a partial grant or for old connections. */
export function googleServices(config: AppConfig | null | undefined): GoogleServiceState[] {
  return [
    {
      mcp: "gmail",
      label: "Gmail",
      connected: Boolean(config?.google_gmail_connected),
      fresh: Boolean(config?.google_gmail_fresh),
      refreshable: Boolean(config?.google_gmail_refreshable),
    },
    {
      mcp: "gcalendar",
      label: "Calendar",
      connected: Boolean(config?.google_calendar_connected),
      fresh: Boolean(config?.google_calendar_fresh),
      refreshable: Boolean(config?.google_calendar_refreshable),
    },
    {
      mcp: "gdrive",
      label: "Drive",
      connected: Boolean(config?.google_drive_connected),
      fresh: Boolean(config?.google_drive_fresh),
      refreshable: Boolean(config?.google_drive_refreshable),
    },
  ];
}

type TokenClient = {
  requestAccessToken: (overrideConfig?: { prompt?: string }) => void;
};

declare global {
  interface Window {
    google?: {
      accounts: {
        id: {
          initialize: (config: Record<string, unknown>) => void;
          disableAutoSelect: () => void;
        };
        oauth2: {
          initTokenClient: (config: {
            client_id: string;
            scope: string;
            callback: (response: {
              access_token?: string;
              expires_in?: number;
              scope?: string;
              token_type?: string;
              error?: string;
              error_description?: string;
            }) => void;
            error_callback?: (error: { type?: string; message?: string }) => void;
          }) => TokenClient;
        };
      };
    };
  }
}

const GSI_SCRIPT_ID = "google-gsi-client";
const GSI_SRC = "https://accounts.google.com/gsi/client";

export function loadGsiScript(): Promise<void> {
  if (window.google?.accounts?.oauth2) {
    return Promise.resolve();
  }
  const existing = document.getElementById(GSI_SCRIPT_ID) as HTMLScriptElement | null;
  if (existing) {
    return new Promise((resolve, reject) => {
      existing.addEventListener("load", () => resolve(), { once: true });
      existing.addEventListener(
        "error",
        () => reject(new Error("Google 스크립트 로드 실패")),
        { once: true },
      );
    });
  }
  return new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.id = GSI_SCRIPT_ID;
    script.src = GSI_SRC;
    script.async = true;
    script.defer = true;
    script.onload = () => resolve();
    script.onerror = () => reject(new Error("Google 스크립트 로드 실패"));
    document.head.appendChild(script);
  });
}

export async function requestGoogleAccessToken(
  clientId: string,
  scopes: string[] = DEFAULT_GOOGLE_SCOPES,
  prompt: "consent" | "" = "consent",
): Promise<{
  access_token: string;
  expires_in?: number;
  scope?: string;
  token_type?: string;
}> {
  if (!clientId.trim()) {
    throw new Error("google_client_id가 설정되지 않았습니다.");
  }
  await loadGsiScript();
  if (!window.google?.accounts?.oauth2) {
    throw new Error("Google OAuth 클라이언트를 초기화할 수 없습니다.");
  }

  return new Promise((resolve, reject) => {
    const client = window.google!.accounts.oauth2.initTokenClient({
      client_id: clientId,
      // Identity scopes let the server check that this is the user's own account.
      scope: Array.from(new Set(["openid", "email", ...scopes])).join(" "),
      callback: (response) => {
        if (response?.error) {
          reject(
            new Error(response.error_description || response.error || "Google 권한 요청 실패"),
          );
          return;
        }
        const token = response?.access_token?.trim();
        if (!token) {
          reject(new Error("Google 액세스 토큰을 받지 못했습니다."));
          return;
        }
        resolve({
          access_token: token,
          expires_in: response.expires_in,
          scope: response.scope,
          token_type: response.token_type,
        });
      },
      error_callback: (err) => {
        reject(new Error(err?.message || err?.type || "Google 권한 요청 오류"));
      },
    });
    client.requestAccessToken({ prompt });
  });
}

/** Runs the shared consent. Returns the selected services that are still not granted. */
export async function connectGoogle(
  clientId: string,
  config: AppConfig,
  selected: string[],
): Promise<GoogleServiceState[]> {
  const scopes = config.google_gmail_scopes?.length ? config.google_gmail_scopes : undefined;
  try {
    await connectViaServer({
      slug: "google-gmail",
      getStatus: () => api.getGoogleStatus("google-gmail"),
    });
  } catch (err) {
    if (!(err instanceof ServerOAuthUnavailable)) throw err;
    // Server cannot run the flow: fall back to the ~1h browser token.
    await api.connectGoogle(await requestGoogleAccessToken(clientId, scopes));
  }
  const slug = { gmail: "google-gmail", gcalendar: "google-calendar", gdrive: "google-drive" };
  const services = googleServices(config).filter((s) => selected.includes(s.mcp));
  const statuses = await Promise.all(
    services.map((s) => api.getGoogleStatus(slug[s.mcp]).catch(() => null)),
  );
  return services.filter((_, i) => statuses[i] && !statuses[i]!.connected);
}

/** Renews a browser-only token once for all selected services. */
export async function refreshGoogleIfNeeded(
  clientId: string,
  config: AppConfig,
  selected: string[],
): Promise<GoogleDriveStatus | null> {
  const stale = googleServices(config).some(
    (s) => selected.includes(s.mcp) && s.connected && !s.refreshable && !s.fresh,
  );
  if (!stale) return null;
  const scopes = config.google_gmail_scopes?.length ? config.google_gmail_scopes : undefined;
  // Near/expired: silent refresh when possible, otherwise consent.
  try {
    return await api.connectGoogle(await requestGoogleAccessToken(clientId, scopes, ""));
  } catch {
    return await api.connectGoogle(await requestGoogleAccessToken(clientId, scopes, "consent"));
  }
}

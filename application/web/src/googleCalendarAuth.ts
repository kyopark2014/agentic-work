import { api, type GoogleDriveStatus } from "./api";
import { loadGsiScript } from "./googleDriveAuth";
import { connectViaServer, ServerOAuthUnavailable } from "./googleServerOAuth";

export const DEFAULT_CALENDAR_SCOPES = [
  "https://www.googleapis.com/auth/calendar.calendarlist.readonly",
  "https://www.googleapis.com/auth/calendar.events.freebusy",
  "https://www.googleapis.com/auth/calendar.events.readonly",
  "https://www.googleapis.com/auth/calendar.events",
];

export async function requestGoogleCalendarAccessToken(
  clientId: string,
  scopes: string[] = DEFAULT_CALENDAR_SCOPES,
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
      scope: scopes.join(" "),
      callback: (response) => {
        if (response?.error) {
          reject(
            new Error(response.error_description || response.error || "Calendar 권한 요청 실패"),
          );
          return;
        }
        const token = response?.access_token?.trim();
        if (!token) {
          reject(new Error("Calendar 액세스 토큰을 받지 못했습니다."));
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
        reject(new Error(err?.message || err?.type || "Calendar 권한 요청 오류"));
      },
    });
    client.requestAccessToken({ prompt });
  });
}

export async function connectGoogleCalendar(
  clientId: string,
  scopes?: string[],
): Promise<GoogleDriveStatus> {
  try {
    return await connectViaServer({
      slug: "google-calendar",
      getStatus: () => api.getGoogleCalendarStatus(),
    });
  } catch (err) {
    if (!(err instanceof ServerOAuthUnavailable)) throw err;
  }
  // Server cannot run the flow: fall back to the ~1h browser token.
  const token = await requestGoogleCalendarAccessToken(clientId, scopes);
  return api.connectGoogleCalendar(token);
}

export async function refreshGoogleCalendarIfNeeded(
  clientId: string,
  options: {
    connected?: boolean;
    fresh?: boolean;
    refreshable?: boolean;
    scopes?: string[];
  } = {},
): Promise<GoogleDriveStatus | null> {
  const { connected, fresh, refreshable, scopes } = options;
  if (!connected) return null;
  // The server renews a refreshable token itself; nothing to do in the browser.
  if (refreshable) return null;
  if (fresh) {
    try {
      return await api.getGoogleCalendarStatus();
    } catch {
      return null;
    }
  }
  // Near/expired: silent refresh when possible, otherwise consent.
  try {
    const token = await requestGoogleCalendarAccessToken(clientId, scopes, "");
    return await api.connectGoogleCalendar(token);
  } catch {
    const token = await requestGoogleCalendarAccessToken(clientId, scopes, "consent");
    return await api.connectGoogleCalendar(token);
  }
}

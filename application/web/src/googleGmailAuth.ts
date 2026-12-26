import { api, type GoogleDriveStatus } from "./api";
import { loadGsiScript } from "./googleDriveAuth";

export const DEFAULT_GMAIL_SCOPES = [
  "https://www.googleapis.com/auth/gmail.readonly",
  "https://www.googleapis.com/auth/gmail.compose",
  "https://www.googleapis.com/auth/gmail.modify",
];

export async function requestGoogleGmailAccessToken(
  clientId: string,
  scopes: string[] = DEFAULT_GMAIL_SCOPES,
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
            new Error(response.error_description || response.error || "Gmail 권한 요청 실패"),
          );
          return;
        }
        const token = response?.access_token?.trim();
        if (!token) {
          reject(new Error("Gmail 액세스 토큰을 받지 못했습니다."));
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
        reject(new Error(err?.message || err?.type || "Gmail 권한 요청 오류"));
      },
    });
    client.requestAccessToken({ prompt });
  });
}

/**
 * Server-side OAuth: the server runs the authorization-code flow and stores a refresh
 * token, so the connection renews itself. The popup is opened synchronously (popup
 * blockers) and navigated once the consent URL is known; the callback page posts
 * {type:"google-gmail-oauth"} back. Rejects with `ServerOAuthUnavailable` when the
 * server has no client secret, so the caller can fall back to the browser token.
 */
export class ServerOAuthUnavailable extends Error {}

async function connectViaServer(): Promise<GoogleDriveStatus> {
  const popup = window.open("about:blank", "google-gmail-oauth", "width=520,height=720");
  if (!popup) throw new Error("팝업이 차단되었습니다. 팝업을 허용해 주세요.");
  let url: string;
  try {
    ({ url } = await api.getGoogleGmailAuthorizeUrl());
  } catch (err) {
    popup.close();
    if (err instanceof Error && /서버 OAuth|503/.test(err.message)) {
      throw new ServerOAuthUnavailable(err.message);
    }
    throw err;
  }
  popup.location.href = url;

  await new Promise<void>((resolve, reject) => {
    let settled = false;
    const finish = (fn: () => void) => {
      if (settled) return;
      settled = true;
      window.removeEventListener("message", onMessage);
      window.clearInterval(timer);
      fn();
    };
    const onMessage = (event: MessageEvent) => {
      if (event.origin !== window.location.origin) return;
      const data = event.data as { type?: string; ok?: boolean; message?: string };
      if (data?.type !== "google-gmail-oauth") return;
      finish(() => (data.ok ? resolve() : reject(new Error(data.message || "연결 실패"))));
    };
    window.addEventListener("message", onMessage);
    const timer = window.setInterval(() => {
      if (popup.closed) finish(() => reject(new Error("연결 창이 닫혔습니다.")));
    }, 500);
  });
  return api.getGoogleGmailStatus();
}

export async function connectGoogleGmail(
  clientId: string,
  scopes?: string[],
): Promise<GoogleDriveStatus> {
  try {
    return await connectViaServer();
  } catch (err) {
    if (!(err instanceof ServerOAuthUnavailable)) throw err;
  }
  // Server cannot run the flow: fall back to the ~1h browser token.
  const token = await requestGoogleGmailAccessToken(clientId, scopes);
  return api.connectGoogleGmail(token);
}

export async function refreshGoogleGmailIfNeeded(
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
      return await api.getGoogleGmailStatus();
    } catch {
      return null;
    }
  }
  // Near/expired: silent refresh when possible, otherwise consent.
  try {
    const token = await requestGoogleGmailAccessToken(clientId, scopes, "");
    return await api.connectGoogleGmail(token);
  } catch {
    const token = await requestGoogleGmailAccessToken(clientId, scopes, "consent");
    return await api.connectGoogleGmail(token);
  }
}

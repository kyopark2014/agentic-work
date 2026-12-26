import { api, type GoogleDriveStatus } from "./api";
import { loadGsiScript } from "./googleDriveAuth";
import { connectViaServer, ServerOAuthUnavailable } from "./googleServerOAuth";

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

export async function connectGoogleGmail(
  clientId: string,
  scopes?: string[],
): Promise<GoogleDriveStatus> {
  try {
    return await connectViaServer({
      slug: "google-gmail",
      getStatus: () => api.getGoogleGmailStatus(),
    });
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

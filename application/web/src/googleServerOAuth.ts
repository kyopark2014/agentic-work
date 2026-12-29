import { api, type GoogleDriveStatus } from "./api";

/**
 * Server-side Google OAuth shared by Gmail, Calendar and Drive.
 *
 * The server runs the authorization-code flow and stores a refresh token, so the
 * connection renews itself. The popup is opened synchronously (popup blockers) and
 * navigated once the consent URL is known; the callback page posts
 * {type:"<slug>-oauth"} back. Rejects with `ServerOAuthUnavailable` when the server
 * cannot run the flow (no client secret), so the caller can fall back to the ~1h
 * browser token.
 */
export class ServerOAuthUnavailable extends Error {}

export interface GoogleServerOAuthConfig {
  /** Route/message slug, e.g. "google-gmail" -> /api/session/google-gmail/... */
  slug: string;
  /** Reads the connection status once the popup reports success. */
  getStatus: () => Promise<GoogleDriveStatus>;
}

export async function connectViaServer(
  cfg: GoogleServerOAuthConfig,
): Promise<GoogleDriveStatus> {
  const popup = window.open("about:blank", `${cfg.slug}-oauth`, "width=520,height=720");
  if (!popup) throw new Error("팝업이 차단되었습니다. 팝업을 허용해 주세요.");
  let url: string;
  try {
    ({ url } = await api.getGoogleAuthorizeUrl(cfg.slug));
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
      if (data?.type !== `${cfg.slug}-oauth`) return;
      finish(() => (data.ok ? resolve() : reject(new Error(data.message || "연결 실패"))));
    };
    window.addEventListener("message", onMessage);
    const timer = window.setInterval(() => {
      if (popup.closed) finish(() => reject(new Error("연결 창이 닫혔습니다.")));
    }, 500);
  });
  return cfg.getStatus();
}

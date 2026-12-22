import type { AppConfig } from "./types";

const TOKEN_KEY = "biddesk.tokens.v1";
const PKCE_KEY = "biddesk.pkce.v1";

interface TokenSet {
  idToken: string;
  accessToken: string;
  refreshToken?: string;
  expiresAt: number;
}

let config: AppConfig | null = null;
let refreshInFlight: Promise<TokenSet | null> | null = null;

export class AuthError extends Error {}

export function configureAuth(next: AppConfig): void {
  config = next;
}

export function authConfig(): AppConfig {
  if (!config) throw new AuthError("Auth is not configured");
  return config;
}

function readTokens(): TokenSet | null {
  try {
    const raw = sessionStorage.getItem(TOKEN_KEY);
    if (!raw) return null;
    const value = JSON.parse(raw) as TokenSet;
    return value && value.idToken && value.accessToken ? value : null;
  } catch {
    return null;
  }
}

function writeTokens(tokens: TokenSet | null): void {
  if (!tokens) sessionStorage.removeItem(TOKEN_KEY);
  else sessionStorage.setItem(TOKEN_KEY, JSON.stringify(tokens));
}

function randomUrlSafe(bytes = 48): string {
  const data = new Uint8Array(bytes);
  crypto.getRandomValues(data);
  return toBase64Url(data);
}

function toBase64Url(bytes: Uint8Array): string {
  let binary = "";
  bytes.forEach((b) => {
    binary += String.fromCharCode(b);
  });
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
}

async function sha256Challenge(verifier: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  return toBase64Url(new Uint8Array(digest));
}

function redirectUri(): string {
  return window.location.origin + "/";
}

function tokenUrl(path: string): string {
  const base = (config?.hostedDomain || "").replace(/\/$/, "");
  return `${base}${path}`;
}

async function postToken(body: URLSearchParams): Promise<any> {
  const response = await fetch(tokenUrl("/oauth2/token"), {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: body.toString(),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new AuthError(data.error_description || data.error || "Sign-in token request failed");
  }
  return data;
}

function toTokenSet(data: any, previousRefresh?: string): TokenSet {
  const expiresIn = Number(data.expires_in || 3600);
  return {
    idToken: String(data.id_token || ""),
    accessToken: String(data.access_token || ""),
    refreshToken: data.refresh_token || previousRefresh,
    expiresAt: Date.now() + expiresIn * 1000,
  };
}

export async function completeLoginIfNeeded(): Promise<void> {
  const cfg = authConfig();
  if (cfg.authMode !== "cognito") return;
  const params = new URLSearchParams(window.location.search);
  const error = params.get("error");
  if (error) {
    window.history.replaceState({}, document.title, window.location.pathname);
    throw new AuthError(params.get("error_description") || "Sign-in was cancelled or failed");
  }
  const code = params.get("code");
  if (!code) return;
  const raw = sessionStorage.getItem(PKCE_KEY);
  sessionStorage.removeItem(PKCE_KEY);
  if (!raw) throw new AuthError("Sign-in session expired. Please sign in again.");
  let saved: { verifier: string; state: string };
  try {
    saved = JSON.parse(raw);
  } catch {
    throw new AuthError("Sign-in session was invalid. Please try again.");
  }
  if (saved.state !== params.get("state")) {
    throw new AuthError("Sign-in state did not match. Please try again.");
  }
  const data = await postToken(
    new URLSearchParams({
      grant_type: "authorization_code",
      client_id: cfg.clientId || "",
      code,
      redirect_uri: redirectUri(),
      code_verifier: saved.verifier,
    }),
  );
  const tokens = toTokenSet(data);
  if (!tokens.idToken || !tokens.accessToken) throw new AuthError("Sign-in response was incomplete");
  writeTokens(tokens);
  window.history.replaceState({}, document.title, window.location.pathname);
}

export async function startLogin(): Promise<void> {
  const cfg = authConfig();
  if (cfg.authMode !== "cognito") return;
  const verifier = randomUrlSafe(48);
  const state = randomUrlSafe(16);
  sessionStorage.setItem(PKCE_KEY, JSON.stringify({ verifier, state }));
  const challenge = await sha256Challenge(verifier);
  const params = new URLSearchParams({
    response_type: "code",
    client_id: cfg.clientId || "",
    redirect_uri: redirectUri(),
    scope: "openid email profile",
    state,
    code_challenge: challenge,
    code_challenge_method: "S256",
  });
  window.location.assign(`${tokenUrl("/oauth2/authorize")}?${params.toString()}`);
}

async function refreshTokens(): Promise<TokenSet | null> {
  if (refreshInFlight) return refreshInFlight;
  const cfg = config;
  if (!cfg || cfg.authMode !== "cognito") return null;
  const current = readTokens();
  if (!current?.refreshToken) return null;
  refreshInFlight = (async () => {
    try {
      const data = await postToken(
        new URLSearchParams({
          grant_type: "refresh_token",
          client_id: cfg.clientId || "",
          refresh_token: current.refreshToken as string,
        }),
      );
      const next = toTokenSet(data, current.refreshToken);
      if (!next.idToken || !next.accessToken) throw new AuthError("Refresh response was incomplete");
      writeTokens(next);
      return next;
    } catch {
      writeTokens(null);
      return null;
    } finally {
      refreshInFlight = null;
    }
  })();
  return refreshInFlight;
}

export async function getAuthHeader(kind: "api" | "stream", forceRefresh = false): Promise<Record<string, string>> {
  const cfg = config;
  if (!cfg || cfg.authMode === "local") return {};
  let tokens = forceRefresh ? null : readTokens();
  if (!tokens || tokens.expiresAt - 45_000 < Date.now()) {
    tokens = await refreshTokens();
  }
  if (!tokens) throw new AuthError("Your session has expired. Please sign in again.");
  const token = kind === "stream" ? tokens.accessToken : tokens.idToken;
  return { Authorization: `Bearer ${token}` };
}

export async function refreshAuthHeaderIfPossible(kind: "api" | "stream"): Promise<boolean> {
  const cfg = config;
  if (!cfg) return false;
  if (cfg.authMode === "local") return true;
  try {
    await getAuthHeader(kind, true);
    return true;
  } catch {
    return false;
  }
}

export async function hasSession(): Promise<boolean> {
  const cfg = config;
  if (!cfg) return false;
  if (cfg.authMode === "local") return true;
  const tokens = readTokens();
  if (tokens && tokens.expiresAt - 45_000 > Date.now()) return true;
  return Boolean(await refreshTokens());
}

export function signOut(): void {
  writeTokens(null);
  sessionStorage.removeItem(PKCE_KEY);
  const cfg = config;
  if (!cfg || cfg.authMode === "local") return;
  const params = new URLSearchParams({
    client_id: cfg.clientId || "",
    logout_uri: redirectUri(),
  });
  window.location.assign(`${tokenUrl("/logout")}?${params.toString()}`);
}

import { Log, User, UserManager, WebStorageStateStore } from 'oidc-client-ts';

const userPoolId = import.meta.env.VITE_USER_POOL_ID;
const region = import.meta.env.VITE_AWS_REGION;
const clientId = import.meta.env.VITE_USER_POOL_CLIENT_ID;

if (!userPoolId || !region || !clientId) {
  throw new Error(
    'Missing Cognito env (VITE_USER_POOL_ID / VITE_AWS_REGION / VITE_USER_POOL_CLIENT_ID). Run `make setup-frontend` after deploying EmailMarketingInfra.',
  );
}

if (import.meta.env.DEV) Log.setLevel(Log.WARN);

// Cognito serves the OIDC discovery doc at the *issuer URL*
// (cognito-idp.<region>.amazonaws.com/<userPoolId>), and the discovery doc
// then points authorization_endpoint / token_endpoint at the separate Hosted
// UI domain. The Hosted UI domain itself does NOT host the discovery doc.
const issuerUrl = `https://cognito-idp.${region}.amazonaws.com/${userPoolId}`;

export const userManager = new UserManager({
  authority: issuerUrl,
  client_id: clientId,
  redirect_uri: `${window.location.origin}/callback`,
  post_logout_redirect_uri: window.location.origin,
  response_type: 'code',
  scope: 'openid email profile',
  userStore: new WebStorageStateStore({ store: window.localStorage }),
  automaticSilentRenew: true,
  // Trigger silent renew 2 min before expiry instead of the default 60s.
  // AgentCore Runtime rejects tokens with <60s of remaining validity, so a
  // 60s renewal window leaves no margin for a request that starts late and
  // a refresh that finishes early.
  accessTokenExpiringNotificationTimeInSeconds: 120,
});

let _accessToken: string | null = null;
let _accessTokenExpiresAt = 0; // epoch seconds; 0 = no token
export function getAccessTokenSync(): string | null {
  return _accessToken;
}
export function getAccessTokenExpiresAt(): number {
  return _accessTokenExpiresAt;
}

function syncToken(user: User | null) {
  if (user && !user.expired) {
    _accessToken = user.access_token;
    _accessTokenExpiresAt = user.expires_at ?? 0;
  } else {
    _accessToken = null;
    _accessTokenExpiresAt = 0;
  }
}

userManager.events.addUserLoaded(syncToken);
userManager.events.addUserUnloaded(() => syncToken(null));
userManager.events.addAccessTokenExpired(() => syncToken(null));

// Single in-flight silent-renew promise so concurrent requests share one
// refresh round-trip instead of stampeding the token endpoint.
let _silentRenew: Promise<User | null> | null = null;
export function refreshAccessToken(): Promise<User | null> {
  if (_silentRenew) return _silentRenew;
  _silentRenew = userManager.signinSilent().finally(() => {
    _silentRenew = null;
  });
  return _silentRenew;
}

// Single in-flight bootstrap promise. React StrictMode double-mounts
// <AuthGate> in dev, so the second call would race the first and POST
// the one-time auth code to /oauth2/token a second time — Cognito
// rightly rejects it with 400 (codes are single-use). Sharing the
// promise means the second caller awaits the first's result.
let inFlight: Promise<User | null> | null = null;

export async function bootstrapAuth(): Promise<User | null> {
  if (inFlight) return inFlight;
  inFlight = (async () => {
    try {
      const url = new URL(window.location.href);
      if (url.pathname === '/callback' && url.searchParams.has('code')) {
        const user = await userManager.signinRedirectCallback();
        syncToken(user);
        window.history.replaceState({}, '', '/');
        return user;
      }
      const existing = await userManager.getUser();
      if (existing && !existing.expired) {
        syncToken(existing);
        return existing;
      }
      await userManager.signinRedirect();
      return null;
    } finally {
      // Clear so token-expiry / signout flows can re-bootstrap later.
      inFlight = null;
    }
  })();
  return inFlight;
}

export async function signOut(): Promise<void> {
  syncToken(null);
  await userManager.signoutRedirect();
}

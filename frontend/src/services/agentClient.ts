import { HttpAgent } from '@ag-ui/client';
import type { RunAgentInput } from '@ag-ui/client';
import {
  getAccessTokenExpiresAt,
  getAccessTokenSync,
  refreshAccessToken,
} from './auth';
import { getOrCreateSessionId } from '../agui/sessionStore';

const agentRuntimeUrl = import.meta.env.VITE_AGENT_RUNTIME_URL;
if (!agentRuntimeUrl) {
  throw new Error(
    'Missing VITE_AGENT_RUNTIME_URL. Run `make setup-frontend` after deploying EmailMarketingInfra.',
  );
}

// AgentCore Runtime rejects access tokens with <60s of remaining validity
// ("Ineffectual token, will expire within the next minute"). We pre-flight
// a silent renew when the token has <90s left so the request goes out with
// a fresh one. Background tabs / throttled timers can miss the periodic
// `automaticSilentRenew`, so we treat this as the authoritative refresh
// gate before each agent run.
const TOKEN_REFRESH_BEFORE_EXPIRY_S = 90;

class AgentCoreHttpAgent extends HttpAgent {
  // runAgent is the async entry point copilotkit calls. We refresh here
  // (await-able) so requestInit can stay sync per HttpAgent's contract.
  // Any concurrent runs share one in-flight refresh via refreshAccessToken.
  async runAgent(
    ...args: Parameters<HttpAgent['runAgent']>
  ): ReturnType<HttpAgent['runAgent']> {
    const expiresAt = getAccessTokenExpiresAt();
    const nowS = Math.floor(Date.now() / 1000);
    if (expiresAt && expiresAt - nowS < TOKEN_REFRESH_BEFORE_EXPIRY_S) {
      try {
        await refreshAccessToken();
      } catch (err) {
        // If silent renew fails (network blip, refresh token revoked),
        // fall through with the existing token — AgentCore will reject
        // it and the user will see a clean 401. Better than swallowing.
        console.warn('[auth] silent token renew failed before agent run', err);
      }
    }
    return super.runAgent(...args);
  }

  // HttpAgent stores headers as a static Record<string,string>. AgentCore
  // requires a fresh Bearer token per call (token refresh fires from
  // oidc-client-ts), so we override requestInit to read the latest token
  // synchronously and stamp it on every request.
  protected requestInit(input: RunAgentInput): RequestInit {
    const base = super.requestInit(input);
    const token = getAccessTokenSync();
    if (!token) {
      throw new Error('Not signed in: no Cognito access token in store.');
    }
    return {
      ...base,
      headers: {
        ...(base.headers as Record<string, string> | undefined),
        Authorization: `Bearer ${token}`,
        'X-Amzn-Bedrock-AgentCore-Runtime-Session-Id': getOrCreateSessionId(),
      },
    };
  }
}

export function makeAgent(): HttpAgent {
  return new AgentCoreHttpAgent({
    url: agentRuntimeUrl,
    headers: {},
  });
}

// resetSessionId is now exposed via `agui/sessionStore.clearSession()`,
// which also wipes the persisted message log.

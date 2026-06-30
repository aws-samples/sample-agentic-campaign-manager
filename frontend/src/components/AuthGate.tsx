import { useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import type { User } from 'oidc-client-ts';
import { bootstrapAuth, signOut } from '../services/auth';
import { NewConversationButton } from '../agui/components/NewConversationButton';

interface AuthGateProps {
  children: ReactNode;
}

export function AuthGate({ children }: AuthGateProps) {
  const [user, setUser] = useState<User | null>(null);
  const [error, setError] = useState<Error | null>(null);

  useEffect(() => {
    bootstrapAuth()
      .then((u) => { if (u) setUser(u); })
      .catch((e) => setError(e instanceof Error ? e : new Error(String(e))));
  }, []);

  if (error) {
    return (
      <div style={{ padding: 24, fontFamily: 'system-ui' }}>
        <h2>Sign-in failed</h2>
        <pre style={{ whiteSpace: 'pre-wrap' }}>{error.message}</pre>
        <button onClick={() => location.assign('/')}>Retry</button>
      </div>
    );
  }

  if (!user) {
    return (
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', height: '100vh', fontFamily: 'system-ui' }}>
        Signing in…
      </div>
    );
  }

  const email = (user.profile?.email as string | undefined) ?? user.profile?.sub ?? 'signed in';

  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100vh' }}>
      <div style={{
        flexShrink: 0,
        display: 'flex',
        justifyContent: 'space-between',
        alignItems: 'center',
        padding: '6px 16px',
        background: '#232f3e',
        color: '#fff',
        fontSize: 13,
        fontFamily: 'system-ui',
      }}>
        <span style={{ fontWeight: 600 }}>Agentic Campaign Manager</span>
        <div style={{ display: 'flex', gap: 12, alignItems: 'center' }}>
          <NewConversationButton />
          <span>{email}</span>
          <button
            onClick={() => signOut()}
            style={{
              background: 'transparent',
              border: '1px solid rgba(255,255,255,0.3)',
              color: '#fff',
              padding: '3px 10px',
              borderRadius: 4,
              cursor: 'pointer',
              fontSize: 12,
            }}
          >
            Sign out
          </button>
        </div>
      </div>
      <div style={{ flex: 1, overflow: 'hidden' }}>{children}</div>
    </div>
  );
}

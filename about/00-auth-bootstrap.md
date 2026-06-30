# Auth & AG-UI session bootstrap

Foundation for every other flow. The browser obtains a Cognito JWT,
opens an SSE stream to AgentCore through the CloudFront API edge, and
AgentCore validates the JWT at its boundary. Every subsequent diagram
starts from "the orchestrator gets a turn" — i.e. assumes this has
already happened.

## Resources used

| Resource | Role |
|---|---|
| `SpaHostingConstruct` (S3 + CloudFront) | serves the React SPA bundle |
| `AuthConstruct` (Cognito User Pool + Hosted UI + PKCE client) | identity provider |
| `WafConstruct` (CLOUDFRONT-scoped Web ACL) | rate / IP / common-attack rules at the edge |
| `EdgeApiConstruct` (CloudFront API distribution) | terminates TLS, strips `Host`, forwards `Authorization` + session-id, no caching |
| `AgentCoreConstruct` (Bedrock AgentCore Runtime) | JWT authorizer wired to the Cognito issuer; runs the agent container |
| `GuardrailsConstruct` (Bedrock Guardrail) | attached to **every** Bedrock model call (annotation, not a request hop) |

## Flow — SPA load + sign-in

```mermaid
flowchart LR
    U(["Browser (React SPA)"])
    CFS["CloudFront<br/>(SPA distribution)"]
    Cog["Cognito Hosted UI<br/>(PKCE)"]

    U -- "GET / (SPA bundle)" --> CFS
    CFS -- "index.html + assets" --> U

    U -- "Authorize<br/>(PKCE, code_challenge)" --> Cog
    Cog -- "Redirect<br/>/callback?code=..." --> U
    U -- "POST /token<br/>(code + verifier)" --> Cog
    Cog -- "id_token + access_token (JWT)" --> U
```

## Flow — invocation through the API edge

```mermaid
flowchart LR
    U(["Browser (React SPA)"])
    CFA["CloudFront (API edge)<br/>strips Host,<br/>forwards Authorization +<br/>session-id, no caching"]
    W["AWS WAF<br/>(common rules + IP rep +<br/>2000/5min rate limit)"]
    AC["AgentCore Runtime<br/>customJwtAuthorizer"]
    Cog["Cognito issuer<br/>(JWKS)"]
    Orc["Orchestrator agent<br/>(per-session Strands Agent;<br/>state_context_builder injects<br/>SharedState)"]
    GR["Bedrock Guardrails<br/>(content filters + prompt-attack;<br/>model-attached, not a hop)"]

    U -- "POST /invocations (SSE)<br/>Authorization: Bearer JWT<br/>X-Amzn-Bedrock-AgentCore-Runtime-Session-Id" --> CFA
    CFA -- "Evaluate Web ACL" --> W
    W -- "BLOCK → 403" --> CFA
    W -- "ALLOW" --> CFA
    CFA -- "Forward request" --> AC
    AC -- "Validate JWT<br/>(JWKS lookup)" --> Cog
    Cog -- "claims" --> AC
    AC -- "build agent + dispatch turn" --> Orc
    Orc -. "every Bedrock model invoke<br/>passes through" .-> GR
```

## Notes

- **WAF runs at the edge, JWT at AgentCore.** WAF only enforces rate /
  IP / generic-attack rules — it has no view of identity. Authentication
  is enforced by AgentCore's `customJwtAuthorizer` against the Cognito
  issuer URL, *after* WAF.
- **Session id is end-to-end.** CloudFront forwards the AgentCore
  session-id header verbatim so the runtime can resume an existing
  thread across SSE reconnects.
- **Guardrails are not a separate hop.** `GUARDRAIL_ID` is injected as
  an env var into the AgentCore container; the Strands `BedrockModel`
  factory attaches it to every model call. There is no separate request
  path through Guardrails — it's a model-attached filter.
- **No caching on the API edge.** SSE is incompatible with CloudFront
  caching, so the API distribution disables it entirely; the SPA
  distribution caches normally.

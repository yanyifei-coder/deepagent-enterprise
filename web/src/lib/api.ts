export type Principal = {
  tenant_id: string;
  user_id: string;
  role: string;
};

export type Session = {
  id: string;
  title: string;
  created_at: string;
};

export type Approval = {
  id: string;
  session_id: string;
  command: string;
  kind: "command" | "tool";
  payload: { actions?: { name?: string; args?: Record<string, unknown> }[] };
};

export type Connector = {
  id: string;
  name: string;
  url?: string;
  auth_mode: string;
  enabled?: boolean;
  connected?: boolean;
  scopes?: string[];
  tool_allowlist?: string[];
  risk_tools?: string[];
};

export type Skill = {
  id: string;
  name: string;
  description?: string;
  status: string;
  version: number;
  visibility?: string;
  owner_user_id?: string | null;
};

export type AuditEntry = {
  tenant_id: string;
  user_id: string;
  session_id: string | null;
  event_type: string;
  payload: Record<string, unknown>;
  created_at: string;
};

export type ReplayMessage = {
  id: string;
  role: "user" | "assistant" | "tool" | "system";
  content: string;
  payload: Record<string, unknown>;
  created_at: string;
};

export type StreamEvent = {
  event: string;
  data: Record<string, unknown>;
};

const TOKEN_KEY = "harness.token";

export function getToken(): string | null {
  if (typeof window === "undefined") return null;
  return window.localStorage.getItem(TOKEN_KEY);
}

export function setToken(token: string): void {
  window.localStorage.setItem(TOKEN_KEY, token);
}

export function clearToken(): void {
  window.localStorage.removeItem(TOKEN_KEY);
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(getToken() ? { Authorization: `Bearer ${getToken()}` } : {}),
      ...init.headers,
    },
  });
  if (!response.ok) {
    throw new Error((await response.text()) || `请求失败：${response.status}`);
  }
  return (await response.json()) as T;
}

export const api = {
  authConfig: () => request<{ mode: string; sso_enabled: boolean }>("/api/auth/config"),
  completeOidc: (loginCode: string) =>
    request<{ token: string; principal: Principal }>("/api/auth/oidc/complete", {
      method: "POST",
      body: JSON.stringify({ login_code: loginCode }),
    }),
  login: (tenantId: string, userId: string, role: string) =>
    request<{ token: string; principal: Principal }>("/api/auth/dev-login", {
      method: "POST",
      body: JSON.stringify({ tenant_id: tenantId, user_id: userId, role }),
    }),
  me: () => request<Principal>("/api/me"),
  sessions: () => request<Session[]>("/api/sessions"),
  messages: (sessionId: string) => request<ReplayMessage[]>(`/api/sessions/${sessionId}/messages`),
  createSession: (title: string) =>
    request<{ id: string; title: string }>("/api/sessions", {
      method: "POST",
      body: JSON.stringify({ title }),
    }),
  approvals: () => request<Approval[]>("/api/approvals"),
  decide: (id: string, decision: "approve" | "reject") =>
    request<{ status: string; text: string; tool_outputs?: { name?: string; args?: Record<string, unknown>; output: string }[] }>(
      `/api/approvals/${id}/decide`,
      {
        method: "POST",
        body: JSON.stringify({ decision }),
      },
    ),
  myConnectors: () => request<Connector[]>("/api/mcp/connectors"),
  authorizeConnector: (id: string) =>
    request<{ authorize_url: string }>(`/api/mcp/connectors/${id}/authorize`, { method: "POST" }),
  disconnectConnector: (id: string) =>
    request<{ status: string }>(`/api/mcp/connectors/${id}/disconnect`, { method: "POST" }),
  adminConnectors: () => request<Connector[]>("/api/admin/mcp/connectors"),
  createConnector: (body: Omit<Connector, "id">) =>
    request<{ id: string; name: string }>("/api/admin/mcp/connectors", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  toggleConnector: (id: string, enabled: boolean) =>
    request<{ id: string; enabled: boolean }>(`/api/admin/mcp/connectors/${id}`, {
      method: "PATCH",
      body: JSON.stringify({ enabled }),
    }),
  skills: () => request<Skill[]>("/api/admin/skills"),
  mySkills: () => request<Skill[]>("/api/skills"),
  createSkill: (body: { name: string; description: string; files: Record<string, string>; visibility?: string }) =>
    request<{ id: string; status: string }>("/api/admin/skills", {
      method: "POST",
      body: JSON.stringify({ ...body, visibility: body.visibility ?? "shared" }),
    }),
  toggleSkill: (id: string, publish: boolean) =>
    request<{ id: string; status: string }>(
      `/api/admin/skills/${id}/${publish ? "publish" : "unpublish"}`,
      { method: "POST" },
    ),
  audit: () => request<AuditEntry[]>("/api/admin/audit?limit=100"),
};

export async function streamRun(
  sessionId: string,
  prompt: string,
  onEvent: (event: StreamEvent) => void,
  attachments?: { id: string; type: string; name: string }[],
): Promise<void> {
  const response = await fetch(`/api/sessions/${sessionId}/runs`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...(getToken() ? { Authorization: `Bearer ${getToken()}` } : {}),
    },
    body: JSON.stringify({
      prompt,
      ...(attachments?.length
        ? {
            attachments: attachments.map((a) => ({
              id: a.id, type: a.type, name: a.name,
            })),
          }
        : {}),
    }),
  });
  if (!response.ok || !response.body) {
    throw new Error((await response.text()) || `请求失败：${response.status}`);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const chunks = buffer.split("\n\n");
    buffer = chunks.pop() ?? "";
    for (const chunk of chunks) {
      let event = "message";
      let rawData = "";
      for (const line of chunk.split("\n")) {
        if (line.startsWith("event: ")) event = line.slice(7).trim();
        if (line.startsWith("data: ")) rawData += line.slice(6);
      }
      if (!rawData) continue;
      try {
        onEvent({ event, data: JSON.parse(rawData) as Record<string, unknown> });
      } catch {
        onEvent({ event, data: { text: rawData } });
      }
    }
  }
}

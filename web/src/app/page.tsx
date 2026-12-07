"use client";

import { useCallback, useEffect, useState } from "react";
import { MySkills } from "@/components/my-skills";
import { Workbench } from "@/components/workbench";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { api, clearToken, getToken, setToken, type Connector, type Principal } from "@/lib/api";

export default function Home() {
  const [principal, setPrincipal] = useState<Principal | null>(null);
  const [ready, setReady] = useState(false);
  const [authMode, setAuthMode] = useState<{ mode: string; sso_enabled: boolean } | null>(null);
  const [form, setForm] = useState({ tenant_id: "tenant-a", user_id: "alice", role: "member" });
  const [error, setError] = useState("");
  const [mcpNotice, setMcpNotice] = useState<string | null>(null);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const loginCode = params.get("login_code");
    // MCP OAuth 回调跳回：提示授权结果并清理 URL（Promise 微任务中触发，避免级联渲染）
    const mcpOauth = params.get("mcp_oauth");
    const urlCleanup = () => {
      if (params.toString()) {
        window.history.replaceState(null, "", `${window.location.pathname}?${params.toString()}`);
      } else {
        window.history.replaceState(null, "", window.location.pathname);
      }
    };
    if (mcpOauth) {
      void Promise.resolve().then(() => {
        setMcpNotice(
          mcpOauth === "connected"
            ? "MCP 连接器授权成功，工具已可在对话中使用。"
            : "MCP 连接器授权未完成，请重试。",
        );
        params.delete("mcp_oauth");
        params.delete("connector");
        urlCleanup();
      });
    } else {
      urlCleanup();
    }
    const boot = async () => {
      try {
        const config = await api.authConfig();
        setAuthMode(config);
        if (loginCode) {
          const result = await api.completeOidc(loginCode);
          setToken(result.token);
          setPrincipal(result.principal);
          window.history.replaceState(null, "", window.location.pathname);
          return;
        }
        if (getToken()) {
          setPrincipal(await api.me());
        }
      } catch (err) {
        clearToken();
        setError(String(err));
      } finally {
        setReady(true);
      }
    };
    void boot();
  }, []);

  const login = async () => {
    try {
      const result = await api.login(form.tenant_id, form.user_id, form.role);
      setToken(result.token);
      setPrincipal(result.principal);
      setError("");
    } catch (err) {
      setError(String(err));
    }
  };

  const ssoLogin = () => {
    window.location.href = "/api/auth/oidc/login";
  };

  if (!ready) return <main className="p-8 text-sm text-muted-foreground">加载中…</main>;

  if (!principal) {
    return (
      <main className="flex min-h-screen items-center justify-center bg-muted/30 p-6">
        <Card className="w-full max-w-md">
          <CardHeader>
            <CardTitle>登录 Agent Harness</CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            {authMode?.sso_enabled && (
              <Button className="w-full" onClick={ssoLogin}>
                企业 SSO 登录
              </Button>
            )}
            {authMode?.sso_enabled && authMode.mode === "oidc" && (
              <p className="text-xs text-muted-foreground">账号由企业管理员预先开通，未开通请联系管理员。</p>
            )}
            {authMode?.mode === "dev" && (
              <>
                <div className="space-y-1">
                  <Label htmlFor="tenant">租户 ID</Label>
                  <Input id="tenant" value={form.tenant_id}
                    onChange={(e) => setForm({ ...form, tenant_id: e.target.value })} />
                </div>
                <div className="space-y-1">
                  <Label htmlFor="user">用户 ID</Label>
                  <Input id="user" value={form.user_id}
                    onChange={(e) => setForm({ ...form, user_id: e.target.value })} />
                </div>
                <div className="space-y-1">
                  <Label htmlFor="role">角色</Label>
                  <select
                    id="role"
                    className="flex h-9 w-full rounded-md border border-input bg-transparent px-3 text-sm"
                    value={form.role}
                    onChange={(e) => setForm({ ...form, role: e.target.value })}
                  >
                    <option value="member">member</option>
                    <option value="tenant_admin">tenant_admin</option>
                    <option value="auditor">auditor</option>
                  </select>
                </div>
                <Button className="w-full" onClick={() => void login()}>登录</Button>
                <p className="text-xs text-muted-foreground">开发态登录；生产环境使用企业 SSO。</p>
              </>
            )}
            {error && <p className="text-sm text-destructive" role="alert">{error}</p>}
          </CardContent>
        </Card>
      </main>
    );
  }

  const isAdmin = ["tenant_admin", "platform_admin"].includes(principal.role);

  return (
    <main className="flex h-screen flex-col bg-background">
      <div className="mx-auto flex w-full max-w-[1600px] flex-1 flex-col overflow-hidden p-4 md:p-6">
        <header className="flex items-center justify-between gap-4 pb-4">
          <h1 className="text-lg font-semibold tracking-tight">Agent Harness</h1>
          <div className="flex items-center gap-3">
            {mcpNotice && (
              <span className="rounded-md bg-muted px-2.5 py-1 text-xs text-foreground" role="status">
                {mcpNotice}
                <button
                  type="button"
                  className="ms-2 text-muted-foreground hover:text-foreground"
                  aria-label="关闭提示"
                  onClick={() => setMcpNotice(null)}
                >
                  ✕
                </button>
              </span>
            )}
            <span className="text-sm text-muted-foreground">
              {principal.user_id}（{principal.role}）
            </span>
            <Button variant="outline" size="sm" className="cursor-pointer" onClick={() => {
              clearToken();
              setPrincipal(null);
            }}>退出</Button>
          </div>
        </header>

        <Tabs defaultValue="workbench" className="min-h-0 flex-1">
          <TabsList>
            <TabsTrigger value="workbench">工作台</TabsTrigger>
            <TabsTrigger value="skills">我的 Skills</TabsTrigger>
            <TabsTrigger value="connectors">MCP 连接</TabsTrigger>
            {isAdmin && (
              <a href="/dashboard" className="inline-flex items-center px-2 py-1 text-sm text-muted-foreground transition-colors hover:text-foreground">
                管理后台 ↗
              </a>
            )}
          </TabsList>
          <TabsContent value="workbench" className="mt-4 h-[calc(100%-3.5rem)]"><Workbench principal={principal} /></TabsContent>
          <TabsContent value="skills"><MySkills /></TabsContent>
          <TabsContent value="connectors"><MyConnectors isAdmin={isAdmin} /></TabsContent>
        </Tabs>
      </div>
    </main>
  );
}

/** 用户自己的 MCP 连接器：连接 / 撤销授权（普通 member 也可用） */
function MyConnectors({ isAdmin }: { isAdmin: boolean }) {
  const [mine, setMine] = useState<Connector[]>([]);
  const [error, setError] = useState("");

  // 挂载时拉取连接器列表；setState 在 Promise 回调中触发
  useEffect(() => {
    void Promise.resolve().then(async () => {
      try {
        setMine(await api.myConnectors());
        setError("");
      } catch (err) {
        setError(String(err));
      }
    });
  }, []);

  const refresh = useCallback(async () => {
    try {
      setMine(await api.myConnectors());
      setError("");
    } catch (err) {
      setError(String(err));
    }
  }, []);

  const authorize = (id: string) => {
    void Promise.resolve().then(async () => {
      try {
        const { authorize_url } = await api.authorizeConnector(id);
        window.location.href = authorize_url;
      } catch (err) {
        setError(String(err));
      }
    });
  };

  return (
    <div className="mx-auto max-w-3xl space-y-3 p-1">
      <p className="text-sm text-muted-foreground">
        连接企业注册的 MCP 服务器后，其工具会出现在你的对话中；高危工具执行前需要你审批。
        {isAdmin && " 连接器的注册与启停在管理后台维护。"}
      </p>
      {error && <p className="text-sm text-destructive" role="alert">{error}</p>}
      {mine.length === 0 && (
        <p className="rounded-lg border border-dashed p-6 text-center text-sm text-muted-foreground">
          暂无可用的 MCP 连接器。请联系管理员在管理后台注册。
        </p>
      )}
      <div className="grid gap-3 sm:grid-cols-2">
        {mine.map((connector) => (
          <Card key={connector.id}>
            <CardHeader className="pb-2">
              <CardTitle className="flex items-center justify-between text-base">
                {connector.name}
                <Badge variant={connector.connected ? "default" : "secondary"}>
                  {connector.connected ? "已连接" : "未连接"}
                </Badge>
              </CardTitle>
            </CardHeader>
            <CardContent className="space-y-3">
              <p className="truncate text-xs text-muted-foreground">{connector.url}</p>
              {connector.connected ? (
                <Button
                  size="sm"
                  variant="outline"
                  className="cursor-pointer"
                  onClick={() => void api.disconnectConnector(connector.id).then(refresh).catch((err) => setError(String(err)))}
                >
                  撤销授权
                </Button>
              ) : connector.auth_mode === "oauth" ? (
                <Button size="sm" className="cursor-pointer" onClick={() => void authorize(connector.id)}>
                  连接（OAuth 授权）
                </Button>
              ) : (
                <p className="text-xs text-muted-foreground">
                  无鉴权连接器由管理员管理，无需在此操作。
                </p>
              )}
            </CardContent>
          </Card>
        ))}
      </div>
    </div>
  );
}

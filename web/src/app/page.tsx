"use client";

import { useEffect, useState } from "react";
import { MySkills } from "@/components/my-skills";
import { Workbench } from "@/components/workbench";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { api, clearToken, getToken, setToken, type Principal } from "@/lib/api";

export default function Home() {
  const [principal, setPrincipal] = useState<Principal | null>(null);
  const [ready, setReady] = useState(false);
  const [authMode, setAuthMode] = useState<{ mode: string; sso_enabled: boolean } | null>(null);
  const [form, setForm] = useState({ tenant_id: "tenant-a", user_id: "alice", role: "member" });
  const [error, setError] = useState("");

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const loginCode = params.get("login_code");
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
            {isAdmin && (
              <a href="/dashboard" className="inline-flex items-center px-2 py-1 text-sm text-muted-foreground transition-colors hover:text-foreground">
                管理后台 ↗
              </a>
            )}
          </TabsList>
          <TabsContent value="workbench" className="mt-4 h-[calc(100%-3.5rem)]"><Workbench principal={principal} /></TabsContent>
          <TabsContent value="skills"><MySkills /></TabsContent>
        </Tabs>
      </div>
    </main>
  );
}

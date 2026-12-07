"use client";

import { useEffect, useState, type CSSProperties } from "react";
import { useRouter } from "next/navigation";
import { AppSidebar, type AdminSection } from "@/components/app-sidebar";
import { SiteHeader } from "@/components/site-header";
import {
  AuditPage,
  ConnectorsPage,
  MembersPage,
  SkillsPage,
} from "@/components/admin-pages";
import { ModelSettings } from "@/components/model-settings";
import { SidebarInset, SidebarProvider } from "@/components/ui/sidebar";
import { Button } from "@/components/ui/button";
import { api, clearToken, type Principal } from "@/lib/api";

const TITLES: Record<AdminSection, { title: string; subtitle: string }> = {
  connectors: { title: "MCP 连接器", subtitle: "注册远程 MCP 服务器，按用户 OAuth 委托，高危工具需审批" },
  skills: { title: "共享 Skills", subtitle: "共享库对全租户只读；个人 Skill 由成员在工作台自行维护" },
  model: { title: "模型配置", subtitle: "租户级模型与 API Key，加密存储，保存后新会话生效" },
  members: { title: "成员", subtitle: "成员开通与角色分配；未开通用户 OIDC 登录会被拒绝" },
  audit: { title: "审计日志", subtitle: "登录、会话、工具调用、审批、管理操作全量留痕" },
};

const VALID: AdminSection[] = ["connectors", "skills", "model", "members", "audit"];

export default function DashboardPage() {
  const router = useRouter();
  const [ready, setReady] = useState(false);
  const [principal, setPrincipal] = useState<Principal | null>(null);
  const [section, setSection] = useState<AdminSection>("connectors");

  // URL ?section=xxx 深链与前进后退支持
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const fromUrl = params.get("section") as AdminSection | null;
    if (fromUrl && VALID.includes(fromUrl)) setSection(fromUrl);
  }, []);

  const selectSection = (next: AdminSection) => {
    setSection(next);
    const url = new URL(window.location.href);
    url.searchParams.set("section", next);
    window.history.replaceState(null, "", url.toString());
  };

  useEffect(() => {
    const boot = async () => {
      const token = window.localStorage.getItem("harness.token");
      if (!token) {
        router.replace("/");
        return;
      }
      try {
        const me = await api.me();
        if (!["tenant_admin", "platform_admin"].includes(me.role)) {
          router.replace("/");
          return;
        }
        setPrincipal(me);
        setReady(true);
      } catch {
        clearToken();
        router.replace("/");
      }
    };
    void boot();
  }, [router]);

  if (!ready) {
    return <main className="flex min-h-screen items-center justify-center text-sm text-muted-foreground">加载中…</main>;
  }

  return (
    <SidebarProvider
      style={
        {
          "--sidebar-width": "calc(var(--spacing) * 72)",
          "--header-height": "calc(var(--spacing) * 12)",
        } as CSSProperties
      }
    >
      <AppSidebar active={section} onSectionSelect={selectSection} />
      <SidebarInset>
        <SiteHeader />
        <div className="flex flex-1 flex-col">
          <div className="@container/main flex flex-1 flex-col gap-2">
            <div className="flex flex-col gap-4 px-4 py-4 lg:px-6 md:py-6">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <h1 className="text-2xl font-semibold tracking-tight">
                    {TITLES[section].title}
                  </h1>
                  <p className="text-sm text-muted-foreground">{TITLES[section].subtitle}</p>
                </div>
                <div className="flex items-center gap-3">
                  <span className="text-sm text-muted-foreground">
                    {principal?.user_id}（{principal?.role}）
                  </span>
                  <Button variant="outline" size="sm" className="cursor-pointer"
                    onClick={() => router.push("/")}>
                    返回工作台
                  </Button>
                  <Button variant="outline" size="sm" className="cursor-pointer"
                    onClick={() => {
                      clearToken();
                      router.replace("/");
                    }}>
                    退出
                  </Button>
                </div>
              </div>
              {section === "connectors" && <ConnectorsPage />}
              {section === "skills" && <SkillsPage />}
              {section === "model" && <ModelSettings />}
              {section === "members" && <MembersPage />}
              {section === "audit" && <AuditPage />}
            </div>
          </div>
        </div>
      </SidebarInset>
    </SidebarProvider>
  );
}

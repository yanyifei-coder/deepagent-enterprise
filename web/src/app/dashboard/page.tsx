"use client";

import { useEffect, useState, type CSSProperties } from "react";
import { useRouter } from "next/navigation";
import { AppSidebar } from "@/components/app-sidebar";
import { SiteHeader } from "@/components/site-header";
import { AdminConsole } from "@/components/admin-console";
import { SidebarInset, SidebarProvider } from "@/components/ui/sidebar";
import { Button } from "@/components/ui/button";
import { api, clearToken, type Principal } from "@/lib/api";

export default function DashboardPage() {
  const router = useRouter();
  const [ready, setReady] = useState(false);
  const [principal, setPrincipal] = useState<Principal | null>(null);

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
          // 非管理员：无此路由权限，回工作台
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
      <AppSidebar variant="inset" />
      <SidebarInset>
        <SiteHeader />
        <div className="flex flex-1 flex-col">
          <div className="@container/main flex flex-1 flex-col gap-2">
            <div className="flex flex-col gap-4 py-4 px-4 lg:px-6 md:py-6">
              <div className="flex items-center justify-between">
                <h1 className="text-2xl font-semibold tracking-tight">管理后台</h1>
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
              <AdminConsole />
            </div>
          </div>
        </div>
      </SidebarInset>
    </SidebarProvider>
  );
}

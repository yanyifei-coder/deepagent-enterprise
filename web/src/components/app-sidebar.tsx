"use client"

import * as React from "react"

import {
  Sidebar,
  SidebarContent,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
} from "@/components/ui/sidebar"
import {
  DatabaseIcon,
  FileCodeIcon,
  KeyRoundIcon,
  ScrollTextIcon,
  UsersIcon,
  MessageSquareIcon,
} from "lucide-react"

const data = {
  navMain: [
    { title: "MCP 连接器", url: "#connectors", icon: <DatabaseIcon /> },
    { title: "共享 Skills", url: "#skills", icon: <FileCodeIcon /> },
    { title: "模型配置", url: "#model", icon: <KeyRoundIcon /> },
    { title: "成员", url: "#members", icon: <UsersIcon /> },
    { title: "审计日志", url: "#audit", icon: <ScrollTextIcon /> },
  ],
}

export function AppSidebar({ ...props }: React.ComponentProps<typeof Sidebar>) {
  const scrollTo = (url: string) => {
    const id = url.replace("#", "")
    document.getElementById(id)?.scrollIntoView({ behavior: "smooth" })
  }

  return (
    <Sidebar collapsible="offcanvas" {...props}>
      <SidebarHeader>
        <SidebarMenu>
          <SidebarMenuItem>
            <SidebarMenuButton size="lg" render={<a href="/" />}>
              <div className="bg-primary text-primary-foreground flex size-8 items-center justify-center rounded-md">
                <MessageSquareIcon className="size-4" />
              </div>
              <div className="flex flex-col gap-0.5 leading-none">
                <span className="font-semibold">Agent Harness</span>
                <span className="text-xs">管理控制台</span>
              </div>
            </SidebarMenuButton>
          </SidebarMenuItem>
        </SidebarMenu>
      </SidebarHeader>
      <SidebarContent>
        <SidebarMenu>
          <SidebarMenuItem>
            <SidebarMenuButton render={<a href="/" />}>
              <MessageSquareIcon />
              <span>返回工作台</span>
            </SidebarMenuButton>
          </SidebarMenuItem>
        </SidebarMenu>
        <SidebarMenu>
          {data.navMain.map((item) => (
            <SidebarMenuItem key={item.title}>
              <SidebarMenuButton
                tooltip={item.title}
                render={
                  <button type="button" className="w-full cursor-pointer" onClick={() => scrollTo(item.url)} />
                }
              >
                {item.icon}
                <span>{item.title}</span>
              </SidebarMenuButton>
            </SidebarMenuItem>
          ))}
        </SidebarMenu>
      </SidebarContent>
    </Sidebar>
  )
}

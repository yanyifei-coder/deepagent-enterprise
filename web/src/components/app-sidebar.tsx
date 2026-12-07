"use client"

import * as React from "react"

import {
  Sidebar,
  SidebarContent,
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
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

export type AdminSection =
  | "connectors"
  | "skills"
  | "model"
  | "members"
  | "audit"

const sections: { key: AdminSection; title: string; icon: React.ReactNode }[] = [
  { key: "connectors", title: "MCP 连接器", icon: <DatabaseIcon /> },
  { key: "skills", title: "共享 Skills", icon: <FileCodeIcon /> },
  { key: "model", title: "模型配置", icon: <KeyRoundIcon /> },
  { key: "members", title: "成员", icon: <UsersIcon /> },
  { key: "audit", title: "审计日志", icon: <ScrollTextIcon /> },
]

export function AppSidebar({
  active,
  onSectionSelect,
  ...props
}: React.ComponentProps<typeof Sidebar> & {
  active: AdminSection
  onSectionSelect: (section: AdminSection) => void
}) {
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
        <SidebarGroup>
          <SidebarGroupContent>
            <SidebarMenu>
              <SidebarMenuItem>
                <SidebarMenuButton render={<a href="/" />}>
                  <MessageSquareIcon />
                  <span>返回工作台</span>
                </SidebarMenuButton>
              </SidebarMenuItem>
            </SidebarMenu>
          </SidebarGroupContent>
        </SidebarGroup>
        <SidebarGroup>
          <SidebarGroupLabel>后台功能</SidebarGroupLabel>
          <SidebarGroupContent>
            <SidebarMenu>
              {sections.map((item) => (
                <SidebarMenuItem key={item.key}>
                  <SidebarMenuButton
                    isActive={active === item.key}
                    tooltip={item.title}
                    onClick={() => onSectionSelect(item.key)}
                    className="cursor-pointer"
                  >
                    {item.icon}
                    <span>{item.title}</span>
                  </SidebarMenuButton>
                </SidebarMenuItem>
              ))}
            </SidebarMenu>
          </SidebarGroupContent>
        </SidebarGroup>
      </SidebarContent>
    </Sidebar>
  )
}

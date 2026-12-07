"use client";

import { useCallback, useEffect, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { api, type AuditEntry, type Connector, type Skill } from "@/lib/api";
import { ModelSettings } from "@/components/model-settings";

type Member = { user_id: string; role: string; created_at: string };

export function AdminConsole() {
  const [connectors, setConnectors] = useState<Connector[]>([]);
  const [mine, setMine] = useState<Connector[]>([]);
  const [skills, setSkills] = useState<Skill[]>([]);
  const [audit, setAudit] = useState<AuditEntry[]>([]);
  const [members, setMembers] = useState<Member[]>([]);
  const [error, setError] = useState("");
  const [connectorForm, setConnectorForm] = useState({
    name: "", url: "", auth_mode: "oauth", scopes: "", tool_allowlist: "", risk_tools: "",
  });
  const [skillForm, setSkillForm] = useState({ name: "", description: "", skillMd: "" });
  const [memberForm, setMemberForm] = useState({ user_id: "", role: "member" });

  const refresh = useCallback(async () => {
    try {
      const [all, my, skillList, auditList, memberList] = await Promise.all([
        api.adminConnectors(), api.myConnectors(), api.skills(), api.audit(),
        fetch("/api/admin/members", {
          headers: { Authorization: `Bearer ${window.localStorage.getItem("harness.token")}` },
        }).then((response) => response.json() as Promise<Member[]>),
      ]);
      setConnectors(all);
      setMine(my);
      setSkills(skillList);
      setAudit(auditList);
      setMembers(memberList);
      setError("");
    } catch (err) {
      setError(String(err));
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const createConnector = async () => {
    try {
      await api.createConnector({
        name: connectorForm.name,
        url: connectorForm.url,
        auth_mode: connectorForm.auth_mode,
        scopes: connectorForm.scopes.split(",").map((s) => s.trim()).filter(Boolean),
        tool_allowlist: connectorForm.tool_allowlist.split(",").map((s) => s.trim()).filter(Boolean),
        risk_tools: connectorForm.risk_tools.split(",").map((s) => s.trim()).filter(Boolean),
      });
      setConnectorForm({ name: "", url: "", auth_mode: "oauth", scopes: "", tool_allowlist: "", risk_tools: "" });
      await refresh();
    } catch (err) {
      setError(String(err));
    }
  };

  const authorize = async (id: string) => {
    try {
      const { authorize_url } = await api.authorizeConnector(id);
      window.open(authorize_url, "_blank", "noopener,noreferrer");
      await refresh();
    } catch (err) {
      setError(String(err));
    }
  };

  const createSkill = async () => {
    try {
      await api.createSkill({
        name: skillForm.name,
        description: skillForm.description,
        files: { "SKILL.md": skillForm.skillMd },
      });
      setSkillForm({ name: "", description: "", skillMd: "" });
      await refresh();
    } catch (err) {
      setError(String(err));
    }
  };

  const addMember = async () => {
    try {
      const response = await fetch("/api/admin/members", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${window.localStorage.getItem("harness.token")}`,
        },
        body: JSON.stringify(memberForm),
      });
      if (!response.ok) throw new Error(await response.text());
      setMemberForm({ user_id: "", role: "member" });
      await refresh();
    } catch (err) {
      setError(String(err));
    }
  };

  return (
    <Card>
      <CardHeader className="py-4">
        <CardTitle>管理后台</CardTitle>
        {error && <p className="text-sm text-destructive" role="alert">{error}</p>}
      </CardHeader>
      <CardContent>
        <Tabs defaultValue="connectors">
          <TabsList className="flex flex-wrap">
            <TabsTrigger value="connectors">MCP 连接器</TabsTrigger>
            <TabsTrigger value="skills">Skills</TabsTrigger>
            <TabsTrigger value="model">模型配置</TabsTrigger>
            <TabsTrigger value="members">成员</TabsTrigger>
            <TabsTrigger value="audit">审计</TabsTrigger>
          </TabsList>

          <TabsContent value="connectors" className="space-y-4">
            <Dialog>
              <DialogTrigger render={<Button>注册连接器</Button>} />
              <DialogContent aria-describedby={undefined}>
                <DialogHeader><DialogTitle>注册远程 MCP 服务器</DialogTitle></DialogHeader>
                <div className="space-y-3">
                  <div className="space-y-1">
                    <Label htmlFor="connector-name">名称</Label>
                    <Input id="connector-name" value={connectorForm.name}
                      onChange={(e) => setConnectorForm({ ...connectorForm, name: e.target.value })} />
                  </div>
                  <div className="space-y-1">
                    <Label htmlFor="connector-url">Streamable HTTP 地址</Label>
                    <Input id="connector-url" placeholder="https://mcp.example.com/mcp"
                      value={connectorForm.url}
                      onChange={(e) => setConnectorForm({ ...connectorForm, url: e.target.value })} />
                  </div>
                  <div className="space-y-1">
                    <Label htmlFor="connector-scopes">作用域（逗号分隔）</Label>
                    <Input id="connector-scopes" value={connectorForm.scopes}
                      onChange={(e) => setConnectorForm({ ...connectorForm, scopes: e.target.value })} />
                  </div>
                  <div className="space-y-1">
                    <Label htmlFor="connector-risk">需审批工具（逗号分隔）</Label>
                    <Input id="connector-risk" value={connectorForm.risk_tools}
                      onChange={(e) => setConnectorForm({ ...connectorForm, risk_tools: e.target.value })} />
                  </div>
                  <Button onClick={() => void createConnector()}>保存</Button>
                </div>
              </DialogContent>
            </Dialog>

            <Table aria-label="MCP 连接器">
              <TableHeader>
                <TableRow>
                  <TableHead>名称</TableHead><TableHead>地址</TableHead><TableHead>鉴权</TableHead>
                  <TableHead>状态</TableHead><TableHead>操作</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {connectors.map((connector) => (
                  <TableRow key={connector.id}>
                    <TableCell className="font-medium">{connector.name}</TableCell>
                    <TableCell className="max-w-[240px] truncate">{connector.url}</TableCell>
                    <TableCell>{connector.auth_mode}</TableCell>
                    <TableCell>
                      <div className="flex items-center gap-2">
                        <Switch
                          aria-label={`启停 ${connector.name}`}
                          checked={Boolean(connector.enabled)}
                          onCheckedChange={(checked) => {
                            void api.toggleConnector(connector.id, checked).then(refresh).catch((err) => setError(String(err)));
                          }}
                        />
                        <Badge variant={connector.enabled ? "default" : "secondary"}>
                          {connector.enabled ? "启用" : "停用"}
                        </Badge>
                      </div>
                    </TableCell>
                    <TableCell>
                      {mine.find((m) => m.id === connector.id)?.connected ? (
                        <Button size="sm" variant="outline"
                          onClick={() => void api.disconnectConnector(connector.id).then(refresh).catch((err) => setError(String(err)))}>
                          撤销授权
                        </Button>
                      ) : (
                        <Button size="sm" onClick={() => void authorize(connector.id)}>连接</Button>
                      )}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </TabsContent>

          <TabsContent value="skills" className="space-y-4">
            <Dialog>
              <DialogTrigger render={<Button>新建 Skill</Button>} />
              <DialogContent aria-describedby={undefined}>
                <DialogHeader><DialogTitle>新建 Skill 包</DialogTitle></DialogHeader>
                <div className="space-y-3">
                  <div className="space-y-1">
                    <Label htmlFor="skill-name">名称</Label>
                    <Input id="skill-name" value={skillForm.name}
                      onChange={(e) => setSkillForm({ ...skillForm, name: e.target.value })} />
                  </div>
                  <div className="space-y-1">
                    <Label htmlFor="skill-desc">描述</Label>
                    <Input id="skill-desc" value={skillForm.description}
                      onChange={(e) => setSkillForm({ ...skillForm, description: e.target.value })} />
                  </div>
                  <div className="space-y-1">
                    <Label htmlFor="skill-md">SKILL.md</Label>
                    <Textarea id="skill-md" rows={8} value={skillForm.skillMd}
                      onChange={(e) => setSkillForm({ ...skillForm, skillMd: e.target.value })} />
                  </div>
                  <Button onClick={() => void createSkill()}>保存草稿</Button>
                </div>
              </DialogContent>
            </Dialog>
            <Table aria-label="Skills 列表">
              <TableHeader>
                <TableRow><TableHead>名称</TableHead><TableHead>状态</TableHead><TableHead>版本</TableHead><TableHead>操作</TableHead></TableRow>
              </TableHeader>
              <TableBody>
                {skills.map((skill) => (
                  <TableRow key={skill.id}>
                    <TableCell className="font-medium">{skill.name}</TableCell>
                    <TableCell><Badge variant={skill.status === "published" ? "default" : "secondary"}>{skill.status}</Badge></TableCell>
                    <TableCell>{skill.version}</TableCell>
                    <TableCell>
                      <Button size="sm" variant="outline"
                        onClick={() => void api.toggleSkill(skill.id, skill.status !== "published").then(refresh).catch((err) => setError(String(err)))}>
                        {skill.status === "published" ? "撤回" : "发布"}
                      </Button>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </TabsContent>

          <TabsContent value="model">
            <ModelSettings />
          </TabsContent>

          <TabsContent value="members" className="space-y-4">
            <div className="flex gap-2">
              <Input aria-label="用户 ID" placeholder="用户 ID" value={memberForm.user_id}
                onChange={(e) => setMemberForm({ ...memberForm, user_id: e.target.value })} />
              <Select value={memberForm.role}
                onValueChange={(role) => setMemberForm({ ...memberForm, role: role ?? "member" })}>
                <SelectTrigger aria-label="角色" className="w-[160px]"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="member">member</SelectItem>
                  <SelectItem value="project_admin">project_admin</SelectItem>
                  <SelectItem value="tenant_admin">tenant_admin</SelectItem>
                  <SelectItem value="auditor">auditor</SelectItem>
                </SelectContent>
              </Select>
              <Button onClick={() => void addMember()}>添加</Button>
            </div>
            <Table aria-label="成员列表">
              <TableHeader><TableRow><TableHead>用户</TableHead><TableHead>角色</TableHead></TableRow></TableHeader>
              <TableBody>
                {members.map((member) => (
                  <TableRow key={member.user_id}>
                    <TableCell>{member.user_id}</TableCell><TableCell>{member.role}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </TabsContent>

          <TabsContent value="audit">
            <Table aria-label="审计日志">
              <TableHeader>
                <TableRow><TableHead>时间</TableHead><TableHead>用户</TableHead><TableHead>事件</TableHead><TableHead>详情</TableHead></TableRow>
              </TableHeader>
              <TableBody>
                {audit.map((entry, index) => (
                  <TableRow key={`${entry.created_at}-${index}`}>
                    <TableCell className="whitespace-nowrap text-xs">{new Date(entry.created_at).toLocaleString("zh-CN")}</TableCell>
                    <TableCell>{entry.user_id}</TableCell>
                    <TableCell><Badge variant="outline">{entry.event_type}</Badge></TableCell>
                    <TableCell className="max-w-[320px] truncate text-xs">{JSON.stringify(entry.payload)}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </TabsContent>
        </Tabs>
      </CardContent>
    </Card>
  );
}

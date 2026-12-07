"use client";

import { useCallback, useEffect, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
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

  return (
    <div className="space-y-8">
      {error && <p className="text-sm text-destructive" role="alert">{error}</p>}

      <section id="connectors" className="space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-lg font-semibold">MCP 连接器</h2>
          <Dialog>
            <DialogTrigger render={<Button className="cursor-pointer">注册连接器</Button>} />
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
                <Button className="cursor-pointer" onClick={() => void createConnector()}>保存</Button>
              </div>
            </DialogContent>
          </Dialog>
        </div>
        <div className="rounded-xl border">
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
                      <Button size="sm" variant="outline" className="cursor-pointer"
                        onClick={() => void api.disconnectConnector(connector.id).then(refresh).catch((err) => setError(String(err)))}>
                        撤销授权
                      </Button>
                    ) : (
                      <Button size="sm" className="cursor-pointer" onClick={() => void authorize(connector.id)}>连接</Button>
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      </section>

      <section id="skills" className="space-y-3">
        <h2 className="text-lg font-semibold">共享 Skills</h2>
        <div className="rounded-xl border">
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
                    <Button size="sm" variant="outline" className="cursor-pointer"
                      onClick={() => void api.toggleSkill(skill.id, skill.status !== "published").then(refresh).catch((err) => setError(String(err)))}>
                      {skill.status === "published" ? "撤回" : "发布"}
                    </Button>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      </section>

      <section id="model" className="space-y-3">
        <h2 className="text-lg font-semibold">模型配置</h2>
        <ModelSettings />
      </section>

      <section id="members" className="space-y-3">
        <h2 className="text-lg font-semibold">成员</h2>
        <MemberForm onDone={refresh} onError={setError} />
        <div className="rounded-xl border">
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
        </div>
      </section>

      <section id="audit" className="space-y-3">
        <h2 className="text-lg font-semibold">审计日志（最近 100 条）</h2>
        <div className="rounded-xl border">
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
        </div>
      </section>
    </div>
  );
}

function MemberForm({ onDone, onError }: { onDone: () => void; onError: (message: string) => void }) {
  const [form, setForm] = useState({ user_id: "", role: "member" });

  const addMember = async () => {
    try {
      const response = await fetch("/api/admin/members", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${window.localStorage.getItem("harness.token")}`,
        },
        body: JSON.stringify(form),
      });
      if (!response.ok) throw new Error(await response.text());
      onDone();
    } catch (err) {
      onError(String(err));
    }
  };

  return (
    <div className="flex flex-wrap gap-2">
      <Input aria-label="用户 ID" placeholder="用户 ID" className="max-w-[200px]"
        value={form.user_id}
        onChange={(e) => setForm({ ...form, user_id: e.target.value })} />
      <select
        aria-label="角色"
        className="h-9 rounded-md border border-input bg-transparent px-3 text-sm"
        value={form.role}
        onChange={(e) => setForm({ ...form, role: e.target.value })}
      >
        <option value="member">member</option>
        <option value="project_admin">project_admin</option>
        <option value="tenant_admin">tenant_admin</option>
        <option value="auditor">auditor</option>
      </select>
      <Button className="cursor-pointer" onClick={() => void addMember()}>添加成员</Button>
    </div>
  );
}

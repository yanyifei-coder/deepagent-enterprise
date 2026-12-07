"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ScrollArea } from "@/components/ui/scroll-area";
import { Separator } from "@/components/ui/separator";
import { Textarea } from "@/components/ui/textarea";
import {
  api,
  streamRun,
  type Approval,
  type Principal,
  type Session,
  type StreamEvent,
} from "@/lib/api";

type Message = { id: string; role: "user" | "assistant" | "tool" | "system"; text: string };

function toMessages(replay: Awaited<ReturnType<typeof api.messages>>): Message[] {
  return replay.map((m) => ({ id: m.id, role: m.role, text: m.content }));
}

export function Workbench({ principal }: { principal: Principal }) {
  const [sessions, setSessions] = useState<Session[]>([]);
  const [sessionId, setSessionId] = useState<string>("");
  const [messages, setMessages] = useState<Message[]>([]);
  const [prompt, setPrompt] = useState("");
  const [approvals, setApprovals] = useState<Approval[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const scrollRef = useRef<HTMLDivElement>(null);

  const refreshApprovals = useCallback(async () => {
    try {
      setApprovals(await api.approvals());
    } catch (err) {
      setError(String(err));
    }
  }, []);

  useEffect(() => {
    void api.sessions().then(setSessions).catch((err) => setError(String(err)));
    void refreshApprovals();
  }, [refreshApprovals]);

  useEffect(() => {
    if (!sessionId) return;
    void api
      .messages(sessionId)
      .then((replay) => setMessages(toMessages(replay)))
      .catch((err) => setError(String(err)));
  }, [sessionId]);

  useEffect(() => {
    scrollRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages]);

  const createSession = async () => {
    try {
      const session = await api.createSession(`会话 ${new Date().toLocaleString("zh-CN")}`);
      setSessions((current) => [session as Session, ...current]);
      setSessionId(session.id);
      setMessages([]);
      setError("");
    } catch (err) {
      setError(String(err));
    }
  };

  const send = async () => {
    if (!sessionId || !prompt.trim() || busy) return;
    const text = prompt.trim();
    setPrompt("");
    setBusy(true);
    setError("");
    setMessages((current) => [...current, { id: crypto.randomUUID(), role: "user", text }]);

    const handle = (event: StreamEvent) => {
      if (event.event === "tool.executed") {
        setMessages((current) => [
          ...current,
          { id: crypto.randomUUID(), role: "tool", text: `工具输出：${String(event.data.output ?? "")}` },
        ]);
      } else if (event.event === "approval.requested") {
        setMessages((current) => [
          ...current,
          {
            id: crypto.randomUUID(),
            role: "system",
            text: `需要审批：${String(event.data.command ?? "高危工具调用")}`,
          },
        ]);
        void refreshApprovals();
      } else if (event.event === "run.completed") {
        setMessages((current) => [
          ...current,
          { id: crypto.randomUUID(), role: "assistant", text: String(event.data.text ?? "") },
        ]);
      } else if (event.event === "error") {
        setError(String(event.data.detail ?? "运行失败"));
      }
    };

    try {
      await streamRun(sessionId, text, handle);
    } catch (err) {
      setError(String(err));
    } finally {
      setBusy(false);
      void refreshApprovals();
    }
  };

  const decide = async (approval: Approval, decision: "approve" | "reject") => {
    try {
      await api.decide(approval.id, decision);
      setApprovals((current) => current.filter((item) => item.id !== approval.id));
      if (approval.session_id === sessionId) {
        setMessages((current) => [
          ...current,
          {
            id: crypto.randomUUID(),
            role: "system",
            text: `审批已${decision === "approve" ? "批准" : "拒绝"}：${approval.command || "工具调用"}`,
          },
        ]);
      }
    } catch (err) {
      setError(String(err));
    }
  };

  return (
    <div className="grid gap-4 lg:grid-cols-[220px_minmax(0,1fr)_300px]">
      <Card className="lg:col-span-1">
        <CardHeader className="flex flex-row items-center justify-between gap-2 py-4">
          <CardTitle className="text-sm">会话</CardTitle>
          <Button aria-label="新建会话" size="sm" onClick={() => void createSession()}>
            新建
          </Button>
        </CardHeader>
        <CardContent>
          <ScrollArea className="h-[520px]">
            <div className="space-y-1" role="list" aria-label="会话列表">
              {sessions.map((session) => (
                <Button
                  key={session.id}
                  variant={session.id === sessionId ? "secondary" : "ghost"}
                  className="h-auto w-full justify-start truncate px-2 py-2 text-left"
                  onClick={() => {
                    setSessionId(session.id);
                    setMessages([]); // replay effect fetches persisted history
                  }}
                >
                  {session.title}
                </Button>
              ))}
              {sessions.length === 0 && <p className="text-sm text-muted-foreground">暂无会话</p>}
            </div>
          </ScrollArea>
        </CardContent>
      </Card>

      <Card className="flex min-h-[600px] flex-col lg:col-span-1">
        <CardHeader className="py-4">
          <CardTitle className="text-sm">运行 Agent</CardTitle>
        </CardHeader>
        <CardContent className="flex flex-1 flex-col gap-3">
          <ScrollArea className="h-[430px] rounded-md border p-3" aria-label="对话记录">
            <div className="space-y-3">
            {messages.length === 0 && (
              <p className="text-sm text-muted-foreground">选择或新建会话后输入任务。代码只在服务端沙箱执行，历史消息已持久化。</p>
            )}
              {messages.map((message) => (
                <div key={message.id} className="rounded-md bg-muted/50 p-2 text-sm wrap-anywhere">
                  <Badge variant="outline" className="mr-2">{message.role}</Badge>
                  {message.text}
                </div>
              ))}
              <div ref={scrollRef} />
            </div>
          </ScrollArea>
          {error && <p className="text-sm text-destructive" role="alert">{error}</p>}
          <div className="flex gap-2">
            <Textarea
              aria-label="任务描述"
              placeholder="描述任务，例如：在沙箱里运行 python script.py"
              value={prompt}
              onChange={(event) => setPrompt(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) void send();
              }}
              disabled={!sessionId || busy}
            />
            <Button onClick={() => void send()} disabled={!sessionId || busy || !prompt.trim()}>
              {busy ? "运行中" : "发送"}
            </Button>
          </div>
          <p className="text-xs text-muted-foreground">Ctrl/⌘ + Enter 发送。当前仅展示本次会话内的消息。</p>
        </CardContent>
      </Card>

      <Card className="lg:col-span-1">
        <CardHeader className="py-4">
          <CardTitle className="text-sm">待审批</CardTitle>
        </CardHeader>
        <CardContent>
          <Separator className="mb-3" />
          <div className="space-y-3" role="list" aria-label="待审批列表">
            {approvals.length === 0 && <p className="text-sm text-muted-foreground">没有待审批操作</p>}
            {approvals.map((approval) => {
              const actions = approval.payload.actions ?? [];
              const argsText = (action: { name?: string; args?: Record<string, unknown> }) =>
                action.args ? JSON.stringify(action.args, null, 2) : "";
              return (
              <div key={approval.id} className="rounded-md border p-3 text-sm">
                <div className="flex items-center gap-2">
                  <Badge variant={approval.kind === "command" ? "destructive" : "secondary"}>
                    {approval.kind === "command" ? "命令" : "工具"}
                  </Badge>
                  <span className="text-xs text-muted-foreground">
                    {approval.session_id ? `会话 ${approval.session_id.slice(0, 8)}` : ""}
                  </span>
                </div>
                {approval.command && (
                  <pre className="mt-2 rounded bg-muted/60 p-2 text-xs wrap-anywhere whitespace-pre-wrap">
                    {approval.command}
                  </pre>
                )}
                {actions.length > 0 && (
                  <div className="mt-2 space-y-2">
                    {actions.map((action, index) => (
                      <div key={index} className="rounded bg-muted/60 p-2">
                        <p className="font-mono text-xs">{action.name}</p>
                        {action.args && Object.keys(action.args).length > 0 && (
                          <pre className="mt-1 text-xs wrap-anywhere whitespace-pre-wrap">
                            {argsText(action)}
                          </pre>
                        )}
                      </div>
                    ))}
                  </div>
                )}
                <div className="mt-3 flex gap-2">
                  <Button
                    size="sm"
                    aria-label={`批准 ${approval.id}`}
                    onClick={() => void decide(approval, "approve")}
                  >
                    批准
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    aria-label={`拒绝 ${approval.id}`}
                    onClick={() => void decide(approval, "reject")}
                  >
                    拒绝
                  </Button>
                </div>
              </div>
              );
            })}
          </div>
        </CardContent>
      </Card>
      <p className="text-xs text-muted-foreground lg:col-span-3">
        当前身份：{principal.tenant_id} / {principal.user_id}（{principal.role}）
      </p>
    </div>
  );
}

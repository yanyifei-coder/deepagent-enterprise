"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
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

type Message = {
  id: string;
  role: "user" | "assistant" | "tool" | "system";
  text: string;
};

type ChatTurn = {
  id: string;
  kind: "chat" | "tool" | "system";
  role: "user" | "assistant";
  text: string;
};

function toTurns(messages: Message[]): ChatTurn[] {
  const turns: ChatTurn[] = [];
  for (const message of messages) {
    if (message.role === "user" || message.role === "assistant") {
      turns.push({ id: message.id, kind: "chat", role: message.role, text: message.text });
    } else if (message.role === "tool") {
      turns.push({ id: message.id, kind: "tool", role: "assistant", text: message.text });
    } else {
      turns.push({ id: message.id, kind: "system", role: "assistant", text: message.text });
    }
  }
  return turns;
}

/** 相邻同角色 assistant 聊天轮合并为一段（流式/历史各一条时视觉上是一整段叙述）。 */
function mergeAssistantRuns(turns: ChatTurn[]): ChatTurn[] {
  const merged: ChatTurn[] = [];
  for (const turn of turns) {
    const prev = merged[merged.length - 1];
    if (
      turn.kind === "chat" && turn.role === "assistant" &&
      prev && prev.kind === "chat" && prev.role === "assistant"
    ) {
      merged[merged.length - 1] = {
        ...prev,
        text: prev.text ? `${prev.text}\n\n${turn.text}` : turn.text,
      };
    } else {
      merged.push(turn);
    }
  }
  return merged;
}

function Markdown({ text }: { text: string }) {
  return (
    <div className="space-y-3 text-sm leading-6 [&_a]:text-primary [&_a]:underline [&_blockquote]:border-l-2 [&_blockquote]:border-border [&_blockquote]:pl-3 [&_code]:rounded [&_code]:bg-muted [&_code]:px-1 [&_code]:py-0.5 [&_code]:font-mono [&_code]:text-xs [&_h2]:mt-4 [&_h2]:text-base [&_h2]:font-semibold [&_h3]:mt-3 [&_h3]:font-semibold [&_li]:ml-4 [&_li]:list-disc [&_ol>li]:list-decimal [&_pre]:overflow-x-auto [&_pre]:rounded-md [&_pre]:bg-zinc-950 [&_pre]:p-3 [&_pre]:text-xs [&_pre_code]:bg-transparent [&_pre_code]:text-zinc-100 [&_table]:w-full [&_td]:border [&_td]:border-border [&_td]:px-2 [&_td]:py-1 [&_th]:border [&_th]:border-border [&_th]:px-2 [&_th]:py-1">
      <ReactMarkdown remarkPlugins={[remarkGfm]}>{text}</ReactMarkdown>
    </div>
  );
}

function ToolLine({ text }: { text: string }) {
  const [open, setOpen] = useState(false);
  const firstLine = text.split("\n")[0] ?? "";
  const isSandbox = text.startsWith("mock sandbox executed");
  return (
    <div className="ml-9 border-l-2 border-muted-foreground/20 pl-3">
      <button
        type="button"
        className="flex max-w-full cursor-pointer items-center gap-2 text-xs text-muted-foreground transition-colors duration-200 hover:text-foreground"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
      >
        <span aria-hidden>{open ? "▾" : "▸"}</span>
        <span className="shrink-0">{isSandbox ? "沙箱执行" : "工具调用"}</span>
        <span className="truncate font-mono">{firstLine.slice(0, 80)}</span>
      </button>
      {open && (
        <pre className="mt-1 overflow-x-auto rounded bg-zinc-950 p-2 text-xs text-zinc-100">
          {text}
        </pre>
      )}
    </div>
  );
}

function TypingIndicator() {
  return (
    <div className="mr-auto flex items-center gap-1 py-1">
      <span className="h-1.5 w-1.5 animate-bounce rounded-full bg-muted-foreground/70 [animation-delay:0ms]" />
      <span className="h-1.5 w-1.5 animate-bounce rounded-full bg-muted-foreground/70 [animation-delay:150ms]" />
      <span className="h-1.5 w-1.5 animate-bounce rounded-full bg-muted-foreground/70 [animation-delay:300ms]" />
      <span className="ml-2 text-xs text-muted-foreground">正在思考</span>
    </div>
  );
}

export function Workbench({ principal }: { principal: Principal }) {
  const [sessions, setSessions] = useState<Session[]>([]);
  const [sessionId, setSessionId] = useState<string>("");
  const [messages, setMessages] = useState<Message[]>([]);
  const [prompt, setPrompt] = useState("");
  const [approvals, setApprovals] = useState<Approval[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  // 当前流式气泡的显式 id：delta 追加不依赖"最后一项"启发式，
  // 避免 tool/system 消息插入或批处理时序导致的气泡分裂。
  const streamTargetRef = useRef<string | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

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
      .then((replay) =>
        setMessages(
          replay.map((m) => ({ id: m.id, role: m.role, text: m.content })),
        ),
      )
      .catch((err) => setError(String(err)));
  }, [sessionId]);

  useEffect(() => {
    scrollRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, busy]);

  const turns = useMemo(() => mergeAssistantRuns(toTurns(messages)), [messages]);

  const autoGrow = () => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 160)}px`;
  };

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
    if (textareaRef.current) textareaRef.current.style.height = "auto";
    setBusy(true);
    setError("");
    setMessages((current) => [...current, { id: crypto.randomUUID(), role: "user", text }]);

    const handle = (event: StreamEvent) => {
      if (event.event === "message.delta") {
        const piece = String(event.data.text ?? "");
        if (!piece) return;
        setMessages((current) => {
          const targetId = streamTargetRef.current;
          if (targetId) {
            const index = current.findIndex((m) => m.id === targetId);
            if (index !== -1) {
              const updated = [...current];
              updated[index] = { ...current[index], text: current[index].text + piece };
              return updated;
            }
          }
          const newId = crypto.randomUUID();
          streamTargetRef.current = newId;
          return [...current, { id: newId, role: "assistant", text: piece }];
        });
      } else if (event.event === "tool.executed") {
        // 工具输出终结当前流式气泡；后续 delta 开新气泡
        streamTargetRef.current = null;
        setMessages((current) => [
          ...current,
          { id: crypto.randomUUID(), role: "tool", text: String(event.data.output ?? "") },
        ]);
      } else if (event.event === "approval.requested") {
        streamTargetRef.current = null;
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
        const finalText = String(event.data.text ?? "");
        const targetId = streamTargetRef.current;
        streamTargetRef.current = null;
        setMessages((current) => {
          if (targetId) {
            const index = current.findIndex((m) => m.id === targetId);
            if (index !== -1) {
              const updated = [...current];
              updated[index] = { ...current[index], text: finalText };
              return updated;
            }
          }
          return [...current, { id: crypto.randomUUID(), role: "assistant", text: finalText }];
        });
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
      <aside className="lg:col-span-1">
        <div className="sticky top-4 space-y-3 rounded-xl border bg-card p-3">
          <Button
            className="w-full cursor-pointer"
            aria-label="新建会话"
            onClick={() => void createSession()}
          >
            新会话
          </Button>
          <Separator />
          <nav aria-label="会话列表">
            <p className="mb-1 px-2 text-xs font-medium text-muted-foreground">历史会话</p>
            <ScrollArea className="h-[520px]">
              <div className="space-y-0.5" role="list">
                {sessions.map((session) => (
                  <Button
                    key={session.id}
                    variant={session.id === sessionId ? "secondary" : "ghost"}
                    className="h-auto w-full cursor-pointer justify-start truncate px-2 py-2 text-left text-sm"
                    onClick={() => {
                      setSessionId(session.id);
                      setMessages([]); // replay effect fetches persisted history
                    }}
                  >
                    <span className="truncate">{session.title}</span>
                  </Button>
                ))}
                {sessions.length === 0 && (
                  <p className="px-2 py-1 text-xs text-muted-foreground">暂无会话</p>
                )}
              </div>
            </ScrollArea>
          </nav>
          <Separator />
          <p className="truncate px-2 text-xs text-muted-foreground">
            {principal.user_id} · {principal.role}
          </p>
        </div>
      </aside>

      <main className="flex min-h-[calc(100vh-2rem)] flex-col lg:col-span-1">
        <div
          className="flex-1 overflow-y-auto px-4 pt-4"
          aria-label="对话记录"
          aria-live="polite"
        >
          {turns.length === 0 && !busy && (
            <div className="flex h-full min-h-[420px] flex-col items-center justify-center gap-2 text-center">
              <h2 className="text-2xl font-semibold tracking-tight">Agent 工作台</h2>
              <p className="text-sm text-muted-foreground">
                在下方输入任务开始 · 高危操作需审批 · 历史已持久化
              </p>
            </div>
          )}
          <div className="mx-auto flex max-w-3xl flex-col gap-5 pb-4">
            {turns.map((turn) => {
              if (turn.kind === "system") {
                return (
                  <div
                    key={turn.id}
                    className="mx-auto w-fit rounded-full border border-amber-500/30 bg-amber-500/10 px-3 py-1 text-xs text-amber-700 dark:text-amber-400"
                  >
                    {turn.text}
                  </div>
                );
              }
              if (turn.kind === "tool") {
                return <ToolLine key={turn.id} text={turn.text} />;
              }
              const mine = turn.role === "user";
              if (mine) {
                return (
                  <div key={turn.id} className="flex flex-col items-end">
                    <div className="max-w-[70%] rounded-2xl bg-chat-user-bubble px-4 py-2.5">
                      <p className="text-sm leading-6 whitespace-pre-wrap">{turn.text}</p>
                    </div>
                  </div>
                );
              }
              return (
                <div key={turn.id} className="flex flex-col">
                  <p className="mb-1 text-xs font-medium text-muted-foreground">Agent</p>
                  <Markdown text={turn.text} />
                </div>
              );
            })}
            {busy && <TypingIndicator />}
            <div ref={scrollRef} />
          </div>
        </div>
        {error && (
          <p className="mx-auto max-w-3xl px-4 text-sm text-destructive" role="alert">{error}</p>
        )}
        <div className="sticky bottom-0 bg-background px-4 pb-3 pt-2">
          <div className="mx-auto max-w-3xl">
            <div className="flex items-end gap-2 rounded-2xl border bg-card p-2 shadow-sm transition-colors duration-200 focus-within:ring-1 focus-within:ring-ring">
              <Textarea
                ref={textareaRef}
                aria-label="任务描述"
                placeholder="描述任务…（Enter 发送，Shift+Enter 换行）"
                value={prompt}
                rows={1}
                className="max-h-40 resize-none border-0 bg-transparent shadow-none focus-visible:ring-0"
                onChange={(event) => {
                  setPrompt(event.target.value);
                  autoGrow();
                }}
                onKeyDown={(event) => {
                  if (event.key === "Enter" && !event.shiftKey) {
                    event.preventDefault();
                    void send();
                  }
                }}
                disabled={!sessionId || busy}
              />
              <Button
                size="sm"
                className="shrink-0 cursor-pointer"
                onClick={() => void send()}
                disabled={!sessionId || busy || !prompt.trim()}
              >
                {busy ? "运行中…" : "发送"}
              </Button>
            </div>
            <p className="mt-1.5 text-center text-xs text-muted-foreground">
              Enter 发送 · Shift+Enter 换行 · 高危操作会出现在待审批面板
            </p>
          </div>
        </div>
      </main>

      <aside className="lg:col-span-1">
        <div className="sticky top-4 rounded-xl border bg-card">
          <div className="px-4 py-3">
            <h3 className="text-sm font-medium">待审批</h3>
          </div>
          <Separator />
          <div className="space-y-3 p-3" role="list" aria-label="待审批列表">
            {approvals.length === 0 && (
              <p className="text-sm text-muted-foreground">没有待审批操作</p>
            )}
            {approvals.map((approval) => {
              const actions = approval.payload.actions ?? [];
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
                              {JSON.stringify(action.args, null, 2)}
                            </pre>
                          )}
                        </div>
                      ))}
                    </div>
                  )}
                  <div className="mt-3 flex gap-2">
                    <Button
                      size="sm"
                      className="cursor-pointer"
                      aria-label={`批准 ${approval.id}`}
                      onClick={() => void decide(approval, "approve")}
                    >
                      批准
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      className="cursor-pointer"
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
        </div>
      </aside>
    </div>
  );
}

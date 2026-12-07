"use client";

import { useCallback, useMemo, useRef, useState, type ReactNode } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  AssistantRuntimeProvider,
  useExternalStoreRuntime,
  type ThreadMessageLike,
} from "@assistant-ui/react";
import { Thread } from "@/components/assistant-ui/elements/thread.aui";
import { api, streamRun, type Approval, type Principal, type StreamEvent } from "@/lib/api";

type HarnessMessage = {
  id: string;
  role: "user" | "assistant" | "tool" | "system";
  /** user/assistant: markdown text; tool: output; system: notice */
  content: string;
  toolCallId?: string;
  toolName?: string;
};

function convertMessage(message: HarnessMessage): ThreadMessageLike {
  if (message.role === "tool") {
    return {
      role: "assistant",
      id: message.id,
      content: [
        {
          type: "tool-call",
          toolCallId: message.toolCallId ?? message.id,
          toolName: message.toolName ?? "sandbox",
          args: {},
          result: message.content,
        },
      ],
    };
  }
  if (message.role === "system") {
    return {
      role: "assistant",
      id: message.id,
      content: [{ type: "text", text: `ℹ️ ${message.content}` }],
    };
  }
  return {
    role: message.role,
    id: message.id,
    content: [{ type: "text", text: message.content }],
  };
}

function useHarnessRuntime(principal: Principal, refreshApprovals: () => Promise<void>) {
  const [messages, setMessages] = useState<HarnessMessage[]>([]);
  const [isRunning, setIsRunning] = useState(false);
  const [sessions, setSessions] = useState<Session[]>([]);
  const [sessionId, setSessionId] = useState("");
  const [approvals, setApprovals] = useState<Approval[]>([]);
  const [error, setError] = useState("");
  const sessionRef = useRef(sessionId);
  sessionRef.current = sessionId;

  const refreshApprovalsInner = useCallback(async () => {
    try {
      setApprovals(await api.approvals());
    } catch (err) {
      setError(String(err));
    }
    await refreshApprovals();
  }, [refreshApprovals]);

  const loadSessions = useCallback(async () => {
    try {
      setSessions(await api.sessions());
    } catch (err) {
      setError(String(err));
    }
  }, []);

  const createSession = useCallback(async () => {
    try {
      const session = await api.createSession(`会话 ${new Date().toLocaleString("zh-CN")}`);
      setSessions((current) => [session as Session, ...current]);
      setSessionId(session.id);
      setMessages([]);
      setError("");
    } catch (err) {
      setError(String(err));
    }
  }, []);

  const selectSession = useCallback(async (id: string) => {
    setSessionId(id);
    setMessages([]);
    try {
      const replay = await api.messages(id);
      setMessages(
        replay.map((m) => ({
          id: m.id,
          role: m.role as HarnessMessage["role"],
          content: m.content,
        })),
      );
    } catch (err) {
      setError(String(err));
    }
  }, []);

  const runPrompt = useCallback(
    async (prompt: string, assistantId: string, onDelta: (piece: string) => void) => {
      const sid = sessionRef.current;
      if (!sid) throw new Error("no active session");
      let firstDelta = true;
      const handle = (event: StreamEvent) => {
        if (event.event === "message.delta") {
          const piece = String(event.data.text ?? "");
          if (piece) {
            onDelta(piece);
            firstDelta = false;
          }
        } else if (event.event === "tool.executed") {
          setMessages((current) => [
            ...current,
            {
              id: crypto.randomUUID(),
              role: "tool",
              content: String(event.data.output ?? ""),
              toolCallId: crypto.randomUUID(),
            },
          ]);
        } else if (event.event === "approval.requested") {
          setMessages((current) => [
            ...current,
            {
              id: crypto.randomUUID(),
              role: "system",
              content: `需要审批：${String(event.data.command ?? "高危工具调用")}`,
            },
          ]);
          void refreshApprovalsInner();
        } else if (event.event === "error") {
          setError(String(event.data.detail ?? "运行失败"));
        }
      };
      await streamRun(sid, prompt, handle);
    },
    [refreshApprovalsInner],
  );

  const appendAssistant = useCallback(
    (assistantId: string) => {
      setMessages((current) => [
        ...current,
        { id: assistantId, role: "assistant", content: "" },
      ]);
    },
    [],
  );

  const appendDelta = useCallback((assistantId: string, piece: string) => {
    setMessages((current) =>
      current.map((m) =>
        m.id === assistantId ? { ...m, content: m.content + piece } : m,
      ),
    );
  }, []);

  const onNew = useCallback(
    async (message: { content: { type: string; text?: string }[] }) => {
      const textPart = message.content.find((part) => part.type === "text");
      const prompt = textPart?.text ?? "";
      setError("");

      if (!sessionRef.current) {
        const session = await api.createSession(prompt.slice(0, 40) || "新会话");
        setSessions((current) => [session as Session, ...current]);
        setSessionId(session.id);
        sessionRef.current = session.id;
        setMessages([]);
      } else {
        setMessages((current) => [
          ...current,
          { id: crypto.randomUUID(), role: "user", content: prompt },
        ]);
      }

      setIsRunning(true);
      const assistantId = crypto.randomUUID();
      appendAssistant(assistantId);
      try {
        await runPrompt(prompt, assistantId, (piece) => appendDelta(assistantId, piece));
      } catch (err) {
        setError(String(err));
      } finally {
        setIsRunning(false);
        void refreshApprovalsInner();
        void loadSessions();
      }
    },
    [appendAssistant, appendDelta, loadSessions, refreshApprovalsInner, runPrompt],
  );

  const onCancel = useCallback(async () => {
    // SSE 流随连接关闭而终止；后端 run 完成后状态照常落库
    setIsRunning(false);
  }, []);

  const runtime = useExternalStoreRuntime({
    isRunning,
    messages: messages.map(convertMessage) as unknown as readonly HarnessMessage[],
    convertMessage: convertMessage as unknown as (m: HarnessMessage) => ThreadMessageLike,
    onNew: onNew as never,
    onCancel,
  });

  return {
    runtime,
    messages,
    sessions,
    sessionId,
    approvals,
    error,
    isRunning,
    createSession,
    selectSession,
    principalId: `${principal.user_id} · ${principal.role}`,
  };
}

type Session = {
  id: string;
  title: string;
  created_at: string;
};

export function Workbench({ principal }: { principal: Principal }) {
  const refreshApprovals = useCallback(async () => {
    // no-op hook for parity; runtime provider owns approval refresh
  }, []);
  const harness = useHarnessRuntime(principal, refreshApprovals);

  const approvalPanel = useMemo(
    () => <ApprovalPanel approvals={harness.approvals} />,
    [harness.approvals],
  );

  return (
    <AssistantRuntimeProvider runtime={harness.runtime}>
      <div className="grid gap-4 lg:grid-cols-[220px_minmax(0,1fr)_300px]">
        <aside className="lg:col-span-1">
          <Sidebar
            sessions={harness.sessions}
            sessionId={harness.sessionId}
            identity={harness.principalId}
            onNew={() => void harness.createSession()}
            onSelect={(id) => void harness.selectSession(id)}
          />
        </aside>
        <main className="flex min-h-[calc(100vh-2rem)] flex-col lg:col-span-1">
          <div className="flex-1 overflow-y-auto px-4 pt-4" aria-live="polite">
            <div className="mx-auto max-w-3xl">
              <Thread />
            </div>
          </div>
          {harness.error && (
            <p className="mx-auto max-w-3xl px-4 text-sm text-destructive" role="alert">
              {harness.error}
            </p>
          )}
          <div className="bg-background px-4 pb-3 pt-2">
            <div className="mx-auto max-w-3xl text-center text-xs text-muted-foreground">
              Enter 发送 · Shift+Enter 换行 · 高危操作会出现在待审批面板
            </div>
          </div>
        </main>
        <aside className="lg:col-span-1">{approvalPanel}</aside>
      </div>
    </AssistantRuntimeProvider>
  );
}

function Sidebar({
  sessions,
  sessionId,
  identity,
  onNew,
  onSelect,
}: {
  sessions: Session[];
  sessionId: string;
  identity: string;
  onNew: () => void;
  onSelect: (id: string) => void;
}) {
  return (
    <div className="sticky top-4 space-y-3 rounded-xl border bg-card p-3">
      <Button className="w-full cursor-pointer" aria-label="新建会话" onClick={onNew}>
        新会话
      </Button>
      <nav aria-label="会话列表">
        <p className="mb-1 px-2 text-xs font-medium text-muted-foreground">历史会话</p>
        <div className="space-y-0.5" role="list">
          {sessions.map((session) => (
            <button
              key={session.id}
              type="button"
              className={`w-full cursor-pointer truncate rounded-md px-2 py-2 text-left text-sm transition-colors duration-200 hover:bg-accent ${
                session.id === sessionId ? "bg-secondary text-secondary-foreground" : ""
              }`}
              onClick={() => onSelect(session.id)}
            >
              {session.title}
            </button>
          ))}
          {sessions.length === 0 && (
            <p className="px-2 py-1 text-xs text-muted-foreground">暂无会话</p>
          )}
        </div>
      </nav>
      <p className="truncate px-2 text-xs text-muted-foreground">{identity}</p>
    </div>
  );
}

function ApprovalPanel({ approvals }: { approvals: Approval[] }) {
  return (
    <div className="sticky top-4 rounded-xl border bg-card">
      <div className="px-4 py-3">
        <h3 className="text-sm font-medium">待审批</h3>
      </div>
      <div className="space-y-3 border-t p-3" role="list" aria-label="待审批列表">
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
                <pre className="mt-2 rounded bg-muted/60 p-2 text-xs whitespace-pre-wrap wrap-anywhere">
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
                <Button size="sm" className="cursor-pointer">
                  批准
                </Button>
                <Button size="sm" variant="outline" className="cursor-pointer">
                  拒绝
                </Button>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

"use client";

import { useCallback, useRef, useState, type ReactNode } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  AssistantRuntimeProvider,
  useExternalStoreRuntime,
  type ThreadMessageLike,
} from "@assistant-ui/react";
import { Thread } from "@/components/assistant-ui/elements/thread.aui";
import {
  ApprovalCard,
  type ApprovalState,
} from "@/components/assistant-ui/elements/approval-card";
import { api, streamRun, type Approval, type Principal, type StreamEvent } from "@/lib/api";

type HarnessMessage = {
  id: string;
  role: "user" | "assistant" | "tool" | "approval" | "system";
  /** user/assistant: markdown text; tool: output; approval: command; system: notice */
  content: string;
  /** tool 输出的调用 id */
  toolCallId?: string;
  toolName?: string;
  /** approval 卡片的状态与决定句柄 */
  approvalId?: string;
  approvalKind?: "command" | "tool";
};

type ApprovalDecider = (approvalId: string, decision: "approve" | "reject") => Promise<void>;

/** approval 消息 → 对话流内联的 ApprovalCard（assistant-ui elements） */
function ApprovalTurn({
  message,
  decide,
}: {
  message: HarnessMessage;
  decide: ApprovalDecider;
}) {
  const [state, setState] = useState<ApprovalState>("request");
  const destructive = message.approvalKind === "command";
  const command = message.content && !message.content.startsWith("需要审批")
    ? message.content
    : "";

  const answer = async (decision: "approve" | "reject") => {
    setState(decision === "approve" ? "running" : "denied");
    try {
      await decide(message.approvalId ?? "", decision);
      if (decision === "approve") setState("done");
    } catch {
      setState("request");
    }
  };

  return (
    <div className="my-2 w-full max-w-[560px]">
      <ApprovalCard
        state={state}
        variant={destructive ? "destructive" : "default"}
        title={destructive ? "执行沙箱命令" : "调用高危工具"}
        subtitle="Agent 请求执行以下操作，需要你的确认"
        command={command || undefined}
        allowOnceLabel="批准"
        denyLabel="拒绝"
        statusLabel={state === "denied" ? "已拒绝" : "已批准，执行完成"}
        onAllowOnce={() => void answer("approve")}
        onDeny={() => void answer("reject")}
      />
    </div>
  );
}

function convertMessage(
  message: HarnessMessage,
  decide: ApprovalDecider,
): ThreadMessageLike {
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
    role: message.role === "approval" ? "assistant" : message.role,
    id: message.id,
    content: [{ type: "text", text: message.content }],
  };
}

function useHarnessRuntime(principal: Principal) {
  const [messages, setMessages] = useState<HarnessMessage[]>([]);
  const [isRunning, setIsRunning] = useState(false);
  const [sessions, setSessions] = useState<Session[]>([]);
  const [sessionId, setSessionId] = useState("");
  const [error, setError] = useState("");
  const sessionRef = useRef(sessionId);
  sessionRef.current = sessionId;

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

  const decide = useCallback(async (approvalId: string, decision: "approve" | "reject") => {
    await api.decide(approvalId, decision);
  }, []);

  const runPrompt = useCallback(
    async (prompt: string) => {
      const sid = sessionRef.current;
      if (!sid) throw new Error("no active session");
      const handle = (event: StreamEvent) => {
        if (event.event === "message.delta") {
          const piece = String(event.data.text ?? "");
          if (!piece) return;
          setMessages((current) => {
            const last = current[current.length - 1];
            if (last && last.role === "assistant" && last.id.startsWith("stream-")) {
              const updated = [...current];
              updated[updated.length - 1] = { ...last, content: last.content + piece };
              return updated;
            }
            return [
              ...current,
              { id: `stream-${crypto.randomUUID()}`, role: "assistant", content: piece },
            ];
          });
        } else if (event.event === "tool.executed") {
          setMessages((current) => [
            ...current,
            {
              id: crypto.randomUUID(),
              role: "tool",
              content: String(event.data.output ?? ""),
            },
          ]);
        } else if (event.event === "approval.requested") {
          setMessages((current) => [
            ...current,
            {
              id: crypto.randomUUID(),
              role: "approval",
              content: String(event.data.command ?? ""),
              approvalId: String(event.data.approval_id ?? ""),
              approvalKind: (event.data.kind as "command" | "tool") ?? "command",
            },
          ]);
        } else if (event.event === "error") {
          setError(String(event.data.detail ?? "运行失败"));
        }
      };
      await streamRun(sid, prompt, handle);
    },
    [],
  );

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
      try {
        await runPrompt(prompt);
      } catch (err) {
        setError(String(err));
      } finally {
        setIsRunning(false);
        void loadSessions();
      }
    },
    [loadSessions, runPrompt],
  );

  const onCancel = useCallback(async () => {
    setIsRunning(false);
  }, []);

  const runtime = useExternalStoreRuntime({
    isRunning,
    messages: messages.map((m) =>
      m.role === "approval"
        ? convertMessage(
            { ...m, role: "system", content: m.content },
            decide,
          )
        : convertMessage(m, decide),
    ) as unknown as readonly HarnessMessage[],
    convertMessage: convertMessage as unknown as (m: HarnessMessage) => ThreadMessageLike,
    onNew: onNew as never,
    onCancel,
  });

  return {
    runtime,
    messages,
    sessions,
    sessionId,
    error,
    createSession,
    selectSession,
    decide,
    principalId: `${principal.user_id} · ${principal.role}`,
  };
}

type Session = {
  id: string;
  title: string;
  created_at: string;
};

export function Workbench({ principal }: { principal: Principal }) {
  const harness = useHarnessRuntime(principal);

  // approval 消息 → 内联 ApprovalCard；其余交给 Thread 默认渲染
  const renderNode = useCallback(
    (message: HarnessMessage): ReactNode | undefined => {
      if (message.role !== "approval") return undefined;
      return <ApprovalTurn message={message} decide={harness.decide} />;
    },
    [harness.decide],
  );

  return (
    <AssistantRuntimeProvider runtime={harness.runtime}>
      <div className="grid gap-4 lg:grid-cols-[220px_minmax(0,1fr)]">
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
              Enter 发送 · Shift+Enter 换行 · 高危操作会在对话内弹出审批卡片
            </div>
          </div>
        </main>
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

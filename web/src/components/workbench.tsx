"use client";

import {
  Fragment,
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type FC,
} from "react";
import {
  ChartColumnIcon,
  CodeXmlIcon,
  FileTextIcon,
  LightbulbIcon,
  MenuIcon,
  PanelLeftIcon,
  PlusIcon,
  SearchIcon,
} from "lucide-react";
import {
  AssistantRuntimeProvider,
  CompositeAttachmentAdapter,
  makeAssistantToolUI,
  SimpleImageAttachmentAdapter,
  SimpleTextAttachmentAdapter,
  useExternalStoreRuntime,
  type CompleteAttachment,
  type ThreadMessageLike,
  type ToolCallMessagePartComponent,
} from "@assistant-ui/react";
import type { ReadonlyJSONObject } from "assistant-stream/utils";
import { Thread } from "@/components/assistant-ui/elements/thread.aui";
import {
  ApprovalCard,
} from "@/components/assistant-ui/elements/approval-card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api, streamRun, type Principal, type StreamEvent } from "@/lib/api";
import { cn } from "@/lib/utils";

type HarnessMessage = {
  id: string;
  role: "user" | "assistant" | "tool" | "approval" | "system";
  /** user/assistant: markdown text; tool: output; approval: command; system: notice */
  content: string;
  /** tool 输出的调用 id 与参数 */
  toolCallId?: string;
  toolName?: string;
  toolArgs?: ReadonlyJSONObject;
  /** approval 卡片的状态与决定句柄 */
  approvalId?: string;
  approvalKind?: "command" | "tool";
  /** 审批涉及的工具动作（名称+参数） */
  approvalActions?: { name: string; args: Record<string, unknown> }[];
  /** 审批已决定的结果（历史回放） */
  approvalDecided?: "approve" | "reject" | null;
  /** 用户消息附件（UI 显示用） */
  attachments?: CompleteAttachment[];
  /** 模型思考内容（reasoning） */
  thinking?: string;
};

type Session = {
  id: string;
  title: string;
  created_at: string;
};

/** approval/system 消息 → tool-call（带 approval 闸门）或提示文本 */
function convertMessage(message: HarnessMessage): ThreadMessageLike {
  if (message.role === "tool") {
    return {
      role: "assistant",
      id: message.id,
      content: [
        {
          type: "tool-call",
          toolCallId: message.toolCallId ?? message.id,
          toolName: message.toolName ?? "tool",
          args: message.toolArgs ?? {},
          result: message.content,
        },
      ],
    };
  }
  if (message.role === "approval" || (message.role === "system" && message.approvalId)) {
    const action = message.approvalActions?.[0];
    const decided = message.approvalDecided;
    return {
      role: "assistant",
      id: message.id,
      content: [
        {
          type: "tool-call",
          toolCallId: message.approvalId ?? message.id,
          toolName: action?.name ?? "execute",
          args: (action?.args ?? {}) as ReadonlyJSONObject,
          argsText: message.content,
          // 已决定的审批以结果收尾；待决审批进入 requires-action 闸门
          ...(decided
            ? { result: decided === "approve" ? "已批准" : "已拒绝" }
            : {}),
          ...(decided
            ? {}
            : {
                status: { type: "requires-action", reason: "interrupt" },
              }),
          ...(message.approvalId
            ? {
                approval: {
                  id: message.approvalId,
                  ...(decided ? { approved: decided === "approve" } : {}),
                },
              }
            : {}),
        },
      ],
    };
  }  if (message.role === "system") {
    return {
      role: "assistant",
      id: message.id,
      content: [{ type: "text", text: `ℹ️ ${message.content}` }],
    };
  }
  return {
    role: message.role,
    id: message.id,
    // thinking（reasoning）在前 + 正文在后，thread.aui 的 groupBy 会把 reasoning 归组
    content: [
      ...(message.thinking
        ? [{ type: "reasoning" as const, text: message.thinking }]
        : []),
      { type: "text" as const, text: message.content },
    ],
    ...(message.attachments?.length ? { attachments: message.attachments } : {}),
  };
}

function useHarnessRuntime(principal: Principal) {
  const [messages, setMessages] = useState<HarnessMessage[]>([]);
  const [isRunning, setIsRunning] = useState(false);
  const [sessions, setSessions] = useState<Session[]>([]);
  const [sessionId, setSessionId] = useState("");
  const [error, setError] = useState("");
  const sessionRef = useRef("");

  // 同步最新 sessionId 供流式回调读取（不触发渲染）
  useEffect(() => {
    sessionRef.current = sessionId;
  }, [sessionId]);

  const loadSessions = useCallback(async () => {
    try {
      setSessions(await api.sessions());
    } catch (err) {
      setError(String(err));
    }
  }, []);

  // 挂载时加载历史会话，刷新后侧栏不再为空；setState 在 Promise 回调中触发，不产生级联渲染
  useEffect(() => {
    void Promise.resolve().then(() => loadSessions());
  }, [loadSessions]);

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
        replay.map((m) => {
          const isApprovalish = m.role === "system";
          // 后端带回的审批状态：pending / approve / reject
          const status = m.payload.approval_status;
          const decided =
            status === "approve" || status === "reject"
              ? (status as "approve" | "reject")
              : isApprovalish &&
                  typeof m.payload.decision === "string" &&
                  ["approve", "reject"].includes(m.payload.decision)
                ? (m.payload.decision as "approve" | "reject")
                : null;
          // 历史回放的附件：只有元数据（名字），内容不再保留
          const replayAttachments = Array.isArray(m.payload.attachments)
            ? (m.payload.attachments as { id: string; type: string; name: string }[]).map(
                (a) => ({
                  id: a.id,
                  type: a.type,
                  name: a.name,
                  status: { type: "complete" as const },
                  content: [
                    {
                      type: "text" as const,
                      text: `[附件：${a.name}]`,
                    },
                  ],
                }),
              )
            : undefined;
          return {
            id: m.id,
            role: m.role as HarnessMessage["role"],
            content: m.content,
            toolName:
              m.role === "tool" && typeof m.payload.name === "string"
                ? m.payload.name
                : undefined,
            toolArgs:
              m.role === "tool" &&
              m.payload.args &&
              typeof m.payload.args === "object" &&
              !Array.isArray(m.payload.args)
                ? (m.payload.args as ReadonlyJSONObject)
                : undefined,
            toolCallId:
              m.role === "tool" && typeof m.payload.tool_call_id === "string"
                ? m.payload.tool_call_id
                : undefined,
            // 审批记录也是 system 角色，但带 approval_id / actions payload
            approvalId:
              isApprovalish && typeof m.payload.approval_id === "string"
                ? m.payload.approval_id
                : undefined,
            approvalActions:
              isApprovalish && Array.isArray(m.payload.actions)
                ? (m.payload.actions as { name: string; args: Record<string, unknown> }[])
                : undefined,
            approvalDecided: decided,
            // 历史回放：assistant 消息带落库的思考内容
            thinking:
              m.role === "assistant" && typeof m.payload.reasoning === "string"
                ? m.payload.reasoning
                : undefined,
            attachments:
              m.role === "user" && replayAttachments?.length
                ? replayAttachments
                : undefined,
          };
        }),
      );
    } catch (err) {
      setError(String(err));
    }
  }, []);

  /** 审批决定：调后端并把恢复运行的结果追加到当前对话 */
  const decide = useCallback(
    async (approvalId: string, decision: "approve" | "reject") => {
      const outcome = await api.decide(approvalId, decision);
      // 仅在决定发生在当前打开的会话时回填结果
      setMessages((current) => {
        const belongs = current.some(
          (m) => m.approvalId === approvalId || m.toolCallId === approvalId,
        );
        if (!belongs) return current;
        const appended: HarnessMessage[] = [];
        for (const output of outcome.tool_outputs ?? []) {
          appended.push({
            id: crypto.randomUUID(),
            role: "tool",
            content: output.output,
            toolName: output.name,
            toolArgs: (output.args ?? undefined) as ReadonlyJSONObject | undefined,
          });
        }
        if (decision === "approve" && outcome.text) {
          appended.push({
            id: crypto.randomUUID(),
            role: "assistant",
            content: outcome.text,
          });
        }
        if (appended.length === 0) return current;
        return [...current, ...appended];
      });
      void loadSessions();
    },
    [loadSessions],
  );

  const runPrompt = useCallback(
    async (
      prompt: string,
      attachments?: { id: string; type: string; name: string }[],
    ) => {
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
        } else if (event.event === "thinking.delta") {
          const piece = String(event.data.text ?? "");
          if (!piece) return;
          setMessages((current) => {
            const last = current[current.length - 1];
            if (last && last.role === "assistant" && last.id.startsWith("stream-")) {
              const updated = [...current];
              updated[updated.length - 1] = {
                ...last,
                thinking: (last.thinking ?? "") + piece,
              };
              return updated;
            }
            return [
              ...current,
              {
                id: `stream-${crypto.randomUUID()}`,
                role: "assistant",
                content: "",
                thinking: piece,
              },
            ];
          });
        } else if (event.event === "tool.executed") {
          setMessages((current) => [
            ...current,
            {
              id: crypto.randomUUID(),
              role: "tool",
              content: String(event.data.output ?? ""),
              toolCallId: event.data.tool_call_id
                ? String(event.data.tool_call_id)
                : undefined,
              toolName: event.data.tool_name
                ? String(event.data.tool_name)
                : undefined,
              toolArgs:
                event.data.args && typeof event.data.args === "object"
                  ? (event.data.args as ReadonlyJSONObject)
                  : undefined,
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
              approvalKind: "command",
              approvalActions: Array.isArray(event.data.actions)
                ? (event.data.actions as { name: string; args: Record<string, unknown> }[])
                : undefined,
            },
          ]);
        } else if (event.event === "error") {
          setError(String(event.data.detail ?? "运行失败"));
        }
      };
      await streamRun(sid, prompt, handle, attachments);
    },
    [],
  );

  /** 新会话首条消息也会立即上屏用户气泡 */
  const runUserPrompt = useCallback(
    async (prompt: string, attachments?: CompleteAttachment[]) => {
      setError("");
      if (!sessionRef.current) {
        const session = await api.createSession(prompt.slice(0, 40) || "新会话");
        setSessions((current) => [session as Session, ...current]);
        setSessionId(session.id);
        sessionRef.current = session.id;
        setMessages([]);
      }
      setMessages((current) => [
        ...current,
        {
          id: crypto.randomUUID(),
          role: "user",
          content: prompt,
          attachments,
        },
      ]);

      setIsRunning(true);
      try {
        await runPrompt(
          prompt,
          attachments?.map((a) => ({ id: a.id, type: a.type, name: a.name })),
        );
      } catch (err) {
        setError(String(err));
      } finally {
        setIsRunning(false);
        void loadSessions();
      }
    },
    [loadSessions, runPrompt],
  );

  const onNew = useCallback(
    async (message: {
      content: { type: string; text?: string }[];
      attachments?: readonly CompleteAttachment[];
    }) => {
      const textPart = message.content.find((part) => part.type === "text");
      let prompt = textPart?.text ?? "";

      // 附件内容并入 prompt：文本以内联标签、图片以 markdown 引用
      for (const attachment of message.attachments ?? []) {
        for (const part of attachment.content) {
          if (part.type === "text") {
            prompt += `\n\n[附件：${attachment.name}]\n${part.text}`;
          } else if (part.type === "image") {
            prompt += `\n\n[图片：${attachment.name}](${part.image})`;
          }
        }
      }

      await runUserPrompt(prompt, message.attachments ? [...message.attachments] : undefined);
    },
    [runUserPrompt],
  );

  const onCancel = useCallback(async () => {
    setIsRunning(false);
  }, []);

  const runtime = useExternalStoreRuntime({
    isRunning,
    messages,
    convertMessage: convertMessage as unknown as (m: HarnessMessage) => ThreadMessageLike,
    onNew: onNew as never,
    onCancel,
    onRespondToToolApproval: async ({ approvalId, approved }) => {
      await decide(approvalId, approved ? "approve" : "reject");
    },
    adapters: {
      attachments: new CompositeAttachmentAdapter([
        new SimpleImageAttachmentAdapter(),
        new SimpleTextAttachmentAdapter(),
      ]),
    },
  });

  const title = sessions.find((s) => s.id === sessionId)?.title ?? null;

  return {
    runtime,
    sessions,
    sessionId,
    title,
    error,
    createSession,
    selectSession,
    runUserPrompt,
    decide,
    principalId: `${principal.user_id} · ${principal.role}`,
  };
}

const PromptContext = createContext<(prompt: string) => void>(() => {});

type SuggestionGroup = {
  label: string;
  icon: React.ReactNode;
  options: { label: string; prompt: string }[];
};

const SUGGESTION_GROUPS: SuggestionGroup[] = [
  {
    label: "代码",
    icon: <CodeXmlIcon />,
    options: [
      {
        label: "写一个统计脚本",
        prompt: "写一个 Python 脚本，统计当前目录下各类型文件的数量并输出汇总",
      },
      {
        label: "解释装饰器",
        prompt: "用简单的例子解释 Python 装饰器是什么",
      },
    ],
  },
  {
    label: "分析",
    icon: <ChartColumnIcon />,
    options: [
      {
        label: "REST vs GraphQL",
        prompt: "用表格对比 REST 和 GraphQL 的优缺点",
      },
      {
        label: "项目结构",
        prompt: "帮我分析当前工作目录的项目结构，并简要说明各目录的用途",
      },
    ],
  },
  {
    label: "写作",
    icon: <FileTextIcon />,
    options: [
      {
        label: "发布公告",
        prompt: "帮我起草一份简短的产品更新公告",
      },
      {
        label: "整理周报",
        prompt: "把以下要点整理成周报格式：完成登录功能、修复两个线上问题、评审了 3 个 PR",
      },
    ],
  },
  {
    label: "创意",
    icon: <LightbulbIcon />,
    options: [
      {
        label: "起五个项目名",
        prompt: "为一个开发者工具初创项目起五个候选名称",
      },
    ],
  },
];

const suggestionChipClass =
  "border-foreground/10 hover:bg-foreground/[0.03] hover:border-foreground/25 rounded-md border px-2.5 py-1 text-sm whitespace-nowrap transition-colors [&_svg]:size-4";

/** 欢迎屏 + 分组建议 chips（点击直接发送） */
const HarnessWelcome: FC = () => {
  const send = useContext(PromptContext);
  const [expanded, setExpanded] = useState<string | null>(null);
  const expandedGroup = SUGGESTION_GROUPS.find((g) => g.label === expanded);

  return (
    <div className="mb-6 flex flex-col gap-4 px-2">
      <p className="text-2xl font-medium tracking-tight">
        今天需要我帮你做什么？
      </p>
      <div className="flex flex-wrap gap-2">
        {SUGGESTION_GROUPS.map((group) => (
          <button
            key={group.label}
            type="button"
            className={cn(suggestionChipClass, "flex cursor-pointer items-center gap-1.5")}
            onClick={() =>
              setExpanded(group.label === expanded ? null : group.label)
            }
          >
            {group.icon}
            {group.label}
          </button>
        ))}
      </div>
      {expandedGroup && (
        <div className="flex flex-wrap gap-2">
          {expandedGroup.options.map((option) => (
            <button
              key={option.prompt}
              type="button"
              className={cn(suggestionChipClass, "cursor-pointer")}
              onClick={() => send(option.prompt)}
            >
              {option.label}
            </button>
          ))}
        </div>
      )}
    </div>
  );
};

/** 命令审批决策上下文：把 respondToApproval 桥接到 harness 的 decide API */
const ApprovalDecideContext = createContext<
  (approvalId: string, decision: "approve" | "reject") => Promise<void>
>(async () => {});

/**
 * execute 工具审批渲染器（官方 tool-approvals 模式）：
 * 待决时显示 ApprovalCard 闸门，已决时显示收据。
 */
const ApprovalExecuteUI: ToolCallMessagePartComponent<
  { command?: string },
  string
> = ({ args, approval, result, respondToApproval }) => {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const command = args?.command ?? "";

  const answer = async (decision: "approve" | "reject") => {
    setPending(true);
    setError(null);
    try {
      // 只经 runtime 的 onRespondToToolApproval 桥接到后端，避免双写
      await respondToApproval({ approved: decision === "approve" });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setPending(false);
    }
  };

  // 已批准且后端还在恢复运行（结果尚未回填）
  if (approval?.approved === true && result === undefined) {
    return (
      <div className="my-2 w-full max-w-[560px]">
        <ApprovalCard
          state="running"
          title="执行沙箱命令"
          subtitle="已批准，正在恢复执行"
          command={command}
        />
      </div>
    );
  }
  if (approval?.approved === false || result === "已拒绝") {
    return (
      <div className="my-2 w-full max-w-[560px]">
        <ApprovalCard
          state="denied"
          title="执行沙箱命令"
          subtitle="已拒绝该命令"
          command={command}
        />
      </div>
    );
  }
  if (approval && approval.approved === undefined && !approval.resolution) {
    return (
      <div className="my-2 w-full max-w-[560px]">
        <ApprovalCard
          state={pending ? "running" : "request"}
          variant="destructive"
          title="执行沙箱命令"
          subtitle="Agent 请求执行以下命令，需要你的确认"
          command={command}
          allowOnceLabel="批准"
          denyLabel="拒绝"
          statusLabel="已批准，执行中"
          onAllowOnce={() => void answer("approve")}
          onDeny={() => void answer("reject")}
        />
        {error && (
          <p role="alert" className="mt-1 text-xs text-destructive">{error}</p>
        )}
      </div>
    );
  }
  // 已结算（批准并完成）
  return (
    <div className="my-2 w-full max-w-[560px]">
      <ApprovalCard
        state="done"
        title="执行沙箱命令"
        subtitle="已批准，执行完成"
        command={command}
      />
    </div>
  );
};

const ExecuteApprovalUI = makeAssistantToolUI({
  toolName: "execute",
  render: ApprovalExecuteUI,
});

type SessionGroup = { label: string; sessions: Session[] };

/** 按标题过滤，并按 今天/昨天/更早 分组 */
function groupSessions(sessions: Session[], query: string): SessionGroup[] {
  const q = query.trim().toLowerCase();
  const filtered = sessions.filter(
    (s) => !q || s.title.toLowerCase().includes(q),
  );
  const now = new Date();
  const startOfToday = new Date(
    now.getFullYear(),
    now.getMonth(),
    now.getDate(),
  ).getTime();
  const startOfYesterday = startOfToday - 86_400_000;
  const buckets: Record<string, Session[]> = { 今天: [], 昨天: [], 更早: [] };
  for (const session of filtered) {
    const time = new Date(session.created_at).getTime();
    if (!Number.isNaN(time) && time >= startOfToday) {
      buckets["今天"].push(session);
    } else if (!Number.isNaN(time) && time >= startOfYesterday) {
      buckets["昨天"].push(session);
    } else {
      buckets["更早"].push(session);
    }
  }
  return Object.entries(buckets)
    .filter(([, list]) => list.length > 0)
    .map(([label, list]) => ({ label, sessions: list }));
}

function Sidebar({
  sessions,
  sessionId,
  identity,
  collapsed,
  mobileOpen,
  onNew,
  onSelect,
}: {
  sessions: Session[];
  sessionId: string;
  identity: string;
  collapsed: boolean;
  mobileOpen: boolean;
  onNew: () => void;
  onSelect: (id: string) => void;
}) {
  const [search, setSearch] = useState("");
  const groups = useMemo(
    () => groupSessions(sessions, search),
    [sessions, search],
  );
  const total = groups.reduce((n, g) => n + g.sessions.length, 0);

  return (
    <aside
      className={cn(
        "z-30 flex shrink-0 overflow-hidden border-e transition-all duration-200",
        "max-md:fixed max-md:inset-y-0 max-md:start-0 max-md:w-72 max-md:bg-background max-md:shadow-xl",
        collapsed ? "md:w-0 md:border-e-0" : "md:w-60",
        mobileOpen ? "max-md:translate-x-0" : "max-md:-translate-x-full",
      )}
    >
      <div className="flex w-60 max-md:w-72 min-h-0 flex-col">
        <div className="flex h-12 shrink-0 items-center gap-2 border-b px-3">
          <div className="flex size-6 shrink-0 items-center justify-center rounded-md bg-primary text-xs font-bold text-primary-foreground">
            A
          </div>
          <span className="truncate text-sm font-semibold tracking-tight">
            Agent Harness
          </span>
        </div>

        <div className="p-2 pb-1">
          <Button
            variant="outline"
            className="h-9 w-full justify-start gap-2"
            aria-label="新建会话"
            onClick={onNew}
          >
            <PlusIcon className="size-4" />
            新对话
          </Button>
        </div>

        <div className="relative px-2 pb-1">
          <SearchIcon className="text-muted-foreground pointer-events-none absolute start-4 top-1/2 size-4 -translate-y-1/2" />
          <Input
            type="search"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            aria-label="搜索会话"
            placeholder="搜索会话"
            className="h-8 ps-8 text-sm"
          />
        </div>

        <nav aria-label="历史会话" className="min-h-0 flex-1 overflow-y-auto px-2 pb-2">
          {total === 0 && (
            <p className="px-2.5 py-4 text-sm text-muted-foreground">
              {search ? "没有匹配的会话" : "暂无会话"}
            </p>
          )}
          {groups.map((group) => (
            <Fragment key={group.label}>
              <p className="px-2.5 pt-3 pb-1 text-xs font-medium text-muted-foreground">
                {group.label}
              </p>
              <div className="flex flex-col gap-0.5">
                {group.sessions.map((session) => (
                  <button
                    key={session.id}
                    type="button"
                    className={cn(
                      "cursor-pointer truncate rounded-md px-2.5 py-2 text-start text-sm transition-colors hover:bg-accent",
                      session.id === sessionId
                        ? "bg-muted text-foreground"
                        : "text-foreground/90",
                    )}
                    onClick={() => onSelect(session.id)}
                  >
                    {session.title}
                  </button>
                ))}
              </div>
            </Fragment>
          ))}
        </nav>

        <div className="shrink-0 border-t px-3 py-2">
          <p className="truncate text-xs text-muted-foreground">{identity}</p>
        </div>
      </div>
    </aside>
  );
}

export function Workbench({ principal }: { principal: Principal }) {
  const harness = useHarnessRuntime(principal);
  const [collapsed, setCollapsed] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const { runUserPrompt } = harness;
  const sendPrompt = useCallback(
    (prompt: string) => {
      void runUserPrompt(prompt);
    },
    [runUserPrompt],
  );

  return (
    <PromptContext.Provider value={sendPrompt}>
      <ApprovalDecideContext.Provider value={harness.decide}>
        <AssistantRuntimeProvider runtime={harness.runtime}>
        <div className="relative flex h-[calc(100vh-10rem)] min-h-[480px] overflow-hidden rounded-xl border bg-background">
          {mobileOpen && (
            <div
              className="fixed inset-0 z-20 bg-black/40 md:hidden"
              aria-hidden
              onClick={() => setMobileOpen(false)}
            />
          )}

          <Sidebar
            sessions={harness.sessions}
            sessionId={harness.sessionId}
            identity={harness.principalId}
            collapsed={collapsed}
            mobileOpen={mobileOpen}
            onNew={() => {
              void harness.createSession();
              setMobileOpen(false);
            }}
            onSelect={(id) => {
              void harness.selectSession(id);
              setMobileOpen(false);
            }}
          />

          <div className="flex min-w-0 flex-1 flex-col">
            <ExecuteApprovalUI />
            <header className="flex h-12 shrink-0 items-center gap-1.5 border-b px-3">
              <Button
                variant="ghost"
                size="icon"
                className="max-md:hidden"
                aria-label="折叠侧栏"
                onClick={() => setCollapsed((c) => !c)}
              >
                <PanelLeftIcon className="size-4" />
              </Button>
              <Button
                variant="ghost"
                size="icon"
                className="md:hidden"
                aria-label="打开侧栏"
                onClick={() => setMobileOpen(true)}
              >
                <MenuIcon className="size-4" />
              </Button>
              <p className="min-w-0 flex-1 truncate text-sm font-medium">
                {harness.title ?? "新对话"}
              </p>
              <span className="hidden text-xs text-muted-foreground sm:block">
                {harness.principalId}
              </span>
            </header>

            <div className="min-h-0 flex-1 overflow-hidden" aria-live="polite">
              <Thread components={{ Welcome: HarnessWelcome }} />
            </div>

            {harness.error && (
              <p className="px-4 py-1.5 text-sm text-destructive" role="alert">
                {harness.error}
              </p>
            )}
          </div>
        </div>
      </AssistantRuntimeProvider>
      </ApprovalDecideContext.Provider>
    </PromptContext.Provider>
  );
}

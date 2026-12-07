"use client";

import { useCallback, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Badge } from "@/components/ui/badge";
import { api } from "@/lib/api";

type ModelConfig = {
  model: string;
  base_url: string | null;
  api_key_set: boolean;
  source: string;
};

const DEFAULT_MODEL_HINT = "openai:glm-5.3-flash";

export function ModelSettings() {
  const [config, setConfig] = useState<ModelConfig | null>(null);
  const [form, setForm] = useState({ model: "", baseUrl: "", apiKey: "" });
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [testing, setTesting] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const current = await fetch("/api/admin/model-config", {
        headers: { Authorization: `Bearer ${window.localStorage.getItem("harness.token")}` },
      }).then((r) => r.json() as Promise<ModelConfig>);
      setConfig(current);
      setForm({
        model: current.model,
        baseUrl: current.base_url ?? "",
        apiKey: "",
      });
    } catch (err) {
      setError(String(err));
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const save = async () => {
    try {
      const response = await fetch("/api/admin/model-config", {
        method: "PUT",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${window.localStorage.getItem("harness.token")}`,
        },
        body: JSON.stringify({
          model: form.model,
          base_url: form.baseUrl || null,
          api_key: form.apiKey || null,
        }),
      });
      if (!response.ok) throw new Error(await response.text());
      setNotice("模型配置已保存，新会话立即生效");
      setForm({ ...form, apiKey: "" });
      await refresh();
    } catch (err) {
      setError(String(err));
    }
  };

  const testConnection = async () => {
    setTesting(true);
    setNotice("");
    try {
      const response = await fetch("/api/admin/model-config/test", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${window.localStorage.getItem("harness.token")}`,
        },
        body: JSON.stringify({
          model: form.model,
          base_url: form.baseUrl || null,
          api_key: form.apiKey || null,
        }),
      });
      const result = (await response.json()) as { ok: boolean; status: number; detail?: string };
      setNotice(result.ok ? `连接成功（HTTP ${result.status}）` : `连接失败：${result.detail ?? result.status}`);
    } catch (err) {
      setNotice(`连接失败：${String(err)}`);
    } finally {
      setTesting(false);
    }
  };

  return (
    <Card>
      <CardHeader className="py-4">
        <CardTitle className="flex items-center gap-2 text-sm">
          模型配置
          {config && (
            <Badge variant={config.source === "db" ? "default" : "secondary"}>
              {config.source === "db" ? "租户配置" : "环境变量"}
            </Badge>
          )}
        </CardTitle>
        <p className="text-xs text-muted-foreground">
          任何 OpenAI 兼容端点（OpenAI / 千帆 / DeepSeek / Ollama 等）。API Key 加密存储；
          留空表示保留现有 Key。保存后新会话立即生效。
        </p>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="space-y-1">
          <Label htmlFor="model-name">模型（openai: 前缀 + 模型名）</Label>
          <Input
            id="model-name"
            placeholder={DEFAULT_MODEL_HINT}
            value={form.model}
            onChange={(e) => setForm({ ...form, model: e.target.value })}
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="model-base-url">Base URL（OpenAI 兼容端点，留空用官方）</Label>
          <Input
            id="model-base-url"
            placeholder="https://qianfan.baidubce.com/v2/tokenplan/personal"
            value={form.baseUrl}
            onChange={(e) => setForm({ ...form, baseUrl: e.target.value })}
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="model-api-key">
            API Key {config?.api_key_set && <span className="text-xs text-muted-foreground">（已设置，留空保留）</span>}
          </Label>
          <Input
            id="model-api-key"
            type="password"
            placeholder={config?.api_key_set ? "••••••••" : "sk-..."}
            value={form.apiKey}
            onChange={(e) => setForm({ ...form, apiKey: e.target.value })}
          />
        </div>
        <div className="flex gap-2">
          <Button onClick={() => void save()}>保存</Button>
          <Button variant="outline" disabled={testing || !form.model} onClick={() => void testConnection()}>
            {testing ? "测试中…" : "测试连接"}
          </Button>
        </div>
        {notice && <p className="text-sm text-muted-foreground" role="status">{notice}</p>}
        {error && <p className="text-sm text-destructive" role="alert">{error}</p>}
      </CardContent>
    </Card>
  );
}

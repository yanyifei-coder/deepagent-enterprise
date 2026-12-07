"use client";

import { useCallback, useEffect, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Textarea } from "@/components/ui/textarea";
import { api, type Skill } from "@/lib/api";

export function MySkills() {
  const [skills, setSkills] = useState<Skill[]>([]);
  const [error, setError] = useState("");
  const [form, setForm] = useState({ name: "", description: "", skillMd: "" });

  const refresh = useCallback(async () => {
    try {
      setSkills(await api.mySkills());
      setError("");
    } catch (err) {
      setError(String(err));
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const create = async () => {
    try {
      await api.createSkill({
        name: form.name,
        description: form.description,
        files: { "SKILL.md": form.skillMd },
        visibility: "personal",
      });
      setForm({ name: "", description: "", skillMd: "" });
      await refresh();
    } catch (err) {
      setError(String(err));
    }
  };

  const publish = async (skill: Skill) => {
    try {
      await api.toggleSkill(skill.id, skill.status !== "published");
      await refresh();
    } catch (err) {
      setError(String(err));
    }
  };

  const layers: { key: "shared" | "personal"; title: string; hint: string }[] = [
    { key: "shared", title: "共享库", hint: "管理员维护，全员可用，只读" },
    { key: "personal", title: "我的 Skills", hint: "仅自己可见，Agent 可读写" },
  ];

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader className="flex flex-row items-center justify-between gap-2 py-4">
          <div>
            <CardTitle>我的 Skills</CardTitle>
            <p className="text-xs text-muted-foreground">
              共享库只读；个人层同名时优先于共享库（last-wins）。同名同层不可重复。
            </p>
          </div>
          <Dialog>
            <DialogTrigger render={<Button>新建个人 Skill</Button>} />
            <DialogContent aria-describedby={undefined}>
              <DialogHeader><DialogTitle>新建个人 Skill</DialogTitle></DialogHeader>
              <div className="space-y-3">
                <div className="space-y-1">
                  <Label htmlFor="my-skill-name">名称（小写字母/数字/连字符）</Label>
                  <Input id="my-skill-name" value={form.name}
                    onChange={(e) => setForm({ ...form, name: e.target.value })} />
                </div>
                <div className="space-y-1">
                  <Label htmlFor="my-skill-desc">描述</Label>
                  <Input id="my-skill-desc" value={form.description}
                    onChange={(e) => setForm({ ...form, description: e.target.value })} />
                </div>
                <div className="space-y-1">
                  <Label htmlFor="my-skill-md">SKILL.md（含 YAML frontmatter）</Label>
                  <Textarea id="my-skill-md" rows={10} value={form.skillMd}
                    onChange={(e) => setForm({ ...form, skillMd: e.target.value })} />
                </div>
                <Button onClick={() => void create()}>保存草稿</Button>
              </div>
            </DialogContent>
          </Dialog>
        </CardHeader>
        <CardContent className="space-y-6">
          {error && <p className="text-sm text-destructive" role="alert">{error}</p>}
          {layers.map(({ key, title, hint }) => {
            const items = skills.filter((s) =>
              key === "shared" ? s.visibility !== "personal" : s.visibility === "personal",
            );
            return (
              <div key={key} className="space-y-2">
                <div className="flex items-center gap-2">
                  <h3 className="text-sm font-medium">{title}</h3>
                  <span className="text-xs text-muted-foreground">{hint}</span>
                </div>
                <Table aria-label={`${title} Skills 列表`}>
                  <TableHeader>
                    <TableRow>
                      <TableHead>名称</TableHead>
                      <TableHead>状态</TableHead>
                      <TableHead>版本</TableHead>
                      {key === "personal" && <TableHead>操作</TableHead>}
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {items.map((skill) => (
                      <TableRow key={skill.id}>
                        <TableCell className="font-medium">{skill.name}</TableCell>
                        <TableCell>
                          <Badge variant={skill.status === "published" ? "default" : "secondary"}>
                            {skill.status}
                          </Badge>
                        </TableCell>
                        <TableCell>{skill.version}</TableCell>
                        {key === "personal" && (
                          <TableCell>
                            <Button size="sm" variant="outline" onClick={() => void publish(skill)}>
                              {skill.status === "published" ? "撤回" : "发布"}
                            </Button>
                          </TableCell>
                        )}
                      </TableRow>
                    ))}
                    {items.length === 0 && (
                      <TableRow>
                        <TableCell colSpan={4} className="text-sm text-muted-foreground">
                          暂无
                        </TableCell>
                      </TableRow>
                    )}
                  </TableBody>
                </Table>
              </div>
            );
          })}
        </CardContent>
      </Card>
    </div>
  );
}

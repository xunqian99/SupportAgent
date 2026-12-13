import { useEffect, useState } from "react";
import { Button, Drawer, Input, Space } from "antd";
import type { ConfirmedContext } from "./support-projection";

export type Environment = { id: string; title: string; service_ids: string[] };
export type ScopePatch = { [K in keyof ConfirmedContext]-?: NonNullable<ConfirmedContext[K]> | null };
type Props = {
  saved: ConfirmedContext;
  pending?: ScopePatch;
  load: (signal: AbortSignal) => Promise<Environment[]>;
  onConfirm: (patch: ScopePatch) => void;
  onClose: () => void;
};

function localInput(iso?: string) {
  if (!iso) return "";
  const date = new Date(iso);
  if (!Number.isFinite(date.getTime())) return "";
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 19);
}

export default function DiagnosticScope({ saved, pending, load, onConfirm, onClose }: Props) {
  const initial = pending ?? saved;
  const [environments, setEnvironments] = useState<Environment[]>();
  const [loadFailed, setLoadFailed] = useState(false);
  const [environment, setEnvironment] = useState(initial.environment_id ?? "");
  const [service, setService] = useState(initial.service_id ?? "");
  const [version, setVersion] = useState(initial.component_version ?? "");
  const [since, setSince] = useState(localInput(initial.time_range?.since));
  const [until, setUntil] = useState(localInput(initial.time_range?.until));
  const [error, setError] = useState("");
  const selected = environments?.find((row) => row.id === environment);
  const serviceValid = !service || selected?.service_ids.includes(service);

  useEffect(() => {
    const controller = new AbortController();
    load(controller.signal).then((items) => {
      if (!controller.signal.aborted) setEnvironments(items);
    }).catch(() => {
      if (!controller.signal.aborted) setLoadFailed(true);
    });
    return () => controller.abort();
  }, [load]);

  function confirm() {
    if (!selected || !serviceValid) return;
    let time_range: ScopePatch["time_range"] = null;
    if (since || until) {
      const start = new Date(since);
      const end = new Date(until);
      const duration = end.getTime() - start.getTime();
      if (!(duration > 0 && duration <= 3600000)) {
        setError("请填写起止时间，结束时间须晚于开始时间，范围不超过一小时。");
        return;
      }
      time_range = { since: start.toISOString(), until: end.toISOString() };
    }
    onConfirm({
      environment_id: environment, service_id: service || null,
      component_version: service && version.trim() ? version.trim() : null, time_range,
    });
  }

  return (
    <Drawer open title="现场诊断" width="min(440px, 100vw)" onClose={onClose}
      footer={<div className="support-scope-actions">
        <Button type="text" aria-label="清除范围" disabled={!Object.keys(saved).length && !pending}
          onClick={() => onConfirm({ environment_id: null, service_id: null, component_version: null, time_range: null })}>清除范围</Button>
        <Space>
          <Button onClick={onClose}>取消</Button>
          <Button type="primary" aria-label="确认范围" disabled={!selected || !serviceValid} onClick={confirm}>确认范围</Button>
        </Space>
      </div>}>
      <div className="support-scope">
        <p>只读检查服务状态。确认或清除的范围会随下一条消息保存，后续提问沿用。</p>
        <div className="support-scope-saved">
          <strong>已保存范围</strong>
          <div>{[saved.environment_id, saved.service_id, saved.component_version].filter(Boolean).join(" / ") || "未指定环境"}</div>
          {saved.time_range && <div>{localInput(saved.time_range.since).replace("T", " ")} 至 {localInput(saved.time_range.until).replace("T", " ")}</div>}
        </div>
        {loadFailed ? <p role="alert">环境列表加载失败，请关闭后重试。</p>
          : !environments ? <p role="status">正在读取可访问的环境…</p>
          : !environments.length ? <p role="status">暂无可访问的环境，仍可使用文档问答。</p>
          : <>
            <label>环境
              <select aria-label="环境" value={selected?.id ?? ""} onChange={(event) => {
                setEnvironment(event.target.value);
                setService(""); setVersion(""); setSince(""); setUntil(""); setError("");
              }}>
                <option value="">选择环境</option>
                {environments.map((row) => <option key={row.id} value={row.id}>{row.title}</option>)}
              </select>
            </label>
            <label>服务
              <select aria-label="服务" value={selected ? service : ""} disabled={!selected}
                onChange={(event) => { setService(event.target.value); setVersion(""); }}>
                {selected && !serviceValid && <option value={service} disabled>原服务已不可用</option>}
                <option value="">不限服务</option>
                {selected?.service_ids.map((id) => <option key={id} value={id}>{id}</option>)}
              </select>
            </label>
            {selected && !serviceValid && <p role="alert">原服务已不可用，请重新选择服务或清除范围。</p>}
            <label>组件版本
              <Input aria-label="组件版本" value={version} disabled={!selected || !service || !serviceValid} maxLength={100}
                placeholder="选填" onChange={(event) => setVersion(event.target.value)} />
            </label>
            <fieldset>
              <legend>时间范围（本地时间，选填）</legend>
              <label>开始时间<input type="datetime-local" step="1" aria-label="开始时间" value={since}
                disabled={!selected} onChange={(event) => { setSince(event.target.value); setError(""); }} /></label>
              <label>结束时间<input type="datetime-local" step="1" aria-label="结束时间" value={until}
                disabled={!selected} onChange={(event) => { setUntil(event.target.value); setError(""); }} /></label>
              {error && <p role="alert">{error}</p>}
            </fieldset>
          </>}
      </div>
    </Drawer>
  );
}

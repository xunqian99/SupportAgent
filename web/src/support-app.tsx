import { lazy, Suspense, useEffect, useState } from "react";
import { Alert, Button, Input } from "antd";
import { BrandMark } from "./brand-mark";
import { token } from "./client";

const WorkspacePage = lazy(() => import("./support-workbench").then(({ WorkspacePage }) => ({ default: WorkspacePage })));

export default function SupportApp() {
  const [session, setSession] = useState(() => token() ? "active" : "anonymous");

  useEffect(() => {
    const expired = () => setSession("expired");
    window.addEventListener("session-expired", expired);
    return () => window.removeEventListener("session-expired", expired);
  }, []);

  if (session !== "active") {
    return <SignIn expired={session === "expired"} onSuccess={() => setSession("active")} />;
  }
  return (
    <Suspense fallback={<main className="support-login" role="status">正在加载工作台…</main>}>
      <WorkspacePage />
    </Suspense>
  );
}

function SignIn({ expired, onSuccess }: { expired: boolean; onSuccess: () => void }) {
  const [authMode, setAuthMode] = useState<"login" | "register">("login");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [authBusy, setAuthBusy] = useState(false);
  const [error, setError] = useState(expired ? "登录已过期，请重新登录后查看会话。" : "");

  async function authenticate() {
    if (!username.trim() || password.length < 1 || authBusy) return;
    setAuthBusy(true);
    setError("");
    try {
      const response = await fetch(`/api/v1/auth/${authMode}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username: username.trim(), password }),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok || typeof body.token !== "string" || !body.token) throw new Error(typeof body.detail === "string" ? body.detail : "登录失败");
      sessionStorage.setItem("techresearch_token", body.token);
      onSuccess();
    } catch (err) {
      setError(err instanceof Error ? err.message : "登录失败");
    } finally {
      setAuthBusy(false);
    }
  }

  return (
    <main className="support-login">
      <section className="support-auth-card">
        <div className="support-auth-brand">
          <BrandMark />
          <span>SupportAgent</span>
        </div>
        <h1>{authMode === "login" ? "登录工作区" : "创建工作区"}</h1>
        <p className="support-auth-sub">会话、资料和引用只对你的账户可见。</p>
        <form onSubmit={(event) => { event.preventDefault(); void authenticate(); }}>
          <div className="support-auth-fields">
            <div className="support-field">
              <label htmlFor="support-username">用户名</label>
              <Input id="support-username" size="large" value={username} onChange={(event) => setUsername(event.target.value)} autoComplete="username" required />
            </div>
            <div className="support-field">
              <label htmlFor="support-password">密码</label>
              <Input.Password id="support-password" size="large" value={password} onChange={(event) => setPassword(event.target.value)} autoComplete={authMode === "login" ? "current-password" : "new-password"} required />
            </div>
          </div>
          <Button type="primary" htmlType="submit" size="large" block loading={authBusy} aria-label={authMode === "login" ? "登录" : "创建账户"}>{authMode === "login" ? "登录" : "创建账户"}</Button>
        </form>
        <Button type="link" className="support-auth-switch" onClick={() => setAuthMode((mode) => mode === "login" ? "register" : "login")}>{authMode === "login" ? "首次使用，创建账户" : "已有账户，去登录"}</Button>
        {error && <Alert type="error" showIcon message={error} />}
      </section>
    </main>
  );
}

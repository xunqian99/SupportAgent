import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ConfigProvider } from "antd";
import SupportApp from "../src/support-app";

describe("B06-A workbench logical subscription", () => {
  afterEach(() => {
    cleanup();
    sessionStorage.clear();
    vi.unstubAllGlobals();
  });

  function mount() {
    sessionStorage.setItem("techresearch_token", "stream-unit-token");
    return render(<ConfigProvider><SupportApp /></ConfigProvider>);
  }

  it("keeps the two-refresh allowance across workbench snapshot recovery", async () => {
    let snapshotReads = 0;
    let eventReads = 0;
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v2/conversations")) return Response.json([{ id: "bounded-chat", title: "有界连接验收" }]);
      if (url.endsWith("/api/v2/sources")) return Response.json([]);
      if (url.endsWith("/bounded-chat/snapshot")) {
        snapshotReads++;
        return Response.json({
          conversation: { id: "bounded-chat", title: "有界连接验收" }, messages: [],
          runs: [{ id: "r-bounded", status: "running", attempt: 1, last_seq: snapshotReads === 1 ? 9 : 3 }],
        });
      }
      if (url.includes("/runs/r-bounded/events")) {
        eventReads++;
        return new Response("", { status: eventReads <= 3 ? 409 : 401 });
      }
      throw new Error("Unexpected unit-test path: " + url);
    }));
    mount();
    await waitFor(() => expect(eventReads).toBeGreaterThanOrEqual(3), { timeout: 3000 });
    expect(eventReads).toBe(3);
    expect(snapshotReads).toBe(3);
    expect(await screen.findByText(/会话状态无法同步.*刷新会话后重试/)).toBeVisible();
  });

  it("shows a safe stopped state when recovery snapshot no longer contains the target run", async () => {
    let snapshotReads = 0;
    let eventReads = 0;
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v2/conversations")) return Response.json([{ id: "missing-chat", title: "目标运行消失" }]);
      if (url.endsWith("/api/v2/sources")) return Response.json([]);
      if (url.endsWith("/missing-chat/snapshot")) {
        snapshotReads++;
        return Response.json({
          conversation: { id: "missing-chat", title: "目标运行消失" }, messages: [],
          runs: snapshotReads === 1 ? [{ id: "r-bounded", status: "running", attempt: 1, last_seq: 8 }] : [],
        });
      }
      if (url.includes("/runs/r-bounded/events")) {
        eventReads++;
        return new Response("", { status: eventReads === 1 ? 409 : 401 });
      }
      throw new Error("Unexpected unit-test path: " + url);
    }));
    mount();
    await waitFor(() => expect(snapshotReads).toBe(2));
    expect(await screen.findByText(/游标.*刷新会话后重试/)).toBeVisible();
    expect(eventReads).toBe(1);
    expect(screen.getByText("已停止")).toBeVisible();
  });

  it("returns to login after expiry during initial loading and reloads the workspace on success", async () => {
    let signedIn = false;
    const request = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/v1/auth/login") {
        signedIn = true;
        return Response.json({ token: "fresh-test-session" });
      }
      if (!signedIn) return Response.json({ detail: "请重新登录" }, { status: 401 });
      if (url.endsWith("/conversations")) return Response.json([{ id: "fresh", title: "重新登录后的对话" }]);
      if (url.endsWith("/sources")) return Response.json([]);
      if (url.endsWith("/fresh/snapshot")) return Response.json({
        conversation: { id: "fresh", title: "重新登录后的对话" }, runs: [],
        messages: [{ id: "a", role: "assistant", content: "欢迎回来" }],
      });
      throw new Error("Unexpected path " + url);
    });
    vi.stubGlobal("fetch", request);
    mount();
    expect(await screen.findByRole("heading", { name: "登录工作区" })).toBeVisible();
    expect(screen.getByText(/登录已过期/)).toBeVisible();
    fireEvent.change(screen.getByLabelText("用户名"), { target: { value: "tester" } });
    fireEvent.change(screen.getByLabelText("密码"), { target: { value: "test-value" } });
    fireEvent.click(screen.getByRole("button", { name: /^登录$/ }));
    expect(await screen.findByText("欢迎回来")).toBeVisible();
    expect(screen.queryByText(/登录已过期/)).not.toBeInTheDocument();
  });

  it("returns an unauthorized SSE subscription to the existing login form", async () => {
    let eventReads = 0;
    const expired = vi.fn();
    window.addEventListener("session-expired", expired);
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v2/conversations")) return Response.json([{ id: "expired-chat", title: "认证过期" }]);
      if (url.endsWith("/api/v2/sources")) return Response.json([]);
      if (url.endsWith("/expired-chat/snapshot")) return Response.json({
        conversation: { id: "expired-chat", title: "认证过期" }, messages: [],
        runs: [{ id: "r-bounded", status: "running", attempt: 1, last_seq: 1 }],
      });
      if (url.includes("/runs/r-bounded/events")) {
        eventReads++;
        return new Response("PRIVATE_AUTH_RESPONSE", { status: 401 });
      }
      throw new Error("Unexpected unit-test path: " + url);
    }));
    try {
      mount();
      expect(await screen.findByRole("heading", { name: "登录工作区" })).toBeVisible();
      expect(screen.getByLabelText("用户名")).toBeVisible();
      expect(screen.getByLabelText("密码")).toBeVisible();
      expect(screen.getByRole("button", { name: /^登录$/ })).toBeVisible();
      expect(sessionStorage.getItem("techresearch_token")).toBeNull();
      expect(expired).toHaveBeenCalledTimes(1);
      expect(eventReads).toBe(1);
      expect(screen.getByText(/登录已过期/)).toBeVisible();
      expect(screen.queryByText(/PRIVATE/)).not.toBeInTheDocument();
    } finally {
      window.removeEventListener("session-expired", expired);
    }
  });
});

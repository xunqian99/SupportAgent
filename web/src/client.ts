const base = "/api/v1";
export function token() {
  return sessionStorage.getItem("techresearch_token") || "";
}
export async function api<T>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  const response = await fetch(base + path, {
    ...options,
    headers: {
      ...(options.body instanceof FormData
        ? {}
        : { "Content-Type": "application/json" }),
      Authorization: "Bearer " + token(),
      ...options.headers,
    },
  });
  if (!response.ok) {
    if (response.status === 401 && !path.startsWith("/auth")) {
      sessionStorage.removeItem("techresearch_token");
      window.dispatchEvent(new Event("session-expired"));
    }
    const body = await response
      .json()
      .catch(() => ({ detail: "服务连接失败，请稍后重试" }));
    throw new Error(
      typeof body.detail === "string"
        ? body.detail
        : "输入不符合要求，请检查填写内容",
    );
  }
  return response.json() as Promise<T>;
}
export async function download(path: string, name: string) {
  const result = await fetch(base + path, {
    headers: { Authorization: "Bearer " + token() },
  });
  if (!result.ok) throw new Error("报告下载失败，请重试");
  const url = URL.createObjectURL(await result.blob());
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = name;
  anchor.click();
  URL.revokeObjectURL(url);
}

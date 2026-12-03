import React from "react";
import ReactDOM from "react-dom/client";
import { App as AntApp, ConfigProvider } from "antd";
import zhCN from "antd/locale/zh_CN";
import SupportWorkbench from "./support-workbench";
import "./styles.css";

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <ConfigProvider
      locale={zhCN}
      theme={{
        token: {
          colorPrimary: "#24262b",
          colorPrimaryHover: "#3b3e45",
          colorPrimaryActive: "#17191d",
          colorLink: "#305678",
          colorLinkHover: "#234363",
          colorLinkActive: "#1c3751",
          colorBgLayout: "#f7f7f8",
          colorBgContainer: "#ffffff",
          colorBgElevated: "#ffffff",
          colorText: "#191b20",
          colorTextSecondary: "#50545e",
          colorTextPlaceholder: "#626773",
          colorBorder: "#d1d3d9",
          colorBorderSecondary: "#e4e5e9",
          borderRadius: 8,
          fontFamily:
            '"IBM Plex Sans", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", system-ui, sans-serif',
          fontFamilyCode:
            '"IBM Plex Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace',
          controlHeight: 34,
        },
        components: {
          Button: {
            primaryShadow: "none",
            defaultShadow: "none",
            dangerShadow: "none",
          },
        },
      }}
    >
      <AntApp>
        <SupportWorkbench />
      </AntApp>
    </ConfigProvider>
  </React.StrictMode>,
);

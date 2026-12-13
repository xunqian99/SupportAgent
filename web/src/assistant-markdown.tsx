import { memo } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";

const AssistantMarkdown = memo(function AssistantMarkdown({ content }: { content: string }) {
  return (
    <div className="support-markdown">
      <Markdown
        remarkPlugins={[remarkGfm]}
        skipHtml
        disallowedElements={["img"]}
        components={{
          a: ({ href, children }) => href
            ? <a href={href} target="_blank" rel="noreferrer">{children}</a>
            : <>{children}</>,
          table: ({ children }) => <div className="support-markdown-table"><table>{children}</table></div>,
        }}
      >{content}</Markdown>
    </div>
  );
});

export default AssistantMarkdown;
